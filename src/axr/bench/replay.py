#!/usr/bin/env python3
"""Concurrent trace replay of recorded agent runs against PostgreSQL (+AXR), without any LLM calls.

Each recorded attempt is replayed in its own thread/connection, starting at its original relative start time
(open loop), or, with --closed_loop K, taken in the order of the recorded starts by K workers as soon as one is free
(the recording's pool of workers; PLAN_E13.md).
Between statements the thread sleeps for the recorded LLM latency of the step that issued the statement ("think
time"); statements are executed for real and timed. The submitted SQL is executed at the end of the attempt if the
attempt had not already executed it (Amendment-2 accounting of pilot C2). All attempts of a task share
`SET axr.task = '<task>/<attempt>'`; per-statement axr_last() is recorded.

  replay.py --db_uri ... --run runs/agentdb_tpch/SF10_N4 --mode subplan --min_cost 1e5 --tag sub1e5

Output: runs/axr_bench/<tag>_<ts>/{config.json, statements.jsonl, attempts.jsonl, summary.json}
"""
import argparse
import hashlib
import json
import statistics as st
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from agent import _norm_val  # noqa: E402
from analyze import norm  # noqa: E402


def load_attempts(run_dir):
    d = sorted((ROOT / run_dir).glob("2*/"))[-1]
    steps = [json.loads(l) for l in open(d / "steps.jsonl")]
    A = {(a["question_id"], a["attempt"]): a for a in map(json.loads, open(d / "attempts.jsonl"))}
    by_att = defaultdict(list)
    for s in steps:
        by_att[(s["question_id"], s["attempt"])].append(s)
    t0 = min(s["llm_t_send"] for s in steps)
    plans = []
    for k, ss in by_att.items():
        ss.sort(key=lambda s: (s["step"], s.get("t_exec") or s.get("t_tool") or 0))
        items, executed, seen_steps = [], set(), set()
        for s in ss:
            think = s["llm_latency_s"] if s["step"] not in seen_steps else 0.0  # one LLM call per step
            seen_steps.add(s["step"])
            if s.get("tool") == "execute_sql" and s.get("sql"):
                items.append((think, s["sql"]))
                executed.add(norm(s["sql"]))
            elif think:
                items.append((think, None))  # LLM step without SQL (e.g. submit) still costs time
        fs = A[k].get("final_sql")
        if fs and norm(fs) not in executed:
            items.append((0.0, fs))
        plans.append({"task": k[0], "attempt": k[1], "start": min(s["llm_t_send"] for s in ss) - t0, "items": items})
    return sorted(plans, key=lambda p: p["start"])


def result_digest(rows):
    return hashlib.sha1("\n".join(sorted("|".join(_norm_val(v) for v in r) for r in rows)).encode()).hexdigest()


def run_attempt(p, args, t_base, out, lock):
    # connect only when the attempt starts: opening all connections up front exceeded max_connections (E1 v1)
    delay = t_base + p["start"] - time.time()
    if delay > 0 and not args.closed_loop:
        time.sleep(delay)
    try:
        conn = psycopg2.connect(args.db_uri)
    except Exception as e:  # noqa: BLE001
        with lock:
            out["atts"].write(json.dumps({"task": p["task"], "attempt": p["attempt"],
                                          "failed": str(e).splitlines()[0][:200]}) + "\n")
        return None
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"SET statement_timeout = '{args.timeout_s}s'")
    if args.mode != "none":
        cur.execute(f"SET axr.mode = {args.mode}")
        cur.execute(f"SET axr.min_cost = {args.min_cost}")
        cur.execute("SET axr.task = %s", (f"{p['task']}/{p['attempt']}",))
    for kv in args.set:
        k, v = kv.split("=", 1)
        cur.execute(f"SET {k} = %s", (v,))
    t_att = time.time()
    db_total = think_total = 0.0
    for i, (think, sql) in enumerate(p["items"]):
        if think:
            time.sleep(think)
            think_total += think
        if sql is None:
            continue
        t = time.perf_counter()
        t_rel = time.time() - t_base
        err, dig, n, last = None, None, None, None
        try:
            cur.execute(sql)
            rows = cur.fetchall() if cur.description else []
            n = len(rows)
            if args.digest:
                dig = result_digest(rows)
        except Exception as e:
            err = str(e).splitlines()[0][:200]
        dt = time.perf_counter() - t
        db_total += dt
        if args.mode != "none":
            cur.execute("SELECT axr_last()")
            last = json.loads(cur.fetchone()[0])
        with lock:
            out["stmts"].write(json.dumps({"task": p["task"], "attempt": p["attempt"], "i": i, "key": norm(sql),
                                           "t_start": t_rel, "db_s": dt, "rows": n, "digest": dig, "error": err,
                                           "axr": last}) + "\n")
    rec = {"task": p["task"], "attempt": p["attempt"], "e2e_s": time.time() - t_att, "db_s": db_total,
           "think_s": think_total, "t_begin": t_att - t_base, "t_end": time.time() - t_base}  # PLAN_E13.md
    with lock:
        out["atts"].write(json.dumps(rec) + "\n")
    conn.close()
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--mode", default="off", help="off | stmt | subplan | none (extension not set)")
    ap.add_argument("--min_cost", type=float, default=1e5)
    ap.add_argument("--timeout_s", type=int, default=300)
    ap.add_argument("--tag", default=None)
    ap.add_argument("--digest", action="store_true", help="hash every result (for correctness comparison)")
    ap.add_argument("--set", action="append", default=[], help="session setting for every attempt, k=v")
    ap.add_argument("--seed", type=int, default=0, help="recorded only (the replay itself is deterministic)")
    ap.add_argument("--closed_loop", type=int, default=0, help="K > 0: K workers take the attempts in recorded order")
    ap.add_argument("--attempts", type=int, default=0,
                    help="K > 0: keep only the K lowest-numbered attempts of every question (PLAN_E14.md E2/E3)")
    a = ap.parse_args()
    tag = a.tag or f"{a.mode}"
    out_dir = ROOT / "runs/axr_bench" / f"{tag}_{time.strftime('%Y%m%d_%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    json.dump(vars(a), open(out_dir / "config.json", "w"), indent=1)
    plans = load_attempts(a.run)
    if a.attempts:
        ids = defaultdict(list)
        for p in plans:
            ids[p["task"]].append(p["attempt"])
        keep = {(t, x) for t, v in ids.items() for x in sorted(v)[:a.attempts]}
        plans = [p for p in plans if (p["task"], p["attempt"]) in keep]
    c = psycopg2.connect(a.db_uri)
    c.autocommit = True
    if a.mode != "none":
        c.cursor().execute("SELECT axr_reset()")
    out = {"stmts": open(out_dir / "statements.jsonl", "w"), "atts": open(out_dir / "attempts.jsonl", "w")}
    lock = threading.Lock()
    t_base = time.time() + 2.0
    if a.closed_loop:
        queue = list(plans)  # sorted by recorded start = the order in which the recording's pool took them

        def worker():
            time.sleep(max(0.0, t_base - time.time()))  # start at the base time, as the open loop's first attempt
            while True:
                with lock:
                    if not queue:
                        return
                    p = queue.pop(0)
                run_attempt(p, a, t_base, out, lock)
        threads = [threading.Thread(target=worker) for _ in range(a.closed_loop)]
    else:
        threads = [threading.Thread(target=run_attempt, args=(p, a, t_base, out, lock)) for p in plans]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for f in out.values():
        f.close()
    stats = None
    if a.mode != "none":
        cur = c.cursor()
        cur.execute("SELECT axr_stats()")
        stats = json.loads(cur.fetchone()[0])
    atts = [json.loads(l) for l in open(out_dir / "attempts.jsonl")]
    failed = [r for r in atts if "failed" in r]
    atts = [r for r in atts if "failed" not in r]
    by_task = defaultdict(list)
    for r in atts:
        by_task[r["task"]].append(r)
    summ = {"attempts": len(atts), "attempts_expected": len(plans), "attempts_failed": len(failed),
            "db_total_s": sum(r["db_s"] for r in atts),
            "e2e_attempt_median_s": st.median(r["e2e_s"] for r in atts),
            "task_makespan_median_s": st.median(max(r["e2e_s"] for r in v) for v in by_task.values()),
            "db_share_median": st.median(r["db_s"] / max(1e-9, r["db_s"] + r["think_s"]) for r in atts),
            "errors": sum(1 for l in open(out_dir / "statements.jsonl") if json.loads(l)["error"]),
            "axr_stats": stats, "t_base_unix": t_base}  # t_start of a statement is relative to t_base (E9 Part E)
    json.dump(summ, open(out_dir / "summary.json", "w"), indent=1)
    print(json.dumps(summ))


if __name__ == "__main__":
    main()
