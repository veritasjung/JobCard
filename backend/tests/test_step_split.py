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
            {"order": 5, "sentence": "상자를 접으세요", "action_type": "move",
             "keywords": [{"term": "상자", "pos": "noun"}],
             "split_suggestion": None, "split_reason": "auto_split"},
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
    # 자동으로 나눈 단계 표시(초안 없음) — 검토 화면이 "AI가 나눈 문장"을 띄운다
    assert steps[4]["split_reason"] == "auto_split" and steps[4]["split_suggestion"] is None


def test_auto_split_mark_is_cleared_when_confirmed_or_edited(client, employer_token, task):
    tid, sid = task["id"], task["steps"][4]["id"]
    r = client.patch(f"/api/tasks/{tid}/steps/{sid}", json={"dismiss_split": True}, headers=auth(employer_token))
    assert r.status_code == 200 and r.json()["split_reason"] is None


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
        "장갑을 벗지 말고 칼을 닦으세요", "상자를 옮기세요", "상자를 접으세요"]
    assert [s["order"] for s in steps] == [1, 2, 3, 4, 5, 6]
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


def test_split_flow_end_to_end(client, employer_token, worker_token, monkeypatch):
    """여러 동작 단계가 있는 직무 → 사업주가 나누기 확정 → 순서·그림·음성 → 게시 → 근로자 화면.

    실제 백엔드 경로(직무 생성·나누기·게시·배정·근로자 오늘 카드)를 그대로 지난다. AI 하네스·TTS만 가짜다.
    """
    import hashlib

    import tts as tts_mod

    monkeypatch.setattr(ai_client, "decompose", _fake_decompose_with_suggestions)

    def picture(keywords, context=None):
        return {"symbols": [{"keyword": keywords[0] if keywords else "", "source": "LOCAL_AAC",
                             "needs_fallback": False,
                             "image_url": f"/api/aac/images/x/{hashlib.md5(context['sentence'].encode()).hexdigest()}.webp"}]}

    def fake_tts(text, scope):
        key = hashlib.md5(f"{scope}|{text}".encode("utf-8")).hexdigest() + ".mp3"
        (tts_mod.get_tts_cache_dir() / key).write_bytes(text.encode("utf-8"))
        return key

    monkeypatch.setattr(ai_client, "map_symbols", picture)
    monkeypatch.setattr(main, "synthesize_tts", fake_tts)
    created = client.post("/api/tasks", json={"raw_input": "바닥을 닦고 …"}, headers=auth(employer_token))
    assert created.status_code == 201, created.text
    task = created.json()
    target = task["steps"][1]
    r = client.post(f"/api/tasks/{task['id']}/steps/{target['id']}/split",
                    json={"sentences": ["출근하면 출입 카드를 찍으세요", "근무표에 이름을 쓰세요"]},
                    headers=auth(employer_token))
    assert r.status_code == 200, r.text
    steps = r.json()["steps"]
    assert [s["order"] for s in steps] == list(range(1, len(steps) + 1))
    new = steps[1:3]
    assert [s["sentence"] for s in new] == ["출근하면 출입 카드를 찍으세요", "근무표에 이름을 쓰세요"]
    # 새 단계마다 그림과 음성이 따로 붙는다(한 단계 = 그림 하나)
    assert all(s["symbol_url"] and s["tts_audio_url"] for s in new)
    assert new[0]["symbol_url"] != new[1]["symbol_url"]
    for s in new:
        audio_path = s["tts_audio_url"].split("://", 1)[1].split("/", 1)[1]
        assert client.get("/" + audio_path).content.decode("utf-8") == s["sentence"]

    assert client.post(f"/api/tasks/{task['id']}/publish", headers=auth(employer_token)).status_code == 200
    assert client.post(f"/api/tasks/{task['id']}/assignments", headers=auth(employer_token)).status_code == 200
    today = client.get("/api/worker/me/today", headers=auth(worker_token)).json()
    card = next(c for c in today if c["task_id"] == task["id"])
    assert [s["sentence"] for s in card["steps"]] == [s["sentence"] for s in steps]
    assert all(s.get("split_reason") is None and s.get("split_suggestion") is None for s in card["steps"])


# ---- 5차: 대상이 빠진 초안 칸, AI가 나눈 단계의 원문과 되돌리기, 나눈 단계의 동작 종류 ---------------------

def _fake_decompose_auto(raw_input: str, context=None) -> dict:
    source = "상자를 접어서 분리수거함에 넣으세요"
    return {
        "task_title": "정리",
        "steps": [
            {"order": 1, "sentence": "바닥을 닦으세요", "action_type": "clean",
             "keywords": [{"term": "바닥", "pos": "noun"}]},
            {"order": 2, "sentence": "상자를 접으세요", "action_type": "move",
             "keywords": [{"term": "상자", "pos": "noun"}],
             "split_reason": "auto_split", "split_source": source},
            {"order": 3, "sentence": "상자를 분리수거함에 넣으세요", "action_type": "move",
             "keywords": [{"term": "상자", "pos": "noun"}],
             "split_reason": "auto_split", "split_source": source},
            {"order": 4, "sentence": "영수증을 뽑아서 손님께 드리세요", "action_type": "other",
             "keywords": [{"term": "영수증", "pos": "noun"}],
             "split_suggestion": ["영수증을 뽑으세요", "손님께 드리세요"], "split_gaps": [1, 7],
             "split_reason": "multi_action"},
        ],
    }


@pytest.fixture()
def auto_task(client, employer_token, monkeypatch):
    monkeypatch.setattr(ai_client, "decompose", _fake_decompose_auto)
    r = client.post("/api/tasks", json={"raw_input": "바닥을 닦으세요. 상자를 접어서 …"},
                    headers=auth(employer_token))
    assert r.status_code == 201, r.text
    return r.json()


def test_gaps_and_source_reach_the_employer(auto_task):
    steps = auto_task["steps"]
    assert steps[1]["split_source"] == steps[2]["split_source"] == "상자를 접어서 분리수거함에 넣으세요"
    assert steps[1]["split_suggestion"] is None
    assert steps[3]["split_gaps"] is None  # 범위 밖 번호(7)가 섞인 목록은 통째로 버린다
    assert steps[0]["split_source"] is None


def test_valid_gaps_are_returned():
    assert main._split_meta('{"drafts": ["가요", "나요"], "gaps": [1]}') == {"drafts": ["가요", "나요"], "gaps": [1]}
    # 0006 첫 모양(초안 배열)도 읽는다
    assert main._split_meta('["가요", "나요"]') == {"drafts": ["가요", "나요"]}
    assert main._split_meta("깨진") == {}


def test_unsplit_restores_the_original_sentence_as_one_step(client, employer_token, auto_task):
    tid, sid = auto_task["id"], auto_task["steps"][2]["id"]
    # 한 단계를 확인해도(표시만 지움) 원문은 남아 되돌릴 수 있다
    r = client.patch(f"/api/tasks/{tid}/steps/{auto_task['steps'][1]['id']}", json={"dismiss_split": True},
                     headers=auth(employer_token))
    assert r.status_code == 200 and r.json()["split_reason"] is None
    r = client.post(f"/api/tasks/{tid}/steps/{sid}/unsplit", headers=auth(employer_token))
    assert r.status_code == 200, r.text
    steps = r.json()["steps"]
    assert [s["sentence"] for s in steps] == ["바닥을 닦으세요", "상자를 접어서 분리수거함에 넣으세요",
                                             "영수증을 뽑아서 손님께 드리세요"]
    assert [s["order"] for s in steps] == [1, 2, 3]
    # 나눴던 문장은 나누기 제안 초안으로 남는다 — 고쳐서 다시 나눌 수 있게
    assert steps[1]["split_reason"] == "multi_action"
    assert steps[1]["split_suggestion"] == ["상자를 접으세요", "상자를 분리수거함에 넣으세요"]
    assert steps[1]["split_source"] is None


def test_unsplit_needs_an_ai_split_step_with_its_sibling(client, employer_token, auto_task):
    tid = auto_task["id"]
    url = f"/api/tasks/{tid}/steps/{auto_task['steps'][0]['id']}/unsplit"
    assert client.post(url, headers=auth(employer_token)).status_code == 400
    assert client.delete(f"/api/tasks/{tid}/steps/{auto_task['steps'][1]['id']}",
                         headers=auth(employer_token)).status_code == 200
    url = f"/api/tasks/{tid}/steps/{auto_task['steps'][2]['id']}/unsplit"
    assert client.post(url, headers=auth(employer_token)).status_code == 409


def test_split_steps_do_not_inherit_the_action_type(client, employer_token, task):
    """나눈 문장마다 동작이 다르다 — 원래 단계의 동작 종류를 물려주면 그림 검색이 맞는 그림을 깎는다."""
    target = task["steps"][2]   # action_type clean
    r = client.post(f"/api/tasks/{task['id']}/steps/{target['id']}/split",
                    json={"sentences": ["장갑을 끼세요", "칼을 닦으세요"]}, headers=auth(employer_token))
    assert r.status_code == 200, r.text
    assert [s["action_type"] for s in r.json()["steps"][2:4]] == ["other", "other"]


def test_worker_responses_do_not_carry_split_source(client, employer_token, worker_token, auto_task):
    tid = auto_task["id"]
    assert client.post(f"/api/tasks/{tid}/publish", headers=auth(employer_token)).status_code == 200
    assert client.post(f"/api/tasks/{tid}/assignments", headers=auth(employer_token)).status_code == 200
    card = next(c for c in client.get("/api/worker/me/today", headers=auth(worker_token)).json()
                if c["task_id"] == tid)
    assert all(s.get("split_source") is None and s.get("split_gaps") is None for s in card["steps"])
