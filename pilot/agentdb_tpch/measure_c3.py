#!/usr/bin/env python3
"""Pilot C3 measurement (PLAN_C3.md): re-execute every distinct statement of the SF10 C2 runs in isolation.

For each distinct normalized statement: isolated time, row/col counts, order-insensitive result hash,
EXPLAIN (ANALYZE, FORMAT JSON) plan, sqlglot canonical form; for (乙)-eligible exploratory aggregates, the same
statement on a 1% join-consistent sample (orders/lineitem sampled by hash of the order key) with COUNT/SUM outputs
scaled by 100, its time and its max relative error vs the full result.
Appends one JSON line per statement to runs/agentdb_tpch/c3_measure.jsonl (resumable).
"""
import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

import psycopg2
import sqlglot
from sqlglot import exp

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from agent import _norm_val  # noqa: E402
from analyze import is_meta, norm  # noqa: E402

BIG = {"lineitem", "orders"}
SAMPLE = {"lineitem": "lineitem_s1", "orders": "orders_s1"}
SCALE = 100.0


def statements(run_dirs):
    """Distinct normalized statements of the runs: {key: {"sql", "exploratory": bool}}."""
    out = {}
    for rd in run_dirs:
        d = sorted((ROOT / rd).glob("2*/"))[-1]
        steps = [json.loads(l) for l in open(d / "steps.jsonl")]
        for s in steps:
            if s.get("tool") == "execute_sql" and s.get("sql") and s.get("ok"):
                k = norm(s["sql"])
                out.setdefault(k, {"sql": s["sql"], "exploratory": False, "final": False})["exploratory"] = True
        for a in map(json.loads, open(d / "attempts.jsonl")):
            if a.get("final_sql"):
                k = norm(a["final_sql"])
                out.setdefault(k, {"sql": a["final_sql"], "exploratory": False, "final": False})["final"] = True
    return out


def result_hash(rows):
    norm_rows = sorted("|".join(sorted(_norm_val(v) for v in r)) for r in rows)
    return hashlib.sha1("\n".join(norm_rows).encode()).hexdigest()


def tpch_schema(cur):
    cur.execute("SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name IN ('region','nation','part','supplier','partsupp',"
                "'customer','orders','lineitem')")
    sch = {}
    for t, c, ty in cur.fetchall():
        sch.setdefault(t, {})[c] = ty
    return sch


def canonical(sql, schema):
    try:
        from sqlglot.optimizer import optimize
        return optimize(sqlglot.parse_one(sql, read="postgres"), schema=schema, dialect="postgres").sql(
            dialect="postgres", normalize=True)
    except Exception:
        return None


def eligible(sql):
    """(乙): exploratory aggregate over lineitem and/or orders (time threshold applied by the caller)."""
    try:
        t = sqlglot.parse_one(sql, read="postgres")
    except Exception:
        return False
    tables = {x.name.lower() for x in t.find_all(exp.Table)}
    has_agg = any(True for _ in t.find_all(exp.AggFunc)) or any(True for _ in t.find_all(exp.Group))
    return bool(tables & BIG) and has_agg


def sample_rewrite(sql):
    """Replace lineitem/orders by their 1% samples (keeping the original name as alias); return (sql, scaled_idx)
    where scaled_idx = indexes of outermost projections that are COUNT/SUM aggregates (to be scaled by 100)."""
    t = sqlglot.parse_one(sql, read="postgres")
    for tb in t.find_all(exp.Table):
        name = tb.name.lower()
        if name in SAMPLE:
            alias = tb.alias or name
            tb.set("this", exp.to_identifier(SAMPLE[name]))
            tb.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
    scaled = []
    outer = t if isinstance(t, exp.Select) else t.find(exp.Select)
    if outer is not None:
        for i, e in enumerate(outer.expressions):
            inner = e.this if isinstance(e, exp.Alias) else e
            if isinstance(inner, (exp.Count, exp.Sum)):
                scaled.append(i)
    return t.sql(dialect="postgres"), scaled


def max_rel_error(full_rows, samp_rows, scaled):
    def split(r):
        key, nums = [], []
        for i, v in enumerate(r):
            try:
                f = float(v)
                if hasattr(v, "isoformat"):
                    raise ValueError
                nums.append(f * (SCALE if i in scaled else 1.0))
            except (TypeError, ValueError):
                key.append(_norm_val(v))
        return tuple(key), nums
    S = {}
    for r in samp_rows:
        k, n = split(r)
        S.setdefault(k, n)
    worst = 0.0
    for r in full_rows:
        k, n = split(r)
        if k not in S:
            return 1.0
        for a, b in zip(S[k], n):
            worst = max(worst, abs(a - b) / max(abs(b), 1e-9))
    return min(worst, 1.0) if full_rows else 0.0


def timed(cur, sql):
    t = time.perf_counter()
    cur.execute(sql)
    rows = cur.fetchall() if cur.description else []
    return time.perf_counter() - t, rows, (len(cur.description) if cur.description else 0)


def ensure_samples(db_uri):
    c = psycopg2.connect(db_uri)
    c.autocommit = True
    cur = c.cursor()
    for big, s, key in [("orders", "orders_s1", "o_orderkey"), ("lineitem", "lineitem_s1", "l_orderkey")]:
        cur.execute(f"SELECT to_regclass('{s}')")
        if cur.fetchone()[0] is None:
            cur.execute(f"CREATE TABLE {s} AS SELECT * FROM {big} WHERE abs(hashint8({key})) % 100 = 0")
            cur.execute(f"ANALYZE {s}")
    cur.execute("SELECT (SELECT count(*) FROM orders_s1)::float / (SELECT count(*) FROM orders), "
                "(SELECT count(*) FROM lineitem_s1)::float / (SELECT count(*) FROM lineitem)")
    frac = cur.fetchone()
    c.close()
    return frac


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--runs", nargs="+", default=["runs/agentdb_tpch/SF10_N4", "runs/agentdb_tpch/SF10_N16"])
    ap.add_argument("--out", default="runs/agentdb_tpch/c3_measure.jsonl")
    ap.add_argument("--timeout_s", type=int, default=300)
    a = ap.parse_args()
    frac = ensure_samples(a.db_uri)
    print("sample fractions (orders, lineitem):", frac, flush=True)
    stmts = statements(a.runs)
    out = ROOT / a.out
    done = {json.loads(l)["key"] for l in open(out)} if out.exists() else set()
    conn = psycopg2.connect(a.db_uri)
    conn.set_session(readonly=True, autocommit=True)
    cur = conn.cursor()
    cur.execute(f"SET statement_timeout = '{a.timeout_s}s'")
    schema = tpch_schema(cur)
    todo = sorted(k for k in stmts if k not in done)
    print(f"{len(stmts)} distinct statements, {len(todo)} to do", flush=True)
    for i, k in enumerate(todo):
        info = stmts[k]
        sql = info["sql"]
        rec = {"key": k, "sql": sql, "exploratory": info["exploratory"], "final": info["final"],
               "meta": is_meta(sql), "canonical": canonical(sql, schema)}
        try:
            t, rows, ncols = timed(cur, sql)
            rec |= {"ok": True, "time_s": t, "n_rows": len(rows), "n_cols": ncols, "result_hash": result_hash(rows)}
        except Exception as e:
            conn.rollback() if not conn.autocommit else None
            rec |= {"ok": False, "time_s": float(a.timeout_s) if "timeout" in str(e).lower() else None,
                    "error": str(e).splitlines()[0][:200]}
            rows = None
        if rec["ok"] and not rec["meta"]:
            try:
                cur.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + sql)
                rec["plan"] = cur.fetchone()[0][0]
            except Exception as e:
                rec["plan_error"] = str(e).splitlines()[0][:200]
        if rec["ok"] and info["exploratory"] and not rec["meta"] and rec["time_s"] >= 0.5 and eligible(sql):
            try:
                ssql, scaled = sample_rewrite(sql)
                ts, srows, _ = timed(cur, ssql)
                rec["approx"] = {"time_s": ts, "scaled_cols": scaled, "max_rel_err": max_rel_error(rows, srows, scaled),
                                 "sql": ssql}
            except Exception as e:
                rec["approx"] = {"error": str(e).splitlines()[0][:200]}
        with open(out, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        if i % 25 == 0:
            print(f"{i}/{len(todo)}", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
