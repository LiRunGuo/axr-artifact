#!/usr/bin/env python3
"""Pilot C: minimal tool-calling SQL agent on BIRD mini-dev (PostgreSQL); logs every LLM step and SQL execution.

Tools: execute_sql(sql) -> first rows / row count / execution time (read-only, 60 s timeout),
       submit_answer(sql).  All schema exploration happens through SQL (as in the CIDR'26 study), so every probe
       the agent issues is visible to the database and to our redundancy analysis.
Each attempt is independent (own conversation, own DB connection), temperature 0.8.

Output: runs/agentdb/<ts>/{config.json, steps.jsonl, attempts.jsonl, llm_calls.jsonl}
"""
import argparse
import concurrent.futures as cf
import json
import random
import sys
import threading
import time
from pathlib import Path

import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from pg import ROOT, uri  # noqa: E402

from cachesched.llm_client import DeepSeekClient  # noqa: E402

TOOLS = [
    {"type": "function", "function": {
        "name": "execute_sql",
        "description": "Execute one read-only PostgreSQL query and return up to 10 rows, the total row count and the "
                       "execution time. Use it to explore the schema (e.g. information_schema) and the data.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}},
    {"type": "function", "function": {
        "name": "submit_answer",
        "description": "Submit the final PostgreSQL query that answers the question. Ends the task.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}},
]

SYSTEM = ("You are a data analyst agent. You answer questions by writing PostgreSQL queries against the database "
          "'{db}'. Its tables (all in schema {schema}) are: {tables}. Other tables in the schema belong to other "
          "databases; ignore them. Explore the schema and data with execute_sql as needed, then call submit_answer "
          "with one final SQL query whose result answers the question. The final query must return only the columns "
          "the question asks for, in that order. Only use the provided tools.")
USER = "Question: {question}\nHint: {evidence}"
SCHEMA_NAME = "public"  # --schema (pilot/agentdb_obf: "shop")


def table_map():
    tj = json.load(open(ROOT / "data/datasets/bird/minidev/MINIDEV/dev_tables.json"))
    return {d["db_id"]: d["table_names_original"] for d in tj}


def run_sql(cur, sql):
    t = time.perf_counter()
    try:
        cur.execute(sql)
        rows = cur.fetchall() if cur.description else []
        dt = time.perf_counter() - t
        cols = [d[0] for d in cur.description] if cur.description else []
        return {"ok": True, "db_time_s": dt, "n_rows": len(rows), "cols": cols,
                "rows": [[str(v)[:100] for v in r] for r in rows[:10]]}
    except Exception as e:
        dt = time.perf_counter() - t
        cur.connection.rollback()
        return {"ok": False, "db_time_s": dt, "error": str(e).splitlines()[0][:300]}


def result_set(cur, sql):
    try:
        cur.execute(sql)
        return set(tuple(r) for r in cur.fetchall())
    except Exception:
        cur.connection.rollback()
        return None


def _norm_val(v):
    """Tolerant value normalization: numbers -> 2 decimals, dates -> ISO, strings stripped (CHAR padding)."""
    if v is None:
        return "NULL"
    if hasattr(v, "isoformat"):
        return v.isoformat()
    try:
        f = float(v)
        return f"{round(f, 2) + 0.0:.2f}"
    except (TypeError, ValueError):
        return str(v).strip()


def tolerant_rows(rows):
    from collections import Counter
    return Counter(tuple(sorted(_norm_val(x) for x in r)) for r in rows)


def grade_bird(cur, task, final_sql):
    """Returns (correct, seconds spent executing the submitted SQL)."""
    gold = result_set(cur, task["SQL"])
    t = time.perf_counter()
    pred = result_set(cur, final_sql) if final_sql else None
    return pred is not None and gold is not None and pred == gold, (time.perf_counter() - t) if final_sql else 0.0


def make_grade_tolerant(gold_rows):
    """gold_rows: {question_id: list of rows}; compares as multisets of column-order-insensitive rows."""
    def grade(cur, task, final_sql):
        """Returns (correct, seconds spent executing the submitted SQL)."""
        if not final_sql:
            return False, 0.0
        t = time.perf_counter()
        try:
            cur.execute(final_sql)
            pred = cur.fetchall()
        except Exception:
            cur.connection.rollback()
            return False, time.perf_counter() - t
        dt = time.perf_counter() - t
        if task["question_id"] not in gold_rows:
            return False, dt
        return tolerant_rows(pred) == tolerant_rows(gold_rows[task["question_id"]]), dt
    return grade


class Logger:
    def __init__(self, out):
        self.out, self.lock = out, threading.Lock()

    def write(self, name, rec):
        with self.lock, open(self.out / name, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")


def attempt(task, att, cli, tables, log, max_steps, temperature, db_uri, timeout_s=60, grade=grade_bird):
    conn = psycopg2.connect(db_uri)
    conn.set_session(readonly=True, autocommit=True)  # autocommit: an error rollback cannot undo the timeout SET
    cur = conn.cursor()
    cur.execute(f"SET statement_timeout = '{int(timeout_s)}s'")
    msgs = [{"role": "system", "content": SYSTEM.format(db=task["db_id"], schema=SCHEMA_NAME,
                                                         tables=", ".join(tables[task["db_id"]]))},
            {"role": "user", "content": USER.format(question=task["question"], evidence=task["evidence"])}]
    t0, final_sql, n_sql, status = time.time(), None, 0, "max_steps"
    for step in range(max_steps):
        r = cli.chat(msgs, max_tokens=1024, temperature=temperature, tools=TOOLS,
                     tag=f"q{task['question_id']}/a{att}/s{step}")
        u, m = r["usage"], r["message"]
        msgs.append({k: v for k, v in m.items() if k in ("role", "content", "tool_calls")})
        calls = m.get("tool_calls") or []
        base = {"question_id": task["question_id"], "db_id": task["db_id"], "attempt": att, "step": step,
                "llm_t_send": u["t_send"], "llm_t_done": u["t_done"], "llm_latency_s": u["latency_s"],
                "prompt_tokens": u["prompt_tokens"], "hit": u["hit"], "completion_tokens": u["completion_tokens"],
                "cost_usd": u["cost_usd"], "n_tool_calls": len(calls)}
        if not calls:
            log.write("steps.jsonl", base | {"tool": None, "text": (m.get("content") or "")[:300]})
            msgs.append({"role": "user", "content": "Please continue by calling one of the tools."})
            continue
        done = False
        for tc in calls:
            name = tc["function"]["name"]
            try:
                sql = json.loads(tc["function"]["arguments"]).get("sql", "")
            except Exception:
                sql = ""
            if name == "submit_answer":
                final_sql, status, done = sql, "submitted", True
                log.write("steps.jsonl", base | {"tool": name, "sql": sql, "t_tool": time.time()})
                msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": "submitted"})
                continue
            t_exec = time.time()
            res = run_sql(cur, sql)
            n_sql += 1
            log.write("steps.jsonl", base | {"tool": name, "sql": sql, "t_exec": t_exec, **{
                k: res.get(k) for k in ("ok", "db_time_s", "n_rows", "error")}})
            msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(res)[:4000]})
        if done:
            break
    wall = time.time() - t0  # wall time of the agent loop (excludes the final execution below)
    correct, final_exec_s = grade(cur, task, final_sql)
    rec = {"question_id": task["question_id"], "db_id": task["db_id"], "difficulty": task["difficulty"],
           "attempt": att, "status": status, "n_sql": n_sql, "wall_s": wall,
           "correct": bool(correct), "final_sql": final_sql, "final_exec_s": final_exec_s}
    log.write("attempts.jsonl", rec)
    conn.close()
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n_tasks", type=int, default=3)
    ap.add_argument("--attempts", type=int, default=2)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8, help="concurrent attempts overall")
    ap.add_argument("--max_steps", type=int, default=15)
    ap.add_argument("--temperature", type=float, default=0.8)
    ap.add_argument("--model", default="deepseek-flash", help="API model id (PLAN_E9.md Part C: deepseek-v4-pro)")
    ap.add_argument("--task_offset", type=int, default=0, help="skip the first k tasks of the seeded order")
    ap.add_argument("--out", default="runs/agentdb")
    ap.add_argument("--bench", choices=["bird", "tpch", "tpcds", "shop"], default="bird")
    ap.add_argument("--schema", default="public", help="schema named in the system prompt")
    ap.add_argument("--db_uri", default=None, help="tpch: postgresql://postgres@/tpch?host=<pgdata>")
    ap.add_argument("--timeout_s", type=int, default=60)
    ap.add_argument("--tasks", default="data/datasets/tpch/tasks.json")
    ap.add_argument("--gold", default=None, help="tpch: gold json written by agentdb_tpch/build_db.py")
    a = ap.parse_args()
    global SCHEMA_NAME
    SCHEMA_NAME = a.schema
    out = ROOT / a.out / time.strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    json.dump(vars(a), open(out / "config.json", "w"), indent=1)
    if a.bench == "bird":
        qs = json.load(open(ROOT / "data/datasets/bird/minidev/MINIDEV/mini_dev_postgresql.json"))
        tables = table_map()
        db_uri = a.db_uri or uri("bird")  # resolve once: pgserver.get_server() is not thread-safe
        grade = grade_bird
    else:
        qs = json.load(open(ROOT / a.tasks))
        tables = {"tpch": ["region", "nation", "part", "supplier", "partsupp", "customer", "orders", "lineitem"],
                  "shop": ["area", "country", "product", "vendor", "offer", "client", "purchase", "purchase_line"],
                  "tpcds": ["call_center", "catalog_page", "catalog_returns", "catalog_sales", "customer",
                            "customer_address", "customer_demographics", "date_dim", "household_demographics",
                            "income_band", "inventory", "item", "promotion", "reason", "ship_mode", "store",
                            "store_returns", "store_sales", "time_dim", "warehouse", "web_page", "web_returns",
                            "web_sales", "web_site"]}
        db_uri = a.db_uri
        gold = {g["query_nr"]: g["rows"] for g in json.load(open(ROOT / a.gold)) if "rows" in g}
        grade = make_grade_tolerant(gold)
    random.Random(a.seed).shuffle(qs)
    tasks = qs[a.task_offset:a.task_offset + a.n_tasks]
    cli = DeepSeekClient(a.model, log_path=out / "llm_calls.jsonl")
    log = Logger(out)
    jobs = [(t, i) for t in tasks for i in range(a.attempts)]
    with cf.ThreadPoolExecutor(a.workers) as ex:
        res = list(ex.map(lambda j: attempt(j[0], j[1], cli, tables, log, a.max_steps, a.temperature, db_uri,
                                            a.timeout_s, grade), jobs))
    acc = sum(r["correct"] for r in res) / len(res)
    print(json.dumps({"attempts": len(res), "accuracy": round(acc, 3),
                      "submitted": sum(r["status"] == "submitted" for r in res),
                      "mean_sql_per_attempt": round(sum(r["n_sql"] for r in res) / len(res), 2), "out": str(out)}))


if __name__ == "__main__":
    main()
