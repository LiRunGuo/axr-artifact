#!/usr/bin/env python3
"""Post-hoc analysis (written after the E9 decisions of 2026-10-12, not pre-registered): where does the difference
between C6 and C1i come from, question by question?

For each workload (main low-load runs, PLAN_E9.md Amendment 3) and repeat block r, a question's contribution is
  100 * (DB time of its statements under C1i - under C6) / total C0 DB time of block r,
so that the contributions sum to the block's Δ = reduction(C6) - reduction(C1i) of A1. Reported per question as the
mean over blocks, with its C0 DB time share and the C1i / C6 reductions of its own DB time; and per workload the
smallest number of questions that make up 80% of Δ.

  python3 src/axr/bench/per_question.py  -> results/E9_per_question.json
"""
import glob
import json
import re
import statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = {"N4": "E9", "N16": "E9", "DS4": "E9L", "DS4b": "E9L", "H4o": "E9L", "DS4bR2": "E9r", "DS4bPro": "E9r",
       "H4oR2": "E9rL", "H4oPro": "E9rL",
       "DS4c": "E12", "DS4cR2": "E12", "DS4cPro": "E12"}  # PLAN_E12.md: run on DS4c too, post hoc


def per_question(prefix, wl, cfg):
    """{block: {question: DB seconds}}"""
    out = {}
    for d in sorted(glob.glob(str(ROOT / f"runs/axr_bench/{prefix}_{wl}_{cfg}_r*_*/"))):
        acc = defaultdict(float)
        for line in open(Path(d) / "statements.jsonl"):
            s = json.loads(line)
            acc[str(s["task"])] += s["db_s"]
        out[int(re.search(r"_r(\d+)_", Path(d).name)[1])] = acc  # latest directory per block wins
    return out


def main():
    res = {}
    for wl, p in SRC.items():
        c0, c1i, c6 = (per_question(p, wl, c) for c in ("C0", "C1i", "C6"))
        q = defaultdict(lambda: defaultdict(list))
        for r, base in c0.items():
            tot = sum(base.values())
            for t, b in base.items():
                a, c = c1i[r].get(t, 0.0), c6[r].get(t, 0.0)
                q[t]["contrib"].append(100 * (a - c) / tot)
                q[t]["c0_share"].append(100 * b / tot)
                q[t]["c1i_red"].append(100 * (1 - a / b) if b else 0.0)
                q[t]["c6_red"].append(100 * (1 - c / b) if b else 0.0)
        rows = sorted(({"question": t, **{k: st.mean(v) for k, v in m.items()}} for t, m in q.items()),
                      key=lambda x: -x["contrib"])
        delta = sum(x["contrib"] for x in rows)
        k80, cum = 0, 0.0
        for x in rows:
            if delta > 0 and cum >= 0.8 * delta:
                break
            cum += x["contrib"]
            k80 += 1
        top2 = sum(x["contrib"] for x in rows[:2])
        res[wl] = {"prefix": p, "delta": delta, "questions": len(rows), "k80": k80 if delta > 0 else None,
                   "top2_share_of_delta": 100 * top2 / delta if delta > 0 else None,
                   "largest_c0_share": max(rows, key=lambda x: x["c0_share"]), "rows": rows}
        print(f"{wl:8s} Δ={delta:5.1f} k80={res[wl]['k80']} top: "
              + ", ".join(f"Q{x['question']} {x['contrib']:.1f}" for x in rows[:4])
              + f" | largest question Q{res[wl]['largest_c0_share']['question']}"
              f" ({res[wl]['largest_c0_share']['c0_share']:.0f}% of C0)")
    json.dump(res, open(ROOT / "results/E9_per_question.json", "w"), indent=1)


if __name__ == "__main__":
    main()
