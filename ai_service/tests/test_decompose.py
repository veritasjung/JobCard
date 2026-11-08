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


# ---- 단계 나누기(step_split) 연결 — 자동 분할과 나누기 제안 -----------------------------------

def _steps(raw: str):
    return decompose(raw, {}).steps


def test_safe_two_action_sentence_becomes_two_steps_with_one_picture_each():
    steps = _steps("상자를 접어서 분리수거함에 넣으세요.")
    assert [s.sentence for s in steps] == ["상자를 접으세요", "상자를 분리수거함에 넣으세요"]
    assert [s.order for s in steps] == [1, 2]
    # 기계가 고쳐 쓴 문장이라 검토 화면이 확인 표시를 띄우게 한다(초안은 없다)
    assert all(s.split_suggestion is None and s.split_reason == "auto_split" for s in steps)


def test_customer_action_gets_hint_without_draft():
    steps = _steps("손님이 카드를 주고 나서 영수증을 드리세요.")
    assert len(steps) == 1
    assert steps[0].split_reason == "multi_action" and steps[0].split_suggestion is None


def test_mishap_clause_is_one_step_without_hint():
    steps = _steps("음료를 쏟아서 휴지로 닦으세요.")
    assert [s.sentence for s in steps] == ["음료를 쏟아서 휴지로 닦으세요"]
    assert steps[0].split_reason is None and steps[0].split_suggestion is None


def test_unsafe_two_action_sentence_stays_one_step_with_suggestion():
    steps = _steps("출근하면 카드를 찍고 이름을 쓰세요.")
    assert len(steps) == 1
    assert steps[0].sentence == "출근하면 카드를 찍고 이름을 쓰세요"
    assert steps[0].split_reason == "multi_action"
    assert steps[0].split_suggestion == ["출근하면 카드를 찍으세요", "이름을 쓰세요"]


def test_negation_sentence_gets_hint_without_draft():
    steps = _steps("장갑을 벗지 말고 칼을 닦으세요.")
    assert [s.sentence for s in steps] == ["장갑을 벗지 말고 칼을 닦으세요"]
    assert steps[0].split_reason == "negation" and steps[0].split_suggestion is None


def test_one_action_step_has_no_suggestion():
    steps = _steps("바닥을 닦으세요. 의자를 테이블 안으로 밀어 넣으세요.")
    assert len(steps) == 2
    assert all(s.split_reason is None and s.split_suggestion is None for s in steps)


def test_llm_steps_get_suggestions_but_are_not_split():
    from decompose import _build_from_llm
    result = _build_from_llm({"task_title": "t", "steps": [
        {"sentence": "손을 씻고 장갑을 끼세요.", "action_type": "wear"},
        {"sentence": "바닥을 닦으세요.", "action_type": "clean"},
    ]})
    assert len(result.steps) == 2
    assert result.steps[0].split_reason == "multi_action"
    assert result.steps[0].split_suggestion == ["손을 씻으세요", "장갑을 끼세요"]
    assert result.steps[1].split_reason is None


def test_split_siblings_finds_the_group_of_a_split_step():
    from decompose import split_siblings
    raw = "바닥을 닦으세요. 상자를 접어서 분리수거함에 넣으세요."
    assert split_siblings(raw, "상자를 접으세요") == ["상자를 접으세요.", "상자를 분리수거함에 넣으세요."]
    assert split_siblings(raw, "바닥을 닦으세요.") is None
    # 제안 초안도 분할기가 만든 문장이다 — 사업주가 그대로 확정하면 같은 채택 기준을 받는다.
    raw2 = "출근하면 카드를 찍고 이름을 쓰세요."
    assert split_siblings(raw2, "이름을 쓰세요.") == ["출근하면 카드를 찍으세요.", "이름을 쓰세요."]


def test_auto_split_steps_carry_the_original_sentence():
    steps = _steps("상자를 접어서 분리수거함에 넣으세요.")
    assert all(s.split_source == "상자를 접어서 분리수거함에 넣으세요" for s in steps)


def test_draft_without_object_is_marked_for_the_employer():
    steps = _steps("영수증을 뽑아서 손님께 드리세요.")
    assert len(steps) == 1
    assert steps[0].split_suggestion == ["영수증을 뽑으세요", "손님께 드리세요"]
    assert steps[0].split_gaps == [1]


def test_question_is_not_split_into_orders():
    steps = _steps("상자를 접어서 창고에 넣을까요?")
    assert len(steps) == 1 and steps[0].split_suggestion is None
