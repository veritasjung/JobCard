"""단계 나누기(step_split) — 확실한 꼴만 자동으로 나누고, 나머지는 한 단계로 두고 제안한다.

여기 문장은 정답셋 문장이 아니라 일반 일터 지시문으로 새로 썼다. 지난 시도(c577ad1·eb51a87)가 검증에서
걸린 꼴(부정 뒤집힘·사건 절·걸어서·대상 잘못 넘기기·'엎어를')을 그대로 반례로 둔다.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import step_split  # noqa: E402
from step_split import split_clause  # noqa: E402

# ---- 자동으로 나누는 꼴 ------------------------------------------------------------------

SAFE = [
    # -고: 대상이 있는 두 동작, 뒤 절은 원문 그대로
    ("손을 씻고 장갑을 끼세요.", ["손을 씻으세요.", "장갑을 끼세요."]),
    ("뚜껑을 열고 물을 부으세요.", ["뚜껑을 여세요.", "물을 부으세요."]),
    ("쓰레기를 버리고 손을 씻으세요.", ["쓰레기를 버리세요.", "손을 씻으세요."]),
    ("상자를 접고 나서 테이프를 붙이세요.", ["상자를 접으세요.", "테이프를 붙이세요."]),
    # -어서: 같은 물건을 이어서 다룬다 → 대상을 넘긴다(손질 동사 → 옮기기·놓기 동사)
    ("상자를 접어서 분리수거함에 넣으세요.", ["상자를 접으세요.", "상자를 분리수거함에 넣으세요."]),
    ("봉투를 묶어서 밖으로 꺼내세요.", ["봉투를 묶으세요.", "봉투를 밖으로 꺼내세요."]),
    ("영수증을 받아서 상자에 넣어요.", ["영수증을 받으세요.", "영수증을 상자에 넣어요."]),
    ("빈 컵은 헹궈서 바구니에 모아 두세요.", ["빈 컵은 헹구세요.", "컵을 바구니에 모아 두세요."]),
    # 사전 밖 동사 + 보조 용언("엎어 두세요")은 뒤 절 그대로 — 조사를 붙이지 않는다
    ("컵을 씻어서 건조대에 엎어 두세요.", ["컵을 씻으세요.", "컵을 건조대에 엎어 두세요."]),
    # -(으)ㄴ 다음에/후에/뒤에(받침 있는 어간 '-은', '-한'만)
    ("손을 씻은 후에 장갑을 끼세요.", ["손을 씻으세요.", "장갑을 끼세요."]),
    ("선반을 정리한 뒤에 바닥을 닦으세요.", ["선반을 정리하세요.", "바닥을 닦으세요."]),
    # 세 동작 — 경계가 모두 안전할 때만
    ("매트를 꺼내서 털고 다시 깔아 주세요.", ["매트를 꺼내세요.", "매트를 터세요.", "다시 깔아 주세요."]),
]


@pytest.mark.parametrize("text,expected", SAFE)
def test_safe_patterns_are_split(text, expected):
    out = split_clause(text)
    assert out.auto, (text, out.why_not)
    assert out.steps == expected
    assert out.suggestion is None and out.reason is None


def test_every_generated_sentence_passes_the_grammar_check():
    an = step_split._analyzer()
    for text, _ in SAFE:
        for piece in split_clause(text).steps:
            assert step_split._grammar_ok(piece, an), piece
            assert not step_split.has_negation(piece)


# ---- 자동으로 나누지 않는 꼴 -----------------------------------------------------------

NEGATION = [
    "버리지 말고 모아 두세요.",
    "장갑을 벗지 말고 칼을 닦으세요.",
    "약품을 섞지 말고 따로 보관하세요.",
    "상자를 접고 테이프는 버리지 마세요.",
    "포장을 뜯지 않고 선반에 올려요.",
    "기계를 끄지 않고 청소하면 안 돼요.",
    "물을 틀면 안 되고 걸레로 닦으세요.",
    "전원을 안 끄고 필터를 갈면 위험해요.",
]


@pytest.mark.parametrize("text", NEGATION)
def test_negation_is_never_split(text):
    out = split_clause(text)
    assert not out.auto and out.steps == [text]
    assert out.suggestion is None          # 초안을 만들지 않는다 — 떼면 뜻이 뒤집힌다
    assert out.reason in (None, "negation")


def test_negation_with_two_actions_gets_hint_without_draft():
    out = split_clause("장갑을 벗지 말고 칼을 닦으세요.")
    assert out.reason == "negation" and out.suggestion is None


def test_location_an_is_not_negation():
    assert not step_split.has_negation("차 안 바닥 매트를 꺼내세요.")
    assert step_split.has_negation("뚜껑을 안 닫았어요.")


MUST_NOT_SPLIT = [
    # 보조 용언 묶음
    "상자를 빼 두고 바닥을 닦으세요.",
    "컵을 닦아 주고 쟁반에 놓으세요.",
    # 방법·수단
    "손으로 눌러서 고정하세요.",
    "부품을 홈에 맞춰서 끼우세요.",
    "계단으로 걸어서 올라가요.",
    "카트를 밀고 가세요.",
    "손잡이를 잡고 당기세요.",
    "물건을 들고 창고로 가세요.",
    "주문서를 보고 컵을 꺼내세요.",
    # 조건·때 절이 앞 절에 붙음
    "출근하면 카드를 찍고 이름을 쓰세요.",
    "일하기 전에 손을 씻고 장갑을 끼세요.",
    "점심을 먹고 오면 앞치마를 입으세요.",
    # 일어나는 일(주어 -이/-가)
    "비가 와서 우산을 챙기세요.",
    "손님이 나가고 테이블을 닦으세요.",
    "기계가 멈추고 불이 꺼지면 문을 여세요.",
    # 쉼표·나열 대상
    "컵, 접시, 수저를 씻고 정리하세요.",
    "숟가락과 젓가락을 씻어서 통에 넣으세요.",
    # 사전 밖 동사·원형이 둘인 겉모양·다른 동사로 읽히는 지시형
    "반죽을 치대고 오븐에 넣으세요.",
    "옷을 옷걸이에 걸어서 정리하세요.",
    "주문을 들어서 포스에 입력하세요.",
    "바닥을 쓸고 쓰레기를 버리세요.",
    # 연결 어미 없는 '-어'형(제안만)
    "빵을 집어 봉투에 담아요.",
    # '-어서' 뒤 절에 다른 대상 — 방법으로 읽힌다
    "물을 뿌려서 먼지를 씻어내세요.",
    # 뒤 절이 한 어절뿐(대상을 넘길 근거 없음)
    "밥을 먹은 후에 양치하세요.",
    "카드를 받아서 결제하세요.",
    # 받침 없는 어간의 '-ㄴ 다음에'(연: 열다/여다?)
    "상자를 연 다음에 물건을 꺼내세요.",
    # 뒤 절이 가다/오다뿐
    "문을 열고 들어가세요.",
    # 인용
    '전화를 받고 "네, 매장입니다" 하고 말해요.',
    # 동시 동작
    "손잡이를 소독하며 닦으세요.",
]


@pytest.mark.parametrize("text", MUST_NOT_SPLIT)
def test_unsafe_patterns_stay_one_step(text):
    out = split_clause(text)
    assert not out.auto, (text, out.steps)
    assert out.steps == [text]


def test_drafts_never_carry_an_object_into_a_verb_that_does_not_take_it():
    out = split_clause("밥을 먹은 후에 양치하세요.")
    for piece in out.suggestion or []:
        assert "밥을 양치" not in piece
    out = split_clause("컵, 접시, 수저를 씻고 정리하세요.")
    assert out.suggestion is None or all("접시 수저" not in p for p in out.suggestion)


def test_condition_stays_with_its_step_in_the_draft():
    out = split_clause("출근하면 카드를 찍고 이름을 쓰세요.")
    assert out.reason == "multi_action"
    assert out.suggestion == ["출근하면 카드를 찍으세요.", "이름을 쓰세요."]


def test_bare_a_form_gets_a_draft():
    out = split_clause("빵을 집어 봉투에 담아요.")
    assert out.reason == "multi_action"
    assert out.suggestion == ["빵을 집으세요.", "봉투에 담아요."]


def test_single_action_has_no_hint():
    for text in ("바닥을 닦으세요.", "의자를 테이블 안으로 밀어 넣으세요.", "솔로 문질러 닦으세요.",
                 "창고에서 상자를 꺼내 오세요.", "비가 와서 우산을 챙기세요."):
        out = split_clause(text)
        assert out.reason is None and not out.auto, (text, out)


def test_grammar_check_rejects_broken_forms():
    an = step_split._analyzer()
    assert not step_split._grammar_ok("상자를 접고를 넣으세요.", an)
    assert not step_split._grammar_ok("상자를 접고 넣으세요.", an)       # 연결형이 남음
    assert not step_split._grammar_ok("넣으세요.", an)                  # 한 어절
    assert not step_split._grammar_ok("상자를 접으세요", an)            # 마침표 없음
    assert not step_split._grammar_ok("상자를 접은.", an)               # 종결 서술어 아님
    assert step_split._grammar_ok("상자를 접으세요.", an)
