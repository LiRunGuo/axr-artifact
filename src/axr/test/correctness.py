#!/usr/bin/env python3
"""AXR correctness + quick timing check: replay recorded agent statement sequences with axr.mode=<mode> and compare
every result with the same statement run with axr.mode=off.

  correctness.py --db_uri ... --run runs/agentdb_tpch/SF1_N4 [--mode subplan] [--min_cost 0]

Results are compared as multisets of normalized rows (ORDER BY ties may legitimately reorder rows). Statements with
LIMIT whose result differs are reported separately as "limit_tie_suspect" (ties at the LIMIT boundary can select
different rows). EXPLAIN statements return a plan description, which shows AXR's Store/Reuse nodes by design; their
differences are reported as "explain_plan_diffs", not as mismatches (pilot/agentdb_obf/PLAN.md, Amendment 1).
Writes runs/axr_tests/correctness_<ts>.json.
"""
import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from agent import _norm_val  # noqa: E402
from analyze import norm  # noqa: E402


def sequence(run_dir):
    """All executed statements (exploration + needed finals) of a run, ordered by time, grouped by task."""
    d = sorted((ROOT / run_dir).glob("2*/"))[-1]
    steps = [json.loads(l) for l in open(d / "steps.jsonl")]
    A = [json.loads(l) for l in open(d / "attempts.jsonl")]
    ev, executed, last_t = [], {}, {}
    for s in steps:
        k = (s["question_id"], s["attempt"])
        last_t[k] = max(last_t.get(k, 0), s["llm_t_done"])
        if s.get("tool") == "execute_sql" and s.get("sql") and s.get("ok"):
            ev.append((s["t_exec"], s["question_id"], s["attempt"], s["sql"]))
            executed.setdefault(k, set()).add(norm(s["sql"]))
    for a in A:
        k = (a["question_id"], a["attempt"])
        if a.get("final_sql") and norm(a["final_sql"]) not in executed.get(k, set()):
            ev.append((last_t.get(k, 0) + 1e-3, a["question_id"], a["attempt"], a["final_sql"]))
    return sorted(ev)


def run(cur, sql, exact=False):
    """(seconds, normalized result multiset, error, exact result multiset if `exact`: str() of every value, no
    rounding or trimming)."""
    t = time.perf_counter()
    try:
        cur.execute(sql)
        rows = cur.fetchall() if cur.description else []
        dt = time.perf_counter() - t
        ex = Counter(tuple(str(v) for v in r) for r in rows) if exact else None
        return dt, Counter(tuple(_norm_val(v) for v in r) for r in rows), None, ex
    except Exception as e:
        return time.perf_counter() - t, None, str(e).splitlines()[0][:200], None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--mode", default="subplan")
    ap.add_argument("--min_cost", type=float, default=0.0)
    ap.add_argument("--limit", type=int, default=0, help="only the first k statements (0 = all)")
    ap.add_argument("--set", action="append", default=[], help="session setting applied to both passes, k=v")
    ap.add_argument("--exact", action="store_true", help="also compare results exactly (PLAN_E9.md Amendment 1)")
    a = ap.parse_args()
    seq = sequence(a.run)
    if a.limit:
        seq = seq[: a.limit]
    conn = psycopg2.connect(a.db_uri)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SET statement_timeout = '300s'")
    for kv in a.set:
        k, v = kv.split("=", 1)
        cur.execute(f"SET {k} = %s", (v,))
    # reference results with AXR off
    cur.execute("SET axr.mode = off")
    ref, t_off = {}, 0.0
    for _, _, _, sql in seq:
        k = norm(sql)
        if k not in ref:
            ref[k] = run(cur, sql, a.exact)
        t_off += ref[k][0]
    # replay with AXR on, starting from an empty cache
    cur.execute("SELECT axr_reset()")
    cur.execute(f"SET axr.mode = {a.mode}")
    cur.execute(f"SET axr.min_cost = {a.min_cost}")
    t_on, mism, lim_tie, nondet, err_new, per, explain, exact_only = 0.0, [], [], [], [], [], [], []
    t_off_seq = 0.0
    tag = None
    for _, qid, att, sql in seq:
        if tag != f"{qid}/{att}":
            tag = f"{qid}/{att}"
            cur.execute("SET axr.task = %s", (tag,))  # question/attempt, recorded with each cache event
        t_wall = time.time()
        t, res, err, ex = run(cur, sql, a.exact)
        cur.execute("SELECT axr_last()")
        last = json.loads(cur.fetchone()[0])
        r_t, r_res, r_err, r_ex = ref[norm(sql)]
        t_on += t
        t_off_seq += r_t
        per.append({"qid": qid, "attempt": att, "sql_norm": norm(sql), "t_wall": t_wall, "t_on": t, "t_off_ref": r_t,
                    "axr": last})
        if err and not r_err:
            err_new.append({"sql": sql[:300], "error": err})
        elif res is not None and r_res is not None and res != r_res:
            low = " ".join(sql.lower().split())
            if low.startswith("explain"):
                bucket = explain  # a plan description, not a query result; AXR's nodes appear in it by design
            elif "limit" in low and "order by" not in low:
                bucket = nondet  # LIMIT without ORDER BY: any N rows are a correct answer
            elif "limit" in low:
                bucket = lim_tie  # ORDER BY ... LIMIT: rows tied at the boundary may differ
            else:
                bucket = mism
            bucket.append({"sql": sql[:300], "n_on": sum(res.values()), "n_off": sum(r_res.values())})
        elif a.exact and ex is not None and r_ex is not None and ex != r_ex:
            exact_only.append({"sql": sql[:300], "limit": "limit" in sql.lower()})  # equal only after normalization
    cur.execute("SELECT axr_stats()")
    stats = json.loads(cur.fetchone()[0])
    out = {"run": a.run, "mode": a.mode, "min_cost": a.min_cost, "statements": len(seq), "distinct": len(ref),
           "settings": a.set, "mismatches": mism, "limit_tie_suspect": lim_tie, "nondeterministic_limit": nondet,
           "explain_plan_diffs": explain, "new_errors": err_new, "exact": a.exact, "exact_only_diffs": exact_only,
           "time_off_replayed_s": t_off_seq, "time_on_s": t_on, "axr_stats": stats}
    od = ROOT / "runs/axr_tests"
    od.mkdir(parents=True, exist_ok=True)
    json.dump(out | {"per_statement": per}, open(od / f"correctness_{time.strftime('%Y%m%d_%H%M%S')}.json", "w"), indent=1)
    print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in out.items()}))
    for m in mism[:5] + err_new[:5]:
        print("  !", m)
    if mism or err_new:
        sys.exit(2)  # lets scripts stop before running anything on top of a wrong build


if __name__ == "__main__":
    main()
