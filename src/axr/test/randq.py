#!/usr/bin/env python3
"""Random-query differential test of AXR (review r1, W7; PLAN_E9.md Amendment 2). Generates random TPC-H queries
from a small set of building blocks (foreign-key joins, filters with few literal values, grouping, aggregates,
IN / EXISTS / scalar sub-queries, CTEs, window functions, ORDER BY with a total order and LIMIT), so that subtrees
recur across queries. Every query runs with AXR off, then twice with AXR on (the cache persists across queries);
results are compared exactly (str() of every value, as multisets). Any difference is a failure.

  randq.py --db_uri postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf1 --n 2000 --seed 0
Writes runs/axr_tests/randq_<time>.json (counts, reuse statistics, every failing query).
"""
import argparse
import json
import random
import time
from collections import Counter
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[3]
# table -> (alias, primary-key columns)
T = {"lineitem": ("l", ["l_orderkey", "l_linenumber"]), "orders": ("o", ["o_orderkey"]),
     "customer": ("c", ["c_custkey"]), "nation": ("n", ["n_nationkey"]), "region": ("r", ["r_regionkey"]),
     "part": ("p", ["p_partkey"]), "supplier": ("s", ["s_suppkey"]), "partsupp": ("ps", ["ps_partkey", "ps_suppkey"])}
EDGES = [("lineitem", "orders", "l_orderkey = o_orderkey"), ("orders", "customer", "o_custkey = c_custkey"),
         ("customer", "nation", "c_nationkey = n_nationkey"), ("nation", "region", "n_regionkey = r_regionkey"),
         ("lineitem", "part", "l_partkey = p_partkey"), ("lineitem", "supplier", "l_suppkey = s_suppkey"),
         ("partsupp", "part", "ps_partkey = p_partkey"), ("partsupp", "supplier", "ps_suppkey = s_suppkey")]
FILTERS = {
    "lineitem": ["l_shipdate < date '{y}-01-01'", "l_shipdate >= date '{y}-07-01'", "l_discount between 0.05 and 0.07",
                 "l_quantity < {q}", "l_returnflag = '{rf}'", "l_shipmode in ('MAIL', 'SHIP')"],
    "orders": ["o_orderdate >= date '{y}-01-01'", "o_orderdate < date '{y}-04-01'", "o_orderstatus = '{os}'",
               "o_orderpriority = '1-URGENT'"],
    "customer": ["c_mktsegment = '{seg}'", "c_acctbal > {bal}"],
    "nation": ["n_name in ('FRANCE', 'GERMANY', 'BRAZIL')", "n_nationkey < {nk}"],
    "region": ["r_name = '{reg}'"],
    "part": ["p_size < {ps}", "p_type like '%BRASS'", "p_brand = 'Brand#{b}'", "p_container like 'SM%'"],
    "supplier": ["s_acctbal > {bal}", "s_comment not like '%Customer%Complaints%'"],
    "partsupp": ["ps_availqty > {aq}", "ps_supplycost < {sc}"],
}
LIT = {"y": [1994, 1995, 1996], "q": [10, 25], "rf": ["R", "N"], "os": ["F", "O"], "seg": ["BUILDING", "MACHINERY"],
       "bal": [0, 5000], "nk": [10, 20], "reg": ["EUROPE", "ASIA"], "ps": [10, 30], "b": [12, 23, 34], "aq": [1000, 5000],
       "sc": [100, 500]}
GROUP = {"lineitem": ["l_returnflag", "l_linestatus", "l_shipmode"], "orders": ["o_orderstatus", "o_orderpriority"],
         "customer": ["c_mktsegment"], "nation": ["n_name"], "region": ["r_name"], "part": ["p_brand", "p_size"],
         "supplier": ["s_nationkey"], "partsupp": []}
NUM = {"lineitem": ["l_extendedprice", "l_quantity", "l_extendedprice * (1 - l_discount)"],
       "orders": ["o_totalprice"], "customer": ["c_acctbal"], "nation": [], "region": [], "part": ["p_retailprice"],
       "supplier": ["s_acctbal"], "partsupp": ["ps_supplycost * ps_availqty", "ps_availqty"]}


def join(rng, k):
    tabs = [rng.choice(list(T))]
    conds = []
    while len(tabs) < k:
        cand = [(a, b, c) for a, b, c in EDGES if (a in tabs) != (b in tabs)]
        if not cand:
            break
        a, b, c = rng.choice(cand)
        tabs.append(b if a in tabs else a)
        conds.append(c)
    return tabs, conds


def filters(rng, tabs, n):
    pool = [f for t in tabs for f in FILTERS[t]]
    return [f.format(**{k: rng.choice(v) for k, v in LIT.items()}) for f in rng.sample(pool, min(n, len(pool)))]


def from_where(tabs, conds, filt):
    w = conds + filt
    return f"FROM {', '.join(tabs)}" + (f" WHERE {' AND '.join(w)}" if w else "")


def gen(rng):
    tabs, conds = join(rng, rng.choice([1, 2, 2, 3, 3, 4]))
    filt = filters(rng, tabs, rng.choice([0, 1, 1, 2, 3]))
    groups = [g for t in tabs for g in GROUP[t]]
    nums = [x for t in tabs for x in NUM[t]] or ["1"]
    kind = rng.choice(["agg", "agg", "agg", "topk", "in", "exists", "cte", "window", "having_sub"])
    if kind == "in" or kind == "exists":  # semi-join against a filtered, possibly grouped sub-query
        st, sc = join(rng, rng.choice([1, 2]))
        if "orders" not in tabs and "orders" not in st:
            kind = "agg"
        else:
            sf = filters(rng, st, rng.choice([1, 2]))
            if kind == "in":
                outer = "o_orderkey" if "orders" in tabs else ("l_orderkey" if "lineitem" in tabs else None)
                inner_col = "o_orderkey" if "orders" in st else ("l_orderkey" if "lineitem" in st else None)
                if outer and inner_col:
                    sub = f"SELECT {inner_col} {from_where(st, sc, sf)}"
                    filt = filt + [f"{outer} IN ({sub})"]
            else:
                if "orders" in tabs and "lineitem" in st and "orders" not in st:
                    filt = filt + [f"EXISTS (SELECT 1 {from_where(st, sc, sf + ['l_orderkey = o_orderkey'])})"]
            kind = "agg"
    if kind == "topk":
        cols = [c for t in tabs for c in T[t][1]] + rng.sample(nums, min(1, len(nums)))
        order = ", ".join(f"{c} DESC" if i == len(cols) - 1 else c for i, c in enumerate(cols))
        return f"SELECT {', '.join(cols)} {from_where(tabs, conds, filt)} ORDER BY {order} LIMIT {rng.choice([10, 50])}"
    g = rng.sample(groups, min(rng.choice([0, 1, 2]), len(groups)))
    aggs = ["count(*)"] + [f"{rng.choice(['sum', 'min', 'max', 'avg'])}({x})" for x in rng.sample(nums, min(2, len(nums)))]
    sel = ", ".join(g + aggs)
    gb = f" GROUP BY {', '.join(g)}" if g else ""
    base = f"SELECT {sel} {from_where(tabs, conds, filt)}{gb}"
    if kind == "having_sub" and g:
        x = rng.choice(nums)
        return (f"SELECT {', '.join(g)}, sum({x}) AS v {from_where(tabs, conds, filt)}{gb} HAVING sum({x}) > "
                f"(SELECT sum({x}) * 0.01 {from_where(tabs, conds, filt)})")
    if kind == "cte" and g:
        return (f"WITH t AS ({base}) SELECT t.*, (SELECT count(*) FROM t) AS n FROM t "
                f"WHERE {g[0]} IS NOT NULL")
    if kind == "window" and g:
        return (f"SELECT {', '.join(g)}, count(*) AS c, rank() OVER (ORDER BY count(*) DESC, {', '.join(g)}) AS rk "
                f"{from_where(tabs, conds, filt)}{gb}")
    return base


def run(cur, sql):
    cur.execute(sql)
    return Counter(tuple(str(v) for v in r) for r in cur.fetchall())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--n", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--timeout_s", type=int, default=60)
    ap.add_argument("--shard", default="0/1", help="k/n: run only every n-th query of the sequence, from the k-th")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    conn = psycopg2.connect(a.db_uri)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"SET statement_timeout = '{a.timeout_s}s'")
    for k, v in {"axr.min_cost": "0", "axr.policy": "all", "axr.coverage": "full", "axr.superset": "on",
                 "axr.inflight": "on", "axr.evict": "lru", "axr.max_entry_mb": "0"}.items():
        cur.execute(f"SET {k} = %s", (v,))
    cur.execute("SELECT axr_reset()")
    stats = Counter()
    shard_k, shard_n = map(int, a.shard.split("/"))
    fails, t0 = [], time.time()
    for i in range(a.n):
        sql = gen(rng)
        if i % shard_n != shard_k:
            continue
        try:
            cur.execute("SET axr.mode = off")
            ref = run(cur, sql)
        except Exception as e:  # noqa: BLE001
            stats["skipped_error_off"] += 1
            conn.rollback() if not conn.autocommit else None
            if "timeout" in str(e):
                stats["timeout"] += 1
            continue
        cur.execute("SET axr.mode = subplan")
        for rep in (1, 2):
            try:
                res = run(cur, sql)
            except Exception as e:  # noqa: BLE001
                fails.append({"i": i, "rep": rep, "sql": sql, "error": str(e).splitlines()[0][:300]})
                continue
            cur.execute("SELECT axr_last()")
            last = json.loads(cur.fetchone()[0])
            stats[f"reuse_rep{rep}"] += last.get("planned_reuse", 0) > 0
            stats["stores"] += last.get("published", 0)
            if res != ref:
                fails.append({"i": i, "rep": rep, "sql": sql, "n_off": sum(ref.values()), "n_on": sum(res.values())})
        stats["queries"] += 1
        if (i + 1) % 200 == 0:
            print(i + 1, dict(stats), "fails", len(fails), f"{time.time() - t0:.0f}s", flush=True)
    cur.execute("SELECT axr_stats()")
    out = {"n": a.n, "seed": a.seed, "shard": a.shard, "stats": dict(stats), "axr_stats": json.loads(cur.fetchone()[0]),
           "failures": fails, "seconds": time.time() - t0}
    od = ROOT / "runs/axr_tests"
    od.mkdir(parents=True, exist_ok=True)
    f = od / f"randq_{time.strftime('%Y%m%d_%H%M%S')}{'' if shard_n == 1 else f'_{shard_k}of{shard_n}'}.json"
    json.dump(out, open(f, "w"), indent=1)
    print(json.dumps({"out": str(f), **out["stats"], "failures": len(fails)}))
    if fails:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
