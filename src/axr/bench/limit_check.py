#!/usr/bin/env python3
"""Inspection of the LIMIT differences of the E9 main runs (analyze_E1.py counts a statement whose SQL contains
LIMIT and whose result digest is not among the C0 digests as a LIMIT difference, not as a mismatch). For every such
statement: does its SQL order the rows before the last LIMIT? And how often does each C0 run differ from the union
of the other C0 runs (leave-one-out) on LIMIT statements, i.e. how nondeterministic are they without AXR?

  python3 src/axr/bench/limit_check.py  -> results/E9_limit_check.json
  python3 src/axr/bench/limit_check.py --prefix E10  -> results/E10_limit_check.json (one prefix for every
      workload found, all reuse configurations; E10 is PLAN_E10's B5)
"""
import argparse
import glob
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MAIN = {"N4": "E9", "N16": "E9", "DS4": "E9L", "DS4b": "E9L", "H4o": "E9L", "DS4bR2": "E9r", "DS4bPro": "E9r",
        "H4oR2": "E9rL", "H4oPro": "E9rL"}


def digests(d):
    out = []
    for line in open(Path(d) / "statements.jsonl"):
        s = json.loads(line)
        if s["digest"]:
            out.append((s["key"], s["digest"]))
    return out


def ordered_limit(sql):
    """True if the last LIMIT of the statement follows an ORDER BY at the same nesting depth."""
    s, depth, last_order, last_limit = sql.lower(), 0, None, None
    for m in re.finditer(r"\(|\)|\border\s+by\b|\blimit\b", s):
        t = m.group(0)
        if t == "(":
            depth += 1
        elif t == ")":
            depth -= 1
        elif t.startswith("order"):
            last_order = (m.start(), depth)
        else:
            last_limit = (m.start(), depth)
    return bool(last_limit and last_order and last_order[1] == last_limit[1] and last_order[0] < last_limit[0])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prefix")
    a = ap.parse_args()
    main_, cfgs = MAIN, ("C1", "C1i", "C5", "C6")
    if a.prefix:
        wls = sorted({re.match(rf"{a.prefix}_([A-Za-z0-9]+)_C0_r", Path(d).name)[1]
                      for d in glob.glob(str(ROOT / f"runs/axr_bench/{a.prefix}_*_C0_r[0-9]_*"))})
        main_, cfgs = {wl: a.prefix for wl in wls}, ("C1", "C1i", "C2", "C3", "C4", "C5", "C6")
    out = {}
    for wl, p in main_.items():
        c0 = sorted(glob.glob(str(ROOT / f"runs/axr_bench/{p}_{wl}_C0_r[0-9]_*/")))
        warm = glob.glob(str(ROOT / f"runs/axr_bench/{p}warmup_{wl}_C0_*/"))
        D = {d: digests(d) for d in c0 + warm}
        union = defaultdict(set)
        for v in D.values():
            for k, g in v:
                union[k].add(g)
        loo = []  # C0 leave-one-out: LIMIT statements of one C0 run whose digest no other C0 run produced
        for d in c0:
            others = defaultdict(set)
            for e, v in D.items():
                if e != d:
                    for k, g in v:
                        others[k].add(g)
            loo.append(sum(1 for k, g in D[d] if "limit" in k.lower() and k in others and g not in others[k]))
        cfg = {}
        for c in cfgs:
            runs = sorted(glob.glob(str(ROOT / f"runs/axr_bench/{p}_{wl}_{c}_r[0-9]_*/")))
            if not runs:
                continue
            per, keys = [], Counter()
            for d in runs:
                diff = [k for k, g in digests(d) if k in union and g not in union[k] and "limit" in k.lower()
                        and not k.lstrip().lower().startswith("explain")]
                per.append(len(diff))
                keys.update(diff)
            cfg[c] = {"per_run": per, "distinct": len(keys),
                      "ordered_distinct": sorted(k[:300] for k in keys if ordered_limit(k))}
        out[wl] = {"prefix": p, "c0_leave_one_out_per_run": loo, "configs": cfg}
        print(wl, "C0 loo", loo, {c: (v["per_run"], v["distinct"], len(v["ordered_distinct"])) for c, v in cfg.items()})
    json.dump(out, open(ROOT / f"results/{a.prefix or 'E9'}_limit_check.json", "w"), indent=1)


if __name__ == "__main__":
    main()
