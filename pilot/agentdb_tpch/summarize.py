#!/usr/bin/env python3
"""Summarize pilot C2 against the pre-registered criteria (PLAN.md + Amendment 1).
Reads runs/agentdb_tpch/analysis_<run>.json (pilot/agentdb/analyze.py output), the raw steps/attempts for a
contention-corrected DB-share sensitivity, and the latest replay_*.json. Writes runs/agentdb_tpch/summary.json."""
import json
import statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
D = ROOT / "runs/agentdb_tpch"
RUNS = ["SF10_N4", "SF10_N16", "SF1_N4"]


def corrected_share(run_dir, inflation):
    """DB share incl. final execution ONLY when the attempt had not already executed the same SQL (dedup),
    with DB times divided by the replay inflation factor."""
    import sys
    sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
    from analyze import norm
    S = [json.loads(l) for l in open(run_dir / "steps.jsonl")]
    seen = defaultdict(set)
    for s in S:
        if s.get("tool") == "execute_sql" and s.get("sql"):
            seen[(s["question_id"], s["attempt"])].add(norm(s["sql"]))
    A = {(a["question_id"], a["attempt"]): a for a in map(json.loads, open(run_dir / "attempts.jsonl"))}
    llm, db = defaultdict(dict), defaultdict(float)
    for s in S:
        k = (s["question_id"], s["attempt"])
        llm[k][s["step"]] = s["llm_latency_s"]
        db[k] += s.get("db_time_s") or 0
    out = []
    for k, steps in llm.items():
        fs = A[k].get("final_sql")
        fin = 0.0 if (not fs or norm(fs) in seen[k]) else (A[k].get("final_exec_s") or 0)
        dbt = (db[k] + fin) / inflation
        out.append(dbt / (dbt + sum(steps.values())))
    return st.median(out)


def main():
    rep = json.load(open(sorted(D.glob("replay_*.json"))[-1]))
    infl = rep["inflation_total"]
    res = {"replay_inflation": infl, "replay_n": rep["n"], "runs": {}}
    print(f"isolated replay: {rep['n']} distinct statements, observed/isolated DB time = {infl:.2f}x\n")
    print("Final answer query counted only if the attempt had not already executed it (Amendment 2).")
    print("| run | attempts | acc/attempt | best-of-N | DBshare excl. final (med / p90) | DBshare incl. final "
          "(med / p90) | incl. final, contention-corrected (med) | SaveExact incl. final (task median) | "
          "saved DB time, all tasks | [naive Amendment-1: DBshare / SaveExact] |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in RUNS:
        a = json.load(open(D / f"analysis_{r}.json"))
        run_dir = ROOT / a["run"]
        rf = a["redundancy_incl_final_dedup"]
        rf_naive = a["redundancy_incl_final"]
        row = {
            "attempts": a["attempts"], "acc": a["accuracy_per_attempt"], "best_of_N": a["best_of_N_accuracy"],
            "dbshare_excl_med": a["db_share_median"], "dbshare_excl_p90": a["db_share_p90"],
            "dbshare_incl_med": a["db_share_incl_final_dedup_median"],
            "dbshare_incl_p90": a["db_share_incl_final_dedup_p90"],
            "naive_amendment1_dbshare_incl_med": a["db_share_incl_final_median"],
            "naive_amendment1_save_exact_task_med": rf_naive["SaveExact_per_task_median"],
            "dbshare_incl_corrected_med": corrected_share(run_dir, infl),
            "save_exact_incl_task_med": rf["SaveExact_per_task_median"],
            "save_exact_incl_total": rf["db_time_saved_by_ideal_exact_cache_frac"],
            "save_exact_excl_task_med": a["redundancy_all"]["SaveExact_per_task_median"],
            "distinct_subplans_incl": rf["distinct_subplan_frac_by_k_median"],
            "dup_stmt_median_incl": rf["R_exact_median"], "cost_usd": a["cost_usd"],
            "db_time_total_s": a["db_time_total_s"], "llm_time_total_s": a["llm_time_total_s"],
        }
        res["runs"][r] = row
        p = lambda x: f"{100 * x:.1f}%"  # noqa: E731
        print(f"| {r} | {row['attempts']} | {row['acc']:.3f} | {row['best_of_N']:.3f} | "
              f"{p(row['dbshare_excl_med'])} / {p(row['dbshare_excl_p90'])} | {p(row['dbshare_incl_med'])} / "
              f"{p(row['dbshare_incl_p90'])} | {p(row['dbshare_incl_corrected_med'])} | "
              f"{p(row['save_exact_incl_task_med'])} | {p(row['save_exact_incl_total'])} | "
              f"[{p(row['naive_amendment1_dbshare_incl_med'])} / {p(row['naive_amendment1_save_exact_task_med'])}] |")
    print()
    for r in RUNS:
        x = res["runs"][r]
        print(f"{r}: distinct sub-plans by #tables (incl. final) {x['distinct_subplans_incl']}; "
              f"dup statements/task median {x['dup_stmt_median_incl']:.2f}; SaveExact excl. final "
              f"{100 * x['save_exact_excl_task_med']:.1f}%; cost ${x['cost_usd']:.3f}")
    json.dump(res, open(D / "summary.json", "w"), indent=1)


if __name__ == "__main__":
    main()
