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


# 이름 글자 사이 구분자로 쓰이는 글자. 일반 범주로는 글자(Lo)·숫자(Nl/No)라 비교 사본에 남아 "김ㆍ민ㆍ지"(아래아 U+318D를
# 가운뎃점 대신 씀)·"민ᐧ수"(캐나다 음절 문자 가운뎃점 U+1427)·"민꠰수"(북인도 분수 기호)가 등록 이름과 맞지 않았다
# (5차 검증 라운드 3·라운드 4-1). 이 글자들은 이름의 일부가 될 일이 없어 비교 사본에서 늘 지운다(원문은 그대로 둔다).
# 수정 기호 문자(Lm: 장음 부호 ー U+30FC·ｰ U+FF70, ˑ U+02D1 등)와 띄어 쓰는 결합 부호(Mc: 한글 방점 U+302E·U+302F)는
# 범주째 지운다. 출처: Unicode Technical Standard #39 confusables.txt에서 '·'(U+00B7)·'-'·'|'로 접히는 글자 일부.
_SEPARATOR_LETTERS = frozenset({
    0x318D,  # ㆍ HANGUL LETTER ARAEA
    0x119E,  # ᆞ HANGUL JUNGSEONG ARAEA
    0x11A2,  # ᆢ HANGUL JUNGSEONG SSANGARAEA
    0xA78F,  # ꞏ LATIN LETTER SINOLOGICAL DOT
    0x1427,  # ᐧ CANADIAN SYLLABICS FINAL MIDDLE DOT (UTS #39: → U+00B7)
    0x1428,  # ᐨ CANADIAN SYLLABICS FINAL SHORT HORIZONTAL STROKE (→ '-')
    0x3127,  # ㄧ BOPOMOFO LETTER I (一와 모양이 같다)
    0x3021,  # 〡 HANGZHOU NUMERAL ONE
    0x3006,  # 〆 IDEOGRAPHIC CLOSING MARK
    *range(0xA830, 0xA83A),  # ꠰–꠹ NORTH INDIC FRACTION/QUARTER MARKS (세로줄 모양)
})
# 단독으로는 진짜 글자일 수 있지만 이름 글자 사이에서는 구분자로 쓰이는 글자(一 丨 ㅡ ㅣ ǀ 등). 늘 지우면 한자 이름 '一'·
# 풀어 쓴 모음이 사라지므로, 비교 사본에서는 '한글 음절 사이에 낀 다른 글자'(_drop_between)·'앞 초성과 묶이지 않은
# ㅡ/ㅣ'(_compose_jamo)로 문맥을 보고 지운다. 한 글자 이름 자리 판정(is_word_char)에서는 늘 낱말 경계로 본다.
_SEPARATOR_LIKE = frozenset({
    *_SEPARATOR_LETTERS,
    0x4E00, 0x4E28, 0x2F00, 0x2F01,  # 一 丨 ⼀ ⼁
    0x3161, 0x3163, 0x1173, 0x1175, 0xFFDA, 0xFFDC,  # ㅡ ㅣ (호환·조합형·반각)
    0x01C0, 0x30FC, 0xFF70,  # ǀ ー ｰ
})
# 모음 ㅡ(U+3161·U+FFDA → NFKC U+1173)·ㅣ(U+3163·U+FFDC → U+1175)는 줄표·세로줄 대신 쓰이기도 하지만("김ㅡ민ㅡ지",
# "민ㅣ수") 풀어 쓴 이름의 진짜 모음이기도 하다("ᄂ ᅳ ᆯ" = 늘). 그래서 일괄로 지우지 않고, 자모 조합(_compose_jamo)에서
# 앞 초성과 묶이지 않은 것만 지운다.
_STRAY_VOWELS = frozenset({0x1173, 0x1175})

# 라틴 글자와 모양이 같은 다른 문자 → 라틴 글자(비교 사본 전용).
# 출처: Unicode Technical Standard #39 confusables.txt(https://www.unicode.org/Public/security/latest/confusables.txt,
# 15.1 기준)에서 대상이 라틴 글자 하나인 항목 중 키릴·그리스·체로키·리수·콥트·아르메니아·라틴 작은 대문자(small
# capital)·IPA 글자를 골라 손으로 옮겼다(외부 파일을 실행 중에 읽지 않는다). 대소문자를 접기 '전에' 이 표를 먼저 본다 —
# 그리스 대문자 Η·Μ·Ν·Υ는 소문자로 접으면 η·μ·ν·υ(n·u·v·u 모양)가 되어 대문자 모양(H·M·N·Y)과 다른 글자로 갔다
# (라운드 4-1: "Μike"·"JOΗN"이 가리기·게이트·TTS 게이트를 모두 빠져나갔다). 그래서 대문자는 대문자 모양 기준,
# 소문자는 소문자 모양 기준으로 각각 적는다.
# 왜: "Jоhn Smіth"(키릴 о·і)·"Maꭇia"·"AɴɴA"는 화면에서 라틴 이름으로 읽혀 LLM·TTS도 실명으로 읽지만, 글자가 달라
# 가리기와 게이트를 빠져나갔다. 비교 사본에서만 바꾸므로 원문은 그대로 남는다. 진짜 키릴·그리스 이름도 등록 이름과 본문을
# 같은 규칙으로 접으므로 여전히 서로 맞는다(라틴 낱말과 더 잘 겹칠 뿐이다 — 더 많이 가리는 쪽).
_CONFUSABLE_GROUPS = {
    # ɐ(U+0250 TURNED A): confusables.txt에는 없지만 "ɐnnɐ"가 Anna로 읽혀 쓰였다(라운드 5-2 uni.py). 소문자 a 모양만 넣는다.
    "a": "аАαΑɑᴀᎪꓮⲀⲁ⍺ɐ",
    "b": "вВьЬβΒʙᏴꓐⲂⲃᏏ",
    "c": "сСϲϹᴄᏟꓚⲤⲥ",
    "d": "ԁᴅᎠꓓ",
    "e": "еЕεΕҽᴇᎬꓰ℮ꬲ",
    "f": "ꓝϜꜰ",
    "g": "ɡɢԍԌᏀᏳꓖց",
    "h": "һҺнНΗʜᎻꓧⲎⲏհ",
    "j": "јЈϳͿȷᴊᎫꓙ",
    "k": "кКκΚᴋᏦꓗⲔⲕĸ",
    "l": "ӏӀІіΙιıɩɪʟǀƖᎥꓲꓡᏞⲒⲓᛁاון١۱Ⳑⳑ",  # Ⳑ·ⳑ: COPTIC L-SHAPED HA(UTS #39 → L, 라운드 5-1)
    "m": "мМΜᴍᎷꓟⲘⲙϺ",
    "n": "пηΝɴꓠⲚⲛոռᥒ",
    # Ꮎ(U+13BE CHEROKEE LETTER NA)·ߋ(U+07CB NKO LETTER EE): confusables.txt → O/o(라운드 5-2 uni.py — "Ꮎliver"·"Sߋfia")
    "o": "оОοΟσօՕⲞⲟᴏꓳסهဝөӨᎾߋ",
    "p": "рРρΡϱⲢⲣᴘᏢꓑ",
    "q": "ԛԚգզ",
    "r": "гᴦʀᎡᏒꓣⲅꭇ",
    "s": "ѕЅꜱᏚᏕꓢƽՏ",
    "t": "тТτΤᴛᎢꓔⲦⲧ",
    "u": "υμսՍᴜꓴʋц",  # ц(키릴 tse): confusables.txt에는 없지만 꼬리만 다른 u 모양이라 "Łцkasz"로 쓰였다(라운드 5-1)
    "v": "νѵѴᴠᏙꓦʌ",
    "w": "ѡωԝԜᴡᎳᏔꓪաɯ",
    "x": "хХχΧҳⲬⲭꓫ",
    "y": "уУүҮΥγʏᎩᎽꓬϒ",
    "z": "ΖζᴢᏃꓜ",
    "3": "з",
}
_CONFUSABLES: dict[str, str] = {}
for _latin, _chars in _CONFUSABLE_GROUPS.items():
    for _c in _chars:
        _CONFUSABLES.setdefault(_c, _latin)
        # 체로키 대문자는 소문자(U+AB70–ABBF)로 접히는데 모양이 같다(작은 대문자꼴). 소문자도 같은 라틴 글자로 둔다.
        if 0x13A0 <= ord(_c) <= 0x13F5:
            for _low in {_c.lower(), _c.casefold()}:
                if _low != _c:
                    _CONFUSABLES.setdefault(_low, _latin)
# 서로 헷갈리는 라틴 글자·숫자를 한 꼴로 모은다(UTS #39 skeleton의 i/l/I/1, 0/O). "Iopez"(대문자 I)·"Smӏth"(키릴 ӏ를 i
# 자리에)·"J0hn"이 등록 이름과 맞지 않았다(라운드 4-1). 등록 이름과 본문을 같은 규칙으로 접으므로 서로 맞는다.
_SKELETON = {"i": "l", "1": "l", "0": "o"}


# 획·막대·갈고리가 붙은 라틴 글자(Đ·Ł·Ø·Ħ·Ŧ·Ɉ·ʝ·ɨ·ʉ·ɵ…)는 NFD로 분해되지 않아 접기가 그대로 두었다. 그래서 등록 이름
# "Đức"·"Łukasz"·"Søren"과 본문 "Duc"·"Lukasz"·"Soren"(또는 그 반대)이 서로 다른 이름이 되어 현재 이름·묘비·TTS
# 게이트를 모두 빠져나갔다(5차 검증 라운드 4-2). 베트남·폴란드·북유럽 이름은 국내 근로자에게 흔해 일부러 꾸민 글이
# 아니어도 생긴다. 출처: Unicode 문자 이름 'LATIN … LETTER X WITH STROKE/BAR/HOOK …'(UnicodeData.txt)과 UTS #39
# confusables.txt(ø → o + U+0338, ħ → h + U+0335처럼 '기본 글자 + 결합 부호'로 접히는 항목), CLDR Latin-ASCII 음역
# (æ → ae, œ → oe, þ → th, ŋ → n). 이름 규칙으로 못 잡는 글자만 아래 표에 손으로 적는다.
_LATIN_BASE_EXTRA = {
    "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe", "þ": "th", "Þ": "th", "ð": "d", "Ð": "d", "ŋ": "n", "Ŋ": "n",
    "ꬰ": "a", "ƛ": "l", "ꞵ": "b", "ɸ": "f", "ʃ": "s", "ʒ": "z", "ɣ": "y", "ƍ": "g", "ĳ": "ij", "Ĳ": "ij",
}
# 'LATIN SMALL LETTER D WITH STROKE', 'LATIN CAPITAL LETTER O WITH STROKE AND ACUTE', 'LATIN SMALL LETTER U BAR',
# 'LATIN SMALL LETTER BARRED O', 'LATIN LETTER SMALL CAPITAL A', 'LATIN LETTER SIDEWAYS O' 꼴. TURNED·REVERSED·INVERTED는
# 모양이 다른 글자라(ɐ·ǝ·ɹ) 넣지 않는다.
_LATIN_NAME_RE = re.compile(
    r"^LATIN (?:SMALL |CAPITAL )?LETTER (?:SMALL CAPITAL |BARRED |SIDEWAYS |)([A-Z])(?: WITH .+| BAR)?$")
# 보충 평면의 둘러싼 라틴 글자(🄰 SQUARED, 🅐 NEGATIVE CIRCLED, 🅰 NEGATIVE SQUARED)와 지역 표시 글자(🇦, REGIONAL
# INDICATOR SYMBOL LETTER A)는 NFKC가 풀지 않고 범주가 So(기호)라 비교 사본에서 지워졌다. 그래서 "🅹🅾🅷🅽"·"🇦🇳🇳🇦"가
# 빈 문자열이 되어 모든 게이트를 지나갔다(라운드 4-2). 이름에 'LATIN CAPITAL/SMALL LETTER X'나 'REGIONAL INDICATOR
# SYMBOL LETTER X'가 든 기호는 그 글자로 접는다.
_ENCLOSED_LATIN_RE = re.compile(r"(?:LATIN (?:CAPITAL|SMALL) LETTER|REGIONAL INDICATOR SYMBOL LETTER) ([A-Z])$")


@lru_cache(maxsize=8192)
def latin_base(c: str) -> str:
    """획·막대가 붙은 라틴 글자·둘러싼 라틴 기호의 기본 글자(소문자). 해당하지 않으면 빈 문자열."""
    if c in _LATIN_BASE_EXTRA:
        return _LATIN_BASE_EXTRA[c]
    if c.isascii() or unicodedata.category(c)[0] in ("M", "C", "Z", "N"):
        return ""
    name = unicodedata.name(c, "")
    m = _LATIN_NAME_RE.match(name)
    if m is None and unicodedata.category(c)[0] == "S":
        m = _ENCLOSED_LATIN_RE.search(name)
    return m.group(1).lower() if m else ""


def _dropped_in_fold(c: str) -> bool:
    if c.isspace() or is_invisible(c) or ord(c) in _SEPARATOR_LETTERS:
        return True
    cat = unicodedata.category(c)
    return cat[0] in ("P", "S", "Z") or cat in ("Mn", "Me", "Mc", "Lm")


def _confusable(c: str) -> str:
    v = _CONFUSABLES.get(c, c)
    return _SKELETON.get(v, v)


@lru_cache(maxsize=16384)
def _fold_char(ch: str) -> str:
    """비교 사본에서 글자 하나가 바뀌는 꼴(빈 문자열이면 지운다).

    - 공백·보이지 않는 문자·결합 부호(Mn/Me/Mc)·문장부호(P*)·기호(S*)는 지운다. 그래서 "김 민지"·"김.민.지"·"김·민·지"·
      "Anne-Marie"/"Anne Marie"·"O'Neil"/"ONeil"·"민😀지"가 모두 같은 글자가 된다(검증 지적: 글자 사이 문장부호).
      이름과 상관없는 문장부호까지 비교에서 빠지므로 "김. 민지"처럼 문장을 건너 이름이 맞는 일이 생길 수 있다 —
      더 많이 가리는 쪽(fail-closed)이라 감수한다. 원문의 문장부호는 되돌릴 때 그대로 돌아온다.
    - 한글 완성형은 그대로 둔다(NFKD로 풀면 자모가 되어 이름과 맞지 않는다).
    - 그 밖의 글자는 NFKC(전각 → 반각, 호환 문자 → 기본 문자)를 '먼저' 하고, 그 결과 글자마다 범주를 본다. 예전에는
      원래 글자의 범주를 먼저 봐서 동그라미·괄호 글자(Ⓐⓝⓝⓐ·⒜⒩⒩⒜ — 범주 So)가 기호로 지워져 이름이 비교 사본에서
      사라졌다(라운드 4-1). 그 뒤 NFKD로 악센트를 떼고, 대소문자를 접기 전·후에 유사 문자 표(_CONFUSABLES)를 본다.
      터키어 'İ'는 casefold하면 i + U+0307이 되는데, 결합 부호를 지우므로 'i'가 된다.
    - 이름 글자 사이 구분자로 쓰이는 글자(_SEPARATOR_LETTERS)와 Lm 범주는 지운다.
    """
    if 0xAC00 <= ord(ch) <= 0xD7A3:
        return ch
    if ch.isspace() or is_invisible(ch) or ord(ch) in _SEPARATOR_LETTERS:
        return ""
    if ch in _CONFUSABLES:
        # 유사 문자 표를 NFKC '전에' 먼저 본다. 왜: 그리스 반달 시그마 ϲ(U+03F2)·Ϲ(U+03F9)는 NFKC가 ς·Σ로 바꾸고,
        # casefold가 σ로 접은 뒤 표에서 o가 되어 "Petroviϲ"가 "petrovlo"로 접혔다(라운드 5-1 — 화면에서는 c로 읽힌다).
        return _confusable(ch)
    out = []
    for c in unicodedata.normalize("NFKC", ch):
        if 0xAC00 <= ord(c) <= 0xD7A3:
            out.append(c)
            continue
        for d in unicodedata.normalize("NFKD", c):
            if d in _CONFUSABLES:
                # 대소문자를 접기 전의 모양으로 먼저 본다(그리스 대문자 Η → h, 소문자 η → n).
                out.append(_confusable(d))
                continue
            # 획·막대 라틴 글자(Đ → d)와 둘러싼 라틴 기호(🅐 → a)는 기호로 지우기 '전에' 기본 글자로 접는다.
            base = latin_base(d)
            if base:
                out.append("".join(_confusable(b) for b in base))
                continue
            if _dropped_in_fold(d):
                continue
            for e in unicodedata.normalize("NFKD", d.casefold()):
                if _dropped_in_fold(e):
                    continue
                base = latin_base(e)
                out.append("".join(_confusable(b) for b in base) if base else _confusable(e))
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
    앞 초성과 묶이지 않은 ㅡ·ㅣ는 줄표·세로줄 대신 쓴 구분자로 보고 지운다("김ㅡ민ㅡ지", "민ㅣ수" — 라운드 4-1).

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
        if ord(c) in _STRAY_VOWELS:
            i += 1
            continue
        out_c.append(c)
        out_s.append(starts[i])
        out_e.append(ends[i])
        composed.append(False)
        i += 1
    return out_c, out_s, out_e


# 낱자모 초성 바로 뒤에서 모음 ㅣ 대신 쓰이는 세로줄 모양 글자("민ㅈl", "민ㅈ1", "민ㅈ|" — 라운드 4-2).
_I_LIKE = frozenset("lI1|ǀıӏ丨¦│｜")


# 게이트 갈래에서만 라틴 글자로 읽는 숫자·기호(leetspeak). 가리기에는 쓰지 않는다: "5개"·"$5"·"3번" 같은 글이 이름
# 조각과 맞아 가려지면 오탐이 늘기 때문이다. 걸리면 가리지 않고 막는다.
# - 5·$ → s("5mith"·"$mith" — 라운드 4-3 a4_variants)
# - 4·@ → a, 3 → e, 7 → t, ! → i("4nna"·"Ahm3d"·"Smi7h"·"M!nji" — 라운드 5-1). i는 skeleton 규칙으로 l이 된다.
# - | ¦ │ ｜ → l("Mü|ler" — 라운드 5-1). 기본 사본은 기호로 지워 "muler"가 되어 "müller"와 맞지 않았다.
# - 8 → b, 9 → g("N9uyễn"·"8ảo"·"O'8rien" — 라운드 5-2 n1_new).
_LEET = {"5": "s", "$": "s", "＄": "s", "５": "s", "4": "a", "４": "a", "@": "a", "＠": "a", "3": "e", "３": "e",
         "7": "t", "７": "t", "!": "l", "！": "l", "|": "l", "¦": "l", "│": "l", "｜": "l",
         "8": "b", "８": "b", "9": "g", "９": "g"}
_S_LIKE = frozenset(_LEET)  # 옛 이름 호환


@lru_cache(maxsize=8192)
def is_mark_letter(ch: str) -> bool:
    """위·아래 첨자 글자, 수정 기호 글자(Lm), 서수 표시(ª º)인지 — 이름 글자 사이에 끼워 넣는 구분자로 쓰인다.

    NFKC는 이 글자들을 보통 글자로 바꾼다("Jʰohn" → jhohn, "A¹nna" → a1nna → alnna, "Aºnna" → aonna). 그래서 라틴
    이름 글자 사이에 끼면 가리기·게이트를 모두 빠져나갔다(라운드 5-1 — 한글 음절 사이는 _between_drop이 이미 지웠다).
    """
    if ch in "ªº":
        return True
    if unicodedata.category(ch) == "Lm":
        return True
    return unicodedata.decomposition(ch).startswith(("<super>", "<sub>"))


def _fold_raw(clean: str, jamo_i: bool = False, s_like: bool = False,
              drop_marks: bool = False) -> tuple[list[str], list[int], list[int], bool]:
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    has_jamo = False
    for i, ch in enumerate(clean):
        if drop_marks and is_mark_letter(ch):
            continue  # 게이트 갈래: 첨자·수정 기호 글자를 구분자로 보고 지운다("Jʰohn" → john)
        if s_like and ch in _LEET:
            chars.append(_LEET[ch])
            starts.append(i)
            ends.append(i + 1)
            continue
        if jamo_i and chars and _is_cho(chars[-1]) and ch in _I_LIKE:
            chars.append("ᅵ")
            starts.append(i)
            ends.append(i + 1)
            continue
        for c in _fold_char(ch):
            chars.append(c)
            starts.append(i)
            ends.append(i + 1)
            if 0x1100 <= ord(c) <= 0x11FF:
                has_jamo = True
    return chars, starts, ends, has_jamo


def _is_syllable(c: str) -> bool:
    return 0xAC00 <= ord(c) <= 0xD7A3


def _is_ascii_letter(c: str) -> bool:
    return "a" <= c <= "z"


@lru_cache(maxsize=4096)
def _is_latin_script(c: str) -> bool:
    return unicodedata.name(c, "").startswith("LATIN")


def _between_drop(c: str, left: str, right: str, src_char: str) -> bool:
    """비교 사본에서 left·right 사이에 낀 c를 구분자로 보고 지울지. src_char: c가 나온 원문 글자."""
    if _is_syllable(left) and _is_syllable(right):
        if _is_syllable(c):
            return False
        # 라틴 글자·숫자는 남긴다(별칭 "근로자 A가"의 A, "민ⓐⓑ"처럼 이름에 붙은 꼬리표, "알바1호"·"알바2호"처럼 숫자로만
        # 구별되는 이름). 다만 세로줄 모양(i/l/I/1 → 'l', ǀ·ӏ 등 _SEPARATOR_LIKE)은 구분자로 보고 지운다("김ǀ민ǀ지").
        # º(U+00BA)·ª(U+00AA)·ᵃ·ⁱ 같은 위·아래 첨자 글자는 NFKC 뒤에 ASCII 'o'·'a'가 되지만 원문에서는 점·줄 모양
        # 구분자로 쓰인다("유º리" — 라운드 4-2). 원문 글자의 분해 태그로 가린다.
        if unicodedata.decomposition(src_char).startswith(("<super>", "<sub>")):
            return True
        return not (c.isascii() and c.isalnum() and c != "l" and ord(src_char) not in _SEPARATOR_LIKE)
    if _is_ascii_letter(left) and _is_ascii_letter(right):
        # 라틴이 아닌 글자(가나·키릴 И 등)도 구분자로 보고 지운다("Jアohn"). 이 때문에 "Mr. Иван"의 И가 사라져(mrbah)
        # 키릴 이름을 놓쳤는데(5차 검증 라운드 5-2 n3_probe), fold_variants가 '지우지 않은' 갈래를 함께 보아 잡는다.
        return not (c.isascii() and c.isalnum()) and not _is_latin_script(c) and not _is_syllable(c)
    if left.isalpha() and right.isalpha() and ord(src_char) in _SEPARATOR_LIKE:
        # 그리스·키릴·한자 글자 사이의 一·丨·ㄧ("Α一λέξης"·"李一明一浩" — 라운드 5-2 n1_new). 목록에 있는 구분자만 지운다.
        return True
    return False


def _drop_between(chars: list[str], starts: list[int], ends: list[int],
                  src: str) -> tuple[list[str], list[int], list[int]]:
    """한글 음절 사이(또는 라틴 글자 사이)에 낀 다른 문자 1~2개를 지운다.

    왜: 구분자로 쓰이는 글자는 끝이 없다 — 一(U+4E00)·丨·ㄧ·〡·반각 자모·숫자·한자… 목록(_SEPARATOR_LETTERS)에 없는
    글자를 이름 글자 사이에 넣으면 "김一민一지"가 등록 이름 "김민지"와 맞지 않아 가리기·게이트·TTS 게이트를 모두
    빠져나갔다(라운드 4-1). 한국어 글에서 한글 음절 두 개 사이에 다른 문자가 한두 개 끼는 일은 드물고, 이름 키도 같은
    규칙으로 접으므로 비교 사본에서는 지운다(더 많이 가리는 쪽). 라틴 글자·숫자(별칭 "근로자 A"의 A)는 남긴다.
    라틴 이름 사이에는 라틴·숫자가 아닌 글자 하나만 지운다("Mi一ke").
    """
    n = len(chars)
    if n < 3:
        return chars, starts, ends
    drop = [False] * n
    i = 1
    while i < n - 1:
        left = chars[i - 1]
        if not drop[i - 1] and left.isalpha():
            max_run = 2 if _is_syllable(left) else 1  # 라틴 글자 사이는 한 글자만
            matched = False
            for run in range(1, max_run + 1):
                j = i + run
                if j >= n:
                    break
                if all(_between_drop(chars[k], left, chars[j], src[starts[k]]) for k in range(i, j)):
                    for k in range(i, j):
                        drop[k] = True
                    i, matched = j, True
                    break
            if matched:
                continue
        i += 1
    if not any(drop):
        return chars, starts, ends
    keep = [k for k in range(n) if not drop[k]]
    return [chars[k] for k in keep], [starts[k] for k in keep], [ends[k] for k in keep]


def _merge_rn(chars: list[str], starts: list[int], ends: list[int]) -> tuple[list[str], list[int], list[int]] | None:
    """라틴 'rn'을 'm'으로 합친 갈래(UTS #39 skeleton: rn → m). 'rn'이 없으면 None.

    왜: "Srnith"·"rnaria"는 화면에서 Smith·maria로 읽히는데 글자가 달라 가리기·게이트를 빠져나갔다(라운드 4-1).
    기본 사본에서 늘 합치면 "Mar Nelson"(공백은 비교 사본에서 빠진다)이 "mamelson"이 되어 조각 키 "nelson"을 놓치므로,
    합친 꼴은 따로 한 갈래로 본다(fold_variants). 이름 키 쪽은 'rn'을 'm'으로 바꾼 키를 함께 둔다(rn_variant).
    """
    if not any(chars[k] == "r" and chars[k + 1] == "n" for k in range(len(chars) - 1)):
        return None
    oc: list[str] = []
    os_: list[int] = []
    oe: list[int] = []
    k = 0
    while k < len(chars):
        if chars[k] == "r" and k + 1 < len(chars) and chars[k + 1] == "n":
            oc.append("m")
            os_.append(starts[k])
            oe.append(ends[k + 1])
            k += 2
            continue
        oc.append(chars[k])
        os_.append(starts[k])
        oe.append(ends[k])
        k += 1
    return oc, os_, oe


def rn_variant(key: str) -> str:
    """이름 키의 'rn' → 'm' 꼴(_merge_rn과 같은 규칙). 'rn'이 없으면 빈 문자열."""
    return key.replace("rn", "m") if "rn" in key else ""


def fold_with_spans(clean: str) -> tuple[str, list[int], list[int]]:
    """비교용 문자열과, 그 각 글자가 clean 문자열의 어느 범위([시작, 끝))에서 왔는지의 표.

    글자마다 _fold_char를 적용한다. 공백·문장부호·결합 부호 등은 빠지므로 "김 민지"·"김\xa0민지"·"김\n민지"·
    "김-민-지"·"김민지"가 모두 같은 "김민지"가 된다. 떨어진 낱자모는 음절로 다시 묶고(_compose_jamo), 한글 음절 사이에
    낀 다른 문자는 지운다(_drop_between) — 그래서 비교 사본의 한 글자가 원문 여러 글자에서 올 수 있어 시작·끝을 따로
    둔다. 찾은 범위를 표로 되돌려 원문(clean)의 그 자리를 바꾼다. 이름 찾기는 fold_variants로 다른 갈래까지 본다.
    """
    chars, starts, ends, has_jamo = _fold_raw(clean)
    if has_jamo:
        chars, starts, ends = _compose_jamo(chars, starts, ends)
    chars, starts, ends = _drop_between(chars, starts, ends, clean)
    return "".join(chars), starts, ends


def _drop_ascii_between(chars: list[str], starts: list[int],
                        ends: list[int]) -> tuple[list[str], list[int], list[int]] | None:
    """한글 음절 사이에 낀 ASCII 글자·숫자 1~3개를 지운 갈래("민0지", "민o지", "민12지" → "민지"). 없으면 None.

    기본 사본은 이 글자를 남긴다(별칭 "근로자 A가"의 A, "알바1호"·"알바2호"처럼 숫자로만 구별되는 이름). 그래서 가리기는
    쓰지 않고 최종 게이트·묘비·TTS 게이트에서만 이 갈래를 더 본다 — 걸리면 가리지 않고 막는다(라운드 4-2).
    """
    n = len(chars)
    drop = [False] * n
    i = 1
    while i < n - 1:
        hit = 0
        if _is_syllable(chars[i - 1]):
            for run in (1, 2, 3):
                j = i + run
                if j < n and _is_syllable(chars[j]) and all(chars[k].isascii() and chars[k].isalnum()
                                                            for k in range(i, j)):
                    hit = run
                    break
        if hit:
            for k in range(i, i + hit):
                drop[k] = True
            i += hit
        else:
            i += 1
    if not any(drop):
        return None
    keep = [k for k in range(n) if not drop[k]]
    return [chars[k] for k in keep], [starts[k] for k in keep], [ends[k] for k in keep]


def fold_variants(clean: str, gate: bool = False) -> list[tuple[str, list[int], list[int]]]:
    """이름 찾기용 비교 사본들: 기본 갈래 + (낱자모가 있으면) strict 갈래 + (라틴 'rn'이 있으면) 그 각각의 rn → m 갈래.

    왜: 음절 뒤에 붙은 호환 자음은 받침("미ㄴ지" = 민지)일 수도, 웃음 같은 표시("민지ㅋㅋ")일 수도 있다. 한 사본만
    만들면 어느 쪽을 골라도 다른 쪽에서 이름을 놓친다. 'rn'도 m으로 읽힐 수도 그대로일 수도 있다. 가리기·최종 게이트·
    묘비 대조는 모든 갈래를 본다.
    gate=True(최종 게이트·묘비·TTS 게이트)면 음절 사이 ASCII 글자·숫자를 지운 갈래와 초성 뒤 세로줄 글자를 ㅣ로 읽은
    갈래, 5·$·4·@·3·7·!·|를 글자로 읽은 갈래(leetspeak — "5mith" 라운드 4-3, "4nna"·"Mü|ler" 라운드 5-1), 첨자·
    수정 기호 글자를 지운 갈래("Jʰohn"·"A¹nna" — 라운드 5-1)도 더한다. 가리기에는 쓰지
    않는다 — "알바2호"가 다른 근로자 "알바1호"의 조각 키와 맞아 엉뚱한 사람 별칭으로 바뀔 수 있어서다. 그래서 이
    꼴은 가리지 않고 게이트가 막는다.
    """
    raws = [_fold_raw(clean)]
    if gate:
        # 게이트 갈래: 초성 뒤 세로줄 글자를 모음 ㅣ로 읽는다("민ㅈl" → 민지).
        alt = _fold_raw(clean, jamo_i=True)
        if alt[0] != raws[0][0]:
            raws.append(alt)
        if any(ch in _LEET for ch in clean):
            raws.append(_fold_raw(clean, s_like=True))  # "5mith"·"4nna"·"Mü|ler" → smith·anna·muller
        if any(is_mark_letter(ch) for ch in clean if not _is_syllable(ch)):
            raws.append(_fold_raw(clean, drop_marks=True))  # "Jʰohn"·"A¹nna"·"Aºnna" → john·anna
    branches = []
    for chars, starts, ends, has_jamo in raws:
        if has_jamo:
            loose = _compose_jamo(chars, starts, ends)
            strict = _compose_jamo(chars, starts, ends, strict=True)
            branches.extend([loose] + ([strict] if strict[0] != loose[0] else []))
        else:
            branches.append((chars, starts, ends))
    # 음절·라틴 글자 사이 글자를 지운 갈래와 함께 '지우지 않은' 갈래도 본다. 왜: 지우는 규칙은 구분자를 잡으려는 것인데,
    # 진짜 이름 글자(한자·가나·키릴)까지 지워 "오늘 王芳이"가 "오늘이"로, "우리 明浩가"가 "우리가"로 접혀 이름이 비교
    # 사본에서 사라졌다(5차 검증 라운드 5-2 n4_e2e·n5_scripts). 두 갈래 중 어느 쪽에서라도 이름이 나오면 이름으로 본다.
    branches = [x for b in branches for x in (_drop_between(*b, clean), b)]
    if gate:
        for b in list(branches):
            dropped = _drop_ascii_between(*b)
            if dropped is not None:
                branches.append(dropped)
    for b in list(branches):
        merged = _merge_rn(*b)
        if merged is not None:
            branches.append(merged)
    out: list[tuple[str, list[int], list[int]]] = []
    seen: set[str] = set()
    for c, s_, e in branches:
        text = "".join(c)
        if text not in seen:
            seen.add(text)
            out.append((text, s_, e))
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


@lru_cache(maxsize=8192)
def is_word_char(ch: str) -> bool:
    """한 글자 이름의 '단독 낱말' 판정용. 한글·라틴·숫자·한자 등 글자면 True.

    비교 사본에서 지우는 글자(아래아 ㆍ·장음 부호 ー 같은 구분자, Lm)와 구분자로 쓰이는 글자(一 ㅡ ㅣ ǀ …,
    _SEPARATOR_LIKE)는 낱말 경계로 본다. 예전에는 글자로 봐서 한 글자 이름 "민" 뒤에 "ㆍ지호"·"ー 씨"가 오면 단독 낱말이
    아니라고 보고 실명을 그대로 보냈다(라운드 4-1: "민ㆍ지호 씨가 청소").
    """
    if ord(ch) in _SEPARATOR_LIKE or not _fold_char(ch):
        return False
    cp = ord(ch)
    if 0x3040 <= cp <= 0x30FF or 0x31F0 <= cp <= 0x31FF or 0xFF66 <= cp <= 0xFF9F             or unicodedata.decomposition(ch).startswith("<small>"):
        # 가나·작은 글자 꼴(작은 가타카나 ㇰ U+31F0 등)은 한국어 글에서 한 글자 한글 이름 옆에 끼우는 구분자로 쓰인다
        # ("ㇰ뷁ㇰ이" — 라운드 5-1 f5_onechar). 이 판정은 한 글자 이름 자리에만 쓰므로 낱말 경계로 본다(fail-closed).
        return False
    if is_mark_letter(ch) and not _is_syllable(ch):
        # 위 첨자 숫자·수정 기호 글자(¹ ʰ º)는 NFKC 뒤 숫자·글자가 되지만 원문에서는 구분자다. 글자로 보면 "¹민¹이"의
        # 한 글자 이름 '민'이 단독 낱말이 아니라고 보아 그대로 나갔다(라운드 5-1). 원문 글자로 경계를 본다.
        return False
    return any(c.isalnum() and ord(c) not in _SEPARATOR_LIKE for c in unicodedata.normalize("NFKC", ch))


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


_SPACED_JAMO_RE = re.compile(r"(?<=[\u1100-\u11FF가-힣])[\s.\-_·ㆍ]+(?=[\u1100-\u11FF])")


def _join_spaced_jamo(src: str) -> str:
    """NFKC한 이름에서 띄어 쓴 낱자모를 음절로 묶는다("ㅁ ㅣ ㄴ 팀장" → "민 팀장").

    왜: 낱자모마다 다른 덩어리로 나뉘어 이름 핵심이 직함("팀장")이 되고, 사람들이 부르는 "민"이 가림 키·묘비에 없었다
    (5차 검증 라운드 4-2). 비교 사본(fold)은 이미 이렇게 묶으므로 덩어리 나누기도 같은 글자를 보게 한다.
    """
    if not any(0x1100 <= ord(c) <= 0x11FF for c in src):
        return src
    joined = _SPACED_JAMO_RE.sub("", src)
    idx = list(range(len(joined)))
    chars, _, _ = _compose_jamo(list(joined), idx, [i + 1 for i in idx])
    return "".join(chars)


def name_tokens(name: str) -> list[str]:
    """이름을 글자 덩어리로 나눈다: 공백·문장부호·숫자에서 끊고, 한글과 다른 문자(라틴 등)가 바뀌는 곳에서도 끊는다.

    괄호 안은 구별용 설명으로 보고 뺀다(괄호 밖에 글자가 없으면 괄호 안을 쓴다).
    """
    clean = clean_display_name(name)
    outside = BRACKETED_RE.sub(" ", clean)
    src = _join_spaced_jamo(unicodedata.normalize("NFKC", outside if fold(outside) else clean))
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


# 이름 뒤에 붙여 쓰는 호칭·직함·관계·부서 낱말(두 글자 이상). "민 팀장"·"민언니"·"민 주방"에서 이 낱말을 떼면 사람들이
# 부르는 이름은 한 글자 "민"이다(라운드 4-1). 이 목록은 '등록을 거절할지'와 '성 + 이름 예외를 줄지'에만 쓴다 — 가림 키는
# 목록과 상관없이 한 음절 한글 덩어리를 모두 한 글자 키로 둔다(single_hangul_parts). 예전에는 목록에 없는 직함
# ("민 파트장"·"민 바리스타"·"민 인턴"·"민 캐셔"…)이 붙은 이름을 '성 + 이름'으로 보고 "민"을 키에서 뺐다(라운드 4-2).
DESCRIPTOR_WORDS = frozenset({
    "팀장", "과장", "대리", "부장", "사장", "실장", "주임", "차장", "이사", "상무", "전무", "소장", "계장", "반장", "조장",
    "점장", "원장", "대표", "기사", "매니저", "매니져", "사원", "직원", "알바", "선생", "선생님", "선배", "후배", "언니",
    "오빠", "누나", "형님", "누님", "이모", "삼촌", "고모", "막내", "첫째", "둘째", "셋째", "주방", "주방장", "셰프", "쉐프",
    "홀", "카운터", "계산대", "창고", "배달", "포장", "오전", "오후", "야간", "주말", "평일", "담당", "팀원", "씨", "님",
    # 라운드 4-2에서 빠져나간 직함·신분·근무 낱말
    "파트장", "파트너", "파트타이머", "파트타임", "바리스타", "인턴", "캐셔", "점원", "신입", "신입생", "수습", "조리사",
    "조리원", "아르바이트", "아르바이터", "알바생", "주니어", "시니어", "홀서빙", "서빙", "부매니저", "부점장",
    "정직원", "계약직", "일용직", "실습생", "교육생", "훈련생", "보조", "주방보조", "홀보조", "설거지", "미화", "경비",
    "배송", "크루", "스태프", "스텝", "리더", "캡틴", "멤버", "동생", "친구", "아저씨", "아줌마", "여사", "학생",
    "대학생", "관리자", "책임자", "담당자", "월수금", "화목", "주간", "오전조", "오후조", "야간조", "주말조",
})
# 성 + 이름 예외에서 '이름'으로 보지 않는 두 글자 낱말(직함 말고도 별명·모양·때 낱말). 이 낱말이 붙은 한 글자 성은
# 가림 키로 둔다(fail-closed). 이름으로 쓰일 수도 있는 낱말("새벽")이라 등록은 막지 않는다.
_NOT_GIVEN_WORDS = frozenset({"하하", "호호", "히히", "작은", "키큰", "안경", "꼬마", "아기", "애기", "새벽"})
# 한 글자 성. "김 민지"·"민지 김"처럼 성을 띄어 쓴 이름은 한 글자 조각이 있어도 성 + 두 글자 이름이라 받아 준다.
SURNAMES_1 = frozenset(
    "김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진나지엄채원천방공현함변염여추"
    "도소석선설마길연위표명기반라왕금옥육인맹제모탁국어은편용예경봉사부가복태목형피두감음빈동온호범좌팽승간상시갈단견당"
)


# 이름 끝 글자로 쓰일 일이 거의 없는 한 글자 호칭(뗀다 — "민씨"·"민님"·"민쌤" → "민").
_HONORIFIC_1 = frozenset({"씨", "님", "쌤"})
# 두 글자 성(복성). 외자 이름 글자(oeja_given_parts)와 privacy의 성 뺀 이름 키(given_name_keys)가 같은 표를 쓴다.
SURNAMES_2 = frozenset({
    "남궁", "황보", "제갈", "사공", "선우", "서문", "독고", "동방", "을지", "어금", "망절", "강전", "소봉", "장곡",
})
# 이름 끝 글자일 수도 있는 한 글자 호칭(군·양·형·샘): "민형"·"이양"은 두 글자 이름일 수 있어 떼지 않고 등록도 받지만,
# 사람들이 "민군"의 "민"만 부를 수 있으므로 앞 글자도 한 글자 키로 둔다(라운드 4-2). 단 앞 글자가 흔한 낱말·조사와
# 같은 글자면(이·나·한·수 …) 거의 모든 문장에 걸리므로 두지 않는다.
_SOFT_HONORIFIC_1 = frozenset({"군", "양", "형", "샘"})
_HIGH_COLLISION_1 = frozenset("이그저나너한안오도더또제내네우수두세가는은을를의에와과로")
# 두 덩어리 이름에서 세 글자 이상 덩어리가 이 글자로 끝나면 직함·신분 낱말로 본다(파트장·조리사·바리스타·주니어·
# 홀서빙 …). 등록 거절 판정에만 쓴다 — 가림 키는 이 판정과 상관없이 한 글자 조각을 둔다.
_TITLE_ENDINGS = frozenset("장사원생트타터어빙님머금너저프")


def _all_hangul(t: str) -> bool:
    return bool(t) and all("가" <= c <= "힣" for c in t)


_STRIP_WORDS = tuple(sorted((d for d in DESCRIPTOR_WORDS | _HONORIFIC_1 if len(d) >= 2 or d in _HONORIFIC_1),
                            key=len, reverse=True))


def _strip_title(t: str) -> str:
    """한글 덩어리 끝의 직함·호칭을 한 번 뗀다("민팀장" → "민", "민쌤" → "민", "반장님" → "반장"). 없으면 그대로."""
    for d in _STRIP_WORDS:
        if t.endswith(d) and len(t) > len(d):
            return t[:-len(d)]
    return t


def _called_parts(name: str) -> list[str]:
    """이름 덩어리(name_tokens)에서 호칭·직함 낱말을 뗀 조각들("민 팀장" → ["민"], "민팀장" → ["민"])."""
    parts: list[str] = []
    for t in name_tokens(name or ""):
        if _all_hangul(t):
            if t in DESCRIPTOR_WORDS or _strip_title(t) in DESCRIPTOR_WORDS:
                continue  # 직함만 있는 덩어리("팀장", "반장님")
            t = _strip_title(t)
        parts.append(t)
    return parts


def _given_like(t: str) -> bool:
    """성 + 이름 예외의 '이름' 자리로 볼 만한 덩어리: 두 글자 한글이고 직함·모양 낱말이 아니다."""
    return _all_hangul(t) and len(t) == 2 and t not in DESCRIPTOR_WORDS and t not in _NOT_GIVEN_WORDS


def _named_part(t: str, n_parts: int) -> bool:
    """한 글자 조각과 함께 있어도 그 사람을 부르는 이름으로 볼 만한 두 글자 이상 한글 덩어리인지(등록 거절 판정)."""
    if not _all_hangul(t) or len(t) < 2 or t in DESCRIPTOR_WORDS:
        return False
    if len(t) == 2 or n_parts >= 3:
        return True  # "김 민지"·"민 새벽"·"응우옌 반 안"
    return t[-1] not in _TITLE_ENDINGS  # "민 파트장"·"민 바리스타"는 아니다


# 로마자로 쓴 한국 성. "Lee 민"처럼 로마자 성 + 한 글자 한글 이름은 이 사람을 "민"으로 부르므로 '한글 성 + 라틴 이름'
# 예외에서 뺀다. 출처: 국립국어원 로마자 표기와 여권에서 흔히 쓰는 성 표기.
ROMAN_SURNAMES = frozenset({
    "kim", "gim", "lee", "yi", "rhee", "ri", "rii", "park", "pak", "bak", "bark", "choi", "choe", "chey", "jung", "jeong",
    "chung", "cheong", "kang", "gang", "cho", "jo", "joe", "yoon", "yun", "youn", "jang", "chang", "lim", "im", "rim",
    "han", "oh", "o", "seo", "suh", "so", "shin", "sin", "kwon", "gwon", "hwang", "ahn", "an", "song", "ryu", "yoo", "yu",
    "you", "jeon", "jun", "chun", "hong", "ko", "go", "koh", "moon", "mun", "yang", "son", "sohn", "bae", "pae", "baek",
    "paik", "back", "heo", "hur", "huh", "nam", "shim", "sim", "noh", "no", "roh", "ha", "kwak", "gwak", "sung", "seong",
    "cha", "joo", "ju", "woo", "wu", "koo", "gu", "ku", "min", "jin", "chin", "na", "ra", "ji", "chae", "won", "cheon",
    "bang", "kong", "gong", "hyun", "hyeon",
})


_ROMAN_SURNAME_KEYS: frozenset[str] = frozenset()  # fold(성) — fold가 정의된 뒤 채운다(skeleton: kim → klm)


def _latin_given_like(t: str) -> bool:
    """'한글 한 글자 성 + 라틴 이름'의 이름 자리로 볼 덩어리("김 Anna"의 Anna).

    라틴 글자 세 글자 이상이고, 로마자 성이 아니며, 세 글자 이하 대문자 덩어리(구별 꼬리표 "AB"·"ABC")가 아니다.
    두 글자 라틴 덩어리("민 Jo"·"민 xy"·"민AB")는 꼬리표인지 이름인지 알 수 없어 예전처럼 거절한다.
    """
    if not t or _all_hangul(t) or not t.isalpha() or not all(unicodedata.name(c, "").startswith("LATIN") for c in t):
        return False
    if t.isupper() and len(t) <= 3:
        return False
    f = fold(t)
    return len(f) >= 3 and f not in _ROMAN_SURNAME_KEYS


def _surname_exception(parts: list[str]) -> bool:
    singles = [i for i, t in enumerate(parts) if _all_hangul(t) and len(t) == 1]
    if len(singles) != 1 or len(parts) != 2:
        return False
    i = singles[0]
    # "김 Anna"·"박Anna"·"Anna 박"도 성 + 이름이다(라운드 5-1 — "Lee 수진"은 받으면서 이 꼴은 한 글자 조각이라며 거절했다).
    # 성 글자는 키로 두지 않고 라틴 이름이 가림 키가 된다. "Lee 민"(로마자 성 + 한 글자 이름)은 여전히 거절한다.
    return parts[i] in SURNAMES_1 and (_given_like(parts[1 - i]) or _latin_given_like(parts[1 - i]))


# 외자 이름(성 + 한 글자 이름, "김솔") 규칙에서 이름 글자로 두지 않는 글자: 호격·말끝 글자 자체("진아"의 '아'는
# "아, 컵"·"아이가"처럼 거의 모든 글에 걸린다).
_GIVEN_1_SKIP = frozenset("아야요")


def _soft_singles(name: str) -> list[str]:
    """한 덩어리 두 글자 이름이 군·양·형·샘으로 끝나면 앞 글자("민군" → "민")."""
    tokens = [t for t in name_tokens(name or "") if t]
    if len(tokens) != 1:
        return []
    t = tokens[0]
    if _all_hangul(t) and len(t) == 2 and t[1] in _SOFT_HONORIFIC_1 and t[0] not in _HIGH_COLLISION_1:
        return [fold(t[0])]
    return []


def oeja_given_parts(name: str) -> list[str]:
    """붙여 쓴 외자 이름(첫 글자가 한 글자 성인 한 덩어리 두 글자 이름)의 이름 글자("김솔" → ["솔"]). 없으면 빈 목록.

    왜: 사람들은 외자 이름을 이름 글자로만 부른다("솔아, 컵을 닦아"·"솔이가 옮긴다"·"한 씨가"). 라운드 4-3에서 이
    글자를 한 글자 이름 키(단독·조사 결합 자리 — 넓은 규칙)로 두었더니 두 가지가 함께 틀렸다(5차 검증 라운드 5-1).
    - 흔한 낱말 글자(한·수·우·도·오·가·세·두 …)는 키에서 아예 빼서 "한아,"·"한이가"·"한 씨"가 그대로 나갔다.
    - 성 없이 이름만 등록한 흔한 두 글자 이름(하늘 → '늘', 주원 → '원', 은비 → '비')도 키가 되어 "늘 손을 씻어요"·
      "원을 그리며"·"솔로 바닥을"이 가려지고, 지운 뒤에는 묘비 때문에 영구히 AI가 꺼졌다(needs_review 오탐).
    그래서 이 글자는 따로 모으고, privacy가 '사람을 부르는 좁은 자리'(호격 "X아,", 지소사 "X이가"·"X이면", 호칭
    "X 씨"·"X님", 사람 조사 "X한테", 지정사 "X인데" — privacy.oeja_name_spot)에서만 가린다. 단독 낱말·한 글자
    조사가 붙은 꼴("늘 ", "원을", "솔로")은 보지 않는다. 글자를 가리지 않으므로 흔한 낱말 글자도 넣는다.
    """
    tokens = [t for t in name_tokens(name or "") if t]
    if len(tokens) != 1:
        return []
    t = tokens[0]
    if _all_hangul(t) and len(t) == 3 and t[:2] in SURNAMES_2 and t[2] not in _GIVEN_1_SKIP:
        # 복성 + 외자 이름("남궁솔"·"황보뷁"·"선우별"). 예전에는 두 글자 이름만 봐서 "솔아,"·"뷁한테"가 등록 중에도
        # 삭제 뒤에도 그대로 나갔다(5차 검증 라운드 5-2 v5_bokseong). "선우진"처럼 성 '선' + 이름 '우진'일 수도 있지만
        # 그 꼴은 성 뺀 이름 키(privacy.given_name_keys)가 따로 가린다 — 이 글자는 더 가리는 쪽이다.
        return [fold(t[2])]
    if not (_all_hangul(t) and len(t) == 2):
        return []
    # 군·양·형·샘으로 끝나도 이름 글자로 둔다("이샘"의 '샘', "박형"의 '형'). 예전에는 호칭으로 보고 빼서 "샘아, 컵을"·
    # "샘이가"가 그대로 나갔다(5차 검증 라운드 5-2 v1b). 좁은 자리만 보므로 흔한 낱말과 덜 겹친다.
    if t[0] in SURNAMES_1 and t[1] not in _GIVEN_1_SKIP:
        return [fold(t[1])]
    return []


def single_hangul_parts(name: str) -> list[str]:
    """이름에서 사람들이 따로 부를 수 있는 '한 글자 한글 조각'들(비교 사본 꼴). 없으면 빈 목록.

    왜: 핵심 길이 검사(name_core)는 가장 긴 덩어리만 봐서 "민 팀장"·"민AB"·"Lee 민"·"민 주방"이 통과했고, 사람들이
    부르는 "민"은 가리기 키에도 묘비에도 없어 "민이 컵을"·"민한테"가 그대로 AI·Google TTS로 나갔다(라운드 4-1).
    라운드 4-2에서는 직함 목록에 없는 낱말("민 파트장"·"민 인턴"·"민 바리스타")이 붙으면 '성 + 이름'으로 잘못 봐서
    "민"을 뺐다. 그래서 목록으로 직함을 맞히지 않고, 한 음절 한글 덩어리는 모두 한 글자 키로 둔다. 예외는 하나뿐이다:
    덩어리가 둘이고 한 글자 쪽이 한 글자 성이며 다른 쪽이 두 글자 이름 꼴(_given_like)이면 성 + 이름("김 민지",
    "민지 김")으로 보고 뺀다 — 흔한 성("이"·"김"·"나")을 키로 두면 거의 모든 문장이 가려진다.
    - 한글 덩어리 끝의 호칭·직함(DESCRIPTOR_WORDS, 씨·님·쌤)은 떼고 본다("민팀장"·"민쌤" → "민").
    - 띄어 쓴 낱자모는 먼저 음절로 묶는다("ㅁ ㅣ ㄴ 팀장" → "민").
    - 한 덩어리 두 글자 이름이 군·양·형·샘으로 끝나면 앞 글자도 넣는다("민군" → "민").
    - 외자 이름의 이름 글자("김솔" → "솔")는 여기 넣지 않는다 — 좁은 자리 규칙을 쓰는 oeja_given_parts가 따로 낸다
      (라운드 5-1).
    privacy가 이 글자들을 한 글자 이름 키(단독·조사 결합 자리)로 가리고 묘비에도 남긴다("응우옌 반 안"의 "안").
    """
    parts = _called_parts(name)
    out: list[str] = []
    if not _surname_exception(parts):
        for t in parts:
            if _all_hangul(t) and len(t) == 1:
                f = fold(t)
                if f not in out:
                    out.append(f)
    for f in _soft_singles(name):
        if f not in out:
            out.append(f)
    return out


def single_hangul_part(name: str) -> str:
    """등록을 거절할 '한 글자로 불리는 이름'이면 그 글자, 아니면 빈 문자열(schemas.WorkerCreate/WorkerUpdate).

    한 음절 한글 조각이 있고(성 + 이름 예외 제외), 호칭·직함을 뗀 나머지에 그 사람을 부르는 두 글자 이상 한글 이름이
    없으면 이 사람은 한 글자로 불린다("민 팀장"·"민 파트장"·"민 인턴"·"민AB"·"Lee 민"·"민씨"·"민쌤" → "민").
    "응우옌 반 안"처럼 이름 덩어리가 따로 있는 이름은 받아 주고, 한 글자 조각은 privacy가 한 글자 이름 키로 가린다.
    군·양·형·샘으로 끝나는 두 글자 이름("민형")은 진짜 이름일 수 있어 받는다(앞 글자는 키로 둔다).
    """
    parts = _called_parts(name)
    if _surname_exception(parts):
        return ""
    singles = [t for t in parts if _all_hangul(t) and len(t) == 1]
    if not singles:
        return ""
    if any(_named_part(t, len(parts)) for t in parts):
        return ""
    return fold(singles[0])


# 로마자 성의 비교 사본 꼴(fold는 i를 l로 접는다 — "Kim" → klm). 모듈 끝에서 한 번 만든다.
_ROMAN_SURNAME_KEYS = frozenset(fold(n) for n in ROMAN_SURNAMES)
