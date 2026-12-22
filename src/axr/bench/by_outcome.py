#!/usr/bin/env python3
"""Post-hoc analysis (written 2026-10-13 for review item r2 S7, not pre-registered): does the difference between C6
and C1i come from attempts that end correct or from attempts that end incorrect?

Same runs and convention as per_question.py (main low-load runs, PLAN_E9.md Amendment 3). Every replayed statement
belongs to one attempt of the recording; an attempt's outcome is the recording's label (`correct`: the submitted
result equals the gold result; incorrect = submitted a wrong result or reached the step limit). For each workload,
repeat block r and outcome group g:
  contrib(g) = 100 * (DB time of g's statements under C1i - under C6) / total C0 DB time of block r,
so that contrib(correct) + contrib(incorrect) = Δ of A1. A saving counts where it occurs, i.e. in the attempt whose
statement got faster, even if the result it reused was computed by another attempt. Also reported: each group's
share of C0 DB time, the C1i and C6 reductions of the group's own DB time, and the same split restricted to the
questions that make up 80% of Δ (results/E9_per_question.json).

  python3 src/axr/bench/by_outcome.py  -> results/E9_by_outcome.json
"""
import json
import statistics as st
from collections import defaultdict
from pathlib import Path

from per_question import ROOT, SRC

CFGS = ("C0", "C1i", "C6")


def labels(prefix, wl):
    """{(task, attempt): (correct, status)} from the recording the replays used (latest directory, as replay.py)."""
    run = json.load(open(next((ROOT / "runs/axr_bench").glob(f"{prefix}_{wl}_C0_r1_*/")) / "config.json"))["run"]
    d = sorted((ROOT / run).glob("2*/"))[-1]
    return run, {(a["question_id"], a["attempt"]): (bool(a.get("correct")), a["status"])
                 for a in map(json.loads, open(d / "attempts.jsonl"))}


def per_attempt(prefix, wl, cfg):
    """{block: {(task, attempt): DB seconds}}, latest directory per block (as per_question.py)."""
    out = {}
    for d in sorted((ROOT / "runs/axr_bench").glob(f"{prefix}_{wl}_{cfg}_r*_*/")):
        acc = defaultdict(float)
        for line in open(d / "statements.jsonl"):
            s = json.loads(line)
            acc[(s["task"], s["attempt"])] += s["db_s"]
        out[int(d.name.split("_r")[1].split("_")[0])] = acc
    return out


def split(lab, runs, keep=lambda k: True):
    """Per block: contribution, C0 share and own-time reductions of the correct and incorrect groups."""
    c0, c1i, c6 = (runs[c] for c in CFGS)
    blocks = []
    for r, base in sorted(c0.items()):
        tot = sum(base.values())
        row = {}
        for g in (True, False):
            ks = [k for k in base if lab[k][0] == g and keep(k)]
            b, a, c = (sum(x[r].get(k, 0.0) for k in ks) for x in (c0, c1i, c6))
            row["correct" if g else "incorrect"] = {
                "contrib": 100 * (a - c) / tot, "c0_share": 100 * b / tot,
                "c1i_red": 100 * (1 - a / b) if b else None, "c6_red": 100 * (1 - c / b) if b else None}
        blocks.append(row)
    mean = {g: {k: st.mean(b[g][k] for b in blocks) if all(b[g][k] is not None for b in blocks) else None
                for k in blocks[0][g]} for g in ("correct", "incorrect")}
    return {"mean": mean, "blocks": blocks}


def main():
    pq = json.load(open(ROOT / "results/E9_per_question.json"))
    res = {}
    for wl, p in SRC.items():
        run, lab = labels(p, wl)
        runs = {c: per_attempt(p, wl, c) for c in CFGS}
        missing = {k for c in CFGS for blk in runs[c].values() for k in blk if k not in lab}
        assert not missing, (wl, sorted(missing)[:5])
        assert all(len(runs[c]) == 3 for c in CFGS), (wl, {c: sorted(runs[c]) for c in CFGS})
        rows = pq[wl]["rows"]
        k80 = {int(x["question"]) for x in rows[:pq[wl]["k80"]]} if pq[wl]["k80"] else set()
        att = defaultdict(list)
        for (t, a), (ok, status) in lab.items():
            att["all"].append(ok)
            if t in k80:
                att["k80"].append(ok)
        res[wl] = {
            "prefix": p, "recording": run, "attempts": len(lab),
            "correct_attempts": sum(att["all"]),
            "k80_questions": sorted(k80), "k80_attempts": len(att["k80"]), "k80_correct_attempts": sum(att["k80"]),
            "k80_questions_with_correct": sorted({t for (t, a), (ok, _) in lab.items() if t in k80 and ok}),
            "all": split(lab, runs), "k80": split(lab, runs, lambda k: k[0] in k80) if k80 else None,
        }
        cnt = defaultdict(int)
        for ok, s in lab.values():
            cnt[f"{s}/{'correct' if ok else 'incorrect'}"] += 1
        res[wl]["status"] = dict(cnt)
        m = res[wl]["all"]["mean"]
        d = m["correct"]["contrib"] + m["incorrect"]["contrib"]
        print(f"{wl:8s} Δ={d:5.1f}  correct {res[wl]['correct_attempts']:3d}/{len(lab)} att: "
              f"contrib {m['correct']['contrib']:5.1f} (C0 share {m['correct']['c0_share']:4.1f}%)  "
              f"incorrect: contrib {m['incorrect']['contrib']:5.1f} (C0 share {m['incorrect']['c0_share']:4.1f}%)  "
              f"paired correct: " + ", ".join(f"{b['correct']['contrib']:.1f}" for b in res[wl]["all"]["blocks"]))
        if k80:
            k = res[wl]["k80"]["mean"]
            print(f"{'':8s} k80 Q{sorted(k80)}: {res[wl]['k80_correct_attempts']}/{res[wl]['k80_attempts']} correct att, "
                  f"questions with a correct attempt {res[wl]['k80_questions_with_correct']}; "
                  f"contrib correct {k['correct']['contrib']:.1f}, incorrect {k['incorrect']['contrib']:.1f}")
    json.dump(res, open(ROOT / "results/E9_by_outcome.json", "w"), indent=1)


if __name__ == "__main__":
    main()
