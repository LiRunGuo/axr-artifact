#!/usr/bin/env python3
"""Read-back micro-benchmark for AXR (the cost model's axr.read_ms_per_mb and the admission rule).

For a range of result sizes, one statement stores a filtered lineitem scan (Agg on top so the scan is a non-root
sub-plan), then a different aggregate over the same filter reuses it (column subset); the cache is emptied and
the scan re-stored before every measured read. Per size: build time of the
scan (EXPLAIN ANALYZE, AXR off), wall time of the second statement off vs served from the cache, the AXR Reuse
node's own time, bytes and rows read. Parallel query is disabled so the scan itself is the stored sub-plan.
Results are written to runs/axr_bench/read_bench_<time>.json. Run on an otherwise idle database.

  read_bench.py --db_uri postgresql://postgres@/tpch?host=... [--fracs 5,20,80,300,600] [--reps 3]
"""
import argparse
import json
import statistics
import time
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[3]
Q_STORE = ("SELECT count(*), max(l_comment), max(l_extendedprice), max(l_shipdate) FROM lineitem "
           "WHERE l_partkey % 1000 < {p}")
Q_READ = "SELECT min(l_comment), min(l_extendedprice), min(l_shipdate) FROM lineitem WHERE l_partkey % 1000 < {p}"


def wall(cur, sql):
    t = time.perf_counter()
    cur.execute(sql)
    cur.fetchall()
    return time.perf_counter() - t


def nodes(plan):
    yield plan
    for c in plan.get("Plans", []):
        yield from nodes(c)


def explain(cur, sql):
    cur.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + sql)
    return cur.fetchone()[0][0]["Plan"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--fracs", default="5,20,80,300,600", help="per-mille of lineitem selected")
    ap.add_argument("--reps", type=int, default=3)
    a = ap.parse_args()
    c = psycopg2.connect(a.db_uri)
    c.autocommit = True
    cur = c.cursor()
    for s in ("max_parallel_workers_per_gather = 0", "statement_timeout = '1800s'", "axr.min_cost = 0",
              "axr.policy = 'all'", "axr.max_entry_mb = 0", "axr.superset = on", "axr.coverage = full"):
        cur.execute("SET " + s)
    out = []
    for p in map(int, a.fracs.split(",")):
        qs, qr = Q_STORE.format(p=p), Q_READ.format(p=p)
        cur.execute("SET axr.mode = off")
        scan = [n for n in nodes(explain(cur, qr)) if n["Node Type"] == "Seq Scan"][0]
        build_ms = scan["Actual Total Time"] * scan["Actual Loops"]
        off_s = [wall(cur, qr) for _ in range(a.reps)]
        cur.execute("SET axr.mode = subplan")
        on_s, node_ms, reads, st = [], [], [], None

        def stored():  # empty cache, then store the scan (and the root Agg) once
            cur.execute("SELECT axr_reset()")
            wall(cur, qs)
            cur.execute("SELECT axr_last()")
            return json.loads(cur.fetchone()[0])

        for _ in range(a.reps):  # the read statement would otherwise reuse its own root Agg from the 2nd run on
            st = stored()
            on_s.append(wall(cur, qr))
            cur.execute("SELECT axr_last()")
            reads.append(json.loads(cur.fetchone()[0]))
            stored()
            r = [n for n in nodes(explain(cur, qr)) if n.get("Custom Plan Provider") == "AXR Reuse"]
            if r:
                node_ms.append(r[0]["Actual Total Time"] * r[0]["Actual Loops"])
        last = reads[-1] if reads else None
        mb = last["bytes_read"] / 2**20 if last else 0.0
        rec = {"permille": p, "stored_bytes": st["bytes_written"], "store_published": st["published"],
               "reused": [r["planned_reuse"] for r in reads], "rows_read_all": [r["rows_read"] for r in reads],
               "bytes_read": last and last["bytes_read"], "rows_read": last and last["rows_read"],
               "build_scan_ms": build_ms,
               "off_s": off_s, "reuse_s": on_s, "reuse_node_ms": node_ms,
               "read_ms_per_mb": statistics.median(node_ms) / mb if node_ms and mb else None,
               "read_mb_per_s": mb / (statistics.median(node_ms) / 1000) if node_ms and mb else None}
        out.append(rec)
        print(json.dumps({k: v for k, v in rec.items() if not isinstance(v, list)}), flush=True)
    cur.execute("SELECT axr_reset()")
    od = ROOT / "runs/axr_bench"
    od.mkdir(parents=True, exist_ok=True)
    json.dump({"db_uri_host": a.db_uri.split("host=")[-1], "reps": a.reps, "sizes": out},
              open(od / f"read_bench_{time.strftime('%Y%m%d_%H%M%S')}.json", "w"), indent=1)


if __name__ == "__main__":
    main()
