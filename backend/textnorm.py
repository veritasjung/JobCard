"""이름·본문 비교용 유니코드 정규화 (Phase 0.2).

왜 따로 두나: 같은 이름이 화면에서는 똑같아 보여도 코드 포인트가 다르면(NFD로 분해된 한글, 글자 사이에 낀
zero-width space·soft hyphen, 전각 라틴 문자, NBSP·연속 공백, 대소문자) 글자 그대로 비교하는 가리기가 실명을
놓쳤다(검증 지적). 가리기(privacy.Pseudonymizer)·최종 게이트·근로자 삭제 시 직무 텍스트 지우기·표시 이름 저장이
모두 이 한 곳의 규칙을 쓰게 해, 한쪽만 고쳐져 서로 어긋나는 일을 막는다.

순수 함수만 둔다(DB·FastAPI 의존 없음) — schemas.py에서도 가져다 쓴다.
"""
from __future__ import annotations

import re
import unicodedata

# 화면에 보이지 않거나 글자 모양을 바꾸지 않는 문자. 이름 글자 사이에 끼면 비교를 깨뜨리므로 지운다.
# (soft hyphen, combining grapheme joiner, 아랍 문자 표시, 한글 채움 문자, 몽골 모음 구분자, zero-width
# space/non-joiner/joiner, 방향 표시, word joiner 등, 이형 선택자, BOM)
_IGNORABLE = (
    "\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0"
)
IGNORABLE_RE = re.compile(f"[{_IGNORABLE}]")


def clean_text(text: str) -> str:
    """AI로 보낼 본문의 기준 형태: 보이지 않는 문자를 지우고 NFC로 합친다.

    NFC를 먼저 하면 NFD로 분해돼 들어온 한글("ㄱ+ㅣ+ㅁ")이 완성형으로 합쳐져 이름과 같은 글자가 된다.
    보이지 않는 문자를 먼저 지워야 그 문자가 자모 사이에 끼어 있어도 합쳐진다.
    """
    if not text:
        return text or ""
    return unicodedata.normalize("NFC", IGNORABLE_RE.sub("", text))


def fold_with_map(clean: str) -> tuple[str, list[int]]:
    """비교용 문자열과, 그 각 글자가 원래 clean 문자열의 몇 번째 글자에서 왔는지의 표.

    - 글자마다 NFKC(전각 → 반각, 호환 문자 → 기본 문자) + casefold(라틴 대소문자 무시)를 한다.
    - 공백은 모두 뺀다. 그래서 "김 민지"·"김  민지"·"김\xa0민지"·"김\n민지"·"김민지"가 모두 같은 "김민지"가 된다.
    찾은 범위를 표로 되돌려 원문(clean)의 그 자리를 바꾼다 — 원문의 띄어쓰기·문장부호는 그대로 남는다.
    """
    out: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(clean):
        if ch.isspace():
            continue
        for c in unicodedata.normalize("NFKC", ch).casefold():
            if c.isspace() or IGNORABLE_RE.match(c):
                continue
            out.append(c)
            idx.append(i)
    return "".join(out), idx


def fold(text: str) -> str:
    """비교용 문자열만 필요할 때(이름 키·게이트 검사)."""
    return fold_with_map(clean_text(text))[0]


def fold_char(ch: str) -> str:
    return unicodedata.normalize("NFKC", ch).casefold()


def is_word_char(ch: str) -> bool:
    """한 글자 이름의 '단독 낱말' 판정용. 한글·라틴·숫자·한자 등 글자면 True."""
    return any(c.isalnum() for c in fold_char(ch))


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
