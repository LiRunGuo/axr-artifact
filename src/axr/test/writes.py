#!/usr/bin/env python3
"""AXR consistency under writes (TPC-H SF1, scratch table axr_wt copied from orders; nothing else is modified).
Every AXR result is compared with the same statement run with axr.mode = off in the same session at that time.

  T1 committed UPDATE from another session: the next read is fresh
  T2 open writing transaction: other sessions neither reuse nor store; nothing uncommitted leaks; ROLLBACK
  T3 prepared UPDATE executed from a cached generic plan (no planner call): still registered as a write
  T4 data-modifying CTE in a SELECT
  T5 a build that is running while another session updates and commits: discarded, next read fresh
  T6 REPEATABLE READ: AXR is not used
  T7 DDL (CREATE INDEX) clears the cache
At the end no writer may remain registered (open_writers = 0).

  writes.py --db_uri postgresql://postgres@/tpch?host=...
"""
import argparse
import json
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from agent import _norm_val  # noqa: E402

Q = "SELECT o_orderstatus, count(*), sum(o_totalprice) FROM axr_wt GROUP BY 1"
QH = ("SELECT l_returnflag, count(*), sum(o_totalprice) FROM axr_wt JOIN lineitem ON l_orderkey = o_orderkey "
      "GROUP BY 1")


def conn(uri, axr=True):
    c = psycopg2.connect(uri)
    c.autocommit = True
    cur = c.cursor()
    cur.execute("SET statement_timeout = '600s'")
    if axr:
        cur.execute("SET axr.mode = subplan")
        cur.execute("SET axr.min_cost = 0")
        cur.execute("SET axr.policy = 'all'")
    return c


def rows(cur, sql):
    cur.execute(sql)
    return Counter(tuple(_norm_val(v) for v in r) for r in cur.fetchall())


def last(cur):
    cur.execute("SELECT axr_last()")
    return json.loads(cur.fetchone()[0])


def checked(cur, sql):
    """AXR result vs the same statement with AXR off, now, in this session"""
    got = rows(cur, sql)
    info = last(cur)
    cur.execute("SET axr.mode = off")
    ref = rows(cur, sql)
    cur.execute("SET axr.mode = subplan")
    return got == ref, info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    a = ap.parse_args()
    A, B = conn(a.db_uri), conn(a.db_uri)
    ca, cb = A.cursor(), B.cursor()
    cb.execute("DROP TABLE IF EXISTS axr_wt")
    cb.execute("CREATE TABLE axr_wt AS SELECT * FROM orders WHERE o_orderkey % 3 = 0")
    cb.execute("ANALYZE axr_wt")
    ca.execute("SELECT axr_reset()")
    res, bad = [], 0

    def record(name, ok, extra=""):
        nonlocal bad
        bad += not ok
        res.append((name, ok))
        print(f"{'ok ' if ok else 'BAD'} {name} {extra}", flush=True)

    # T1
    ok1, _ = checked(ca, Q)
    ok2, l2 = checked(ca, Q)
    record("T1 warm-up stores then reuses", ok1 and ok2 and l2["planned_reuse"] >= 1, f"reuse={l2['planned_reuse']}")
    cb.execute("UPDATE axr_wt SET o_totalprice = o_totalprice + 1 WHERE o_orderkey % 10 = 0")
    ok, l = checked(ca, Q)
    record("T1 committed update -> fresh result", ok and l["planned_reuse"] == 0, f"reuse={l['planned_reuse']}")

    # T2
    checked(ca, Q)
    B.autocommit = False
    cb.execute("UPDATE axr_wt SET o_totalprice = o_totalprice + 1000 WHERE o_orderkey % 5 = 0")
    rows(cb, Q)  # the writer reads its own uncommitted change
    lb = last(cb)
    ok, l = checked(ca, Q)
    record("T2 open writer: other session correct, no reuse/store",
           ok and l["planned_reuse"] == 0 and l["planned_store"] == 0 and lb["planned_store"] == 0,
           f"A reuse={l['planned_reuse']} store={l['planned_store']} B store={lb['planned_store']}")
    B.rollback()
    B.autocommit = True
    ok1, _ = checked(ca, Q)
    ok2, l2 = checked(ca, Q)
    record("T2 after rollback: correct and reuse resumes", ok1 and ok2 and l2["planned_reuse"] >= 1,
           f"reuse={l2['planned_reuse']}")

    # T3: prepared UPDATE, generic plan after 5 executions
    cb.execute("PREPARE u AS UPDATE axr_wt SET o_totalprice = o_totalprice + 2 WHERE o_orderkey % 7 = 0")
    ok_all = True
    for i in range(8):
        checked(ca, Q)
        ok, _ = checked(ca, Q)  # second read would reuse if nothing changed
        cb.execute("EXECUTE u")
        ok_after, l = checked(ca, Q)
        ok_all &= ok and ok_after and l["planned_reuse"] == 0
    record("T3 prepared UPDATE x8 (cached plan) -> always fresh", ok_all)
    cb.execute("DEALLOCATE u")

    # T4
    checked(ca, Q)
    checked(ca, Q)
    cb.execute("WITH x AS (UPDATE axr_wt SET o_totalprice = o_totalprice + 3 WHERE o_orderkey % 11 = 0 "
               "RETURNING 1) SELECT count(*) FROM x")
    ok, l = checked(ca, Q)
    record("T4 data-modifying CTE -> fresh", ok and l["planned_reuse"] == 0, f"reuse={l['planned_reuse']}")

    # T5: build running while another session commits an update
    ca.execute("SELECT axr_reset()")
    out = {}

    def long_reader():
        c = conn(a.db_uri)
        cur = c.cursor()
        t = time.time()
        rows(cur, QH)
        out["t"] = time.time() - t
        out["last"] = last(cur)
        c.close()

    th = threading.Thread(target=long_reader)
    th.start()
    time.sleep(0.3)
    cb.execute("UPDATE axr_wt SET o_totalprice = o_totalprice + 5 WHERE o_orderkey % 13 = 0")
    th.join()
    ok, l = checked(ca, QH)
    record("T5 build spanning a commit -> discarded, fresh", ok and l["planned_reuse"] == 0,
           f"reader {out['t']:.1f}s store={out['last']['planned_store']} published={out['last']['published']}; "
           f"then reuse={l['planned_reuse']}")

    # T6
    checked(ca, Q)
    A.autocommit = False
    ca.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    rows(ca, Q)
    l = last(ca)
    A.commit()
    A.autocommit = True
    record("T6 REPEATABLE READ: AXR off", l["planned_reuse"] == 0 and l["planned_store"] == 0,
           f"reuse={l['planned_reuse']} store={l['planned_store']}")

    # T7
    checked(ca, Q)
    checked(ca, Q)
    cb.execute("CREATE INDEX ON axr_wt (o_custkey)")
    ok, l = checked(ca, Q)
    record("T7 DDL clears", ok and l["planned_reuse"] == 0, f"reuse={l['planned_reuse']}")

    cb.execute("DROP TABLE axr_wt")
    ca.execute("SELECT axr_stats()")
    st = json.loads(ca.fetchone()[0])
    record("no writer left registered", st["open_writers"] == 0, f"open_writers={st['open_writers']} "
           f"writer_clears={st['writer_clears']}")
    print(f"writes: {bad} bad of {len(res)}")
    sys.exit(2 if bad else 0)


if __name__ == "__main__":
    main()
