#!/usr/bin/env python3
"""G1 (pilot/go_nogo/PLAN.md): re-execute every distinct statement measured in pilot C3 (PostgreSQL, SF10) on
DuckDB TPC-H SF10 in isolation; one run per statement (same protocol as C3), timeout via interrupt.

  duck_measure.py --db /tmp/sigmod_duck_sf10.duckdb --threads 5 --out runs/go_nogo/duck_sf10_t5.jsonl
"""
import argparse
import hashlib
import json
import sys
import threading
import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from agent import _norm_val  # noqa: E402


def result_hash(rows):  # identical to pilot/agentdb_tpch/measure_c3.py
    norm_rows = sorted("|".join(sorted(_norm_val(v) for v in r)) for r in rows)
    return hashlib.sha1("\n".join(norm_rows).encode()).hexdigest()


def build(path, sf):
    con = duckdb.connect(path)
    con.execute("INSTALL tpch; LOAD tpch")
    t = time.time()
    con.execute(f"CALL dbgen(sf={sf})")
    con.execute("CHECKPOINT")
    print(f"built {path} sf={sf} in {time.time() - t:.0f}s", flush=True)
    con.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--sf", type=int, default=10)
    ap.add_argument("--threads", type=int, default=5)
    ap.add_argument("--timeout_s", type=float, default=300)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    if not Path(a.db).exists():
        build(a.db, a.sf)
    stmts = [json.loads(l) for l in open(ROOT / "runs/agentdb_tpch/c3_measure.jsonl")]
    out = Path(ROOT / a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = {json.loads(l)["key"] for l in open(out)} if out.exists() else set()
    con = duckdb.connect(a.db, read_only=True)
    con.execute(f"SET threads = {a.threads}")
    # warm the buffer pool the way PostgreSQL's shared buffers were warm in C3: touch every column once
    for t in ("region", "nation", "part", "supplier", "partsupp", "customer", "orders", "lineitem"):
        cols = [r[0] for r in con.execute(f"DESCRIBE {t}").fetchall()]
        con.execute(f"SELECT {', '.join(f'count({c})' for c in cols)} FROM {t}").fetchall()
    with open(out, "a") as f:
        for i, s in enumerate(stmts):
            if s["key"] in done:
                continue
            timer = threading.Timer(a.timeout_s, con.interrupt)
            rec = {"key": s["key"], "pg_ok": s.get("ok"), "pg_time_s": s.get("time_s"), "meta": s.get("meta")}
            t0 = time.perf_counter()
            timer.start()
            try:
                cur = con.execute(s["sql"])
                rows = cur.fetchall() if cur.description else []
                dt = time.perf_counter() - t0
                rec |= {"ok": True, "time_s": dt, "n_rows": len(rows), "result_hash": result_hash(rows),
                        "same_result_as_pg": result_hash(rows) == s.get("result_hash")}
            except Exception as e:  # noqa: BLE001
                dt = time.perf_counter() - t0
                rec |= {"ok": False, "time_s": dt, "timeout": dt >= a.timeout_s - 1,
                        "error": str(e).splitlines()[0][:200]}
            finally:
                timer.cancel()
            f.write(json.dumps(rec) + "\n")
            f.flush()
            if i % 50 == 0:
                print(i, f"{dt:.3f}s", rec["ok"], flush=True)
    print("DUCK_DONE", flush=True)


if __name__ == "__main__":
    main()
