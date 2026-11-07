"""이름·본문 비교용 유니코드 정규화 (Phase 0.2).

왜 따로 두나: 같은 이름이 화면에서는 똑같아 보여도 코드 포인트가 다르면(NFD로 분해된 한글, 글자 사이에 낀
zero-width space·soft hyphen·태그 문자·이형 선택자·결합 부호, 전각 라틴 문자, NBSP·연속 공백, 대소문자, 글자 사이의
하이픈·점·가운뎃점) 글자 그대로 비교하는 가리기가 실명을 놓쳤다(검증 지적). 가리기(privacy.Pseudonymizer)·최종
게이트·근로자 삭제 시 직무 텍스트 지우기·표시 이름 저장이 모두 이 한 곳의 규칙을 쓰게 해, 한쪽만 고쳐져 서로
어긋나는 일을 막는다.

두 단계로 나눈다.
- clean_text: AI로 보낼 글의 기준 꼴. 보이지 않는 문자를 지우고 NFC로 합친다. 글의 뜻은 바꾸지 않는다.
- fold_with_map: 비교 전용 사본. 공백·문장부호·기호·결합 부호까지 지우고 대소문자·악센트를 무시한다. 각 글자가
  clean 문자열의 어느 자리에서 왔는지 표를 함께 돌려줘, 찾은 범위를 원문 자리로 되돌려 가린다.

순수 함수만 둔다(DB·FastAPI 의존 없음) — schemas.py에서도 가져다 쓴다.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

# Default_Ignorable_Code_Point(유니코드 DerivedCoreProperties) 범위. 일반 범주로는 다 잡히지 않는다 — 한글 채움
# 문자(U+115F, U+1160, U+3164, U+FFA0)는 Lo, 이형 선택자(U+FE00–FE0F, U+E0100–E01EF)는 Mn이다.
# 예전 목록은 몇 개만 골라 적어서 태그 문자(U+E0020–E007F)·보충 이형 선택자·interlinear annotation(U+FFF9–FFFB)·
# 음악 서식 문자(U+1D173–1D17A)·속기 서식 문자(U+1BCA0–1BCA3)가 이름 글자 사이에 끼면 실명이 그대로 나갔다(검증 지적).
# 그래서 범위 전체와 일반 범주 Cf(서식)·Cn(미지정)·Cc(제어, 공백류 제외)·Cs를 함께 지운다.
_DEFAULT_IGNORABLE_RANGES = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
    (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164),
    (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFFB), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)


@lru_cache(maxsize=8192)
def is_invisible(ch: str) -> bool:
    """화면에 보이지 않는(또는 글자 모양을 바꾸지 않는) 문자인지. AI로 보낼 글에서도 지운다."""
    if ch.isspace():
        return False  # 공백은 띄어쓰기라 글에 남긴다(비교 사본에서만 지운다).
    cp = ord(ch)
    if any(lo <= cp <= hi for lo, hi in _DEFAULT_IGNORABLE_RANGES):
        return True
    return unicodedata.category(ch) in ("Cf", "Cn", "Cc", "Cs")


def _is_hangul(ch: str) -> bool:
    cp = ord(ch)
    return (0xAC00 <= cp <= 0xD7A3 or 0x1100 <= cp <= 0x11FF or 0x3130 <= cp <= 0x318F
            or 0xA960 <= cp <= 0xA97F or 0xD7B0 <= cp <= 0xD7FF)


def clean_text(text: str) -> str:
    """AI로 보낼 본문의 기준 형태: 보이지 않는 문자를 지우고 NFC로 합친다.

    - 보이지 않는 문자를 먼저 지워야 그 문자가 자모 사이에 끼어 있어도 NFC가 완성형으로 합친다.
    - 한글 뒤에 붙은 결합 부호(예: "유\\u0301리"의 U+0301)도 지운다. 한글에는 결합 부호가 붙을 일이 없고, 남겨 두면
      NFC가 합치지 못해 이름 글자 사이에 끼어 남는다(검증 지적). 라틴 글자의 악센트는 NFC가 합치므로 그대로 둔다.
    """
    if not text:
        return text or ""
    out: list[str] = []
    prev_hangul = False
    for ch in text:
        if is_invisible(ch):
            continue
        if prev_hangul and unicodedata.category(ch) in ("Mn", "Me"):
            continue
        out.append(ch)
        prev_hangul = _is_hangul(ch)
    return unicodedata.normalize("NFC", "".join(out))


def _dropped_in_fold(c: str) -> bool:
    if c.isspace() or is_invisible(c):
        return True
    cat = unicodedata.category(c)
    return cat[0] in ("P", "S", "Z") or cat in ("Mn", "Me")


@lru_cache(maxsize=16384)
def _fold_char(ch: str) -> str:
    """비교 사본에서 글자 하나가 바뀌는 꼴(빈 문자열이면 지운다).

    - 공백·보이지 않는 문자·결합 부호(Mn/Me)·문장부호(P*)·기호(S*)는 지운다. 그래서 "김 민지"·"김.민.지"·"김·민·지"·
      "Anne-Marie"/"Anne Marie"·"O'Neil"/"ONeil"·"민😀지"가 모두 같은 글자가 된다(검증 지적: 글자 사이 문장부호).
      이름과 상관없는 문장부호까지 비교에서 빠지므로 "김. 민지"처럼 문장을 건너 이름이 맞는 일이 생길 수 있다 —
      더 많이 가리는 쪽(fail-closed)이라 감수한다. 원문의 문장부호는 되돌릴 때 그대로 돌아온다.
    - 한글 완성형은 그대로 둔다(NFKD로 풀면 자모가 되어 이름과 맞지 않는다).
    - 그 밖의 글자는 NFKC(전각 → 반각, 호환 문자 → 기본 문자) 뒤 NFKD로 악센트를 떼고 casefold한다. 터키어 'İ'는
      casefold하면 i + U+0307이 되는데, 결합 부호를 지우므로 'i'가 된다. 점 없는 'ı'도 'i'로 본다.
    """
    if _dropped_in_fold(ch):
        return ""
    if 0xAC00 <= ord(ch) <= 0xD7A3:
        return ch
    out = []
    for c in unicodedata.normalize("NFKC", ch):
        if 0xAC00 <= ord(c) <= 0xD7A3:
            out.append(c)
            continue
        for d in unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", c).casefold()):
            if _dropped_in_fold(d):
                continue
            out.append("i" if d == "ı" else d)
    return "".join(out)


def fold_with_map(clean: str) -> tuple[str, list[int]]:
    """비교용 문자열과, 그 각 글자가 원래 clean 문자열의 몇 번째 글자에서 왔는지의 표.

    글자마다 _fold_char를 적용한다. 공백·문장부호·결합 부호 등은 빠지므로 "김 민지"·"김\\xa0민지"·"김\\n민지"·
    "김-민-지"·"김민지"가 모두 같은 "김민지"가 된다. 찾은 범위를 표로 되돌려 원문(clean)의 그 자리를 바꾼다.
    """
    out: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(clean):
        for c in _fold_char(ch):
            out.append(c)
            idx.append(i)
    return "".join(out), idx


def fold(text: str) -> str:
    """비교용 문자열만 필요할 때(이름 키·게이트 검사)."""
    return fold_with_map(clean_text(text))[0]


def fold_char(ch: str) -> str:
    return _fold_char(ch)


def is_word_char(ch: str) -> bool:
    """한 글자 이름의 '단독 낱말' 판정용. 한글·라틴·숫자·한자 등 글자면 True."""
    return any(c.isalnum() for c in unicodedata.normalize("NFKC", ch))


def clean_display_name(name: str | None) -> str:
    """표시 이름을 저장하기 전에 다듬는다: NFC, 제어·보이지 않는 문자 제거, 공백 한 칸으로 합치고 앞뒤 정리.

    저장된 이름이 정규화돼 있어야 가리기·게이트·삭제 시 지우기가 같은 글자를 찾는다(NFD로 저장된 이름은
    NFC 본문과 맞지 않았다 — 검증 지적).
    """
    if not name:
        return ""
    text = clean_text(name)
    text = "".join(" " if ch.isspace() else ch for ch in text
                   if ch.isspace() or not unicodedata.category(ch).startswith("C"))
    return re.sub(r" {2,}", " ", text).strip()
