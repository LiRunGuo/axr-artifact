#!/usr/bin/env python3
"""Sensitivity for pilot C2: replay a seeded sample of distinct executed statements in isolation (one at a time,
nothing else running) and compare with the times observed under <= 4 concurrent agents.
Output: runs/agentdb_tpch/replay_<ts>.json"""
import argparse
import json
import random
import statistics as st
import sys
import time
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from analyze import norm  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--runs", nargs="+", required=True)
    ap.add_argument("--sample", type=int, default=100)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    obs = {}
    for r in a.runs:
        for d in sorted((ROOT / r).glob("2*/")):
            for l in open(d / "steps.jsonl"):
                s = json.loads(l)
                if s.get("tool") == "execute_sql" and s.get("ok") and s.get("sql"):
                    obs.setdefault(norm(s["sql"]), (s["sql"], []))[1].append(s["db_time_s"])
    keys = sorted(obs)
    random.Random(a.seed).shuffle(keys)
    keys = keys[: a.sample]
    conn = psycopg2.connect(a.db_uri)
    conn.set_session(readonly=True, autocommit=True)
    cur = conn.cursor()
    cur.execute("SET statement_timeout = '300s'")
    rows = []
    for k in keys:
        sql, observed = obs[k]
        t = time.perf_counter()
        try:
            cur.execute(sql)
            cur.fetchall()
            iso = time.perf_counter() - t
        except Exception:
            iso = None
        rows.append({"observed_median_s": st.median(observed), "isolated_s": iso})
    ok = [r for r in rows if r["isolated_s"] is not None and r["isolated_s"] > 0]
    ratio_total = sum(r["observed_median_s"] for r in ok) / max(1e-9, sum(r["isolated_s"] for r in ok))
    res = {"n": len(ok), "sum_observed_s": sum(r["observed_median_s"] for r in ok),
           "sum_isolated_s": sum(r["isolated_s"] for r in ok), "inflation_total": ratio_total, "rows": rows}
    out = ROOT / "runs/agentdb_tpch" / f"replay_{time.strftime('%Y%m%d_%H%M%S')}.json"
    json.dump(res, open(out, "w"), indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}))


if __name__ == "__main__":
    main()
