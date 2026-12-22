#!/usr/bin/env python3
"""E12: the statements with an ordered LIMIT whose result differed from every C0 result (limit_check.py --prefix E12),
re-executed on an idle TPC-DS SF10 instance of the final build (PLAN_E12.md correctness). For each: the rows that
tie with the last row inside the LIMIT under the sort that PostgreSQL executes, the number of valid answers, and
whether every observed digest (C0 and reuse runs) is one of them; PostgreSQL's own answers without AXR under
0/2/4 parallel workers; and, for DS4c, the C6 answer reproduced by replaying attempt 71/1 with C6's settings
(store emptied first), checked row by row against the tied rows.

  e12_limit_ties.py [--db_uri ...]  ->  results/E12_limit_ties.json   (sequential; empties the AXR store)
"""
import argparse
import glob
import itertools
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import psycopg2  # noqa: E402
from limit_check import ordered_limit  # noqa: E402
from replay import load_attempts, result_digest  # noqa: E402  (puts pilot/agentdb on the path)
from agent import _norm_val  # noqa: E402

# Sort key columns that PostgreSQL 16.6 executes (EXPLAIN): DS4c sorts by total (NULLs first under DESC); in DS4cR2,
# ca_state is fixed by the WHERE clause and dropped from the sort key, although GROUPING SETS make it NULL in the
# (i_item_id) rows, so the two rows of one item tie.
SORT_COLS = {"DS4c": [3], "DS4cR2": [0]}
C6_SETS = ["axr.coverage=full", "axr.superset=on", "axr.policy=cost", "axr.inflight=on", "axr.evict=lru",
           "axr.max_entry_mb=0"]  # run_E1.py --plan E7, C6 (as in runs/axr_bench/E12_runs.jsonl)
LIM = re.compile(r"limit\s+(\d+)\s*;?\s*$", re.I)


def differing(wl):
    c0 = defaultdict(set)
    for d in glob.glob(str(ROOT / f"runs/axr_bench/E12_{wl}_C0_r*")) + \
            glob.glob(str(ROOT / f"runs/axr_bench/E12warmup_{wl}_C0_*")):
        for s in map(json.loads, open(Path(d) / "statements.jsonl")):
            if s["digest"]:
                c0[s["key"]].add(s["digest"])
    diff = defaultdict(lambda: defaultdict(set))
    for c in ("C1", "C1i", "C6"):
        for d in glob.glob(str(ROOT / f"runs/axr_bench/E12_{wl}_{c}_r*")):
            for s in map(json.loads, open(Path(d) / "statements.jsonl")):
                k = s["key"]
                if s["digest"] and k in c0 and s["digest"] not in c0[k] and "limit" in k.lower() and ordered_limit(k):
                    diff[k][s["digest"]].add(f"{c}_{Path(d).name.split('_')[3]}")
    return [{"sql": k, "c0": sorted(c0[k]), "other": {g: sorted(r) for g, r in v.items()}} for k, v in diff.items()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", default="postgresql://postgres@/tpcds?host=/tmp/sigmod_tpcds_sf10")
    a = ap.parse_args()
    conn = psycopg2.connect(a.db_uri)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SET axr.mode = off")
    out = {}
    for wl in ("DS4c", "DS4cR2", "DS4cPro"):
        res = []
        for x in differing(wl):
            sql, r = x["sql"], {"sql": x["sql"], "c0_digests": x["c0"], "reuse_digests": x["other"]}
            if wl not in SORT_COLS:  # C0 runs differ from each other on this statement (limit_check: C0 leave-one-out)
                res.append(r | {"note": "C0 runs differ from each other"})
                continue
            n = int(LIM.search(sql).group(1))
            cur.execute(LIM.sub(f"LIMIT {n + 200}", sql))
            rows = cur.fetchall()
            key = lambda row: tuple(row[i] for i in SORT_COLS[wl])  # noqa: E731
            kb = key(rows[n - 1])
            first = next(i for i, row in enumerate(rows) if key(row) == kb)
            tie = [row for row in rows if key(row) == kb]
            assert len(rows) < n + 200 or key(rows[-1]) != kb
            k = n - first
            combos = math.comb(len(tie), k)
            valid = ({result_digest(rows[:first] + list(c)) for c in itertools.combinations(tie, k)}
                     if combos <= 200000 else None)
            r |= {"limit": n, "rows_before_tie": first, "tied_rows": len(tie), "chosen_from_tie": k,
                  "valid_answers": combos, "boundary_key": [str(v) for v in kb],
                  "observed_valid": ({g: g in valid for g in list(x["other"]) + x["c0"]} if valid is not None
                                     else None)}
            par = defaultdict(set)
            for w in (0, 2, 4, 0, 2, 4, 4, 4):
                cur.execute(f"SET max_parallel_workers_per_gather = {w}")
                cur.execute(sql)
                par[w].add(result_digest(cur.fetchall()))
            cur.execute("RESET max_parallel_workers_per_gather")
            r["axr_off_digests_by_workers"] = {w: sorted(v) for w, v in par.items()}
            res.append(r)
        out[wl] = res
    # DS4c: replay attempt 71/1 with C6's settings and check the reused answer row by row
    p = next(p for p in load_attempts("runs/agentdb_tpcds/SF10_N4c") if p["task"] == 71 and p["attempt"] == 1)
    cur.execute("SELECT axr_reset()")
    c6 = psycopg2.connect(a.db_uri)
    c6.autocommit = True
    cc = c6.cursor()
    for s in ["axr.mode=subplan", "axr.min_cost=100000.0", "axr.task=71/1"] + C6_SETS:
        k, v = s.split("=", 1)
        cc.execute(f"SET {k} = %s", (v,))
    rep = []
    for i, (_, sql) in enumerate(p["items"]):
        if sql is None or i > 8:
            continue
        cc.execute(sql)
        rows = cc.fetchall() if cc.description else []
        cc.execute("SELECT axr_last()")
        last = json.loads(cc.fetchone()[0])
        rep.append({"i": i, "rows": len(rows), "digest": result_digest(rows),
                    "planned_reuse": last.get("planned_reuse", 0), "planned_store": last.get("planned_store", 0)})
        if i == 8:  # the statement of out["DS4c"] whose C6 answer differs from C0's
            sql8, rows8 = sql, rows
    c6.close()
    sql, rows = sql8, rows8
    n = int(LIM.search(sql).group(1))
    cur.execute(LIM.sub("LIMIT 100000", sql))
    full = cur.fetchall()
    norm = lambda row: tuple(_norm_val(v) for v in row)  # noqa: E731
    tie = {norm(row) for row in full if row[3] is None}
    out["DS4c_C6_replay_71_1"] = {
        "statements": rep, "limit": n, "groups": len(full), "null_total_rows_sorted_first": len(tie),
        "answer_rows": len(rows), "answer_distinct": len({norm(row) for row in rows}),
        "answer_all_in_tie": {norm(row) for row in rows} <= tie, "answer_digest": result_digest(rows)}
    cur.execute("SELECT axr_reset()")
    json.dump(out, open(ROOT / "results/E12_limit_ties.json", "w"), indent=1)
    for wl in ("DS4c", "DS4cR2", "DS4cPro"):
        for r in out[wl]:
            print(wl, {k: v for k, v in r.items() if k not in ("sql", "c0_digests", "reuse_digests")})
    print({k: v for k, v in out["DS4c_C6_replay_71_1"].items() if k != "statements"})


if __name__ == "__main__":
    main()
