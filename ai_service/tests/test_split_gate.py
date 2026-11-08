"""나뉜 단계의 채택 기준(local_aac._split_step_gate) — 점수 하한·동사 일치·형제 단계 중복.

규칙 분해기(step_split)가 한 문장을 나눈 단계(자동 분할·제안 초안)에만 걸린다. 판정(_decide_step)은 가짜로 바꿔 데이터와
상관없이 규칙만 본다. 마지막 테스트는 실제 데이터로 '나뉘지 않은 문장은 예전과 같다'를 확인한다.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import local_aac  # noqa: E402
import symbols  # noqa: E402

RAW = "빈 상자는 접어서 분리수거함에 넣으세요."
STEP1, STEP2 = "빈 상자는 접으세요.", "빈 상자를 분리수거함에 넣으세요."


def _decision(asset_id, score, margin=0.2):
    match = {"asset_id": asset_id, "group_id": asset_id, "job": "cafe", "asset_type": "action",
             "label": asset_id, "image_url": f"/x/{asset_id}.png", "score": score}
    return {"match": match, "reason": "accepted", "candidates": [match], "margin": margin,
            "embedding": False}


@pytest.fixture
def fake(monkeypatch):
    """문장별 판정을 정해 두고, 그림 동사 일치 여부도 정해 둔다."""
    table: dict[str, dict] = {}
    agree: dict[str, bool] = {}
    monkeypatch.setattr(local_aac, "_decide_step", lambda kw, ctx, limit=5: table[ctx["sentence"]])
    monkeypatch.setattr(local_aac, "_verb_agrees", lambda sentence, asset: agree.get(sentence, True))
    monkeypatch.setattr(local_aac, "_assets_by_id", lambda: {})
    monkeypatch.setattr(local_aac, "_same_picture", lambda a, b: False)
    for k in ("AAC_SPLIT_MATCH_THRESHOLD", "AAC_SPLIT_VERB_FREE_SCORE", "AAC_SPLIT_SIBLING_CHECK", "AAC_SPLIT_GATE"):
        monkeypatch.delenv(k, raising=False)
    return table, agree


def _run(sentence, raw=RAW):
    return local_aac.search_for_step_detailed([], {"sentence": sentence, "raw_input": raw})


def test_raw_input_is_split_into_the_two_steps():
    import decompose
    assert decompose.split_siblings(RAW, STEP1) == [STEP1, STEP2]
    assert decompose.split_siblings(RAW, "상자를 분리수거함에 넣어 주세요.") is None  # 사업주가 고친 문장
    assert decompose.split_siblings(RAW, RAW) is None


def test_split_step_needs_higher_score(fake):
    table, _ = fake
    table[STEP1], table[STEP2] = _decision("A", 0.22), _decision("B", 0.5)
    assert _run(STEP1)["reason"] == "low_score"      # 0.22 < 0.23
    assert _run(STEP2)["reason"] == "accepted"
    # 나뉘지 않은 문장(원문이 없거나 묶음이 아님)은 예전 기준(0.215) 그대로다.
    assert _run(STEP1, raw="")["reason"] == "accepted"


def test_split_step_picture_must_show_the_step_verb(fake):
    table, agree = fake
    table[STEP1], table[STEP2] = _decision("A", 0.35), _decision("B", 0.45)
    agree[STEP1] = agree[STEP2] = False
    assert _run(STEP1)["reason"] == "verb_mismatch"
    assert _run(STEP2)["reason"] == "verb_mismatch"  # 기본값은 점수가 높아도 예외 없음


def test_verb_free_score_can_be_set_for_evaluation(fake, monkeypatch):
    table, agree = fake
    table[STEP1], table[STEP2] = _decision("A", 0.35), _decision("B", 0.45)
    agree[STEP1] = agree[STEP2] = False
    monkeypatch.setenv("AAC_SPLIT_VERB_FREE_SCORE", "0.40")
    assert _run(STEP1)["reason"] == "verb_mismatch"  # 0.40 미만
    assert _run(STEP2)["reason"] == "accepted"       # 0.40 이상이면 둔다


def test_same_picture_on_two_steps_is_handed_off_on_both(fake):
    """5차: 두 단계가 같은 그림을 고르면 대개 두 동작을 함께 그린 그림이다 — 점수가 높은 쪽에도 남기지 않는다."""
    table, _ = fake
    table[STEP1], table[STEP2] = _decision("A", 0.45), _decision("A", 0.40)
    stronger, weaker = _run(STEP1), _run(STEP2)
    assert stronger["reason"] == "sibling_picture" and stronger["match"] is None
    assert weaker["reason"] == "sibling_picture" and weaker["match"] is None
    assert weaker["candidates"]  # 후보는 그대로 넘겨 사람이 고른다


def test_same_picture_with_equal_score_is_handed_off_on_both_steps(fake):
    table, _ = fake
    table[STEP1], table[STEP2] = _decision("A", 0.40), _decision("A", 0.40)
    assert _run(STEP1)["reason"] == "sibling_picture"
    assert _run(STEP2)["reason"] == "sibling_picture"


def test_sibling_that_fails_its_own_gate_does_not_take_the_picture(fake):
    table, _ = fake
    table[STEP1], table[STEP2] = _decision("A", 0.32), _decision("A", 0.22)
    assert _run(STEP1)["reason"] == "accepted"


def test_split_reasons_reach_api_as_candidate_choice(fake):
    table, _ = fake
    table[STEP1], table[STEP2] = _decision("A", 0.45), _decision("A", 0.40)
    sym = symbols.map_symbols([], {"sentence": STEP2, "raw_input": RAW}).symbols[0]
    assert sym.needs_fallback is True and sym.reason == "low_margin"
    assert [c.asset_id for c in sym.candidates] == ["A"]


def test_unsplit_sentence_is_unchanged_by_raw_input():
    """실제 데이터: 나뉘지 않는 문장은 원문을 맥락에 넣어도 판정이 같다."""
    sentence = "탬퍼로 원두를 눌러주세요."
    plain = local_aac.search_for_step_detailed([], {"sentence": sentence, "job": "cafe"})
    with_raw = local_aac.search_for_step_detailed([], {"sentence": sentence, "job": "cafe",
                                                         "raw_input": sentence})
    assert plain["reason"] == with_raw["reason"]
    assert (plain["match"] or {}).get("asset_id") == (with_raw["match"] or {}).get("asset_id")


def test_gate_can_be_switched_off_for_evaluation(fake, monkeypatch):
    table, _ = fake
    table[STEP1], table[STEP2] = _decision("A", 0.25), _decision("B", 0.5)
    monkeypatch.setenv("AAC_SPLIT_GATE", "off")
    assert _run(STEP1)["reason"] == "accepted"
