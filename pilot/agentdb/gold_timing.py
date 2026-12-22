#!/usr/bin/env python3
"""Execute BIRD mini-dev gold PostgreSQL queries once (warm-up) + 3 timed runs; report execution-time distribution.
Output: runs/agentdb/gold_timing_<ts>.jsonl"""
import json
import statistics as st
import sys
import time
from pathlib import Path

import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pg import ROOT, uri  # noqa: E402

qs = json.load(open(ROOT / "data/datasets/bird/minidev/MINIDEV/mini_dev_postgresql.json"))
out = ROOT / "runs/agentdb" / f"gold_timing_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
out.parent.mkdir(parents=True, exist_ok=True)
conn = psycopg2.connect(uri("bird"))
conn.autocommit = True
cur = conn.cursor()
cur.execute("SET statement_timeout = '120s'")
rows = []
for q in qs:
    ts, err = [], None
    for rep in range(4):
        try:
            t = time.perf_counter()
            cur.execute(q["SQL"])
            cur.fetchall()
            ts.append(time.perf_counter() - t)
        except Exception as e:  # record, do not hide
            err = str(e).splitlines()[0][:200]
            break
    r = {"question_id": q["question_id"], "db_id": q["db_id"], "difficulty": q["difficulty"],
         "warm_times_s": ts[1:], "error": err}
    rows.append(r)
    with open(out, "a") as f:
        f.write(json.dumps(r) + "\n")
ok = [st.median(r["warm_times_s"]) for r in rows if r["warm_times_s"]]
ok.sort()
q = lambda p: ok[min(len(ok) - 1, int(p * len(ok)))]  # noqa: E731
print(f"ok={len(ok)} errors={sum(1 for r in rows if r['error'])} median={q(0.5)*1000:.2f}ms p90={q(0.9)*1000:.1f}ms "
      f"p99={q(0.99)*1000:.1f}ms max={ok[-1]*1000:.1f}ms sum={sum(ok):.2f}s")
by_db = {}
for r in rows:
    if r["warm_times_s"]:
        by_db.setdefault(r["db_id"], []).append(st.median(r["warm_times_s"]))
for d, v in sorted(by_db.items(), key=lambda x: -st.median(x[1])):
    print(f"{d:<26} n={len(v):>3} median={st.median(v)*1000:8.2f}ms max={max(v)*1000:9.1f}ms")
