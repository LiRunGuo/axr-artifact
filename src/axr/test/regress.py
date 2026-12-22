#!/usr/bin/env python3
"""Targeted AXR regression queries (TPC-H schema): constructs whose output columns look alike but are not
(argument-less aggregates in different sub-queries, window functions, GROUPING()), plus stable functions.
Each query: off (reference), on (store), on (reuse); results must be equal as multisets.

  regress.py --db_uri postgresql://postgres@/tpch?host=...
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from agent import _norm_val  # noqa: E402

Q = [
    # count(*) of two different Aggs (TPC-DS Q88 pattern)
    "SELECT * FROM (SELECT count(*) FROM orders WHERE o_orderpriority = '1-URGENT') a, "
    "(SELECT count(*) FROM orders WHERE o_orderpriority = '2-HIGH') b, (SELECT count(*) FROM lineitem) c",
    # same, reversed order (must not reuse the first statement's columns crosswise)
    "SELECT * FROM (SELECT count(*) FROM orders WHERE o_orderpriority = '2-HIGH') b, "
    "(SELECT count(*) FROM orders WHERE o_orderpriority = '1-URGENT') a",
    # argument-less aggregates joined
    "SELECT x.n, y.n FROM (SELECT o_orderstatus s, count(*) n FROM orders GROUP BY 1) x "
    "JOIN (SELECT l_linestatus s, count(*) n FROM lineitem GROUP BY 1) y ON x.s = y.s",
    # window functions in two derived tables
    "SELECT a.r, b.r FROM (SELECT n_nationkey k, row_number() OVER (ORDER BY n_name) r FROM nation) a "
    "JOIN (SELECT n_nationkey k, row_number() OVER (ORDER BY n_comment) r FROM nation) b ON a.k = b.k",
    "SELECT n_regionkey, rank() OVER (PARTITION BY n_regionkey ORDER BY n_name), "
    "rank() OVER (PARTITION BY n_regionkey ORDER BY n_name DESC) FROM nation",
    # grouping sets with GROUPING()
    "SELECT o_orderstatus, o_orderpriority, GROUPING(o_orderstatus), GROUPING(o_orderpriority), count(*) "
    "FROM orders GROUP BY ROLLUP (o_orderstatus, o_orderpriority)",
    "SELECT o_orderpriority, o_orderstatus, GROUPING(o_orderpriority), count(*) "
    "FROM orders GROUP BY ROLLUP (o_orderpriority, o_orderstatus)",
    # INTERSECT / EXCEPT / UNION ALL
    "SELECT c_nationkey FROM customer INTERSECT SELECT s_nationkey FROM supplier",
    "SELECT count(*) FROM (SELECT o_custkey FROM orders WHERE o_orderpriority = '1-URGENT' UNION ALL "
    "SELECT o_custkey FROM orders WHERE o_orderpriority = '5-LOW') u",
    # stable function: must never be served from the cache
    "SELECT count(*) FROM orders WHERE o_orderdate < current_date - 10000",
    # correlated sub-query and CTE used twice
    "WITH t AS (SELECT o_custkey, sum(o_totalprice) s FROM orders GROUP BY 1) "
    "SELECT count(*) FROM t a JOIN t b ON a.o_custkey = b.o_custkey + 1",
    "SELECT count(*) FROM part p WHERE p_partkey < 300 AND p_retailprice > (SELECT avg(p2.p_retailprice) "
    "FROM part p2 WHERE p2.p_brand = p.p_brand)",
]


def rows(cur, sql):
    cur.execute(sql)
    return Counter(tuple(_norm_val(v) for v in r) for r in cur.fetchall())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    a = ap.parse_args()
    c = psycopg2.connect(a.db_uri)
    c.autocommit = True
    cur = c.cursor()
    cur.execute("SET statement_timeout = '600s'")
    cur.execute("SELECT axr_reset()")
    cur.execute("SET axr.min_cost = 0")
    cur.execute("SET axr.policy = 'all'")
    bad = 0
    for q in Q:
        cur.execute("SET axr.mode = off")
        ref = rows(cur, q)
        cur.execute("SET axr.mode = subplan")
        r1 = rows(cur, q)
        r2 = rows(cur, q)
        cur.execute("SELECT axr_last()")
        last = json.loads(cur.fetchone()[0])
        ok = r1 == ref and r2 == ref
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} reuse={last['planned_reuse']} store={last['planned_store']}  {q[:90]}",
              flush=True)
    print(f"regress: {bad} bad of {len(Q)}")
    sys.exit(2 if bad else 0)


if __name__ == "__main__":
    main()
