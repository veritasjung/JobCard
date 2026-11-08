"""AI 분해기 단위 테스트 — 특히 쉼표 분할 회귀를 막는다."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from decompose import decompose  # noqa: E402


def _sentences(raw: str) -> list[str]:
    return [s.sentence for s in decompose(raw, {}).steps]


def test_sample_task_splits_into_four_clean_steps():
    raw = ("택배 상자를 크기별로 분류하고, 큰 상자는 A구역으로 옮겨주세요. "
           "그리고 5개씩 쌓아주세요. 마지막에 수량을 확인하세요.")
    steps = _sentences(raw)
    assert len(steps) == 4, steps
    assert "분류" in steps[0]
    assert "옮겨" in steps[1] or "옮기" in steps[1]
    assert "쌓" in steps[2]
    assert "확인" in steps[3]
    # '그리고'가 단계 문장 안에 남으면 안 된다.
    assert all("그리고" not in s for s in steps)


def test_list_commas_are_not_split():
    # 나열형 쉼표는 한 단계로 유지되어야 한다(기존 버그: 3조각으로 깨짐).
    steps = _sentences("사과, 배, 귤을 담으세요.")
    assert len(steps) == 1, steps
    assert "사과" in steps[0] and "배" in steps[0] and "귤" in steps[0]


def test_sequential_hago_comma_splits():
    steps = _sentences("재료를 씻고, 그릇에 담으세요.")
    # "씻고," 는 순차 연결어미+쉼표 → 분할
    assert len(steps) == 2, steps


def test_order_is_sequential_and_starts_at_one():
    result = decompose("문을 열고, 불을 켜세요. 그리고 청소를 하세요.", {})
    orders = [s.order for s in result.steps]
    assert orders == list(range(1, len(orders) + 1))


def test_action_type_detected():
    result = decompose("상자를 옮겨주세요.", {})
    assert result.steps[0].action_type == "move"


def test_single_sentence_no_connective():
    steps = _sentences("바닥을 깨끗하게 닦으세요")
    assert len(steps) == 1, steps


def test_adjective_go_is_not_split():
    # 형용사 연결 '~하고,'는 나열로 보고 한 단계로 유지(과분할 회귀 방지).
    steps = _sentences("작업대를 깨끗하고, 안전하게 정리하세요.")
    assert len(steps) == 1, steps


def test_verb_go_still_splits_after_adjective_fix():
    # 동작 동사 '~하고,'는 여전히 분할되어야 한다.
    steps = _sentences("상자를 분류하고, 선반에 올리세요.")
    assert len(steps) == 2, steps


def test_mixed_adjective_and_verb():
    steps = _sentences("그릇을 깨끗하고, 빠르게 씻고, 선반에 두세요.")
    # '깨끗하고,'(형용사)는 유지, '씻고,'(동사)는 분할 → 2단계
    assert len(steps) == 2, steps
    assert "씻" in steps[0]
    assert "선반" in steps[1]


def test_llm_job_keeps_all_registered_jobs():
    """LLM이 고른 직무가 나중에 추가된 직무(식당·진열·택배·주유)여도 버리지 않는다.

    직무 목록이 초기 5개에 머물러 있어 LLM이 'gas'라고 답해도 'unknown'으로 바뀌었다.
    """
    from decompose import _build_from_llm

    for job in ("serving", "display", "delivery", "gas"):
        raw = {"task_title": "t", "job": job,
               "steps": [{"sentence": "차 문을 닫으세요.", "symbol_query": ["문 닫기"],
                          "action_type": "operate"}]}
        assert _build_from_llm(raw).job == job


def test_fallback_job_inference_matches_matcher():
    """규칙 폴백의 직무 추론도 매칭과 같은 사전을 쓴다(세차장 → 주유, 매장 진열 → 진열)."""
    assert decompose("차에 물을 뿌리세요.", {"business_type": "주유소 세차장"}).job == "gas"
    assert decompose("상품을 앞으로 당기세요.", {"business_type": "매장 진열"}).job == "display"
    assert decompose("빈 그릇을 치우세요.", {"business_type": "식당"}).job == "serving"


def test_fallback_job_inference_uses_business_type_names():
    """업종명 별칭(taxonomy.JOB_ALIASES)은 매칭뿐 아니라 분해기의 직무 추론도 바꾼다.

    원문(raw_input)도 함께 보므로, 장소 이름(호텔·빌딩·오피스)은 별칭에 두지 않는다 — 그 안의
    카페·식당 일까지 청소로 잡게 된다.
    """
    assert decompose("침대 시트를 바꾸세요.", {"business_type": "호텔 객실 정비"}).job == "cleaning"
    assert decompose("불판을 갈아 주세요.", {"business_type": "고깃집"}).job == "serving"
    assert decompose("옷을 개어 걸어 두세요.", {"business_type": "옷가게"}).job == "display"
    assert decompose("컵을 씻으세요.", {"business_type": "빌딩 1층 카페"}).job == "cafe"
    assert decompose("빌딩 1층 카페에서 컵을 씻으세요.", {}).job == "cafe"
    assert decompose("호텔 레스토랑에서 접시를 치우세요.", {}).job != "cleaning"


# ---- 절 단위 분할(2026-11-08) ------------------------------------------------------
# 쉼표 없이 두 동작을 잇는 지시문을 단계로 나누고, 한 동작인 꼴(보조 용언·연속 동사·방법 동사)은
# 그대로 둔다. 문장은 일반 문법 현상별로 하나씩 고른 것이다(평가 정답셋 문장이 아니다).
import pytest  # noqa: E402

from decompose import _split_steps  # noqa: E402


@pytest.mark.parametrize("raw, expected", [
    # -어서: 앞 절 대상이 없는 뒤 절에는 앞 대상을 가져오고, 조사 없는 대상엔 '을/를'을 붙인다.
    ("박스 접어서 바닥에 테이프 붙여 주세요", ["박스를 접으세요", "바닥에 테이프를 붙여 주세요"]),
    ("포터필터 빼서 물에 헹궈 주세요", ["포터필터를 빼세요", "포터필터를 물에 헹궈 주세요"]),
    # -고: 뒤 절에 제 대상이 있으면 가져오지 않는다.
    ("문을 열고 불을 켜세요", ["문을 여세요", "불을 켜세요"]),
    # '-어'형 뒤에 다른 말(장소)이 끼면 두 동작.
    ("수건을 개서 선반에 올려요", ["수건을 개세요", "수건을 선반에 올려요"]),
    # 세 동작
    ("매트를 꺼내서 털고 다시 깔아 주세요", ["매트를 꺼내세요", "매트를 터세요", "매트를 다시 깔아 주세요"]),
    # -고 나서 / -(으)ㄴ 다음에 — 때 명사는 버린다.
    ("손을 씻고 나서 장갑을 끼세요", ["손을 씻으세요", "장갑을 끼세요"]),
    ("빵을 다 구운 다음에 진열대에 올려요", ["빵을 다 구우세요", "빵을 진열대에 올려요"]),
    # 조건절은 그 절이 다스리는 단계에 남는다.
    ("전화가 울리면 받고 반장님을 불러 주세요", ["전화가 울리면 받으세요", "반장님을 불러 주세요"]),
    # 착용한 것은 다음 동작의 대상이 아니다.
    ("칼을 쓸 땐 장갑을 끼고 천천히 자르세요", ["칼을 쓸 땐 장갑을 끼세요", "천천히 자르세요"]),
    # 인용 '하고'는 경계가 아니고, 따옴표는 그대로 남는다.
    ('전화를 받고 "네, 카페입니다" 하고 말해요', ["전화를 받으세요", '"네, 카페입니다" 하고 말해요']),
])
def test_clause_split(raw, expected):
    assert _split_steps(raw) == expected


@pytest.mark.parametrize("raw", [
    # 보조 용언 — 한 동작
    "상자를 빼 놓으세요",
    "창고에서 컵을 꺼내 오세요",
    "공구를 가져다 두세요",
    "테이블을 닦아 주세요",
    "우유를 냉장고에 넣어 두세요",
    "이 버튼을 한번 해 보세요",
    # 방법·수단 동사 — 뒤 동작의 방식일 뿐 따로 그림이 없다
    "부품을 홈에 맞춰서 똑바로 꽂아요",
    "뚜껑을 손으로 눌러서 고정해요",
    "주문서를 보고 컵을 꺼내요",
    # 연속 동사(띄어진 '-어'형이 바로 다음 동사에 붙음)
    "변기를 솔로 문질러 닦으세요",
    # 동시 동작(-며)·조건절·금지
    "문손잡이를 소독하며 닦으세요",
    "손님이 오면 인사하세요",
    "빨간 상자는 만지지 말고 선생님을 부르세요",
    # '-고 가다'(밀고 가다)·'-고 간'(두고 간 옷)은 한 덩어리
    "카트를 포장대로 밀고 가세요",
    "피팅룸에 두고 간 옷을 가져오세요",
])
def test_single_action_is_not_split(raw):
    assert _split_steps(raw) == [raw]


def test_split_steps_are_standalone_polite_instructions():
    steps = [s.sentence for s in decompose("떨어진 컵을 주워서 싱크대에 넣으세요.", {}).steps]
    assert steps == ["떨어진 컵을 주우세요", "컵을 싱크대에 넣으세요"]
    assert all(s.endswith("세요") for s in steps)


def test_manner_rule_can_be_turned_off_for_measurement():
    assert _split_steps("뚜껑을 손으로 눌러서 고정해요") == ["뚜껑을 손으로 눌러서 고정해요"]
    assert len(_split_steps("뚜껑을 손으로 눌러서 고정해요", manner=False)) == 2


def test_clause_split_falls_back_without_verb_dictionary(monkeypatch):
    """그림 데이터(동사 사전)를 못 읽어도 분해는 예전 규칙으로 돈다."""
    import decompose as mod

    monkeypatch.setattr(mod, "_clause_analyzer", lambda: None)
    assert mod._split_steps("박스 접어서 바닥에 테이프 붙여 주세요") == ["박스 접어서 바닥에 테이프 붙여 주세요"]
    assert mod._split_steps("재료를 씻고, 그릇에 담으세요") == ["재료를 씻고", "그릇에 담으세요"]


# ---- 절 분할 2차(검증 반영) ----------------------------------------------------------
# 일반 문장에서 문법이 깨지거나 뜻이 바뀌던 꼴. 문장은 현상별로 새로 쓴 것이다(정답셋 문장이 아니다).
@pytest.mark.parametrize("raw, expected", [
    # 사전 밖 동사 + 보조 용언("포개 두다"·"엎어 놓다")은 명사가 아니다 — '를'을 붙이지 않는다.
    ("컵을 닦아서 포개 두세요", ["컵을 닦으세요", "컵을 포개 두세요"]),
    ("접시를 씻어서 엎어 놓으세요", ["접시를 씻으세요", "접시를 엎어 놓으세요"]),
    ("컵을 헹군 뒤에 건조대에 엎어 두세요", ["컵을 헹구세요", "컵을 건조대에 엎어 두세요"]),
    # '-도' 대상은 그 단계 제 대상이다 — 앞 대상을 붙이지 않는다.
    ("접시를 치우고 테이블도 닦아 주세요", ["접시를 치우세요", "테이블도 닦아 주세요"]),
    ("의자를 내리고 창문도 여세요", ["의자를 내리세요", "창문도 여세요"]),
    # 대상을 받지 않는 동사(양치하다)에는 대상을 가져오지 않는다.
    ("밥을 먹은 후에 양치하세요", ["밥을 먹으세요", "양치하세요"]),
    # 붙이기 동사: 다음 동작의 대상은 붙인 자리의 물건이다.
    ("상자에 스티커를 붙이고 쌓아 두세요", ["상자에 스티커를 붙이세요", "상자를 쌓아 두세요"]),
    ("스티커를 상자 위에 붙이고 쌓아 두세요", ["스티커를 상자 위에 붙이세요", "상자를 쌓아 두세요"]),
    # 도구(걸레)에 묻혀 닦을 때 닦는 것은 도구가 아니다 — 모르면 대상을 비운다.
    ("걸레에 물을 묻혀서 닦아요", ["걸레에 물을 묻히세요", "닦아요"]),
    # 받은 카드는 결제·계산의 대상이 아니고, 확인한 것은 다음 동작의 대상이라는 보장이 없다.
    ("카드를 받아서 계산해요", ["카드를 받으세요", "계산해요"]),
    ("가격표를 확인하고 진열해요", ["가격표를 확인하세요", "진열해요"]),
    # 넣기 동사: 다음 대상은 그릇이고, 그릇이 없으면 넣은 재료를 넘기지 않는다.
    ("옷을 세탁기에 넣고 돌리세요", ["옷을 세탁기에 넣으세요", "세탁기를 돌리세요"]),
    ("설탕을 넣고 저어 주세요", ["설탕을 넣으세요", "저어 주세요"]),
    # 들어서: 들을 대상(주문)이면 듣다다.
    ("주문을 들어서 입력하세요", ["주문을 들으세요", "주문을 입력하세요"]),
    # 걸어서: 대상(옷)이 있으면 걸다다.
    ("옷을 옷걸이에 걸어서 진열해요", ["옷을 옷걸이에 거세요", "옷을 진열해요"]),
    # 사전에 없던 일상 동사(끓이다·젓다·시키다)
    ("물을 끓여서 컵에 부으세요", ["물을 끓이세요", "물을 컵에 부으세요"]),
    ("창문을 열고 환기를 시키세요", ["창문을 여세요", "환기를 시키세요"]),
    # 그림 라벨의 명사('종이')는 '-이'로 끝나도 대상 명사다.
    ("종이 접어서 상자에 넣어요", ["종이를 접으세요", "종이를 상자에 넣어요"]),
    # 조건절 안의 주어(전화가)는 사건 절로 보지 않는다.
    ("전화가 울리면 받고 반장님을 불러 주세요", ["전화가 울리면 받으세요", "반장님을 불러 주세요"]),
])
def test_clause_split_grammar(raw, expected):
    assert _split_steps(raw) == expected


@pytest.mark.parametrize("raw", [
    # 걷기는 이동의 방법이다(걸다로 읽어 "거세요"로 만들지 않는다).
    "계단으로 걸어서 올라가요",
    "천천히 걸어서 매장에 가요",
    # 일어난 일(주어 -이/-가, 대상 없음)은 지시가 아니다 — 다음 단계의 조건처럼 남긴다.
    "비가 와서 우산을 챙기세요",
    "손님이 오시고 나서 주문을 받으세요",
    "벨이 울려서 문을 여세요",
    "빵이 다 구워진 다음에 진열대에 올리세요",
    "기계가 멈춰서 반장님을 부르세요",
    "일이 끝나고 옷을 갈아입으세요",
    "손님이 나가고 테이블을 닦으세요",
    # 대상 없는 '-ㄴ 다음에'는 때 절이다("다 쓰세요"로 뜻이 바뀌지 않게).
    "다 쓴 다음에 제자리에 두세요",
    # 도구(-로)로 붙이는 것은 고정하는 방법이다.
    "테이프로 붙여서 고정하세요",
])
def test_event_walk_and_time_clauses_are_not_split(raw):
    assert _split_steps(raw) == [raw]


def test_clause_siblings_finds_steps_from_the_same_sentence():
    from decompose import clause_siblings

    raw = "포터필터 빼서 물에 헹궈 주세요. 바닥을 쓸어요."
    group = ["포터필터를 빼세요", "포터필터를 물에 헹궈 주세요"]
    assert clause_siblings(raw, "포터필터를 빼세요") == group
    assert clause_siblings(raw, "포터필터를 물에 헹궈 주세요.") == group  # 규칙 분해가 붙이는 마침표
    # 나뉘지 않은 문장, 사업주가 고친 문장, 원문이 없는 경우는 묶음이 아니다.
    assert clause_siblings(raw, "바닥을 쓸어요") is None
    assert clause_siblings(raw, "포터필터를 깨끗이 헹궈 주세요") is None
    assert clause_siblings("", "포터필터를 빼세요") is None
