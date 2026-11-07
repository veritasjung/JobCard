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


# 글자(Lo) 범주지만 한국어 글에서 이름 글자 사이 구분자로 쓰이는 문자. 일반 범주만 보면 '글자'라 비교 사본에 남아
# "김ㆍ민ㆍ지"(아래아 U+318D를 가운뎃점 대신 씀), "김ㅡ민ㅡ지"(모음 ㅡ를 줄표 대신 씀)가 등록 이름과 맞지 않았다
# (5차 검증 라운드 3). 이 글자들은 단독으로 이름의 일부가 될 일이 없어 비교 사본에서 지운다(원문은 그대로 둔다).
# 수정 기호 문자(Lm: 장음 부호 ー U+30FC·ｰ U+FF70, ˑ U+02D1, ʼ U+02BC 등)는 범주째 지운다 — 모두 앞 글자를 꾸미는
# 기호라 이름 글자로 비교할 이유가 없다.
_SEPARATOR_LETTERS = frozenset({
    0x318D,  # ㆍ HANGUL LETTER ARAEA
    0x119E,  # ᆞ HANGUL JUNGSEONG ARAEA
    0xA78F,  # ꞏ LATIN LETTER SINOLOGICAL DOT
})
# 모음 ㅡ(U+3161·U+FFDA → NFKC U+1173)는 줄표 대신 쓰이기도 하지만("김ㅡ민ㅡ지") 풀어 쓴 이름의 진짜 모음이기도 하다
# ("ᄂ ᅳ ᆯ" = 늘). 그래서 일괄로 지우지 않고, 아래 자모 조합(_compose_jamo)에서 앞 초성과 묶이지 않은 ㅡ만 지운다.
_STRAY_EU = 0x1173

# 키릴·그리스(와 몇몇 라틴 IPA·아르메니아) 문자 중 라틴 글자와 모양이 같은 것 → 라틴 글자.
# 출처: Unicode Technical Standard #39 confusables.txt(https://www.unicode.org/Public/security/latest/confusables.txt)의
# 라틴 소문자 대상 항목 일부. casefold 뒤에 적용하므로 소문자만 둔다. 대문자만 라틴과 닮은 키릴 글자(В Н М Т К)는
# 대문자 모양 기준(в→b, н→h …), 그리스 글자는 소문자 모양 기준(η→n, ν→v, υ→u)으로 골랐다.
# 왜: "Jоhn Smіth"(키릴 о·і)는 화면에서 John Smith로 읽혀 LLM도 실명으로 읽지만, 글자가 달라 가리기와 게이트를 함께
# 빠져나갔다(5차 검증 라운드 3). 비교 사본에서만 바꾸므로 원문은 그대로 남는다. 진짜 키릴·그리스 이름도 등록 이름과
# 본문을 같은 규칙으로 접으므로 여전히 서로 맞는다(라틴 낱말과 더 잘 겹칠 뿐이다 — 더 많이 가리는 쪽).
_CONFUSABLES = {
    # 키릴
    "а": "a", "в": "b", "г": "r", "е": "e", "ѐ": "e", "ё": "e", "з": "3", "к": "k", "м": "m", "н": "h", "о": "o",
    "п": "n", "р": "p", "с": "c", "т": "t", "у": "y", "х": "x", "ь": "b", "ѕ": "s", "і": "i", "ї": "i", "ј": "j",
    "ԁ": "d", "ԛ": "q", "ԝ": "w", "һ": "h", "ӏ": "l", "ү": "y", "ҳ": "x", "ɡ": "g",
    # 그리스
    "α": "a", "β": "b", "γ": "y", "ε": "e", "ζ": "z", "η": "n", "ι": "i", "κ": "k", "μ": "u", "ν": "v", "ο": "o",
    "ρ": "p", "τ": "t", "υ": "u", "χ": "x", "ϲ": "c", "ϳ": "j", "ϱ": "p", "ς": "c",
    # 라틴 IPA·아르메니아
    "ɑ": "a", "ɩ": "i", "ı": "i", "ȷ": "j", "օ": "o", "հ": "h", "ս": "u",
}


def _dropped_in_fold(c: str) -> bool:
    if c.isspace() or is_invisible(c) or ord(c) in _SEPARATOR_LETTERS:
        return True
    cat = unicodedata.category(c)
    return cat[0] in ("P", "S", "Z") or cat in ("Mn", "Me", "Lm")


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
    - 이름 글자 사이 구분자로 쓰이는 Lo 글자(_SEPARATOR_LETTERS)와 Lm 범주는 지우고, 라틴과 모양이 같은 키릴·그리스
      글자는 라틴 글자로 바꾼다(_CONFUSABLES).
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
            out.append(_CONFUSABLES.get(d, d))
    return "".join(out)


# 자모 조합 표. 초성 19자 중 받침으로도 쓰이는 것 → 받침 번호(유니코드 한글 음절 구성 규칙의 T 번호).
_CHO_TO_JONG = {0: 1, 1: 2, 2: 4, 3: 7, 5: 8, 6: 16, 7: 17, 9: 19, 10: 20, 11: 21, 12: 22, 14: 23, 15: 24,
                16: 25, 17: 26, 18: 27}


def _is_cho(c: str) -> bool:
    return 0x1100 <= ord(c) <= 0x1112


def _is_jung(c: str) -> bool:
    return 0x1161 <= ord(c) <= 0x1175


def _is_jong(c: str) -> bool:
    return 0x11A8 <= ord(c) <= 0x11C2


def _compose_jamo(chars: list[str], starts: list[int], ends: list[int],
                  strict: bool = False) -> tuple[list[str], list[int], list[int]]:
    """비교 사본에서 낱자모를 음절로 다시 묶는다(초성+중성(+종성) → 완성형).

    왜: NFD로 푼 이름 사이에 공백·문장부호를 넣거나("ᄅ ᅩ ᄌ ᅡ"), 호환 자모로 풀어 쓰면("ㅁㅣㄴㅈㅣ") clean_text의
    NFC가 합치지 못한다(사이에 다른 글자가 있다). 비교 사본은 그 사이 글자를 지우지만 자모는 낱자로 남아 등록 이름
    "로자"·"민지"와 맞지 않았고, LLM·Google TTS는 그대로 이름으로 읽었다(5차 검증 라운드 3 재실행에서 찾음).
    호환 자모의 자음은 NFKC가 늘 초성으로 바꾸므로, 음절 뒤에 오고 다음이 모음이 아닌 초성은 받침으로 본다.
    앞 초성과 묶이지 않은 ㅡ는 줄표 대신 쓴 구분자로 보고 지운다("김ㅡ민ㅡ지").

    strict: 초성을 받침으로 붙일지 애매한 자리에서 붙이지 않는 갈래. "민지ㅋㅋ"의 'ㅋ'는 받침이 아니라 웃음 표시인데,
    늘 붙이면 "민짘ᄏ"이 되어 이름이 비교 사본에서 사라졌다(라운드 3 재현 u1.py 재실행에서 찾음). 그래서 strict
    갈래는 '이번에 자모로 묶은 음절 뒤 + 다음이 또 자모로 쓴 음절의 시작(초성+중성)'일 때만 초성을 받침으로 붙인다
    ("ㅁㅣㄴㅈㅣ"의 ㄴ). 받침 전용 자모(U+11A8–11C2)는 애매하지 않아 두 갈래 모두 붙인다. 호출한 쪽
    (fold_variants)이 두 갈래를 모두 보고 어느 한쪽에서라도 이름이 나오면 이름으로 본다(fail-closed).
    """
    out_c: list[str] = []
    out_s: list[int] = []
    out_e: list[int] = []
    composed: list[bool] = []  # out_c의 각 글자가 이번에 자모로 묶은 음절인지
    n = len(chars)

    def jamo_syllable_at(k: int) -> bool:
        return k + 1 < n and _is_cho(chars[k]) and _is_jung(chars[k + 1])

    def cho_as_tail(k: int, prev_composed: bool) -> int | None:
        """chars[k](초성)를 앞 음절의 받침으로 붙일 때의 받침 번호. 붙이지 않으면 None."""
        if jamo_syllable_at(k):
            return None  # 다음이 모음이면 새 음절의 초성이다
        if strict and not (prev_composed and jamo_syllable_at(k + 1)):
            return None
        return _CHO_TO_JONG.get(ord(chars[k]) - 0x1100)

    i = 0
    while i < n:
        c = chars[i]
        if jamo_syllable_at(i):
            lead, vowel, tail = ord(c) - 0x1100, ord(chars[i + 1]) - 0x1161, 0
            end = ends[i + 1]
            j = i + 2
            if j < n:
                if _is_jong(chars[j]):
                    tail, end, j = ord(chars[j]) - 0x11A7, ends[j], j + 1
                elif _is_cho(chars[j]):
                    code = cho_as_tail(j, True)
                    if code:
                        tail, end, j = code, ends[j], j + 1
            out_c.append(chr(0xAC00 + (lead * 21 + vowel) * 28 + tail))
            out_s.append(starts[i])
            out_e.append(end)
            composed.append(True)
            i = j
            continue
        if out_c and 0xAC00 <= ord(out_c[-1]) <= 0xD7A3 and (ord(out_c[-1]) - 0xAC00) % 28 == 0:
            # 받침 없는 음절 뒤에 떨어져 온 받침("미 ᆫ지", "미ㄴ지")
            code = None
            if _is_jong(c):
                code = ord(c) - 0x11A7
            elif _is_cho(c):
                code = cho_as_tail(i, composed[-1])
            if code:
                out_c[-1] = chr(ord(out_c[-1]) + code)
                out_e[-1] = ends[i]
                i += 1
                continue
        if ord(c) == _STRAY_EU:
            i += 1
            continue
        out_c.append(c)
        out_s.append(starts[i])
        out_e.append(ends[i])
        composed.append(False)
        i += 1
    return out_c, out_s, out_e


def _fold_raw(clean: str) -> tuple[list[str], list[int], list[int], bool]:
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    has_jamo = False
    for i, ch in enumerate(clean):
        for c in _fold_char(ch):
            chars.append(c)
            starts.append(i)
            ends.append(i + 1)
            if 0x1100 <= ord(c) <= 0x11FF:
                has_jamo = True
    return chars, starts, ends, has_jamo


def fold_with_spans(clean: str) -> tuple[str, list[int], list[int]]:
    """비교용 문자열과, 그 각 글자가 clean 문자열의 어느 범위([시작, 끝))에서 왔는지의 표.

    글자마다 _fold_char를 적용한다. 공백·문장부호·결합 부호 등은 빠지므로 "김 민지"·"김\\xa0민지"·"김\\n민지"·
    "김-민-지"·"김민지"가 모두 같은 "김민지"가 된다. 떨어진 낱자모는 음절로 다시 묶는다(_compose_jamo) — 그래서
    비교 사본의 한 글자가 원문 여러 글자에서 올 수 있어 시작·끝을 따로 둔다. 찾은 범위를 표로 되돌려 원문(clean)의
    그 자리를 바꾼다. 이름 찾기는 fold_variants로 애매한 받침 자리의 다른 갈래까지 본다.
    """
    chars, starts, ends, has_jamo = _fold_raw(clean)
    if has_jamo:
        chars, starts, ends = _compose_jamo(chars, starts, ends)
    return "".join(chars), starts, ends


def fold_variants(clean: str) -> list[tuple[str, list[int], list[int]]]:
    """이름 찾기용 비교 사본들: [기본 갈래] 또는 [기본 갈래, strict 갈래](낱자모가 있고 두 갈래가 다를 때).

    왜: 음절 뒤에 붙은 호환 자음은 받침("미ㄴ지" = 민지)일 수도, 웃음 같은 표시("민지ㅋㅋ")일 수도 있다. 한 사본만
    만들면 어느 쪽을 골라도 다른 쪽에서 이름을 놓친다. 가리기·최종 게이트·묘비 대조는 두 갈래를 모두 본다.
    """
    chars, starts, ends, has_jamo = _fold_raw(clean)
    if not has_jamo:
        return [("".join(chars), starts, ends)]
    loose = _compose_jamo(chars, starts, ends)
    strict = _compose_jamo(chars, starts, ends, strict=True)
    out = [("".join(loose[0]), loose[1], loose[2])]
    if strict[0] != loose[0]:
        out.append(("".join(strict[0]), strict[1], strict[2]))
    return out


def fold_with_map(clean: str) -> tuple[str, list[int]]:
    """fold_with_spans의 (비교용 문자열, 각 글자의 시작 자리)."""
    folded, starts, _ = fold_with_spans(clean)
    return folded, starts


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


# 이름 조각을 나눌 때 괄호 안은 이름이 아니라 구별용 설명("김민지(주방)")으로 본다.
BRACKETED_RE = re.compile(r"[(\[{（［｛【〔「『<〈《][^)\]}）］｝】〕」』>〉》]*[)\]}）］｝】〕」』>〉》]?")


def name_tokens(name: str) -> list[str]:
    """이름을 글자 덩어리로 나눈다: 공백·문장부호·숫자에서 끊고, 한글과 다른 문자(라틴 등)가 바뀌는 곳에서도 끊는다.

    괄호 안은 구별용 설명으로 보고 뺀다(괄호 밖에 글자가 없으면 괄호 안을 쓴다).
    """
    clean = clean_display_name(name)
    outside = BRACKETED_RE.sub(" ", clean)
    src = unicodedata.normalize("NFKC", outside if fold(outside) else clean)
    tokens: list[str] = []
    cur: list[str] = []
    cur_hangul = None
    for ch in src:
        # 비교 사본에서 지우는 글자(Lm 장음 부호, 아래아 구분자 등)는 이름 글자로 세지 않는다.
        if not ch.isalpha() or not _fold_char(ch):
            if cur:
                tokens.append("".join(cur))
            cur, cur_hangul = [], None
            continue
        h = "가" <= ch <= "힣"
        if cur and h != cur_hangul:
            tokens.append("".join(cur))
            cur = []
        cur.append(ch)
        cur_hangul = h
    if cur:
        tokens.append("".join(cur))
    return tokens[:8]


def name_core(name: str) -> str:
    """이름의 '핵심': 괄호 안 설명·숫자·문장부호·한 글자 꼬리표를 떼고 남은 가장 긴 글자 덩어리(비교 사본 꼴).

    왜: 등록 길이 검사가 괄호·숫자·한 글자 라틴 꼬리표·문장부호까지 세서 "민(주방)"·"민1"·"민 B"·"민."이 두 글자
    검사를 통과했다. 사람들은 이 근로자를 "민"으로 부르는데, 한 글자는 부분 문자열로 가릴 수 없어 그대로 나갔다
    (5차 검증 라운드 3). schemas.WorkerCreate/WorkerUpdate가 이 핵심이 두 글자 이상인지 본다.
    """
    best = ""
    for t in name_tokens(name or ""):
        f = fold(t)
        if len(f) > len(best):
            best = f
    return best
