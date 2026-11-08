"""단계 나누기 제안 — AI 하네스의 split_suggestion·split_reason을 저장해 검토 화면에 주고, 사업주가 확정하면
그 단계를 새 단계들로 바꾼다(한 단계 = 그림 하나). 근로자 응답에는 싣지 않는다."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import ai_client  # noqa: E402
import main  # noqa: E402
from conftest import auth  # noqa: E402


def _fake_decompose_with_suggestions(raw_input: str, context=None) -> dict:
    return {
        "task_title": "정리",
        "steps": [
            {"order": 1, "sentence": "바닥을 닦으세요", "action_type": "clean",
             "keywords": [{"term": "바닥", "pos": "noun"}]},
            {"order": 2, "sentence": "출근하면 카드를 찍고 이름을 쓰세요", "action_type": "other",
             "keywords": [{"term": "카드", "pos": "noun"}],
             "split_suggestion": ["출근하면 카드를 찍으세요", "이름을 쓰세요"],
             "split_reason": "multi_action"},
            {"order": 3, "sentence": "장갑을 벗지 말고 칼을 닦으세요", "action_type": "clean",
             "keywords": [{"term": "장갑", "pos": "noun"}],
             "split_suggestion": None, "split_reason": "negation"},
            {"order": 4, "sentence": "상자를 옮기세요", "action_type": "move",
             "keywords": [{"term": "상자", "pos": "noun"}],
             "split_suggestion": ["하나뿐"], "split_reason": "엉뚱한 값"},
        ],
    }


@pytest.fixture()
def task(client, employer_token, monkeypatch):
    monkeypatch.setattr(ai_client, "decompose", _fake_decompose_with_suggestions)
    r = client.post("/api/tasks", json={"raw_input": "바닥을 닦고 …"}, headers=auth(employer_token))
    assert r.status_code == 201, r.text
    return r.json()


def test_suggestions_are_stored_and_returned_to_the_employer(task):
    steps = task["steps"]
    assert steps[0]["split_reason"] is None and steps[0]["split_suggestion"] is None
    assert steps[1]["split_reason"] == "multi_action"
    assert steps[1]["split_suggestion"] == ["출근하면 카드를 찍으세요", "이름을 쓰세요"]
    assert steps[2]["split_reason"] == "negation" and steps[2]["split_suggestion"] is None
    # 모르는 사유·한 문장짜리 초안은 버린다
    assert steps[3]["split_reason"] is None and steps[3]["split_suggestion"] is None


def test_confirming_a_split_replaces_the_step_in_place(client, employer_token, task, monkeypatch):
    searched = []
    real_pick = main._pick_symbol

    def spy(terms, context=None):
        searched.append(context["sentence"])
        return real_pick(terms, context)

    monkeypatch.setattr(main, "_pick_symbol", spy)
    target = task["steps"][1]
    r = client.post(f"/api/tasks/{task['id']}/steps/{target['id']}/split",
                    json={"sentences": ["출근하면 출입 카드를 찍으세요", " 근무표에 이름을 쓰세요 "]},
                    headers=auth(employer_token))
    assert r.status_code == 200, r.text
    steps = r.json()["steps"]
    assert [s["sentence"] for s in steps] == [
        "바닥을 닦으세요", "출근하면 출입 카드를 찍으세요", "근무표에 이름을 쓰세요",
        "장갑을 벗지 말고 칼을 닦으세요", "상자를 옮기세요"]
    assert [s["order"] for s in steps] == [1, 2, 3, 4, 5]
    assert target["id"] not in {s["id"] for s in steps}
    # 새 단계마다 그림을 따로 찾는다(단계 추가와 같은 경로)
    assert searched == ["출근하면 출입 카드를 찍으세요", "근무표에 이름을 쓰세요"]
    assert steps[1]["split_reason"] is None and steps[2]["split_reason"] is None
    # 다른 단계의 제안은 그대로
    assert steps[3]["split_reason"] == "negation"


def test_split_needs_two_non_blank_sentences(client, employer_token, task):
    sid = task["steps"][1]["id"]
    url = f"/api/tasks/{task['id']}/steps/{sid}/split"
    assert client.post(url, json={"sentences": ["하나"]}, headers=auth(employer_token)).status_code == 422
    assert client.post(url, json={"sentences": ["하나", "  "]}, headers=auth(employer_token)).status_code == 422


def test_split_requires_ownership(client, employer_token, worker_token, task):
    sid = task["steps"][1]["id"]
    url = f"/api/tasks/{task['id']}/steps/{sid}/split"
    body = {"sentences": ["가", "나"]}
    assert client.post(url, json=body).status_code in (401, 403)
    assert client.post(url, json=body, headers=auth(worker_token)).status_code in (401, 403)
    assert client.post(f"/api/tasks/{task['id']}/steps/nope/split", json=body,
                       headers=auth(employer_token)).status_code == 404


def test_editing_the_sentence_or_dismissing_clears_the_hint(client, employer_token, task):
    tid = task["id"]
    s1, s2 = task["steps"][1], task["steps"][2]
    r = client.patch(f"/api/tasks/{tid}/steps/{s1['id']}", json={"sentence": "카드를 찍으세요"},
                     headers=auth(employer_token))
    assert r.status_code == 200 and r.json()["split_reason"] is None and r.json()["split_suggestion"] is None
    r = client.patch(f"/api/tasks/{tid}/steps/{s2['id']}", json={"dismiss_split": True},
                     headers=auth(employer_token))
    assert r.status_code == 200 and r.json()["split_reason"] is None
    assert r.json()["sentence"] == "장갑을 벗지 말고 칼을 닦으세요"


def test_worker_responses_do_not_carry_suggestions(client, employer_token, worker_token, task):
    tid = task["id"]
    assert client.post(f"/api/tasks/{tid}/publish", headers=auth(employer_token)).status_code == 200
    assert client.post(f"/api/tasks/{tid}/assignments", headers=auth(employer_token)).status_code == 200
    today = client.get("/api/worker/me/today", headers=auth(worker_token))
    assert today.status_code == 200, today.text
    cards = [c for c in today.json() if c["task_id"] == tid]
    assert cards
    assert all(s.get("split_reason") is None and s.get("split_suggestion") is None for s in cards[0]["steps"])
    history = client.get("/api/worker/me/history", headers=auth(worker_token)).json()
    for card in history:
        assert all(s.get("split_reason") is None for s in card["steps"])
