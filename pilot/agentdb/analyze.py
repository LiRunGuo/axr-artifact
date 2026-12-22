#!/usr/bin/env python3
"""Pilot C analysis (metrics pre-registered in pilot/agentdb/PLAN.md).

R_exact   : per task, fraction of executed SQL statements that are duplicates (after sqlglot normalization) of an
            earlier statement of the same task (any attempt).
R_sub(k)  : CIDR-style: per task, SELECT sub-trees (sub-plans) grouped by #base tables k; distinct fraction.
DBshare   : per attempt, DB time / (DB time + LLM time).
Also: the same metrics without schema-introspection queries (information_schema / pg_catalog), cross-task
redundancy within a database, accuracy per attempt and best-of-N, and the DB time an ideal result cache could save.
"""
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

import sqlglot
from sqlglot import exp

ROOT = Path(__file__).resolve().parents[2]


def norm(sql):
    try:
        return sqlglot.parse_one(sql, read="postgres").sql(dialect="postgres", normalize=True)
    except Exception:
        return " ".join(sql.lower().split()).rstrip(";")


def subplans(sql):
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except Exception:
        return []
    out = []
    for sel in tree.find_all(exp.Select):
        k = len({t.name.lower() for t in sel.find_all(exp.Table)})
        out.append((k, sel.sql(dialect="postgres", normalize=True)))
    return out


def is_meta(sql):
    s = sql.lower()
    return "information_schema" in s or "pg_catalog" in s or "pg_tables" in s


def q(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else float("nan")


def analyze(run_dir):
    S = [json.loads(l) for l in open(run_dir / "steps.jsonl")]
    A = [json.loads(l) for l in open(run_dir / "attempts.jsonl")]
    N = json.load(open(run_dir / "config.json"))["attempts"]
    sql_steps = [s for s in S if s.get("tool") == "execute_sql" and s.get("sql")]
    by_task = defaultdict(list)
    for s in sorted(sql_steps, key=lambda s: s["t_exec"]):
        by_task[s["question_id"]].append(s)

    final_stmts = defaultdict(list)  # submitted SQL executed for the answer, appended at the end of each attempt
    final_stmts_dedup = defaultdict(list)  # ... only if that attempt had NOT already executed the same SQL
    executed_in_att = defaultdict(set)
    for s in sql_steps:
        executed_in_att[(s["question_id"], s["attempt"])].add(norm(s["sql"]))
    fin_needed = {}
    for a in A:
        if a.get("final_sql") and a.get("final_exec_s") is not None:
            st_ = {"sql": a["final_sql"], "db_time_s": a["final_exec_s"], "t_exec": float("inf")}
            final_stmts[a["question_id"]].append(st_)
            already = norm(a["final_sql"]) in executed_in_att[(a["question_id"], a["attempt"])]
            fin_needed[(a["question_id"], a["attempt"])] = 0.0 if already else a["final_exec_s"]
            if not already:
                final_stmts_dedup[a["question_id"]].append(st_)

    def red(filter_meta, incl_final=False, dedup_final=False):
        rex, saved, total_db, save_task = [], 0.0, 0.0, []
        sub = defaultdict(list)
        for qid, ss in by_task.items():
            if incl_final:
                ss = ss + (final_stmts_dedup if dedup_final else final_stmts).get(qid, [])
            ss = [s for s in ss if not (filter_meta and is_meta(s["sql"]))]
            if not ss:
                continue
            seen = set()
            dup = 0
            t_saved = t_total = 0.0
            for s in ss:
                key = norm(s["sql"])
                d = s.get("db_time_s") or 0
                total_db += d
                t_total += d
                if key in seen:
                    dup += 1
                    saved += d
                    t_saved += d
                seen.add(key)
            rex.append(dup / len(ss))
            if t_total > 0:
                save_task.append(t_saved / t_total)
            per_k = defaultdict(list)
            for s in ss:
                for k, sp in subplans(s["sql"]):
                    per_k[k].append(sp)
            for k, v in per_k.items():
                sub[k].append(len(set(v)) / len(v))
        return {"tasks": len(rex), "R_exact_median": st.median(rex) if rex else None,
                "R_exact_mean": st.mean(rex) if rex else None,
                "distinct_subplan_frac_by_k_median": {k: round(st.median(v), 3) for k, v in sorted(sub.items())},
                "db_time_saved_by_ideal_exact_cache_frac": saved / total_db if total_db else None,
                "SaveExact_per_task_median": st.median(save_task) if save_task else None}

    # cross-task redundancy within a database (first attempt of each task only -> "many users" view)
    cross = defaultdict(list)
    for s in sql_steps:
        if s["attempt"] == 0:
            cross[s["db_id"]].append(norm(s["sql"]))
    cross_dup = [1 - len(set(v)) / len(v) for v in cross.values() if v]

    # DB share per attempt
    steps_by_att = defaultdict(dict)
    dbt = defaultdict(float)
    for s in S:
        key = (s["question_id"], s["attempt"])
        steps_by_att[key][s["step"]] = s["llm_latency_s"]
        dbt[key] += s.get("db_time_s") or 0
    shares = {k: dbt[k] / (dbt[k] + sum(v.values())) for k, v in steps_by_att.items()}
    fin = {(a["question_id"], a["attempt"]): a.get("final_exec_s") for a in A}
    has_fin = all(v is not None for v in fin.values())
    shares_fin = ({k: (dbt[k] + (fin.get(k) or 0)) / (dbt[k] + (fin.get(k) or 0) + sum(v.values()))
                   for k, v in steps_by_att.items()} if has_fin else {})
    db_of = {(a["question_id"], a["attempt"]): a["db_id"] for a in A}
    share_by_db = defaultdict(list)
    for k, v in shares.items():
        share_by_db[db_of.get(k, "?")].append(v)

    shares_fd = ({k: (dbt[k] + fin_needed.get(k, 0.0)) / (dbt[k] + fin_needed.get(k, 0.0) + sum(v.values()))
                  for k, v in steps_by_att.items()} if has_fin else {})
    acc_att = st.mean(a["correct"] for a in A)
    best = defaultdict(bool)
    for a in A:
        best[a["question_id"]] |= a["correct"]
    cost = sum({(s["question_id"], s["attempt"], s["step"]): s["cost_usd"] for s in S}.values())
    return {
        "run": str(run_dir), "N": N, "tasks": len(best), "attempts": len(A),
        "sql_per_attempt_mean": len(sql_steps) / len(A), "meta_query_frac": sum(is_meta(s["sql"]) for s in sql_steps) / len(sql_steps),
        "accuracy_per_attempt": round(acc_att, 3), "best_of_N_accuracy": round(st.mean(best.values()), 3),
        "redundancy_all": red(False), "redundancy_no_meta": red(True),
        "redundancy_incl_final": red(False, incl_final=True) if has_fin else None,
        "redundancy_incl_final_dedup": red(False, incl_final=True, dedup_final=True) if has_fin else None,
        "db_share_incl_final_dedup_median": st.median(shares_fd.values()) if shares_fd else None,
        "db_share_incl_final_dedup_p90": q(list(shares_fd.values()), 0.9) if shares_fd else None,
        "db_share_incl_final_median": st.median(shares_fin.values()) if shares_fin else None,
        "db_share_incl_final_p90": q(list(shares_fin.values()), 0.9) if shares_fin else None,
        "cross_task_same_db_dup_frac_median": st.median(cross_dup) if cross_dup else None,
        "db_share_median": st.median(shares.values()), "db_share_p90": q(list(shares.values()), 0.9),
        "db_share_max": max(shares.values()),
        "db_share_median_by_db": {d: round(st.median(v), 4) for d, v in sorted(share_by_db.items())},
        "db_time_total_s": sum(dbt.values()), "llm_time_total_s": sum(sum(v.values()) for v in steps_by_att.values()),
        "cost_usd": cost,
    }


if __name__ == "__main__":
    runs = [Path(p) for p in sys.argv[1:]] or sorted((ROOT / "runs/agentdb").glob("N*/2*/"))
    for r in runs:
        if "ABORTED" in str(r) or not (r / "attempts.jsonl").exists():
            continue
        print(json.dumps(analyze(r), indent=1, default=lambda x: round(x, 4) if isinstance(x, float) else str(x)))
