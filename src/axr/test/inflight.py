#!/usr/bin/env python3
"""AXR in-flight sharing tests (concurrency): results must equal axr.mode=off, waits must resolve, nothing hangs.

  inflight.py --db_uri ...

  1. same-time:  K sessions start the same query together -> one builds, the others wait and read its file.
  2. late plan:  B plans while A is building -> B plans a Reuse against the in-flight entry, waits, reads.
  3. cancel:     A is cancelled while B waits -> B builds/computes itself; result still correct.
  4. stress:     S sessions run a shuffled pool of overlapping queries concurrently; every result must equal off.
Writes runs/axr_tests/inflight_<ts>.json.
"""
import argparse
import json
import random
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from agent import _norm_val  # noqa: E402

HEAVY = """SELECT l_orderkey, sum(l_extendedprice * (1 - l_discount)) AS rev
FROM lineitem JOIN orders ON l_orderkey = o_orderkey
WHERE o_orderdate < date '1995-03-15' GROUP BY l_orderkey ORDER BY rev DESC"""

POOL = [
    HEAVY,
    """SELECT l_orderkey, sum(l_extendedprice * (1 - l_discount)) AS rev
FROM lineitem JOIN orders ON l_orderkey = o_orderkey
WHERE o_orderdate < date '1995-03-15' GROUP BY l_orderkey ORDER BY rev DESC LIMIT 10""",
    """SELECT o_orderpriority, count(*) FROM orders JOIN lineitem ON l_orderkey = o_orderkey
WHERE l_commitdate < l_receiptdate GROUP BY o_orderpriority ORDER BY 1""",
    """SELECT o_orderpriority, count(*), sum(l_quantity) FROM orders JOIN lineitem ON l_orderkey = o_orderkey
WHERE l_commitdate < l_receiptdate GROUP BY o_orderpriority ORDER BY 1""",
    """SELECT n_name, sum(l_extendedprice * (1 - l_discount)) AS revenue
FROM customer JOIN orders ON c_custkey = o_custkey JOIN lineitem ON l_orderkey = o_orderkey
JOIN supplier ON l_suppkey = s_suppkey AND c_nationkey = s_nationkey JOIN nation ON s_nationkey = n_nationkey
GROUP BY n_name ORDER BY revenue DESC""",
    """SELECT n_name, count(*) FROM customer JOIN orders ON c_custkey = o_custkey JOIN lineitem ON l_orderkey = o_orderkey
JOIN supplier ON l_suppkey = s_suppkey AND c_nationkey = s_nationkey JOIN nation ON s_nationkey = n_nationkey
GROUP BY n_name ORDER BY 1""",
    """SELECT l_returnflag, l_linestatus, sum(l_quantity), avg(l_discount), count(*) FROM lineitem
WHERE l_shipdate <= date '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2""",
    """SELECT l_returnflag, sum(l_quantity) FROM lineitem WHERE l_shipdate <= date '1998-09-02'
GROUP BY l_returnflag ORDER BY 1""",
]


def connect(a, mode="subplan"):
    c = psycopg2.connect(a.db_uri)
    c.autocommit = True
    cur = c.cursor()
    cur.execute("SET statement_timeout = '600s'")
    cur.execute(f"SET axr.mode = {mode}")
    cur.execute(f"SET axr.min_cost = {a.min_cost}")
    return c, cur


def run(cur, sql):
    cur.execute(sql)
    rows = Counter(tuple(_norm_val(v) for v in r) for r in cur.fetchall())
    cur.execute("SELECT axr_last()")
    return rows, json.loads(cur.fetchone()[0])


def reset(a):
    c, cur = connect(a)
    cur.execute("SELECT axr_reset()")
    c.close()


def stats(a):
    c, cur = connect(a)
    cur.execute("SELECT axr_stats()")
    s = json.loads(cur.fetchone()[0])
    c.close()
    return s


def in_threads(fns):
    out = [None] * len(fns)
    errs = [None] * len(fns)

    def wrap(i, f):
        try:
            out[i] = f()
        except Exception as e:  # noqa: BLE001
            errs[i] = str(e).splitlines()[0][:200]
    ts = [threading.Thread(target=wrap, args=(i, f)) for i, f in enumerate(fns)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return out, errs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--min_cost", type=float, default=1e4)
    ap.add_argument("--k", type=int, default=4)
    ap.add_argument("--stress_sessions", type=int, default=6)
    ap.add_argument("--stress_rounds", type=int, default=3)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    c, cur = connect(a, "off")
    ref = {}
    for q in POOL:
        t = time.perf_counter()
        ref[q] = run(cur, q)[0]
        print(f"ref {time.perf_counter() - t:6.2f}s  {q.split(chr(10))[0][:70]}", flush=True)
    c.close()
    res = {}

    # 1. same-time
    reset(a)
    barrier = threading.Barrier(a.k)

    def same():
        c, cur = connect(a)
        barrier.wait()
        r = run(cur, HEAVY)
        c.close()
        return r
    out, errs = in_threads([same] * a.k)
    res["same_time"] = {"errors": errs, "correct": [o is not None and o[0] == ref[HEAVY] for o in out],
                        "last": [o[1] if o else None for o in out], "stats": stats(a)}
    print("same_time", json.dumps(res["same_time"]["stats"]), res["same_time"]["correct"], flush=True)

    # 2. late plan: B starts after A has claimed
    reset(a)

    def late(delay):
        def f():
            time.sleep(delay)
            c, cur = connect(a)
            r = run(cur, HEAVY)
            c.close()
            return r
        return f
    out, errs = in_threads([late(0.0), late(0.3)])
    res["late_plan"] = {"errors": errs, "correct": [o is not None and o[0] == ref[HEAVY] for o in out],
                        "last": [o[1] if o else None for o in out], "stats": stats(a)}
    print("late_plan", json.dumps(res["late_plan"]["last"]), res["late_plan"]["correct"], flush=True)

    # 3. cancel the builder while another session waits
    reset(a)
    pid_box = {}

    def builder():
        c, cur = connect(a)
        cur.execute("SELECT pg_backend_pid()")
        pid_box["pid"] = cur.fetchone()[0]
        try:
            return run(cur, HEAVY)
        finally:
            c.close()

    def canceller():
        time.sleep(1.0)
        c, cur = connect(a, "off")
        cur.execute("SELECT pg_cancel_backend(%s)", (pid_box["pid"],))
        c.close()
    out, errs = in_threads([builder, late(0.3), canceller])
    res["cancel"] = {"errors": errs, "waiter_correct": out[1] is not None and out[1][0] == ref[HEAVY],
                     "waiter_last": out[1][1] if out[1] else None, "stats": stats(a)}
    print("cancel", errs, res["cancel"]["waiter_correct"], json.dumps(res["cancel"]["waiter_last"]), flush=True)
    # afterwards the entry must be usable (no stuck BUILDING entry)
    c, cur = connect(a)
    r = run(cur, HEAVY)
    c.close()
    res["cancel"]["after"] = {"correct": r[0] == ref[HEAVY], "last": r[1]}

    # 4. stress
    reset(a)
    bad = []

    def worker(sid):
        def f():
            c, cur = connect(a)
            qs = [q for _ in range(a.stress_rounds) for q in POOL]
            random.Random(a.seed * 100 + sid).shuffle(qs)
            n = 0
            for q in qs:
                time.sleep(rng.random() * 0.2)
                rows, last = run(cur, q)
                n += 1
                if rows != ref[q] and "LIMIT" not in q:  # ORDER BY rev DESC LIMIT 10: ties may differ
                    bad.append({"sid": sid, "sql": q[:80], "last": last})
            c.close()
            return n
        return f
    t = time.perf_counter()
    out, errs = in_threads([worker(i) for i in range(a.stress_sessions)])
    res["stress"] = {"statements": sum(o or 0 for o in out), "errors": errs, "mismatches": bad,
                     "seconds": time.perf_counter() - t, "stats": stats(a)}
    print("stress", res["stress"]["statements"], "mismatches", len(bad), "errors", [e for e in errs if e],
          json.dumps(res["stress"]["stats"]), flush=True)

    ok = (all(res["same_time"]["correct"]) and all(res["late_plan"]["correct"]) and res["cancel"]["waiter_correct"]
          and res["cancel"]["after"]["correct"] and not bad
          and not any(e for k in ("same_time", "late_plan", "stress") for e in res[k]["errors"]))
    res["pass"] = ok
    od = ROOT / "runs/axr_tests"
    od.mkdir(parents=True, exist_ok=True)
    json.dump(res, open(od / f"inflight_{time.strftime('%Y%m%d_%H%M%S')}.json", "w"), indent=1, default=str)
    print("PASS" if ok else "FAIL")


if __name__ == "__main__":
    main()
