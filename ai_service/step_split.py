"""두 동작 지시문 나누기 — 확실한 꼴만 자동으로 나누고, 나머지는 사업주에게 나누기를 제안한다.

제품 원칙: 한 단계에는 그림이 하나다. 그래서 "박스를 접어서 분리수거함에 넣으세요"는 두 단계여야 한다.
그런데 단계 문장은 발달장애 근로자가 읽는다. 틀린 문장·뜻이 뒤집힌 문장은 안 나눈 단계보다 훨씬 해롭다
(지난 시도 c577ad1·eb51a87: "버리지 말고 모아 두세요" → "버리세요", "비가 와서" → "비가 오세요",
"걸어서" → "거세요", "밥을 양치하세요", "엎어를 두세요"). 그래서 두 갈래로 나눈다.

A) 자동 분할 — 아래 조건을 **모두** 만족할 때만. 하나라도 어긋나면 한 단계로 둔다.
   1. 동작 경계가 연결 어미 `-고`(·`-고 나서`) / `-아서·-어서` / `-(으)ㄴ 다음에·후에·뒤에`다.
      연결 어미 없는 '-어'형("빵을 집어 봉투에 담아요")·`-며`·`-다가`·`-거나`는 자동으로 나누지 않는다.
   2. 앞 절 동사·뒤 절 동사가 모두 사전(그림 원형) 낱말이고, 표 기반 활용기(conjugate)가 지시형을 확실히
      만든다. 경계 어절은 활용기가 만든 꼴과 글자 그대로 같아야 하고(round trip), 분석기가 내는 원형이
      하나뿐이어야 한다(들어서: 듣다/들다 → 나누지 않음).
   3. 앞 절은 근로자가 하는 일이다 — 대상(-을/-를, 또는 대상을 받는 동사의 주제어 -은/-는)이 있고,
      주어(-이/-가)가 없고(비가 와서·전화가 울리면), 조건·때 절(-면·-기 전에·-ㄹ 때)이 붙지 않았다.
   4. 문장 어디에도 부정이 없다(-지 말다·-지 않다·안/못 + 동사·-면 안 되다·금지·절대).
   5. 보조 용언 묶음(빼 두다·꺼내 오다·닦아 주다)·연속 동사(눌러 맞추다)가 앞 절 동사가 아니고, 앞 절이
      방법·수단(눌러서 고정·잡고 당기다·밀고 가다·보고 꺼내다)이 아니다. 뒤 절이 '가다/오다'뿐이면
      앞 절이 가는 방법일 수 있어 나누지 않는다.
   6. 쉼표·따옴표가 없다(쉼표로 이은 대상 나열을 자르지 않는다).
   7. `-아서·-어서`는 뒤 절에 제 대상(-을/-를)이 없을 때만 — 순차의 '-어서'는 같은 대상을 이어서 다룬다.
      뒤 절에 다른 대상이 있으면 대개 방법이다("물을 뿌려서 흙먼지를 씻어내다").
   8. 만든 문장마다 문법 자가 검사(_grammar_ok)를 통과한다. 하나라도 실패하면 나누지 않는다.
   앞 절은 끝 어절만 '-(으)세요'로 바꾸고 나머지는 원문 그대로 둔다. 뒤 절은 원문 그대로 둔다.
   대상 넘기기는 좁게만: 뒤 절에 대상이 없고, 앞 동사가 대상을 그대로 남기는 손질(접다·묶다·줍다 …)이고,
   뒤 동사가 그 물건을 옮기거나 놓는 동작(넣다·담다·놓다 …)이고, 앞 대상이 깨끗한 명사일 때
   "상자를 분리수거함에 넣으세요"처럼 명사 + 을/를만 붙인다. 모르면 붙이지 않는다.

B) 나누기 제안 — 자동으로 나누지 않은 단계에 동작이 둘 이상이면 단계는 그대로 두고 제안을 붙인다
   (Step.split_suggestion / split_reason). 사업주가 검토 화면에서 고쳐 확정해야만 바뀐다.
   - 부정 문장: 제안 문장을 만들지 않는다(reason="negation") — 사업주가 직접 쓴다.
   - 그 밖: 같은 활용기·같은 문법 검사로 초안을 만든다. 조건절은 그 절이 붙은 단계에 남긴다.
     초안을 못 만들면 문장 없이 힌트만 준다(reason="multi_action", suggestion=None).

닫힌 목록(방법 동사·대상 넘기기 동사)은 문장이 아니라 동사의 뜻 갈래로 정한다 — 정답셋 문구를 예외로
넣지 않는다. 측정은 eval/run_split_eval.py, 기록은 eval/README.md.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache

import conjugate
import korean_verbs as kv

logger = logging.getLogger("ai_harness.step_split")

# ---- 닫힌 목록 ---------------------------------------------------------------------------

# 방법·수단 동사. '-고/-어서' 꼴로 뒤 동작의 방식·도구·자세·참고를 말할 때가 대부분이라 따로 보여 줄
# 그림이 아니다("손잡이를 잡고 당기다", "카트를 밀어서 옮기다", "뚜껑을 돌려서 닫다", "조심해서 뜯다",
# "주문서를 보고 꺼내다"). 이 동사가 앞 절이면 자동으로 나누지 않고, 동작 수에도 세지 않는다.
MANNER_VERBS = frozenset({
    "누르다", "맞추다", "밀다", "당기다", "잡아당기다", "끌어당기다", "끌다", "돌리다", "잡다", "쥐다",
    "들다", "조심하다", "이용하다", "사용하다", "따르다", "타다", "걷다", "보다", "들여다보다",
})

# 이동·왕래 동사. 뒤 절이 이것뿐이면 앞 절은 '들고/싣고 가는' 방법일 수 있다("바구니를 밀고 가세요").
# 앞 절이 이동이면 대상이 없어 3번 조건에서 이미 빠진다.
BARE_MOTION = frozenset({"가다", "오다", "다니다", "나가다", "나오다", "들어가다", "들어오다"})

# 일어나는 일(상태 변화) 동사 — 지시가 아니다. 대개 주어(-이/-가)와 함께 와 3번 조건에서 빠지지만,
# 주어를 못 알아본 경우를 위해 동사로도 막는다.
EVENT_VERBS = frozenset({
    "울리다", "끝나다", "나다", "비다", "차다", "멈추다", "떨어지다", "생기다", "도착하다", "흐르다",
    "쌓이다", "열리다", "닫히다", "걸리다", "넘어지다", "쏟아지다", "흩어지다", "되다", "출력되다",
})

# 대상을 그대로 남기는 손질 동사 — 손질한 그 물건을 다음 동작에서 옮기거나 놓는다
# ("상자를 접어서 넣다", "봉투를 묶어서 빼다", "매트를 꺼내서 털다").
# 비우다(비운 통이 아니라 내용물을 옮긴다)·착용 동사(입은 것은 몸에 남는다)·확인 동사(확인한 것을
# 다루는지 모른다)·바르기 동사(재료가 아니라 바른 자리를 다룬다)는 넣지 않는다.
CARRY_SOURCE = frozenset({
    "접다", "묶다", "줍다", "개다", "헹구다", "씻다", "받다", "집다", "꺼내다", "빼다", "모으다",
    "세다", "끼우다", "닦다", "포장하다", "자르다", "뽑다",
})
# 물건을 옮기거나 놓는 동사 — 앞 절에서 손질한 물건이 그대로 대상이 된다.
CARRY_TARGET = frozenset({
    "넣다", "담다", "놓다", "내려놓다", "올리다", "올려놓다", "버리다", "모으다", "옮기다", "쌓다",
    "걸다", "꽂다", "가져오다", "가져가다", "싣다", "털다", "깔다", "꺼내다", "빼다", "적다",
    "전달하다", "건네다", "두다", "모아두다", "정리하다", "보관하다",
})
# 주제어(-은/-는)를 대상으로 보는 동사 — 대상을 받는 것이 분명한 손질 동사만.
TOPIC_OBJECT_VERBS = CARRY_SOURCE | frozenset({"치우다", "버리다", "정리하다", "닫다", "열다"})

# 대상으로 넘기면 뜻이 없는 의존 명사·수량 명사.
_DEPENDENT_NOUNS = frozenset({
    "것", "거", "걸", "데", "수", "개", "장", "명", "번", "줄", "칸", "잔", "병", "통", "봉", "곳",
    "쪽", "위", "아래", "밑", "옆", "앞", "뒤", "안", "속", "밖", "사이", "끝",
})

# 조건·때를 나타내는 말(앞 절에 붙으면 자동으로 나누지 않는다).
_TIME_WORDS = frozenset({"전에", "전", "때", "때는", "때에", "때도", "동안", "동안에", "까지", "때까지"})
# '-(으)ㄴ 다음에/후에/뒤에'의 때 명사.
_TEMPORAL_NOUNS = frozenset({"다음에", "후에", "뒤에", "다음", "후", "뒤", "다음엔", "후엔", "뒤엔"})

# '-이'로 끝나지만 주어가 아닌 부사(닫힌 목록 — 일반 한국어 부사). 첩어 + '-이'(줄줄이·겹겹이)는 겉모양으로 본다.
_I_ADVERBS = frozenset({
    "같이", "똑같이", "깨끗이", "많이", "높이", "깊이", "반듯이", "따뜻이", "일일이", "틈틈이",
    "곳곳이", "낱낱이", "겹겹이", "가까이", "길이", "없이", "빈틈없이", "끊임없이", "가지런히",
})

# 부정. 문장 어디에 있든 자동으로 나누지 않는다(앞 절을 떼면 "버리세요"처럼 뜻이 뒤집힌다).
_NEGATION_RE = re.compile(
    r"지\s*(?:말|마|않|못)|않|말고|마세요|마요|말아|금지|절대|안\s*(?:돼|되)|못\s*하|안\s*하"
)
_NEGATION_ADVERBS = ("안", "못")
_QUOTE_CHARS = "\"'“”‘’「」『』"

# 형용사 어간(깨끗하고·빠르고) — 동작이 아니다.
_ADJ_STEMS = frozenset({
    "깨끗", "튼튼", "조용", "깔끔", "안전", "빠르", "느리", "단단", "부드럽", "따뜻", "차갑", "무겁",
    "가볍", "크", "작", "많", "좋", "나쁘", "예쁘", "더럽", "넓", "좁", "높", "낮", "두껍", "얇",
    "밝", "어둡", "정확", "확실", "꼼꼼", "신선", "같", "다르", "맞", "필요",
})


@dataclass
class SplitOutcome:
    """한 조각(문장)을 어떻게 다룰지."""
    steps: list[str]                       # 자동 분할이면 2개 이상, 아니면 [원문]
    auto: bool = False
    suggestion: list[str] | None = None    # 자동 분할하지 않은 여러 동작 단계의 나누기 초안
    reason: str | None = None              # "multi_action" | "negation" | None
    actions: int = 1
    why_not: list[str] = field(default_factory=list)   # 자동으로 나누지 않은 이유(평가·디버그용)


@lru_cache(maxsize=1)
def _analyzer() -> kv.Analyzer | None:
    """매칭과 같은 동사 사전(그림 원형). 그림 데이터를 못 읽으면 None — 나누지 않는다."""
    try:
        import local_aac
        return local_aac._verb_analyzer()
    except Exception as e:  # noqa: BLE001 - 사전이 없어도 분해는 돼야 한다
        logger.warning("동사 사전을 못 읽어 단계 나누기를 끕니다: %s", e)
        return None


@lru_cache(maxsize=1)
def _noun_vocab() -> frozenset[str]:
    try:
        import local_aac
        return local_aac._asset_noun_vocab()
    except Exception:  # noqa: BLE001
        return frozenset()


def _has_final(word: str) -> bool:
    """마지막 글자에 받침이 있는가."""
    parts = kv._split(word[-1]) if word else None
    return parts is not None and parts[2] != 0


def _josa(noun: str) -> str:
    return "을" if _has_final(noun) else "를"


def _is_adjective(lemma: str) -> bool:
    stem = lemma[:-1]
    if stem.endswith("하"):
        stem = stem[:-1]
    return stem in _ADJ_STEMS


def has_negation(text: str, analyzer: kv.Analyzer | None = None) -> bool:
    """부정 표현이 있는가. '안/못'은 뒤가 동사일 때만 부정으로 본다("차 안 바닥"의 '안'은 자리)."""
    if _NEGATION_RE.search(text):
        return True
    words = kv._TOKEN_RE.findall(text)
    an = analyzer or _analyzer()
    for i, w in enumerate(words[:-1]):
        if w in _NEGATION_ADVERBS and (an is None or an.analyze_word(words[i + 1])):
            return True
    return False


@dataclass
class _Action:
    head: int          # 동사 어절(원형을 가진 어절)
    end: int           # 경계 어절(보조 용언까지 포함한 마지막 어절)
    stop: int          # 이 동작 절의 마지막 어절(-고 나서의 '나서', -ㄴ 다음에의 '다음에' 포함)
    lemmas: frozenset[str]
    boundary: str | None = None   # "go" | "seo" | "adn" | "bare" | "other" | None(마지막 동작)
    compound: bool = False        # 보조 용언 묶음·연속 동사·한 어절 안 보조 용언
    manner: bool = False


class _Sentence:
    def __init__(self, text: str, an: kv.Analyzer) -> None:
        self.text = text
        self.an = an
        self.matches = list(kv._TOKEN_RE.finditer(text))
        self.words = [m.group() for m in self.matches]
        self.own = [an.analyze_word(w) for w in self.words]
        self.parses: list[list[kv.Parse]] = [[] for _ in self.words]
        for idx, p in an.analyze_text(text):
            self.parses[idx].append(p)
        self.quoted = self._quoted_mask()
        self.kind = self._effective_kinds()

    def _quoted_mask(self) -> list[bool]:
        out = []
        for m in self.matches:
            before = self.text[:m.start()]
            out.append(sum(before.count(q) for q in _QUOTE_CHARS) % 2 == 1)
        return out

    def _effective_kinds(self) -> dict[int, str]:
        """어절의 대표 종류. 조건절 앞 연결형은 조건절 범위다(lemma_roles와 같은 규칙):
        "점심 먹고 오면"의 '먹고'는 할 일이 아니다. '-고 간/온'("두고 간 옷")은 관형절이다."""
        rep: dict[int, str] = {}
        for i, ps in enumerate(self.parses):
            if ps:
                main = [p for p in ps if p.kind in kv.MAIN_KINDS]
                rep[i] = (main or ps)[0].kind
        out: dict[int, str] = {}
        following = None
        for i in sorted(rep, reverse=True):
            k = rep[i]
            if k in (kv.CONN, kv.BARE) and following == kv.COND:
                k = kv.COND
            elif (k == kv.CONN and out.get(i + 1) == kv.EXCL
                  and {p.lemma for p in self.parses[i + 1]} & kv.MOTION_VERBS):
                k = kv.EXCL
            out[i] = k
            following = k
        return out

    # 어절 성격 ------------------------------------------------------------------------
    def is_verb_word(self, i: int) -> bool:
        return bool(self.own[i]) or bool(self.parses[i])

    def _aux_word(self, j: int) -> bool:
        return (not self.parses[j]) and any(q.lemma in kv._AUX_OR_PASSIVE for q in self.own[j])

    def group_end(self, i: int) -> int:
        j = i
        while j + 1 < len(self.words) and self._aux_word(j + 1):
            j += 1
        return j

    def is_object(self, j: int) -> bool:
        w = self.words[j]
        return (len(w) >= 2 and w.endswith(("을", "를")) and not self.quoted[j]
                and not self.is_verb_word(j) and re.fullmatch(r"[가-힣]+", w) is not None)

    def is_topic(self, j: int) -> bool:
        w = self.words[j]
        return (len(w) >= 2 and w.endswith(("은", "는")) and not self.quoted[j]
                and not self.is_verb_word(j) and re.fullmatch(r"[가-힣]+", w) is not None)

    def is_subject(self, j: int) -> bool:
        """조사 '-이/-가'가 붙은 명사인가. 받침에 맞는 조사만 본다(컵이 / 바구니가)."""
        w = self.words[j]
        if (len(w) < 2 or self.quoted[j] or self.is_verb_word(j) or w in _I_ADVERBS
                or w in _noun_vocab() or re.fullmatch(r"[가-힣]+", w) is None):
            return False
        stem = w[:-1]
        half = len(stem) // 2
        if w.endswith("이") and len(stem) % 2 == 0 and half and stem[:half] == stem[half:]:
            return False   # 첩어 부사(줄줄이·겹겹이·틈틈이)
        if w.endswith("이"):
            return _has_final(stem)
        if w.endswith("가"):
            return not _has_final(stem)
        return False

    def _serial_next(self, end: int) -> bool:
        """'-어'형 바로 뒤가 사전 동사의 할 일 어절인가(연속 동사). '유통기한'처럼 'X하다' 폴백으로만
        읽히는 명사는 동사로 보지 않는다."""
        j = end + 1
        if j >= len(self.words) or self.quoted[j] or self.kind.get(j) not in kv.MAIN_KINDS:
            return False
        return any(p.lemma in self.an.lemmas for p in self.parses[j])

    def _compound_span(self, i: int) -> frozenset[str]:
        """i 어절의 해석 중 다음 어절까지 걸친 합성 동사 원형(analyze_text가 붙여 본 것)."""
        w = self.words[i]
        return frozenset(p.lemma for p in self.parses[i]
                         if p.kind in kv.MAIN_KINDS and len(p.lemma) - 1 > len(w) and i + 1 < len(self.words))

    def main_lemmas(self, i: int) -> frozenset[str]:
        return frozenset(p.lemma for p in self.parses[i] if p.kind in kv.MAIN_KINDS)

    # 동작 찾기 ------------------------------------------------------------------------
    def actions(self) -> list[_Action]:
        n = len(self.words)
        out: list[_Action] = []
        i = 0
        pending_serial = False
        while i < n:
            if not self.parses[i] or self.quoted[i]:
                i += 1
                continue
            kind = self.kind.get(i)
            lemmas = self.main_lemmas(i)
            end = self.group_end(i)
            if kind in kv.MAIN_KINDS:
                if not lemmas or lemmas <= kv._LIGHT_VERBS or all(_is_adjective(lm) for lm in lemmas):
                    i = end + 1
                    continue
                if self.words[i] in kv._CARRY_WORDS and end + 1 < n and self.parses[end + 1]:
                    i = end + 1   # "갖다 놓으세요"의 '갖다'는 뒤 동작에 딸린 말
                    continue
                if kind == kv.BARE and self._serial_next(end):
                    pending_serial = True   # "눌러 맞추세요" — 다음 동사와 한 동작
                    i = end + 1
                    continue
                span = self._compound_span(i)
                if span:
                    # 띄어 쓴 합성 동사("밀어 넣으세요" → 밀어넣다) — 다음 어절까지 한 동작
                    lemmas = span
                    pending_serial = True
                    end = self.group_end(i + 1)
                    kind = self.kind.get(i + 1, kind)
                compound = pending_serial or end != i or any(p.aux for p in self.parses[i])
                pending_serial = False
                act = _Action(head=i, end=end, stop=end, lemmas=lemmas, compound=compound)
                act.manner = bool(lemmas & MANNER_VERBS)
                word = self.words[end]
                if kind == kv.CONN:
                    if word.endswith(("고", "고서")) and not word.endswith("다고"):
                        act.boundary = "go"
                        if end + 1 < n and self.words[end + 1] == "나서":
                            act.stop = end + 1
                    elif word.endswith("서") and not word.endswith("면서"):
                        act.boundary = "seo"
                    elif word.endswith(("며", "면서")):
                        act.boundary = "with"   # 동시 동작 — 뒤 동작과 한 단계
                    else:
                        act.boundary = "other"  # -다가·-거나·-지·-도 …
                elif kind == kv.BARE:
                    act.boundary = "bare"
                out.append(act)
                i = act.stop + 1
                continue
            if (kind == kv.EXCL and end + 1 < n and self.words[end + 1] in _TEMPORAL_NOUNS
                    and lemmas == frozenset() and self.parses[i]):
                lem = frozenset(p.lemma for p in self.parses[i])
                if not (lem <= kv._LIGHT_VERBS) and any(self.kind.get(j) in kv.MAIN_KINDS
                                                        for j in range(end + 2, n)):
                    act = _Action(head=i, end=end, stop=end + 1, lemmas=lem, boundary="adn",
                                  compound=end != i)
                    act.manner = bool(lem & MANNER_VERBS)
                    out.append(act)
                    i = act.stop + 1
                    continue
            i = end + 1
        # 동시 동작(-며)은 뒤 동작에 합친다.
        merged: list[_Action] = []
        for a in out:
            if merged and merged[-1].boundary == "with":
                merged[-1] = a
                continue
            merged.append(a)
        if merged:
            merged[-1].boundary = None
        return merged

    def clause_has_event_subject(self, lo: int, hi: int) -> bool:
        """[lo, hi)에 주어(-이/-가)가 있는가. 조건절·관형절("전화가 울리면", "손님이 입어 본 옷")의
        주어는 그 절 것이라 세지 않는다 — 마지막 비서술 동사 어절 뒤부터 본다."""
        start = lo
        for j in range(lo, hi):
            if self.parses[j] and self.kind.get(j) not in kv.MAIN_KINDS:
                start = j + 1
        return any(self.is_subject(j) for j in range(start, hi))

    def clause_object(self, lo: int, hi: int) -> int | None:
        """[lo, hi)에서 대상(-을/-를) 어절 번호(마지막 것)."""
        found = None
        for j in range(lo, hi):
            if self.is_object(j):
                found = j
        return found

    def clause_topic(self, lo: int, hi: int) -> int | None:
        found = None
        for j in range(lo, hi):
            if self.is_topic(j):
                found = j
        return found

    def clause_has_condition(self, lo: int, hi: int) -> bool:
        for j in range(lo, hi):
            if self.kind.get(j) == kv.COND or self.words[j] in _TIME_WORDS:
                return True
            if self.kind.get(j) == kv.EXCL and j + 1 < len(self.words) and self.words[j + 1] in _TIME_WORDS:
                return True
        return False


# ---- 활용 -----------------------------------------------------------------------------------

def _certain_lemma(s: _Sentence, act: _Action) -> str | None:
    """경계 어절의 원형 — 분석기 후보가 하나이고, 사전에 있고, 활용이 확실할 때만."""
    if len(act.lemmas) != 1:
        return None
    lemma = next(iter(act.lemmas))
    if lemma not in s.an.lemmas or _is_adjective(lemma) or lemma in kv._LIGHT_VERBS:
        return None
    forms = conjugate.conjugate(lemma)
    if forms is None or forms.polite is None:
        return None
    return lemma


def _rewrite_boundary(s: _Sentence, act: _Action) -> str | None:
    """경계 어절(연결형)을 지시형으로 바꾼 것. 겉모양이 활용기와 글자 그대로 같아야 한다."""
    if act.compound:
        return None
    lemma = _certain_lemma(s, act)
    if lemma is None:
        return None
    forms = conjugate.conjugate(lemma)
    word = s.words[act.end]
    if act.boundary == "go":
        ok = word in (forms.go, forms.go + "서")
    elif act.boundary == "seo":
        body = word[:-1]
        ok = word in forms.seo() and not conjugate.is_homograph_a_form(body)
    elif act.boundary == "bare":
        ok = word in forms.a and not conjugate.is_homograph_a_form(word)
    elif act.boundary == "adn":
        # 받침 있는 어간의 '-은'과 '-한'만 — 받침 없는 어간의 '-ㄴ'(쓴: 쓰다/쓸다)은 원형이 갈린다.
        ok = word == forms.adnominal and (word.endswith("은") or lemma.endswith("하다"))
    else:
        ok = False
    if not ok:
        return None
    return forms.polite   # None이면(ㄹ 탈락형이 다른 동사와 겹침) 나누지 않는다


# ---- 문법 자가 검사 -------------------------------------------------------------------------

_PARTICLES = ("을", "를", "이", "가", "은", "는", "에", "로", "의", "도")


def _grammar_ok(sentence: str, an: kv.Analyzer) -> bool:
    """만든 단계 문장의 겉모양 검사. 하나라도 어긋나면 그 문장을 쓰지 않는다.

    - 두 어절 이상이고 마침표로 끝난다.
    - 마지막 어절이 '-요'·'-십시오'로 끝나는 종결 서술어로 분석된다.
    - 마지막 어절 말고는 이어지는 동작(연결형 -고/-어서, 어미 없는 -어)이 남지 않았다.
    - 동사 활용형에 조사가 붙은 어절이 없다("엎어를", "접고를").
    """
    if not sentence.endswith(".") or "  " in sentence:
        return False
    body = sentence[:-1].strip()
    words = kv._TOKEN_RE.findall(body)
    if len(words) < 2:
        return False
    last = words[-1]
    if not last.endswith(("요", "십시오")):
        return False
    parsed = an.analyze_text(body)
    last_idx = len(words) - 1
    if not any(q.kind == kv.FINAL for q in an.analyze_word(last)):
        return False
    for i, p in parsed:
        if i < last_idx and p.kind in (kv.CONN, kv.BARE):
            # 연속 동사·보조 용언 앞 '-어'형은 괜찮다(바로 뒤가 동사).
            if p.kind == kv.BARE and i + 1 <= last_idx and an.analyze_word(words[i + 1]):
                continue
            return False
    for w in words:
        if an.analyze_word(w) or not w.endswith(_PARTICLES) or len(w) < 2:
            continue
        stem = w[:-1]
        if any(q.kind in (kv.BARE, kv.CONN, kv.FINAL) for q in an.analyze_word(stem)):
            return False
    return True


# ---- 나누기 ------------------------------------------------------------------------------------

_COORD_ENDINGS = ("와", "과", "랑", "이랑", "하고", "및")


def _object_word(s: _Sentence, lo: int, hi: int, lemma: str | None) -> int | None:
    """절의 대상 어절: -을/-를, 없으면(대상을 받는 손질 동사일 때) 주제어 -은/-는."""
    j = s.clause_object(lo, hi)
    if j is None and lemma in TOPIC_OBJECT_VERBS:
        j = s.clause_topic(lo, hi)
    return j


def _gap(s: _Sentence, j: int) -> str:
    """j-1 어절과 j 어절 사이의 원문(띄어쓰기·쉼표)."""
    return s.text[s.matches[j - 1].end():s.matches[j].start()]


def _coordinated(s: _Sentence, j: int, lo: int) -> bool:
    """대상이 나열인가 — '와/과'로 이음("숟가락과 젓가락은", "고무장갑과 앞치마를") 또는 쉼표("컵, 접시, 수저를")."""
    if j - 1 < lo:
        return False
    if any(c in _gap(s, j) for c in ",，·"):
        return True
    return s.words[j - 1].endswith(_COORD_ENDINGS) and not s.is_verb_word(j - 1)


def _noun_phrase(s: _Sentence, j: int, lo: int) -> str | None:
    """대상 어절에서 조사를 뗀 명사(앞 어절이 그림 명사면 함께: "테이프 심"). 깨끗하지 않으면 None."""
    noun = s.words[j][:-1]
    if (not noun or noun in _DEPENDENT_NOUNS or re.fullmatch(r"[가-힣]+", noun) is None
            or s.an.analyze_word(noun) or _coordinated(s, j, lo)):
        return None
    if (j - 1 >= lo and _gap(s, j) == " " and s.words[j - 1] in _noun_vocab()
            and not s.is_verb_word(j - 1)):
        noun = f"{s.words[j - 1]} {noun}"
    return noun


def _carries(s: _Sentence, acts: list[_Action]) -> list[str | None]:
    """절마다 앞에 붙일 대상("상자를"). 좁은 조건(모듈 설명 A)을 모두 만족할 때만, 아니면 None.

    뒤 절에 제 대상(-을/-를·주제어·-도/-만)이 없고, 경계가 -고/-어서이고, 앞 동사가 대상을 그대로 남기는
    손질(CARRY_SOURCE)이고, 뒤 동사가 그 물건을 옮기거나 놓는 동작(CARRY_TARGET)일 때만 붙인다.
    """
    out: list[str | None] = [None] * len(acts)
    lo = 0
    prev_noun: str | None = None
    for k, act in enumerate(acts):
        if k > 0:
            prev = acts[k - 1]
            src = next(iter(prev.lemmas)) if len(prev.lemmas) == 1 else None
            own_obj = (s.clause_object(lo, act.head) is not None or s.clause_topic(lo, act.head) is not None
                       or any(s.words[j].endswith(("도", "만")) and not s.is_verb_word(j)
                              for j in range(lo, act.head)))
            if (prev_noun and not own_obj and prev.boundary in ("go", "seo") and src in CARRY_SOURCE
                    and act.lemmas & CARRY_TARGET):
                out[k] = f"{prev_noun}{_josa(prev_noun)}"
        lemma = next(iter(act.lemmas)) if len(act.lemmas) == 1 else None
        j = _object_word(s, lo, act.head, lemma)
        prev_noun = _noun_phrase(s, j, lo) if j is not None else (out[k][:-1] if out[k] else None)
        lo = act.stop + 1
    return out


def _build(s: _Sentence, acts: list[_Action]) -> list[str] | None:
    """동작 경계마다 앞 절을 지시형으로 바꿔 단계 문장 목록을 만든다. 하나라도 못 만들면 None."""
    pieces: list[str] = []
    carries = _carries(s, acts)
    lo = 0
    for k, act in enumerate(acts):
        if k == len(acts) - 1:
            text = s.text[s.matches[lo].start():].strip().rstrip(".!?。 ")
        else:
            polite = _rewrite_boundary(s, act)
            if polite is None:
                return None
            head_text = s.text[s.matches[lo].start():s.matches[act.end].start()]
            text = (head_text + polite).strip()
        if carries[k]:
            text = f"{carries[k]} {text}"
        sentence = text + "."
        if not _grammar_ok(sentence, s.an):
            return None
        pieces.append(sentence)
        lo = act.stop + 1
    return pieces


def _next_lemma_ok(s: _Sentence, act: _Action) -> bool:
    """뒤 절 동사는 원문 그대로 두므로, 원형 후보 중 하나가 사전 낱말이고 활용이 확실하면 된다."""
    return any(lm in s.an.lemmas and lm not in kv._LIGHT_VERBS and not _is_adjective(lm)
               and conjugate.conjugate(lm) is not None for lm in act.lemmas)


def _auto_blockers(s: _Sentence, acts: list[_Action]) -> list[str]:
    """자동 분할을 막는 이유(없으면 빈 목록). 모듈 설명 A의 조건."""
    why: list[str] = []
    if any(c in s.text for c in ",，"):
        why.append("comma")
    if any(c in s.text for c in _QUOTE_CHARS):
        why.append("quote")
    carries = _carries(s, acts)
    lo = 0
    for k, act in enumerate(acts[:-1]):
        nxt = acts[k + 1]
        nlo = act.stop + 1
        if act.boundary not in ("go", "seo", "adn"):
            why.append(f"boundary:{act.boundary}")
        if act.compound:
            why.append("compound")
        if act.manner:
            why.append("manner")
        lemma = _certain_lemma(s, act)
        if lemma is None:
            why.append("uncertain_lemma")
        elif lemma in EVENT_VERBS or lemma in kv.MOTION_VERBS:
            why.append("event_or_motion")
        if not _next_lemma_ok(s, nxt):
            why.append("uncertain_next_lemma")
        elif nxt.lemmas <= BARE_MOTION:
            why.append("next_is_motion")
        if s.clause_has_condition(lo, act.head):
            why.append("condition")
        if s.clause_has_event_subject(lo, act.head):
            why.append("subject")
        j = _object_word(s, lo, act.head, lemma)
        if j is None and not carries[k]:
            why.append("no_object")
        if j is not None and _coordinated(s, j, lo):
            why.append("coordinated_object")
        if act.boundary == "seo" and s.clause_object(nlo, nxt.head) is not None:
            why.append("seo_new_object")
        lo = nlo
    return why


def split_clause(text: str) -> SplitOutcome:
    """한 조각을 자동 분할·제안·그대로 중 하나로 정한다."""
    original = text.strip()
    an = _analyzer()
    if an is None or not original:
        return SplitOutcome(steps=[original])
    s = _Sentence(original, an)
    all_acts = s.actions()
    acts = _counted(s, all_acts)
    if len(acts) < 2:
        return SplitOutcome(steps=[original], actions=len(acts))
    if has_negation(original, an):
        return SplitOutcome(steps=[original], suggestion=None, reason="negation", actions=len(acts),
                            why_not=["negation"])
    # 세지 않은 동작(방법·사건)이 사이에 있으면 절 경계가 어긋나므로 문장을 만들지 않는다(힌트만).
    if len(all_acts) != len(acts):
        return SplitOutcome(steps=[original], suggestion=None, reason="multi_action", actions=len(acts),
                            why_not=["uncounted_action"])
    why = _auto_blockers(s, all_acts)
    pieces = _build(s, all_acts)
    if not why and pieces:
        return SplitOutcome(steps=pieces, auto=True, actions=len(acts))
    return SplitOutcome(steps=[original], suggestion=pieces, reason="multi_action", actions=len(acts),
                        why_not=why or ["grammar"])


def _counted(s: _Sentence, acts: list[_Action]) -> list[_Action]:
    """동작 수에 세는 것만. 빼는 것: 방법·수단 앞 절, 일어나는 일(사건 동사, 주어 있고 대상 없는 앞 절)."""
    out = []
    lo = 0
    for act in acts:
        skip = (act.boundary is not None and act.manner) or bool(act.lemmas and act.lemmas <= EVENT_VERBS)
        if (not skip and act.boundary is not None and s.clause_has_event_subject(lo, act.head)
                and s.clause_object(lo, act.head) is None and s.clause_topic(lo, act.head) is None):
            skip = True
        if not skip:
            out.append(act)
        lo = act.stop + 1
    return out
