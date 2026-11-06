"""개인정보 보호 도구 (Phase 0.2).

- Pseudonymizer: AI 하네스(→ 해외 LLM·임베딩)로 보내기 전에 근로자 실명(현재·옛 이름)을 "근로자 A" 같은 별칭으로
  바꾸고, 응답에서 다시 실명으로 되돌린다. 매핑은 요청 하나 안에서만 쓰고 저장하지 않는다.
  보내기 직전의 마지막 검사(Pseudonymizer.leaked_workers)는 ai_gateway가 부른다.
- NameMatcher / scrub_names: 같은 규칙으로 이름 자리를 찾는다. 근로자 삭제 때 직무 글에서 이름을 지우는 데도 쓴다.
- 동의: 근로자별 동의 기록(WorkerConsent) 중 AI 처리 동의가 살아 있는지 확인한다.
- 접근 감사: 사업주가 근로자 개인 데이터를 볼 때 AccessAuditLog에 한 줄 남긴다.

무엇이 어디로 가는지는 docs/privacy/data-map.md에 정리돼 있다. 여기를 바꾸면 그 문서도 고친다.
"""
from __future__ import annotations

import logging
import os
import re
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import AccessAuditLog, Worker, WorkerConsent, WorkerNameHistory
from ratelimit import client_ip
from textnorm import clean_display_name, clean_text, fold, fold_char, fold_with_map, is_word_char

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
# - 비교는 textnorm의 정규화(NFC·보이지 않는 문자 제거·NFKC·casefold·공백 무시)를 거친 글자로 한다.
# - 이 가리기가 놓친 것이 있어도, AI 하네스로 나가기 직전에 ai_gateway가 같은 규칙으로 한 번 더 검사해 막는다.

# 이름으로 보지 않는 값. 기본 이름 "근로자"까지 바꾸면 "근로자 휴게실" 같은 문장이 망가지고 별칭과도 섞인다.
_GENERIC_NAMES = {"근로자", "직원", "알바", "worker"}
# 등록할 수 있는 이름의 최소 길이(schemas.WorkerCreate). 한 글자 이름은 거의 모든 문장에 걸려 부분 문자열로
# 가릴 수 없다. 예전에 등록된 한 글자 이름은 '단독 낱말'로 쓰였을 때만 가리고 게이트도 그때 막는다.
MIN_NAME_LEN = 2
# 두 글자 성(복성). 3음절 이상 성명은 성을 뺀 이름("김민지" → "민지")도 가린다 — 현장에서는 성을 빼고 부르는 일이
# 많아("민지야", "민지 씨") 등록 성명만 가리면 이름이 그대로 나갔다(검증 지적).
_COMPOUND_SURNAMES = frozenset({
    "남궁", "황보", "제갈", "사공", "선우", "서문", "독고", "동방", "을지", "어금", "망절", "강전", "소봉", "장곡",
})
_HANGUL_ONLY_RE = re.compile(r"^[가-힣]+$")
# 일반 낱말·수사와 글자가 같은 이름. 예전에는 호칭이 붙었을 때만 가렸지만("하나가 컵을 닦아"가 그대로 나갔다),
# 이제는 다른 이름과 똑같이 부분 문자열로 가린다. 이 목록은 사업주 화면 경고(WorkerOut.name_ambiguous)에만 쓴다.
COMMON_WORD_NAMES = frozenset({
    "하나", "한나", "보람", "나라", "슬기", "한결", "사랑", "기쁨", "다솜", "하늘", "바다", "누리",
    "가람", "나래", "다운", "마루", "새봄", "여름", "가을", "겨울", "소망", "은혜", "믿음", "소리",
    "노을", "구름", "바람", "이슬", "단비", "아름", "한빛", "빛나", "초롱", "미소", "진주", "보배",
    "우리", "다정", "행복", "희망", "평화", "자유", "정의", "한울", "새벽", "아침", "온유", "가온",
    "나리", "수정", "지혜", "용기", "마음", "한별", "은별", "별", "봄", "샘", "솔", "결", "빛",
    "참", "꽃", "다올", "새롬", "한솔", "푸름", "고운", "예쁨", "든솔", "단아", "현명", "성실",
    "지원", "정민", "민주", "이정표",
})
# LLM이 별칭을 "근로자A"·"근로자  A"처럼 띄어쓰기만 바꿔 돌려주는 경우까지 되돌린다.
# 알파벳을 끝까지 한 덩어리로 읽어야 "근로자 AA"를 "근로자 A"로 잘못 되돌리지 않는다.
# 뒤에 붙은 한 칸 + 라틴/숫자(그룹 2)는 mask()가 경계를 만들려고 넣은 공백일 수 있다(unmask 참고).
_ALIAS_RE = re.compile(r"근로자\s*([A-Z]+)(?![A-Za-z])( (?=[A-Za-z0-9]))?")
# 본문에 이미 있는 별칭 모양의 글(사업주가 쓴 "근로자 A", 전각 "근로자 Ａ", 소문자 "근로자 a" 포함). NFKC 뒤에 찾는다.
_WRITTEN_ALIAS_RE = re.compile(r"근로자\s*([A-Za-z]+)(?![A-Za-z])")
_ASCII_ALNUM_RE = re.compile(r"[A-Za-z0-9]")
# 이름 바로 앞이 "근로자 + 라틴 글자"로 끝나는 꼴(_note_written 참고).
_SHAPE_BEFORE_NAME_RE = re.compile(r"근로자\s*([A-Za-z]+)$")


def _alias(i: int) -> str:
    # A..Z, 그다음 AA, AB … (스프레드시트 열 이름과 같은 방식). 사업장 근로자가 26명을 넘어도 겹치지 않는다.
    letters = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        letters = chr(ord("A") + r) + letters
    return f"근로자 {letters}"


def name_key(name: str) -> str:
    """비교용 이름 키(정규화 + 공백 제거 + casefold). 가릴 대상이 아니면 빈 문자열."""
    key = fold(name or "")
    if not key or key in _GENERIC_NAMES:
        return ""
    return key


def given_name_key(key: str) -> str:
    """3음절 이상 한글 성명에서 성을 뺀 이름 키. 해당이 없으면 빈 문자열."""
    if len(key) < 3 or not _HANGUL_ONLY_RE.match(key):
        return ""
    # 복성이면 두 글자를 뺀다("남궁민지" → "민지"). 복성 + 외자("남궁민")는 남는 이름이 한 글자라 따로 가리지 않는다.
    given = key[2:] if key[:2] in _COMPOUND_SURNAMES else key[1:]
    return given if len(given) >= MIN_NAME_LEN and given not in _GENERIC_NAMES else ""


def is_ambiguous_name(name: str) -> bool:
    """사업주 화면에 경고할 이름인지.

    - 일반 낱말과 같은 이름: 가리면 같은 글자의 낱말까지 가려져 AI 분해가 어색해질 수 있다.
    - 예전에 등록된 한 글자 이름: 단독 낱말일 때만 가릴 수 있어 "민이 컵을"처럼 조사가 붙으면 나간다.
      두 글자 이상으로 바꾸도록 알린다.
    """
    key = fold(name or "")
    return key in COMMON_WORD_NAMES or 0 < len(key) < MIN_NAME_LEN


class _Person:
    __slots__ = ("label", "display", "worker_id")

    def __init__(self, label: int, display: str, worker_id: str | None):
        self.label = label
        self.display = display
        self.worker_id = worker_id


class NameMatcher:
    """정규화된 본문에서 등록 이름이 나온 자리를 찾는다(가리기·게이트·삭제 시 지우기가 함께 쓴다).

    people: [(worker_id 또는 None, [현재 이름, 옛 이름 …]), …] — 한 사람의 이름들은 같은 label(별칭)로 묶인다.
    같은 키를 여러 사람이 가지면 먼저 등록된 사람 것으로 본다(별칭이 하나만 쓰이게).
    """

    def __init__(self, people: list[tuple[str | None, list[str]]]):
        self.people: list[_Person] = []
        self.full_keys: dict[str, int] = {}     # 등록·과거 이름 전체(게이트가 보는 키)
        given_keys: dict[str, int] = {}
        self.single_keys: dict[str, int] = {}   # 예전에 등록된 한 글자 이름(단독 낱말로만 찾는다)
        for worker_id, names in people:
            names = [n for n in names if n is not None]
            label = len(self.people)
            self.people.append(_Person(label, clean_display_name(names[0]) if names else "", worker_id))
            for name in names:
                key = name_key(name)
                if not key:
                    continue
                if len(key) < MIN_NAME_LEN:
                    self.single_keys.setdefault(key, label)
                    continue
                self.full_keys.setdefault(key, label)
                g = given_name_key(key)
                if g:
                    given_keys.setdefault(g, label)
        # 성을 뺀 이름은 다른 사람의 등록 이름과 같으면 그 사람 것으로 둔다(등록 이름이 우선).
        self.keys = dict(self.full_keys)
        for g, label in given_keys.items():
            self.keys.setdefault(g, label)
        # 긴 것부터 맞춰야 "김근로"와 "김근"이 함께 있을 때 짧은 쪽이 긴 이름의 일부를 먼저 먹지 않는다.
        self._re = (re.compile("|".join(re.escape(k) for k in sorted(self.keys, key=len, reverse=True)))
                    if self.keys else None)

    def find(self, clean: str) -> list[tuple[int, int, int]]:
        """clean(textnorm.clean_text 결과)에서 (시작, 끝, label) 목록. 겹치지 않고 앞에서부터 정렬돼 있다."""
        spans: list[tuple[int, int, int]] = []
        if self._re is not None:
            folded, idx = fold_with_map(clean)
            for m in self._re.finditer(folded):
                spans.append((idx[m.start()], idx[m.end() - 1] + 1, self.keys[m.group(0)]))
        if self.single_keys:
            for i, ch in enumerate(clean):
                label = self.single_keys.get(fold_char(ch))
                if label is None:
                    continue
                if (i > 0 and is_word_char(clean[i - 1])) or (i + 1 < len(clean) and is_word_char(clean[i + 1])):
                    continue
                spans.append((i, i + 1, label))
        spans.sort()
        merged: list[tuple[int, int, int]] = []
        for s, e, label in spans:
            # 글자 하나가 여러 글자로 펼쳐지는 호환 문자(예: '㈜')에서는 두 범위가 같은 원문 글자를 나눠 가질 수
            # 있다. 겹치면 앞 범위를 늘려 하나로 가린다(fail-closed).
            if merged and s < merged[-1][1]:
                ps, pe, pl = merged[-1]
                merged[-1] = (ps, max(pe, e), pl)
            else:
                merged.append((s, e, label))
        return merged

    def leaks(self, text: str, blank: re.Pattern | None = None) -> set[int]:
        """최종 게이트용: text에 등록·과거 이름(전체 키)이나 단독 한 글자 이름이 남아 있으면 그 label들.

        blank: 이번 요청에서 만든 별칭을 지울 패턴. 별칭 "근로자 A" 자체가 이름 키를 품는 경우
        (이름이 '로자'·'근로')에 별칭 때문에 막히지 않게 한다. 지운 자리는 \\x00으로 채워 앞뒤 글자가
        이어 붙어 새 이름이 생기지 않게 한다.
        """
        clean = clean_text(text)
        if blank is not None:
            clean = blank.sub("\x00", clean)
        found: set[int] = set()
        if self.full_keys:
            folded = fold_with_map(clean)[0]
            found.update(label for key, label in self.full_keys.items() if key in folded)
        if self.single_keys:
            found.update(label for s, e, label in self.find(clean)
                         if e - s == 1 and fold_char(clean[s]) in self.single_keys)
        return found


def _as_people(names) -> list[tuple[str | None, list[str]]]:
    people = []
    for item in names:
        if isinstance(item, tuple):
            people.append((item[0], list(item[1])))
        else:
            people.append((None, [item]))
    return people


class Pseudonymizer:
    """요청 하나 안에서 실명 ↔ 별칭을 안정적으로 바꾼다.

    names: 이름 문자열 목록(한 이름 = 한 사람) 또는 (worker_id, [현재 이름, 옛 이름 …]) 목록.

    - 가리기(mask): 등록 이름·옛 이름(공백을 뺀 꼴)과, 3음절 이상 한글 성명의 성을 뺀 이름을 본문 어디서든 가린다.
      비교는 정규화한 글자로 한다(NFD·zero-width·전각·대소문자·띄어쓰기 차이를 무시). 결과 글은 NFC로 합치고
      보이지 않는 문자를 뺀 꼴이다. 한 글자 이름(예전 등록분)은 단독 낱말일 때만 가린다.
    - 별칭은 처음 가릴 때 등록 순서대로 정한다. 본문에 이미 별칭 모양의 글("근로자 A")이 있으면 그 글자는 건너뛴다
      — 사업주 글과 별칭이 같으면 되돌릴 때 사업주 글까지 실명으로 바뀌었다(검증 지적). 그래서 한 요청의 여러
      글을 가릴 때는 mask_obj로 한 번에 넘겨, 모든 글의 별칭 모양을 먼저 훑은 뒤 별칭을 정하게 한다.
    - 별칭 바로 뒤가 라틴 문자·숫자면 한 칸 띄운다("홍길동B조" → "근로자 A B조"). 붙여 쓰면 "근로자 AB"로
      읽혀 되돌리지 못하거나 다른 근로자의 실명으로 되돌아갔다(검증 지적).
    - 되돌리기(unmask)는 이 요청에서 만든 별칭만, 뒤에 라틴 글자가 붙지 않은 경우에만 되돌린다. 사업주가 쓴
      별칭 모양의 글과 만들지 않은 별칭 모양(LLM이 지어낸 "근로자 C" 등)은 그대로 둔다.
    - 되돌릴 때는 그 별칭이 가린 원문 글자를 쓴다(띄어쓰기·대소문자 그대로). 한 별칭이 서로 다른 꼴을 가렸으면
      가장 많이 나온 꼴(같으면 먼저 나온 꼴)을 쓴다.
    """

    def __init__(self, names):
        self.matcher = NameMatcher(_as_people(names))
        self._aliases: dict[int, str] | None = None
        self._label_of_alias: dict[str, int] = {}
        self._produced: set[str] = set()
        self._written: set[str] = set()
        self._surfaces: dict[str, Counter] = {}
        # 별칭 뒤에 라틴/숫자가 올 때 경계용 공백을 넣었는지(True) 원문에 공백이 원래 있었는지(False).
        self._space_after: dict[str, set[bool]] = {}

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
            self._written.add(f"근로자 {m.group(1).upper()}")
        for s, _, _ in (self.matcher.find(clean) if spans is None else spans):
            m = _SHAPE_BEFORE_NAME_RE.search(unicodedata.normalize("NFKC", clean[max(0, s - 40):s]))
            if m:
                self._written.add(f"근로자 {m.group(1).upper()}")

    def _ensure_aliases(self) -> dict[int, str]:
        if self._aliases is None:
            taken = set(self._written)
            # 별칭이 어떤 등록 이름과 글자가 같으면(근로자 이름이 "근로자 B") 게이트가 별칭을 실명으로 볼 수 있다.
            name_keys = set(self.matcher.keys) | set(self.matcher.single_keys)
            self._aliases = {}
            i = 0
            for person in self.matcher.people:
                while True:
                    alias = _alias(i)
                    i += 1
                    if alias not in taken and fold(alias) not in name_keys:
                        break
                self._aliases[person.label] = alias
                self._label_of_alias[alias] = person.label
        return self._aliases

    # --- 가리기 ---
    def mask(self, text: str) -> str:
        if not text:
            return text
        clean = clean_text(text)
        spans = self.matcher.find(clean)
        self._note_written(clean, spans)
        if not spans:
            return clean
        aliases = self._ensure_aliases()
        out: list[str] = []
        pos = 0
        for s, e, label in spans:
            alias = aliases[label]
            out.append(clean[pos:s])
            out.append(alias)
            self._produced.add(alias)
            self._surfaces.setdefault(alias, Counter())[clean[s:e]] += 1
            nxt = unicodedata.normalize("NFKC", clean[e])[:1] if e < len(clean) else ""
            if nxt and any(s2 == e for s2, _, _ in spans):
                pass  # 바로 뒤도 이름이라 별칭("근로자 …")이 이어 붙는다. 경계 공백이 필요 없다.
            elif nxt and _ASCII_ALNUM_RE.match(nxt):
                out.append(" ")
                self._space_after.setdefault(alias, set()).add(True)
            elif nxt == " " and e + 1 < len(clean) and _ASCII_ALNUM_RE.match(clean[e + 1]):
                self._space_after.setdefault(alias, set()).add(False)
            pos = e
        out.append(clean[pos:])
        return "".join(out)

    def mask_obj(self, obj: Any) -> Any:
        """dict/list 안의 모든 문자열을 가린다. 별칭 모양의 글을 모든 문자열에서 먼저 모은 뒤 별칭을 정한다."""
        _walk(obj, lambda s: self._note_written(clean_text(s)) or s)
        return _walk(obj, self.mask)

    # --- 되돌리기 ---
    def _surface(self, alias: str) -> str:
        counts = self._surfaces.get(alias)
        if not counts:
            return self.matcher.people[self._label_of_alias[alias]].display
        # 한 별칭이 성명("도해진")과 성을 뺀 이름("해진")을 함께 가렸으면, 어느 자리가 어느 꼴이었는지 알 수 없다.
        # 성명 꼴(등록·옛 이름과 같은 키)을 우선해 되돌린다 — 사업주가 성명으로 쓴 자리가 이름만 남는 것보다
        # 이름만 쓴 자리가 성명이 되는 편이 덜 어색하다. 그 안에서는 많이 나온 꼴, 같으면 먼저 나온 꼴.
        full = Counter({k: v for k, v in counts.items() if fold(k) in self.matcher.full_keys})
        return (full or counts).most_common(1)[0][0]

    def unmask(self, text: str) -> str:
        if not text or "근로자" not in text:
            return text

        def _restore(m: re.Match) -> str:
            alias = f"근로자 {m.group(1)}"
            if alias not in self._produced:
                return m.group(0)
            if alias in self._written:
                # 별칭을 정한 뒤에 같은 모양의 사업주 글이 들어온 경우(mask_obj로 한 번에 넘기지 않은 경로).
                # 어느 쪽인지 알 수 없으니 실명으로 되돌리지 않는다 — 사업주 글이 근로자 실명으로 바뀌는 것보다 낫다.
                logger.warning("별칭이 사업주가 쓴 글과 겹쳐 되돌리지 않았습니다(별칭 %s).", alias)
                return m.group(0)
            space = m.group(2) or ""
            if space and self._space_after.get(alias) == {True}:
                space = ""  # mask()가 경계를 만들려고 넣은 공백이다
            return self._surface(alias) + space

        return _ALIAS_RE.sub(_restore, text)

    def unmask_obj(self, obj: Any) -> Any:
        return _walk(obj, self.unmask)

    # --- 최종 게이트 ---
    def leaked_workers(self, obj: Any) -> list[str | None] | None:
        """obj의 모든 문자열에 실명이 남아 있으면 그 근로자 id 목록(id를 모르면 None 항목), 없으면 None.

        ai_gateway가 AI 하네스로 보내기 직전에 부른다. 로그에는 id만 남기고 이름은 남기지 않는다.
        """
        blank = None
        if self._produced:
            letters = "|".join(sorted((a.split(" ", 1)[1] for a in self._produced), key=len, reverse=True))
            blank = re.compile(rf"근로자\s*(?:{letters})(?![A-Za-z])")
        found: set[int] = set()

        def _check(s: str) -> str:
            found.update(self.matcher.leaks(s, blank))
            return s

        _walk(obj, _check)
        if not found:
            return None
        return [self.matcher.people[label].worker_id for label in sorted(found)]


def _walk(obj: Any, fn) -> Any:
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, dict):
        return {k: _walk(v, fn) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_walk(v, fn) for v in obj]
    return obj


def scrub_names(text: str, matcher: NameMatcher, labels: set[int], replacement: str = "근로자") -> str:
    """text에서 labels에 속한 사람의 이름(정규화 변형·성을 뺀 이름 포함)을 replacement로 바꾼다.

    근로자 삭제 때 사업주 직무 텍스트에서 그 근로자 이름을 지우는 데 쓴다. 남은 다른 근로자의 이름과 겹치는
    자리는 matcher가 긴 이름을 먼저 맞추므로 그 근로자의 이름은 망가지지 않는다. 바꿀 것이 없으면 원문 그대로.
    """
    if not text:
        return text
    clean = clean_text(text)
    spans = [sp for sp in matcher.find(clean) if sp[2] in labels]
    if not spans:
        return text
    out, pos = [], 0
    for s, e, _ in spans:
        out.append(clean[pos:s])
        out.append(replacement)
        pos = e
    out.append(clean[pos:])
    return "".join(out)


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
    """
    return Pseudonymizer(employer_people(db, employer_id))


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
