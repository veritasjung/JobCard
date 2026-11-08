"""개인정보 보호 도구 (Phase 0.2).

- Pseudonymizer: AI 하네스(→ 해외 LLM·임베딩)로 보내기 전에 근로자 실명(현재·옛 이름)을 "근로자 A" 같은 별칭으로
  바꾸고, 응답에서 다시 실명으로 되돌린다. 매핑은 요청 하나 안에서만 쓰고 저장하지 않는다.
  보내기 직전의 마지막 검사(Pseudonymizer.leaked_workers)는 ai_gateway가 부른다.
- NameMatcher: 같은 규칙으로 이름 자리를 찾는다(가리기·최종 게이트).
- DeletedNames: 삭제한 근로자 이름 키의 HMAC 묘비. 삭제 뒤 글에 남은 그 이름을 최종 게이트·TTS 게이트가 알아본다.
  근로자 삭제는 사업주 글을 고치지 않는다 — 이름이 남은 행은 이름 없는 플래그(needs_review)로 표시한다.
- 동의: 근로자별 동의 기록(WorkerConsent) 중 AI 처리 동의가 살아 있는지 확인한다.
- 접근 감사: 사업주가 근로자 개인 데이터를 볼 때 AccessAuditLog에 한 줄 남긴다.

무엇이 어디로 가는지는 docs/privacy/data-map.md에 정리돼 있다. 여기를 바꾸면 그 문서도 고친다.
"""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable
import unicodedata
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from auth import deleted_name_hasher
from models import AccessAuditLog, DeletedNameKey, Worker, WorkerConsent, WorkerNameHistory
from ratelimit import client_ip
from textnorm import (
    BRACKETED_RE,
    clean_display_name,
    clean_text,
    fold,
    fold_char,
    fold_variants,
    is_word_char,
    name_core,
    name_tokens,
    oeja_given_parts,
    rn_variant,
    single_hangul_parts,
    SURNAMES_2,
)

logger = logging.getLogger("jobcard.privacy")

# 동의 종류. 개인정보 처리방침(docs/privacy/개인정보처리방침.md)의 항목과 1:1로 맞춘다.
#   personal_info : 서비스 제공을 위한 개인정보 수집·이용(이름, 수행 기록)
#   ai_processing : AI 코칭을 위한 처리 위탁·국외 이전(OpenAI, 미국) — 이게 있어야 LLM 경로를 쓴다
CONSENT_PERSONAL_INFO = "personal_info"
CONSENT_AI_PROCESSING = "ai_processing"
CONSENT_TYPES = (CONSENT_PERSONAL_INFO, CONSENT_AI_PROCESSING)
CONSENT_SUBJECTS = ("self", "guardian")


def policy_version() -> str:
    """동의를 받을 때 보여 준 개인정보 처리방침 버전. 방침을 고치면 올리고, 동의 기록에 함께 남긴다."""
    return os.getenv("PRIVACY_POLICY_VERSION", "2026-11-07-draft").strip() or "2026-11-07-draft"


# --- 실명 → 별칭 --------------------------------------------------------------
#
# 원칙(4차 검증 뒤 다시 짠 규칙): 실명 가리기는 fail-closed다.
# - 예전에는 2음절 이름을 "앞에 글자가 붙지 않고, 뒤에 허용 목록(_TAIL_PIECES)의 조사·호칭이 올 때만" 가렸다.
#   허용 목록은 덧대도 끝이 없어서("민지언니가", "팀장민지가", "민지같은", "민지였구나" …) 매번 실명이 해외 LLM으로
#   나갔다. 그래서 목록 방식을 버리고, 등록 이름(공백을 뺀 꼴)이 본문 어디에 붙어 있든 부분 문자열로 가린다.
# - 그 대가로 이름과 글자가 같은 일반 낱말도 가려진다(이름이 '하나'면 "하나씩"이 "근로자 A씩"이 된다). 분해·그림
#   검색 품질이 조금 나빠지지만, 실명이 나가는 것보다 손해가 훨씬 작다. 사업주 화면에는 name_ambiguous로 알린다.
# - 비교는 textnorm의 정규화(NFC·보이지 않는 문자·결합 부호·문장부호 제거·NFKC·casefold·공백 무시)를 거친 글자로 한다.
# - 이 가리기가 놓친 것이 있어도, AI 하네스로 나가기 직전에 ai_gateway가 같은 규칙으로 한 번 더 검사해 막는다.

# 이름으로 보지 않는 값. 기본 이름 "근로자"까지 바꾸면 "근로자 휴게실" 같은 문장이 망가지고 별칭과도 섞인다.
_GENERIC_NAMES = {"근로자", "직원", "알바", "worker"}
# 등록할 수 있는 이름의 최소 길이(schemas.WorkerCreate). 한 글자 이름은 거의 모든 문장에 걸려 부분 문자열로
# 가릴 수 없다. 예전에 등록된 한 글자 이름은 '단독 낱말'로 쓰였을 때만 가리고 게이트도 그때 막는다.
MIN_NAME_LEN = 2
# 두 글자 성(복성). 3음절 이상 성명은 성을 뺀 이름("김민지" → "민지")도 가린다 — 현장에서는 성을 빼고 부르는 일이
# 많아("민지야", "민지 씨") 등록 성명만 가리면 이름이 그대로 나갔다(검증 지적).
_COMPOUND_SURNAMES = SURNAMES_2
_HANGUL_ONLY_RE = re.compile(r"^[가-힣]+$")
_CJK_ONLY_RE = re.compile(r"^[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]+$")
# 일반 낱말·수사와 글자가 같은 이름. 가리기는 다른 이름과 똑같이 부분 문자열로 한다. 이 목록은 (1) 사업주 화면
# 경고(WorkerOut.name_ambiguous)와 (2) 근로자 삭제 때 자동으로 지우지 않고 사업주 확인으로 돌리는 낱말에 쓴다
# (자동으로 지우면 "하나씩"이 "근로자씩"으로 영구히 바뀌었다 — 검증 지적).
COMMON_WORD_NAMES = frozenset({
    "하나", "한나", "보람", "나라", "슬기", "한결", "사랑", "기쁨", "다솜", "하늘", "바다", "누리",
    "가람", "나래", "다운", "마루", "새봄", "여름", "가을", "겨울", "소망", "은혜", "믿음", "소리",
    "노을", "구름", "바람", "이슬", "단비", "아름", "한빛", "빛나", "초롱", "미소", "진주", "보배",
    "우리", "다정", "행복", "희망", "평화", "자유", "정의", "한울", "새벽", "아침", "온유", "가온",
    "나리", "수정", "지혜", "용기", "마음", "한별", "은별", "별", "봄", "샘", "솔", "결", "빛",
    "참", "꽃", "다올", "새롬", "한솔", "푸름", "고운", "예쁨", "든솔", "단아", "현명", "성실",
    "지원", "정민", "민주", "이정표", "유리", "보석", "나무", "가방", "수박", "사과", "공주", "다인",
})
# 이름 조각을 나눌 때 괄호 안은 이름이 아니라 구별용 설명("김민지(주방)")으로 본다(textnorm.BRACKETED_RE).
_BRACKETED_RE = BRACKETED_RE

# 일반 낱말 '근로자'(기본 이름·별칭의 앞부분). 이름 키가 이 낱말의 일부('근로'·'로자')면 '근로자' 안에서 맞은 자리는
# 이름으로 보지 않는다. 예전에는 이름이 '로자'면 사업주가 쓴 "근로자 휴게실"이 "근근로자 A 휴게실"로 망가져 LLM에
# 갔고, LLM이 돌려준 '근로자'를 게이트가 실명으로 보고 막아 모든 단계가 폴백 그림이 됐다(5차 검증 라운드 3).
_GENERIC_WORD = "근로자"

# 한 글자 핵심 이름(예전 등록분: "민", "민(주방)", "민 B", "민 팀장")을 '사람을 가리킨 자리'로 보는 뒤따름.
# 한 글자는 부분 문자열로 가릴 수 없어(거의 모든 문장에 걸린다) 단독 낱말일 때만 가렸더니 "민이 컵을"·"민한테"처럼
# 조사가 붙은 꼴이 그대로 나갔다(5차 검증 라운드 3). 조사 목록 뒤에 낱말이 끝나야만 막던 규칙은 "민대리가"(직함이
# 목록에 없음)·"민한테로"(끝의 '로')·"민이랑같이"(띄어 쓰지 않음)를 놓쳤다(라운드 4-1). 그래서 두 갈래로 본다.
# - 두 글자 이상 조사·호칭·직함(_ONE_CHAR_LONG_TAILS): 뒤에 무엇이 붙든 이름 자리다("민한테로", "민대리가").
# - 한 글자 조사(_ONE_CHAR_SHORT_TAILS): 1~3개 이어진 뒤 낱말이 끝나거나 긴 조사가 오면 이름 자리다("민이 컵을",
#   "민도요"). "수도꼭지"의 '수'처럼 한 글자 조사 뒤에 다른 글자가 이어지는 낱말은 이름으로 보지 않는다.
_ONE_CHAR_LONG_TAILS = tuple(sorted({
    "에게", "에게서", "한테", "한테서", "께서", "이랑", "하고", "이야", "예요", "이에요", "이요", "처럼", "보다", "부터",
    "까지", "이나", "이네", "이는", "이도", "이가", "이를", "이랑", "이한테", "이에게", "이하고", "이와", "이고", "이지",
    "이었", "이였", "였", "으로", "이처럼", "이보다", "같이", "이랑은", "에게는", "한테는",
    "씨", "님", "쌤", "선생", "언니", "오빠", "누나", "형님", "누님", "이모", "삼촌", "고모", "선배", "후배", "막내",
    "대리", "과장", "팀장", "부장", "사장", "실장", "주임", "차장", "이사", "상무", "전무", "소장", "계장", "반장", "조장",
    "점장", "원장", "대표", "기사", "매니저", "매니져", "사원", "직원", "알바", "담당", "팀원", "셰프", "쉐프", "주방장",
    # 라운드 4-2: 목록에 없던 조사·호칭("민에겐", "민더러", "민조차", "민마저", "민이여")이 그대로 나갔다.
    "에겐", "한텐", "더러", "보고", "조차", "마저", "이여", "이시여", "께선", "께서는", "에게도", "한테도", "이라도",
    "라도", "이든", "이며", "이랑도", "이야말로", "야말로", "만큼", "마냥", "대로", "밖에", "이니까", "니까",
}, key=len, reverse=True))
_ONE_CHAR_SHORT_TAILS = frozenset({
    "이", "가", "은", "는", "을", "를", "의", "에", "께", "도", "만", "와", "과", "랑", "야", "아", "요", "나", "네", "로",
    "고", "형", "군", "양", "뿐", "여", "샘", "쌤", "님", "씨", "께", "께", "엔", "랑", "든", "며", "단",
})


def _is_jamo(ch: str) -> bool:
    cp = ord(ch)
    return 0x1100 <= cp <= 0x11FF or 0x3131 <= cp <= 0x318E or 0xFFA0 <= cp <= 0xFFDC

# 별칭 글자. 서로가 서로의 앞부분이 되지 않게(prefix-free) A..Y, 그다음 ZA..ZY, ZZA … 로 늘린다.
# 예전에는 A..Z 다음 AA, AB …를 써서 'A'가 'AB'의 앞부분이었다. mask가 "근로자 A B조"로 띄워 보내도 LLM이 공백을
# 빼고 "근로자 AB조"로 돌려주면 27번째 근로자의 실명으로 되돌아갔다(검증 지적).
_ALIAS_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXY"
# 본문의 별칭 모양: "근로자" + 공백? + 라틴 글자 덩어리(전각·소문자 포함) + (한 칸 + 라틴/숫자)?.
# 덩어리를 끝까지 읽어야 "근로자 AB"를 "근로자 A"로 잘못 읽지 않는다. 뒤의 한 칸은 mask가 넣은 경계 공백일 수 있다.
# "근로자"와 글자 사이에는 공백 말고도 LLM이 넣곤 하는 이음표("근로자-A", "근로자_A", "근로자·A")를 허용한다 — 이것을
# 못 읽으면 별칭이 그대로 저장됐다(검증 지적). 사업주가 그렇게 쓴 글도 같은 규칙으로 '사업주 글'로 모은다.
_ALIAS_SEP = r"(?:\s*[-‐‑‒–—_·－＿]\s*|\s*)"
_ALIAS_RE = re.compile(rf"근로자{_ALIAS_SEP}([A-Za-zＡ-Ｚａ-ｚ]+)( (?=[A-Za-z0-9Ａ-Ｚａ-ｚ０-９]))?")
# 본문에 이미 있는 별칭 모양의 글(사업주가 쓴 "근로자 A", 전각 "근로자 Ａ", 소문자 "근로자 a" 포함). NFKC 뒤에 찾는다.
_WRITTEN_ALIAS_RE = re.compile(rf"근로자{_ALIAS_SEP}([A-Za-z]+)(?![A-Za-z])")
_ASCII_ALNUM_RE = re.compile(r"[A-Za-z0-9]")
_ASCII_ALNUM_RUN_RE = re.compile(r"[A-Za-z0-9]+")
# 이름 바로 앞이 "근로자 + 라틴 글자"로 끝나는 꼴(_note_written 참고).
_SHAPE_BEFORE_NAME_RE = re.compile(rf"근로자{_ALIAS_SEP}([A-Za-z]+)$")


def _alias_code(i: int) -> str:
    """i번째 별칭 글자(prefix-free). 0 → A, 24 → Y, 25 → ZA, 49 → ZY, 50 → ZZA …"""
    prefix = ""
    while i >= len(_ALIAS_LETTERS):
        prefix += "Z"
        i -= len(_ALIAS_LETTERS)
    return prefix + _ALIAS_LETTERS[i]


def name_key(name: str) -> str:
    """비교용 이름 키(정규화 + 공백·문장부호 제거 + casefold). 가릴 대상이 아니면 빈 문자열."""
    key = fold(name or "")
    if not key or key in _GENERIC_NAMES:
        return ""
    return key


def given_name_keys(key: str) -> list[str]:
    """3음절 이상 한글 성명에서 성을 뺀 이름 키들(두 글자 이상만). 해당이 없으면 빈 목록.

    첫 두 글자가 복성 목록에 있어도 복성이라고 단정하지 않는다. "황보영"·"선우진"은 복성 황보·선우 + 외자일 수도,
    성 황·선 + 이름 "보영"·"우진"일 수도 있다(후자가 더 흔하다). 예전에는 늘 복성으로 보고 두 글자를 떼어, 남는
    이름이 한 글자라 아무것도 더 가리지 않았고 "보영씨가"가 그대로 나갔다(검증 지적). 그래서 두 가지로 모두 나눠
    본다 — 더 많이 가리는 쪽(fail-closed)이다.
    """
    if len(key) >= 3 and _CJK_ONLY_RE.match(key):
        # 한자로 쓴 3글자 이상 이름("李明浩")도 성을 뺀 이름("明浩")으로 부른다(라운드 5-1 — 한글 이름의 '민지'와 같다).
        return [key[1:]] if key[1:] not in _GENERIC_NAMES else []
    if len(key) < 3 or not _HANGUL_ONLY_RE.match(key):
        return []
    out: list[str] = []
    cands = [key[1:]]
    if key[:2] in _COMPOUND_SURNAMES:
        cands.append(key[2:])
    for given in cands:
        if len(given) >= MIN_NAME_LEN and given not in _GENERIC_NAMES and given not in out:
            out.append(given)
    return out


def given_name_key(key: str) -> str:
    """given_name_keys의 첫 키(옛 호출 호환). 해당이 없으면 빈 문자열."""
    keys = given_name_keys(key)
    return keys[0] if keys else ""


def _name_tokens(name: str) -> list[str]:
    """textnorm.name_tokens(옛 이름 호환)."""
    return name_tokens(name)


def name_part_keys(name: str) -> list[str]:
    return list(_name_part_keys(name or ""))


@lru_cache(maxsize=4096)
def _name_part_keys(name: str) -> tuple[str, ...]:
    """등록 이름 전체 키 말고도 가릴 조각 키들.

    - 이름 덩어리를 이어 붙인 모든 연속 구간(두 글자 이상): "John Smith" → john, smith / "김민지2"·"김민지 B"·
      "김민지(주방)" → 김민지 / "응우옌 반 안" → 응우옌, 반안, 응우옌반. 예전에는 전체 키만 가려 "John이", "김민지가"
      (등록 이름이 '김민지2'일 때)가 그대로 나갔다(검증 지적).
    - 3음절 이상 한글 덩어리는 성을 뺀 이름도 넣는다(김민지 → 민지).
    전체 키는 빼고 돌려준다.
    """
    full = name_key(name)
    tokens = [fold(t) for t in _name_tokens(name)]
    tokens = [t for t in tokens if t]
    keys: list[str] = []
    candidates = [full] if full else []
    for i in range(len(tokens)):
        for j in range(i + 1, len(tokens) + 1):
            candidates.append("".join(tokens[i:j]))
    for c in candidates:
        for k in (c, *given_name_keys(c)):
            if k and k != full and len(k) >= MIN_NAME_LEN and k not in _GENERIC_NAMES and k not in keys:
                keys.append(k)
    # 조사 줄임: 받침 없는 이름 끝 글자에 ㄴ·ㄹ 받침이 붙은 꼴("민지는" → "민진", "민지를" → "민질", "하나를" → "하날").
    # 이 꼴은 등록 이름과 글자가 달라 가리기·게이트를 함께 빠져나갔다(검증 지적). 같은 글자의 다른 낱말도 가려지지만
    # ("이나" → "이날") 더 많이 가리는 쪽을 택한다.
    for k in [full, *keys]:
        for v in contracted_variants(k):
            if v != full and v not in keys and v not in _GENERIC_NAMES:
                keys.append(v)
    # 'rn'이 든 라틴 이름은 'm'으로 쓴 꼴도 키로 둔다("Arnold" ↔ "Amold"). 본문 쪽은 textnorm.fold_variants가 'rn' → 'm'
    # 갈래를 따로 본다(라운드 4-1: "Srnith"가 Smith로 읽히는데 빠져나갔다).
    for k in [full, *keys]:
        v = rn_variant(k)
        if v and v != full and v not in keys and len(v) >= MIN_NAME_LEN and v not in _GENERIC_NAMES:
            keys.append(v)
    return tuple(keys)


_JONG_N, _JONG_L = 4, 8  # 한글 음절의 받침 번호: ㄴ, ㄹ


def contracted_variants(key: str) -> list[str]:
    """두 글자 이상 한글 키의 끝 글자가 받침이 없으면 ㄴ·ㄹ 받침을 붙인 꼴들. 아니면 빈 목록."""
    if len(key) < MIN_NAME_LEN or not _HANGUL_ONLY_RE.match(key):
        return []
    last = ord(key[-1]) - 0xAC00
    if last % 28:
        return []
    return [key[:-1] + chr(0xAC00 + last + j) for j in (_JONG_N, _JONG_L)]


def uncontracted(key: str) -> str:
    """contracted_variants의 반대: 끝 글자의 ㄴ·ㄹ 받침을 뗀 꼴(해당 없으면 key 그대로)."""
    if not key or not _HANGUL_ONLY_RE.match(key):
        return key
    last = ord(key[-1]) - 0xAC00
    if last % 28 in (_JONG_N, _JONG_L):
        return key[:-1] + chr(0xAC00 + last - last % 28)
    return key


def is_ambiguous_name(name: str) -> bool:
    """사업주 화면에 경고할 이름인지.

    - 일반 낱말과 같은 이름(또는 성을 뺀 이름·조각이 일반 낱말): 가리면 같은 글자의 낱말까지 가려져 AI 분해가
      어색해질 수 있다.
    - 예전에 등록된 한 글자 이름: 단독 낱말일 때만 가릴 수 있어 "민이 컵을"처럼 조사가 붙으면 나간다.
    - 숫자·괄호·한 글자 꼬리표가 붙은 이름("김민지2", "김민지(주방)", "김민지 B"): 사람들이 부르는 꼴과 등록 이름이
      달라, 조각("김민지", "민지")까지 가린다는 점과 구별용 꼬리표 대신 메모를 쓰라는 점을 알린다.
    """
    key = fold(name or "")
    if key in COMMON_WORD_NAMES or 0 < len(key) < MIN_NAME_LEN:
        return True
    if 0 < len(name_core(name or "")) < MIN_NAME_LEN or single_hangul_parts(name or ""):
        return True  # 예전에 등록된 한 글자 핵심 이름("민(주방)", "민 팀장") — 단독·조사 결합 자리만 가릴 수 있다
    if any(g in _OEJA_WARN_CHARS for g in oeja_given_parts(name or "")):
        # 외자 이름의 이름 글자가 흔한 말 꼴("나야"·"해야"·"가야"·"오이"·"나이")과 겹치면 그 꼴은 가리지 않는다
        # (oeja_name_spot). 성까지 붙여 부르도록 화면에서 알린다(라운드 5-1).
        return True
    if any(k in COMMON_WORD_NAMES for k in name_part_keys(name or "")):
        return True
    clean = clean_display_name(name)
    if re.search(r"[0-9０-９]", clean) or _BRACKETED_RE.search(clean):
        return True
    return any(len(t) == 1 for t in _name_tokens(name or "")) and len(_name_tokens(name or "")) > 1


def _generic_spans(folded: str) -> list[tuple[int, int]]:
    """비교 사본에서 일반 낱말 '근로자'가 차지한 범위들."""
    spans = []
    i = folded.find(_GENERIC_WORD)
    while i >= 0:
        spans.append((i, i + len(_GENERIC_WORD)))
        i = folded.find(_GENERIC_WORD, i + 1)
    return spans


def _inside_generic(spans: list[tuple[int, int]], s: int, e: int) -> bool:
    return any(gs <= s and e <= ge for gs, ge in spans)


def _occurs_as_name(folded: str, key: str, spans: list[tuple[int, int]]) -> bool:
    """key가 folded에 이름으로 나오는지. '근로자'의 일부인 키는 '근로자' 낱말 밖에서 나올 때만 이름으로 본다."""
    if key not in _GENERIC_WORD or not spans:
        return key in folded
    i = folded.find(key)
    while i >= 0:
        if not _inside_generic(spans, i, i + len(key)):
            return True
        i = folded.find(key, i + 1)
    return False


def _word_ends(clean: str, j: int) -> bool:
    return j >= len(clean) or not is_word_char(clean[j])


def one_char_name_spot(clean: str, i: int) -> bool:
    """clean[i]가 한 글자 이름으로 쓰인 자리인지.

    앞이 낱말 글자가 아니고(구분자 ㆍ·ー·ㅡ·一도 경계로 본다 — textnorm.is_word_char), 뒤가 (1) 낱말 끝, (2) 두 글자
    이상 조사·호칭·직함(뒤에 무엇이 붙든), (3) 한 글자 조사 1~3개 뒤 낱말 끝이나 (2) 중 하나면 이름 자리다.
    """
    if i > 0 and is_word_char(clean[i - 1]):
        return False
    j = i + 1
    if _word_ends(clean, j):
        return True
    # 이름 바로 뒤의 낱자모 덩어리("민ㅋㅋ", "민ㅎㅎ")는 웃음·말끝 표시라 낱말 끝으로 본다(라운드 4-2).
    if _is_jamo(clean[j]):
        return True
    # 이름 바로 뒤에 붙은 숫자·라틴 꼬리표 한 덩어리("민1 씨", "민B가")는 구별 표시다 — 그 뒤를 본다(라운드 4-1).
    k = j
    while k < len(clean) and unicodedata.normalize("NFKC", clean[k]).isdigit():
        k += 1
    tag = unicodedata.normalize("NFKC", clean[k]) if k == j and k < len(clean) else ""
    if tag.isascii() and tag.isalpha():
        k += 1
    if k > j:
        if _word_ends(clean, k):
            return True
        j = k
    # 지정사 '이다'와 그 받침 줄임(인·일·임·입)이 바로 붙은 자리는 뒤에 무엇이 오든 이름 자리다("민이면"·"민인데"·
    # "민이라서"·"민일까"·"민입니다"). 예전에는 한 글자 조사 '이' 뒤에 낱말이 끝나야만 이름으로 봐서 47가지 말끝 중
    # 28가지가 AI·Google TTS로 나갔다(5차 검증 라운드 5-1 f6_endings). 말끝을 목록으로 맞히지 않고 막는다(fail-closed).
    if clean[j] in _COPULA_HEADS:
        return True
    for _ in range(3):
        if any(clean.startswith(t, j) for t in _ONE_CHAR_LONG_TAILS):
            return True
        if j >= len(clean) or clean[j] not in _ONE_CHAR_SHORT_TAILS:
            return False
        j += 1
        if _word_ends(clean, j):
            return True
    return False


# 지정사 '이다'의 첫 글자와 받침 줄임꼴(인데·일까·임·입니다).
_COPULA_HEADS = frozenset("이인일임입")

# --- 외자 이름 글자(textnorm.oeja_given_parts)의 '사람을 부르는 좁은 자리' ---------------------------------------
# 왜: 외자 이름 글자는 흔한 낱말 글자인 경우가 많다(하늘 → '늘', 주원 → '원', 김한 → '한', 이수 → '수'). 한 글자 이름
# 규칙(단독 낱말·한 글자 조사)으로 보면 "늘 손을 씻어요"·"원을 그리며"·"솔로 바닥을"이 가려지고 지운 뒤에는 영구히
# 막혔다. 그래서 사람을 부를 때만 쓰는 꼴에서만 이름으로 본다(5차 검증 라운드 5-1).
# 사람을 부르는 호칭(앞에 공백 하나는 허용: "한 씨").
_OEJA_HONORIFICS = ("선생님", "씨", "님", "쌤")
# 호칭 '씨' 꼴이지만 다른 낱말("한 씨앗", "수 씨름")
_OEJA_NOT_HONORIFIC = ("씨앗", "씨름", "씨눈", "씨감자")
# 사람(유정물)에게만 붙는 조사와 이름 뒤에 붙여 부르는 직함·관계 낱말("솔대리님", "한팀장", "솔언니").
_OEJA_PERSON_TAILS = ("한테서", "에게서", "한테", "에게", "께서", "더러", "한텐", "에겐",
                      "선생", "선배", "후배", "언니", "오빠", "누나", "형님", "누님", "대리", "과장", "팀장", "부장",
                      "사장", "실장", "주임", "차장", "반장", "조장", "점장", "매니저", "매니져", "셰프", "쉐프")
# 지정사 받침 줄임 말끝(뒤에 무엇이 오든 이름 자리).
_OEJA_COPULA_TAILS = ("입니다", "입니까", "인데", "인지", "인가", "인걸", "인거", "인 거", "일까", "일 때", "일때",
                      "일 거", "일거")
# 'X아/X야' 호격이지만 흔한 말("가야 해요", "나야", "해야지", "우아,").
_OEJA_COMMON_VOCATIVE = frozenset({
    "가야", "나야", "이야", "내야", "해야", "와야", "사야", "자야", "타야", "차야", "파야", "서야", "세야", "제야", "줘야",
    "봐야", "둬야", "써야", "돼야", "되야", "하야", "오야", "다야", "거야", "뭐야", "어야", "여야", "그야", "너야", "저야",
    "게야", "개야", "보야", "주야", "지야", "기야", "시야", "우아", "아아", "자아", "와아", "하아", "오아", "좋아", "싫아",
})
# 지소사 'X이 + 글자'이지만 흔한 낱말("오이를", "나이가", "아이는", "사이에", "가이드", "보이는").
_OEJA_COMMON_I = frozenset({
    "오이", "나이", "아이", "사이", "차이", "가이", "하이", "보이", "소이", "마이", "파이", "타이", "바이", "와이", "자이",
    "모이", "고이", "노이", "데이", "레이", "세이", "케이", "제이", "베이", "메이", "웨이", "헤이", "이이", "누이", "꼬이",
    "괴이", "매이", "배이",
})
# 'X인/X일/X임' + 낱말 끝이지만 흔한 낱말("원인", "세일", "내일", "제일", "와인", "타일").
_OEJA_COMMON_COPULA = frozenset({
    "원인", "한인", "수일", "세일", "연인", "강인", "선인", "별일", "해일", "미인", "현인", "오일", "나인", "도인", "가인",
    "수인", "우인", "이인", "이일", "제일", "내일", "매일", "휴일", "평일", "주일", "당일", "전일", "금일", "익일", "시인",
    "타인", "본인", "개인", "노인", "부인", "여인", "군인", "성인", "일일", "만일", "동일", "단일", "유일", "통일", "생일",
    "기일", "신임", "책임", "주임", "후임", "전임", "담임", "선임", "소임", "해임", "재임", "후일", "사인", "와인", "라인",
    "파인", "마인", "나일", "타일", "세인", "기인", "고인", "모일", "하인", "보인", "조인", "요일", "월일", "대인", "소인",
    "거인", "애인", "지인", "친일", "반일", "항일", "택일", "국인", "외인", "진인", "범인", "확인", "승인", "부임", "사임",
    "연임", "중임", "초임", "상임", "적임", "퇴임", "구인", "오인",
})
# 혼자 쓰이거나 한 글자 조사가 붙어 흔히 쓰이는 낱말 글자(명사·수사·관형형·부사·조사). 외자 이름 글자가 이 표에 '없으면'
# 좁은 자리 말고도 한 글자 이름의 넓은 자리(단독 낱말, "훈이 컵을"·"훈은"·"휘가"·"뷁도" — one_char_name_spot)에서도
# 이름으로 본다. 왜: 좁은 자리만 보니 가장 흔한 부름꼴인 '이름 + 주격·보조사'가 등록 중에도 삭제 뒤에도 AI·Google TTS로
# 나갔다(5차 검증 라운드 5-2 v1_oeja·n6_oeja — 박훈·이준·최휘·박뷁). 흔한 낱말 글자(솔·늘·원·별·한 …)만 좁은 자리로
# 두어 "솔로 바닥을"·"늘 손을"·"원을 그리며"가 가려지지 않게 한다. 표에 빠진 글자는 더 가리는 쪽으로 틀린다.
_OEJA_COMMON_CHARS = frozenset(
    # 라운드 5-1 오탐 사례·흔한 두 글자 이름 끝 글자
    "솔늘원별한수우도오가세두봄선강빛결비해나라리영샘형양군님씨쌤지정연성상순란빈윤찬균"
    # 조사·대명사·흔한 한 글자 낱말(textnorm 쪽 _HIGH_COLLISION_1 포함)
    "이그저너더또제내네은는을를의에와과로만야요고며든단뿐여엔"
    # 일·물건·몸·때·곳 명사
    "물불밥국떡빵술꿀잼면쌀콩팥파무배감귤밤낮땅산길집방층줄표돈값일말글책펜판틀끈실천솜털색맛향힘꿈맘복운덕꽃잎풀돌흙"
    "열점칸홀팀반조관동호차탑창문벽틈턱병캔팩통함망철금쇠못핀링볼공캡탭키폰앱잔솥팬칼체삽손발등목팔혀피땀숨잠죽짐끝"
    "개장벌대분초시날달년월주번곳쪽앞뒤옆위밑안밖속눈코귀입몸옷컵김박최하미기사자거게재새매채래태보소모노토포부구누투후"
    "유치티히왜곧막딱쭉꽉쏙툭꾹확싹쓱척탁휙꼭좀다잘못참왕신"
    # 한 글자 관형형·동사 꼴("큰 상자", "찬 물", "빈 칸"). '준'(준 컵)은 넣지 않는다 — 흔한 외자 이름(이준)이라
    # 이름을 놓치는 것보다 "어제 준 컵"을 더 가리는 쪽을 택한다.
    "본간온산쓴든난큰긴센된할갈올볼쓸들될쉴걸낸낼둔둘찰탈살"
)


def oeja_broad(key: str) -> bool:
    """외자 이름 글자 key를 넓은 자리(one_char_name_spot)에서도 이름으로 볼지 — 흔한 낱말 글자가 아니면 True."""
    return len(key) == 1 and key not in _OEJA_COMMON_CHARS


def oeja_spot(clean: str, i: int, key: str, hi: int | None = None) -> bool:
    """clean[i](외자 이름 글자 key)가 이름 자리인지: 좁은 자리, 또는 흔한 낱말 글자가 아니면 넓은 자리도.

    hi: 넓은 자리 판정에서 뒤를 어디까지 볼지(다음 이름 자리 — NameMatcher.find_keys와 같은 경계).
    """
    if oeja_name_spot(clean, i):
        return True
    if not oeja_broad(key):
        return False
    return one_char_name_spot(clean[:hi] if hi is not None else clean, i)


# 화면 경고: 이름 글자가 위 흔한 말 꼴(호격·지소사)의 첫 글자면, 그 꼴로 부른 이름은 가리지 않으므로 성까지 붙여
# 부르도록 알린다(is_ambiguous_name).
_OEJA_WARN_CHARS = frozenset(w[0] for w in _OEJA_COMMON_VOCATIVE | _OEJA_COMMON_I)


def _is_syllable_char(ch: str) -> bool:
    return "가" <= ch <= "힣"


def oeja_name_spot(clean: str, i: int) -> bool:
    """clean[i](외자 이름 글자)가 사람을 부르는 좁은 자리인지. 가리기·현재 이름 게이트·묘비 게이트가 같이 쓴다.

    앞이 낱말 글자가 아니고, 뒤가 다음 중 하나면 이름 자리다.
    - 호격 'X아/X야' 뒤 낱말 끝("솔아, 컵을", "한아!") — 흔한 말("가야 해요", "우아,")은 뺀다.
    - 지소사 'X이' 뒤에 한글이 붙은 꼴("한이가", "솔이면", "솔이라서", "솔이랑", "수이한테") — "오이를"·"나이가"는 뺀다.
    - 호칭("한 씨", "솔씨", "솔님", "뷁 선생님"), 사람 조사("솔한테", "뷁에게", "솔께서").
    - 지정사 받침 줄임("솔인데", "솔일까", "솔입니다"), 'X인/X일/X임' 뒤 낱말 끝("솔인 사람") — "원인"·"세일"은 뺀다.
    단독 낱말("늘 손을", "솔!")과 명사 뒤에 흔한 한 글자 조사(을·이·에·로·은·는·도·의)가 붙은 꼴은 이름으로 보지 않는다.
    """
    if i > 0 and is_word_char(clean[i - 1]):
        return False
    x = clean[i]
    # 이름 글자와 말끝 사이·말끝 글자 사이에 낀 구분자(ㆍ ー · - ʰ ¹ 이모지 …)는 건너뛰고 본다("솔ㆍ이가", "솔-아,",
    # "솔이ㆍ면"). 띄어쓰기와 문장부호는 그대로 둔다 — "솔, 이가"는 이름 자리로 보지 않는다(라운드 5-1 f5_onechar).
    tail = "".join(ch for ch in clean[i + 1:i + 24] if not _oeja_skippable(ch))
    if not tail:
        return False
    c = tail[0]
    k = 1 if c == " " and len(tail) > 1 else 0
    for h in _OEJA_HONORIFICS:
        if tail.startswith(h, k) and not any(tail.startswith(w, k) for w in _OEJA_NOT_HONORIFIC):
            return True
    if c in "아야" and _word_ends(tail, 1) and x + c not in _OEJA_COMMON_VOCATIVE:
        return True
    if c == "이" and len(tail) > 1 and _is_syllable_char(tail[1]) and x + c not in _OEJA_COMMON_I:
        return True
    if any(tail.startswith(t) for t in _OEJA_PERSON_TAILS + _OEJA_COPULA_TAILS):
        return True
    if c in "인일임" and _word_ends(tail, 1) and x + c not in _OEJA_COMMON_COPULA:
        return True
    return False


# 좁은 자리 판정에서 '띄어쓰기·문장부호'로 남겨 두는 글자(이 밖의 낱말 글자가 아닌 글자는 구분자로 보고 건너뛴다).
_OEJA_KEEP_PUNCT = frozenset(",.!?;:~…'\"()[]{}<>「」『』“”‘’、。，．！？")


def _oeja_skippable(ch: str) -> bool:
    return not ch.isspace() and ch not in _OEJA_KEEP_PUNCT and not is_word_char(ch)


class _Person:
    __slots__ = ("label", "display", "worker_id")

    def __init__(self, label: int, display: str, worker_id: str | None):
        self.label = label
        self.display = display
        self.worker_id = worker_id


class NameMatcher:
    """정규화된 본문에서 등록 이름이 나온 자리를 찾는다(가리기·게이트·삭제 시 지우기가 함께 쓴다).

    people: [(worker_id 또는 None, [현재 이름, 옛 이름 …]), …] — 한 사람의 이름들은 같은 label로 묶인다.
    같은 키를 여러 사람이 가지면 먼저 등록된 사람 것으로 본다. 전체 이름 키가 조각 키보다 우선한다.
    """

    def __init__(self, people: list[tuple[str | None, list[str]]]):
        self.people: list[_Person] = []
        self.full_keys: dict[str, int] = {}     # 등록·과거 이름 전체
        part_keys: dict[str, int] = {}          # 성을 뺀 이름·이름 조각
        self.single_keys: dict[str, int] = {}   # 예전에 등록된 한 글자 이름(단독 낱말로만 찾는다)
        self.oeja_keys: dict[str, int] = {}     # 외자 이름 글자("김솔"의 '솔' — 사람을 부르는 좁은 자리만, oeja_name_spot)
        self.names_of: dict[int, list[str]] = {}
        self._split_cache: dict[frozenset, tuple[NameMatcher, NameMatcher]] = {}
        for worker_id, names in people:
            names = [n for n in names if n is not None]
            label = len(self.people)
            self.names_of[label] = names
            self.people.append(_Person(label, clean_display_name(names[0]) if names else "", worker_id))
            for name in names:
                key = name_key(name)
                if not key:
                    continue
                if len(key) < MIN_NAME_LEN:
                    self.single_keys.setdefault(key, label)
                    continue
                self.full_keys.setdefault(key, label)
                for part in name_part_keys(name):
                    part_keys.setdefault(part, label)
                # 핵심이 한 글자인 예전 이름("민(주방)", "민1", "민 B")은 전체 키("민주방")만으로는 사람들이 부르는
                # "민"을 못 찾는다. 그 한 글자를 단독·조사 결합 자리에서 찾는다(5차 검증 라운드 3).
                core = name_core(name)
                if len(core) == 1 and core not in _GENERIC_NAMES:
                    self.single_keys.setdefault(core, label)
                # "민 팀장"·"민AB"·"Lee 민"처럼 핵심은 두 글자 이상이지만 사람들이 부르는 조각이 한 글자인 예전 이름,
                # "응우옌 반 안"처럼 한 글자 조각이 따로 불리는 이름도 그 한 글자를 같은 규칙으로 찾는다(라운드 4-1 —
                # 앞의 꼴은 이제 schemas가 등록을 거절한다).
                for part in single_hangul_parts(name):
                    if part not in _GENERIC_NAMES:
                        self.single_keys.setdefault(part, label)
                for part in oeja_given_parts(name):
                    self.oeja_keys.setdefault(part, label)
        # 조각 키는 다른 사람의 등록 이름과 같으면 그 사람 것으로 둔다(등록 이름이 우선).
        self.keys = dict(self.full_keys)
        for k, label in part_keys.items():
            self.keys.setdefault(k, label)
        # 긴 것부터 맞춰야 "김근로"와 "김근"이 함께 있을 때 짧은 쪽이 긴 이름의 일부를 먼저 먹지 않는다.
        self._re = (re.compile("|".join(re.escape(k) for k in sorted(self.keys, key=len, reverse=True)))
                    if self.keys else None)

    def find_keys(self, clean: str) -> list[tuple[int, int, int, str]]:
        """clean(textnorm.clean_text 결과)에서 (시작, 끝, label, 맞은 키) 목록. 겹치지 않고 앞에서부터 정렬돼 있다."""
        spans: list[tuple[int, int, int, str]] = []
        if self._re is not None:
            # 낱자모가 있으면 받침 자리가 애매한 두 갈래(textnorm.fold_variants)를 모두 본다. 겹친 범위는 아래에서 합친다.
            for folded, idx, ends in fold_variants(clean):
                generic = _generic_spans(folded)
                for m in self._re.finditer(folded):
                    if m.group(0) in _GENERIC_WORD and _inside_generic(generic, m.start(), m.end()):
                        continue  # 일반 낱말 '근로자' 안의 '근로'·'로자'는 이름이 아니다
                    end = ends[m.end() - 1]
                    # 이름 끝 글자에 붙은 결합 부호("John⃝")는 그 글자의 일부다. 범위에 넣어야 별칭 뒤에 남지 않는다.
                    while end < len(clean) and unicodedata.category(clean[end]) in ("Mn", "Me"):
                        end += 1
                    spans.append((idx[m.start()], end, self.keys[m.group(0)], m.group(0)))
        if self.single_keys or self.oeja_keys:
            # 바로 앞뒤가 다른 이름 자리면 그 경계를 낱말 경계로 본다. 왜: 가린 뒤에는 그 이름이 별칭이 되고, 게이트는
            # 별칭 자리에서 글을 끊어 본다(leaks의 blank). 원문 "연지동"(이름 '연지', 외자 이름 '이동'의 '동')에서
            # 가리기는 '동' 앞이 글자라 두었는데, 게이트는 "근로자 A" 뒤의 '동'을 단독 낱말로 보아 막았다(라운드 4-3 —
            # 가리기와 게이트의 경계가 어긋남). 같은 경계로 보아 가린다(fail-closed).
            name_starts = {s for s, _, _, _ in spans}
            name_ends = {e for _, e, _, _ in spans}
            for i, ch in enumerate(clean):
                key = fold_char(ch)
                broad = self.single_keys.get(key)
                narrow = self.oeja_keys.get(key)
                if broad is None and narrow is None:
                    continue
                lo = i if i in name_ends else 0
                hi = i + 1 if i + 1 in name_starts else len(clean)
                if broad is not None and one_char_name_spot(clean[lo:hi], i - lo):
                    spans.append((i, i + 1, broad, key))
                elif narrow is not None and oeja_spot(clean[lo:], i - lo, key, hi - lo):
                    # 좁은 자리는 뒤따르는 말끝을 봐야 하므로 다음 이름 자리에서 끊지 않는다("솔이민지가"의 '솔').
                    # 흔한 낱말 글자가 아닌 이름 글자("훈"·"뷁")는 넓은 자리도 본다(oeja_spot — 라운드 5-2).
                    spans.append((i, i + 1, narrow, key))
        spans.sort()
        merged: list[tuple[int, int, int, str]] = []
        for s, e, label, key in spans:
            # 글자 하나가 여러 글자로 펼쳐지는 호환 문자(예: '㈜')에서는 두 범위가 같은 원문 글자를 나눠 가질 수
            # 있다. 겹치면 앞 범위를 늘려 하나로 가린다(fail-closed).
            if merged and s < merged[-1][1]:
                ps, pe, pl, pk = merged[-1]
                merged[-1] = (ps, max(pe, e), pl, pk)
            else:
                merged.append((s, e, label, key))
        return merged

    def split(self, labels: set[int]) -> tuple["NameMatcher", "NameMatcher"]:
        """(labels 사람들만 담은 matcher, 나머지 사람들만 담은 matcher). 근로자 삭제 때 겹친 이름을 따로 찾는 데 쓴다."""
        k = frozenset(labels)
        if k not in self._split_cache:
            own = [(p.worker_id, self.names_of.get(p.label, [])) for p in self.people if p.label in k]
            rest = [(p.worker_id, self.names_of.get(p.label, [])) for p in self.people if p.label not in k]
            self._split_cache[k] = (NameMatcher(own), NameMatcher(rest))
        return self._split_cache[k]

    def find(self, clean: str) -> list[tuple[int, int, int]]:
        return [(s, e, label) for s, e, label, _ in self.find_keys(clean)]

    def leaks(self, text: str, blank: re.Pattern | None = None) -> set[int]:
        """최종 게이트용: text에 등록·과거 이름, 그 조각(성을 뺀 이름 포함), 단독 한 글자 이름이 남아 있으면 그 label들.

        가리기와 같은 키를 모두 본다 — 예전에는 전체 키만 봐서 조각("John", "민지" — 등록 이름 '김민지2')이 가리기와
        게이트를 함께 빠져나갔다(검증 지적).
        blank: 이번 요청에서 만든 별칭. 별칭 "근로자 A" 자체가 이름 키를 품는 경우(이름이 '로자'·'근로')에 별칭
        때문에 막히지 않게, 별칭 자리에서 글을 끊어 조각마다 따로 본다(앞뒤 글자가 이어 붙어 새 이름이 생기지 않게).
        """
        clean = clean_text(text)
        pieces = blank.split(clean) if blank is not None else [clean]
        found: set[int] = set()
        for piece in pieces:
            if self.keys:
                for folded, _, _ in fold_variants(piece, gate=True):
                    generic = _generic_spans(folded)
                    found.update(label for key, label in self.keys.items() if _occurs_as_name(folded, key, generic))
            if self.single_keys or self.oeja_keys:
                found.update(label for s, e, label, key in self.find_keys(piece)
                             if e - s == 1 and (key in self.single_keys or key in self.oeja_keys))
        return found


def deleted_name_keys(names: Iterable[str]) -> set[str]:
    """삭제할 근로자의 이름들(현재·옛 이름)에서 묘비로 남길 비교 사본 키들 — 가리기가 쓰던 키 전부.

    전체 이름 키, 성을 뺀 이름, 이름 조각(띄어 쓴 부분·숫자·괄호 꼬리표를 뗀 꼴), 조사 줄임꼴, 한 글자 핵심 이름.
    """
    keys: set[str] = set()
    for name in names:
        if not name:
            continue
        key = name_key(name)
        if key:
            keys.add(key)
        keys.update(name_part_keys(name))
        core = name_core(name)
        if len(core) == 1 and core not in _GENERIC_NAMES:
            keys.add(core)
        keys.update(single_hangul_parts(name))
        # 외자 이름 글자는 좁은 자리 규칙으로만 대조하도록 종류를 붙여 둔다(묘비 행의 HMAC 재료에 태그가 들어간다).
        keys.update(_OEJA_TAG + g for g in oeja_given_parts(name))
    return {k for k in keys if k and k not in _GENERIC_NAMES}


# 묘비 키의 종류 태그: 외자 이름 글자(좁은 자리 규칙 — oeja_name_spot). 키 자체에는 NUL이 들어갈 수 없어 다른 키의
# HMAC과 겹치지 않는다. key_len은 1로 저장한다. 왜: 종류 없이 한 글자 키로 두면 묘비 게이트와 needs_review가 넓은 규칙
# (단독 낱말·한 글자 조사)으로 봐서, 지운 '하늘'의 '늘' 때문에 "늘 손을 씻어요"가 영구히 막혔다(라운드 5-1).
_OEJA_TAG = "\x00oeja:"


def is_oeja_key(key: str) -> bool:
    return key.startswith(_OEJA_TAG)


def plain_key(key: str) -> str:
    """묘비 키에서 종류 태그를 뗀 글자(평문 키 — 요청 안에서만 쓴다)."""
    return key[len(_OEJA_TAG):] if key.startswith(_OEJA_TAG) else key


# 묘비 키 앞 두 글자 HMAC의 입력 접두. 키 자체에는 NUL이 들어갈 수 없어 전체 키 HMAC과 겹치지 않는다.
_PREFIX_TAG = "\x00prefix:"
_PREFIX_LEN = MIN_NAME_LEN


def _prefix_material(key: str) -> str:
    return _PREFIX_TAG + key[:_PREFIX_LEN]


# 묘비 키 세대 확인값: 같은 hasher로 고정 문자열을 해시해 key_len=0 행으로 남긴다(이름 키는 길이 1 이상이고 NUL을 담을 수
# 없어 겹치지 않는다). 왜: JOBCARD_SECRET를 바꾸면 묘비 HMAC이 더 맞지 않아, 삭제된 근로자 이름이 AI·Google TTS로
# 그대로 나갔다(fail-open — 5차 검증 라운드 4-2 rotate.py). 확인값이 지금 시크릿과 어긋나면 그 사업장의 묘비를
# '낡음(stale)'으로 보고 모든 글을 걸린 것으로 친다(fail-closed) — AI·TTS가 꺼지고 운영 경고를 남긴다.
_KEYCHECK_MATERIAL = "\x00keycheck"
_KEYCHECK_LEN = 0
_stale_warned: set[str] = set()


class DeletedNames:
    """한 사업장의 삭제된 근로자 이름 묘비(HMAC 집합)와 그 대조.

    hit(obj): obj(dict/list 안의 모든 문자열)를 비교 사본으로 접은 뒤, 글의 각 위치에서 앞 두 글자 HMAC을 계산해 묘비의
    key_prefix와 맞는 자리에서만 그 접두를 가진 키 길이들의 부분 문자열 HMAC을 대조한다. 길이 1(예전 한 글자 이름)은
    단독 낱말·조사 결합 자리만 본다(one_char_name_spot).
    - 평문 이름 없이도 삭제된 이름을 알아본다. 해시는 사업장마다 다르다(auth.deleted_name_hasher).
    - 일반 낱말 '근로자' 안의 글자와 이번 요청에서 만든 별칭 자리는 보지 않는다(NameMatcher.leaks와 같은 경계).
    - 비용: 예전에는 (키 길이 종류 수 × 글자 수)번 HMAC이라, 긴 라틴 이름 300개(길이 38종)를 지운 사업장에서 3만 자
      코칭 페이로드 하나에 20초가 걸렸다(라운드 4-1). 이제 글자 수만큼의 두 글자 HMAC(같은 두 글자는 한 번) + 맞은
      자리의 대조뿐이다. key_prefix가 없는 예전 행의 길이만 예전처럼 전체를 훑는다.
    """

    def __init__(self, employer_id: str, rows: Iterable[tuple]):
        self.employer_id = employer_id
        self.hashes: set[bytes] = set()
        self.lens: set[int] = set()
        self._by_prefix: dict[bytes, set[int]] = {}
        self._unindexed: set[int] = set()  # key_prefix가 없는 예전 행의 키 길이(2 이상)
        checks: set[str] = set()
        for row in rows:
            key_len, key_hmac = row[0], row[1]
            key_prefix = row[2] if len(row) > 2 else None
            if key_len == _KEYCHECK_LEN:
                checks.add(str(key_hmac))
                continue
            try:
                self.hashes.add(bytes.fromhex(key_hmac))
                n = int(key_len)
            except (TypeError, ValueError):
                continue
            self.lens.add(n)
            if n < MIN_NAME_LEN:
                continue
            try:
                self._by_prefix.setdefault(bytes.fromhex(key_prefix), set()).add(n)
            except (TypeError, ValueError):
                self._unindexed.add(n)
        self._hasher = None
        # 지금 시크릿으로 만든 값과 다른 확인값이 하나라도 있으면 묘비가 낡았다(시크릿 교체). 교체 뒤 새로 지운 근로자 때문에
        # 새 확인값이 더해져도 옛 묘비는 여전히 대조할 수 없으므로 낡은 채로 둔다(운영자가 manage.py
        # forget-stale-deleted-names로 정리할 때까지). 확인값이 없는 예전 묘비는 판정할 수 없어 맞는 것으로 둔다(이 기능
        # 전에 만든 개발용 DB뿐이다 — 다음 삭제 때 확인값이 붙는다).
        self.stale = bool(checks) and bool(self.hashes) and any(
            c != DeletedNames.keycheck(employer_id) for c in checks)
        if self.stale and employer_id not in _stale_warned:
            _stale_warned.add(employer_id)
            logger.warning("삭제된 근로자 이름 묘비가 지금 JOBCARD_SECRET과 맞지 않습니다(시크릿 교체). employer_id=%s — "
                           "이 사업장의 AI·Google TTS를 끕니다(docs/security/secrets.md 3절).", employer_id)
        self._memo: dict[str, bool] = {}
        # 같은 부분 문자열의 HMAC은 한 번만 계산한다. 크기를 넘으면 오래된 것부터 버린다(LRU) — 예전에는 20만 개에서
        # 더 담지 않아, 캐시가 찬 뒤에는 모든 부분 문자열을 다시 해시했다.
        self._digest = lru_cache(maxsize=200_000)(self._digest_uncached)

    @staticmethod
    def rows_for(employer_id: str, keys: Iterable[str]) -> list[tuple[int, str, str | None]]:
        """평문 키들 → (key_len, key_hmac, key_prefix) 행. 저장(record_deleted_names)·검사용 생성이 같은 규칙을 쓴다."""
        digest = deleted_name_hasher(employer_id)
        out = []
        for k in sorted(keys):
            if is_oeja_key(k):
                out.append((len(plain_key(k)), digest(k).hex(), None))  # 외자 이름 글자: 태그를 넣은 HMAC, 길이 1
                continue
            out.append((len(k), digest(k).hex(), digest(_prefix_material(k)).hex() if len(k) >= MIN_NAME_LEN else None))
        return out

    @staticmethod
    def keycheck(employer_id: str) -> str:
        """이 사업장 묘비 키 세대의 확인값(지금 시크릿 기준)."""
        return deleted_name_hasher(employer_id)(_KEYCHECK_MATERIAL).hex()

    @classmethod
    def from_names(cls, employer_id: str, names: Iterable[str]) -> "DeletedNames":
        """평문 이름에서 바로 만든다(테스트·삭제 직전 계산용). 저장은 record_deleted_names가 한다."""
        return cls(employer_id, cls.rows_for(employer_id, deleted_name_keys(names)))

    def __bool__(self) -> bool:
        return bool(self.hashes)

    def hit_ranges(self, clean: str) -> list[tuple[int, int]]:
        """clean(textnorm.clean_text 결과)에서 묘비 키와 맞은 자리들(clean 기준 [시작, 끝)). 가리기 전 원문 대조용.

        Pseudonymizer.mask가 '현재 근로자 이름 조각을 품은 더 긴 삭제 이름'("박나라" — 남은 근로자 최나라의 '나라'가 먼저
        가려져 묘비가 못 보던 꼴)을 찾는 데 쓴다.
        """
        out: list[tuple[int, int]] = []
        if not self.hashes or not clean:
            return out
        for folded, idx, ends in fold_variants(clean, gate=True):
            if len(folded) < MIN_NAME_LEN:
                continue
            generic = _generic_spans(folded)
            cands: list[tuple[int, set[int]]] = []
            if self._by_prefix:
                for i in range(len(folded) - _PREFIX_LEN + 1):
                    lens = self._by_prefix.get(self._digest(_PREFIX_TAG + folded[i:i + _PREFIX_LEN]))
                    if lens:
                        cands.append((i, lens))
            if self._unindexed:
                cands.extend((i, self._unindexed) for i in range(len(folded)))
            for i, lens in cands:
                for n in lens:
                    if self._match_at(folded, generic, i, n):
                        out.append((idx[i], ends[i + n - 1]))
        if 1 in self.lens:
            for i in range(len(clean)):
                if self._single_at(clean, i):
                    out.append((i, i + 1))
        return out

    def _single_at(self, clean: str, i: int) -> bool:
        """clean[i]가 묘비의 한 글자 키(넓은 규칙)나 외자 이름 글자 키(좁은 규칙)와 맞는 이름 자리인지."""
        key = fold_char(clean[i])
        if len(key) != 1:
            return False
        if one_char_name_spot(clean, i) and self._digest(key) in self.hashes:
            return True
        # 외자 이름 글자: 흔한 낱말 글자가 아니면 넓은 자리도 본다(oeja_spot). 대조 시점에 판정하므로 이 규칙 전에 만든
        # 묘비 행(태그 HMAC)에도 그대로 적용된다(라운드 5-2).
        return oeja_spot(clean, i, key) and self._digest(_OEJA_TAG + key) in self.hashes

    def _digest_uncached(self, sub: str) -> bytes:
        if self._hasher is None:
            self._hasher = deleted_name_hasher(self.employer_id)
        return self._hasher(sub)

    def _hit_piece(self, piece: str) -> bool:
        # 받침 자리가 애매한 낱자모·'rn'은 여러 갈래(textnorm.fold_variants)를 모두 대조한다.
        return (any(self._hit_folded(folded) for folded, _, _ in fold_variants(piece, gate=True))
                or self._hit_single(piece))

    def _match_at(self, folded: str, generic: list[tuple[int, int]], i: int, n: int) -> bool:
        if i + n > len(folded):
            return False
        sub = folded[i:i + n]
        if generic and sub in _GENERIC_WORD and _inside_generic(generic, i, i + n):
            return False
        return self._digest(sub) in self.hashes

    def _hit_folded(self, folded: str) -> bool:
        if len(folded) < MIN_NAME_LEN:
            return False
        generic = _generic_spans(folded)
        if self._by_prefix:
            for i in range(len(folded) - _PREFIX_LEN + 1):
                lens = self._by_prefix.get(self._digest(_PREFIX_TAG + folded[i:i + _PREFIX_LEN]))
                if lens and any(self._match_at(folded, generic, i, n) for n in lens):
                    return True
        for n in sorted(self._unindexed):
            seen: set[str] = set()
            for i in range(len(folded) - n + 1):
                sub = folded[i:i + n]
                if sub in seen:
                    continue
                seen.add(sub)
                if self._match_at(folded, generic, i, n):
                    return True
        return False

    def _hit_single(self, piece: str) -> bool:
        if 1 in self.lens:
            for i in range(len(piece)):
                if self._single_at(piece, i):
                    return True
        return False

    def hit_text(self, text: str, blank: re.Pattern | None = None) -> bool:
        if not self.hashes or not text:
            return False
        if self.stale:
            return bool(text.strip())  # 시크릿 교체로 대조할 수 없다 — 모든 글을 걸린 것으로 본다(fail-closed)
        memo_key = text if blank is None else f"{blank.pattern}\x00{text}"
        cached = self._memo.get(memo_key)
        if cached is not None:
            return cached
        clean = clean_text(text)
        pieces = blank.split(clean) if blank is not None else [clean]
        result = any(self._hit_piece(piece) for piece in pieces)
        if len(self._memo) >= 10_000:
            self._memo.clear()
        self._memo[memo_key] = result
        return result

    def hit(self, obj: Any, blank: re.Pattern | None = None) -> bool:
        if not self.hashes:
            return False
        found = False

        def _check(t: str) -> str:
            nonlocal found
            if not found and self.hit_text(t, blank):
                found = True
            return t

        _walk(obj, _check)
        return found


def load_deleted_names(db: Session, employer_id: str) -> DeletedNames:
    rows = db.execute(select(DeletedNameKey.key_len, DeletedNameKey.key_hmac, DeletedNameKey.key_prefix)
                      .where(DeletedNameKey.employer_id == employer_id)).all()
    return DeletedNames(employer_id, rows)


def record_deleted_names(db: Session, employer_id: str, names: Iterable[str]) -> set[str]:
    """삭제할 근로자의 이름 키들을 묘비로 남긴다(평문 없이 HMAC만). 이미 있는 키는 건너뛴다. 커밋은 호출한 쪽이 한다.

    돌려주는 것: 이번 근로자의 묘비 키(평문, 이 요청 안에서만 쓴다) — 근로자 삭제가 플래그를 다시 매길 때 '새로 생긴
    키가 든 글'만 다시 보도록(_flag_deleted_names). 저장하지 않는다.
    """
    keys = deleted_name_keys(names)
    have = set(db.scalars(select(DeletedNameKey.key_hmac).where(DeletedNameKey.employer_id == employer_id)).all())
    check = DeletedNames.keycheck(employer_id)
    if check not in have:
        # 묘비 키 세대 확인값(시크릿 교체를 알아보는 데 쓴다 — _KEYCHECK_MATERIAL 참고). 사업장마다 한 행.
        have.add(check)
        db.add(DeletedNameKey(employer_id=employer_id, key_len=_KEYCHECK_LEN, key_hmac=check, key_prefix=None,
                              key_gen=check))
    for key_len, h, prefix in DeletedNames.rows_for(employer_id, keys):
        if h in have:
            continue
        have.add(h)
        # key_gen: 이 행을 만든 시크릿 세대. 시크릿 교체 뒤 forget이 이 세대의 행은 남긴다(manage.py).
        db.add(DeletedNameKey(employer_id=employer_id, key_len=key_len, key_hmac=h, key_prefix=prefix,
                              key_gen=check))
    return keys


# 접기 갈래(textnorm.fold_variants gate=True)가 원문에 없던 글자를 만들 수 있는 경우: 'rn' → m, leetspeak(5·4·3·7·!·|
# → s·a·e·t·l). 미리 거르기(keys_may_occur)는 이 글자들을 늘 있는 것으로 본다.
_VARIANT_MADE_CHARS = frozenset("msaetlbg")  # b·g: leetspeak 8·9(라운드 5-2)


def keys_may_occur(obj: Any, keys: Iterable[str]) -> bool:
    """obj(문자열·dict·list)의 어떤 글에 keys(묘비 평문 키 — 종류 태그 포함 가능)의 글자가 모두 들어 있을 수 있는지.

    근로자 삭제 때 플래그를 다시 매기기 전에 거르는 데 쓴다(필요 조건만 본다 — False면 그 키가 그 글에 있을 수 없다).
    왜: 모든 직무·단계를 현재 명단으로 가린 뒤 묘비와 대조하느라 직무 300개 사업장에서 삭제 한 번이 8~10초 걸렸고,
    그동안 다른 사업장의 쓰기가 'database is locked'로 실패했다(5차 검증 라운드 5-1 p_delperf·p_lock).
    낱자모가 든 글(받침 조합이 갈래마다 다르다)은 거르지 않는다(늘 True).
    """
    plain = [set(plain_key(k)) for k in keys if k]
    if not plain:
        return False
    found = False

    def _check(t: str) -> str:
        nonlocal found
        if found or not t:
            return t
        chars: set[str] = set(_VARIANT_MADE_CHARS)
        # 글자 집합만 보면 되므로 서로 다른 글자만 접는다. 보이지 않는 글자는 fold_char가 지우고, NFD 한글은 낱자모로
        # 접혀 아래에서 거르지 않는 쪽(True)으로 간다 — clean_text(NFC)를 거치지 않아도 결과가 같다.
        for ch in set(t):
            for c in fold_char(ch):
                if 0x1100 <= ord(c) <= 0x11FF:
                    found = True
                    return t
                chars.add(c)
        if any(k <= chars for k in plain):
            found = True
        return t

    _walk(obj, _check)
    return found


def _as_people(names) -> list[tuple[str | None, list[str]]]:
    people = []
    for item in names:
        if isinstance(item, tuple):
            people.append((item[0], list(item[1])))
        else:
            people.append((None, [item]))
    return people


# 별칭 자리의 앞뒤 글(비교 사본 꼴)을 몇 글자까지 기억할지. 되돌릴 때 같은 별칭의 여러 자리 중 어느 것인지 가린다.
_CTX_LEN = 6


def _ctx_after(text: str) -> str:
    return fold(text[:_CTX_LEN * 3])[:_CTX_LEN]


def _ctx_before(text: str) -> str:
    return fold(text[-_CTX_LEN * 3:])[-_CTX_LEN:]


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


class _AliasInfo:
    __slots__ = ("label", "occ", "ctx")

    def __init__(self, label: int):
        self.label = label
        # 이 별칭이 가린 자리들(나온 순서): (원문 글자 그대로, mask가 경계 공백을 넣었는지, 그 뒤 라틴/숫자 덩어리)
        self.occ: list[tuple[str, bool, str]] = []
        # 같은 자리들의 (앞 글, 뒤 글) — 비교 사본 꼴 몇 글자. 응답에서 칸 순서·개수가 바뀌어도 자리를 알아보는 데 쓴다.
        self.ctx: list[tuple[str, str]] = []

    def surfaces(self) -> list[str]:
        return [s for s, _, _ in self.occ]


# 삭제된 근로자 이름 자리를 가린 별칭의 label(현재 명단의 label은 0 이상이다). 되돌릴 때는 그 자리의 원문 글자를 쓴다.
_DELETED_LABEL = -1


class Pseudonymizer:
    """요청 하나 안에서 실명 ↔ 별칭을 안정적으로 바꾼다.

    names: 이름 문자열 목록(한 이름 = 한 사람) 또는 (worker_id, [현재 이름, 옛 이름 …]) 목록.

    - 가리기(mask): 등록 이름·옛 이름과 그 조각(성을 뺀 이름, 띄어 쓴 이름의 각 부분, 숫자·괄호 꼬리표를 뗀 이름)을
      본문 어디서든 가린다. 비교는 정규화한 글자로 한다. 결과 글은 NFC로 합치고 보이지 않는 문자를 뺀 꼴이다.
      한 글자 이름(예전 등록분)은 단독 낱말일 때만 가린다.
    - 별칭은 (사람, 맞은 키)마다 따로 정한다 — 성명("최유리"), 성을 뺀 이름("유리"), 옛 이름("박민지")은 서로 다른
      별칭이 된다. 예전에는 한 사람에 별칭 하나를 주고 되돌릴 때 대표 꼴 하나(성명 꼴 우선)로 모든 자리를 바꿔서,
      "최유리 씨가 유리컵을"이 "최유리 씨가 최유리컵을"로, "민지 씨(이민지)"가 다른 근로자의 성명 "김민지 씨"로
      저장됐다(검증 지적). 띄어쓰기·대소문자만 다른 꼴("김 민지"/"김민지", "John"/"JOHN")은 같은 키라 한 별칭으로
      묶어 LLM이 한 사람으로 보게 하되, 되돌릴 때는 자리마다 원래 글자를 쓴다(아래).
    - 별칭 글자는 처음 쓸 때 정한다. 본문에 이미 있는 별칭 모양의 글("근로자 A")과 같거나 그 앞부분인 글자는
      건너뛴다. 한 요청의 여러 글을 가릴 때는 mask_obj로 한 번에 넘겨 모든 글의 별칭 모양을 먼저 훑게 한다.
    - 별칭 바로 뒤가 라틴 문자·숫자면 한 칸 띄운다("홍길동B조" → "근로자 A B조").
    - 되돌리기(unmask)는 이 요청에서 만든 별칭만 되돌린다(전각·소문자로 바뀌어 돌아와도 같은 별칭으로 본다).
      사업주가 쓴 별칭 모양의 글과 만들지 않은 별칭 모양은 그대로 둔다.
      한 별칭이 여러 꼴·여러 경계를 가렸으면: 글 안의 그 별칭 개수가 가린 자리 수와 같으면 나온 순서대로 되돌리고,
      경계 공백은 뒤따르는 글자로 어느 자리였는지 가린다. 그래도 알 수 없을 때만 가장 많이 나온 꼴을 쓴다.
      LLM이 경계 공백을 빼 "근로자 AB조"가 되면, 'A'가 실제로 'B…' 앞에 공백을 넣은 별칭일 때만 'A' + "B조"로 읽는다
      (별칭은 prefix-free라 해석은 하나뿐이다). 그 밖에는 되돌리지 않는다.
    """

    def __init__(self, names, deleted: DeletedNames | None = None):
        self.matcher = NameMatcher(_as_people(names))
        # 이 사업장의 삭제된 근로자 이름 묘비. ai_gateway의 최종 게이트·TTS 게이트가 함께 본다.
        self.deleted = deleted
        self._next = 0
        self._alias_of: dict[tuple[int, str], str] = {}
        self._info: dict[str, _AliasInfo] = {}   # 별칭 글자("A") → 정보
        self._written: set[str] = set()          # 본문에 이미 있던 별칭 모양의 글자(대문자)
        self._name_keys = set(self.matcher.keys) | set(self.matcher.single_keys) | set(self.matcher.oeja_keys)
        # 가리기 전 원문에서 '현재 이름 자리 밖으로 뻗은' 묘비 키를 봤는지(mask 참고). 게이트가 함께 본다.
        self._deleted_pre = False
        # 묘비와 맞은 자리(현재 이름과 겹치지 않는 곳)를 별칭으로 가릴지. 플래그 계산용 복사본(_fresh)은 가리지 않고
        # '남아 있는지'만 본다.
        self._mask_deleted = True
        # 호출한 쪽이 이 요청의 AI 호출을 막아 둔 사유(예: 직무에 '삭제된 이름이 남음' 플래그 — hold 참고).
        self.hold_reason: str | None = None

    def hold(self, reason: str) -> None:
        """이 요청의 모든 AI 호출을 막는다(ai_gateway가 본다).

        왜: 이름 확인 플래그가 켜진 직무·단계는 묘비 대조와 상관없이 막아야 한다 — 시크릿을 바꿔 묘비가 맞지 않게 되면
        화면은 'AI 기능이 꺼져 있습니다'인데 실제로는 이름이 그대로 나갔다(5차 검증 라운드 4-2). 메모의
        note_review_pending과 같은 방식이다. Google TTS는 단계마다 따로 막는다(main._speech).
        """
        self.hold_reason = reason

    @property
    def deleted_stale(self) -> bool:
        """묘비가 지금 시크릿과 맞지 않는지(시크릿 교체). 이때 플래그는 다시 계산하지 않는다(켜진 채 둔다)."""
        return bool(self.deleted is not None and self.deleted.stale)

    @property
    def _produced(self) -> set[str]:
        return {f"근로자 {code}" for code in self._info}

    def produced_codes(self) -> set[str]:
        """이번 요청에서 만든 별칭 글자들("A", "B" …). 검색어에서 별칭 조각을 뺄 때 쓴다."""
        return set(self._info)

    # --- 별칭 배정 ---
    def _note_written(self, clean: str, spans: list[tuple[int, int, int]] | None = None) -> None:
        """본문에 이미 있는 별칭 모양의 글을 모은다(그 글자는 별칭으로 쓰지 않는다).

        가린 뒤에 새로 생기는 모양도 본다: "근로자AAnna수"는 원문에서는 "근로자 AANNA"로 읽히지만, 이름 Anna를
        가리고 나면 "근로자A근로자 B수"가 되어 "근로자 A"로 읽힌다. 이름 바로 앞이 "근로자 + 라틴 글자"로 끝나면
        그 글자도 사업주 글로 본다.
        """
        if not clean:
            return
        nfkc = unicodedata.normalize("NFKC", clean)
        if "근로자" not in nfkc:
            return
        for m in _WRITTEN_ALIAS_RE.finditer(nfkc):
            self._written.add(m.group(1).upper())
        for s, _, _ in (self.matcher.find(clean) if spans is None else spans):
            m = _SHAPE_BEFORE_NAME_RE.search(unicodedata.normalize("NFKC", clean[max(0, s - 40):s]))
            if m:
                self._written.add(m.group(1).upper())

    def _free_code(self) -> str:
        while True:
            code = _alias_code(self._next)
            self._next += 1
            # 사업주가 쓴 모양과 같거나 그 앞부분이면 쓰지 않는다("근로자 AB"가 있으면 'A'도 쓰지 않는다 — 공백이
            # 빠진 응답을 해석할 때 사업주 글과 섞이지 않게). 사업주 글이 별칭의 앞부분인 경우("근로자 Z"와 별칭
            # 'ZA')는 막을 수 없다(막으면 'Z…' 별칭을 영영 못 쓴다). 대신 _resolve가 사업주 글로 시작하는 글자 덩어리를
            # 되돌리지 않는다 — LLM이 "근로자 Z A조"를 "근로자 ZA조"로 붙이면 별칭 'ZA'와 구별할 수 없기 때문이다
            # (5차 검증 라운드 3). 그 별칭은 별칭 꼴로 남을 뿐 다른 사람 실명으로 바뀌지 않는다.
            if any(w.startswith(code) for w in self._written):
                continue
            # 별칭이 어떤 등록 이름과 글자가 같으면(근로자 이름이 "근로자 B") 게이트가 별칭을 실명으로 볼 수 있다.
            if fold(f"근로자 {code}") in self._name_keys:
                continue
            return code

    def _alias_for(self, label: int, key: str) -> str:
        code = self._alias_of.get((label, key))
        if code is None:
            code = self._free_code()
            self._alias_of[(label, key)] = code
            self._info[code] = _AliasInfo(label)
        return code

    def _with_deleted(self, clean: str, spans: list[tuple[int, int, int]]) -> list[tuple[int, int, int]]:
        """가리기 전 원문(clean)을 묘비와 대조해, 현재 이름과 겹치지 않는 삭제된 이름 자리를 가릴 자리에 더한다.

        - 현재 이름 자리 안에 든 자리("김민지" 속 지운 '민지'): 현재 이름으로 가려지므로 그대로 둔다.
        - 현재 이름 자리와 걸치거나 그 자리를 품은 자리("유진아" — 지운 최유진의 '유진'과 남은 박진아의 '진아', "박나라" —
          남은 최나라의 '나라'): 어느 사람 이름인지 글만으로 알 수 없으므로 막는다(_deleted_pre — 라운드 4-2·4-3).
        - 현재 이름과 겹치지 않는 자리: 별칭(삭제된 이름 전용 label)으로 가린다. 왜: 예전에는 막기만 해서, 지운 근로자
          이름이 일반 낱말과 같으면(박하나 → "하나씩", 김유리 → "유리컵", Max Kim → "Maximum") 그 낱말이 든 직무 생성이
          영구히 422가 되고 AI가 꺼졌다(5차 검증 라운드 5-2 q_fp). 현재 근로자 이름처럼 가려 보내고 응답에서는 원문
          글자 그대로 되돌린다(이름을 풀지 않는다 — 이 요청의 자리 표만 쓴다). 묘비가 낡았으면(시크릿 교체) 가릴 자리를
          알 수 없으므로 게이트가 그대로 막는다.
        _mask_deleted가 False(플래그 계산용 복사본)면 가리지 않고, 걸린 자리가 있으면 _deleted_pre만 켠다.
        """
        cur = [(s, e) for s, e, _ in spans]
        extra: list[tuple[int, int]] = []
        for hs, he in self.deleted.hit_ranges(clean):
            if any(s <= hs and he <= e for s, e in cur):
                continue
            if not self._mask_deleted or any(hs < e and s < he for s, e in cur):
                self._deleted_pre = True
                continue
            extra.append((hs, he))
        if not extra:
            return spans
        extra.sort()
        merged: list[list[int]] = []
        for s, e in extra:
            if merged and s < merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        # 서로 겹친 삭제 자리를 합친 범위가 현재 이름 자리를 품게 되면(두 묘비 자리 사이에 현재 이름) 막는다.
        out = list(spans)
        for s, e in merged:
            if any(s < ce and cs < e for cs, ce in cur):
                self._deleted_pre = True
                continue
            out.append((s, e, _DELETED_LABEL))
        out.sort()
        return out

    # --- 가리기 ---
    def mask(self, text: str) -> str:
        if not text:
            return text
        clean = clean_text(text)
        spans = self.matcher.find(clean)
        if self.deleted and not self.deleted.stale:
            spans = self._with_deleted(clean, spans)
        self._note_written(clean, spans)
        if not spans:
            return clean
        starts = {s for s, _, _ in spans}
        out: list[str] = []
        placed: list[tuple[str, int, int, int]] = []  # (별칭, 자리 번호, 가린 글에서 별칭 시작, 끝)
        pos = 0
        for i, (s, e, label) in enumerate(spans):
            surface = clean[s:e]
            # 뒤따르는 덩어리는 다음 이름 자리 앞에서 끊는다. 가린 뒤 글에서는 그 자리가 "근로자 …"가 되므로,
            # 원문 글자로 덩어리를 읽으면("xLeo") 되돌릴 때 본 덩어리("x")와 달라 경계 공백을 못 가렸다.
            limit = min(e + 40, spans[i + 1][0]) if i + 1 < len(spans) else e + 40
            code = self._alias_for(label, fold(surface))
            nxt = unicodedata.normalize("NFKC", clean[e])[:1] if e < len(clean) else ""
            # 바로 뒤도 이름이면 별칭("근로자 …")이 이어 붙으므로 경계 공백이 필요 없다.
            boundary = bool(nxt) and e not in starts and bool(_ASCII_ALNUM_RE.match(nxt))
            # 뒤따르는 라틴/숫자 덩어리(경계 공백을 넣은 경우는 바로 뒤, 원래 공백이 있던 경우는 그 공백 뒤).
            tail = unicodedata.normalize("NFKC", clean[e:limit])
            run = _ASCII_ALNUM_RUN_RE.match(tail if boundary else tail[1:] if tail[:1] == " " else "")
            self._info[code].occ.append((surface, boundary, run.group(0).upper() if run else ""))
            out.append(clean[pos:s])
            alias_at = sum(len(x) for x in out)
            out.append(f"근로자 {code}")
            if boundary:
                out.append(" ")
            placed.append((code, len(self._info[code].occ) - 1, alias_at, sum(len(x) for x in out)))
            pos = e
        out.append(clean[pos:])
        result = "".join(out)
        # 별칭 자리의 앞뒤 글은 가린 뒤 글에서 읽는다 — 응답에서도 이웃 이름은 별칭 꼴이라 같은 꼴끼리 비교된다.
        for code, k, a, b in placed:
            ctx = self._info[code].ctx
            while len(ctx) <= k:
                ctx.append(("", ""))
            ctx[k] = (_ctx_before(result[max(0, a - _CTX_LEN * 3):a]), _ctx_after(result[b:b + _CTX_LEN * 3]))
        return result

    def mask_obj(self, obj: Any) -> Any:
        """dict/list 안의 모든 문자열을 가린다. 별칭 모양의 글을 모든 문자열에서 먼저 모은 뒤 별칭을 정한다."""
        _walk(obj, lambda s: self._note_written(clean_text(s)) or s)
        return _walk(obj, self.mask)

    # --- 되돌리기 ---
    def _restorable(self, code: str) -> bool:
        if code not in self._info:
            return False
        if code in self._written:
            # 별칭을 정한 뒤에 같은 모양의 사업주 글이 들어온 경우(mask_obj로 한 번에 넘기지 않은 경로).
            # 어느 쪽인지 알 수 없으니 실명으로 되돌리지 않는다 — 사업주 글이 근로자 실명으로 바뀌는 것보다 낫다.
            logger.warning("별칭이 사업주가 쓴 글과 겹쳐 되돌리지 않았습니다(별칭 %s).", code)
            return False
        return True

    def _resolve(self, m: re.Match) -> tuple[str | None, str]:
        """별칭 모양 m이 가리키는 (별칭 글자, 그 뒤에 붙어 있던 나머지 라틴 글자). 되돌릴 대상이 아니면 (None, "")."""
        raw = unicodedata.normalize("NFKC", m.group(1))
        letters = raw.upper()
        if letters in self._written:
            return None, ""
        # 글자 덩어리가 사업주가 쓴 별칭 모양 글로 시작하면 되돌리지 않는다. 사업주의 "근로자 Z A조"를 LLM이
        # "근로자 ZA조"로 붙여 돌려주면 별칭 'ZA'(26번째 근로자)와 같아져, 사업주 글이 그 근로자의 실명으로
        # 저장됐다(5차 검증 라운드 3). 어느 쪽인지 알 수 없으면 실명으로 바꾸지 않는 쪽을 택한다.
        if any(letters.startswith(w) for w in self._written):
            return None, ""
        if letters in self._info:
            return (letters, "") if self._restorable(letters) else (None, "")
        # LLM이 경계 공백을 빼서 별칭과 뒤 글자가 붙은 경우("근로자 A B조" → "근로자 AB조").
        # 별칭은 prefix-free라 앞부분이 될 수 있는 별칭은 하나뿐이다. 붙은 나머지가 실제로 그 별칭 자리 뒤에 오던
        # 라틴/숫자 덩어리로 시작할 때만 되돌린다. 그 자리에 원래 공백이 있었으면("마영주 QR"을 LLM이 "근로자 BQR"로
        # 붙임) 공백을 되살린다. 그 밖에는 다른 낱말로 보고 그대로 둔다(만든 별칭이 아닐 수 있다).
        for code, info in self._info.items():
            if letters.startswith(code) and letters != code:
                rest = letters[len(code):]
                if not self._restorable(code):
                    break
                if any(b and f.startswith(rest) for _, b, f in info.occ):
                    return code, raw[len(code):]
                if any(not b and f.startswith(rest) for _, b, f in info.occ):
                    return code, " " + raw[len(code):]
                break
        return None, ""

    def _codes_in(self, text: str) -> list[str]:
        if not text or not self._info or "근로자" not in text:
            return []
        return [c for c, _ in (self._resolve(m) for m in _ALIAS_RE.finditer(text)) if c]

    def _representative(self, info: _AliasInfo) -> str:
        """한 별칭이 가린 여러 꼴 중 등록 이름에 가장 가까운 꼴(순서를 믿을 수 없을 때 쓴다).

        예전에는 가장 많이 나온 꼴(같으면 먼저 나온 꼴)을 써서, 문장별 unmask나 칸 순서가 바뀐 코칭 응답에서
        "김 민지"(띄어 쓴 꼴)로 되돌려 사업주가 "김민지"라고 쓴 자리의 모양이 바뀌었다(5차 검증 라운드 3).
        등록 이름(현재·옛 이름) 안에 그대로 있는 꼴 → 공백·문장부호가 적은 꼴 → 많이 나온 꼴 순으로 고른다.
        """
        surfaces = info.surfaces()
        regs = [clean_display_name(n) for n in self.matcher.names_of.get(info.label, [])]
        tally: dict[str, int] = {}
        for s in surfaces:
            tally[s] = tally.get(s, 0) + 1

        def score(s: str):
            noise = sum(1 for ch in s if not fold_char(ch))
            return (0 if any(s in r for r in regs) else 1, noise, -tally[s], surfaces.index(s))

        return min(tally, key=score)

    def _by_context(self, info: _AliasInfo, text: str, m: re.Match, rest: str) -> int | None:
        """응답 속 별칭 자리 m의 앞뒤 글을 가린 자리들의 앞뒤 글과 맞춰 가장 잘 맞는 자리 번호. 꼴이 하나로 정해지지
        않으면 None.

        왜: 자리 순서로 맞추면 칸 순서가 바뀐 응답(코칭)이나 별칭 개수가 같은 다른 글에서 "김 민 지"(띄어 쓴 꼴)와
        "김민지"가 서로 바뀌어 되돌아갔다(5차 검증 라운드 3, rt3 swapfields). 별칭 앞뒤 글은 LLM이 대개 그대로 둔다.
        """
        if len(set(info.surfaces())) <= 1:
            return None
        after = (rest.casefold() + _ctx_after(text[m.end():m.end() + _CTX_LEN * 3]))[:_CTX_LEN]
        before = _ctx_before(text[max(0, m.start() - _CTX_LEN * 3):m.start()])
        best: dict[str, tuple[int, int]] = {}
        for k, ((b, a), (surface, _, _)) in enumerate(zip(info.ctx, info.occ)):
            score = _common_prefix(after, a) + _common_prefix(before[::-1], b[::-1])
            if surface not in best or score > best[surface][0]:
                best[surface] = (score, k)
        ranked = sorted(best.values(), reverse=True)
        if ranked[0][0] >= 2 and (len(ranked) == 1 or ranked[0][0] > ranked[1][0]):
            return ranked[0][1]
        return None

    def unmask(self, text: str, _shared: tuple[dict, dict] | None = None, ordered: bool | None = None) -> str:
        """_shared: unmask_obj가 넘기는 (글 전체의 별칭 개수, 지금까지 지난 개수). 여러 칸을 한 번에 가렸으면
        별칭 자리 순서도 칸을 이어서 세야 "나온 순서대로" 되돌릴 수 있다(칸마다 세면 경계 공백이 남았다).

        ordered=False: 응답의 별칭 순서가 가린 순서와 같다고 볼 수 없는 경로(LLM이 새로 쓴 문장을 하나씩 되돌리는
        직무 생성, 칸 순서가 입력과 무관한 코칭 응답). 개수가 같아도 자리 순서로 맞추지 않고 대표 꼴을 쓴다.
        None(기본): 별칭 개수가 가린 자리 수와 같을 때만 나온 순서대로 되돌린다."""
        if not text or not self._info or "근로자" not in text:
            return text
        matches = list(_ALIAS_RE.finditer(text))
        if not matches:
            return text
        resolved = [self._resolve(m) for m in matches]
        if _shared is not None:
            counts, seen = _shared
        else:
            counts: dict[str, int] = {}
            for code, _ in resolved:
                if code:
                    counts[code] = counts.get(code, 0) + 1
            seen: dict[str, int] = {}
        out: list[str] = []
        pos = 0
        for m, (code, rest) in zip(matches, resolved):
            out.append(text[pos:m.start()])
            pos = m.end()
            if code is None:
                out.append(m.group(0))
                continue
            info = self._info[code]
            j = seen.get(code, 0)
            seen[code] = j + 1
            in_order = ordered is not False and counts[code] == len(info.occ)
            surfaces = info.surfaces()
            k = self._by_context(info, text, m, rest.strip())
            if k is not None:
                # 앞뒤 글로 자리를 알아봤다 — 그 자리의 꼴과 경계 정보를 쓴다.
                j, in_order = k, True
            if len(set(surfaces)) == 1:
                surface = surfaces[0]
            elif in_order:
                surface = info.occ[j][0]
            else:
                surface = self._representative(info)
            space = m.group(2) or ""
            if rest:
                out.append(surface + rest + space)
                continue
            if space:
                bounds = {b for _, b, _ in info.occ}
                if bounds == {True}:
                    space = ""  # mask()가 경계를 만들려고 넣은 공백이다
                elif True in bounds:
                    # 넣은 공백과 원래 있던 공백이 섞였다. 뒤따르는 글자로 어느 자리였는지 가린다.
                    run = _ASCII_ALNUM_RUN_RE.match(unicodedata.normalize("NFKC", text[m.end():m.end() + 40]))
                    run_s = run.group(0).upper() if run else ""
                    ins = {f for _, b, f in info.occ if b}
                    orig = {f for _, b, f in info.occ if not b}
                    if run_s in ins and run_s not in orig:
                        space = ""
                    elif not (run_s in orig and run_s not in ins) and in_order and info.occ[j][1]:
                        space = ""
            out.append(surface + space)
        out.append(text[pos:])
        return "".join(out)

    def unmask_obj(self, obj: Any, ordered: bool | None = None) -> Any:
        counts: dict[str, int] = {}

        def _count(t: str) -> str:
            for c in self._codes_in(t):
                counts[c] = counts.get(c, 0) + 1
            return t

        _walk(obj, _count)
        seen: dict[str, int] = {}
        return _walk(obj, lambda t: self.unmask(t, (counts, seen), ordered))

    # --- 최종 게이트 ---
    def leaked_workers(self, obj: Any) -> list[str | None] | None:
        """obj의 모든 문자열에 실명이 남아 있으면 그 근로자 id 목록(id를 모르면 None 항목), 없으면 None.

        ai_gateway가 AI 하네스로 보내기 직전에 부른다. 로그에는 id만 남기고 이름은 남기지 않는다.
        """
        blank = self._blank()
        found: set[int] = set()

        def _check(s: str) -> str:
            found.update(self.matcher.leaks(s, blank))
            return s

        _walk(obj, _check)
        if not found:
            return None
        return [self.matcher.people[label].worker_id for label in sorted(found)]

    def _blank(self) -> re.Pattern | None:
        """이번 요청에서 만든 별칭 자리(게이트가 그 자리에서 글을 끊어 본다 — NameMatcher.leaks 참고)."""
        if not self._info:
            return None
        codes = "|".join(sorted(self._info, key=len, reverse=True))
        return re.compile(rf"근로자\s*(?:{codes})(?![A-Za-z])")

    def deleted_name_hit(self, obj: Any) -> bool:
        """obj(이미 가린 페이로드)에 삭제된 근로자 이름 키가 남아 있는지(HMAC 묘비 대조). 이름도 id도 돌려주지 않는다."""
        if not self.deleted:
            return False
        return self._deleted_pre or self.deleted.hit(obj, self._blank())

    def _fresh(self) -> "Pseudonymizer":
        """같은 명단·묘비로 별칭 상태만 새로 시작하는 복사본(검사용 가리기가 이 요청의 별칭 배정을 건드리지 않게)."""
        p = object.__new__(Pseudonymizer)
        p.matcher = self.matcher
        p.deleted = self.deleted
        p._next = 0
        p._alias_of = {}
        p._info = {}
        p._written = set()
        p._name_keys = self._name_keys
        p._deleted_pre = False
        p._mask_deleted = False
        p.hold_reason = None
        return p

    def mentions_deleted(self, obj: Any) -> bool:
        """저장된 글(가리기 전)에 삭제된 근로자 이름이 남아 있는지 — 게이트와 똑같이 현재 명단으로 먼저 가린 뒤 본다.

        현재 근로자 이름 안에 든 자리("김민지" 속 삭제된 '민지')는 그 사람 이름으로 가려지므로 걸리지 않는다.
        근로자 삭제·글 수정 때 needs_review 플래그를 계산하는 데 쓴다.
        """
        if not self.deleted:
            return False
        p = self._fresh()
        return p.deleted_name_hit(p.mask_obj(obj))

    def speech_blocked(self, text: str) -> str | None:
        """Google TTS로 보내면 안 되는 글인지. 현재 등록 이름(가림 키)이 있으면 "name", 삭제된 이름이 있으면
        "deleted-name", 아니면 None. TTS는 가린 글을 보낼 수 없으므로(근로자가 들을 문장이다) 막고 브라우저
        음성합성으로 넘긴다."""
        if not text:
            return None
        if self.matcher.leaks(text):
            return "name"
        if self.deleted and self.deleted.hit_text(text):
            return "deleted-name"
        return None


def _walk(obj: Any, fn) -> Any:
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, dict):
        return {k: _walk(v, fn) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_walk(v, fn) for v in obj]
    return obj


def scrub_names_detail(text: str, matcher: NameMatcher, labels: set[int],
                       replacement: str = "근로자") -> tuple[str, bool]:
    """(옛 이름 호환) text를 고치지 않고 그대로 돌려주고, labels 사람(삭제할 근로자)의 이름이 남았는지 함께 돌려준다.

    예전에는 삭제할 근로자 이름을 replacement로 바꿔 DB에 저장했다. 비교 사본이 공백·문장부호를 건너 부분 문자열로
    맞추기 때문에 낱말 경계를 넘어 "컵도 현장" → "컵근로자장", "Maximum" → "근로자imum"처럼 사업주 글을 영구히
    망가뜨렸고, 일반 낱말 이름('유리', '하나')은 반대로 건너뛰어 삭제 뒤 실명이 AI로 나갔다(5차 검증 라운드 3).
    이제 근로자 삭제는 글을 바꾸지 않고, 이름 키를 묘비(DeletedNames)로 남겨 최종 게이트가 막는다. 확인 필요 여부는
    게이트와 똑같이 판정한다: 남은 근로자 명단으로 먼저 가린 뒤 삭제할 사람의 키가 남았는지 본다.
    """
    del replacement
    if not text:
        return text, False
    own, rest = matcher.split(labels)
    names = [n for p in own.people for n in own.names_of.get(p.label, [])]
    probe = Pseudonymizer([(p.worker_id, rest.names_of.get(p.label, [])) for p in rest.people],
                          deleted=DeletedNames.from_names("scrub-check", names))
    return text, probe.mentions_deleted(text)


# 일반 낱말과 같은 이름이 '사람을 부른 자리'로 확실한 꼴: 앞이 글자가 아니고 뒤에 호칭이 온다("하나 씨", "하나야").
_PERSON_TITLE_RE = re.compile(r"\s?(?:씨|님|선생님|쌤|언니|오빠|누나|형|야(?![가-힣])|아(?![가-힣]))")


# 일반 낱말 + 호칭 꼴이지만 그 자체로 흔한 낱말("하나님")은 사람을 부른 자리로 보지 않는다.
_TITLED_COMMON_WORDS = ("하나님",)


def _common_like(key: str) -> bool:
    return key in COMMON_WORD_NAMES or uncontracted(key) in COMMON_WORD_NAMES


def _addressed_as_person(clean: str, s: int, e: int) -> bool:
    """clean[s:e]의 이름이 낱말 경계에서 시작하고 호칭이 뒤따르는지(삭제 시 일반 낱말 이름을 지워도 되는 자리)."""
    if s > 0 and is_word_char(clean[s - 1]):
        return False
    if any(clean.startswith(w, s) for w in _TITLED_COMMON_WORDS):
        return False
    return bool(_PERSON_TITLE_RE.match(clean, e))


def scrub_names(text: str, matcher: NameMatcher, labels: set[int], replacement: str = "근로자") -> str:
    """(옛 이름 호환) 글을 바꾸지 않는다 — scrub_names_detail 참고."""
    return scrub_names_detail(text, matcher, labels, replacement)[0]


def employer_people(db: Session, employer_id: str) -> list[tuple[str | None, list[str]]]:
    """사업장 근로자 전원의 (id, [현재 이름, 옛 이름 …]) — 등록 순서."""
    workers = db.execute(
        select(Worker.id, Worker.display_name).where(Worker.employer_id == employer_id)
        .order_by(Worker.created_at, Worker.id)
    ).all()
    history: dict[str, list[str]] = {}
    for wid, name in db.execute(
        select(WorkerNameHistory.worker_id, WorkerNameHistory.name)
        .where(WorkerNameHistory.employer_id == employer_id)
        .order_by(WorkerNameHistory.changed_at, WorkerNameHistory.id)
    ).all():
        history.setdefault(wid, []).append(name)
    return [(wid, [name, *history.get(wid, [])]) for wid, name in workers]


def employer_pseudonymizer(db: Session, employer_id: str) -> Pseudonymizer:
    """사업장 근로자 전원의 현재 이름과 옛 이름을 등록 순서대로 별칭에 묶는다.

    직무 원문·제목·문장에는 어느 근로자 이름이든 들어갈 수 있으므로, 대상 근로자 한 명이 아니라 전원을 바꾼다.
    이름을 바꾼 근로자의 옛 이름도 넣는다 — 저장된 직무 글에는 옛 이름이 남아 있다(검증 지적).
    삭제된 근로자 이름의 묘비도 싣는다 — ai_gateway의 최종 게이트·TTS 게이트가 함께 본다.
    """
    return Pseudonymizer(employer_people(db, employer_id), deleted=load_deleted_names(db, employer_id))


# --- 동의 ---------------------------------------------------------------------

def has_active_consent(db: Session, worker_id: str, consent_type: str = CONSENT_AI_PROCESSING) -> bool:
    return db.scalar(select(WorkerConsent.id).where(
        WorkerConsent.worker_id == worker_id,
        WorkerConsent.consent_type == consent_type,
        WorkerConsent.revoked_at.is_(None),
    ).limit(1)) is not None


def workers_with_active_consent(db: Session, worker_ids: list[str],
                                consent_type: str = CONSENT_AI_PROCESSING) -> set[str]:
    if not worker_ids:
        return set()
    return set(db.scalars(select(WorkerConsent.worker_id).where(
        WorkerConsent.worker_id.in_(worker_ids),
        WorkerConsent.consent_type == consent_type,
        WorkerConsent.revoked_at.is_(None),
    )).all())


# --- 접근 감사 -----------------------------------------------------------------

# 같은 사람이 같은 근로자의 같은 화면을 이 시간 안에 다시 보면 새 줄을 쓰지 않는다.
# 대시보드가 3초마다 폴링하므로, 매번 쓰면 화면 하나 열어 둔 것만으로 하루 수만 줄이 쌓인다.
AUDIT_DEDUPE_SECONDS = int(os.getenv("ACCESS_AUDIT_DEDUPE_SECONDS", "60"))
# 묶기는 화면이 저절로 되풀이하는 조회에만 쓴다. 내보내기·삭제·동의 기록·수정은 사람이 한 번씩 하는
# 행위라 60초 안에 두 번 했어도 두 줄이 남아야 한다(두 번 내보냈다는 사실 자체가 감사 대상).
DEDUPED_ACTIONS = frozenset({
    "dashboard.view", "dashboard.workers", "worker.list", "worker.history", "worker.consents",
    "coaching.view",
})


def _utcnow_naive() -> datetime:
    # SQLite DateTime은 시간대를 저장하지 않는다. 비교는 UTC 기준 naive 값끼리 한다.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def record_access(db: Session, request: Request, user: dict, action: str,
                  worker_id: str | None = None, *, commit: bool = True) -> None:
    """근로자 개인 데이터 열람 기록을 남긴다. 이름 등 식별 정보는 담지 않는다(worker_id만).

    commit=False면 호출한 쪽 트랜잭션(예: 근로자 삭제)에 함께 실린다.
    """
    ip = client_ip(request)
    if AUDIT_DEDUPE_SECONDS > 0 and action in DEDUPED_ACTIONS:
        since = _utcnow_naive() - timedelta(seconds=AUDIT_DEDUPE_SECONDS)
        q = select(AccessAuditLog.id).where(
            AccessAuditLog.actor_id == user["sub"],
            AccessAuditLog.action == action,
            AccessAuditLog.request_ip == ip,
            AccessAuditLog.at >= since,
        )
        q = q.where(AccessAuditLog.worker_id.is_(None) if worker_id is None
                    else AccessAuditLog.worker_id == worker_id)
        if db.scalar(q.limit(1)) is not None:
            return
    db.add(AccessAuditLog(actor_id=user["sub"], actor_role=user.get("role", "employer"),
                          action=action, worker_id=worker_id, at=_utcnow_naive(), request_ip=ip))
    if commit:
        db.commit()


def record_access_for_workers(db: Session, request: Request, user: dict, action: str,
                              worker_ids, *, commit: bool = True) -> None:
    """여러 근로자의 기록이 함께 보이는 화면(집계 대시보드·배정 근로자 목록·집계 코칭)의 열람 기록.

    worker_id=None 한 줄만 남기면 "누구의 기록을 봤는지"를 나중에 추적할 수 없다(검증 지적). 화면에 실린
    근로자마다 한 줄씩 남긴다. 실린 근로자가 없으면 열람 사실만 남게 worker_id=None 한 줄을 쓴다.
    폴링 묶기(DEDUPED_ACTIONS)는 근로자별로 따로 적용된다.
    """
    ids = sorted({w for w in worker_ids if w})
    if not ids:
        record_access(db, request, user, action, None, commit=commit)
        return
    for wid in ids:
        record_access(db, request, user, action, wid, commit=False)
    if commit:
        db.commit()
