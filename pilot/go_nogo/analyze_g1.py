#!/usr/bin/env python3
"""G1 (pilot/go_nogo/PLAN.md): DB share of agent attempts if the statements ran on DuckDB instead of PostgreSQL.

Per attempt (Amendment-2 accounting of pilot C2): DB time = Σ isolated statement times of its executed statements
(+ its submitted SQL if it never executed it); think time = Σ recorded LLM latency (one per step).
DB share = DB / (DB + think). Attempts are kept only if all their statements succeeded on both engines.
"""
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from analyze import norm  # noqa: E402


def attempts(run_dir):
    d = sorted((ROOT / run_dir).glob("2*/"))[-1]
    steps = [json.loads(l) for l in open(d / "steps.jsonl")]
    A = [json.loads(l) for l in open(d / "attempts.jsonl")]
    by = defaultdict(lambda: {"stmts": [], "think": 0.0, "steps": set(), "q": None})
    for s in steps:
        k = (s["question_id"], s["attempt"])
        b = by[k]
        b["q"] = s["question_id"]
        if s["step"] not in b["steps"]:
            b["steps"].add(s["step"])
            b["think"] += s.get("llm_latency_s") or 0.0
        if s.get("tool") == "execute_sql" and s.get("sql") and s.get("ok"):
            b["stmts"].append(norm(s["sql"]))
    for a in A:
        k = (a["question_id"], a["attempt"])
        if a.get("final_sql") and norm(a["final_sql"]) not in set(by[k]["stmts"]):
            by[k]["stmts"].append(norm(a["final_sql"]))
    return by


def main():
    files = sys.argv[1:] or [str(p) for p in sorted((ROOT / "runs/go_nogo").glob("duck_sf10_t*.jsonl"))]
    pg = {}
    for l in open(ROOT / "runs/agentdb_tpch/c3_measure.jsonl"):
        r = json.loads(l)
        pg[r["key"]] = r["time_s"] if r.get("ok") else None
    res = {}
    for f in files:
        duck = {}
        recs = [json.loads(l) for l in open(f)]
        for r in recs:
            duck[r["key"]] = r["time_s"] if r.get("ok") else None
        name = Path(f).stem
        res[name] = {"statements": len(recs), "duck_ok": sum(1 for r in recs if r.get("ok")),
                     "duck_timeouts": sum(1 for r in recs if r.get("timeout")),
                     "same_result_as_pg": sum(1 for r in recs if r.get("same_result_as_pg")),
                     "speedup_median_pg_over_duck": st.median(pg[r["key"]] / max(r["time_s"], 1e-6) for r in recs
                                                              if r.get("ok") and pg.get(r["key"]))}
        for run in ("SF10_N4", "SF10_N16"):
            sh_pg, sh_dk, kept, dropped = [], [], 0, 0
            db_pg = db_dk = think_tot = 0.0
            exact_pg, exact_dk = defaultdict(float), defaultdict(float)
            task_dk = defaultdict(float)
            seen = defaultdict(set)
            for (q, att), b in sorted(attempts(f"runs/agentdb_tpch/{run}").items()):
                tp = [pg.get(k) for k in b["stmts"]]
                td = [duck.get(k) for k in b["stmts"]]
                if any(x is None for x in tp + td):
                    dropped += 1
                    continue
                kept += 1
                P, D = sum(tp), sum(td)
                sh_pg.append(P / max(P + b["think"], 1e-9))
                sh_dk.append(D / max(D + b["think"], 1e-9))
                db_pg += P
                db_dk += D
                think_tot += b["think"]
                for k, x in zip(b["stmts"], td):
                    task_dk[q] += x
                    if k in seen[q]:
                        exact_dk[q] += x
                    seen[q].add(k)
            res[name][run] = {
                "attempts_kept": kept, "attempts_dropped_failed_or_missing": dropped,
                "db_share_median_pg": st.median(sh_pg), "db_share_median_duck": st.median(sh_dk),
                "db_share_p75_duck": sorted(sh_dk)[int(0.75 * len(sh_dk))],
                "db_total_s_pg": db_pg, "db_total_s_duck": db_dk, "think_total_s": think_tot,
                "duck_exact_repeat_saving_task_median": st.median(exact_dk[q] / task_dk[q] for q in task_dk
                                                                  if task_dk[q] > 0),
            }
    share = res.get("duck_sf10_t5", {}).get("SF10_N4", {}).get("db_share_median_duck")
    if share is not None:
        res["G1_verdict"] = ("general (>= 20%)" if share >= 0.20 else
                             "scoped claims (5-20%)" if share >= 0.05 else "PostgreSQL-class only (< 5%)")
    json.dump(res, open(ROOT / "runs/go_nogo/g1_summary.json", "w"), indent=1)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
