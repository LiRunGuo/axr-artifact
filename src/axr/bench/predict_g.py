#!/usr/bin/env python3
"""PLAN_E14.md Part G: convergence share X and revision share R of every recorded workload, computed from the
recordings only, and their Spearman correlation with the measured C1i reduction and Delta = C6 - C1i of Table 3.

  predict_g.py [--out results/E14G_summary.json]

Definitions (fixed in PLAN_E14.md before computing):
  t(s)  recorded database time of statement s (steps.jsonl db_time_s)
  T(s)  base tables referenced by s: identifiers matched case-insensitively against the schema's table names and the
        H4o view names, after removing comments and string literals
  X     sum t(s) over statements whose normalized text was issued earlier by any attempt of the same question / sum t(s)
  R     sum t(s) over the other statements with |T(s)| >= 2 for which an earlier statement of the same question with a
        different normalized text references a superset of T(s) / sum t(s)
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
sys.path.insert(0, str(ROOT / "pilot" / "agentdb_obf"))
sys.path.insert(0, str(ROOT / "src" / "axr" / "bench"))
from analyze import norm  # noqa: E402
from mapping import TABLES as OBF  # noqa: E402
from run_E1 import WORKLOADS  # noqa: E402

TPCH = {"region", "nation", "part", "supplier", "partsupp", "customer", "orders", "lineitem"}
TPCDS = {"call_center", "catalog_page", "catalog_returns", "catalog_sales", "customer", "customer_address",
         "customer_demographics", "date_dim", "household_demographics", "income_band", "inventory", "item",
         "promotion", "reason", "ship_mode", "store", "store_returns", "store_sales", "time_dim", "warehouse",
         "web_page", "web_returns", "web_sales", "web_site"}
H4O = {n for n, _ in OBF.values()}
# Table 3's source experiment per workload (paper/tools/make_numbers.py MAIN)
MAIN = {"N4": "E9", "N16": "E9", "DS4": "E9L", "DS4b": "E9L", "H4o": "E9L", "DS4bR2": "E9r", "DS4bPro": "E9r",
        "H4oR2": "E9rL", "H4oPro": "E9rL", "DS4c": "E12", "DS4cR2": "E12", "DS4cPro": "E12"}
WORD = re.compile(r"\b[a-z_][a-z0-9_]*\b")


def tables(sql, names):
    s = re.sub(r"--[^\n]*", " ", sql)
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S)
    s = re.sub(r"'(?:[^']|'')*'", " ", s)
    return frozenset(w for w in WORD.findall(s.lower()) if w in names)


def shares(run_dir, names):
    d = sorted((ROOT / run_dir).glob("2*/"))[-1]
    by_q = defaultdict(list)
    for line in open(d / "steps.jsonl"):
        s = json.loads(line)
        if s.get("tool") == "execute_sql" and s.get("sql") and s.get("db_time_s") is not None:
            by_q[s["question_id"]].append(s)
    tot = conv = rev = 0.0
    for ss in by_q.values():
        ss.sort(key=lambda s: s.get("t_exec") or s.get("t_tool") or s["llm_t_send"])
        seen_text, seen = set(), []  # seen: (normalized text, table set) of earlier statements of the question
        for s in ss:
            t, n, T = float(s["db_time_s"]), norm(s["sql"]), tables(s["sql"], names)
            tot += t
            if n in seen_text:
                conv += t
            elif len(T) >= 2 and any(n2 != n and T <= T2 for n2, T2 in seen):
                rev += t
            seen_text.add(n)
            seen.append((n, T))
    return conv / tot, rev / tot, tot


def spearman(x, y):
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r
    rx, ry = ranks(x), ranks(y)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "results/E14G_summary.json"))
    a = ap.parse_args()
    rows = {}
    for wl, exp in MAIN.items():
        names = H4O | TPCH if wl.startswith("H4o") else (TPCDS if wl.startswith("DS") else TPCH)
        X, R, tot = shares(WORKLOADS[wl], names)
        res = json.load(open(ROOT / f"results/{exp}_summary.json"))[wl]
        c1i, c6 = res["C1i"]["reduction_pct"]["db_s"], res["C6"]["reduction_pct"]["db_s"]
        rows[wl] = {"X": X, "R": R, "recorded_db_s": tot, "C1i": c1i, "C6": c6, "delta": c6 - c1i}
        print(f"{wl:8s} X {X:5.3f}  R {R:5.3f}  C1i {c1i:5.1f}  Delta {c6 - c1i:5.1f}")
    w = list(rows)
    out = {"workloads": rows,
           "rho_R_delta": spearman([rows[k]["R"] for k in w], [rows[k]["delta"] for k in w]),
           "rho_X_C1i": spearman([rows[k]["X"] for k in w], [rows[k]["C1i"] for k in w])}
    out["G1_R_is_predictor"] = out["rho_R_delta"] >= 0.7
    print(json.dumps({k: v for k, v in out.items() if k != "workloads"}))
    json.dump(out, open(a.out, "w"), indent=1)


if __name__ == "__main__":
    main()
