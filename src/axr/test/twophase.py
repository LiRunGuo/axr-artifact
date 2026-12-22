#!/usr/bin/env python3
"""AXR consistency under two-phase commit (TPC-H SF1, scratch tables only; server with max_prepared_transactions > 0).

The race: a statement takes its snapshot, a writer's transaction then becomes visible, and only after that does the
statement claim a store. Its result predates the write and must not be stored. The race is produced deterministically:
axr_slow() is declared IMMUTABLE but sleeps, and an Append runs it after the statement's snapshot is taken and before
the store of its second branch is first executed.

  P1 prepared UPDATE: invisible (old results correct) until COMMIT PREPARED, fresh afterwards
  P2 the race with an ordinary COMMIT (control: covered by the ring since the first version)
  P3 the race with COMMIT PREPARED
  P4 ROLLBACK PREPARED: results stay correct and reuse resumes
  P5 failing COMMIT PREPARED (unknown gid; inside a transaction block): no writer stays registered
  P6 stress: every write commits in two phases while three readers check that AXR never returns an older sum
At the end no writer may remain registered.

  twophase.py --db_uri postgresql://postgres@/tpch?host=...
"""
import argparse
import json
import sys
import threading
import time
from pathlib import Path

import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parent))
from writes import checked, conn  # noqa: E402

QSUM = "SELECT sum(o_totalprice) FROM axr_wt"
QRACE = "SELECT axr_slow(id)::numeric FROM axr_one UNION ALL SELECT sum(o_totalprice) FROM axr_wt"
UPD = "UPDATE axr_wt SET o_totalprice = o_totalprice + 1 WHERE o_orderkey % 10 = 0"


def stats(cur):
    cur.execute("SELECT axr_stats()")
    return json.loads(cur.fetchone()[0])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--stress_reads", type=int, default=150)
    a = ap.parse_args()
    A, B, C = conn(a.db_uri), conn(a.db_uri), conn(a.db_uri)
    ca, cb, cc = A.cursor(), B.cursor(), C.cursor()
    ca.execute("SHOW max_prepared_transactions")
    assert int(ca.fetchone()[0]) > 0, "start the server with max_prepared_transactions > 0"
    for s in ["DROP TABLE IF EXISTS axr_wt, axr_one",
              "CREATE TABLE axr_wt AS SELECT * FROM orders WHERE o_orderkey % 3 = 0",
              "CREATE TABLE axr_one AS SELECT 1 AS id",
              "CREATE OR REPLACE FUNCTION axr_slow(int) RETURNS int IMMUTABLE LANGUAGE plpgsql AS "
              "$$ BEGIN PERFORM pg_sleep(2); RETURN $1; END $$",
              "ANALYZE axr_wt", "ANALYZE axr_one"]:
        cb.execute(s)
    for c in (ca, cc):
        c.execute("SET max_parallel_workers_per_gather = 0")
    cc.execute("SELECT axr_slow(1)")  # the first call plans the function's own statement, which would reset axr_last()
    res, bad = [], 0

    def record(name, ok, extra=""):
        nonlocal bad
        bad += not ok
        res.append((name, ok))
        print(f"{'ok ' if ok else 'BAD'} {name} {extra}", flush=True)

    # P1
    ca.execute("SELECT axr_reset()")
    ok0 = checked(ca, QSUM)[0] and checked(ca, QSUM)[0]
    cb.execute("BEGIN")
    cb.execute(UPD)
    cb.execute("PREPARE TRANSACTION 'axr_p1'")
    ok1 = checked(ca, QSUM)[0]
    ok2, l2 = checked(ca, QSUM)
    cb.execute("COMMIT PREPARED 'axr_p1'")
    ok3, l3 = checked(ca, QSUM)
    record("P1 prepared write invisible until COMMIT PREPARED, fresh afterwards",
           ok0 and ok1 and ok2 and l2["planned_reuse"] >= 1 and ok3 and l3["planned_reuse"] == 0,
           f"reuse while prepared={l2['planned_reuse']} after={l3['planned_reuse']}")

    def race(finish):
        """reader takes its snapshot, sleeps in axr_slow; `finish` makes a write visible; the reader then stores"""
        out = {}

        def reader():
            cc.execute(QRACE)
            out["got"] = [r[0] for r in cc.fetchall()]
            cc.execute("SELECT axr_last()")
            out["last"] = json.loads(cc.fetchone()[0])

        t = threading.Thread(target=reader)
        t.start()
        time.sleep(1.0)
        finish()
        done_in_time = t.is_alive()  # the write ended while the reader was still asleep
        t.join()
        ok, l = checked(ca, QSUM)  # a later statement with a new snapshot must see the write
        return done_in_time, ok, l, out["last"]

    # P2: BEGIN + UPDATE + COMMIT all inside the reader's sleep, so the reader was planned with AXR enabled
    ca.execute("SELECT axr_reset()")
    timely, ok, l, rl = race(lambda: cb.execute(UPD))
    record("P2 race with COMMIT: the older snapshot stores nothing stale", timely and rl["planned_store"] >= 1 and ok,
           f"planned_store={rl['planned_store']} published={rl['published']} later reuse={l['planned_reuse']}")

    # P3: prepared before the reader starts, committed inside its sleep
    ca.execute("SELECT axr_reset()")
    cb.execute("BEGIN")
    cb.execute(UPD)
    cb.execute("PREPARE TRANSACTION 'axr_p3'")
    timely, ok, l, rl = race(lambda: cb.execute("COMMIT PREPARED 'axr_p3'"))
    record("P3 race with COMMIT PREPARED: the older snapshot stores nothing stale",
           timely and rl["planned_store"] >= 1 and ok,
           f"planned_store={rl['planned_store']} published={rl['published']} later reuse={l['planned_reuse']}")

    # P4
    ca.execute("SELECT axr_reset()")
    cb.execute("BEGIN")
    cb.execute(UPD)
    cb.execute("PREPARE TRANSACTION 'axr_p4'")
    cb.execute("ROLLBACK PREPARED 'axr_p4'")
    ok1 = checked(ca, QSUM)[0]
    ok2, l2 = checked(ca, QSUM)
    record("P4 ROLLBACK PREPARED: correct, reuse resumes", ok1 and ok2 and l2["planned_reuse"] >= 1,
           f"reuse={l2['planned_reuse']}")

    # P5
    errs = 0
    for block in (False, True):
        try:
            if block:
                cb.execute("BEGIN")
            cb.execute("COMMIT PREPARED 'axr_no_such_gid'")
        except psycopg2.Error:
            errs += 1
        if block:
            cb.execute("ROLLBACK")
    st = stats(ca)
    ok1 = checked(ca, QSUM)[0]
    ok2, l2 = checked(ca, QSUM)
    record("P5 failing COMMIT PREPARED leaves no writer behind",
           errs == 2 and st["open_writers"] == 0 and ok1 and ok2 and l2["planned_reuse"] >= 1,
           f"errors={errs} open={st['open_writers']}")

    # P6: every committed write adds 1, so the sum only grows
    stop, stale, n_commits = threading.Event(), [], [0]

    def writer():
        c = conn(a.db_uri, axr=False)
        cur = c.cursor()
        while not stop.is_set():
            cur.execute("BEGIN")
            cur.execute("UPDATE axr_wt SET o_totalprice = o_totalprice + 1 WHERE o_orderkey = 3")
            cur.execute("PREPARE TRANSACTION 'axr_p6'")
            cur.execute("COMMIT PREPARED 'axr_p6'")
            n_commits[0] += 1
            time.sleep(0.02)

    def reader(k):
        cur = conn(a.db_uri).cursor()
        for _ in range(a.stress_reads):
            cur.execute("SET axr.mode = off")
            cur.execute(QSUM)
            v_off = cur.fetchone()[0]
            cur.execute("SET axr.mode = subplan")
            cur.execute(QSUM)
            v_axr = cur.fetchone()[0]
            if v_axr < v_off:
                stale.append(f"reader {k}: {v_axr} < {v_off}")

    th = [threading.Thread(target=reader, args=(k,)) for k in range(3)]
    w = threading.Thread(target=writer)
    w.start()
    for t in th:
        t.start()
    for t in th:
        t.join()
    stop.set()
    w.join()
    record("P6 stress with two-phase writes: never stale", not stale and n_commits[0] > 20,
           f"commits={n_commits[0]} " + "; ".join(stale[:3]))

    st = stats(ca)
    record("end: no writer registered", st["open_writers"] == 0 and st["open_rel_writers"] == 0,
           f"open={st['open_writers']} rel={st['open_rel_writers']}")
    cb.execute("DROP TABLE IF EXISTS axr_wt, axr_one")
    cb.execute("DROP FUNCTION IF EXISTS axr_slow(int)")
    print(json.dumps({"passed": len(res) - bad, "failed": bad, "stats": st}))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
