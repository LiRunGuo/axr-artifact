#!/usr/bin/env python3
"""AXR coverage/correctness check on the 22 standard TPC-H queries (sub-queries, CTEs, IN/EXISTS, views).

Each query runs once with axr.mode=off (reference), then twice with AXR on (first run stores, second reuses);
both AXR results must equal the reference (as multisets). Reports per query whether the second run reused
anything and the planner's reasons from axr_last().

  tpch_gold.py --db_uri ... [--gold runs/agentdb_tpch/gold_sf1.json] [--min_cost 0] [--set k=v ...]
"""
import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from agent import _norm_val  # noqa: E402


def run(cur, sql):
    t = time.perf_counter()
    cur.execute(sql)
    rows = cur.fetchall() if cur.description else []
    dt = time.perf_counter() - t
    cur.execute("SELECT axr_last()")
    return dt, Counter(tuple(_norm_val(v) for v in r) for r in rows), json.loads(cur.fetchone()[0])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--gold", default="runs/agentdb_tpch/gold_sf1.json")
    ap.add_argument("--min_cost", type=float, default=0.0)
    ap.add_argument("--set", action="append", default=[])
    ap.add_argument("--max_gold_s", type=float, default=30.0, help="skip queries slower than this in the gold run")
    a = ap.parse_args()
    gold = json.load(open(ROOT / a.gold))
    conn = psycopg2.connect(a.db_uri)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SET statement_timeout = '300s'")
    for kv in a.set:
        k, v = kv.split("=", 1)
        cur.execute(f"SET {k} = %s", (v,))
    cur.execute("SELECT axr_reset()")
    out, bad = [], 0
    skipped = []
    for g in gold:
        sql = g["sql"]
        if "error" in g or "rows" not in g or max(g.get("times_s") or [0]) > a.max_gold_s:
            skipped.append(g["query_nr"])
            continue
        cur.execute("SET axr.mode = off")
        try:
            t0, ref, _ = run(cur, sql)
        except psycopg2.errors.QueryCanceled:
            skipped.append(g["query_nr"])
            continue
        cur.execute("SET axr.mode = subplan")
        cur.execute(f"SET axr.min_cost = {a.min_cost}")
        t1, r1, l1 = run(cur, sql)
        t2, r2, l2 = run(cur, sql)
        ok = (r1 == ref and r2 == ref)
        bad += not ok
        rec = {"q": g["query_nr"], "ok": ok, "t_off": t0, "t_store": t1, "t_reuse": t2,
               "stored": l1.get("planned_store", 0), "reused": l2.get("planned_reuse", 0),
               "unsupported_by": {k: v for k, v in l2.get("why", {}).get("unsupported_by", {}).items() if v[0]},
               "unvisited": l2.get("why", {}).get("unvisited", [0, 0])[0]}
        out.append(rec)
        print(f"Q{rec['q']:>2} ok={ok} off={t0:.2f}s 1st={t1:.2f}s 2nd={t2:.2f}s stored={rec['stored']} "
              f"reused={rec['reused']} unsup={rec['unsupported_by']} unvisited={rec['unvisited']}", flush=True)
    cur.execute("SELECT axr_stats()")
    res = {"settings": a.set, "min_cost": a.min_cost, "queries": out, "mismatches": bad, "skipped": skipped,
           "reused_queries": sum(1 for r in out if r["reused"] > 0), "axr_stats": json.loads(cur.fetchone()[0])}
    od = ROOT / "runs/axr_tests"
    od.mkdir(parents=True, exist_ok=True)
    json.dump(res, open(od / f"tpch_gold_{time.strftime('%Y%m%d_%H%M%S')}.json", "w"), indent=1)
    print(f"mismatching queries: {bad}; queries reused on 2nd run: {res['reused_queries']}/{len(out)}; "
          f"skipped (gold error/slow/timeout): {skipped}")
    sys.exit(2 if bad else 0)


if __name__ == "__main__":
    main()
