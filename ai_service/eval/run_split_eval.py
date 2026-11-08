"""규칙 분해기 단계 나누기 평가 — '몇 단계로 나눴는가'와 '나눈 단계마다 맞는 그림이 붙는가'.

LLM 없이 도는 규칙 분해 경로(decompose._split_steps)를 잰다. GPT를 쓰지 않는 지금은 이 경로가
사용자가 실제로 받는 분해다.

실행:
    cd ai_service
    python -m eval.run_split_eval --gold <gold.json>              # 표 출력
    python -m eval.run_split_eval --gold <gold.json> --json out.json
    python -m eval.run_split_eval --gold <gold.json> --verbose    # 단계 수가 틀린 문항 목록
    python -m eval.run_split_eval --gold <gold.json> --sweep      # 나뉜 단계 기준값 고르기(dev 부분만)

정답 파일: [{uid, sentence, job, steps: [{text, gap, accept: [asset_id…]}]}]
    gap=false  그림이 있는 단계(accept에 정답 그림)
    gap=true   맞는 그림이 없는 단계(무엇을 자동 채택하든 오답)
    gap=null   그림 단계가 아닌 것(채점에서 뺀다)

(a) 단계 수 — 정확도와 혼동표(정답 1 → 예측 2 …). 비교 대상:
    legacy   c64ffc3의 _split_steps(문장부호·순서 접속어·'-고,' 쉼표만). 이 도구 안에만 둔다.
    new      지금 decompose._split_steps(절 경계 분할).
    new_no_manner  같은 것에서 방법·수단 동사 규칙(_MANNER_VERBS)만 끈 것 — 그 규칙의 값어치 측정용.
(b) 그림 매칭 — local_aac(문장만 질의 = 규칙 폴백 경로, 임베딩 off, 직무는 문항의 job).
    split    예측 단계 수가 정답과 같은 문항에서, 단계마다 고른 그림을 그 단계 정답과 비교한다.
             correct_auto(정답 자동 채택) / wrong_auto(오답 자동 채택) / handoff(사람에게 넘김).
             운영과 같이 raw_input(원문)을 맥락에 넣어 나뉜 단계 기준(local_aac._split_step_gate)이 걸린다.
    split_nogate  같은 단계를 raw_input 없이 검색한 것(나뉜 단계 기준 없음) — 그 기준의 값어치 측정용.
    unsplit  나누지 않은 원문을 한 번 검색해, 고른 그림이 어느 단계 정답에든 있으면 정답으로 친다
             (같은 문항 집합에서 비교한다).
    정밀도 = correct_auto / (correct_auto + wrong_auto).
    판정 수가 다르다 — unsplit은 문항당 1번, split은 단계마다 1번 판정한다. 그래서 건수와 함께
    판정당 오답률(wrong_auto / 판정 수)과 문항 단위를 같이 낸다. 문항 단위는 unsplit과 같은 잣대다:
    단계 중 하나라도 오답 채택이면 오답, 오답 없이 정답 채택이 하나라도 있으면 정답, 아니면 넘김.
    단계 전부가 정답 채택인 문항 수(all_correct)도 따로 센다.
    부분: dev(개발 — 나뉜 단계 기준값을 여기서만 골랐다) / held(골든·블라인드1, 고르는 데 안 쓴 나머지).

네트워크·LLM을 쓰지 않는다. 같은 커밋·같은 정답 파일이면 결과가 같다(결정적).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["AAC_EMBEDDINGS"] = "off"  # 임베딩 off 고정(키가 있어도 API를 부르지 않는다)

import decompose  # noqa: E402
from eval.run_match_eval import _expand_accept, _group_index  # noqa: E402
from local_aac import search_for_step_detailed  # noqa: E402


# --- c64ffc3의 분할기(비교 기준선). 운영 코드에는 남기지 않는다. -------------------------
def _split_steps_legacy(text: str) -> list[str]:
    """문장부호 → 순서 접속어 → '~고,'·'~뒤,' 쉼표 분할. c64ffc3 decompose._split_steps와 같다."""
    sentences = re.split(r"[.!?\n]+", text)
    conn_pattern = r"\s*(?:%s)[\s,]+" % "|".join(re.escape(c) for c in decompose._SEQ_CONNECTIVES)
    chunks: list[str] = []
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        for part in re.split(conn_pattern, sentence):
            part = part.strip()
            if part:
                chunks.extend(decompose._split_sequential(part))
    return chunks


SPLITTERS = {
    "legacy": _split_steps_legacy,
    "new": lambda text: decompose._split_steps(text),
    "new_no_manner": lambda text: decompose._split_steps(text, manner=False),
}


# --- 매칭 ---------------------------------------------------------------------------
_MATCH_CACHE: dict[tuple[str, str], dict] = {}


def match(text: str, job: str, raw: str | None = None) -> dict:
    """규칙 폴백 경로와 같은 질의(문장만, action_type 'other')로 그림을 고른다.
    raw(원문)를 주면 운영처럼 맥락의 raw_input에 넣는다 — 나뉜 단계면 나뉜 단계 기준이 걸린다."""
    key = (text, job, raw)
    if key not in _MATCH_CACHE:
        ctx = {"sentence": text, "action_type": "other"}
        if job:
            ctx["job"] = job
        if raw:
            ctx["raw_input"] = raw
        d = search_for_step_detailed([], ctx)
        chosen = d["match"]["asset_id"] if d["match"] else None
        top = d["candidates"][0]["asset_id"] if d["candidates"] else None
        _MATCH_CACHE[key] = {"chosen": chosen, "reason": d["reason"], "top": top}
    return _MATCH_CACHE[key]


def _judge(chosen: str | None, accept: set[str]) -> str:
    if chosen is None:
        return "handoff"
    return "correct_auto" if chosen in accept else "wrong_auto"


def _tally(outcomes: list[str]) -> dict:
    c = Counter(outcomes)
    acc = c["correct_auto"] + c["wrong_auto"]
    return {
        "n": len(outcomes),
        "correct_auto": c["correct_auto"],
        "wrong_auto": c["wrong_auto"],
        "handoff": c["handoff"],
        "precision": round(c["correct_auto"] / acc, 3) if acc else None,
        "wrong_per_decision": round(c["wrong_auto"] / len(outcomes), 3) if outcomes else None,
    }


def _item_outcome(outcomes: list[str]) -> str:
    """문항 단위(unsplit과 같은 잣대): 하나라도 오답 채택이면 wrong, 오답 없이 정답 채택이 있으면 correct."""
    if "wrong_auto" in outcomes:
        return "wrong_auto"
    if "correct_auto" in outcomes:
        return "correct_auto"
    return "handoff"


def _item_tally(per_item: list[list[str]]) -> dict:
    t = _tally([_item_outcome(o) for o in per_item])
    t["all_correct"] = sum(1 for o in per_item if o and all(x == "correct_auto" for x in o))
    return t


PARTS = {"all": None, "dev": ("dev",), "held": ("golden", "blind1")}
MATCH_MODES = ("split", "split_nogate")


def evaluate(gold: list[dict]) -> dict:
    id_to_group, group_to_ids = _group_index()

    def expand(ids):
        return _expand_accept(list(ids), id_to_group, group_to_ids)

    items = []
    for item in gold:
        steps = item["steps"]
        gold_n = len(steps)
        preds = {name: fn(item["sentence"]) for name, fn in SPLITTERS.items()}
        scored_steps = [s for s in steps if s.get("gap") is not None]
        union = expand(a for s in scored_steps for a in (s.get("accept") or []))
        row = {"uid": item["uid"], "job": item.get("job", ""), "sentence": item["sentence"],
               "gold_steps": [s["text"] for s in steps], "gold_n": gold_n, "pred": preds}
        # 원문 한 번 검색(나누지 않은 기준선). 그림 단계가 하나도 없으면 채점하지 않는다.
        if scored_steps:
            m = match(item["sentence"], item.get("job", ""))
            row["unsplit"] = {"chosen": m["chosen"], "reason": m["reason"],
                              "outcome": _judge(m["chosen"], union)}
        # 단계별 검색(단계 수가 맞을 때만 정렬해 채점한다).
        for mode in MATCH_MODES:
            row[mode] = {}
        for name, pred in preds.items():
            if len(pred) != gold_n:
                continue
            for mode in MATCH_MODES:
                per = []
                for text, g in zip(pred, steps):
                    if g.get("gap") is None:
                        continue
                    m = match(text, item.get("job", ""), item["sentence"] if mode == "split" else None)
                    acc = set() if g.get("gap") else expand(g.get("accept") or [])
                    per.append({"text": text, "gold": g["text"], "chosen": m["chosen"],
                                "reason": m["reason"], "outcome": _judge(m["chosen"], acc)})
                row[mode][name] = per
        items.append(row)

    report: dict = {"n_items": len(items), "counts": {}, "matching": {}}
    for name in SPLITTERS:
        conf = Counter((r["gold_n"], min(len(r["pred"][name]), 4)) for r in items)
        correct = sum(1 for r in items if len(r["pred"][name]) == r["gold_n"])
        single = [r for r in items if r["gold_n"] == 1]
        multi = [r for r in items if r["gold_n"] > 1]
        report["counts"][name] = {
            "accuracy": round(correct / len(items), 3) if items else 0.0,
            "correct": correct,
            "single_kept": sum(1 for r in single if len(r["pred"][name]) == 1),
            "single_total": len(single),
            "multi_exact": sum(1 for r in multi if len(r["pred"][name]) == r["gold_n"]),
            "multi_total": len(multi),
            "confusion": {f"{g}->{p}": n for (g, p), n in sorted(conf.items())},
        }
    # 예전이 한 단계로 지킨 한 동작 문장을 새 규칙이 쪼갠 수 vs 예전이 못 나눈 여러 동작 문장을 새 규칙이 맞춘 수
    for name in ("new", "new_no_manner"):
        broke = [r["uid"] for r in items if r["gold_n"] == 1 and len(r["pred"]["legacy"]) == 1
                 and len(r["pred"][name]) != 1]
        fixed = [r["uid"] for r in items if r["gold_n"] > 1 and len(r["pred"]["legacy"]) != r["gold_n"]
                 and len(r["pred"][name]) == r["gold_n"]]
        lost = [r["uid"] for r in items if len(r["pred"]["legacy"]) == r["gold_n"]
                and len(r["pred"][name]) != r["gold_n"]]
        report["counts"][name].update({"single_broken_vs_legacy": len(broke),
                                       "fixed_vs_legacy": len(fixed), "lost_vs_legacy": len(lost)})

    for name in SPLITTERS:
        out: dict = {}
        for part, prefixes in PARTS.items():
            agreed = [r for r in items if name in r["split"] and "unsplit" in r
                      and (prefixes is None or r["uid"].split(":")[0] in prefixes)]
            for scope, rows in (("all", agreed), ("multi", [r for r in agreed if r["gold_n"] > 1])):
                block = {"items": len(rows),
                         "unsplit": _tally([r["unsplit"]["outcome"] for r in rows])}
                for mode in MATCH_MODES:
                    block[mode] = _tally([s["outcome"] for r in rows for s in r[mode][name]])
                    block[mode + "_items"] = _item_tally([[s["outcome"] for s in r[mode][name]]
                                                          for r in rows])
                out[f"{part}/{scope}"] = block
        report["matching"][name] = out
    report["matching"]["unsplit_all"] = _tally([r["unsplit"]["outcome"] for r in items if "unsplit" in r])
    report["items"] = items
    return report


def _fmt(t: dict) -> str:
    p = "-" if t["precision"] is None else f"{t['precision']:.3f}"
    w = "-" if t["wrong_per_decision"] is None else f"{t['wrong_per_decision']:.3f}"
    return f"{t['n']:>4} {t['correct_auto']:>5} {t['wrong_auto']:>5} {t['handoff']:>5}  {p:>6}  {w:>6}"


def print_report(report: dict, verbose: bool = False) -> None:
    print(f"\n문항 {report['n_items']}개")
    print("\n(a) 단계 수")
    print(f"{'분할기':<15}{'정확도':>8}{'맞음':>6}{'1단계 유지':>12}{'여러 단계 정확':>14}{'한 동작 쪼갬*':>14}"
          f"{'고침*':>7}{'잃음*':>7}")
    for name, c in report["counts"].items():
        print(f"{name:<15}{c['accuracy']:>8.3f}{c['correct']:>6}"
              f"{c['single_kept']:>7}/{c['single_total']:<4}{c['multi_exact']:>9}/{c['multi_total']:<4}"
              f"{c.get('single_broken_vs_legacy', '-'):>14}{c.get('fixed_vs_legacy', '-'):>7}"
              f"{c.get('lost_vs_legacy', '-'):>7}")
    print("  * legacy 대비: 예전이 한 단계로 지킨 한 동작 문장을 쪼갠 수 / 예전이 틀린 문항을 맞춘 수 / 예전이 맞힌 문항을 틀린 수")
    print("\n  혼동표(정답 단계 수->예측 단계 수)")
    for name, c in report["counts"].items():
        print(f"  {name:<15}" + "  ".join(f"{k}:{v}" for k, v in c["confusion"].items()))

    print("\n(b) 그림 매칭 — 단계 수가 맞은 문항(gap=null 단계 제외). 판정당 오답 = 오답 / 판정 수")
    print("    단계별 = 단계마다 판정, 문항 단위 = 하나라도 오답이면 오답·오답 없이 정답 채택이 있으면 정답")
    labels = (("unsplit", "원문 한 번"), ("split", "단계별(나뉜 단계 기준)"),
              ("split_items", "  문항 단위"), ("split_nogate", "단계별(기준 없음)"),
              ("split_nogate_items", "  문항 단위"))
    for name in ("new",) + tuple(n for n in SPLITTERS if n not in ("new",)):
        print(f"\n  [{name}]{'':<26}{'n':>4} {'정답':>5} {'오답':>5} {'넘김':>5}  {'정밀도':>6}  {'판정당오답':>6}")
        for key, block in report["matching"][name].items():
            print(f"  {key} (문항 {block['items']})")
            for mode, label in labels:
                extra = f"  단계 전부 정답 {block[mode]['all_correct']}" if "all_correct" in block[mode] else ""
                print(f"    {label:<30}{_fmt(block[mode])}{extra}")
        if not verbose:
            break
    print(f"\n{'원문 한 번(전체 문항)':<34}{_fmt(report['matching']['unsplit_all'])}")

    if verbose:
        print("\n단계 수가 틀린 문항(new)")
        for r in report["items"]:
            if len(r["pred"]["new"]) != r["gold_n"]:
                print(f"  {r['gold_n']}->{len(r['pred']['new'])} {r['sentence']}  =>  {' | '.join(r['pred']['new'])}")
        print("\n오답 자동 채택(new 단계별)")
        for r in report["items"]:
            for s in r["split"].get("new", []):
                if s["outcome"] == "wrong_auto":
                    print(f"  {s['text']}  → {s['chosen']}   (정답 단계: {s['gold']})")


# --- 나뉜 단계 기준값 고르기 -----------------------------------------------------------
SWEEP_THRESHOLDS = (0.215, 0.23, 0.24, 0.26, 0.28, 0.30)
SWEEP_VERB_FREE = (0.30, 0.35, 0.40, 0.45, 9.0)   # 9.0 = 동사가 다르면 점수와 상관없이 넘김


def sweep(gold: list[dict], part: str = "dev") -> dict:
    """나뉜 단계 기준(점수 하한 T, 동사 예외 점수 H, 형제 중복 검사)을 part 부분의 여러 단계 문항에서만 훑는다.

    고르는 규칙(값을 보기 전에 정했다): 원문 한 번보다 오답이 많거나 정밀도가 낮은 설정은 뺀다. 남은 것 중
    (1) 오답 채택이 가장 적고 (2) 정답 채택이 가장 많고 (3) T가 낮고(점수 기준을 덜 바꾸고) (4) H가 높고
    (동사 예외가 좁고) (5) 형제 중복 검사를 켠 설정. 오답 그림이 넘김보다 해롭다는 서비스 원칙의 순서다.
    """
    id_to_group, group_to_ids = _group_index()
    prefixes = PARTS[part]
    items = []
    for item in gold:
        if prefixes is not None and item["uid"].split(":")[0] not in prefixes:
            continue
        pred = decompose._split_steps(item["sentence"])
        if len(item["steps"]) < 2 or len(pred) != len(item["steps"]):
            continue
        scored = [(t, g) for t, g in zip(pred, item["steps"]) if g.get("gap") is not None]
        if not scored:
            continue
        union = _expand_accept([a for _, g in scored for a in (g.get("accept") or [])],
                               id_to_group, group_to_ids)
        items.append((item, scored, union))
    base = _tally([_judge(match(it["sentence"], it.get("job", ""))["chosen"], union)
                   for it, _, union in items])
    keys = ("AAC_SPLIT_MATCH_THRESHOLD", "AAC_SPLIT_VERB_FREE_SCORE", "AAC_SPLIT_SIBLING_CHECK")
    saved = {k: os.environ.get(k) for k in keys}
    rows = []
    try:
        for sib in ("on", "off"):
            for t in SWEEP_THRESHOLDS:
                for h in SWEEP_VERB_FREE:
                    os.environ.update({keys[0]: str(t), keys[1]: str(h), keys[2]: sib})
                    _MATCH_CACHE.clear()
                    outs = []
                    for it, scored, _ in items:
                        for text, g in scored:
                            acc = set() if g.get("gap") else _expand_accept(list(g.get("accept") or []),
                                                                             id_to_group, group_to_ids)
                            outs.append(_judge(match(text, it.get("job", ""), it["sentence"])["chosen"], acc))
                    rows.append({"threshold": t, "verb_free": h, "sibling_check": sib, **_tally(outs)})
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        _MATCH_CACHE.clear()
    ok = [r for r in rows if r["wrong_auto"] <= base["wrong_auto"]
          and (r["precision"] or 0) >= (base["precision"] or 0)]
    chosen = min(ok, key=lambda r: (r["wrong_auto"], -r["correct_auto"], r["threshold"], -r["verb_free"],
                                    r["sibling_check"] != "on")) if ok else None
    return {"part": part, "items": len(items), "unsplit": base, "rows": rows, "chosen": chosen}


def print_sweep(res: dict) -> None:
    b = res["unsplit"]
    print(f"\n나뉜 단계 기준 훑기 — {res['part']} 부분 여러 단계 문항 {res['items']}개")
    print(f"  원문 한 번: 정답 {b['correct_auto']} / 오답 {b['wrong_auto']} / 정밀도 {b['precision']}")
    print(f"  {'형제검사':<6}{'T':>7}{'H':>6}{'정답':>6}{'오답':>6}{'넘김':>6}{'정밀도':>8}")
    for r in res["rows"]:
        p = "-" if r["precision"] is None else f"{r['precision']:.3f}"
        mark = "  <= 고름" if r is res["chosen"] or r == res["chosen"] else ""
        print(f"  {r['sibling_check']:<8}{r['threshold']:>7}{r['verb_free']:>6}{r['correct_auto']:>6}"
              f"{r['wrong_auto']:>6}{r['handoff']:>6}{p:>8}{mark}")


def main() -> None:
    ap = argparse.ArgumentParser(description="규칙 분해기 단계 나누기 평가")
    ap.add_argument("--gold", required=True, help="정답 파일(JSON 목록)")
    ap.add_argument("--json", help="결과 저장 경로")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--sweep", action="store_true", help="나뉜 단계 기준값을 dev 부분에서 훑고 고른다")
    args = ap.parse_args()
    gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
    if args.sweep:
        res = sweep(gold)
        print_sweep(res)
        if args.json:
            Path(args.json).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        return
    report = evaluate(gold)
    print_report(report, args.verbose)
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n결과 저장: {args.json}")


if __name__ == "__main__":
    main()
