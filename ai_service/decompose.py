"""규칙 기반 분해기 (LLM 자리표시자).

스켈레톤 단계에서는 실제 LLM 대신 규칙으로 단계를 만든다. 중요한 건 *출력의 모양*과
*검증 흐름*이다. M2에서 이 함수 내부만 LLM 호출+프롬프트로 교체하면 바깥 계약은 유지된다.

평가 반영 — 분할 규칙 개선:
- 기존: 모든 쉼표에서 분할 → 나열형 문장("사과, 배, 귤")이 깨졌다.
- 변경: (1) 문장부호, (2) 순서 접속어(그리고/그다음/그 후/이후 등),
        (3) 순차 연결어미+쉼표("~하고," "~한 뒤," "~한 후," "~한 다음,")에서만 분할.
        단순 나열 쉼표는 분할하지 않아 한 단계로 유지한다.
- 2026-11-08: GPT를 쓰지 않으므로 이 규칙 경로가 사용자가 받는 분해다. 쉼표 없이 두 동작을 잇는
        지시문("박스 접어서 바닥에 테이프 붙여 주세요")을 연결 어미로 절 단위 분할한다(_split_clauses).
        측정은 eval/run_split_eval.py, 기록은 eval/README.md.
"""
from __future__ import annotations

import logging
import re
from functools import lru_cache

import korean_verbs
import llm
from schemas import DecomposeResult, Keyword, Step
from taxonomy import VALID_ACTION_TYPES, VALID_JOBS, infer_job_text

logger = logging.getLogger("ai_harness.decompose")

_ACTION_HINTS = {
    "assemble": ["조립", "결합", "끼우", "연결", "체결", "조이", "맞추", "고정", "부착", "교체"],
    "wear": ["착용", "입", "신", "보안경", "작업모", "장갑"],
    "operate": ["누르", "켜", "끄", "작동", "스위치", "버튼"],
    "move": ["옮기", "옮겨", "이동", "넣", "빼", "꺼내", "가져"],
    "stack": ["쌓", "적재", "포개"],
    "sort": ["분류", "나누", "구분", "정리"],
    "pack": ["담", "포장", "싸"],
    "clean": ["닦", "청소", "씻", "치우"],
    "observe": ["보", "확인", "살펴", "점검", "세"],
}

# 순서를 나타내는 접속어(단독 구분자). 긴 표현을 먼저 둬야 부분매칭을 막는다.
_SEQ_CONNECTIVES = [
    "그리고 나서", "그러고 나서", "그런 다음", "그 다음에", "그다음에",
    "그 다음", "그다음", "그 후에", "그후에", "그 후", "그후",
    "그리고", "이후에", "그러고", "다음으로",
]

# "~고," 앞이 동작 동사가 아니라 형용사면 나열로 보고 분할하지 않는다.
# (예: "깨끗하고, 빠르게" 는 한 단계로 유지. "분류하고, 옮겨" 는 분할.)
_ADJ_STEMS = {
    "깨끗", "튼튼", "조용", "깔끔", "안전", "빠르", "느리", "단단", "부드럽",
    "따뜻", "차갑", "무겁", "가볍", "크", "작", "많", "적", "좋", "나쁘",
    "예쁘", "더럽", "넓", "좁", "높", "낮", "두껍", "얇", "밝", "어둡",
    "정확", "확실", "꼼꼼", "신선",
}

# "~고," 외의 순차 종결(쉼표가 있어야 단순 나열과 구분된다).
_SEQ_SUFFIXES = ("고", "뒤", "후", "다음")


def _guess_action(sentence: str) -> str:
    for action, hints in _ACTION_HINTS.items():
        if any(h in sentence for h in hints):
            return action
    return "other"


def _extract_keywords(sentence: str) -> list[Keyword]:
    words = re.findall(r"[가-힣A-Za-z0-9]+", sentence)
    keywords: list[Keyword] = []
    for w in words:
        if len(w) < 2:
            continue
        pos = "verb" if any(h in w for hs in _ACTION_HINTS.values() for h in hs) else "noun"
        keywords.append(Keyword(term=w, pos=pos))
    return keywords[:4]


def _is_adjective_go(word: str) -> bool:
    """'~고'로 끝나는 단어가 형용사 연결인지 추정한다(분할 억제용)."""
    stem = word[:-1] if word.endswith("고") else word
    if stem.endswith("하"):  # 깨끗하-, 정확하-
        stem = stem[:-1]
    return stem in _ADJ_STEMS


def _split_sequential(clause: str) -> list[str]:
    """절을 순차 경계('~고,' '~뒤,' '~후,' '~다음,')에서 분할한다.

    쉼표 앞 단어가 순차 종결이어야만 분할하고, 형용사 '~고'는 나열로 보고 유지한다.
    단순 나열 쉼표("사과, 배, 귤")는 어느 규칙에도 안 걸려 한 단계로 남는다.
    """
    pieces: list[str] = []
    start = 0
    for m in re.finditer(r",\s*", clause):
        before = clause[:m.start()].rstrip()
        last = re.search(r"[가-힣]+$", before)
        if not last:
            continue
        word = last.group(0)
        suffix = next((s for s in _SEQ_SUFFIXES if word.endswith(s)), None)
        if suffix is None:
            continue
        if suffix == "고" and _is_adjective_go(word):
            continue  # 형용사 연결 → 나열로 유지
        pieces.append(clause[start:m.start()].strip().strip(","))
        start = m.end()
    pieces.append(clause[start:].strip().strip(","))
    return [p for p in pieces if p]


# ---- 절 단위 분할(2026-11-08) ------------------------------------------------------
# 예전 규칙은 문장부호·순서 접속어·'-고,'(쉼표)에서만 나눴다. 그래서 "박스 접어서 바닥에 테이프
# 붙여 주세요"처럼 쉼표 없이 두 동작을 잇는 지시문이 한 단계로 남았다(봉인 시험지에서 동사 둘 이상인
# 문장 46개 중 2개만 나뉨). 직업 코치가 지시문을 그림 단계로 바꾸는 방식을 규칙으로 옮긴다:
#   1) 이어지는 동작의 연결 어미(-고, -어서/-아서, -고 나서, -(으)ㄴ 다음에/후에/뒤에) 뒤에
#      제 서술어가 있는 절이 오면 나눈다. -며/-면서(동시 동작)·-다가·-거나는 나누지 않는다.
#   2) 연결 어미 없는 '-어'형이 다음 동사와 바로 붙으면(문질러 닦다·부어 채우다·밀어 넣다)
#      연속 동사 구성 — 동작 하나다. 사이에 다른 말(대상·장소·부사)이 끼면("집어 봉투에 담다",
#      "꺼내 탈탈 털다") 앞 동작이 따로 끝나는 두 동작으로 본다.
#   3) 보조 용언(빼 놓다·꺼내 오다·닦아 주다·넣어 두다·해 보다)은 korean_verbs가 이미 앞 동사에
#      합쳐 두므로(_follow_aux) 경계가 아니다.
#   4) 앞 동사가 뒤 동작의 방법·수단만 말하면(_MANNER_VERBS) 따로 그림이 없으므로 나누지 않는다.
#   5) 조건·때 절(-면, -ㄹ 때, -기 전에)은 경계가 아니다 — 그 절이 다스리는 다음 동작 단계에 남는다.
#      조건절 안의 '-고'("점심 먹고 오면")도 조건절 범위로 본다(lemma_roles와 같은 규칙).
#   6) 나뉜 앞 절은 끝 어절을 '-(으)세요'로 바꾸고, 뒤 절에 대상이 없으면 앞 절의 대상을 가져온다.
#      동사가 없는 단계는 만들지 않는다 — 활용을 못 만들면 그 자리에서 나누지 않는다.

# 방법·수단 동사. '-어서/-고/-어' 꼴로 뒤 동작의 방식·도구·자세를 말할 때가 대부분이라
# 그 자체로는 따로 보여 줄 그림이 아니다(끝 서술어로 오면 당연히 그 자체가 동작이다).
#   - 맞추다: "홈에 맞춰서 꽂다" — 꽂는 방식(정렬).
#   - 누르다: "손으로 눌러서 고정하다" — 고정하는 수단.
#   - 잡다·들다: "손잡이를 잡고 당기다"·"쟁반을 들고 퇴식구에 놓다" — 쥔 채로 하는 동작의 자세.
#   - 돌리다: "뚜껑을 돌려서 닫다" — 닫는 방식.
#   - 밀다·당기다: "카트를 밀어서 옮기다" — 옮기는 수단.
#   - 조심하다: "조심해서 뜯다" — 부사('조심히')와 같은 구실.
#   - 이용하다·사용하다·따르다: "칼을 이용해서"·"순서에 따라" — 도구·기준.
# '보다'는 따로 다룬다: "주문서를 보고 꺼내다"처럼 대상(을/를)을 보면 참고(방법)지만,
# "비었는지 보고 채우다"처럼 '-는지'를 보는 것은 확인 동작이라 나눈다.
_MANNER_VERBS = frozenset({
    "맞추다", "누르다", "잡다", "들다", "돌리다", "밀다", "당기다",
    "조심하다", "이용하다", "사용하다", "따르다",
})
_REFERENCE_VERB = "보다"

# 바르기 동사: 대상(을/를)은 재료, 장소(-에)가 다룰 물건이다("손잡이에 소독제를 뿌리고 닦아요",
# "대걸레에 물을 묻히고 짜세요"). 뒤 절에 대상이 없으면 재료가 아니라 그 물건을 가져온다.
_APPLY_VERBS = frozenset({"뿌리다", "묻히다", "바르다", "칠하다"})

# 착용 동사: 입은·낀 것은 몸에 붙어 다음 동작의 대상이 되지 않는다("장갑을 끼고 자르세요"의
# 자를 것은 장갑이 아니다). 이 동사의 대상은 다음 단계로 가져오지 않는다. '쓰다'는 쓰기·사용과
# 겹쳐 넣지 않는다. '벗다'는 넣지 않는다 — 벗은 조끼는 다음 동작(사물함에 넣기)의 대상이다.
_WEAR_VERBS = frozenset({"입다", "끼다", "신다", "두르다", "매다", "차다", "착용하다"})

# 대상을 받지 않는 동사(이동·자세·기다림·말하기). 이 동사가 서술어인 단계에는 앞 대상을 가져오지 않는다.
_NO_OBJECT_VERBS = frozenset(korean_verbs.MOTION_VERBS) | frozenset({
    "기다리다", "쉬다", "앉다", "눕다", "서다", "인사하다", "말하다", "출근하다", "퇴근하다",
    "올라가다", "내려가다", "올라오다", "내려오다", "다녀오다",
})

# 조사 없이 동사 앞에 오지만 대상 명사가 아닌 말(부사·관형사·수량 단위). '을/를'을 잘못
# 붙이지 않으려는 닫힌 목록이다. 겉모양 규칙(-이/-히/-게로 끝나는 부사, 첩어 의성·의태어)도 함께 본다.
_NON_NOUNS = frozenset({
    "꼭", "꾹", "꽉", "쭉", "쓱", "싹", "잘", "좀", "더", "덜", "다", "또", "안", "못", "막",
    "다시", "먼저", "따로", "모두", "전부", "바로", "빨리", "아주", "조금", "계속", "항상",
    "반드시", "미리", "새로", "가득", "줄줄이", "차곡차곡", "똑바로", "함께", "한번",
    "그냥", "약간", "살짝", "이제", "지금", "오늘", "매일", "자주", "그", "이", "저",
    "한", "두", "세", "네", "새", "헌", "각", "모든", "번", "개", "장", "명", "잔", "병",
    "줄", "칸", "층", "번째", "곳", "쪽", "켤레", "예", "아니요",
})
_NOUN_PARTICLE_ENDINGS = (
    "을", "를", "이", "가", "은", "는", "에", "도", "로", "와", "과", "의", "만", "씩", "께",
    "까지", "부터", "에서", "에게", "한테", "처럼", "랑", "요", "히", "게",
    "는지", "은지", "던지", "을지",
)
# 피동사 관형형(놓인·쌓인·닫힌·걸린·감긴)은 사전에 없을 때가 많아 겉모양으로 거른다.
_PASSIVE_ADNOMINAL_ENDINGS = ("인", "힌", "린", "긴")
# '-(으)ㄴ 다음에/후에/뒤에'의 때 명사.
_TEMPORAL_NOUNS = frozenset({"다음", "다음에", "후", "후에", "뒤", "뒤에", "다음엔", "후엔", "뒤엔"})
# 의존 명사 대상('다 끼운 것을')은 꾸밈말 없이 옮기면 뜻이 없어 가져오지 않는다.
_DEPENDENT_OBJECTS = frozenset({"것을", "거를", "걸"})


@lru_cache(maxsize=1)
def _clause_analyzer() -> korean_verbs.Analyzer | None:
    """매칭과 같은 동사 사전으로 만든 분석기. 그림 데이터를 못 읽으면 None(예전 규칙만 쓴다)."""
    try:
        import local_aac
        return local_aac._verb_analyzer()
    except Exception as e:  # noqa: BLE001 - 사전이 없어도 분해는 돼야 한다
        logger.warning("동사 사전을 못 읽어 절 분할을 끕니다: %s", e)
        return None


def _josa(word: str) -> str:
    return "을" if korean_verbs.has_final_consonant(word) else "를"


def _is_adjective_lemma(lemma: str) -> bool:
    stem = lemma[:-1]
    if stem.endswith("하"):
        stem = stem[:-1]
    return stem in _ADJ_STEMS


class _Clauses:
    """한 문장 조각의 어절·해석을 들고 절 경계를 찾아 단계 문장을 만든다."""

    def __init__(self, text: str, analyzer: korean_verbs.Analyzer, manner: bool = True) -> None:
        self.text = text
        self.an = analyzer
        self.manner = manner
        self.matches = list(korean_verbs._TOKEN_RE.finditer(text))
        self.words = [m.group() for m in self.matches]
        self.parses: list[list[korean_verbs.Parse]] = [[] for _ in self.words]
        for idx, p in analyzer.analyze_text(text):
            self.parses[idx].append(p)
        self.quoted = self._quoted_mask()
        # 대표 종류(할 일로 읽히는 해석 우선) → 조건절 범위 넓히기(Analyzer.lemma_roles와 같은 규칙).
        kind: dict[int, str] = {}
        for i, ps in enumerate(self.parses):
            if ps:
                main = [p for p in ps if p.kind in korean_verbs.MAIN_KINDS]
                kind[i] = (main or ps)[0].kind
        self.effective: dict[int, str] = {}
        following = None
        for i in sorted(kind, reverse=True):
            k = kind[i]
            if k in (korean_verbs.CONN, korean_verbs.BARE) and following == korean_verbs.COND:
                k = korean_verbs.COND
            elif (k == korean_verbs.CONN and self.effective.get(i + 1) == korean_verbs.EXCL
                  and {p.lemma for p in self.parses[i + 1]} & korean_verbs.MOTION_VERBS):
                # '-고 간/온'("두고 간 옷"·"들고 온 상자")은 '-고 가다/오다' 한 덩어리의 관형형이다.
                k = korean_verbs.EXCL
            self.effective[i] = k
            following = k

    def _quoted_mask(self) -> list[bool]:
        mask = []
        for m in self.matches:
            before = self.text[:m.start()]
            double = sum(before.count(q) for q in "\"“”")
            single = sum(before.count(q) for q in "'‘’")
            mask.append(double % 2 == 1 or single % 2 == 1)
        return mask

    # 어절 성격 --------------------------------------------------------------------
    def lemmas(self, i: int) -> set[str]:
        return {p.lemma for p in self.parses[i]}

    def _after_object(self, i: int) -> bool:
        return i > 0 and self.words[i - 1].endswith(("을", "를"))

    def is_main_verb(self, i: int) -> bool:
        if not self.parses[i] or self.quoted[i]:
            return False
        if self.effective.get(i) not in korean_verbs.MAIN_KINDS:
            return False
        if self.lemmas(i) <= korean_verbs._LIGHT_VERBS:
            return self._after_object(i)  # "청소를 하세요"는 동작, 인용 "…하고 말해요"의 '하고'는 아니다
        return True

    def is_bare_noun(self, i: int) -> bool:
        w = self.words[i]
        if not re.fullmatch(r"[가-힣]+", w) or w in _NON_NOUNS or self.quoted[i]:
            return False
        if w.endswith(_NOUN_PARTICLE_ENDINGS) or self.parses[i] or self.an.analyze_word(w):
            return False
        if w in korean_verbs._CARRY_WORDS or (len(w) >= 2 and w.endswith(_PASSIVE_ADNOMINAL_ENDINGS)):
            return False
        half = len(w) // 2
        if len(w) % 2 == 0 and w[:half] == w[half:]:
            return False  # 첩어 의성·의태어(탈탈·살살)
        return True

    def group_end(self, i: int) -> int:
        """i에서 시작하는 보조 용언 묶음("빼 두고")의 마지막 어절."""
        j = i
        while j + 1 < len(self.words) and not self.parses[j + 1] and any(
                q.lemma in korean_verbs._AUX_OR_PASSIVE for q in self.an.analyze_word(self.words[j + 1])):
            j += 1
        return j

    def group_start(self, h: int, lo: int) -> int:
        """h 동사 앞에 바로 붙은 '-어'형(연속 동사 "눌러 맞추세요")까지 묶음의 첫 어절로 당긴다."""
        while (h - 1 >= lo and self.parses[h - 1]
               and self.effective.get(h - 1) == korean_verbs.BARE and self.group_end(h - 1) + 1 == h):
            h -= 1
        if h - 1 >= lo and self.words[h - 1] in korean_verbs._CARRY_WORDS:
            h -= 1  # "갖다 놓으세요"
        return h

    # 활용 ------------------------------------------------------------------------
    def polite(self, g: int, ending: str) -> str | None:
        """g 어절(연결형)을 '-(으)세요' 지시형으로. 앞부분은 그대로 둔다(갈아입고 → 갈아입으세요)."""
        word = self.words[g]
        cands = []
        for p in self.an.analyze_word(word) + self.parses[g]:
            lemma = p.aux if p.aux else p.lemma
            if lemma not in cands:
                cands.append(lemma)
        # 어간이 겉모양에 그대로 보이는 해석(규칙 활용)부터 — 걸어서: 걸다 > 걷다. 결정적으로 정렬.
        cands.sort(key=lambda lemma: (lemma[:-1] not in word, -len(lemma), lemma))
        for lemma in cands:
            stem = lemma[:-1]
            target = korean_verbs.polite_imperative(lemma)
            if target is None:
                continue
            if ending == "go":
                base = word[:-2] if word.endswith("고서") else word[:-1]
                for s in (stem, stem + "시", stem + "으시"):
                    if base.endswith(s):
                        return base[: len(base) - len(s)] + target
            elif ending in ("seo", "bare"):
                body = word[:-1] if ending == "seo" else word
                if body.endswith("셔"):  # 높임 -시어서(가셔서·닦으셔서)
                    for s in (stem + "으", stem):
                        if body[:-1].endswith(s):
                            return body[: len(body) - 1 - len(s)] + target
                for a in sorted(korean_verbs.a_forms(stem), key=len, reverse=True):
                    if body.endswith(a):
                        return body[: len(body) - len(a)] + target
            elif ending == "adn":
                for a in korean_verbs.adnominal_forms(stem):
                    if word.endswith(a):
                        return word[: len(word) - len(a)] + target
        return None

    # 경계 -----------------------------------------------------------------------
    def _ending(self, i: int, g: int) -> str | None:
        word = self.words[g]
        kind = self.effective.get(i)
        if kind == korean_verbs.CONN:
            if word.endswith(("고", "고서")) and not word.endswith("다고"):
                return "go"
            if word.endswith("서") and not word.endswith("면서"):
                return "seo"
            return None  # -며/-면서(동시 동작), -다가, -거나, -는데, -도 …
        if kind == korean_verbs.BARE:
            return "bare"
        if kind == korean_verbs.EXCL and g + 1 < len(self.words) and self.words[g + 1] in _TEMPORAL_NOUNS:
            return "adn"
        return None

    def boundaries(self) -> list[tuple[int, int, int, str]]:
        """(동사 첫 어절, 활용을 바꿀 어절, 경계 마지막 어절, 새 지시형) 목록."""
        out = []
        n = len(self.words)
        i = 0
        while i < n:
            if not self.parses[i] or self.quoted[i]:
                i += 1
                continue
            g = self.group_end(i)
            ending = self._ending(i, g)
            if ending is None:
                i = g + 1
                continue
            bend = g
            if ending == "go" and g + 1 < n and self.words[g + 1] == "나서":
                bend = g + 1  # -고 나서
            elif ending == "adn":
                bend = g + 1  # -(으)ㄴ 다음에/후에/뒤에
            later = [j for j in range(bend + 1, n) if self.is_main_verb(j)]
            if later and self._allowed(i, g, bend, ending, later[0]):
                polite = self.polite(g, ending)
                if polite:
                    out.append((i, g, bend, polite))
            i = bend + 1
        return out

    def _allowed(self, i: int, g: int, bend: int, ending: str, nxt: int) -> bool:
        words = self.words
        lemmas = self.lemmas(i)
        if words[g] in ("말고", "말고서"):
            return False  # '-지 말고'는 금지 당부
        if words[i] in korean_verbs._CARRY_WORDS:
            return False  # "갖다 놓다"·"가져다 드리다"
        if lemmas <= korean_verbs._LIGHT_VERBS and not self._after_object(i):
            return False  # 인용 '하고'("네, 매장입니다" 하고)·'있고'
        if all(_is_adjective_lemma(lemma) and lemma not in self.an.lemmas for lemma in lemmas):
            return False  # 형용사 연결(깨끗하고)은 나열. '적다'(기록)처럼 동작 사전에 있으면 동사다
        if self.manner and ending in ("go", "seo", "bare"):
            if lemmas & _MANNER_VERBS:
                return False
            if _REFERENCE_VERB in lemmas and self._after_object(i):
                return False  # "주문서를 보고 꺼내요" — 참고
        if ending == "bare" and nxt == g + 1:
            return False  # 연속 동사(문질러 닦다)
        # "-고 가다/오다" 둘만 붙어 끝나면 들고·밀고 가는 한 동작이다("포장대로 밀고 가세요").
        if (ending == "go" and nxt == bend + 1 and self.group_end(nxt) == len(words) - 1
                and self.lemmas(nxt) <= korean_verbs.MOTION_VERBS):
            return False
        return True

    # 단계 문장 ---------------------------------------------------------------------
    def head_of(self, start: int, end: int) -> int | None:
        """[start, end] 범위의 마지막 서술어 묶음 첫 어절."""
        heads = [j for j in range(start, end + 1) if self.is_main_verb(j)]
        return self.group_start(heads[-1], start) if heads else None

    def object_np(self, start: int, head: int) -> str | None:
        """단계의 대상 명사구(조사를 '을/를'로 맞춘 것). 없으면 None."""
        words = self.words
        obj = None
        if self.lemmas(head) & _APPLY_VERBS:
            for j in range(start, head):
                w = words[j]
                if w.endswith("에") and not w.endswith(("에게", "에서")) and len(w) >= 2 and not self.parses[j]:
                    obj = (j, w[:-1] + _josa(w[:-1]))
                    break
        for j in range(head - 1, start - 1, -1):
            w = words[j]
            if (obj is None and not self.quoted[j] and w.endswith(("을", "를"))
                    and all(p.kind == korean_verbs.EXCL for p in self.parses[j])):
                obj = (j, w)  # '물을'은 '묻다'의 관형형으로도 읽혀서 EXCL 해석은 명사로 친다
                break
        if obj is None:  # 주제어가 대상인 꼴("빈 상자는 접어서")
            for j in range(head - 1, start - 1, -1):
                w = words[j]
                if (len(w) >= 2 and w.endswith(("은", "는")) and not self.parses[j] and not self.quoted[j]
                        and not w.endswith(("에는", "에서는", "로는", "때는", "에게는"))
                        and not self.an.analyze_word(w)):
                    obj = (j, w[:-1] + _josa(w[:-1]))
                    break
        if obj is None and head - 1 >= start and self.is_bare_noun(head - 1):
            w = words[head - 1]
            obj = (head - 1, w + _josa(w))
        if obj is None or obj[1] in _DEPENDENT_OBJECTS:
            return None
        j, w = obj
        parts = [w]
        prev = j - 1
        if prev >= start and (self.is_bare_noun(prev) or (
                words[prev].endswith(("와", "과", "랑")) and not self.parses[prev])):
            parts.insert(0, words[prev])  # 합성 명사(커피 찌꺼기)·나열(비닐과 끈)
        return " ".join(parts)

    def has_object(self, start: int, head: int) -> bool:
        if self.lemmas(head) & _NO_OBJECT_VERBS:
            return True
        for j in range(start, head):
            w = self.words[j]
            if w.endswith(("는지", "은지")) or (self.parses[j] and w.endswith("지")):
                return True  # '-는지'를 확인하다/보다
        return self.object_np(start, head) is not None

    def render(self, start: int, end: int, subs: dict[int, str]) -> str:
        """[start, end] 어절 범위의 원문을 subs 어절만 바꿔 돌려준다(띄어쓰기·부호 유지)."""
        pieces = []
        pos = self.matches[start - 1].end() if start > 0 else 0  # 여는 따옴표 등 앞 부호까지
        for j in range(start, end + 1):
            m = self.matches[j]
            pieces.append(self.text[pos:m.start()])
            pieces.append(subs.get(j, m.group()))
            pos = m.end()
        if end == len(self.words) - 1:
            pieces.append(self.text[pos:])
        return "".join(pieces).strip().strip(",").strip()


def _split_clauses(sentence: str, *, manner: bool = True) -> list[str]:
    """문장 하나를 동작 단계 문장들로 나눈다(위 설명). 나눌 곳이 없으면 [원문 그대로]."""
    analyzer = _clause_analyzer()
    if analyzer is None:
        return [sentence]
    c = _Clauses(sentence, analyzer, manner=manner)
    cuts = c.boundaries() if len(c.words) >= 2 else []
    if not cuts:
        return [sentence]
    spans: list[tuple[int, int, int | None, dict[int, str]]] = []
    start = 0
    for i, g, bend, polite in cuts:
        spans.append((start, g, c.group_start(i, start), {g: polite}))
        start = bend + 1  # '나서'·'다음에'는 버린다
    spans.append((start, len(c.words) - 1, None, {}))

    steps: list[str] = []
    carry: str | None = None
    for k, (s, e, head, subs) in enumerate(spans):
        if head is None:
            head = c.head_of(s, e)
        if head is None:
            return [sentence]  # 안전장치 — 동사 없는 단계는 만들지 않는다
        # 조사 없이 동사 앞에 놓인 대상 명사에 '을/를'을 붙인다("박스 접어서" → "박스를 접으세요").
        if head - 1 >= s and c.is_bare_noun(head - 1) and not (c.lemmas(head) & _NO_OBJECT_VERBS):
            w = c.words[head - 1]
            subs = {**subs, head - 1: w + _josa(w)}
        text = c.render(s, e, subs)
        own = None if c.lemmas(head) & _WEAR_VERBS else c.object_np(s, head)
        if k > 0 and carry and not c.has_object(s, head):
            text = f"{carry} {text}"
            own = own or carry
        carry = own
        if k < len(spans) - 1:
            text = text.rstrip(".") + "."
        steps.append(text)
    return steps


def _split_steps(text: str, *, manner: bool = True) -> list[str]:
    """직무 원문을 단계 문자열 리스트로 분할한다.

    1) 문장부호, 2) 순서 접속어(그리고/그다음 …), 3) 절 경계(_split_clauses — 연결 어미 -고/-어서,
    띄어진 '-어'형, -고 나서, -ㄴ 다음에), 4) 사전 밖 동사의 '-고,'(쉼표) 순서로 나눈다.
    manner=False는 방법·수단 동사 규칙을 끈 비교 측정용이다(eval/run_split_eval.py).
    """
    sentences = re.split(r"[.!?\n]+", text)
    conn_pattern = r"\s*(?:%s)[\s,]+" % "|".join(re.escape(c) for c in _SEQ_CONNECTIVES)

    chunks: list[str] = []
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        for part in re.split(conn_pattern, sentence):
            part = part.strip()
            if not part:
                continue
            for piece in _split_clauses(part, manner=manner):
                # 사전에 없는 동사의 '~고,'는 예전 규칙으로 한 번 더 나눈다.
                chunks.extend(_split_sequential(piece.rstrip(".")))
    return chunks


def _rule_decompose(raw_input: str, context: dict) -> DecomposeResult:
    """규칙 기반 분해(LLM 미사용/실패 시 폴백)."""
    text = raw_input.strip()
    chunks = _split_steps(text)

    steps: list[Step] = []
    for i, chunk in enumerate(chunks, start=1):
        sentence = chunk if chunk.endswith(("요", "다", ".", "!", "?")) else chunk + "."
        steps.append(Step(
            order=i,
            sentence=sentence,
            keywords=_extract_keywords(chunk),
            action_type=_guess_action(chunk),
            safety_flags=[],
        ))

    title = (chunks[0][:20] if chunks else "직무")
    job_text = " ".join(str(context.get(k, "")) for k in ("job", "business_type", "work_environment"))
    return DecomposeResult(task_title=title, job=infer_job_text(job_text + " " + raw_input), steps=steps)


_VALID_ACTIONS = VALID_ACTION_TYPES
_MAX_STEPS = 10
_MAX_SENTENCE = 120


def _build_from_llm(raw: dict) -> DecomposeResult:
    """LLM JSON → DecomposeResult. 가드레일: 형식/길이/개수 정규화 후 통과."""
    raw_steps = raw.get("steps") or []
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("LLM 응답에 steps가 없습니다.")

    steps: list[Step] = []
    for i, s in enumerate(raw_steps[:_MAX_STEPS], start=1):
        sentence = str(s.get("sentence", "")).strip()
        if not sentence:
            continue
        sentence = sentence[:_MAX_SENTENCE]
        action = s.get("action_type", "other")
        if action not in _VALID_ACTIONS:
            action = "other"
        symbol_query = [str(t).strip() for t in (s.get("symbol_query") or []) if str(t).strip()][:3]
        flags = [str(f).strip() for f in (s.get("safety_flags") or []) if str(f).strip()]
        keywords = [Keyword(term=t, pos="noun") for t in symbol_query] or _extract_keywords(sentence)
        steps.append(Step(
            order=i, sentence=sentence, keywords=keywords,
            symbol_query=symbol_query, action_type=action, safety_flags=flags,
        ))

    if not steps:
        raise ValueError("LLM 응답에서 유효한 단계를 만들지 못했습니다.")
    title = str(raw.get("task_title") or steps[0].sentence)[:40]
    job = str(raw.get("job") or "unknown")
    if job not in VALID_JOBS:
        job = "unknown"
    return DecomposeResult(task_title=title, job=job, steps=steps)


def decompose(raw_input: str, context: dict) -> DecomposeResult:
    """원문을 단계 배열로 분해한다.

    LLM이 설정돼 있으면 맥락적응 분해를 시도하고, 실패하면 규칙 기반으로 폴백한다.
    빈 입력은 main.py 가드레일에서 걸러진다.
    """
    if llm.llm_available():
        try:
            result = _build_from_llm(llm.llm_decompose(raw_input, context))
            logger.info("decompose via LLM: %s steps", len(result.steps))
            return result
        except Exception as e:  # noqa: BLE001 - LLM 실패 시 규칙 기반으로 폴백
            logger.warning("LLM decompose 실패, 규칙 기반 폴백: %s", e)

    return _rule_decompose(raw_input, context)
