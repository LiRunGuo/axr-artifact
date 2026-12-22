#!/usr/bin/env python3
"""E13 (PLAN_E13.md correctness): the statements of the C1i and C6 runs (both loops) whose digest is not among the C0
digests of the same workload (both loops and the warm-up), by kind: EXPLAIN, LIMIT with an ORDER BY before it
(limit_check.ordered_limit; listed), other LIMIT; anything else is a true mismatch. Also the C0 leave-one-out
count per C0 run, as limit_check.py.

  e13_limit_check.py  ->  results/E13_limit_check.json
"""
import glob
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from limit_check import ordered_limit  # noqa: E402


def main():
    out = {}
    for wl in ("N4", "N16", "DS4b"):
        c0 = sorted(glob.glob(str(ROOT / f"runs/axr_bench/E13_{wl}_C0*_r*"))) + \
            glob.glob(str(ROOT / f"runs/axr_bench/E13warmup_{wl}_C0_*"))
        D = {d: [(s["key"], s["digest"]) for s in map(json.loads, open(Path(d) / "statements.jsonl")) if s["digest"]]
             for d in c0}
        ref = defaultdict(set)
        for v in D.values():
            for k, g in v:
                ref[k].add(g)
        loo = []
        for d in c0:
            if "warmup" in d:
                continue
            oth = defaultdict(set)
            for e, v in D.items():
                if e != d:
                    for k, g in v:
                        oth[k].add(g)
            loo.append(sum(1 for k, g in D[d] if "limit" in k.lower() and k in oth and g not in oth[k]))
        per, ordered, expl, true = {}, Counter(), 0, []
        for d in sorted(glob.glob(str(ROOT / f"runs/axr_bench/E13_{wl}_C*_r*"))):
            name = Path(d).name
            if name.split("_")[2].startswith("C0"):
                continue
            n = 0
            for s in map(json.loads, open(Path(d) / "statements.jsonl")):
                k, g = s["key"], s["digest"]
                if not (g and k in ref and g not in ref[k]):
                    continue
                if k.lstrip().lower().startswith("explain"):
                    expl += 1
                elif "limit" in k.lower():
                    n += 1
                    if ordered_limit(k):
                        ordered[k[:300]] += 1
                else:
                    true.append(k[:300])
            per["_".join(name.split("_")[2:4])] = n
        out[wl] = {"c0_leave_one_out_per_run": loo, "limit_diffs_per_run": per, "ordered_limit_diffs": dict(ordered),
                   "explain_diffs": expl, "true_mismatches": true}
        print(wl, "C0 loo", loo, "max per reuse run", max(per.values()), "ordered", dict(ordered), "true", len(true))
    json.dump(out, open(ROOT / "results/E13_limit_check.json", "w"), indent=1)


if __name__ == "__main__":
    main()
