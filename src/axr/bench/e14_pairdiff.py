#!/usr/bin/env python3
"""Where does one configuration spend DB time that another does not?

Pairs the statements of two configurations replayed in the same block (same trace,
same statement order) and attributes the DB-time difference to what the second
configuration did with each statement (reused, stored, waited, nothing).

  e14_pairdiff.py --prefix E14A --wl H4o --a C1i --b C6
"""
import argparse
import glob
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def stmts(d):
    out = {}
    for line in open(Path(d) / "statements.jsonl"):
        s = json.loads(line)
        out[(s["task"], s["attempt"], s["i"])] = s
    return out


def kind(s):
    a = s.get("axr") or {}
    if a.get("wait_hits"):
        return "waited"
    if a.get("bytes_read"):
        return "reused"
    if a.get("aborted"):
        return "store_aborted"
    if a.get("bytes_written"):
        return "stored"
    if a.get("planned_store"):
        return "store_planned"
    return "plain"


def run(prefix, wl, cfg, block):
    g = glob.glob(str(ROOT / f"runs/axr_bench/{prefix}_{wl}_{cfg}_r{block}_*"))
    return g[0] if g else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prefix", default="E14A")
    ap.add_argument("--wl", required=True)
    ap.add_argument("--a", default="C1i")
    ap.add_argument("--b", default="C6")
    ap.add_argument("--top", type=int, default=12)
    ap.add_argument("--json", help="also write the split by statement kind to this file")
    o = ap.parse_args()
    tot = defaultdict(lambda: defaultdict(float))  # (kind_a, kind_b) -> {n, da, db}
    per_stmt = defaultdict(list)  # key text -> [diff per block]
    blocks = 0
    for block in (1, 2, 3):
        da, db = run(o.prefix, o.wl, o.a, block), run(o.prefix, o.wl, o.b, block)
        if not (da and db):
            continue
        blocks += 1
        A, B = stmts(da), stmts(db)
        for k in A.keys() & B.keys():
            sa, sb = A[k], B[k]
            c = (kind(sa), kind(sb))
            tot[c]["n"] += 1
            tot[c]["a"] += sa["db_s"]
            tot[c]["b"] += sb["db_s"]
            tot[c]["store_ms"] += (sb.get("axr") or {}).get("store_ms", 0.0)
            tot[c]["gb_written"] += (sb.get("axr") or {}).get("bytes_written", 0) / 1e9
            per_stmt[(k, sa["key"][:90])].append(sb["db_s"] - sa["db_s"])
        miss = len(A.keys() ^ B.keys())
        if miss:
            print(f"block {block}: {miss} statements present in only one run")
    print(f"{o.prefix} {o.wl}: {o.b} vs {o.a}, {blocks} blocks; seconds summed over blocks / {blocks}")
    print(f"{o.a + ' kind':>14} {o.b + ' kind':>14} {'n':>6} {o.a + ' s':>9} {o.b + ' s':>9} {'diff s':>8} "
          f"{'store s':>8} {'GB wr':>7}")
    rows = sorted(tot.items(), key=lambda kv: kv[1]["b"] - kv[1]["a"], reverse=True)
    for (ka, kb), v in rows:
        print(f"{ka:>14} {kb:>14} {v['n'] / blocks:6.0f} {v['a'] / blocks:9.1f} {v['b'] / blocks:9.1f} "
              f"{(v['b'] - v['a']) / blocks:+8.1f} {v['store_ms'] / 1e3 / blocks:8.1f} {v['gb_written'] / blocks:7.2f}")
    sa = sum(v["a"] for v in tot.values()) / blocks
    sb = sum(v["b"] for v in tot.values()) / blocks
    print(f"{'total':>29} {'':>6} {sa:9.1f} {sb:9.1f} {sb - sa:+8.1f}")
    if o.json:  # split used in the paper: statements where b writes > 1 GB, waits, reuses, the rest
        split = defaultdict(lambda: {"n": 0.0, "diff_s": 0.0})
        for block in (1, 2, 3):
            da, db = run(o.prefix, o.wl, o.a, block), run(o.prefix, o.wl, o.b, block)
            if not (da and db):
                continue
            A, B = stmts(da), stmts(db)
            for k in A.keys() & B.keys():
                x = B[k].get("axr") or {}
                c = ("writes_gt_1gb" if x.get("bytes_written", 0) > 1e9 else "waits" if x.get("wait_hits")
                     else "reuses" if x.get("bytes_read") else "other")
                split[c]["n"] += 1 / blocks
                split[c]["diff_s"] += (B[k]["db_s"] - A[k]["db_s"]) / blocks
        json.dump({"prefix": o.prefix, "wl": o.wl, "a": o.a, "b": o.b, "blocks": blocks, "a_db_s": sa, "b_db_s": sb,
                   "split": split}, open(o.json, "w"), indent=1)
    print(f"\nstatements with the largest mean {o.b} − {o.a} (s), present in all blocks:")
    full = [(sum(d) / len(d), min(d), max(d), k) for k, d in per_stmt.items() if len(d) == blocks]
    for m, lo, hi, (k, text) in sorted(full, reverse=True)[:o.top]:
        print(f"{m:+8.2f} [{lo:+.2f},{hi:+.2f}] t{k[0]} a{k[1]} i{k[2]}  {text}")
    print("...largest gains:")
    for m, lo, hi, (k, text) in sorted(full)[:o.top // 2]:
        print(f"{m:+8.2f} [{lo:+.2f},{hi:+.2f}] t{k[0]} a{k[1]} i{k[2]}  {text}")


if __name__ == "__main__":
    main()
