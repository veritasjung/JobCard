"""규칙 분해기 단계 나누기 평가 — '몇 단계로 나눴는가'와 '나눈 단계마다 맞는 그림이 붙는가'.

LLM 없이 도는 규칙 분해 경로(decompose._split_steps)를 잰다. GPT를 쓰지 않는 지금은 이 경로가
사용자가 실제로 받는 분해다.

실행:
    cd ai_service
    python -m eval.run_split_eval --gold <gold.json>              # 표 출력
    python -m eval.run_split_eval --gold <gold.json> --json out.json
    python -m eval.run_split_eval --gold <gold.json> --verbose    # 단계 수가 틀린 문항 목록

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
    unsplit  나누지 않은 원문을 한 번 검색해, 고른 그림이 어느 단계 정답에든 있으면 정답으로 친다
             (같은 문항 집합에서 비교한다).
    정밀도 = correct_auto / (correct_auto + wrong_auto).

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


def match(text: str, job: str) -> dict:
    """규칙 폴백 경로와 같은 질의(문장만, action_type 'other')로 그림을 고른다."""
    key = (text, job)
    if key not in _MATCH_CACHE:
        ctx = {"sentence": text, "action_type": "other"}
        if job:
            ctx["job"] = job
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
    }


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
        row["split"] = {}
        for name, pred in preds.items():
            if len(pred) != gold_n:
                continue
            per = []
            for text, g in zip(pred, steps):
                if g.get("gap") is None:
                    continue
                m = match(text, item.get("job", ""))
                acc = set() if g.get("gap") else expand(g.get("accept") or [])
                per.append({"text": text, "gold": g["text"], "chosen": m["chosen"],
                            "reason": m["reason"], "outcome": _judge(m["chosen"], acc)})
            row["split"][name] = per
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
        agreed = [r for r in items if name in r["split"] and "unsplit" in r]
        multi_agreed = [r for r in agreed if r["gold_n"] > 1]
        report["matching"][name] = {
            "items": len(agreed),
            "split_steps": _tally([s["outcome"] for r in agreed for s in r["split"][name]]),
            "unsplit_same_items": _tally([r["unsplit"]["outcome"] for r in agreed]),
            "multi_items": len(multi_agreed),
            "split_steps_multi": _tally([s["outcome"] for r in multi_agreed for s in r["split"][name]]),
            "unsplit_multi": _tally([r["unsplit"]["outcome"] for r in multi_agreed]),
        }
    report["matching"]["unsplit_all"] = _tally([r["unsplit"]["outcome"] for r in items if "unsplit" in r])
    report["items"] = items
    return report


def _fmt(t: dict) -> str:
    p = "-" if t["precision"] is None else f"{t['precision']:.3f}"
    return f"{t['n']:>4} {t['correct_auto']:>5} {t['wrong_auto']:>5} {t['handoff']:>5}  {p:>6}"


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

    print("\n(b) 그림 매칭 — 단계 수가 맞은 문항(gap=null 단계 제외)")
    print(f"{'':<34}{'n':>4} {'정답':>5} {'오답':>5} {'넘김':>5}  {'정밀도':>6}")
    for name in SPLITTERS:
        m = report["matching"][name]
        print(f"{name + ' 단계별':<34}{_fmt(m['split_steps'])}   (문항 {m['items']})")
        print(f"{'  같은 문항 원문 한 번':<34}{_fmt(m['unsplit_same_items'])}")
        print(f"{'  └ 여러 단계 문항만: 단계별':<34}{_fmt(m['split_steps_multi'])}   (문항 {m['multi_items']})")
        print(f"{'    여러 단계 문항만: 원문 한 번':<34}{_fmt(m['unsplit_multi'])}")
    print(f"{'원문 한 번(전체 문항)':<34}{_fmt(report['matching']['unsplit_all'])}")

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


def main() -> None:
    ap = argparse.ArgumentParser(description="규칙 분해기 단계 나누기 평가")
    ap.add_argument("--gold", required=True, help="정답 파일(JSON 목록)")
    ap.add_argument("--json", help="결과 저장 경로")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
    report = evaluate(gold)
    print_report(report, args.verbose)
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n결과 저장: {args.json}")


if __name__ == "__main__":
    main()
