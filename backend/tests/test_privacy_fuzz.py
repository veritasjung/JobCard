"""실명 가리기 회귀·퍼즈 테스트 (Phase 0.2 4차 검증 보완).

독립 퍼즈 검증(15570b6 기준)에서 실명이 AI 하네스로 나간 사례를 그대로 옮겼다:
- 2음절 이름이 허용 목록에 없는 꼴로 쓰인 경우("민지언니가", "팀장민지가", "민지같은" …)
- 띄어쓰기·유니코드 변형(공백 유무, NBSP, 줄바꿈, NFD, zero-width, soft hyphen, 전각, 대소문자)
- 성을 뺀 이름("김민지" → "민지야")
- 단계 추가·그림 후보의 검색어를 낱말 단위로 가려 띄어 쓴 이름 조각이 나간 경우
- 이름 변경·근로자 삭제 뒤 저장된 직무 글의 옛 실명
- 사업주가 쓴 "근로자 A"와 별칭 충돌, "홍길동B조"처럼 별칭 뒤에 라틴 문자가 붙는 경계
- AAC 검색의 job 칸, 한 글자 이름
그리고 이 모든 것의 마지막 방어선인 ai_gateway 게이트(실명이 남으면 ai_client를 부르지 않는다)를 확인한다.

판정 기준은 게이트와 같은 정규화(textnorm.fold: NFKC·casefold·공백 제거)다. 눈으로 같은 이름이면 같은 이름이다.
"""
import json
import logging
import random
import re
import unicodedata
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

import ai_client
import ai_gateway
from conftest import auth
from database import SessionLocal
import media
from models import MediaFile, Step, Task, Worker, WorkerNameHistory
from privacy import Pseudonymizer, given_name_key, name_key
from test_privacy import (  # noqa: F401 - capture는 fixture로 쓴다
    _create_worker,
    _db_files_bytes,
    _grant,
    _new_employer,
    _publish_assign_log,
    capture,
)
from textnorm import fold

# --- 공통 -------------------------------------------------------------------------

# 퍼즈 검증에 쓴 이름 + 회귀 사례 이름(19종 이상). 한 글자 이름은 따로 본다.
NAMES = ["민지", "서연", "지훈", "김민", "박건", "김민지", "남궁민", "남궁민지", "황보현우", "John", "Mia",
         "Kim 민지", "John Smith", "김 민지", "하나", "보람", "Kim민지", "이수", "이순신", "정하늘", "최영희"]

PARTICLES = [
    "", "가", "이", "은", "는", "을", "를", "의", "에게", "한테", "께", "께서", "도", "만", "요", "랑", "하고", "와", "과",
    "처럼", "같이", "보다", "부터", "까지", "마다", "이나", "라도", "든지", "야", "아", "씨", "님", "선생님", "쌤", "들", "네",
    "예요", "이에요", "였어요", "이었다", "이고", "인데", "이니까", "이라서", "라서", "면", "이면", "한텐", "에겐", "께선",
    "로부터", "에게로", "보곤", "하곤", "같은", "같다", "같아", "만의", "였음", "이었음", "일까", "이냐", "냐", "래서",
    "랬어", "라더라", "인걸", "인듯", "인 듯", "구나", "이구나", "였구나", "잖니", "셨", "이셨어요", "밖엔", "쓰", "짱",
    "ㅋㅋ", "~", "!!", "?", "...", "😀", "^^", "형", "언니", "누나", "오빠", "대리", "팀장", "과장", "사원", "쨩",
    "B조", "A", "AB", "OK", "abc", "2", "1번", "동", "팀",
]
PREFIXES = ["", " ", "·", "(", "\"", "「", "😀", "팀장", "우리", "@", "#", "김", "막내", "​", "1", "Mr", "근로자"]


def _variants(name: str) -> list[str]:
    """같은 이름의 화면상 같은(또는 띄어쓰기만 다른) 꼴들."""
    bare = name.replace(" ", "")
    out = {
        name, bare, name.upper(), name.lower(), name.swapcase(),
        unicodedata.normalize("NFD", name),
        "​".join(name), "­".join(bare), "﻿" + name,
        " ".join(bare), "  ".join(bare), " ".join(bare), "\n".join(bare),
        name.replace(" ", "  "), name.replace(" ", " "), name.replace(" ", "\n"),
        # 전각 라틴 문자
        "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in name),
    }
    if len(bare) > 1:
        out.add(f"{bare[0]} {bare[1:]}")
    return sorted(out)


def _leaked(name: str, text: str) -> bool:
    key = name_key(name)
    folded = fold(text)
    if key and key in folded:
        return True
    given = given_name_key(key)
    return bool(given and given in folded)


# --- 1. 단위: 이름 × 앞뒤 × 변형 ----------------------------------------------------

@pytest.mark.parametrize("name", NAMES)
def test_every_affix_and_variant_is_masked(name):
    """이름 하나당 접두 17종 × 접미 100여 종 × (문장 안/단독) + 유니코드·띄어쓰기 변형. 실명이 하나도 남지 않아야 한다."""
    p = Pseudonymizer([name, "박철수"])
    leaks = []
    cases = 0
    for pre in PREFIXES:
        for suf in PARTICLES:
            for text in (f"오늘은 {pre}{name}{suf} 컵을 닦아요.", f"{pre}{name}{suf}"):
                cases += 1
                out = p.mask(text)
                if _leaked(name, out) or p.leaked_workers(out) is not None:
                    leaks.append((text, out))
    for v in _variants(name):
        for text in (f"{v}가 컵을 닦아요", f"팀장{v}언니", f"{v}{v}가", f"{v}와박철수"):
            cases += 1
            out = p.mask(text)
            if _leaked(name, out) or p.leaked_workers(out) is not None:
                leaks.append((text, out))
    assert cases > 1000
    assert leaks == [], leaks[:10]


@pytest.mark.parametrize("registered", ["김민지", "김 민지", unicodedata.normalize("NFD", "김민지"), "김​민지"])
@pytest.mark.parametrize("written", ["김민지가", "김 민지가", "김  민지가", "김 민지가", "김\n민지가",
                                     unicodedata.normalize("NFD", "김민지가"), "김​민지가", "김­민지가",
                                     "민지야", "민지씨", "민지 님", "팀장민지가", "민지언니가"])
def test_registered_and_written_forms_match_whatever_the_spelling(registered, written):
    out = Pseudonymizer([registered]).mask(f"{written} 상자를 옮겨요")
    assert "민지" not in fold(out), out
    assert out.startswith("근로자 A") or "근로자 A" in out


def test_latin_names_with_case_width_and_spacing_variants():
    p = Pseudonymizer(["John Kim", "Mia"])
    for text in ["ＪＯＨＮ ＫＩＭ에게", "john  kim에게", "John Kim에게", "JohnKim에게", "John\nKim에게",
                 "1John Kim가", "MIA2가", "Mia_가", "ＭＩＡ", "mia"]:
        out = p.mask(text)
        assert "johnkim" not in fold(out) and "mia" not in fold(out), (text, out)


def test_given_name_of_three_syllable_names_is_masked():
    """현장에서는 성을 빼고 부른다("민지야"). 3음절 이상 한글 성명은 성을 뺀 이름도 가린다. 복성은 두 글자를 뺀다."""
    p = Pseudonymizer(["김민지", "남궁민지", "황보현우", "이순신"])
    out = p.mask("민지야, 민지 씨, 현우가, 순신이, 남궁 민지, 황보 현우씨")
    for given in ("민지", "현우", "순신"):
        assert given not in out, out
    # 성을 뺀 이름도 같은 사람의 별칭이다.
    assert p.mask("김민지와 민지") == "근로자 A와 근로자 A"


def test_written_alias_is_never_reused_or_rewritten():
    """사업주가 쓴 "근로자 A"와 같은 별칭을 만들지 않는다 — 되돌릴 때 사업주 글이 실명으로 바뀌었다(검증 지적)."""
    p = Pseudonymizer(["홍길동", "김철수"])
    masked = p.mask_obj({"a": "근로자 A구역 컵을 홍길동이 닦아요.", "b": "근로자 B동 바닥은 김철수가 쓸어요. 근로자 Ｃ도"})
    assert "근로자 A구역" in masked["a"] and "근로자 B동" in masked["b"]
    # 홍길동·김철수에게는 A·B·C가 아닌 별칭이 붙는다.
    assert masked["a"] == "근로자 A구역 컵을 근로자 D이 닦아요."
    assert masked["b"] == "근로자 B동 바닥은 근로자 E가 쓸어요. 근로자 Ｃ도"
    # LLM이 그대로 돌려줘도 사업주 글은 그대로, 별칭만 실명으로 돌아온다.
    assert p.unmask(masked["a"]) == "근로자 A구역 컵을 홍길동이 닦아요."
    assert p.unmask("근로자 B동, 근로자 E, 근로자 C") == "근로자 B동, 김철수, 근로자 C"


def test_alias_followed_by_latin_gets_a_boundary():
    """"홍길동B조"를 "근로자 AB조"로 붙여 쓰면 별칭이 "AB"로 읽혀 되돌리지 못하거나 다른 근로자 실명으로 돌아갔다."""
    p = Pseudonymizer(["홍길동"])
    masked = p.mask("홍길동B조는 상자를, 홍길동OK 확인, 홍길동abc")
    assert masked == "근로자 A B조는 상자를, 근로자 A OK 확인, 근로자 A abc"
    assert p.unmask(masked) == "홍길동B조는 상자를, 홍길동OK 확인, 홍길동abc"

    many = Pseudonymizer([f"테스트{i:02d}님이" for i in range(28)])  # 28번째(인덱스 27)의 별칭이 "AB"
    masked = many.mask("테스트00님이B조 담당, 테스트27님이는 A조")
    assert masked == "근로자 A B조 담당, 근로자 AB는 A조"
    assert many.unmask(masked) == "테스트00님이B조 담당, 테스트27님이는 A조"


def test_unmask_leaves_alias_shapes_it_did_not_produce():
    p = Pseudonymizer(["홍길동"])
    p.mask("홍길동 씨")
    assert p.unmask("근로자 A 씨, 근로자 B조, 근로자 ID, 근로자 AA") == "홍길동 씨, 근로자 B조, 근로자 ID, 근로자 AA"
    # 뒤에 라틴 글자가 붙은 꼴("근로자 Aa")은 다른 낱말로 보고 되돌리지 않는다.
    assert p.unmask("근로자 Aabc") == "근로자 Aabc"


def test_one_char_legacy_name_is_masked_and_gated_as_a_standalone_word():
    p = Pseudonymizer(["민"])
    assert p.mask("민 씨가 와요, (민), 민!") == "근로자 A 씨가 와요, (근로자 A), 근로자 A!"
    # 다른 낱말 속 글자는 가리지 않는다(거의 모든 문장에 걸린다). 새 등록은 두 글자 이상만 받는다.
    assert p.mask("민원 처리") == "민원 처리"
    assert Pseudonymizer(["민"]).leaked_workers({"x": "민 컵"}) == [None]
    assert Pseudonymizer(["민"]).leaked_workers({"x": "민원 컵"}) is None


# --- 2. 단위: 고정 시드 무작위 왕복 퍼즈 -------------------------------------------------

_SYL = "김이박최정강조윤장임민지수현서연하준우도예은채원영철동길"
_PIECES = ["컵을 닦는다", " ", ", ", "에게", "가", "는", "씨", "님이", "B조", "A", "abc", "ID", "OK", "1번",
           "근로자", "근로자 ", "근로자 A", "근로자 B", "근로자A", "근로자 AA", "휴게실", "\n", "하나씩", "동", "팀장",
           "언니", "같은", "였구나", "😀", "2"]


def _random_names(rng: random.Random) -> list[str]:
    names = []
    for _ in range(rng.choice([1, 2, 3, 5, 30])):
        if rng.random() < .85:
            names.append("".join(rng.choice(_SYL) for _ in range(rng.choice([2, 3, 3, 4]))))
        else:
            names.append(rng.choice(["John", "Kim", "Lee", "Anna", "Mia", "Ken", "Sam", "Tom Lee", "Kim 민지"]))
    return list(dict.fromkeys(names))


def test_random_round_trip_fuzz():
    """무작위 글 6000건: (1) 가린 글에 실명이 없다(게이트 기준), (2) 되돌리면 원문과 같다 — 같은 별칭이 서로 다른
    꼴을 가린 경우(성을 뺀 이름 등)는 원문 대신 다시 가렸을 때 같은 글이 되는지 본다, (3) 원문에 없던 근로자 실명이
    되돌린 글에 생기지 않는다(교차 근로자 노출)."""
    rng = random.Random(20261107)
    exact = 0
    total = 6000
    for _ in range(total):
        names = _random_names(rng)
        text = "".join(rng.choice(names) if rng.random() < .45 else rng.choice(_PIECES)
                       for _ in range(rng.randint(2, 8)))
        p = Pseudonymizer(names)
        masked = p.mask(text)
        assert p.leaked_workers(masked) is None, (names[:5], text, masked)
        for n in names:
            assert name_key(n) not in fold(masked), (n, text, masked)
        back = p.unmask(masked)
        single = all(len(c) == 1 for c in p._surfaces.values()) and all(
            len(v) == 1 for v in p._space_after.values())
        if single:
            assert back == text, (names[:5], text, masked, back)
            exact += 1
        else:
            assert Pseudonymizer(names).mask(back) == masked, (names[:5], text, masked, back)
        for n in names:
            if name_key(n) not in fold(text):
                # 원문에 없던 이름은 되돌린 글에도 없어야 한다(다른 이름의 일부로 들어간 경우는 제외).
                assert name_key(n) not in fold(back) or any(
                    name_key(n) in name_key(o) for o in names if o != n), (n, text, back)
    assert exact > total * 0.9


# --- 3. 게이트 ------------------------------------------------------------------------

class _Spy:
    def __init__(self, monkeypatch):
        self.calls = []
        monkeypatch.setattr(ai_client, "decompose", lambda *a, **k: self.calls.append("decompose") or {})
        monkeypatch.setattr(ai_client, "map_symbols", lambda *a, **k: self.calls.append("map_symbols") or {})
        monkeypatch.setattr(ai_client, "search_aac", lambda *a, **k: self.calls.append("search_aac") or {})
        monkeypatch.setattr(ai_client, "coaching", lambda *a, **k: self.calls.append("coaching") or {})


def test_gate_blocks_every_kind_without_calling_ai_client(monkeypatch, caplog):
    spy = _Spy(monkeypatch)
    masker = Pseudonymizer([("w-1", ["김민지"]), ("w-2", ["John Smith", "옛이름길동"])])
    with caplog.at_level(logging.WARNING, logger="jobcard.ai_gateway"):
        with pytest.raises(ai_gateway.PrivacyBlocked):
            ai_gateway.decompose(masker, "컵", {"work_environment": "김 민지 자리"})
        sym = ai_gateway.map_symbols(masker, ["JOHN  smith", "컵"], {})
        aac = ai_gateway.search_aac(masker, "컵", {"job": "옛이름 길동네 카페"})
        coach = ai_gateway.coaching(masker, "직무", [{"sentence": "김​민지가 닦는다", "order": 1}], {})
    assert spy.calls == []
    assert all(s["needs_fallback"] and s["keyword"] == "" for s in sym["symbols"])
    assert aac == {"matches": []}
    assert coach["suggestions"] == []
    # 로그에는 근로자 id만, 이름은 남기지 않는다.
    assert "w-1" in caplog.text and "w-2" in caplog.text
    assert "민지" not in caplog.text and "Smith" not in caplog.text and "길동" not in caplog.text


def test_gate_lets_masked_payload_through(monkeypatch):
    spy = _Spy(monkeypatch)
    masker = Pseudonymizer([("w-1", ["김민지"]), ("w-2", ["로자"])])
    masked = masker.mask_obj({"raw_input": "김민지가 근로자 휴게실에서 컵을", "context": {"job": "로자네"}})
    # 이름이 '로자'면 별칭 "근로자 A" 안에도 그 글자가 있다. 이번 요청에서 만든 별칭은 게이트가 이름으로 보지 않는다.
    ai_gateway.decompose(masker, masked["raw_input"], masked["context"])
    ai_gateway.coaching(masker, masked["raw_input"], [], masked["context"])
    assert spy.calls == ["decompose", "coaching"]


def test_main_never_calls_ai_client_directly():
    """새 AI 호출 경로가 게이트를 우회하지 못하게, main.py는 ai_client를 import하지도 부르지도 않는다."""
    src = (Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")
    assert not re.search(r"\bai_client\b", src)


def test_gate_stops_api_paths_when_masking_misses(client, capture, monkeypatch):
    """가리기가 실명을 놓쳐도(여기서는 일부러 끈다) 게이트가 ai_client 호출 자체를 막는다."""
    import privacy
    token = _new_employer(client)
    wid = _create_worker(client, token, "김민지")
    task = client.post("/api/tasks", json={"raw_input": "상자를 옮기세요."}, headers=auth(token)).json()
    _publish_assign_log(client, token, task["id"], wid)
    _grant(client, token, wid)
    client.patch(f"/api/tasks/{task['id']}/steps/{task['steps'][0]['id']}",
                 json={"sentence": "김민지가 상자를 옮기세요."}, headers=auth(token))
    capture.calls.clear()

    monkeypatch.setattr(privacy.Pseudonymizer, "mask", lambda self, text: text)
    r = client.post("/api/tasks", json={"raw_input": "김민지가 컵을 닦아요."}, headers=auth(token))
    assert r.status_code == 422 and "근로자" in r.json()["detail"] and "김민지" not in r.text
    r = client.get(f"/api/tasks/{task['id']}/steps/{task['steps'][0]['id']}/symbol-candidates", headers=auth(token))
    assert r.status_code == 200
    r = client.get(f"/api/dashboard/tasks/{task['id']}/coaching?worker_id={wid}", headers=auth(token))
    assert r.status_code == 200 and r.json()["suggestions"] == []
    assert capture.calls == []


# --- 4. API: 퍼즈가 찾은 경로별 누출 -------------------------------------------------------

def _all_sent(capture, searched=()) -> str:
    return capture.dump() + json.dumps(list(searched), ensure_ascii=False)


def test_two_syllable_unlisted_forms_never_reach_ai(client, capture, monkeypatch):
    searched = []
    monkeypatch.setattr(ai_client, "search_aac", lambda query, context=None, limit=5: (
        searched.append({"query": query, "context": context}) or {"query": query, "matches": []}))
    token = _new_employer(client)
    _create_worker(client, token, "민지")
    _create_worker(client, token, "김민")
    wid = _create_worker(client, token, "서연")
    r = client.post("/api/tasks", json={
        "raw_input": "민지언니가 컵을 닦아요. 팀장김민이 정리해요. 민지같은 사람은 천천히 해요. 서연같은 신입도",
        "business_type": "카페 민지네", "work_environment": "막내민지 자리"}, headers=auth(token))
    assert r.status_code == 201, r.text
    task = r.json()
    assert task["steps"][0]["sentence"] == "민지언니가 컵을 닦아요."
    client.post("/api/aac/search", json={"query": "민지언니 컵", "job": "김민지네 카페"}, headers=auth(token))
    _publish_assign_log(client, token, task["id"], wid)
    _grant(client, token, wid)
    client.get(f"/api/dashboard/tasks/{task['id']}/coaching?worker_id={wid}", headers=auth(token))
    assert {"decompose", "map_symbols", "coaching"} <= {k for k, _ in capture.calls} and searched
    sent = fold(_all_sent(capture, searched))
    for n in ("민지", "김민", "서연"):
        assert n not in sent


def test_aac_job_field_is_masked(client, capture, monkeypatch):
    searched = []
    monkeypatch.setattr(ai_client, "search_aac", lambda query, context=None, limit=5: (
        searched.append({"query": query, "context": context}) or {"query": query, "matches": []}))
    token = _new_employer(client)
    _create_worker(client, token, "김민지")
    _create_worker(client, token, "박지수")
    r = client.post("/api/aac/search", json={"query": "김민지 컵", "job": "박지수 카페"}, headers=auth(token))
    assert r.status_code == 200, r.text
    assert searched == [{"query": "근로자 A 컵", "context": {"job": "근로자 B 카페"}}]


@pytest.mark.parametrize("names,sentence,pieces", [
    (["Kim 민지", "John Smith", "김 하늘"], "Kim 민지가 John Smith에게 김 하늘 컵을 줘요",
     ["kim", "민지", "john", "smith", "하늘"]),
    (["민지2"], "민지2 컵을 닦아요", ["민지"]),
    (["김민지"], "김 민지는 바닥을 쓸어요", ["민지"]),
])
def test_add_step_and_symbol_candidates_mask_before_splitting(client, capture, names, sentence, pieces):
    token = _new_employer(client)
    for n in names:
        _create_worker(client, token, n)
    task = client.post("/api/tasks", json={"raw_input": "컵을 닦아요."}, headers=auth(token)).json()
    capture.calls.clear()
    r = client.post(f"/api/tasks/{task['id']}/steps", json={"sentence": sentence}, headers=auth(token))
    assert r.status_code == 201, r.text
    sid = task["steps"][0]["id"]
    client.patch(f"/api/tasks/{task['id']}/steps/{sid}", json={"sentence": sentence}, headers=auth(token))
    r = client.get(f"/api/tasks/{task['id']}/steps/{sid}/symbol-candidates", headers=auth(token))
    assert r.status_code == 200
    maps = [p for k, p in capture.calls if k == "map_symbols"]
    assert len(maps) == 2
    for p in maps:
        kws = " ".join(p["keywords"])
        # 별칭 조각("근로자", "A가")도 검색어로 나가지 않는다.
        assert "근로자" not in kws and not re.search(r"\b[A-Z]{1,2}(?:[가-힣]|\b)", kws), p["keywords"]
        folded = fold(json.dumps(p, ensure_ascii=False))
        for piece in pieces:
            assert piece not in folded, (piece, p)


def test_spacing_and_unicode_variants_end_to_end(client, capture):
    token = _new_employer(client)
    _create_worker(client, token, "김민지")
    _create_worker(client, token, unicodedata.normalize("NFD", "박지수"))  # 저장 때 NFC로 다듬어진다
    _create_worker(client, token, "John Kim")
    for raw in ["김 민지는 바닥을 쓸어요.", unicodedata.normalize("NFD", "김민지가 상자를 옮기세요."),
                "김​민지가 옮겨요.", "민지야 옮겨요.", "박지수와 ＪＯＨＮ ＫＩＭ에게, john  kim도."]:
        r = client.post("/api/tasks", json={"raw_input": raw}, headers=auth(token))
        assert r.status_code == 201, r.text
    sent = fold(capture.dump())
    for n in ("민지", "박지수", "johnkim"):
        assert n not in sent
    with SessionLocal() as db:
        names = db.scalars(select(Worker.display_name)).all()
    assert "박지수" in names


def test_owner_written_alias_is_kept_and_not_confused(client, capture):
    token = _new_employer(client)
    _create_worker(client, token, "김민지")
    r = client.post("/api/tasks", json={"raw_input": "근로자 A 자리 옆에서 상자를 옮기세요. 김민지가 도와요.",
                                        "work_environment": "근로자 B 옆"}, headers=auth(token))
    assert r.status_code == 201, r.text
    sent = capture.calls[0][1]
    # 사업주 글 "근로자 A"·"근로자 B"와 다른 별칭을 쓴다(LLM이 두 사람을 한 사람으로 보지 않게).
    assert sent["raw_input"] == "근로자 A 자리 옆에서 상자를 옮기세요. 근로자 C가 도와요."
    task = r.json()
    assert task["steps"][0]["sentence"] == "근로자 A 자리 옆에서 상자를 옮기세요."
    assert task["title"] == "근로자 A 자리 옆에서 상자를 옮기세요 직무"

    r = client.post("/api/tasks", json={"raw_input": "근로자 B는 컵을 닦고 김민지는 쉰다"}, headers=auth(token))
    assert r.json()["steps"][0]["sentence"] == "근로자 B는 컵을 닦고 김민지는 쉰다."


def test_latin_after_name_boundary_end_to_end(client, capture):
    token = _new_employer(client)
    _create_worker(client, token, "홍길동")
    r = client.post("/api/tasks", json={"raw_input": "홍길동B조는 상자를 옮긴다"}, headers=auth(token))
    assert capture.calls[0][1]["raw_input"] == "근로자 A B조는 상자를 옮긴다"
    assert r.json()["steps"][0]["sentence"] == "홍길동B조는 상자를 옮긴다."


def test_renamed_worker_old_name_stays_masked(client, capture):
    token = _new_employer(client)
    wid = _create_worker(client, token, "최영희")
    task = client.post("/api/tasks", json={"raw_input": "최영희가 컵을 닦는다. 끝."}, headers=auth(token)).json()
    _publish_assign_log(client, token, task["id"], wid)
    _grant(client, token, wid)
    r = client.patch(f"/api/workers/{wid}", json={"display_name": "영희B"}, headers=auth(token))
    assert r.status_code == 200 and r.json()["display_name"] == "영희B"
    capture.calls.clear()
    sid = task["steps"][0]["id"]
    client.get(f"/api/tasks/{task['id']}/steps/{sid}/symbol-candidates", headers=auth(token))
    client.post(f"/api/tasks/{task['id']}/steps", json={"sentence": "최 영희에게 컵을 줘요"}, headers=auth(token))
    client.get(f"/api/dashboard/tasks/{task['id']}/coaching?worker_id={wid}", headers=auth(token))
    assert {"map_symbols", "coaching"} <= {k for k, _ in capture.calls}
    sent = fold(capture.dump())
    assert "최영희" not in sent and "영희" not in sent
    # 옛 이름은 내보내기에 들어 있고(근로자 개인정보), 삭제하면 기록도 사라진다.
    export = client.get(f"/api/workers/{wid}/export", headers=auth(token)).json()
    assert export["worker"]["previous_names"] == ["최영희"]
    assert client.delete(f"/api/workers/{wid}", headers=auth(token)).status_code == 200
    with SessionLocal() as db:
        assert db.scalars(select(WorkerNameHistory).where(WorkerNameHistory.worker_id == wid)).all() == []


def test_delete_scrubs_name_from_tasks_and_tts(client, capture, monkeypatch, tmp_path):
    import main
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path))
    synthesized = []
    monkeypatch.setattr(main, "synthesize_tts", lambda text, scope: synthesized.append(text) or None)

    # 다른 테스트가 쓰지 않는 이름이어야 DB 파일 전체에서 흔적이 없는지 볼 수 있다.
    token = _new_employer(client)
    w1 = _create_worker(client, token, "도해진")
    w2 = _create_worker(client, token, "박철수")
    task = client.post("/api/tasks", json={
        "raw_input": "도해진 씨와 박철수 씨는 상자를 옮기세요. 해진아 쉬어.",
        "business_type": "해진네 카페", "work_environment": "도 해진 자리"}, headers=auth(token)).json()
    other = client.post("/api/tasks", json={"raw_input": "박철수 씨는 컵을 닦으세요."}, headers=auth(token)).json()
    # 이름이 든 문장의 음성 파일이 있었다고 둔다.
    # (Phase 0.3 이후) 단계는 URL이 아니라 TTS 소유 레코드(MediaFile)를 가리킨다. 파일명은 다른 레코드가 쓰지 않는
    # 것이어야 한다(같은 파일을 가리키는 레코드가 남으면 지우지 않는 것이 맞다).
    mp3 = tmp_path / (uuid.uuid4().hex + ".mp3")
    mp3.write_bytes(b"audio")
    with SessionLocal() as db:
        step = db.get(Step, task["steps"][0]["id"])
        rec = media.create_record(db, db.get(Task, task["id"]).employer_id, media.KIND_TTS, mp3.name)
        step.tts_media_id = rec.id
        step.symbol_query = "도해진,상자"
        db.commit()
        tts_media_id = rec.id

    r = client.delete(f"/api/workers/{w1}", headers=auth(token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert [m["task_id"] for m in body["name_mentions"]] == [task["id"]]
    assert "해진" not in json.dumps(body, ensure_ascii=False)
    with SessionLocal() as db:
        t = db.get(Task, task["id"])
        assert t.raw_input == "근로자 씨와 박철수 씨는 상자를 옮기세요. 근로자아 쉬어."
        assert t.business_type == "근로자네 카페" and t.work_environment == "근로자 자리"
        assert "해진" not in t.title
        s = db.get(Step, task["steps"][0]["id"])
        assert s.sentence == "근로자 씨와 박철수 씨는 상자를 옮기세요." and s.symbol_query == "근로자,상자"
        assert s.tts_media_id is None
        # 떼어 낸 레코드도 남지 않는다(gc 유예시간을 기다리지 않고 바로 지운다).
        assert db.get(MediaFile, tts_media_id) is None
        # 이름이 없는 다른 직무는 그대로다.
        assert db.get(Task, other["id"]).raw_input == "박철수 씨는 컵을 닦으세요."
    assert not mp3.exists()
    assert "해진".encode("utf-8") not in _db_files_bytes()

    # 뒤의 AI 요청에도 지운 이름이 없다(코칭은 다른 근로자 기준).
    synthesized.clear()
    _publish_assign_log(client, token, task["id"], w2)
    assert synthesized and all("해진" not in t for t in synthesized)  # 발행할 때 비운 음성을 다시 만든다
    _grant(client, token, w2)
    capture.calls.clear()
    client.get(f"/api/dashboard/tasks/{task['id']}/coaching?worker_id={w2}", headers=auth(token))
    for s in task["steps"]:
        client.get(f"/api/tasks/{task['id']}/steps/{s['id']}/symbol-candidates", headers=auth(token))
    assert capture.calls and "해진" not in fold(capture.dump())


def test_delete_scrub_keeps_tts_file_other_record_uses(client, capture, monkeypatch, tmp_path):
    """이름을 지운 단계의 TTS 레코드는 바로 지우지만, 같은 파일을 다른 단계의 레코드가 아직 가리키면 파일은 남긴다."""
    import main
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(main, "synthesize_tts", lambda text, scope: None)
    token = _new_employer(client)
    w1 = _create_worker(client, token, "남궁하윤")
    task = client.post("/api/tasks", json={"raw_input": "남궁하윤 씨는 상자를 옮기세요."}, headers=auth(token)).json()
    other = client.post("/api/tasks", json={"raw_input": "컵을 닦으세요."}, headers=auth(token)).json()
    mp3 = tmp_path / (uuid.uuid4().hex + ".mp3")
    mp3.write_bytes(b"audio")
    with SessionLocal() as db:
        employer_id = db.get(Task, task["id"]).employer_id
        named = db.get(Step, task["steps"][0]["id"])
        named.tts_media_id = media.create_record(db, employer_id, media.KIND_TTS, mp3.name).id
        kept = db.get(Step, other["steps"][0]["id"])
        kept.tts_media_id = media.create_record(db, employer_id, media.KIND_TTS, mp3.name).id
        db.commit()
        kept_id = kept.tts_media_id
    assert client.delete(f"/api/workers/{w1}", headers=auth(token)).status_code == 200
    with SessionLocal() as db:
        assert db.get(Step, task["steps"][0]["id"]).tts_media_id is None
        assert db.get(MediaFile, kept_id) is not None
    assert mp3.exists()


def test_delete_scrub_keeps_other_workers_names(client, capture):
    """지울 이름이 남은 근로자 이름의 일부일 때("민지"를 지우는데 "김민지"가 남아 있음) 남은 이름은 망가지지 않는다."""
    token = _new_employer(client)
    w1 = _create_worker(client, token, "민지")
    _create_worker(client, token, "김민지")
    task = client.post("/api/tasks", json={"raw_input": "민지와 김민지는 컵을 닦아요."}, headers=auth(token)).json()
    assert client.delete(f"/api/workers/{w1}", headers=auth(token)).status_code == 200
    with SessionLocal() as db:
        assert db.get(Task, task["id"]).raw_input == "근로자와 김민지는 컵을 닦아요."


@pytest.mark.parametrize("bad", ["민", " 민 ", "민​", "​민​", "A", "  ", "​"])
def test_one_char_names_are_rejected(client, bad):
    token = _new_employer(client)
    r = client.post("/api/workers", json={"display_name": bad}, headers=auth(token))
    assert r.status_code == 422
    assert "두 글자 이상" in r.text
    wid = _create_worker(client, token, "김민지")
    r = client.patch(f"/api/workers/{wid}", json={"display_name": bad}, headers=auth(token))
    if bad.strip(" ​"):
        assert r.status_code == 422 and "두 글자 이상" in r.text
    else:
        # 공백·보이지 않는 문자만 보내면 예전처럼 "바꾸지 않음"이다.
        assert r.status_code == 200 and r.json()["display_name"] == "김민지"


def test_display_name_is_normalized_on_save(client):
    token = _new_employer(client)
    r = client.post("/api/workers", json={"display_name": "  김​민지\u0007  "}, headers=auth(token))
    assert r.status_code == 201 and r.json()["display_name"] == "김민지"
    r = client.post("/api/workers", json={"display_name": unicodedata.normalize("NFD", "John  박")},
                    headers=auth(token))
    assert r.json()["display_name"] == "John 박"


def test_legacy_one_char_name_is_masked_when_standalone(client, capture):
    """예전에 등록된 한 글자 이름은 DB에 남아 있을 수 있다. 단독 낱말로 쓰이면 가린다."""
    token = _new_employer(client)
    wid = _create_worker(client, token, "임시이름")
    with SessionLocal() as db:
        db.get(Worker, wid).display_name = "민"
        db.commit()
    r = client.post("/api/tasks", json={"raw_input": "민 씨가 컵을 닦아요. (민) 확인"}, headers=auth(token))
    assert r.status_code == 201, r.text
    assert capture.calls[0][1]["raw_input"] == "근로자 A 씨가 컵을 닦아요. (근로자 A) 확인"
    assert r.json()["steps"][0]["sentence"] == "민 씨가 컵을 닦아요."


def test_alias_pieces_from_llm_are_not_used_as_search_terms(client, capture, monkeypatch):
    """LLM이 별칭을 낱말로 쪼갠 검색어("근로자", "A가")를 돌려줘도 그림 검색어·저장 질의에 넣지 않는다."""
    def fake_decompose(raw_input, context=None):
        capture.calls.append(("decompose", {"raw_input": raw_input}))
        return {"task_title": "직무", "steps": [
            {"order": 1, "sentence": raw_input, "action_type": "move",
             "symbol_query": ["근로자", "A가", "근로자 A의 컵", "컵을"], "keywords": []}]}

    monkeypatch.setattr(ai_client, "decompose", fake_decompose)
    token = _new_employer(client)
    _create_worker(client, token, "최영희")
    r = client.post("/api/tasks", json={"raw_input": "최영희가 컵을 닦는다"}, headers=auth(token))
    assert r.status_code == 201, r.text
    maps = [p for k, p in capture.calls if k == "map_symbols"]
    assert maps[0]["keywords"] == ["컵", "컵을"]
    with SessionLocal() as db:
        assert db.get(Step, r.json()["steps"][0]["id"]).symbol_query == "컵,컵을"


def test_legacy_one_char_name_is_flagged_for_rename(client):
    """예전 한 글자 이름은 조사가 붙으면 가리지 못하므로(남은 위험) 사업주 화면에 경고를 띄워 바꾸게 한다."""
    token = _new_employer(client)
    wid = _create_worker(client, token, "임시이름")
    with SessionLocal() as db:
        db.get(Worker, wid).display_name = "훈"
        db.commit()
    w = next(x for x in client.get("/api/workers", headers=auth(token)).json() if x["id"] == wid)
    assert w["name_ambiguous"] is True
