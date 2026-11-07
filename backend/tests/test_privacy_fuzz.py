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
from models import DeletedNameKey, MediaFile, Step, Task, Worker, WorkerNameHistory
from privacy import Pseudonymizer, given_name_keys, name_key
from test_privacy import (  # noqa: F401 - capture는 fixture로 쓴다
    _create_worker,
    _db_files_bytes,
    _grant,
    _new_employer,
    _publish_assign_log,
    capture,
)
from textnorm import clean_text, fold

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
        # 5차 검증: 태그 문자·보충 이형 선택자·interlinear annotation·음악/속기 서식 문자·결합 부호·터키어 İ
        "\u0301".join(bare), "\U000E0100".join(bare), "\U000E0020".join(bare), "\uFFF9".join(bare),
        "\U0001D173".join(bare), "\U0001BCA0".join(bare), "\u20DD".join(bare),
        name.replace("i", "İ").replace("I", "İ"),
        # 5차 검증: 글자 사이 문장부호(하이픈·점·가운뎃점·아포스트로피·대시)
        "-".join(bare), ".".join(bare), "·".join(bare), "'".join(bare), "—".join(bare), "\u2027".join(bare),
    }
    if len(bare) > 1:
        out.add(f"{bare[0]} {bare[1:]}")
    return sorted(out)


def _leaked(name: str, text: str) -> bool:
    key = name_key(name)
    folded = fold(text)
    if key and key in folded:
        return True
    return any(given in folded for given in given_name_keys(key))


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
    # (5차 검증 뒤 방침 변경) 성명과 성을 뺀 이름은 서로 다른 별칭이다 — 같은 별칭이면 되돌릴 때 "민지" 자리가
    # "김민지"로 바뀌었다. 되돌리면 사업주가 쓴 꼴 그대로 돌아온다.
    q = Pseudonymizer(["김민지"])
    assert q.mask("김민지와 민지") == "근로자 A와 근로자 B"
    assert q.unmask("근로자 A와 근로자 B") == "김민지와 민지"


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

    # (5차 검증 뒤 방침 변경) 별칭은 prefix-free(A..Y, ZA..ZY …)라 "AB"라는 별칭은 생기지 않는다.
    many = Pseudonymizer([f"테스트{i:02d}님이" for i in range(28)])
    masked = many.mask("테스트00님이B조 담당, 테스트27님이는 A조")
    assert masked == "근로자 A B조 담당, 근로자 B는 A조"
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
    """무작위 글 6000건: (1) 가린 글에 실명이 없다(게이트 기준), (2) 되돌리면 원문(clean_text)과 정확히 같다
    (5차 검증 뒤: 별칭이 꼴마다 따로이고 자리마다 원래 글자·경계 공백으로 되돌리므로 예외가 없다),
    (3) 원문에 없던 근로자 실명이 되돌린 글에 생기지 않는다(교차 근로자 노출)."""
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
        assert back == clean_text(text), (names[:5], text, masked, back)
        exact += 1
        for n in names:
            if name_key(n) not in fold(text):
                # 원문에 없던 이름은 되돌린 글에도 없어야 한다(다른 이름의 일부로 들어간 경우는 제외).
                assert name_key(n) not in fold(back) or any(
                    name_key(n) in name_key(o) for o in names if o != n), (n, text, back)
    assert exact == total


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
    """근로자 삭제는 직무 글을 고치지 않는다(라운드 3: 자동 치환이 사업주 글을 영구히 망가뜨렸다). 대신 이름이 남은
    직무를 needs_review로 알리고, 이름이 든 단계의 음성을 지우고, 뒤의 AI 요청·음성 합성은 묘비 게이트가 막는다."""
    import main
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path))
    synthesized = []
    monkeypatch.setattr(main, "synthesize_tts", lambda text, scope: synthesized.append(text) or None)

    # 다른 테스트가 쓰지 않는 이름이어야 DB 파일 전체에서 흔적이 없는지 볼 수 있다.
    token = _new_employer(client)
    w1 = _create_worker(client, token, "도해진")
    w2 = _create_worker(client, token, "박철수")
    raw = "도해진 씨와 박철수 씨는 상자를 옮기세요. 해진아 쉬어."
    task = client.post("/api/tasks", json={
        "raw_input": raw, "business_type": "해진네 카페", "work_environment": "도 해진 자리"}, headers=auth(token)).json()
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
    assert body["name_mentions"] == [{"task_id": task["id"], "title": task["title"], "needs_review": True}]
    assert body["names_scrubbed"] is False
    with SessionLocal() as db:
        t = db.get(Task, task["id"])
        assert t.raw_input == raw and t.name_review_pending is True
        assert t.business_type == "해진네 카페" and t.work_environment == "도 해진 자리"
        s = db.get(Step, task["steps"][0]["id"])
        assert s.sentence == "도해진 씨와 박철수 씨는 상자를 옮기세요." and s.symbol_query == "도해진,상자"
        assert s.name_review_pending is True
        assert s.tts_media_id is None
        # 떼어 낸 레코드도 남지 않는다(gc 유예시간을 기다리지 않고 바로 지운다).
        assert db.get(MediaFile, tts_media_id) is None
        # 이름이 없는 다른 직무는 그대로다.
        assert db.get(Task, other["id"]).raw_input == "박철수 씨는 컵을 닦으세요."
        assert db.get(Task, other["id"]).name_review_pending is False
        # 묘비에는 평문 이름이 없다(HMAC hex만).
        assert all("해진" not in row.key_hmac for row in db.scalars(select(DeletedNameKey)).all())
    assert not mp3.exists()

    # 뒤의 AI 요청에도 지운 이름이 없다(코칭은 다른 근로자 기준). 이름이 든 문장은 음성도 만들지 않는다.
    synthesized.clear()
    _publish_assign_log(client, token, task["id"], w2)
    assert synthesized and all("해진" not in t for t in synthesized)  # 발행할 때 비운 음성을 다시 만든다
    _grant(client, token, w2)
    capture.calls.clear()
    client.get(f"/api/dashboard/tasks/{task['id']}/coaching?worker_id={w2}", headers=auth(token))
    for s in task["steps"]:
        client.get(f"/api/tasks/{task['id']}/steps/{s['id']}/symbol-candidates", headers=auth(token))
    for s in other["steps"]:
        client.get(f"/api/tasks/{other['id']}/steps/{s['id']}/symbol-candidates", headers=auth(token))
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
    r = client.delete(f"/api/workers/{w1}", headers=auth(token))
    assert r.status_code == 200
    # 글은 그대로다. '민지'는 남은 근로자 김민지의 이름 조각으로 가려지므로 확인 필요로 보지 않는다.
    assert r.json()["name_mentions"] == []
    with SessionLocal() as db:
        assert db.get(Task, task["id"]).raw_input == "민지와 김민지는 컵을 닦아요."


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
    # (라운드 4-1 뒤 방침 변경) "John 박"처럼 따로 부르는 한 글자 한글 조각이 있는 이름은 받지 않는다.
    r = client.post("/api/workers", json={"display_name": unicodedata.normalize("NFD", "John  박민")},
                    headers=auth(token))
    assert r.json()["display_name"] == "John 박민"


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


# --- 5. 5차 검증(519b582) 회귀 -------------------------------------------------------------

_INVISIBLE_SEPARATORS = {
    "tag": "\U000E0020", "tag_cancel": "\U000E007F", "vs_supplement": "\U000E0100", "vs_last": "\U000E01EF",
    "interlinear": "￹", "interlinear_end": "￻", "musical": "\U0001D173", "musical_end": "\U0001D17A",
    "shorthand": "\U0001BCA0", "combining_acute": "́", "combining_enclosing": "⃝", "cgj": "͏",
    "reserved_fff0": "￰", "plane14_end": "\U000E0FFF", "bell": "\u0007",
}


@pytest.mark.parametrize("sep", sorted(_INVISIBLE_SEPARATORS))
@pytest.mark.parametrize("name", ["최유리", "김민지", "유리", "John", "Anna Kim"])
def test_invisible_and_combining_characters_between_letters(name, sep):
    """5차 검증: 태그 문자·보충 이형 선택자·interlinear·서식 문자·결합 부호가 이름 글자 사이에 끼면 가리기와 게이트를
    함께 빠져나갔다. 가리지 않은 글은 게이트가 막고, 가린 글에는 이름이 없어야 한다."""
    ch = _INVISIBLE_SEPARATORS[sep]
    bare = name.replace(" ", "")
    for written in (ch.join(bare), bare[0] + ch + bare[1:], ch + name + ch):
        p = Pseudonymizer([("w1", [name]), ("w2", ["박철수"])])
        text = f"오늘 {written}가 컵을 닦아요"
        assert p.leaked_workers({"raw_input": text}) == ["w1"], (sep, repr(text))
        out = p.mask(text)
        assert not _leaked(name, out) and p.leaked_workers(out) is None, (sep, repr(text), repr(out))
        # AI로 가는 글에는 보이지 않는 문자가 남지 않는다. 결합 부호는 공백 같은 다른 글자에 붙은 것만 남는다
        # (한글 뒤에 붙은 것은 지우고, 이름 사이에 낀 것은 이름과 함께 가려진다).
        if unicodedata.category(ch) in ("Mn", "Me"):
            assert not re.search(f"[가-힣A-Za-z]{ch}", out), (sep, repr(out))
        else:
            assert ch not in out, (sep, repr(out))


def test_turkish_dotted_capital_i_and_dotless_i():
    p = Pseudonymizer(["Mia", "Kim Lin"])
    for text in ["MİA가", "Mıa가", "KİM LİN에게", "kım lın", "Mi̇a"]:
        out = p.mask(text)
        assert "mia" not in fold(out) and "kimlin" not in fold(out), (text, out)
        assert p.leaked_workers(out) is None


@pytest.mark.parametrize("registered,written", [
    ("Anne-Marie", "Anne Marie가 컵을"), ("Anne Marie", "Anne-Marie가 컵을"), ("Mary Jane", "Mary-Jane이 컵을"),
    ("O'Neil", "ONeil이 컵을"), ("ONeil", "O'Neil이 컵을"), ("김민지", "김.민.지가 컵을"), ("김민지", "김·민·지가"),
    ("김민지", "김-민-지가"), ("김민지", "김‧민‧지가"), ("김민지", "김—민—지가"), ("김민지", "김/민/지가"),
    ("김민지", "김😀민😀지가"), ("Jean-Luc", "jean luc에게"), ("Jean-Luc", "JEAN–LUC에게"),
])
def test_punctuation_between_letters_is_ignored(registered, written):
    p = Pseudonymizer([("w1", [registered])])
    assert p.leaked_workers(written) == ["w1"]
    out = p.mask(written)
    assert name_key(registered) not in fold(out) and p.leaked_workers(out) is None, out
    assert p.unmask(out) == clean_text(written)


@pytest.mark.parametrize("registered,written,piece", [
    ("김민지2", "김민지가 컵을 닦아요", "김민지"), ("김민지2", "민지야 컵", "민지"),
    ("김민지(주방)", "김민지가 컵을", "김민지"), ("김민지 B", "민지가 정리", "민지"), ("김민지B", "김민지 씨", "김민지"),
    ("John Smith", "John이 컵을 닦아요", "john"), ("John Smith", "Smith 씨가", "smith"),
    ("Smith John", "John이 정리", "john"), ("응우옌 반 안", "응우옌 씨가 정리", "응우옌"),
    ("응우옌 반 안", "반안 씨", "반안"), ("Kim 민지", "민지가", "민지"), ("Kim 민지", "Kim이", "kim"),
    ("Mary-Jane Lee", "Jane이 와요", "jane"),
])
def test_name_parts_and_suffixed_names_are_masked_and_gated(registered, written, piece):
    """5차 검증: 숫자·괄호·한 글자 꼬리표가 붙은 이름과 띄어 쓴 이름의 한 부분(이름·성)이 그대로 나갔다."""
    p = Pseudonymizer([("w1", [registered]), ("w2", ["박철수"])])
    assert p.leaked_workers({"x": written}) == ["w1"]
    out = p.mask(written)
    assert piece not in fold(out) and p.leaked_workers(out) is None, out
    assert p.unmask(out) == written


def test_suffixed_and_part_names_are_flagged():
    from privacy import is_ambiguous_name
    for n in ["김민지2", "김민지(주방)", "김민지 B", "김하나"]:
        assert is_ambiguous_name(n), n
    for n in ["김민지", "John Smith", "남궁민지"]:
        assert not is_ambiguous_name(n), n


@pytest.mark.parametrize("people,text", [
    ([("w", ["최유리"])], "최유리 씨가 유리컵을 닦고 유리창도 닦아요"),
    ([("a", ["이서준"]), ("b", ["김서준"])], "이 서준이 컵을. 서준아 이것도."),
    ([("a", ["김민지"]), ("b", ["이민지"])], "김민지 씨가 닦고 민지 씨(이민지)가 정리"),
    ([("a", ["김서준"]), ("b", ["이서준"])], "김서준은 컵, 서준이는 접시"),
    ([("w", ["한하나"])], "한하나 씨는 컵을 하나씩 닦으세요"),
    ([("w", ["이수정"])], "이수정 씨가 수정테이프를 가져와요"),
    ([("w", ["김민지"])], "김민지 씨, 민지야 컵 닦자"),
    ([("w", ["김민지"])], "김 민지가 오면 김민지에게 줘"),
    ([("w", ["John"])], "JOHN 이 컵을, John 이 접시를"),
    ([("a", ["Ab"]), ("b", ["AB"])], "Ab는 AB조, 근로자 AB와 Ab"),
    ([("w", ["김민지", "박민지"])], "김민지(예전 이름 박민지) 확인"),
    ([("w", ["설다영"])], "설다영 B와 설다영x설다영Z"),
    ([("w", ["이예진"])], "이예진3층 확인, 이예진 x"),
])
def test_unmask_restores_each_spot_as_written(people, text):
    """5차 검증: 한 별칭이 성명과 성을 뺀 이름(또는 옛 이름·다른 띄어쓰기)을 함께 가린 뒤 대표 꼴 하나로 되돌려,
    "유리컵"이 "최유리컵"으로, "민지 씨(이민지)"가 다른 근로자의 "김민지 씨"로 저장됐다."""
    p = Pseudonymizer(people)
    masked = p.mask(text)
    assert p.leaked_workers(masked) is None
    assert p.unmask(masked) == text, masked


def test_llm_variants_of_alias_are_restored():
    """LLM이 별칭을 소문자·전각·붙여쓰기로 바꿔 돌려줘도 만든 별칭이면 되돌린다. 사업주가 쓴 모양은 그대로 둔다."""
    p = Pseudonymizer(["김민지"])
    assert p.mask("김민지가 컵을") == "근로자 A가 컵을"
    for llm in ["근로자 a가 컵을", "근로자 Ａ가 컵을", "근로자A가 컵을", "근로자  A가 컵을", "근로자　Ａ가 컵을"]:
        assert p.unmask(llm) == "김민지가 컵을", llm
    q = Pseudonymizer(["김민지"])
    masked = q.mask_obj({"a": "근로자 a 자리에 김민지가"})
    assert masked["a"] == "근로자 a 자리에 근로자 B가"
    assert q.unmask(masked["a"]) == "근로자 a 자리에 김민지가"


def test_aliases_are_prefix_free_and_dropped_boundary_space_restores_the_right_worker():
    """5차 검증: 27번째 별칭 'AB'가 'A'의 뒤에 붙어, LLM이 "근로자 A B조"의 공백을 빼면 다른 근로자 실명으로 되돌아갔다."""
    from privacy import _alias_code
    codes = [_alias_code(i) for i in range(700)]
    assert len(set(codes)) == 700
    assert not any(a != b and b.startswith(a) for a in codes for b in codes)

    names = [f"{a}{b}{c}" for a, b, c in zip("김이박최정강조윤장임한오서신권황안송류전홍고문양손배백허유남심노",
                                             "민서지수하예도시은채유다준현우건태동성재영상진경혜미소나윤아",
                                             "지연훈민린원윤우호빈수주석희아은정혁철숙라경영나윤리하진연")]
    p = Pseudonymizer([(f"w{i}", [n]) for i, n in enumerate(names)])
    text = " ".join(names[1:]) + f" {names[0]}B조는 {names[27]}와 함께"
    masked = p.mask(text)
    # LLM이 경계 공백을 뺀다.
    llm = re.sub(r"(근로자 [A-Z]+) B조", r"\1B조", masked)
    assert llm != masked
    assert p.unmask(llm) == text
    # 경계 공백을 넣지 않은 자리에 붙은 글자는 별칭으로 읽지 않는다.
    q = Pseudonymizer(["김민지"])
    q.mask("김민지가")
    assert q.unmask("근로자 AB조") == "근로자 AB조"


def test_alias_never_collides_with_owner_written_shape_prefix():
    p = Pseudonymizer(["김민지", "이수진"])
    masked = p.mask_obj({"a": "근로자 AB조와 근로자 Z, 근로자 C", "b": "김민지와 이수진"})
    assert masked["b"] == "근로자 B와 근로자 D"   # 'A'(AB의 앞부분)와 'C'는 건너뛴다
    assert p.unmask(masked["a"]) == "근로자 AB조와 근로자 Z, 근로자 C"
    assert p.unmask(masked["b"]) == "김민지와 이수진"


def test_random_round_trip_fuzz_many_workers_and_llm_variants():
    """고정 시드 왕복 퍼즈 4000건(근로자 1~60명, 이름·조사·라틴/숫자·사업주 별칭 모양·'하나씩'을 섞음).
    LLM이 별칭을 그대로/공백을 빼고/붙여 쓰고/소문자로 바꿔 돌려줘도 (1) 가린 글에 실명이 없고 (2) 원문에 없던
    근로자 실명이 되돌린 글에 생기지 않는다. 그대로 돌려주면 원문과 정확히 같다."""
    rng = random.Random(20261107)
    sur = "김이박최정강조윤장임한오서신권황안송류전홍고문양손배백허유남심노하곽성차주우구민나진지엄"
    g1, g2 = "민서지수하예도시은채유다준현우건태동성재영상진경혜미소나윤아", "지연훈민린원윤우호빈수주석희아은정혁철숙라경영나윤리하진연"
    words = ["컵을", "닦으세요", "상자", "에게", "가", "는", "와", "씨", "님", "B조", "A동", "1번", "OK", "근로자", "휴게실",
             "x", "Kim", "근로자 A", "근로자B", "하나씩", " ", "  ", ",", ".", "근로자 Ab", "3층", "QR", "A", "Z", "TV"]
    for it in range(4000):
        k = rng.choice([1, 2, 5, 30, 35, 60])
        names, seen = [], set()
        while len(names) < k:
            n = rng.choice(sur) + rng.choice(g1) + rng.choice(g2)
            if fold(n) not in seen:
                seen.add(fold(n))
                names.append(n)
        present = rng.sample(range(k), min(k, rng.randint(1, 4)))
        text = "".join(names[rng.choice(present)] if rng.random() < .4 else rng.choice(words)
                       for _ in range(rng.randint(2, 10)))
        p = Pseudonymizer([(f"w{i}", [n]) for i, n in enumerate(names)])
        masked = p.mask_obj({"raw": text})["raw"]
        assert p.leaked_workers(masked) is None, (text, masked)
        mode = it % 4
        llm = masked
        if mode == 1:
            llm = re.sub(r"(근로자 [A-Z]+) (?=[A-Z])", r"\1", llm)
        elif mode == 2:
            llm = llm.replace("근로자 ", "근로자")
        elif mode == 3:
            codes = p.produced_codes()
            llm = re.sub(r"근로자 ([A-Z]+)", lambda m: "근로자 " + (m.group(1).lower() if m.group(1) in codes
                                                                  else m.group(1)), llm)
        back = p.unmask(llm)
        if mode == 0:
            assert back == clean_text(text), (text, masked, back)
        of, bf = fold(text), fold(back)
        for n in names:
            assert bf.count(fold(n)) <= of.count(fold(n)), (n, text, llm, back)


def test_drop_alias_pieces_keeps_ordinary_latin_terms():
    """5차 검증: 대문자 1~2자로 시작하는 낱말을 모두 빼서 'TV', 'PC', 'CD플레이어'가 그림 검색어에서 사라졌다."""
    import main
    p = Pseudonymizer(["김민지"])
    p.mask("김민지가")
    assert main._drop_alias_pieces(["TV", "리모컨", "PC", "근로자", "A가", "CD플레이어", "OK", "근로자 A의"], p) == \
        ["TV", "리모컨", "PC", "CD플레이어", "OK"]


def test_delete_scrub_handles_overlaps_and_common_words():
    """scrub_names_detail은 이제 글을 고치지 않는다(라운드 3). 확인 필요 여부는 최종 게이트와 같게 판정한다:
    남은 근로자 명단으로 먼저 가린 뒤 삭제된 사람의 키가 남았는지 본다."""
    from privacy import NameMatcher, scrub_names_detail
    # 남은 근로자 이름과 삭제된 이름이 걸쳐만 있으면 어느 사람 이름인지 알 수 없어 확인 필요로 본다(라운드 4-3
    # a2_overlap — 예전에는 남은 사람 이름으로 가려 플래그 없이 보냈고, "유진아"가 남은 '진아'로 되돌려졌다).
    m = NameMatcher([("keep", ["수민"]), ("del", ["민지"])])
    assert scrub_names_detail("수민지 확인", m, {1}) == ("수민지 확인", True)
    m = NameMatcher([("keep", ["지수"]), ("del", ["민지"])])
    assert scrub_names_detail("민지수가 컵을", m, {1}) == ("민지수가 컵을", True)
    # 남은 근로자의 이름 안에 통째로 들어 있으면 그 사람 이름으로 가린다.
    m = NameMatcher([("del", ["민지"]), ("keep", ["김민지"])])
    assert scrub_names_detail("민지와 김민지는", m, {0}) == ("민지와 김민지는", False)
    # 일반 낱말과 같은 키도 글을 바꾸지 않고 확인 필요로 알린다(AI로는 묘비 게이트가 막는다).
    m = NameMatcher([("del", ["김하나"]), ("keep", ["이수정"])])
    assert scrub_names_detail("컵을 하나씩 닦고 하나님께 감사", m, {0}) == ("컵을 하나씩 닦고 하나님께 감사", True)
    assert scrub_names_detail("김하나 씨, 하나씩", m, {0}) == ("김하나 씨, 하나씩", True)
    assert scrub_names_detail("이수정과 하나 둘 셋", m, {0}) == ("이수정과 하나 둘 셋", True)
    assert scrub_names_detail("이수정과 둘 셋", m, {0}) == ("이수정과 둘 셋", False)
    # 변형(태그 문자·하이픈·NFD)도 알아본다.
    m = NameMatcher([("del", ["도해진"])])
    text = "도\U000E0020해진, 도-해-진, " + unicodedata.normalize("NFD", "해진아")
    assert scrub_names_detail(text, m, {0}) == (text, True)


def test_delete_with_overlap_and_common_word_end_to_end(client, capture):
    token = _new_employer(client)
    w_del = _create_worker(client, token, "민지")
    _create_worker(client, token, "지수")
    t1 = client.post("/api/tasks", json={"raw_input": "민지수가 컵을 닦아요"}, headers=auth(token)).json()
    r = client.delete(f"/api/workers/{w_del}", headers=auth(token))
    # 남은 '지수'와 삭제된 '민지'가 걸쳐만 있다 — 어느 사람 이름인지 알 수 없어 확인 필요로 알린다(라운드 4-3
    # a2_overlap: 예전에는 남은 '지수'로 가려 플래그 없이 보냈다). 글은 그대로다.
    assert [m.get("task_id") for m in r.json()["name_mentions"]] == [t1["id"]]
    with SessionLocal() as db:
        assert db.get(Task, t1["id"]).raw_input == "민지수가 컵을 닦아요"

    w_hana = _create_worker(client, token, "김하나")
    t2 = client.post("/api/tasks", json={"raw_input": "컵을 하나씩 닦고 김하나 씨는 쉬어요"}, headers=auth(token)).json()
    r = client.delete(f"/api/workers/{w_hana}", headers=auth(token))
    mention = next(m for m in r.json()["name_mentions"] if m["task_id"] == t2["id"])
    assert mention["needs_review"] is True
    with SessionLocal() as db:
        assert db.get(Task, t2["id"]).raw_input == "컵을 하나씩 닦고 김하나 씨는 쉬어요"
    capture.calls.clear()
    client.get(f"/api/tasks/{t2['id']}/steps/{t2['steps'][0]['id']}/symbol-candidates", headers=auth(token))
    assert "하나" not in fold(capture.dump())


def test_invisible_and_punctuated_names_end_to_end(client, capture, monkeypatch):
    """5차 검증 API 재현: 태그 문자·결합 부호·이형 선택자가 낀 이름이 분해와 AAC job 칸에 그대로 나갔다."""
    searched = []
    monkeypatch.setattr(ai_client, "search_aac", lambda query, context=None, limit=5: (
        searched.append({"query": query, "context": context}) or {"query": query, "matches": []}))
    token = _new_employer(client)
    _create_worker(client, token, "최유리")
    _create_worker(client, token, "Anne-Marie")
    _create_worker(client, token, "김민지2")
    r = client.post("/api/tasks", json={
        "raw_input": "최\U000e0020유\U000e0020리가 컵을 닦아요. 유́리 정리. Anne Marie도. 민지야 쉬어."},
        headers=auth(token))
    assert r.status_code == 201, r.text
    assert r.json()["steps"][0]["sentence"].startswith("최유리가 컵을 닦아요")
    client.post("/api/aac/search", json={"query": "컵", "job": "최\U000E0100유\U000E0100리 카페"}, headers=auth(token))
    assert searched
    sent = fold(_all_sent(capture, searched))
    for piece in ("유리", "annemarie", "민지"):
        assert piece not in sent, piece
    assert "\U000e0020" not in capture.dump() and "\U000E0100" not in json.dumps(searched, ensure_ascii=False)


# --- 6. 5차 검증 라운드 2 회귀 ---------------------------------------------------------------

from test_privacy import _coaching_setup  # noqa: E402


@pytest.mark.parametrize("registered,written,piece", [
    ("황보영", "보영씨가 컵을 닦아요", "보영"), ("선우진", "우진이가 바닥을 닦아요", "우진"),
    ("서문탁", "문탁 씨 와요", "문탁"), ("남궁민지", "궁민지가", "궁민지"), ("남궁민지", "민지야", "민지"),
    ("제갈현", "갈현이 와", "갈현"),
])
def test_compound_surname_looking_names_mask_both_splits(registered, written, piece):
    """라운드 2: 첫 두 글자가 복성 목록에 있으면 늘 복성으로 보고 두 글자를 떼어, 성이 한 글자인 흔한 경우
    ("황보영" = 황 + 보영)의 이름이 그대로 나갔다. 두 가지로 모두 나눠 가린다."""
    p = Pseudonymizer([("w1", [registered]), ("w2", ["박철수"])])
    assert p.leaked_workers({"x": written}) == ["w1"]
    out = p.mask(written)
    assert piece not in fold(out) and p.leaked_workers(out) is None, out
    assert p.unmask(out) == written


@pytest.mark.parametrize("registered,written", [
    ("김민지", "민진 오늘 쉬어"), ("김민지", "민질 불러 줘"), ("지수", "지순 늦어"), ("하나", "하날 봐"),
    ("Kim 민지", "민진 왔어"),
])
def test_contracted_particle_forms_are_masked(registered, written):
    """라운드 2(minor): 받침 없는 이름 끝 글자에 조사 ㄴ·ㄹ이 붙은 꼴("민진" = 민지는)이 그대로 나갔다."""
    p = Pseudonymizer([("w1", [registered])])
    assert p.leaked_workers(written) == ["w1"]
    out = p.mask(written)
    assert out.startswith("근로자 A") and p.leaked_workers(out) is None, out
    assert p.unmask(out) == written


@pytest.mark.parametrize("registered,written,piece", [
    ("José", "Jose가 JOSE와", "jose"), ("İrem", "Irem 씨", "irem"), ("Nguyễn Thị Lan", "Nguyen Thi Lan, Lan 씨", "lan"),
    ("Nguyen Van An", "Nguyen 씨가 박스를", "nguyen"), ("Kim 민지", "민지가 컵을", "민지"),
    ("John Smith", "Smith 홀", "smith"), ("Zoë", "ZOE와 zoe", "zoe"),
])
def test_diacritics_and_latin_parts(registered, written, piece):
    p = Pseudonymizer([("w1", [registered])])
    assert p.leaked_workers({"x": written}) == ["w1"]
    out = p.mask(written)
    assert piece not in fold(out) and p.leaked_workers(out) is None, out


def test_alias_with_separator_from_llm_is_restored_but_owner_text_kept():
    """라운드 2(minor): LLM이 "근로자-A"·"근로자_A"로 돌려주면 별칭째 저장됐다. 사업주가 쓴 "근로자-A"는 그대로 둔다."""
    p = Pseudonymizer(["김민지"])
    assert p.mask("김민지가 컵을") == "근로자 A가 컵을"
    for llm in ["근로자-A가 컵을", "근로자_A가 컵을", "근로자 - A가 컵을", "근로자·A가 컵을", "근로자－Ａ가 컵을"]:
        assert p.unmask(llm) == "김민지가 컵을", llm
    q = Pseudonymizer(["김민지"])
    masked = q.mask_obj({"a": "근로자-A 자리에 김민지가"})
    assert masked["a"] == "근로자-A 자리에 근로자 B가"
    assert q.unmask(masked["a"]) == "근로자-A 자리에 김민지가"


@pytest.mark.parametrize("text", ["박민지였던 김민지에게 상자를 준다", "민지야, 김민지에게", "박민지가 김민지에게 민지야"])
def test_current_and_old_name_restore_to_their_own_spelling(text):
    """라운드 2: 현재 이름·옛 이름·성 뺀 이름이 한 별칭으로 묶여, 되돌릴 때 현재 이름이 옛 이름으로 바뀌어 저장됐다."""
    p = Pseudonymizer([("w", ["김민지", "박민지"])])
    masked = p.mask(text)
    assert p.leaked_workers(masked) is None
    assert len(set(re.findall(r"근로자 [A-Z]+", masked))) == len(re.findall(r"근로자 [A-Z]+", masked))
    assert p.unmask(masked) == text


def test_thirty_workers_collapsed_boundary_never_restores_another_worker():
    """라운드 2 재현(test_collapsed_boundary_restores_other_worker): 30명 사업장에서 LLM이 "근로자 A B조"를
    "근로자 AB조"로 붙이면 별칭 AB인 다른 근로자 실명으로 되돌아갔다."""
    rest = [f"{a}{b}{c}" for a, b, c in zip("이박최강조윤장임한오서신권황안송류전홍고문양손배백허유남",
                                          "도시은채유다준현우건태동성재영상진경혜미소나윤아하예지수",
                                          "훈린원윤우호빈수주석희아은정혁철숙라경영나윤리하진연지민")]
    names = (["김민수", "정서연"] + rest)[:30]
    assert len(names) == 30
    p = Pseudonymizer([(f"w{i}", [n]) for i, n in enumerate(names)])
    text = "김민수B조와 정서연는 상자를 옮긴다"
    masked = p.mask(text)
    for llm in (masked, re.sub(r"(근로자 [A-Z]+) (?=[A-Z])", r"\1", masked)):
        assert p.unmask(llm) == text, llm


def test_delete_scrub_leaves_common_words_inside_other_words():
    """라운드 2: 삭제 스크럽이 일반 낱말 속 이름까지 '근로자'로 바꿔 DB 원문이 영구히 망가졌다. 라운드 3부터는 아예
    고치지 않고 확인 필요(needs_review)만 알린다 — 일반 낱말 속 자리도 AI로는 묘비 게이트가 막는다."""
    from privacy import NameMatcher, scrub_names_detail
    m = NameMatcher([("del", ["김하나"]), ("del2", ["수정"]), ("del3", ["보람"])])
    for text in ["컵을 하나씩 닦고 수정할 곳을 확인.", "컵 하나를", "하나둘", "이하나 고객", "보람찬 하루", "하날 봐"]:
        assert scrub_names_detail(text, m, {0, 1, 2}) == (text, True), text
    assert scrub_names_detail("하나 씨가 왔다", m, {0}) == ("하나 씨가 왔다", True)
    assert scrub_names_detail("수정님 확인", m, {1}) == ("수정님 확인", True)
    assert scrub_names_detail("김하나가 왔다", m, {0}) == ("김하나가 왔다", True)
    assert scrub_names_detail("컵을 닦는다", m, {0, 1, 2}) == ("컵을 닦는다", False)
    # 옛 이름이 남은 근로자의 현재 이름과 같으면 남은 사람 이름이므로 확인 필요가 아니다.
    m = NameMatcher([("a", ["박서연", "김민지"]), ("b", ["김민지"])])
    assert scrub_names_detail("김민지가 컵을 닦는다.", m, {0}) == ("김민지가 컵을 닦는다.", False)


def test_delete_scrubs_deleted_name_from_other_workers_notes(client, capture):
    """라운드 2: 근로자를 지운 뒤에도 그 실명이 다른 근로자 메모에 남아, 가리기·게이트 명단에서 빠진 이름이
    코칭과 직무 생성의 worker_note로 그대로 나갔다(fail-open)."""
    token = _new_employer(client)
    wid, task = _coaching_setup(client, token, capture, name="박서준")
    gone = _create_worker(client, token, "김민지")
    gone2 = _create_worker(client, token, "John Smith")
    _grant(client, token, wid)
    assert client.patch(f"/api/workers/{wid}", json={
        "note": "김민지와 같이 일하면 안정됨. John Smith와 민지 씨도", "ai_note_allowed": True},
        headers=auth(token)).status_code == 200
    for target in (gone, gone2):
        r = client.delete(f"/api/workers/{target}", headers=auth(token))
        assert r.status_code == 200, r.text
        assert {"worker_id": wid, "field": "note", "needs_review": True} in r.json()["name_mentions"]
    # 라운드 3: 메모는 고치지 않는다. 플래그가 켜진 메모는 고칠 때까지 AI로 보내지 않는다.
    with SessionLocal() as db:
        assert db.get(Worker, wid).note == "김민지와 같이 일하면 안정됨. John Smith와 민지 씨도"
        assert db.get(Worker, wid).note_review_pending is True
    capture.calls.clear()
    client.get(f"/api/dashboard/tasks/{task['id']}/coaching?worker_id={wid}", headers=auth(token))
    r = client.post("/api/tasks", json={"raw_input": "컵을 닦아요", "worker_id": wid}, headers=auth(token))
    assert r.status_code == 201, r.text
    notes = [c[1]["context"].get("worker_note") for c in capture.calls if c[0] in ("coaching", "decompose")]
    assert len(notes) == 2 and not any(notes), notes
    sent = fold(capture.dump())
    for piece in ("민지", "john", "smith"):
        assert piece not in sent, piece


def test_compound_and_contracted_names_end_to_end(client, capture):
    token = _new_employer(client)
    _create_worker(client, token, "황보영")
    _create_worker(client, token, "선우진")
    _create_worker(client, token, "김민지")
    r = client.post("/api/tasks", json={"raw_input": "보영씨가 컵을 닦아요. 우진이가 바닥을. 민진 쉬어."},
                    headers=auth(token))
    assert r.status_code == 201, r.text
    assert r.json()["steps"][0]["sentence"] == "보영씨가 컵을 닦아요."
    sent = fold(capture.dump())
    for piece in ("보영", "우진", "민진"):
        assert piece not in sent, piece


def test_llm_job_with_alias_is_stored_unmasked(client, capture, monkeypatch):
    """라운드 2(minor): LLM이 돌려준 job을 별칭째 Task.job에 저장해, 다음 요청에서 사업주 별칭 모양 글로 섞였다."""
    def fake_decompose(raw_input, context=None):
        capture.calls.append(("decompose", {"raw_input": raw_input, "context": context}))
        return {"task_title": "컵 닦기", "job": "근로자 A 담당 카페",
                "steps": [{"order": 1, "sentence": "컵을 닦아요.", "action_type": "other",
                           "symbol_query": ["컵"], "keywords": []}]}
    monkeypatch.setattr(ai_client, "decompose", fake_decompose)
    token = _new_employer(client)
    _create_worker(client, token, "김민지")
    r = client.post("/api/tasks", json={"raw_input": "김민지가 컵을 닦아요"}, headers=auth(token))
    assert r.status_code == 201, r.text
    with SessionLocal() as db:
        assert db.get(Task, r.json()["id"]).job == "김민지 담당 카페"
    # 그림 검색 힌트(AI로 감)에는 별칭 꼴로 간다.
    hints = [c[1]["context"].get("job_hint") for c in capture.calls if c[0] == "map_symbols"]
    assert hints and all(h == "근로자 A 담당 카페" for h in hints), hints


# --- 7. 5차 검증 라운드 3 회귀 ---------------------------------------------------------------
#
# 라운드 3에서 나온 것: (1) 삭제 스크럽이 일반 낱말 이름("유리", "하나")은 그대로 두고 명단에서만 빼서 삭제 뒤
# AI 경로로 실명이 나갔고(fail-open), (2) 반대로 일반 낱말이 아닌 이름은 낱말 경계를 넘어 지워 사업주 글이 영구히
# 망가졌다("컵도 현장" → "컵근로자장"). 그래서 삭제 때 글은 고치지 않고, 이름 키를 HMAC 묘비로만 남겨 최종 게이트가
# 막게 했다. 그 밖에 글자 사이 Lo/Lm 구분자·키릴/그리스 유사 문자, 한 글자 핵심 이름, '근로자' 속 이름 조각,
# 사업주 별칭 'Z' 앞부분, 순서가 바뀐 응답의 되돌리기, Google TTS로 나가던 실명.

from privacy import DeletedNames  # noqa: E402


def _r3_setup(client, capture, deleted_name, common):
    token = _new_employer(client)
    gone = _create_worker(client, token, deleted_name)
    keep = _create_worker(client, token, "박서준")
    _grant(client, token, keep)
    assert client.patch(f"/api/workers/{keep}", json={"note": f"{common}한테 물어보면 됨", "ai_note_allowed": True},
                        headers=auth(token)).status_code == 200
    r = client.post("/api/tasks", json={"raw_input": f"{common}한테 컵을 받아요. {common}가 확인해요.",
                                        "business_type": "카페"}, headers=auth(token))
    assert r.status_code == 201, r.text
    return token, gone, keep, r.json()


@pytest.mark.parametrize("deleted_name,common", [
    ("최유리", "유리"), ("정하나", "하나"), ("이지원", "지원"), ("박민주", "민주"), ("김수정", "수정"), ("하늘", "하늘"),
])
def test_deleting_common_word_name_keeps_text_flags_review_and_blocks_ai(client, capture, deleted_name, common):
    """라운드 3(major, d2.py·n1_delete_common.py): 삭제 뒤 일반 낱말 이름이 직무 글·다른 근로자 메모에 남아
    그림 후보·단계 추가·코칭·직무 생성(worker_note)으로 그대로 나갔다."""
    token, gone, keep, task = _r3_setup(client, capture, deleted_name, common)
    assert common not in fold(capture.dump())  # 삭제 전에는 가려서 보냈다
    r = client.delete(f"/api/workers/{gone}", headers=auth(token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert {"task_id": task["id"], "title": task["title"], "needs_review": True} in body["name_mentions"]
    assert {"worker_id": keep, "field": "note", "needs_review": True} in body["name_mentions"]
    # 글은 한 글자도 바꾸지 않는다.
    with SessionLocal() as db:
        t = db.get(Task, task["id"])
        assert t.raw_input == f"{common}한테 컵을 받아요. {common}가 확인해요."
        assert [s.sentence for s in t.steps] == [s["sentence"] for s in task["steps"]]
        assert db.get(Worker, keep).note == f"{common}한테 물어보면 됨"
        # 이름은 평문 없이 HMAC 묘비로만 남는다.
        rows = db.scalars(select(DeletedNameKey).where(DeletedNameKey.employer_id == t.employer_id)).all()
        assert rows and all(len(row.key_hmac) == 64 and common not in row.key_hmac for row in rows)
    got = client.get(f"/api/tasks/{task['id']}", headers=auth(token)).json()
    assert got["name_review"] is True and got["steps"][0]["name_review"] is True
    workers = client.get("/api/workers", headers=auth(token)).json()
    assert next(w for w in workers if w["id"] == keep)["note_review"] is True

    capture.calls.clear()
    client.get(f"/api/tasks/{task['id']}/steps/{task['steps'][0]['id']}/symbol-candidates", headers=auth(token))
    client.post(f"/api/tasks/{task['id']}/steps", json={"sentence": "컵을 닦아요"}, headers=auth(token))
    _publish_assign_log(client, token, task["id"], keep)
    client.get(f"/api/dashboard/tasks/{task['id']}/coaching?worker_id={keep}", headers=auth(token))
    r = client.post("/api/tasks", json={"raw_input": "컵을 닦아요", "worker_id": keep}, headers=auth(token))
    assert r.status_code == 201, r.text
    assert common not in fold(capture.dump()), capture.dump()[:500]
    # 메모가 묶인 근로자의 직무 생성은 막지 않고 메모만 빼고 보낸다.
    assert any(k == "decompose" for k, _ in capture.calls)


def test_delete_never_rewrites_employer_text(client, capture):
    """라운드 3(major, e2e_del.py·t3.py·t5.py): 삭제 스크럽이 낱말 경계를 넘어 '컵도 현장'→'컵근로자장',
    'Maximum'→'근로자imum', '영수증'→'근로자증'처럼 DB의 사업주 글을 영구히 망가뜨렸다."""
    token = _new_employer(client)
    a = _create_worker(client, token, "김도현")
    _create_worker(client, token, "박지수")
    c = _create_worker(client, token, "Max Lee")
    d = _create_worker(client, token, "이수정")
    e = _create_worker(client, token, "Ann Lee")
    raw = "컵도 현장에서 닦아요. Maximum 3개. 수건은 민지 수건. 이 수정 사항을 반영해요. Annual planning. 영수증"
    task = client.post("/api/tasks", json={"raw_input": raw}, headers=auth(token)).json()
    sentences = [s["sentence"] for s in task["steps"]]
    for w in (a, c, d, e):
        assert client.delete(f"/api/workers/{w}", headers=auth(token)).status_code == 200
        with SessionLocal() as db:
            t = db.get(Task, task["id"])
            assert t.raw_input == raw and [s.sentence for s in t.steps] == sentences
    assert client.get(f"/api/tasks/{task['id']}", headers=auth(token)).json()["name_review"] is True


def test_review_flag_clears_when_employer_fixes_text(client, capture):
    token, gone, keep, task = _r3_setup(client, capture, "최유리", "유리")
    assert client.delete(f"/api/workers/{gone}", headers=auth(token)).status_code == 200
    step = task["steps"][0]
    r = client.patch(f"/api/tasks/{task['id']}/steps/{step['id']}", json={"sentence": "유리한테서 컵을 받아요."},
                     headers=auth(token))
    assert r.status_code == 200 and r.json()["name_review"] is True  # 아직 이름이 남아 있다
    r = client.patch(f"/api/tasks/{task['id']}/steps/{step['id']}", json={"sentence": "동료에게 컵을 받아요."},
                     headers=auth(token))
    assert r.json()["name_review"] is False
    got = client.get(f"/api/tasks/{task['id']}", headers=auth(token)).json()
    assert got["name_review"] is True and got["text_review"] is True  # 원문에는 남아 있다
    r = client.patch(f"/api/tasks/{task['id']}", json={"raw_input": "동료에게 컵을 받아요. 동료가 확인해요.",
                                                       "title": "컵 받기"}, headers=auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["text_review"] is False and r.json()["raw_input"].startswith("동료에게")
    assert r.json()["name_review"] is False  # 남은 단계는 이름이 없다
    r = client.patch(f"/api/workers/{keep}", json={"note": "동료에게 물어보면 됨"}, headers=auth(token))
    assert r.json()["note_review"] is False
    capture.calls.clear()
    client.get(f"/api/tasks/{task['id']}/steps/{step['id']}/symbol-candidates", headers=auth(token))
    assert [k for k, _ in capture.calls] == ["map_symbols"]  # 고친 뒤에는 AI 기능이 돌아온다


def test_deleted_name_gate_blocks_with_name_free_log(client, capture, caplog):
    token, gone, keep, task = _r3_setup(client, capture, "최유리", "유리")
    assert client.delete(f"/api/workers/{gone}", headers=auth(token)).status_code == 200
    capture.calls.clear()
    with caplog.at_level(logging.WARNING, logger="jobcard.ai_gateway"):
        r = client.post("/api/tasks", json={"raw_input": "유리가 컵을 닦아요"}, headers=auth(token))
    assert r.status_code == 422 and "삭제된 근로자" in r.json()["detail"]
    assert capture.calls == []
    logs = " ".join(rec.getMessage() for rec in caplog.records)
    assert "deleted-name gate" in logs and "유리" not in logs and gone not in logs
    # 새로 같은 이름을 등록하면 그 사람 이름으로 가려 보낸다(묘비보다 현재 명단이 먼저다).
    _create_worker(client, token, "최유리")
    r = client.post("/api/tasks", json={"raw_input": "유리가 컵을 닦아요"}, headers=auth(token))
    assert r.status_code == 201 and "유리" not in fold(capture.dump())


def test_deleted_name_keys_cover_parts_old_names_and_are_per_employer():
    a = DeletedNames.from_names("emp-a", ["김민지", "박서연", "John Smith"])
    b = DeletedNames.from_names("emp-b", ["김민지"])
    assert not (a.hashes & b.hashes)  # 사업장마다 HMAC이 다르다
    for text in ("민지야", "서연씨", "smith홀", "JOHN", "민진 와", "김 민 지"):
        assert a.hit({"x": text}), text
    for text in ("컵을 닦아요", "Jo hn"):  # 'Jo hn'은 공백을 빼면 john이라 막는다(fail-closed)
        assert a.hit(text) is (text == "Jo hn"), text
    # '근로자' 낱말 안의 글자는 보지 않는다(이름이 '로자'·'근로'여도 '근로자'는 막지 않는다).
    r = DeletedNames.from_names("emp-c", ["로자", "근로"])
    assert not r.hit("근로자 휴게실을 닦아요") and r.hit("로자 씨가 와요")


def test_deleted_name_gate_is_fast_enough():
    names = [f"{s}{g}" for s in "김이박최정강조윤장임" for g in ("민지", "서연", "하늘보람", "도윤")] + \
            ["Alexander Hamilton", "Maria Garcia Lopez", "남궁민수", "Nguyen Van An"]
    tomb = DeletedNames.from_names("emp-perf", names)
    assert len(tomb.lens) >= 5
    filler = ("컵을 닦고 상자를 옮긴 뒤 수량을 확인해요. 바닥을 쓸고 의자를 정리해요. " * 80)[:4000]
    payload = {"raw_input": filler, "context": {"a": filler + "1", "b": filler[:2000]},
               "steps": [filler[:500] + str(i) for i in range(10)]}
    import time
    started = time.perf_counter()
    assert tomb.hit(payload) is False
    elapsed = time.perf_counter() - started
    assert elapsed < 1.5, elapsed
    assert tomb.hit({"x": filler + "하늘보람이"}) is True


@pytest.mark.parametrize("text", [
    "김ㆍ민ㆍ지가 컵을 닦는다", "김ㅡ민ㅡ지가 컵을", "김ー민ー지가 컵", "김ｰ민ｰ지가 컵", "김ᆞ민ᆞ지가",
    "김ꞏ민ꞏ지", "김ˑ민ˑ지", "Jоhn Smіth이 컵을", "Jοhn이 컵", "Јohn 씨",
    "JОНN이", "Smithе", "Ѕmith",
])
def test_letter_separators_and_homoglyphs_are_masked(text):
    """라운드 3(major, n2_seps.py): 글자 사이 Lo/Lm 구분자(ㆍ U+318D, ㅡ U+3161, ー U+30FC …)와 키릴·그리스 유사
    문자("Jоhn")가 가리기와 게이트를 함께 빠져나갔다."""
    p = Pseudonymizer([("w1", ["김민지"]), ("w2", ["John Smith"])])
    assert p.leaked_workers({"x": text}) is not None, text
    out = p.mask(text)
    assert p.leaked_workers(out) is None, out
    assert "근로자 A" in out or "근로자 B" in out


def test_letter_separators_end_to_end(client, capture):
    token = _new_employer(client)
    _create_worker(client, token, "김민지")
    _create_worker(client, token, "John Smith")
    for text in ("김ㆍ민ㆍ지가 컵을 닦는다", "Jоhn Smіth이 컵을 닦는다", "Jοhn이 컵"):
        capture.calls.clear()
        r = client.post("/api/tasks", json={"raw_input": text}, headers=auth(token))
        assert r.status_code == 201, r.text
        sent = capture.calls[0][1]["raw_input"]
        assert "근로자 A" in sent or "근로자 B" in sent, sent


@pytest.mark.parametrize("bad", ["민(주방)", "민1", "민 B", "민.", "A B", "민 (주방)", "(민)", "민-2", "민 J"])
def test_one_char_core_names_are_rejected(client, bad):
    """라운드 3(major, n6_onechar.py): 괄호·숫자·한 글자 라틴 꼬리표·문장부호를 센 길이로 두 글자 검사를 통과해,
    핵심이 한 글자인 이름("민")이 가리기·게이트 어디에도 걸리지 않았다."""
    token = _new_employer(client)
    r = client.post("/api/workers", json={"display_name": bad}, headers=auth(token))
    assert r.status_code == 422, (bad, r.text)
    assert "두 글자 이상" in r.text
    wid = _create_worker(client, token, "김민지")
    r = client.patch(f"/api/workers/{wid}", json={"display_name": bad}, headers=auth(token))
    assert r.status_code == 422 and "두 글자 이상" in r.text


# (라운드 4-1 뒤 방침 변경) "Kim 민"은 사람들이 "민"으로 부를 수 있어 이제 거절한다(test_one_char_hangul_part_names_are_rejected).
@pytest.mark.parametrize("ok", ["Li.", "Li", "김민지(주방)", "민지 B", "Kim 민지", "O'Neil", "이수", "김 민지", "민지 김"])
def test_two_char_core_names_are_accepted(client, ok):
    token = _new_employer(client)
    r = client.post("/api/workers", json={"display_name": ok}, headers=auth(token))
    assert r.status_code == 201, (ok, r.text)


@pytest.mark.parametrize("legacy", ["민(주방)", "민1", "민 B", "민.", "민"])
@pytest.mark.parametrize("text,leaks", [
    ("민이 컵을 닦는다", True), ("민 씨가 컵을 닦는다", True), ("민아 와", True), ("민한테 줘", True),
    ("민씨가 와", True), ("(민) 확인", True), ("민원 처리를 해요", False), ("시민 공원", False), ("민속촌", False),
])
def test_legacy_one_char_core_names_block_alone_and_with_particles(legacy, text, leaks):
    """예전에 등록된 한 글자 핵심 이름은 단독 낱말이거나 조사·호칭이 붙은 자리를 가리고 게이트가 막는다."""
    p = Pseudonymizer([("w1", [legacy]), ("w2", ["박철수"])])
    assert (p.leaked_workers({"x": text}) is not None) is leaks, (legacy, text)
    out = p.mask(text)
    assert p.leaked_workers(out) is None, out
    if leaks:
        assert "근로자 A" in out
    else:
        assert out == text


def test_legacy_one_char_core_name_end_to_end(client, capture):
    token = _new_employer(client)
    wid = _create_worker(client, token, "김민지")
    with SessionLocal() as db:
        db.get(Worker, wid).display_name = "민(주방)"  # 검증이 생기기 전에 저장된 이름
        db.commit()
    assert client.get("/api/workers", headers=auth(token)).json()[0]["name_ambiguous"] is True
    for text in ("민이 컵을 닦는다", "민 씨가 컵을 닦는다"):
        capture.calls.clear()
        r = client.post("/api/tasks", json={"raw_input": text + ". 끝"}, headers=auth(token))
        assert r.status_code == 201, r.text
        assert capture.calls[0][1]["raw_input"].startswith("근로자 A"), capture.calls[0][1]


def test_name_inside_generic_word_worker_is_not_masked(client, capture, monkeypatch):
    """라운드 3(minor, n7_roza.py): 이름이 '로자'면 일반 낱말 '근로자'가 '근근로자 A'로 망가져 LLM에 갔고, LLM이 돌려준
    '근로자 휴게실'을 게이트가 막아 모든 단계가 폴백 그림이 됐다."""
    p = Pseudonymizer([("w1", ["로자"]), ("w2", ["근로"])])
    assert p.mask("근로자 휴게실을 닦는다") == "근로자 휴게실을 닦는다"
    assert p.leaked_workers("근로자 휴게실") is None
    assert p.mask("로자 씨가 근로자 휴게실을").startswith("근로자 A 씨가 근로자 휴게실")
    assert p.leaked_workers("근로 시간") is not None  # '근로자' 밖의 '근로'는 이름으로 본다(fail-closed)

    def dec(raw_input, context=None):
        capture.calls.append(("decompose", {"raw_input": raw_input, "context": context}))
        return {"task_title": "청소", "job": "", "steps": [
            {"order": 1, "sentence": "근로자 휴게실을 닦아요.", "action_type": "move", "symbol_query": ["휴게실"],
             "keywords": []}]}
    monkeypatch.setattr(ai_client, "decompose", dec)
    token = _new_employer(client)
    _create_worker(client, token, "로자")
    r = client.post("/api/tasks", json={"raw_input": "근로자 휴게실을 닦는다"}, headers=auth(token))
    assert r.status_code == 201, r.text
    assert capture.calls[0][1]["raw_input"] == "근로자 휴게실을 닦는다"
    assert "map_symbols" in [k for k, _ in capture.calls]  # 게이트가 막지 않았다
    assert r.json()["steps"][0]["sentence"] == "근로자 휴게실을 닦아요."


def test_owner_alias_prefix_is_never_restored_to_a_worker():
    """라운드 3(major, t4.py): 사업주가 쓴 '근로자 Z A조'를 LLM이 '근로자 ZA조'로 붙이면 별칭 ZA를 받은 26번째 근로자
    실명으로 되돌아갔다."""
    sur = "김이박최정강조윤장임한오서신권황안송류홍전고문양손배백허"
    names = [s + "도윤" for s in sur][:30]
    p = Pseudonymizer(names)
    m = p.mask_obj({"a": "근로자 Z A조는 쉬고 " + ", ".join(names)})
    for variant in ("근로자 ZA조", "근로자 zA조", "근로자 ＺA조"):
        out = p.unmask_obj({"a": m["a"].replace("근로자 Z A조", variant)})["a"]
        # 사업주 글은 그대로이고, 앞 25명은 자기 이름으로 돌아온다.
        assert out.startswith(variant + "는 쉬고 " + ", ".join(names[:25]) + ", "), out
        # 'Z…' 별칭(26번째부터)은 사업주 글 'Z'로 시작해 어느 쪽인지 알 수 없으므로 되돌리지 않는다 — 별칭 꼴로 남을
        # 뿐 다른 근로자 실명으로 바뀌지 않는다.
        tail = out.split("는 쉬고 ", 1)[1].split(", ")[25:]
        assert all(piece.startswith("근로자 Z") for piece in tail), tail


def test_unordered_unmask_uses_registered_form():
    """라운드 3(minor, t2.py): 문장별 unmask·칸 순서가 바뀐 응답에서 같은 사람의 다른 꼴(띄어쓰기)로 되돌렸다."""
    p = Pseudonymizer(["김민지"])
    masked = p.mask("김 민지 씨가 컵을 들고, 김민지가 닦아요")
    assert masked == "근로자 A 씨가 컵을 들고, 근로자 A가 닦아요"
    assert p.unmask(masked) == "김 민지 씨가 컵을 들고, 김민지가 닦아요"  # 같은 글 그대로면 자리마다 되돌린다
    assert p.unmask("근로자 A가 닦아요") == "김민지가 닦아요"
    q = Pseudonymizer(["김민지"])
    m = q.mask_obj({"a": "김 민 지 씨가 컵을", "b": "김민지가 닦아요"})
    swapped = {"a": m["b"], "b": m["a"]}
    # 칸 순서가 바뀌어도 별칭 앞뒤 글로 자리를 알아봐 각 자리의 원래 꼴로 되돌린다.
    assert q.unmask_obj(swapped, ordered=False) == {"a": "김민지가 닦아요", "b": "김 민 지 씨가 컵을"}
    assert q.unmask_obj(swapped) == {"a": "김민지가 닦아요", "b": "김 민 지 씨가 컵을"}
    # LLM이 문장을 새로 써 앞뒤 글로도 알 수 없으면 등록 이름에 가장 가까운 꼴을 쓴다.
    assert q.unmask_obj({"a": "근로자 A에게 묻기"}, ordered=False) == {"a": "김민지에게 묻기"}


def test_tts_gate_keeps_names_away_from_google(client, capture, monkeypatch, tmp_path):
    """라운드 3: Google TTS에는 실명이 든 문장이 그대로 갔다. 현재 이름·삭제된 이름이 있으면 합성하지 않고
    (tts_audio_url 없음) 근로자 화면이 브라우저 음성합성으로 읽는다."""
    import main
    import tts
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path))
    tts._reset_state()
    sent_to_google = []

    def fake_google(text, out_path):
        sent_to_google.append(text)
        out_path.write_bytes(b"mp3")
    monkeypatch.setattr(tts, "_synthesize_google", fake_google)
    monkeypatch.setattr(main, "synthesize_tts", tts.synthesize_tts)
    token = _new_employer(client)
    _create_worker(client, token, "김민지")
    gone = _create_worker(client, token, "최유리")
    r = client.post("/api/tasks", json={"raw_input": "김민지가 상자를 옮긴다"}, headers=auth(token))
    assert r.status_code == 201, r.text
    task = r.json()
    assert task["steps"][0]["tts_audio_url"] is None and task["steps"][1]["tts_audio_url"]
    assert sent_to_google == ["수량을 확인하세요."]
    assert client.delete(f"/api/workers/{gone}", headers=auth(token)).status_code == 200
    r = client.post(f"/api/tasks/{task['id']}/steps", json={"sentence": "유리한테 컵을 받아요"}, headers=auth(token))
    assert r.status_code == 201 and r.json()["steps"][-1]["tts_audio_url"] is None
    step = task["steps"][1]
    r = client.patch(f"/api/tasks/{task['id']}/steps/{step['id']}", json={"sentence": "민지 씨가 컵을 닦아요"},
                     headers=auth(token))
    assert r.json()["tts_audio_url"] is None
    assert client.post(f"/api/tasks/{task['id']}/publish", headers=auth(token)).status_code == 200
    assert sent_to_google == ["수량을 확인하세요."]


@pytest.mark.parametrize("registered,text", [
    ("로자", "ᄅ ᅩ ᄌ ᅡ의 컵"), ("정하늘", "ᄌ ᅥ ᆼ ᄒ ᅡ ᄂ ᅳ ᆯ씨 컵"), ("이서연", "ᄋ\xa0ᅵ\xa0ᄉ\xa0ᅥ\xa0ᄋ\xa0ᅧ\xa0ᆫ에게 컵"),
    ("김민지", "ㅁㅣㄴㅈㅣ가 컵을"), ("김민지", "-".join(unicodedata.normalize("NFD", "김민지")) + "가"),
    ("김민지", "미ㄴ지야"), ("정하늘", "하ㄴㅡㄹ이"), ("김민지", "김ㅡ민ㅡ지가"),
])
def test_split_jamo_names_are_recomposed(registered, text):
    """라운드 3 재실행(n3_fuzz의 TTS 기록)에서 찾음: NFD로 푼 자모 사이에 공백·문장부호를 넣거나 호환 자모로 풀어 쓰면
    NFC가 합치지 못해 가리기·게이트·TTS 게이트가 모두 놓쳤다. 비교 사본에서 낱자모를 음절로 다시 묶는다."""
    p = Pseudonymizer([("w1", [registered]), ("w2", ["박철수"])])
    assert p.leaked_workers({"x": text}) == ["w1"], text
    assert p.speech_blocked(text) == "name"
    out = p.mask(text)
    assert out.startswith("근로자 A") and p.leaked_workers(out) is None, out
    assert p.unmask(out) == clean_text(text)
    tomb = DeletedNames.from_names("emp-jamo", [registered])
    assert tomb.hit(text)


def test_jamo_recomposition_keeps_ordinary_text():
    p = Pseudonymizer([("w1", ["김민지"])])
    for text in ("좋아요ㅋㅋ 컵을 닦아요", "ㅇㅇ 알겠어요", "ㅡㅡ 다시 해요", "ㄱ자 모양으로 놓아요"):
        assert p.leaked_workers(text) is None, text
        assert p.mask(text) == text


@pytest.mark.parametrize("registered,text", [
    ("김민지", "오늘 민지ㅋㅋ 컵을 닦아요."), ("김민지", "김민지ㅎㅎ 컵"), ("김민지", "민지ㅋ컵을 닦아요"),
    ("김민지", "민지ㄱㄱ"), ("김민지", "민지ㅇㅇ 알겠어요"), ("최유리", "유리ㅋㅋㅋ 왔어요"),
    ("김민지", "ㅁㅣㄴㅈㅣㅋㅋ 컵"), ("김민지", "ㅁㅣㄴㅈㅣㅋ컵"), ("정하늘", "하ㄴㅡㄹ이ㅋㅋ"),
])
def test_name_followed_by_jamo_laughter_is_masked(registered, text):
    """라운드 3 재현 스크립트 u1.py 재실행에서 찾음: 낱자모를 음절로 다시 묶는 규칙이 이름 뒤의 'ㅋㅋ'·'ㅎㅎ'를 받침으로
    붙여("민지ㅋㅋ" → "민짘ᄏ") 이름이 비교 사본에서 사라졌다. 받침으로 붙일지 애매한 자리는 두 갈래로 모두 본다."""
    p = Pseudonymizer([("w1", [registered]), ("w2", ["박철수"])])
    assert p.leaked_workers({"x": text}) == ["w1"], text
    assert p.speech_blocked(text) == "name"
    out = p.mask(text)
    assert "근로자 A" in out and p.leaked_workers(out) is None, out
    assert p.unmask(out) == clean_text(text)
    assert DeletedNames.from_names("emp-jamo2", [registered]).hit(text)


# --- 5차 검증 라운드 4-1 (독립 검증 1회차, c516323 기준) ----------------------------------------------
#
# 재현 스크립트: scratchpad/fuzz_0.2/r4_1_0(u0·e1·o1·o2·p1~p3), r4_1_1(s3_variants·s4_core_perf·s5_tts),
# r4_1_2(s2~s6·s7b·s11·s12). 누출 103건(그리스 대문자 유사 문자, 빠진 구분자 글자, 동그라미 글자, 유사 문자 표의 빈칸,
# 한 글자 조각 이름 등록, 예전 한 글자 이름의 직함·붙여 쓰기) + 묘비 게이트 성능 + 마이그레이션 head 둘.

from privacy import deleted_name_keys, name_part_keys  # noqa: E402
from textnorm import name_core, single_hangul_part  # noqa: E402

_R41_GREEK = [("Mike Lee", "Μike가 컵을 닦는다."), ("John Smith", "JOΗN이 컵"), ("Anna Kim", "AΝΝA가 컵을 닦는다."),
              ("Yuri Park", "ΥURI 담당"), ("John Smith", "SΜITH 씨"), ("Mike Lee", "ΜIKE")]


@pytest.mark.parametrize("name,text", _R41_GREEK)
def test_r41_greek_capital_lookalikes_are_caught_current_and_deleted(name, text):
    """라운드 4-1(major): 그리스 대문자 Η·Μ·Ν·Υ를 소문자로 먼저 접어 η→n·μ→u·ν→v·υ→u가 됐다(fold('JOΗN')='jonn').
    이제 대소문자를 접기 전에 대문자 모양으로 본다."""
    p = Pseudonymizer([("w1", [name])])
    assert p.leaked_workers({"x": text}) is not None, text
    assert p.leaked_workers(p.mask(text)) is None
    assert DeletedNames.from_names("emp", [name]).hit({"x": text}), text
    assert p.speech_blocked(text) == "name"


_R41_SEPARATED = ["김一민一지", "김〮민〮지", "김〯민〯지", "김ㅣ민ㅣ지",
                  "김ᐧ민ᐧ지", "김丨민丨지", "김ǀ민ǀ지", "김〡민〡지",
                  "김ㄧ민ㄧ지", "김ﾡ민ﾡ지", "김ᆢ민ᆢ지", "김ꓸ민ꓸ지",
                  "김ᅵ민ᅵ지", "김꠰민꠰지", "김〆민〆지", "김ᐨ민ᐨ지",
                  "김ӏ민ӏ지", "김⼀민⼀지"]


@pytest.mark.parametrize("written", _R41_SEPARATED)
def test_r41_more_separator_letters_between_name_syllables(written):
    """라운드 4-1(major): 一·丨·ㄧ·〡·ǀ·ᐧ·ㅣ·한글 방점(Mc)·반각 자모·북인도 분수 기호 등을 이름 글자 사이에 넣으면
    가리기·두 게이트·TTS 게이트를 모두 빠져나갔다."""
    for sentence in (f"{written}가 컵을 닦는다.", f"{written} 씨 담당", f"{written[2:]}에게 컵"):
        p = Pseudonymizer([("w1", ["김민지"])])
        assert p.leaked_workers({"x": sentence}) is not None, sentence
        out = p.mask(sentence)
        assert p.leaked_workers(out) is None and "근로자 A" in out, out
        assert DeletedNames.from_names("emp", ["이서연", "김민지"]).hit(sentence), sentence
        assert p.speech_blocked(sentence) == "name", sentence


def test_r41_separator_drop_keeps_ordinary_text_and_aliases():
    """한글 사이 구분자를 지워도 라틴 글자·숫자(별칭 '근로자 A가', 숫자로만 구별되는 이름)는 남긴다."""
    assert fold("근로자 A가 와요") == "근로자a가와요"
    many = Pseudonymizer([("a", ["알바1호"]), ("b", ["알바2호"])])
    assert many.mask("알바1호, 알바2호") == "근로자 A, 근로자 B"
    assert Pseudonymizer(["김민지"]).leaked_workers({"x": "김 씨가 민원을 지켜요"}) is None


_R41_CONFUSABLE = [
    ("Anna Lee", "AɴɴA 담당 설거지"), ("Anna Lee", "ꓮnna 담당"), ("Anna Lee", "Ꭺnna 담당"), ("Anna Lee", "Aոոa 담당"),
    ("Anna Lee", "Ⓐⓝⓝⓐ 담당 설거지"), ("Anna Lee", "⒜⒩⒩⒜ 담당"), ("Anna Kowalski", "Kⲟwalski 씨"),
    ("Anna Kowalski", "Kowaʟski 씨"), ("Maria Lopez", "Maꭇia carries cups."), ("Maria Lopez", "Iopez 담당"),
    ("Maria Lopez", "rnaria 담당"), ("John Smith", "Smꓲth carries cups."), ("John Smith", "Srnith 담당"),
    ("John Smith", "Smӏth 담당"), ("John Smith", "ꮪmith 담당"), ("John Smith", "Ꭻohn 와요"), ("John Smith", "ꓙohn 와요"),
    ("John Smith", "ᴊohn 와요"), ("John Smith", "J0hn 와요"), ("Victor Han", "ѵictor이 컵을 닦는다"),
    ("Tom Ziegler", "ᴛom ᴢiegler"), ("Sam Mott", "ꜱam ᴍott"), ("Mia Ross", "Mꓲa 와요"), ("Ivan Petrov", "Ꭵvan 와요"),
    ("Owen Ko", "ⲟwen 와요"), ("Lisa Park", "Ɩisa 와요"), ("Lisa Park", "ǀisa 와요"),
]


@pytest.mark.parametrize("name,text", _R41_CONFUSABLE)
def test_r41_confusable_letters_are_caught_current_deleted_and_tts(name, text):
    """라운드 4-1(major/minor): 라틴 작은 대문자·체로키·리수·콥트·아르메니아·동그라미/괄호 글자, i/l/I/1·rn/m
    혼동이 가리기와 묘비 게이트를 빠져나가 decompose·Google TTS로 갔다."""
    p = Pseudonymizer([("w1", [name])])
    assert p.leaked_workers({"x": text}) is not None, text
    out = p.mask(text)
    assert p.leaked_workers(out) is None and "근로자 A" in out, out
    assert DeletedNames.from_names("emp", [name]).hit({"x": text}), text
    assert p.speech_blocked(text) == "name"


def test_r41_circled_letter_name_key_matches_its_core():
    """라운드 4-1(major): 'Ⓐⓝⓝⓐ'로 등록하면 name_core는 'anna'인데 name_key는 ''라 평범한 'Anna'도 가리지 못했다."""
    assert name_key("Ⓐⓝⓝⓐ") == name_core("Ⓐⓝⓝⓐ") == "anna"
    assert Pseudonymizer(["Ⓐⓝⓝⓐ"]).mask("Anna 담당") == "근로자 A 담당"


def test_r41_rn_merge_is_a_separate_branch():
    """'rn' → 'm'을 기본 사본에서 합치면 'Mar Nelson'의 조각 키 'nelson'을 놓친다 — 따로 한 갈래로 본다."""
    p = Pseudonymizer([("w1", ["Nelson Kim"]), ("w2", ["Arnold Park"])])
    assert p.leaked_workers({"x": "Mar Nelson 담당"}) == ["w1"]
    assert p.leaked_workers({"x": "Amold 와요"}) == ["w2"]
    assert "amold" in name_part_keys("Arnold Park")


_R41_ONE_CHAR_PART = ["민 팀장", "민 언니", "민 둘째", "민 주방", "민-주방", "주방 민", "민AB", "민ab", "민ⓐⓑ", "민 xy",
                      "민 Jo", "Lee 민", "Kim 민", "민씨", "민님", "민팀장", "민 BB", "민 Bo", "민 Kim"]


@pytest.mark.parametrize("bad", _R41_ONE_CHAR_PART)
def test_r41_names_with_a_one_char_hangul_part_are_rejected(client, bad):
    """라운드 4-1(major, o1.py·o2.py): 핵심이 두 글자 이상이라 "민 팀장"·"민AB"·"Lee 민"이 등록됐고, 사람들이 부르는
    "민"은 가리기 키·묘비 어디에도 없어 "민이 컵을"이 그대로 AI·Google TTS로 나갔다."""
    assert single_hangul_part(bad) == "민", bad
    token = _new_employer(client)
    r = client.post("/api/workers", json={"display_name": bad}, headers=auth(token))
    assert r.status_code == 422, (bad, r.text)
    assert "한 글자 조각" in r.text
    wid = _create_worker(client, token, "김민지")
    r = client.patch(f"/api/workers/{wid}", json={"display_name": bad}, headers=auth(token))
    assert r.status_code == 422 and "한 글자 조각" in r.text


@pytest.mark.parametrize("ok", ["김 민지", "민지 김", "민 지호", "김민지", "김형", "이양", "민민", "Kim 민지", "김민지(주방)",
                                "응우옌 반 안"])
def test_r41_surname_plus_given_name_is_accepted(ok):
    assert single_hangul_part(ok) == "", ok


def test_r41_vietnamese_one_syllable_parts_are_accepted_and_masked(client, capture):
    """"응우옌 반 안"처럼 한 글자 조각이 따로 불리는 이름은 받되(두 글자 이상 조각이 있다), 그 한 글자("안")를
    단독·조사 결합 자리에서 가린다 — 베트남 이름은 끝 이름으로 부르는 일이 많다."""
    token = _new_employer(client)
    r = client.post("/api/workers", json={"display_name": "응우옌 반 안"}, headers=auth(token))
    assert r.status_code == 201 and r.json()["name_ambiguous"] is True
    capture.calls.clear()
    r = client.post("/api/tasks", json={"raw_input": "안이 컵을 닦아요. 반한테 줘요"}, headers=auth(token))
    assert r.status_code == 201, r.text
    sent = capture.calls[0][1]["raw_input"]
    assert sent.startswith("근로자 A이 컵을") and "근로자 B한테" in sent, sent
    assert DeletedNames.from_names("emp", ["응우옌 반 안"]).hit("안 씨가 와요")


_R41_LEGACY = ["민", "민(주방)", "민 B", "민1", "민 팀장", "민AB", "Lee 민"]
_R41_LEGACY_TEXTS = [
    ("민대리가 와요.", True), ("민과장님께 드려요.", True), ("민팀장이 와요.", True), ("민한테로 가요", True),
    ("민이랑같이 해요", True), ("민ㆍ컵 닦기", True), ("민ㆍ지호 씨가 청소", True), ("민ー 씨", True), ("민ㅡ 씨", True),
    ("민ᐧ씨", True), ("민1 씨", True), ("민B가 와요", True), ("민에게서도 받아요", True), ("민이 컵을 닦는다", True),
    ("민원 처리를 해요", False), ("시민 공원", False), ("민속촌", False), ("민들레를 심어요", False),
]


@pytest.mark.parametrize("legacy", _R41_LEGACY)
@pytest.mark.parametrize("text,leaks", _R41_LEGACY_TEXTS)
def test_r41_legacy_one_char_names_with_titles_glue_and_separators(legacy, text, leaks):
    """라운드 4-1(major, s4_core_perf.py·s11.py·s12.py): 예전 한 글자 이름이 목록에 없는 직함("민대리가")·끝의 조사
    ("민한테로")·붙여 쓴 다음 낱말("민이랑같이")·구분자 글자("민ㆍ지호")·숫자 꼬리표("민1 씨")와 함께 쓰이면 그대로 나갔다.
    "민원"·"민속촌"처럼 이름 자리가 아닌 낱말은 막지 않는다."""
    p = Pseudonymizer([("w1", [legacy]), ("w2", ["박지호"])])
    assert (p.leaked_workers({"x": text}) is not None) is leaks, (legacy, text)
    out = p.mask(text)
    assert p.leaked_workers(out) is None, out
    if leaks:
        assert "근로자 A" in out
    # 지운 예전 이름(묘비의 한 글자 키)도 같은 규칙이다.
    assert DeletedNames.from_names("emp", [legacy]).hit({"x": text}) is leaks, (legacy, text)


def test_r41_deleted_one_char_tombstone_keeps_ordinary_words():
    tomb = DeletedNames.from_names("emp", ["설"])
    assert tomb.hit("설ㆍ지호 씨가 청소") and tomb.hit("설대리가 와요") and tomb.hit("설한테로")
    assert not tomb.hit("설거지를 해요") and not tomb.hit("설탕을 넣어요")


def test_r41_legacy_one_char_part_name_end_to_end(client, capture):
    token = _new_employer(client)
    wid = _create_worker(client, token, "김민지")
    with SessionLocal() as db:
        db.get(Worker, wid).display_name = "민 팀장"  # 검증이 생기기 전에 저장된 이름
        db.commit()
    assert client.get("/api/workers", headers=auth(token)).json()[0]["name_ambiguous"] is True
    for text in ("민이 컵을 닦는다", "민대리가 컵을 닦는다", "민ㆍ지호 씨가 청소"):
        capture.calls.clear()
        r = client.post("/api/tasks", json={"raw_input": text + ". 끝"}, headers=auth(token))
        assert r.status_code == 201, r.text
        assert capture.calls[0][1]["raw_input"].startswith("근로자 A"), capture.calls[0][1]


def test_r41_tts_gate_blocks_new_bypasses(client, capture, monkeypatch, tmp_path):
    """라운드 4-1(s5_tts.py·e1.py): 그리스 대문자·구분자 글자·유사 문자로 쓴 현재·삭제된 이름이 Google TTS로 갔다.
    이제 합성하지 않고(tts_audio_url 없음) 근로자 화면이 브라우저 음성합성으로 읽는다."""
    import main
    import tts
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path))
    tts._reset_state()
    sent_to_google = []

    def fake_google(text, out_path):
        sent_to_google.append(text)
        out_path.write_bytes(b"mp3")
    monkeypatch.setattr(tts, "_synthesize_google", fake_google)
    monkeypatch.setattr(main, "synthesize_tts", tts.synthesize_tts)
    token = _new_employer(client)
    _create_worker(client, token, "김민지")
    _create_worker(client, token, "Mike Lee")
    _create_worker(client, token, "Lisa Park")
    gone = _create_worker(client, token, "최유리")
    assert client.delete(f"/api/workers/{gone}", headers=auth(token)).status_code == 200
    r = client.post("/api/tasks", json={"raw_input": "컵을 닦는다"}, headers=auth(token))
    assert r.status_code == 201
    task = r.json()
    google_before = list(sent_to_google)
    for sentence in ("Μike가 컵을 둔다", "김一민一지가 와요", "민ᐧ지가 와요", "ꓡisa 담당",
                     "유一리에게 줘요", "유ᐧ리한테", "Ɩisa 와요"):
        r = client.post(f"/api/tasks/{task['id']}/steps", json={"sentence": sentence}, headers=auth(token))
        assert r.status_code == 201, r.text
        assert r.json()["steps"][-1]["tts_audio_url"] is None, sentence
    assert sent_to_google == google_before


def test_r41_deleted_name_gate_is_fast_on_non_repeating_text_with_many_key_lengths():
    """라운드 4-1(minor, p1.py·s7b.py): 긴 라틴 이름 300개(키 길이 38종)를 지운 사업장에서 3만 자 코칭 페이로드 하나에
    20초, 직무 200개 플래그 계산에 166초가 걸렸다(키 길이 종류 × 글자 수번 HMAC). 반복되지 않는 글로 잰다 — 같은
    글자를 되풀이한 글은 캐시가 비용을 숨긴다."""
    import time
    rnd = random.Random(41)
    first = ["Alexander", "Maximilian", "Christopher", "Bartholomew", "Konstantin", "Evangeline", "Gwendolyn"]
    last = ["Hamilton", "Kowalczyk", "Vanderbilt", "Montgomery", "Abernathy", "Fitzgerald", "Rosenberg"]
    names = [f"{rnd.choice(first)}{'x' * rnd.randrange(0, 12)} {rnd.choice(last)}{'y' * rnd.randrange(0, 12)} "
             f"{rnd.choice(last)}" for _ in range(300)]
    tomb = DeletedNames.from_names("emp-perf", names)
    assert len(tomb.lens) >= 25
    syll = [chr(rnd.randrange(0xAC00, 0xD7A4)) for _ in range(30_000)]
    latin = "".join(rnd.choice("abcdefghjkmopqstuvwxyz ") for _ in range(10_000))
    payload = {"raw_input": "".join(syll[:2000]),
               "steps": ["".join(syll[i:i + 1400]) for i in range(2000, 30000, 1400)],
               "context": {"note": latin}}
    started = time.perf_counter()
    assert tomb.hit(payload) is False
    assert time.perf_counter() - started < 2.0
    assert tomb.hit({"x": latin + " " + names[7].upper()}) is True
    # 근로자 삭제 때 다시 매기는 플래그 계산(mentions_deleted)도 글 수에 비례해 끝난다.
    p = Pseudonymizer([("w1", ["김민지"])], deleted=tomb)
    started = time.perf_counter()
    for i in range(100):
        assert p.mentions_deleted("".join(syll[i * 250:i * 250 + 1300])) is False
    assert time.perf_counter() - started < 6.0


def test_r41_tombstone_rows_store_prefix_hmac_and_legacy_rows_still_match(client):
    """새 묘비 행은 앞 두 글자 HMAC(key_prefix)을 함께 남긴다. 그 컬럼이 없던 예전 행도 예전처럼 대조된다."""
    token = _new_employer(client)
    gone = _create_worker(client, token, "Maria Lopez")
    assert client.delete(f"/api/workers/{gone}", headers=auth(token)).status_code == 200
    with SessionLocal() as db:
        rows = db.execute(select(DeletedNameKey.key_len, DeletedNameKey.key_hmac, DeletedNameKey.key_prefix)).all()
    assert rows and all(r.key_prefix for r in rows if r.key_len >= 2)
    blob = " ".join(f"{r.key_hmac} {r.key_prefix}" for r in rows)
    assert "maria" not in blob.lower() and "lopez" not in blob.lower()
    legacy = DeletedNames("emp", [(n, h) for n, h, _ in DeletedNames.rows_for("emp", deleted_name_keys(["Maria Lopez"]))])
    assert legacy.hit("Iopez 담당") and not legacy.hit("컵을 닦아요")


def test_r41_second_delete_keeps_earlier_flags_and_adds_new_ones(client, capture):
    """삭제 때는 이번에 새로 생긴 묘비 키로만 꺼진 행을 본다(성능). 앞선 삭제의 플래그는 그대로 남는다."""
    token = _new_employer(client)
    a = _create_worker(client, token, "최유리")
    b = _create_worker(client, token, "박하나")
    t1 = client.post("/api/tasks", json={"raw_input": "최유리 씨가 컵을 닦아요"}, headers=auth(token)).json()
    t2 = client.post("/api/tasks", json={"raw_input": "박하나 씨가 상자를 접어요"}, headers=auth(token)).json()
    t3 = client.post("/api/tasks", json={"raw_input": "바닥을 쓸어요"}, headers=auth(token)).json()
    r = client.delete(f"/api/workers/{a}", headers=auth(token)).json()
    assert {m.get("task_id") for m in r["name_mentions"]} == {t1["id"]}
    r = client.delete(f"/api/workers/{b}", headers=auth(token)).json()
    assert {m.get("task_id") for m in r["name_mentions"]} == {t1["id"], t2["id"]}
    reviews = {t: client.get(f"/api/tasks/{t}", headers=auth(token)).json()["name_review"]
               for t in (t1["id"], t2["id"], t3["id"])}
    assert reviews == {t1["id"]: True, t2["id"]: True, t3["id"]: False}


def test_r41_migrations_have_a_single_head_after_dev_merge():
    """라운드 4-1(minor): dev의 0005_access_code_cipher와 이 브랜치의 0005가 둘 다 0004에서 갈라져 head가 둘이었다."""
    import db_migrate
    script = db_migrate._script()
    assert list(script.get_heads()) == ["0008_deleted_name_key_gen"]  # 라운드 4-3: 묘비 키 세대 컬럼
    chain = [r.revision for r in script.walk_revisions()]
    assert chain.index("0005_access_code_cipher") > chain.index("0006_worker_name_history")


# --- 5차 검증 라운드 4-2 (독립 검증 2회차, 1b8a206 기준) ----------------------------------------------
#
# 재현 스크립트: scratchpad/fuzz_0.2/r4_2_0(u1~u5·a1·a2), r4_2_1(s1~s13), r4_2_2(api_fuzz·rt·perf·delperf·rotate·
# samegiven). 누출 36건: 직함 목록에 없는 낱말이 붙은 한 글자 이름("민 파트장"), 획·막대 라틴 글자(Đ·Ł·Ø·Ħ·Ɉ),
# 보충 평면 둘러싼 라틴 글자(🅐·🅰·🇦), 목록에 없는 조사가 붙은 예전 한 글자 이름("민에겐"), 위첨자 구분자(º·ª),
# 시크릿 교체 뒤 묘비 fail-open, 남은 근로자 이름 조각을 품은 삭제 이름("박나라" 대 최나라).

from textnorm import latin_base, single_hangul_parts  # noqa: E402

_R42_ONE_CHAR_TITLES = ["민 파트장", "민 바리스타", "민 인턴", "민 캐셔", "민 점원", "민 신입", "민 조리사", "민 아르바이트",
                        "민 반장님", "민 주니어", "민 홀서빙", "민쌤", "ㅁ ㅣ ㄴ 팀장", "민 파트타이머", "민 부매니저",
                        "민 시니어", "민 월수금"]


@pytest.mark.parametrize("bad", _R42_ONE_CHAR_TITLES)
def test_r42_one_char_names_with_unlisted_titles_are_rejected(client, bad):
    """라운드 4-2(major, u5.py·a1.py): 직함을 목록(DESCRIPTOR_WORDS)으로 맞히다 보니 "민 파트장"·"민 인턴"·"민쌤"이
    등록됐고, 한 글자 "민"이 가림 키·묘비 어디에도 없어 "민이 컵을"이 AI·Google TTS로 그대로 나갔다."""
    assert single_hangul_part(bad) == "민", bad
    assert "민" in single_hangul_parts(bad), bad
    token = _new_employer(client)
    r = client.post("/api/workers", json={"display_name": bad}, headers=auth(token))
    assert r.status_code == 422 and "한 글자 조각" in r.text, (bad, r.text)
    wid = _create_worker(client, token, "김민지")
    r = client.patch(f"/api/workers/{wid}", json={"display_name": bad}, headers=auth(token))
    assert r.status_code == 422, (bad, r.text)


@pytest.mark.parametrize("name", ["민 새벽", "민 안경", "민 하하", "민군", "민양", "민형", "민 파트장", "민 인턴"])
@pytest.mark.parametrize("text", ["민이 컵을 닦아요.", "민한테 줘요.", "민 씨가 와요.", "민도 같이 해요.", "민대리가 와요"])
def test_r42_one_syllable_part_is_a_key_whatever_follows(name, text):
    """목록과 상관없이 한 음절 한글 조각은 한 글자 키다(예전에 저장됐거나 이름일 수도 있어 받아 준 이름 포함).
    현재 이름은 가리고, 지운 뒤에는 묘비가 막고, Google TTS로는 보내지 않는다."""
    p = Pseudonymizer([("w1", [name]), ("w2", ["박서연"])])
    out = p.mask_obj({"x": text})
    assert "민" not in out["x"].replace("근로자", ""), out
    assert p.leaked_workers(out) is None
    assert p.speech_blocked(text) == "name"
    q = Pseudonymizer([("w2", ["박서연"])], deleted=DeletedNames.from_names("emp-r42", [name]))
    assert q.deleted_name_hit(q.mask_obj({"x": text})), (name, text)
    assert q.speech_blocked(text) == "deleted-name"


@pytest.mark.parametrize("ok", ["김 민지", "민지 김", "민 지호", "박 지원", "김 새벽", "민 새벽", "민형", "이양", "응우옌 반 안",
                                "김민지", "Kim 민지"])
def test_r42_names_that_are_still_accepted(ok):
    """성 + 두 글자 이름, 이름일 수 있는 두 글자 낱말, 군·양·형으로 끝나는 두 글자 이름은 받는다."""
    assert single_hangul_part(ok) == "", ok


def test_r42_surname_with_non_given_word_keeps_the_surname_key_but_real_given_names_do_not():
    assert single_hangul_parts("김 민지") == [] and single_hangul_parts("민지 김") == []
    assert single_hangul_parts("민 새벽") == ["민"] and single_hangul_parts("민 파트장") == ["민"]
    # 흔한 낱말과 같은 앞 글자는 군·양·형 규칙으로 키를 만들지 않는다("이양" → '이'는 거의 모든 문장에 걸린다).
    assert single_hangul_parts("이양") == [] and single_hangul_parts("민군") == ["민"]


_R42_STROKE = [("Đức", "Duc가 컵을 닦아요."), ("Duc", "Đức가 컵을 닦아요."), ("Łukasz Nowak", "Lukasz가 닦아요."),
               ("Lukasz Nowak", "Łukasz가 닦아요."), ("Søren Berg", "Soren이 닦아요."), ("Soren Berg", "Søren이 닦아요."),
               ("Đặng Văn Đức", "Dang Van Duc 확인."), ("Nguyễn Văn Đức", "Duc에게 컵을 줘요."), ("Ħanna", "Hanna 담당"),
               ("John Smith", "Ɉohn에게"), ("John Smith", "ʝohn에게"), ("John Smith", "Jөhn에게"), ("John Smith", "Jɵhn에게"),
               ("John Smith", "Smiŧh에게"), ("Bjørn Ødegård", "Bjorn 담당"), ("Hoàng Đạt", "Dat한테"), ("Đào", "Dao가"),
               ("Æron Kim", "Aeron에게"), ("Þor Kim", "Thor에게"), ("Quinn Lee", "Quiᥒn에게"), ("Xavier Park", "Xaʌier에게")]


@pytest.mark.parametrize("name,text", _R42_STROKE)
def test_r42_stroke_and_bar_latin_letters_fold_to_base_letter(name, text):
    """라운드 4-2(major, u3·u4·s12·s13): Đ·Ł·Ø·Ħ·Ŧ·Ɉ 같은 획·막대 글자는 NFD로 분해되지 않아 등록 이름과 본문 철자가
    이 글자만 달라도 현재 이름·묘비·TTS 게이트를 모두 빠져나갔다. 등록 이름과 본문을 같은 규칙으로 접어 양쪽 방향이 맞는다."""
    p = Pseudonymizer([("w1", [name])])
    out = p.mask(text)
    assert out != clean_text(text) and p.leaked_workers(out) is None, (name, out)
    assert p.speech_blocked(text) == "name"
    q = Pseudonymizer([], deleted=DeletedNames.from_names("emp-r42", [name]))
    assert q.deleted_name_hit(q.mask_obj({"x": text})) and q.speech_blocked(text) == "deleted-name", (name, text)


def test_r42_partial_vietnamese_name_is_fully_masked():
    """'Nguyen Van Duc 확인.'이 '근로자 A Duc 확인.'으로 반만 가려졌다(등록 'Nguyễn Văn Đức')."""
    p = Pseudonymizer([("w1", ["Nguyễn Văn Đức"])])
    out = p.mask("Nguyen Van Duc 확인.")
    assert "duc" not in out.lower() and "nguyen" not in out.lower(), out


@pytest.mark.parametrize("ch,base", [("Đ", "d"), ("đ", "d"), ("Ł", "l"), ("ø", "o"), ("Ħ", "h"), ("ŧ", "t"), ("ƀ", "b"),
                                     ("ɨ", "i"), ("ʉ", "u"), ("ƶ", "z"), ("ɍ", "r"), ("Ɉ", "j"), ("ʝ", "j"), ("ƚ", "l"),
                                     ("ǥ", "g"), ("ɏ", "y"), ("ⱥ", "a"), ("ɇ", "e"), ("ꝋ", "o"), ("ɵ", "o"), ("ŋ", "n"),
                                     ("ɲ", "n"), ("ɫ", "l"), ("ɬ", "l"), ("ꞩ", "s"), ("ᴑ", "o"), ("ꝍ", "o"), ("æ", "ae"),
                                     ("œ", "oe"), ("þ", "th"), ("🅐", "a"), ("🅰", "a"), ("🇦", "a"), ("🄰", "a")])
def test_r42_latin_base_table(ch, base):
    assert latin_base(ch) == base
    assert fold(ch) == "".join({"i": "l"}.get(c, c) for c in base)


def test_r42_latin_base_leaves_other_letters_alone():
    # 결합 부호(COMBINING LATIN SMALL LETTER A)·뒤집힌 글자·한글·ASCII는 이 표로 바꾸지 않는다.
    for ch in ("ͣ", "ɐ", "ǝ", "ɹ", "가", "a", "1", "😀"):
        assert latin_base(ch) == "", ch
    assert fold("컵을 닦아요") == "컵을닦아요" and fold("José Müller") == "josemuller"


_R42_ENCLOSED = [("John", "🅹🅾🅷🅽이 컵을 닦아요."), ("John", "🅙🅞🅗🅝이 컵"), ("Anna", "🇦🇳🇳🇦가 와요"),
                 ("Xavier Kim", "X🅐vier 담당"), ("John Smith", "🆂🅼🅸🆃🅷 씨"), ("John", "🄹🄾🄷🄽 와요")]


@pytest.mark.parametrize("name,text", _R42_ENCLOSED)
def test_r42_enclosed_smp_latin_letters_are_folded(name, text):
    """라운드 4-2(major, u3.py·a1.py): 🅐(NEGATIVE CIRCLED)·🅰(NEGATIVE SQUARED)·🇦(REGIONAL INDICATOR)는 NFKC가 풀지
    않고 범주가 So라 기호로 지워져, 이 글자로만 쓴 이름이 빈 문자열이 되어 모든 게이트를 지나갔다."""
    p = Pseudonymizer([("w1", [name])])
    out = p.mask(text)
    assert out != clean_text(text) and p.leaked_workers(out) is None, out
    assert p.speech_blocked(text) == "name"
    q = Pseudonymizer([], deleted=DeletedNames.from_names("emp-r42", [name]))
    assert q.deleted_name_hit({"x": text}) and q.speech_blocked(text) == "deleted-name"


_R42_LEGACY_TAILS = ["민에겐 컵을 주지 마세요.", "민조차 모르는 일이에요.", "민더러 닦으라고 하세요.", "민마저 와요.", "민뿐이에요",
                     "민보고 하래요", "민이여 와라", "민샘이 와요", "민ㅋㅋ", "민ㅎㅎ 컵", "민한텐 줘요", "민께선 와요",
                     "민이라도 해요", "민만큼 해요"]


@pytest.mark.parametrize("legacy", ["민", "민(주방)", "민 B"])
@pytest.mark.parametrize("text", _R42_LEGACY_TAILS)
def test_r42_legacy_one_char_name_with_more_particles(legacy, text):
    """라운드 4-2(major, s9_legacy1·s10_legacy_e2e): 예전 한 글자 이름 뒤에 목록에 없는 조사·호칭(에겐·더러·보고·조차·
    마저·뿐·이여·샘)이나 낱자모 웃음(ㅋㅋ)이 오면 현재 이름·묘비·TTS 게이트를 모두 빠져나갔다."""
    cur = Pseudonymizer([("w1", [legacy]), ("w2", ["박서준"])])
    out = cur.mask_obj({"x": text})["x"]
    assert out.startswith("근로자 A"), (legacy, out)
    assert cur.speech_blocked(text) == "name"
    dl = Pseudonymizer([("w2", ["박서준"])], deleted=DeletedNames.from_names("emp-r42", [legacy]))
    assert dl.deleted_name_hit(dl.mask_obj({"x": text})) and dl.speech_blocked(text) == "deleted-name"


@pytest.mark.parametrize("text", ["민원 처리", "민트 시럽", "민첩하게", "국민 컵", "주민 센터", "민속 그림", "민들레"])
def test_r42_legacy_one_char_name_keeps_ordinary_words(text):
    cur = Pseudonymizer([("w1", ["민"])])
    dl = Pseudonymizer([], deleted=DeletedNames.from_names("emp-r42", ["민"]))
    assert cur.speech_blocked(text) is None and dl.speech_blocked(text) is None, text


def test_r42_legacy_one_char_name_end_to_end(client, capture):
    """s10_legacy_e2e.py: DB에 남은 예전 이름 '민'과 '민에겐 컵을 주지 마세요.' — 분해 페이로드에 그대로 갔다."""
    token = _new_employer(client)
    wid = _create_worker(client, token, "김민지")
    with SessionLocal() as db:
        db.get(Worker, wid).display_name = "민"
        db.commit()
    for text in ("민에겐 컵을 주지 마세요.", "민조차 모르는 일이에요.", "민더러 닦으라고 하세요."):
        capture.calls.clear()
        r = client.post("/api/tasks", json={"raw_input": text}, headers=auth(token))
        assert r.status_code == 201, r.text
        assert capture.calls[0][1]["raw_input"].startswith("근로자 A"), capture.calls[0][1]
    r = client.delete(f"/api/workers/{wid}", headers=auth(token))
    assert r.status_code == 200 and r.json()["name_mentions"], r.json()
    capture.calls.clear()
    r = client.post("/api/tasks", json={"raw_input": "민에겐 컵을 주지 마세요."}, headers=auth(token))
    assert r.status_code == 422 and capture.calls == []


@pytest.mark.parametrize("text", ["유º리에게 컵을 줘요.", "유ª리에게 줘요", "유ᵃ리한테", "민0지가 와요", "민o지가 와요",
                                  "민x지 담당", "민12지가 와요", "민123지", "민ㅈl 담당", "민ㅈ1 담당", "민ㅈ| 담당"])
def test_r42_superscript_and_ascii_insertions_between_syllables_are_caught_by_gates(text):
    """라운드 4-2(minor, u2.py·s11_variant_e2e.py): º·ª(Lo, NFKC → o·a)와 음절 사이 ASCII 글자·숫자("민0지"), 초성 뒤
    l·1·|(모음 ㅣ 대신)가 이름 비교를 끊었다. 게이트 갈래(fold_variants(gate=True))가 이 꼴도 본다."""
    names = [("w1", ["최유리"]), ("w2", ["김민지"])]
    p = Pseudonymizer(names)
    sent = p.mask_obj({"x": text})
    assert p.leaked_workers(sent) is not None or sent["x"] != clean_text(text), (text, sent)
    assert p.speech_blocked(text) == "name", text
    q = Pseudonymizer([], deleted=DeletedNames.from_names("emp-r42", ["최유리", "김민지"]))
    assert q.deleted_name_hit(q.mask_obj({"x": text})) and q.speech_blocked(text) == "deleted-name", text


def test_r42_ascii_insertion_branch_is_not_used_for_masking():
    """음절 사이 ASCII를 지운 갈래는 가리기에 쓰지 않는다 — '알바2호'가 다른 근로자 '알바1호'의 조각 키('알바호')와
    맞아 엉뚱한 사람 별칭으로 바뀌면 되돌릴 때 다른 사람 실명이 저장된다."""
    p = Pseudonymizer([("w1", ["알바1호"]), ("w2", ["알바2호"])])
    out = p.mask("알바2호가 와요")
    assert out == "근로자 A가 와요", out  # 별칭 글자는 처음 쓸 때 정한다 — 알바2호의 별칭
    assert p.unmask(out) == "알바2호가 와요"
    assert p.leaked_workers(out) is None
    # 별칭·라틴 꼬리표가 든 평범한 글은 그대로 지나간다.
    assert Pseudonymizer([("w1", ["김민지"])]).leaked_workers("근로자 A가 B조 컵을 닦아요") is None


def test_r42_tts_gate_blocks_round_42_bypasses(client, capture, monkeypatch, tmp_path):
    """a1.py·s13_stroke_e2e.py: 획 글자·둘러싼 글자·한 글자 조각으로 쓴 이름이 Google TTS로 갔다."""
    import main
    import tts
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path))
    tts._reset_state()
    sent_to_google = []

    def fake_google(text, out_path):
        sent_to_google.append(text)
        out_path.write_bytes(b"mp3")
    monkeypatch.setattr(tts, "_synthesize_google", fake_google)
    monkeypatch.setattr(main, "synthesize_tts", tts.synthesize_tts)
    token = _new_employer(client)
    _create_worker(client, token, "Đức Nguyen")
    _create_worker(client, token, "John Park")
    _create_worker(client, token, "민 새벽")
    gone = _create_worker(client, token, "Søren Berg")
    assert client.delete(f"/api/workers/{gone}", headers=auth(token)).status_code == 200
    task = client.post("/api/tasks", json={"raw_input": "컵을 닦는다"}, headers=auth(token)).json()
    before = list(sent_to_google)
    for sentence in ("Duc가 컵을 둔다", "🅹🅾🅷🅽이 와요", "민이 컵을 닦아요", "Soren한테 줘요"):
        r = client.post(f"/api/tasks/{task['id']}/steps", json={"sentence": sentence}, headers=auth(token))
        assert r.status_code == 201, r.text
        assert r.json()["steps"][-1]["tts_audio_url"] is None, sentence
    for s in sent_to_google[len(before):]:
        assert fold("Duc") not in fold(s) and fold("john") not in fold(s) and "민" not in s and "soren" not in fold(s), s


def test_r42_deleted_name_containing_a_current_given_name_is_flagged(client, capture):
    """라운드 4-2(minor, samegiven.py): 박나라를 지우고 최나라가 남으면 '나라'가 먼저 최나라 별칭으로 가려져 묘비가
    '박나라'를 못 봤다 — needs_review가 켜지지 않았고 '박근로자 A가'·검색어 '박'이 AI로 갔다."""
    token = _new_employer(client)
    gone = _create_worker(client, token, "박나라")
    _create_worker(client, token, "최나라")
    task = client.post("/api/tasks", json={"raw_input": "박나라가 하나씩 셉니다. 상자를 접어요."}, headers=auth(token)).json()
    r = client.delete(f"/api/workers/{gone}", headers=auth(token)).json()
    assert {m.get("task_id") for m in r["name_mentions"]} == {task["id"]}
    assert client.get(f"/api/tasks/{task['id']}", headers=auth(token)).json()["name_review"] is True
    capture.calls.clear()
    client.get(f"/api/dashboard/tasks/{task['id']}/coaching", headers=auth(token))
    client.post(f"/api/tasks/{task['id']}/steps", json={"sentence": "박나라한테 물어보세요."}, headers=auth(token))
    blob = json.dumps(capture.calls, ensure_ascii=False)
    assert "박근로자" not in blob and "나라" not in blob, blob
    # 남은 최나라의 이름은 평소처럼 가려 보낸다(묘비와 겹치는 '나라' 자리 안에 다 든다).
    capture.calls.clear()
    r = client.post("/api/tasks", json={"raw_input": "최나라가 컵을 닦아요. 끝"}, headers=auth(token))
    assert r.status_code == 201 and capture.calls[0][1]["raw_input"].startswith("근로자 A가"), capture.calls


def test_r42_overlapping_deleted_and_current_names_keep_old_behaviour():
    """삭제 이름이 현재 이름 자리 안에 들면 현재 이름으로 가려 보낸다(예전 판정 유지).

    라운드 4-3(a2_overlap)부터 '걸쳐만 있는' 자리("수민지" — 남은 '수민'과 삭제된 '민지')는 막는다: "유진아"(삭제된
    유진·남은 진아)와 모양이 같아 어느 사람 이름인지 알 수 없고, 남은 사람 이름으로 가리면 삭제 이름이 플래그 없이
    남은 사람 실명으로 되돌려졌다(test_r43_partial_overlap_with_deleted_name_blocks_and_flags)."""
    tomb = DeletedNames.from_names("emp-r42", ["민지"])
    assert Pseudonymizer([("k", ["수민"])], deleted=tomb).mentions_deleted("수민지 확인")
    assert not Pseudonymizer([("k", ["김민지"])], deleted=tomb).mentions_deleted("김민지가 와요")
    assert Pseudonymizer([("k", ["김민지"])], deleted=DeletedNames.from_names("emp-r42", ["박민지수"])
                         ).mentions_deleted("민지수가 와요")


def test_r42_review_flag_blocks_ai_and_tts_even_without_a_tombstone_match(client, capture, monkeypatch, tmp_path):
    """라운드 4-2(major, rotate.py): 플래그는 화면에 'AI 기능이 꺼져 있습니다'라고 띄우면서 AI·TTS를 막지 않았다(묘비
    대조에만 기댔다). 이제 플래그가 켜진 직무·단계는 묘비와 상관없이 그 글이 든 AI 요청과 Google TTS에서 빠진다."""
    import main
    import tts
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path))
    tts._reset_state()
    sent_to_google = []

    def fake_google(text, out_path):
        sent_to_google.append(text)
        out_path.write_bytes(b"mp3")
    monkeypatch.setattr(tts, "_synthesize_google", fake_google)
    monkeypatch.setattr(main, "synthesize_tts", tts.synthesize_tts)
    token = _new_employer(client)
    task = client.post("/api/tasks", json={"raw_input": "컵을 닦아요. 상자를 접어요."}, headers=auth(token)).json()
    step_id = task["steps"][0]["id"]
    with SessionLocal() as db:
        t = db.get(Task, task["id"])
        t.name_review_pending = True
        st = db.get(Step, step_id)
        st.name_review_pending = True
        st.tts_media_id = None
        db.commit()
    capture.calls.clear()
    sent_to_google.clear()
    client.get(f"/api/dashboard/tasks/{task['id']}/coaching", headers=auth(token))
    client.get(f"/api/tasks/{task['id']}/steps/{step_id}/symbol-candidates", headers=auth(token))
    r = client.post(f"/api/tasks/{task['id']}/steps", json={"sentence": "바닥을 쓸어요"}, headers=auth(token))
    assert r.status_code == 201
    assert capture.calls == [], capture.calls
    assert client.post(f"/api/tasks/{task['id']}/publish", headers=auth(token)).status_code == 200
    assert "컵을 닦아요." not in sent_to_google, sent_to_google
    out = client.get(f"/api/tasks/{task['id']}", headers=auth(token)).json()
    assert out["steps"][0]["tts_audio_url"] is None and out["name_review"] is True


def test_r42_secret_rotation_fails_closed_and_keeps_flags(client, capture, monkeypatch, tmp_path):
    """라운드 4-2(major, rotate.py): JOBCARD_SECRET를 바꾸면 묘비 HMAC이 맞지 않아 지운 근로자 이름('유리')이 코칭·
    그림 검색 페이로드와 Google TTS로 갔고, 글을 고치면 새 키로 플래그가 꺼졌다. 이제 묘비 키 세대 확인값(key_len=0)이
    어긋나면 그 사업장의 AI·TTS를 모두 막고(fail-closed), 플래그는 다시 계산하지 않는다."""
    import auth as auth_module
    import main
    import manage
    import tts
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path))
    tts._reset_state()
    sent_to_google = []

    def fake_google(text, out_path):
        sent_to_google.append(text)
        out_path.write_bytes(b"mp3")
    monkeypatch.setattr(tts, "_synthesize_google", fake_google)
    monkeypatch.setattr(main, "synthesize_tts", tts.synthesize_tts)
    login = f"rot-{uuid.uuid4().hex[:8]}"
    manage.create_employer(login, "", "키 교체", "correct-horse-1")

    def login_token():
        r = client.post("/api/auth/login", json={"login_id": login, "password": "correct-horse-1"})
        assert r.status_code == 200, r.text
        return r.json()["token"]
    token = login_token()
    gone = _create_worker(client, token, "최유리")
    _create_worker(client, token, "박서준")
    task = client.post("/api/tasks", json={"raw_input": "유리한테 컵을 받아요. 상자를 접어요."}, headers=auth(token)).json()
    other = client.post("/api/tasks", json={"raw_input": "바닥을 쓸어요. 끝"}, headers=auth(token)).json()
    assert client.delete(f"/api/workers/{gone}", headers=auth(token)).status_code == 200
    with SessionLocal() as db:
        checks = db.execute(select(DeletedNameKey.key_len, DeletedNameKey.key_prefix)
                            .where(DeletedNameKey.key_len == 0)).all()
    assert checks and all(c.key_prefix is None for c in checks)

    monkeypatch.setenv("JOBCARD_SECRET", "rotated-secret-" + "x" * 40)
    auth_module.reset_secret_cache()
    token = login_token()
    capture.calls.clear()
    sent_to_google.clear()
    client.get(f"/api/dashboard/tasks/{task['id']}/coaching", headers=auth(token))
    client.post(f"/api/tasks/{task['id']}/publish", headers=auth(token))
    client.post(f"/api/tasks/{task['id']}/steps", json={"sentence": "유리한테 말해요."}, headers=auth(token))
    # 플래그가 없는 다른 직무도 막힌다 — 이 사업장의 묘비를 대조할 수 없다.
    client.get(f"/api/dashboard/tasks/{other['id']}/coaching", headers=auth(token))
    r = client.post("/api/tasks", json={"raw_input": "유리한테 컵을 받아요. 끝"}, headers=auth(token))
    assert r.status_code == 422
    assert capture.calls == [], capture.calls
    assert not any("유리" in s for s in sent_to_google), sent_to_google
    # 글을 고쳐도 새 키로 플래그를 끄지 않는다.
    r = client.patch(f"/api/tasks/{task['id']}", json={"raw_input": "컵을 받아요."}, headers=auth(token))
    assert r.status_code == 200 and r.json()["name_review"] is True
    # 운영자가 낡은 묘비를 정리하면 AI가 돌아온다(플래그가 켜진 글은 사업주가 고칠 때까지 계속 빠진다).
    with SessionLocal() as db:
        assert manage.stale_deleted_name_employers(db)
    manage.forget_stale_deleted_names(dry_run=False)
    capture.calls.clear()
    client.get(f"/api/dashboard/tasks/{other['id']}/coaching", headers=auth(token))
    assert [c[0] for c in capture.calls] == ["coaching"]
    capture.calls.clear()
    client.get(f"/api/dashboard/tasks/{task['id']}/coaching", headers=auth(token))
    assert capture.calls == []


def test_r42_tombstone_keycheck_row_is_not_a_name_key():
    rows = [(0, DeletedNames.keycheck("emp-r42"), None)] + DeletedNames.rows_for("emp-r42", deleted_name_keys(["최유리"]))
    tomb = DeletedNames("emp-r42", rows)
    assert not tomb.stale and 0 not in tomb.lens
    assert tomb.hit("유리한테 줘요") and not tomb.hit("컵을 닦아요")
    stale = DeletedNames("emp-r42", [(0, "00" * 32, None)] + rows)
    assert stale.stale and stale.hit("컵을 닦아요") and not stale.hit("   ")


def test_r42_pre_mask_tombstone_check_is_fast_enough():
    """가리기 전 원문 묘비 대조(박나라 대 최나라)는 현재 이름이 맞은 글에서만 한 번 더 돈다 — 긴 글에서도 빠르다."""
    import time
    rnd = random.Random(42)
    current = [("w%d" % i, [f"{rnd.choice('김이박최정')}{chr(rnd.randrange(0xAC00, 0xD7A4))}{chr(rnd.randrange(0xAC00, 0xD7A4))}"])
               for i in range(200)]
    deleted = [f"Alexander{'x' * (i % 15)} Hamilton{'y' * (i % 11)}" for i in range(300)]
    p = Pseudonymizer(current, deleted=DeletedNames.from_names("emp-r42-perf", deleted))
    syll = "".join(chr(rnd.randrange(0xAC00, 0xD7A4)) for _ in range(28_000))
    text = syll + " " + current[5][1][0] + "가 컵을 닦아요"
    started = time.perf_counter()
    out = p.mask(text)
    assert time.perf_counter() - started < 3.0
    assert "근로자" in out


# --- 5차 검증 라운드 4-3 (독립 검증 3회차, 49a1937 기준) ----------------------------------------------
#
# 재현 스크립트: scratchpad/fuzz_0.2/r4_3_0(f10_oeja·f13_legacy), r4_3_1(a2_overlap·a4_variants),
# r4_3_2(rotate2). 누출 2건(외자 이름의 이름 글자, 시크릿 교체 뒤 지운 근로자 묘비가 forget에 지워짐), 별칭 복원 1건
# (삭제 이름과 남은 이름이 걸쳐 있음), minor 2건(5·$ 대체, forget 뒤 플래그).


def _google_spy(monkeypatch, tmp_path) -> list[str]:
    import main
    import tts
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path))
    tts._reset_state()
    sent: list[str] = []

    def fake_google(text, out_path):
        sent.append(text)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"mp3")
    monkeypatch.setattr(tts, "_synthesize_google", fake_google)
    monkeypatch.setattr(main, "synthesize_tts", tts.synthesize_tts)
    return sent


OEJA = [("김솔", "솔"), ("박뷁", "뷁"), ("이별", "별"), ("최휑", "휑"), ("김민", "민")]


def test_r43_oeja_given_char_is_a_single_key():
    from privacy import is_ambiguous_name
    from textnorm import oeja_given_parts, single_hangul_parts
    for name, given in OEJA:
        # 라운드 5-1: 외자 이름 글자는 넓은 한 글자 키(single_hangul_parts)가 아니라 좁은 자리 키(oeja_given_parts)다.
        assert given in oeja_given_parts(name) and given not in single_hangul_parts(name), name
        tomb = DeletedNames.from_names("emp-r43", [name])
        assert tomb.hit(f"{given}이가 상자를 옮긴다.") and tomb.hit(f"{given}아, 컵을 닦아."), name
    # 흔한 낱말·조사·호격 글자는 키로 두지 않는다(거의 모든 문장에 걸린다).
    assert single_hangul_parts("이수") == [] and single_hangul_parts("진아") == [] and single_hangul_parts("하나") == []
    # 사업주 화면 경고는 첫 글자가 성과 같은 흔한 두 글자 이름까지 띄우지 않는다.
    assert not is_ambiguous_name("서연") and not is_ambiguous_name("김솔")
    # 다른 낱말 속 글자는 가리지 않는다.
    p = Pseudonymizer([("w", ["김솔"])])
    assert p.mask("솔방울을 주워요.") == "솔방울을 주워요."
    assert "솔" not in p.mask("솔아, 컵을 닦아. 솔이가 상자를 옮긴다. 솔한테 줘.")


@pytest.mark.parametrize("name,given", OEJA)
def test_r43_oeja_name_does_not_reach_ai_or_google(client, capture, monkeypatch, tmp_path, name, given):
    """라운드 4-3(major, f10_oeja): 붙여 쓴 외자 이름("김솔")의 이름 글자('솔')가 가림 키에도 묘비에도 없어
    "솔아, 컵을 닦아"·"솔이가 옮긴다"가 decompose·map_symbols와 Google TTS로 그대로 나갔다(등록·삭제 모두)."""
    google = _google_spy(monkeypatch, tmp_path)
    token = _new_employer(client)
    wid = _create_worker(client, token, name)
    r = client.post("/api/tasks", json={"raw_input": f"{given}아, 컵을 닦아. {given}이가 상자를 옮긴다."},
                    headers=auth(token))
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    # 되돌린 결과(사업주 화면)는 원래 글이다.
    assert r.json()["steps"][0]["sentence"].startswith(f"{given}아"), r.json()["steps"]
    client.post(f"/api/tasks/{tid}/steps", json={"sentence": f"{given}이가 바닥을 쓸어요."}, headers=auth(token))
    client.post(f"/api/tasks/{tid}/publish", headers=auth(token))
    blob = json.dumps(capture.calls, ensure_ascii=False)
    assert f"{given}아" not in blob and f"{given}이가" not in blob, blob
    assert not any(given in s for s in google), google
    # 삭제 뒤에도 묘비가 이름 글자를 막는다.
    r = client.delete(f"/api/workers/{wid}", headers=auth(token)).json()
    assert {m.get("task_id") for m in r["name_mentions"]} == {tid}
    capture.calls.clear()
    google.clear()
    r = client.post("/api/tasks", json={"raw_input": f"{given}이가 상자를 옮긴다."}, headers=auth(token))
    assert r.status_code == 422
    client.post(f"/api/tasks/{tid}/steps", json={"sentence": f"{given}한테 물어봐요."}, headers=auth(token))
    blob = json.dumps(capture.calls, ensure_ascii=False)
    assert f"{given}이가" not in blob and f"{given}한테" not in blob, blob
    assert not any(given in s for s in google), google


def test_r43_legacy_oeja_name_in_db_is_masked(client, capture, monkeypatch, tmp_path):
    """라운드 4-3(f13_legacy): 기존 DB의 '김뷁'도 이름 글자 '뷁'이 5개 문장 모두 누출됐다."""
    google = _google_spy(monkeypatch, tmp_path)
    token = _new_employer(client)
    wid = _create_worker(client, token, "김민지")
    with SessionLocal() as db:
        db.get(Worker, wid).display_name = "김뷁"
        db.commit()
    texts = ["뷁아, 컵을 닦아.", "뷁이가 상자를 옮긴다.", "뷁한테 준다.", "뷁 씨가 와요.", "뷁이랑 같이 접어요."]
    r = client.post("/api/tasks", json={"raw_input": " ".join(texts)}, headers=auth(token))
    assert r.status_code == 201, r.text
    for t in texts:
        client.post(f"/api/tasks/{r.json()['id']}/steps", json={"sentence": t}, headers=auth(token))
    blob = json.dumps(capture.calls, ensure_ascii=False)
    assert "뷁" not in blob, blob
    assert not any("뷁" in s for s in google), google


OVERLAP = [("최유진", "박진아", "유진아, 컵 좀 닦아 줘."), ("이서연", "김연아", "서연아 컵을 닦아."),
           ("김수민", "이민아", "수민아 쟁반 들어."), ("박지민", "김민수", "지민수 씨에게 컵을.")]


@pytest.mark.parametrize("gone_name,kept_name,text", OVERLAP)
def test_r43_partial_overlap_with_deleted_name_blocks_and_flags(client, capture, monkeypatch, gone_name,
                                                                kept_name, text):
    """라운드 4-3(major, a2_overlap): 삭제된 최유진의 '유진'과 남은 박진아의 '진아'가 걸친 "유진아"를 남은 사람
    이름으로 가려, 플래그가 안 켜지고 '유근로자 A'가 AI로 갔으며 응답의 별칭이 남은 사람 실명('진아에게')으로
    되돌려 저장됐다. 이제 걸친 자리도 삭제된 이름으로 보고 막는다(needs_review)."""
    def echo(raw_input, context=None):
        capture.calls.append(("decompose", {"raw_input": raw_input, "context": context}))
        return {"task_title": "직무", "steps": [
            {"order": 1, "sentence": raw_input, "action_type": "move", "symbol_query": ["컵"], "keywords": []},
            {"order": 2, "sentence": "근로자 A에게 컵을 주세요.", "action_type": "move", "symbol_query": ["컵"],
             "keywords": []}]}
    monkeypatch.setattr(ai_client, "decompose", echo)
    token = _new_employer(client)
    gone = _create_worker(client, token, gone_name)
    _grant(client, token, gone)
    kept = _create_worker(client, token, kept_name)
    _grant(client, token, kept)
    task = client.post("/api/tasks", json={"raw_input": text}, headers=auth(token)).json()
    r = client.delete(f"/api/workers/{gone}", headers=auth(token)).json()
    assert {m.get("task_id") for m in r["name_mentions"]} == {task["id"]}
    assert client.get(f"/api/tasks/{task['id']}", headers=auth(token)).json()["name_review"] is True
    capture.calls.clear()
    r = client.post("/api/tasks", json={"raw_input": text}, headers=auth(token))
    assert r.status_code == 422
    assert capture.calls == [], capture.calls
    # 남은 사람의 이름만 쓴 글은 평소처럼 가려 보내고 되돌린다.
    r = client.post("/api/tasks", json={"raw_input": f"{kept_name}에게 컵을 줘요."}, headers=auth(token))
    assert r.status_code == 201 and kept_name not in json.dumps(capture.calls, ensure_ascii=False)
    assert r.json()["steps"][1]["sentence"] == f"{kept_name}에게 컵을 주세요."


def test_r43_s_like_digits_and_symbols_are_gated_not_masked():
    """라운드 4-3(minor, a4_variants): '5mith'·'$mith'가 삭제 이름·TTS 게이트를 빠져나갔다. 게이트 갈래에서만 s로 읽는다."""
    tomb = DeletedNames.from_names("emp-r43", ["John Smith"])
    for t in ("5mith에게 컵을 줘요.", "$mith에게 컵을 줘요.", "＄mith 씨", "５MITH"):
        assert tomb.hit(t), t
    assert not tomb.hit("컵 5개와 $3을 줘요.")
    p = Pseudonymizer([("w", ["John Smith"])])
    assert p.speech_blocked("5mith에게 컵을 줘요.") == "name"
    # 가리기에는 쓰지 않는다(오탐을 늘리지 않는다) — 대신 게이트가 막는다.
    assert p.mask("컵 5개") == "컵 5개"


def _rotation_employer(client, prefix: str):
    import manage
    login = f"{prefix}-{uuid.uuid4().hex[:8]}"
    manage.create_employer(login, "", "키 교체 4-3", "correct-horse-1")

    def login_token():
        r = client.post("/api/auth/login", json={"login_id": login, "password": "correct-horse-1"})
        assert r.status_code == 200, r.text
        return r.json()["token"]
    return login_token


def _rotate_secret(monkeypatch):
    import auth as auth_module
    monkeypatch.setenv("JOBCARD_SECRET", "rotated-secret-r43-" + "y" * 40)
    auth_module.reset_secret_cache()


def _fix_task_text(client, token, task_id):
    client.patch(f"/api/tasks/{task_id}", json={"raw_input": "컵을 받아요. 상자를 접어요."}, headers=auth(token))
    for s in client.get(f"/api/tasks/{task_id}", headers=auth(token)).json()["steps"]:
        client.patch(f"/api/tasks/{task_id}/steps/{s['id']}", json={"sentence": "컵을 받아요."}, headers=auth(token))


def test_r43_forget_stale_keeps_tombstones_made_after_rotation(client, capture, monkeypatch, tmp_path):
    """라운드 4-3(major, rotate2.py): 시크릿 교체 뒤에 지운 근로자의 묘비(새 시크릿의 정상 묘비)까지 forget이 지워,
    그 이름('Sofia'·'Petrova')이 decompose·map_symbols·search와 Google TTS로 그대로 나갔다. 이제 옛 세대 행만 지운다."""
    import manage
    google = _google_spy(monkeypatch, tmp_path)
    login_token = _rotation_employer(client, "rot43")
    token = login_token()
    old = _create_worker(client, token, "최유리")
    _grant(client, token, _create_worker(client, token, "박서준"))
    x = _create_worker(client, token, "Sofia Petrova")
    task = client.post("/api/tasks", json={"raw_input": "유리한테 컵을 받아요. 상자를 접어요."}, headers=auth(token)).json()
    assert client.delete(f"/api/workers/{old}", headers=auth(token)).status_code == 200
    _rotate_secret(monkeypatch)
    token = login_token()
    assert client.delete(f"/api/workers/{x}", headers=auth(token)).status_code == 200
    with SessionLocal() as db:
        emp_id = db.get(Task, task["id"]).employer_id
        gens = db.scalars(select(DeletedNameKey.key_gen).where(DeletedNameKey.employer_id == emp_id)).all()
    assert gens and all(gens) and len(set(gens)) == 2
    _fix_task_text(client, token, task["id"])
    manage.forget_stale_deleted_names(dry_run=False)
    with SessionLocal() as db:
        assert not manage.stale_deleted_name_employers(db)
        gens = db.scalars(select(DeletedNameKey.key_gen).where(DeletedNameKey.employer_id == emp_id)).all()
    assert gens and len(set(gens)) == 1
    capture.calls.clear()
    google.clear()
    r = client.post("/api/tasks", json={"raw_input": "Sofia가 컵을 닦아요. 상자를 접어요."}, headers=auth(token))
    assert r.status_code == 422
    client.post(f"/api/tasks/{task['id']}/steps", json={"sentence": "Petrova 씨에게 물어봐요."}, headers=auth(token))
    client.post("/api/aac/search", json={"query": "Sofia 컵"}, headers=auth(token))
    blob = json.dumps(capture.calls, ensure_ascii=False).lower()
    assert "sofia" not in blob and "petrova" not in blob, blob
    assert not any("Sofia" in g or "Petrova" in g for g in google), google
    # 이름 없는 새 글은 AI가 다시 켜진다(묘비가 더 낡지 않았다).
    capture.calls.clear()
    r = client.post("/api/tasks", json={"raw_input": "바닥을 쓸어요. 끝"}, headers=auth(token))
    assert r.status_code == 201 and [c[0] for c in capture.calls][:1] == ["decompose"], capture.calls


def test_r43_forget_keeps_flags_by_default_and_recompute_clears_fixed_text_only(client, capture, monkeypatch,
                                                                                tmp_path):
    """라운드 4-3(minor, rotate2.py): 교체 뒤 고친 글의 플래그가 forget 뒤에도 남았다. 기본은 그대로 둔다(fail-closed —
    옛 세대 묘비를 지우면 고치지 않은 글의 옛 이름을 알아볼 수 없다). --recompute-flags면 남은(지금 세대) 묘비로 다시
    계산한다 — 고친 글은 풀리고, 교체 뒤 지운 이름이 남은 글은 켜진 채 남는다."""
    import manage
    _google_spy(monkeypatch, tmp_path)
    login_token = _rotation_employer(client, "rot43b")
    token = login_token()
    old = _create_worker(client, token, "최유리")
    x = _create_worker(client, token, "Sofia Petrova")
    fixed = client.post("/api/tasks", json={"raw_input": "유리한테 컵을 받아요. 상자를 접어요."}, headers=auth(token)).json()
    kept = client.post("/api/tasks", json={"raw_input": "Sofia가 컵을 닦아요. 끝"}, headers=auth(token)).json()
    assert client.delete(f"/api/workers/{old}", headers=auth(token)).status_code == 200
    _rotate_secret(monkeypatch)
    token = login_token()
    assert client.delete(f"/api/workers/{x}", headers=auth(token)).status_code == 200
    _fix_task_text(client, token, fixed["id"])
    assert client.get(f"/api/tasks/{fixed['id']}", headers=auth(token)).json()["name_review"] is True
    manage.forget_stale_deleted_names(dry_run=False)
    assert client.get(f"/api/tasks/{fixed['id']}", headers=auth(token)).json()["name_review"] is True
    with SessionLocal() as db:
        emp_id = db.get(Task, fixed["id"]).employer_id
        released = manage._recompute_review_flags(db, emp_id)
        db.commit()
        media.release(db, released, unlink_tts=True)
    assert client.get(f"/api/tasks/{fixed['id']}", headers=auth(token)).json()["name_review"] is False
    assert client.get(f"/api/tasks/{kept['id']}", headers=auth(token)).json()["name_review"] is True


def test_r43_forget_with_recompute_flags_option(client, capture, monkeypatch, tmp_path):
    """--recompute-flags를 붙여 forget하면 같은 실행에서 고친 글의 플래그가 풀린다."""
    import manage
    _google_spy(monkeypatch, tmp_path)
    login_token = _rotation_employer(client, "rot43c")
    token = login_token()
    old = _create_worker(client, token, "최유리")
    task = client.post("/api/tasks", json={"raw_input": "유리한테 컵을 받아요. 상자를 접어요."}, headers=auth(token)).json()
    assert client.delete(f"/api/workers/{old}", headers=auth(token)).status_code == 200
    _rotate_secret(monkeypatch)
    token = login_token()
    _fix_task_text(client, token, task["id"])
    assert client.get(f"/api/tasks/{task['id']}", headers=auth(token)).json()["name_review"] is True
    manage.main(["forget-stale-deleted-names", "--recompute-flags"])
    assert client.get(f"/api/tasks/{task['id']}", headers=auth(token)).json()["name_review"] is False


def test_r43_key_gen_migration_backfills_single_generation(tmp_path):
    """0008: 확인값 행이 하나뿐인 사업장의 예전 행은 그 값으로 채우고, 둘 이상이면(이미 교체함) 비워 둔다."""
    from sqlalchemy import create_engine, text
    import db_migrate
    engine = create_engine(f"sqlite:///{tmp_path}/m.db")
    db_migrate.upgrade_to_head(engine)
    db_migrate.downgrade(engine, "0007_deleted_name_keys")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO employers (id, login_id, name, org_name, password_hash, workplace_code, "
                          "created_at) VALUES ('e1','a','a','a','x','C1', CURRENT_TIMESTAMP), "
                          "('e2','b','b','b','x','C2', CURRENT_TIMESTAMP)"))
        for i, (emp, kl, h) in enumerate([("e1", 0, "k1"), ("e1", 3, "h1"), ("e2", 0, "k2"), ("e2", 0, "k3"),
                                          ("e2", 3, "h2")]):
            conn.execute(text("INSERT INTO deleted_name_keys (id, employer_id, key_len, key_hmac, created_at) "
                              "VALUES (:i, :e, :l, :h, CURRENT_TIMESTAMP)"), {"i": f"r{i}", "e": emp, "l": kl, "h": h})
    db_migrate.upgrade_to_head(engine)
    with engine.connect() as conn:
        got = dict(conn.execute(text("SELECT key_hmac, key_gen FROM deleted_name_keys")).all())
    assert got == {"k1": "k1", "h1": "k1", "k2": None, "k3": None, "h2": None}
    assert db_migrate.is_at_head(engine)


# --- 5차 검증 라운드 5-1 (독립 검증 4회차, 0ab782e 기준) ----------------------------------------------
#
# 재현 스크립트: scratchpad/fuzz_0.2/r5_1_0(o1_oeja·o2_fp·o3_flag), r5_1_1(f1_current·f2_deleted·f3_register·
# f5_onechar·f6_endings), r5_1_2(p_delperf·p_lock·p_forms). major 3건(충돌 글자 외자 이름 누출, 외자 키 오탐·영구
# 차단, 지정사 말끝 누출), minor(첨자·수정 기호 구분자, 유사 문자 ϲ·Ⳑ·|, leetspeak, '김 Anna' 거절, 삭제 중 쓰기 잠금,
# 한자 이름의 성 뺀 이름).

def _r51_legacy_worker(client, token, name: str) -> str:
    """기존 DB에 이미 있는 이름(지금 규칙이면 거절되거나 다르게 저장될 이름)을 흉내낸다."""
    wid = _create_worker(client, token, "뿕쀪")
    with SessionLocal() as db:
        db.get(Worker, wid).display_name = name
        db.commit()
    return wid


def _r51_name_leaked(g: str, blob: str) -> bool:
    """외자 이름 글자 g가 사람을 부르는 꼴(호격·지소사·호칭·사람 조사)로 blob에 남았는지."""
    return re.search(rf"(?<![가-힣A-Za-z]){g}(?:아|야|이[가-힣]| ?씨| ?님|한테|에게)", blob) is not None


def _r51_oeja_given(name: str) -> str:
    from textnorm import oeja_given_parts
    return oeja_given_parts(name)[0]


R51_COLLISION_OEJA = [("김한", "한"), ("이수", "수"), ("박우", "우"), ("정도", "도")]


def _r51_forms(g: str) -> list[str]:
    voc = "야" if (ord(g) - 0xAC00) % 28 == 0 else "아"
    return [f"{g}{voc}, 컵을 닦아.", f"{g}이가 상자를 옮긴다.", f"{g} 씨가 옮긴다.", f"{g}님 확인해요.",
            f"{g}한테 준다.", f"{g}이랑 같이 해요.", f"{g}{voc}! 이리 와."]


@pytest.mark.parametrize("mode", ["current", "deleted", "legacy"])
@pytest.mark.parametrize("name,g", R51_COLLISION_OEJA)
def test_r51_collision_oeja_names_are_masked_in_person_spots(client, capture, monkeypatch, tmp_path, mode, name, g):
    """라운드 5-1(major, o1_oeja): 이름 글자가 흔한 낱말 글자인 외자 이름(김한·이수·박우·정도)은 키를 아예 만들지 않아
    "한아, 컵을 닦아"·"한이가"·"한 씨가"·"한님"이 등록·삭제·기존 DB 모두 decompose·map_symbols·search_aac·Google TTS로
    그대로 나갔다. 좁은 자리(호격·지소사·호칭·사람 조사)에서는 가리거나 막는다."""
    google = _google_spy(monkeypatch, tmp_path)
    token = _new_employer(client)
    wid = _r51_legacy_worker(client, token, name) if mode == "legacy" else _create_worker(client, token, name)
    _create_worker(client, token, "박서준")
    base = client.post("/api/tasks", json={"raw_input": "컵을 닦는다. 상자를 접는다."}, headers=auth(token)).json()
    if mode == "deleted":
        assert client.delete(f"/api/workers/{wid}", headers=auth(token)).status_code == 200
    capture.calls.clear()
    google.clear()
    for raw in _r51_forms(g):
        client.post("/api/tasks", json={"raw_input": raw}, headers=auth(token))
        client.post(f"/api/tasks/{base['id']}/steps", json={"sentence": raw}, headers=auth(token))
        client.post("/api/aac/search", json={"query": raw}, headers=auth(token))
    client.post(f"/api/tasks/{base['id']}/publish", headers=auth(token))
    blob = capture.dump()
    assert not _r51_name_leaked(g, blob), blob
    assert not any(_r51_name_leaked(g, s) for s in google), google


R51_FP = [("하늘", "장갑은 늘 끼어요. 늘 손을 씻어요."), ("주원", "원을 그리며 닦아요. 원 모양으로 접어요."),
          ("박선", "선을 따라 접어요. 선에 맞춰 붙여요."), ("은비", "비 오는 날은 우산을 접어요."),
          ("김솔", "솔로 바닥을 닦아요. 솔은 걸어 두세요."), ("이별", "별 모양 스티커를 붙여요."),
          ("박해", "먼저 해야 해요. 해가 지면 문을 닫아요.")]


@pytest.mark.parametrize("name,text", R51_FP)
def test_r51_oeja_key_does_not_mask_common_words(client, capture, name, text):
    """라운드 5-1(major, o2_fp·o3_flag): 외자 이름 규칙이 성 없이 등록한 흔한 두 글자 이름(하늘 → '늘', 주원 → '원')에도
    키를 만들어, 등록 중에는 "근로자 A을 따라 접어요"처럼 뜻을 잃은 채 AI로 갔고(48문장 중 46), 삭제 뒤에는 묘비 때문에
    "늘 손을 씻어요"가 영구히 422가 되고 기존 직무에 needs_review가 잘못 켜졌다. 단독 낱말·한 글자 조사 꼴은 보지 않는다."""
    token = _new_employer(client)
    wid = _create_worker(client, token, name)
    p = Pseudonymizer([("w", [name])])
    assert p.mask(text) == text, p.mask(text)
    task = client.post("/api/tasks", json={"raw_input": text}, headers=auth(token))
    assert task.status_code == 201, task.text
    assert "근로자" not in capture.dump(), capture.dump()
    r = client.delete(f"/api/workers/{wid}", headers=auth(token)).json()
    assert r["name_mentions"] == [], r
    assert client.get(f"/api/tasks/{task.json()['id']}", headers=auth(token)).json()["name_review"] is False
    capture.calls.clear()
    assert client.post("/api/tasks", json={"raw_input": text}, headers=auth(token)).status_code == 201
    client.post(f"/api/tasks/{task.json()['id']}/steps", json={"sentence": text}, headers=auth(token))
    assert len(capture.calls) >= 2, capture.calls  # decompose + add_step의 AI 호출이 꺼지지 않았다
    # 사람을 부르는 꼴은 삭제 뒤에도 계속 막힌다.
    g = _r51_oeja_given(name)
    assert client.post("/api/tasks", json={"raw_input": f"{g}이가 상자를 옮긴다."}, headers=auth(token)).status_code == 422
    assert client.post("/api/tasks", json={"raw_input": f"{g} 씨, 컵을 닦아요."}, headers=auth(token)).status_code == 422


def test_r51_oeja_tombstone_rows_carry_their_kind():
    """외자 이름 글자 묘비는 종류 태그를 넣은 HMAC(길이 1)으로 남아, 넓은 한 글자 규칙과 섞이지 않는다."""
    from auth import deleted_name_hasher
    from privacy import is_oeja_key, plain_key
    keys = deleted_name_keys(["하늘"])
    oeja = [k for k in keys if is_oeja_key(k)]
    assert [plain_key(k) for k in oeja] == ["늘"] and "늘" not in keys
    rows = DeletedNames.rows_for("emp-r51", keys)
    digest = deleted_name_hasher("emp-r51")
    assert (1, digest(oeja[0]).hex(), None) in rows
    assert all(h != digest("늘").hex() for _, h, _ in rows)
    tomb = DeletedNames("emp-r51", rows)
    assert not tomb.hit("늘 손을 씻어요.") and not tomb.hit("늘을 봐요")
    assert tomb.hit("늘아, 컵을 닦아.") and tomb.hit("늘이가 와요") and tomb.hit("늘 씨가 와요")


R51_ENDINGS = ["이죠", "이니", "인데", "이라서", "이면", "이라고", "이란", "이래요", "이라면", "인지", "입니다", "이에요",
               "예요", "이었다", "이야", "이랑", "이지만", "이거든", "이네요", "이구나", "이잖아", "일까", "일 때", "인가",
               "인가요", "이래", "이라니", "이라도", "이던", "인", "일", "임", "이므로", "이니까", "이어서", "이었는데",
               "이에게", "의", "이시고", "님께서", "씨께", "이란테", "이네", "이지", "이고", "이며", "이와"]
# 외자 이름 글자(좁은 자리 규칙)는 명사 뒤에 흔한 '의'와 이 이름에 붙을 수 없는 '예요'는 이름 자리로 보지 않는다.
R51_OEJA_UNMASKED_ENDINGS = {"의", "예요"}


@pytest.mark.parametrize("ending", R51_ENDINGS)
def test_r51_copula_endings_after_one_char_names(ending):
    """라운드 5-1(major, f6_endings·f5_onechar): 외자 이름 글자('김솔'의 '솔', '박뷁'의 '뷁')와 기존 DB의 한 글자 이름
    ('민', '솔(주방)', '뷁 B') 뒤에 지정사·연결 어미(이면·인데·이라서·일까·입니다 …)가 붙으면 47가지 중 28가지가 AI·Google
    TTS로 나갔다(등록·삭제 모두). 지정사 '이'와 받침 줄임(인·일·임·입)은 뒤에 무엇이 오든 이름 자리로 본다."""
    cases = [("김솔", "솔", True), ("박뷁", "뷁", True), ("민", "민", False), ("솔(주방)", "솔", False),
             ("뷁 B", "뷁", False)]
    for name, ch, oeja in cases:
        text = f"{ch}{ending} 컵을 줘요."
        expect = not (oeja and ending in R51_OEJA_UNMASKED_ENDINGS)
        p = Pseudonymizer([("w", [name])])
        masked = p.mask(text)
        assert (not masked.startswith(ch)) == expect, (name, text, masked)
        assert bool(p.matcher.leaks(text)) == expect, (name, text)
        assert DeletedNames.from_names("emp-r51e", [name]).hit(text) == expect, (name, text)


def test_r51_copula_endings_end_to_end(client, capture, monkeypatch, tmp_path):
    """f6_endings 경로 그대로: aac/search와 단계 추가(map_symbols·Google TTS) — 등록·삭제 모두."""
    google = _google_spy(monkeypatch, tmp_path)
    for delete in (False, True):
        token = _new_employer(client)
        wid = _create_worker(client, token, "김솔")
        if delete:
            client.delete(f"/api/workers/{wid}", headers=auth(token))
        tid = client.post("/api/tasks", json={"raw_input": "컵을 닦아요."}, headers=auth(token)).json()["id"]
        capture.calls.clear()
        google.clear()
        for e in R51_ENDINGS:
            if e in R51_OEJA_UNMASKED_ENDINGS:
                continue
            txt = f"솔{e} 컵을 줘요."
            client.post("/api/aac/search", json={"query": txt}, headers=auth(token))
            client.post(f"/api/tasks/{tid}/steps", json={"sentence": txt, "action_type": "move"}, headers=auth(token))
        blob = capture.dump()
        assert not re.search(r"(?<![가-힣])솔(?:이|인|일|임|입|님|씨)", blob), blob
        assert not any("솔" in s for s in google), google


R51_MARKS = [("John Smith", "Sʰmith이에게 컵을 줘요."), ("John", "Jᴬohn씨"), ("Minji Park", "Mⱽinji하고"),
             ("Zoe Lee", "Z¹oe 확인"), ("Anna Kim", "Aºnna 와요"), ("John", "Jʰohn에게")]


@pytest.mark.parametrize("name,text", R51_MARKS)
def test_r51_modifier_and_superscript_separators_between_latin_letters(name, text):
    """라운드 5-1(minor, f1·f2): 라틴 이름 글자 사이의 수정 기호 글자(ʰ ᴬ ⱽ)·위 첨자 숫자(¹)·서수(º)가 NFKC로 글자가
    되어 현재 이름 게이트·묘비 게이트를 모두 빠져나갔다. 게이트 갈래에서 구분자로 보고 지운다."""
    p = Pseudonymizer([("w", [name])])
    assert p.matcher.leaks(text), text
    assert DeletedNames.from_names("emp-r51m", [name]).hit(text), text
    assert p.speech_blocked(text) == "name"


def test_r51_superscript_next_to_one_char_name_is_a_boundary():
    """f5_onechar: 한 글자 이름 옆의 ¹·ʰ가 낱말 글자로 세어 '"¹민¹이 컵을 줘요.'의 '민'이 나갔다."""
    for legacy, ch, text in [("민", "민", '"¹민¹이 컵을 줘요.'), ("뷁 B", "뷁", "ʰ뷁ʰ 와요"), ("민", "민", "¹민 씨가 와요")]:
        p = Pseudonymizer([("w", [legacy])])
        assert ch not in p.mask(text), p.mask(text)
        assert DeletedNames.from_names("emp-r51s", [legacy]).hit(text), text


def test_r51_confusables_lunate_sigma_coptic_l_and_bar():
    """라운드 5-1(minor): ϲ(U+03F2)가 NFKC → ς → σ → o로 접혀 "Petroviϲ"가 petrovlo가 됐고, 콥트 Ⳑ는 표에 없었고,
    라틴 글자 사이의 '|'는 기호로 지워져 "Mü|ler"가 muler가 됐다."""
    assert fold("Petroviϲ") == fold("Petrovic") and fold("PETROVIϹ") == fold("Petrovic")
    assert fold("Ⳑukasz") == fold("Lukasz") and fold("ⳑukasz") == fold("Lukasz")
    for name, text in [("Ivan Petrovic", "Petroviϲ가 컵을 줘요."), ("Lukasz Nowak", "Ⳑukasz에겐"),
                       ("Anna Müller", "Mü|ler을 불러요")]:
        p = Pseudonymizer([("w", [name])])
        assert p.matcher.leaks(text), text
        assert DeletedNames.from_names("emp-r51c", [name]).hit(text), text


def test_r51_leetspeak_in_gate_only():
    """라운드 5-1(minor): 5·$ 말고 4·@ → a, 3 → e, 7 → t, ! → i도 게이트 갈래에서 읽는다. 가리기는 그대로 둔다."""
    for name, text in [("Anna Kim", "4nna가 와요"), ("Ahmed Ali", "Mr. 4hmed처럼 컵을 줘요."), ("Ahmed Ali", "Ahm3d"),
                       ("John Smith", "Smi7h 씨"), ("Minji Park", "M!nji한테"), ("Anna Kim", "@nna 담당")]:
        p = Pseudonymizer([("w", [name])])
        assert p.matcher.leaks(text), text
        assert DeletedNames.from_names("emp-r51l", [name]).hit(text), text
    p = Pseudonymizer([("w", ["Anna Kim"])])
    assert p.mask("컵 3개, 상자 4개를 7시까지 옮겨요!") == "컵 3개, 상자 4개를 7시까지 옮겨요!"
    assert not p.matcher.leaks("컵 3개, 상자 4개를 7시까지 옮겨요!")


@pytest.mark.parametrize("name", ["김 Anna", "박Anna", "Anna 박", "이 Sofia"])
def test_r51_korean_surname_with_latin_given_name_is_accepted(client, capture, name):
    """라운드 5-1(minor, f3_register): '김 Anna'·'박Anna'·'Anna 박'이 '한 글자 조각' 오류로 거절됐다('Lee 수진'은 받으면서).
    한글 성 + 라틴 이름은 받고, 라틴 이름이 가림 키가 된다."""
    token = _new_employer(client)
    _create_worker(client, token, name)
    latin = re.search(r"[A-Za-z]+", name).group(0)
    client.post("/api/aac/search", json={"query": f"{latin}가 컵을 줘요."}, headers=auth(token))
    assert latin not in capture.dump(), capture.dump()


@pytest.mark.parametrize("bad", ["Lee 민", "Kim 민", "민 Jo", "민AB", "민 Kim", "민 ABC"])
def test_r51_roman_surname_or_tag_with_one_char_hangul_still_rejected(client, bad):
    token = _new_employer(client)
    r = client.post("/api/workers", json={"display_name": bad}, headers=auth(token))
    assert r.status_code == 422, (bad, r.text)


def test_r51_cjk_given_name_key():
    """라운드 5-1(minor, p_forms): 한자 이름 '李明浩'의 성 뺀 이름 '明浩'가 가림 키·묘비에 없었다."""
    p = Pseudonymizer([("w", ["李明浩"])])
    assert "明浩" not in p.mask("明浩가 컵을 닦아요.")
    assert DeletedNames.from_names("emp-r51k", ["李明浩"]).hit("明浩에게 줘요")
    assert given_name_keys("李明浩") == ["明浩"]


def test_r51_oeja_ambiguous_warning_for_common_forms():
    """흔한 말 꼴("해야"·"나이")과 겹치는 외자 이름은 화면에 경고한다(그 꼴은 가리지 않는다)."""
    from privacy import is_ambiguous_name
    assert is_ambiguous_name("박해") and is_ambiguous_name("김나") and is_ambiguous_name("최오")
    assert not is_ambiguous_name("김솔") and not is_ambiguous_name("김한") and not is_ambiguous_name("서연")


def test_r51_deleted_oeja_next_to_current_name_is_blocked():
    """'솔이민지가'(지운 김솔, 남은 김민지): 가린 뒤 별칭 자리에서 글이 끊겨 '솔이'가 낱말 끝처럼 보여도 막는다."""
    p = Pseudonymizer([("w", ["김민지"])], deleted=DeletedNames.from_names("emp-r51n", ["김솔"]))
    assert p.mentions_deleted("솔이민지가 컵을 닦아요.")
    assert not p.mentions_deleted("민지가 컵을 닦아요.")


def _r51_bulk_tasks(employer_id: str, n_tasks: int, n_steps: int, text_len: int) -> None:
    rnd = random.Random(7)
    words = ["컵을", "닦아요", "상자를", "접어요", "바닥을", "쓸어요", "물건을", "정리해요", "손을", "씻어요"]
    with SessionLocal() as db:
        for t in range(n_tasks):
            body = " ".join(rnd.choice(words) for _ in range(text_len // 4))[:text_len]
            task = Task(employer_id=employer_id, title=f"직무 {t}", raw_input=body)
            db.add(task)
            db.flush()
            for k in range(n_steps):
                db.add(Step(task_id=task.id, order_index=k, sentence=body[k * 50:k * 50 + 120] or "컵을 닦아요.",
                            symbol_query="컵,상자"))
        db.commit()


def test_r51_delete_worker_is_fast_and_does_not_hold_the_write_lock(client, monkeypatch):
    """라운드 5-1(minor, p_delperf·p_lock): 근로자를 지울 때 플래그 계산(모든 직무·단계를 현재 명단으로 가린 뒤 묘비 대조)을
    쓰기 잠금을 쥔 채(근로자 행을 지운 뒤) 해서, 직무 300개 사업장에서 삭제 한 번이 8~10초 걸렸고 그동안 다른 사업장의
    쓰기가 'database is locked'로 실패했다. 이제 쓰기 전에 읽기만으로 계산하고, 글자가 없는 글은 미리 거른다."""
    import time
    import main
    token = _new_employer(client)
    givens = ["민지", "서연", "도윤", "하준", "지호", "수아", "예린", "유진", "태오", "나래"]
    workers = [_create_worker(client, token, f"{s}{g}") for s, g in zip("김이박최정강조윤장임" * 3, givens * 3)]
    with SessionLocal() as db:
        employer_id = db.get(Worker, workers[0]).employer_id
    _r51_bulk_tasks(employer_id, n_tasks=150, n_steps=12, text_len=2000)
    seen: list[bool] = []
    real = main._flag_deleted_names

    def spy(db, *a, **kw):
        # 계산하는 동안 이 연결에 쓰기 트랜잭션이 열려 있지 않아야 한다(다른 연결의 쓰기를 막지 않는다).
        seen.append(db.connection().connection.driver_connection.in_transaction)
        return real(db, *a, **kw)
    monkeypatch.setattr(main, "_flag_deleted_names", spy)
    started = time.perf_counter()
    r = client.delete(f"/api/workers/{workers[3]}", headers=auth(token))
    elapsed = time.perf_counter() - started
    assert r.status_code == 200, r.text
    assert seen == [False], seen
    assert elapsed < 4.0, elapsed


def test_r51_delete_flags_still_found_after_prefilter(client, capture):
    """미리 거르기가 실제로 이름이 남은 글을 놓치지 않는다(조각·외자 이름 글자). 남은 사람 이름만 든 글은 켜지 않는다."""
    token = _new_employer(client)
    a = _create_worker(client, token, "최유진")
    _create_worker(client, token, "박진아")
    b = _create_worker(client, token, "김솔")
    t1 = client.post("/api/tasks", json={"raw_input": "유진이가 컵을 닦아요."}, headers=auth(token)).json()
    t2 = client.post("/api/tasks", json={"raw_input": "솔아, 상자를 접어요."}, headers=auth(token)).json()
    t3 = client.post("/api/tasks", json={"raw_input": "진아가 바닥을 쓸어요."}, headers=auth(token)).json()
    r1 = client.delete(f"/api/workers/{a}", headers=auth(token)).json()
    r2 = client.delete(f"/api/workers/{b}", headers=auth(token)).json()
    flagged = {m.get("task_id") for m in r1["name_mentions"] + r2["name_mentions"]}
    assert t1["id"] in flagged and t2["id"] in flagged and t3["id"] not in flagged, (r1, r2)
