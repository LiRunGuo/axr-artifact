#!/usr/bin/env python3
"""AXR consistency with per-relation invalidation (axr.invalidation = table; PLAN_E14.md Part H / T1).
TPC-H SF1; scratch tables only (axr_wt, axr_wt2 copied from orders; axr_log; FK pair; partitioned table).
Every AXR result is compared with the same statement run with axr.mode = off in the same session at that time.

  TT1 committed UPDATE of axr_wt: results on axr_wt are fresh, results on axr_wt2 are still reused
  TT2 open writer on axr_wt: no reuse/store for statements reading axr_wt; axr_wt2 reuses and stores; rollback
  TT3 open writer on an unrelated table: everything keeps reusing
  TT4 trigger on axr_log that updates axr_wt2: the write done by the trigger invalidates axr_wt2's results
  TT5 ON DELETE CASCADE: the cascaded delete invalidates the child table's results
  TT6 write to a partitioned table: global fallback (whole cache cleared)
  TT7 stress: readers and a committing writer concurrently; AXR results never older than an earlier plain read
At the end no writer may remain registered.

  writes_table.py --db_uri postgresql://postgres@/tpch?host=...   (server started with axr.invalidation = table)
"""
import argparse
import json
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from writes import checked, conn, last, rows  # noqa: E402

QA = "SELECT o_orderstatus, count(*), sum(o_totalprice) FROM axr_wt GROUP BY 1"
QB = "SELECT o_orderpriority, count(*), sum(o_totalprice) FROM axr_wt2 GROUP BY 1"
QB2 = "SELECT o_orderstatus, max(o_totalprice) FROM axr_wt2 GROUP BY 1"
QC = "SELECT count(*), sum(v) FROM axr_child"
QSUM = "SELECT sum(o_totalprice) FROM axr_wt"


def stats(cur):
    cur.execute("SELECT axr_stats()")
    return json.loads(cur.fetchone()[0])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    a = ap.parse_args()
    A, B = conn(a.db_uri), conn(a.db_uri)
    ca, cb = A.cursor(), B.cursor()
    ca.execute("SHOW axr.invalidation")
    assert ca.fetchone()[0] == "table", "start the server with axr.invalidation = table"
    for s in ["DROP TABLE IF EXISTS axr_wt, axr_wt2, axr_log, axr_child, axr_parent, axr_part CASCADE",
              "CREATE TABLE axr_wt AS SELECT * FROM orders WHERE o_orderkey % 3 = 0",
              "CREATE TABLE axr_wt2 AS SELECT * FROM orders WHERE o_orderkey % 3 = 0",
              "CREATE TABLE axr_log (id int)",
              "CREATE TABLE axr_parent (id int PRIMARY KEY)",
              "CREATE TABLE axr_child (pid int REFERENCES axr_parent ON DELETE CASCADE, v int)",
              "INSERT INTO axr_parent SELECT g FROM generate_series(1, 100) g",
              "INSERT INTO axr_child SELECT 1 + g % 100, g FROM generate_series(1, 100000) g",
              "CREATE TABLE axr_part (k int, v int) PARTITION BY RANGE (k)",
              "CREATE TABLE axr_part_1 PARTITION OF axr_part FOR VALUES FROM (0) TO (1000000)",
              "ANALYZE"]:
        cb.execute(s)
    ca.execute("SELECT axr_reset()")
    res, bad = [], 0

    def record(name, ok, extra=""):
        nonlocal bad
        bad += not ok
        res.append((name, ok))
        print(f"{'ok ' if ok else 'BAD'} {name} {extra}", flush=True)

    def warm(*qs):
        ok = True
        for q in qs:
            ok &= checked(ca, q)[0]
            ok &= checked(ca, q)[0]
        return ok

    # TT1
    w = warm(QA, QB)
    s0 = stats(ca)
    cb.execute("UPDATE axr_wt SET o_totalprice = o_totalprice + 1 WHERE o_orderkey % 10 = 0")
    okA, lA = checked(ca, QA)
    okB, lB = checked(ca, QB)
    s1 = stats(ca)
    record("TT1 update axr_wt: axr_wt fresh, axr_wt2 still reused",
           w and okA and okB and lA["planned_reuse"] == 0 and lB["planned_reuse"] >= 1
           and s1["writer_clears"] == s0["writer_clears"] and s1["rel_registrations"] > s0["rel_registrations"],
           f"A reuse={lA['planned_reuse']} B reuse={lB['planned_reuse']} clears {s0['writer_clears']}->{s1['writer_clears']}")

    # TT2
    warm(QA)
    B.autocommit = False
    cb.execute("UPDATE axr_wt SET o_totalprice = o_totalprice + 1000 WHERE o_orderkey % 5 = 0")
    rows(cb, QA)
    lb = last(cb)
    okA, lA = checked(ca, QA)
    okB, lB = checked(ca, QB)
    okB2, lB2 = checked(ca, QB2)
    record("TT2 open writer on axr_wt: no reuse/store on axr_wt; axr_wt2 reuses and stores",
           okA and okB and okB2 and lA["planned_reuse"] == 0 and lA["planned_store"] == 0 and lb["planned_store"] == 0
           and lB["planned_reuse"] >= 1 and lB2["planned_store"] >= 1,
           f"A reuse={lA['planned_reuse']} store={lA['planned_store']} B reuse={lB['planned_reuse']} "
           f"B2 store={lB2['planned_store']}")
    B.rollback()
    B.autocommit = True
    ok1 = warm(QA)
    ok2, l2 = checked(ca, QA)
    record("TT2 after rollback: correct and reuse resumes", ok1 and ok2 and l2["planned_reuse"] >= 1)

    # TT3
    warm(QA, QB)
    B.autocommit = False
    cb.execute("INSERT INTO axr_log VALUES (1)")
    okA, lA = checked(ca, QA)
    okB, lB = checked(ca, QB)
    B.commit()
    B.autocommit = True
    okA2, lA2 = checked(ca, QA)
    record("TT3 writer on an unrelated table: reuse continues (open and after commit)",
           okA and okB and okA2 and lA["planned_reuse"] >= 1 and lB["planned_reuse"] >= 1 and lA2["planned_reuse"] >= 1)

    # TT4
    cb.execute("CREATE FUNCTION axr_trg() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
               "UPDATE axr_wt2 SET o_totalprice = o_totalprice + 7 WHERE o_orderkey = 3; RETURN NULL; END $$")
    cb.execute("CREATE TRIGGER axr_t AFTER INSERT ON axr_log FOR EACH ROW EXECUTE FUNCTION axr_trg()")
    warm(QB)
    cb.execute("INSERT INTO axr_log VALUES (2)")
    okB, lB = checked(ca, QB)
    record("TT4 trigger writes axr_wt2: axr_wt2's results fresh", okB and lB["planned_reuse"] == 0,
           f"reuse={lB['planned_reuse']}")

    # TT5
    warm(QC)
    cb.execute("DELETE FROM axr_parent WHERE id <= 10")
    okC, lC = checked(ca, QC)
    record("TT5 cascaded delete: child's results fresh", okC and lC["planned_reuse"] == 0, f"reuse={lC['planned_reuse']}")

    # TT6
    warm(QA)
    s0 = stats(ca)
    cb.execute("INSERT INTO axr_part VALUES (1, 1)")
    okA, lA = checked(ca, QA)
    s1 = stats(ca)
    record("TT6 partitioned target: global fallback clears everything",
           okA and lA["planned_reuse"] == 0 and s1["global_fallbacks"] > s0["global_fallbacks"]
           and s1["writer_clears"] > s0["writer_clears"],
           f"fallbacks {s0['global_fallbacks']}->{s1['global_fallbacks']}")

    # TT7: writer adds +1 per commit, so sum(o_totalprice) only grows; an AXR read must never return less than a
    # plain read issued before it in the same session; axr_wt2 must stay at its value
    cb.execute("DROP TRIGGER axr_t ON axr_log")
    base_b = rows(ca, QB)
    stop, errs = threading.Event(), []

    def writer():
        c = conn(a.db_uri, axr=False)
        cur = c.cursor()
        i = 0
        while not stop.is_set() and i < 300:
            cur.execute("UPDATE axr_wt SET o_totalprice = o_totalprice + 1 WHERE o_orderkey = 3")
            if i % 5 == 0:
                cur.execute("INSERT INTO axr_log VALUES (%s)", (i,))
            i += 1

    def reader(k):
        c = conn(a.db_uri)
        cur = c.cursor()
        for _ in range(60):
            cur.execute("SET axr.mode = off")
            cur.execute(QSUM)
            v_off = cur.fetchone()[0]
            cur.execute("SET axr.mode = subplan")
            cur.execute(QSUM)
            v_axr = cur.fetchone()[0]
            if v_axr < v_off:
                errs.append(f"reader {k}: stale {v_axr} < {v_off}")
            if rows(cur, QB) != base_b:
                errs.append(f"reader {k}: axr_wt2 changed")

    th = [threading.Thread(target=writer)] + [threading.Thread(target=reader, args=(k,)) for k in range(3)]
    for t in th:
        t.start()
    for t in th[1:]:
        t.join()
    stop.set()
    th[0].join()
    record("TT7 concurrent readers and writer: never stale", not errs, "; ".join(errs[:3]))

    st = stats(ca)
    record("end: no writer registered", st["open_writers"] == 0 and st["open_rel_writers"] == 0,
           f"open={st['open_writers']} rel={st['open_rel_writers']}")
    cb.execute("DROP TABLE IF EXISTS axr_wt, axr_wt2, axr_log, axr_child, axr_parent, axr_part CASCADE")
    cb.execute("DROP FUNCTION IF EXISTS axr_trg()")
    print(json.dumps({"passed": len(res) - bad, "failed": bad, "stats": st}))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
