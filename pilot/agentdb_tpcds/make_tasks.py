#!/usr/bin/env python3
"""Turn TPC-DS queries into natural-language agent tasks (TPC-DS has no business-question text we can reuse).

For each eligible gold query (ran on PostgreSQL within the time limit, non-empty result), an LLM writes the
business question the SQL answers: every constant (dates, years, states, categories, thresholds), the requested
output columns in order, ordering and row limit; no table or column names, no SQL. Gold = the official query's
result on PostgreSQL. Eligibility and sampling are fixed in PLAN.md.

  make_tasks.py --gold runs/agentdb_tpcds/gold_sf10.json --max_s 120 --n 30 --seed 0
Output: data/datasets/tpcds/tasks.json (+ the prompt/response log under runs/agentdb_tpcds/).
"""
import argparse
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from cachesched.llm_client import DeepSeekClient  # noqa: E402

PROMPT = """You are writing a task for a data analyst. Below is a SQL query over a retail data warehouse
(TPC-DS schema). Write the business question this query answers, as a manager would ask it in plain English.
Requirements:
- State every constant the query uses (years, dates, months, states, counties, categories, brands, colors,
  thresholds, percentages, ...) exactly.
- State which result columns are wanted, in the order the query returns them, described in business terms.
- State the ordering and the number of rows (LIMIT) if the query has them.
- Do not mention SQL, table names or column names; do not explain how to compute it step by step.
Return only the question text.

SQL:
{sql}
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", default="runs/agentdb_tpcds/gold_sf10.json")
    ap.add_argument("--max_s", type=float, default=120.0)
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--model", default="deepseek-v4-pro")
    ap.add_argument("--exclude", default=None,
                    help="tasks_selection json(s) of earlier task sets, comma-separated: skip their queries")
    ap.add_argument("--tag", default="", help="suffix for the output files (held-out task sets)")
    a = ap.parse_args()
    gold = json.load(open(ROOT / a.gold))
    elig = [g for g in gold if "error" not in g and g.get("n_rows", 0) > 0 and max(g["times_s"]) <= a.max_s]
    if a.exclude:
        used = set().union(*(json.load(open(ROOT / f))["picked"] for f in a.exclude.split(",")))
        elig = [g for g in elig if g["query_nr"] not in used]
    random.Random(a.seed).shuffle(elig)
    pick = sorted(elig[:a.n], key=lambda g: g["query_nr"])
    out_dir = ROOT / "runs/agentdb_tpcds"
    out_dir.mkdir(parents=True, exist_ok=True)
    cli = DeepSeekClient(a.model, log_path=out_dir / f"make_tasks{a.tag}_llm_calls.jsonl")
    tasks, dropped = [], []
    bad = lambda q: not q or re.search(r"\b[a-z]+_[a-z_]+\b", q) or "select " in q.lower()  # noqa: E731
    for g in pick:
        q = ""
        for temp in (0.0, 0.3):  # PLAN.md: one regeneration if empty or naming a table/column
            r = cli.chat([{"role": "user", "content": PROMPT.format(sql=g["sql"])}], max_tokens=600,
                         temperature=temp, tag=f"tpcds_q{g['query_nr']}_t{temp}")
            q = (r["message"].get("content") or "").strip()
            if not bad(q):
                break
        if bad(q):
            dropped.append({"query_nr": g["query_nr"], "question": q})
            continue
        tasks.append({"question_id": g["query_nr"], "db_id": "tpcds", "question": q, "evidence": "",
                      "difficulty": "tpcds", "gold_time_s": g["times_s"][-1], "gold_rows": g["n_rows"]})
        print(f"Q{g['query_nr']} ({g['times_s'][-1]}s, {g['n_rows']} rows): {q[:160]}", flush=True)
    d = ROOT / "data/datasets/tpcds"
    d.mkdir(parents=True, exist_ok=True)
    json.dump(tasks, open(d / f"tasks{a.tag}.json", "w"), indent=1)
    json.dump({"eligible": len(elig), "picked": [g["query_nr"] for g in pick], "dropped": dropped, "args": vars(a)},
              open(out_dir / f"tasks_selection{a.tag}.json", "w"), indent=1)
    print(f"eligible {len(elig)} / {len(gold)}; picked {len(pick)}; dropped {len(dropped)}")


if __name__ == "__main__":
    main()
