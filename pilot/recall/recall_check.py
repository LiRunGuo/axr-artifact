#!/usr/bin/env python3
"""Benchmark-recall check on the recorded TPC-H traces (pilot/recall/PLAN.md): R1 canonical-only identifiers in the
agents' queries vs a control, R2 textual similarity of final queries to the reference queries vs between siblings.

  python3 pilot/recall/recall_check.py              -> results/recall_summary.json
  python3 pilot/recall/recall_check.py --obf        -> results/recall_obf_summary.json (de-benchmarked workload
      H4o, pilot/agentdb_obf/PLAN.md: new question texts, `shop` names excluded, reference renamed for R2, leakage)
  python3 pilot/recall/recall_check.py --tpcds      -> results/recall_tpcds_summary.json (DS4, DS4b; PLAN.md
      Amendment 1: reference = the official query a task was generated from, TPC-DS schema names by prefix)
  ... [--obf|--tpcds] --wl H4oPro=runs/agentdb_obf/SF10_N4_pro --out results/recall_e9.json  (E9 Part C recordings)
"""
import argparse
import difflib
import glob
import itertools
import json
import re
import statistics as st
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNS = {"N4": "runs/agentdb_tpch/SF10_N4", "N16": "runs/agentdb_tpch/SF10_N16"}
SCHEMA = {
    "lineitem": "orderkey partkey suppkey linenumber quantity extendedprice discount tax returnflag linestatus shipdate "
                "commitdate receiptdate shipinstruct shipmode comment",
    "orders": "orderkey custkey orderstatus totalprice orderdate orderpriority clerk shippriority comment",
    "customer": "custkey name address nationkey phone acctbal mktsegment comment",
    "part": "partkey name mfgr brand type size container retailprice comment",
    "partsupp": "partkey suppkey availqty supplycost comment",
    "supplier": "suppkey name address nationkey phone acctbal comment",
    "nation": "nationkey name regionkey comment",
    "region": "regionkey name comment",
}
PREFIX = {"lineitem": "l_", "orders": "o_", "customer": "c_", "part": "p_", "partsupp": "ps_", "supplier": "s_",
          "nation": "n_", "region": "r_"}
SCHEMA_NAMES = set(SCHEMA) | {PREFIX[t] + c for t, cs in SCHEMA.items() for c in cs.split()}
TPCDS_RUNS = {"DS4": "runs/agentdb_tpcds/SF10_N4", "DS4b": "runs/agentdb_tpcds/SF10_N4b"}
TPCDS_TABLES = """call_center catalog_page catalog_returns catalog_sales customer customer_address customer_demographics
date_dim household_demographics income_band inventory item promotion reason ship_mode store store_returns store_sales
time_dim warehouse web_page web_returns web_sales web_site""".split()
TPCDS_PREFIXES = "ss sr cs cr ws wr inv w s c ca cd hd ib d t i p r sm cc cp web wp".split()


class _TpcdsNames:
    """TPC-DS schema names (PLAN.md Amendment 1): the 24 table names and any token with a TPC-DS column prefix."""
    def __contains__(self, t):
        return t in TPCDS_TABLES or any(t.startswith(p + "_") for p in TPCDS_PREFIXES)

    def __or__(self, other):
        raise TypeError("not a set")


TPCDS_SCHEMA = _TpcdsNames()
SQL_WORDS = set("""select from where group by order having sum avg count min max case when then else end as and or not
in exists like between date interval extract year month day substring substr cast desc asc limit join on inner left
right outer full cross distinct create view drop with union all any some is null coalesce round numeric decimal
varchar char integer int bigint true false nullif abs over partition rank row_number dense_rank first last nulls
using lateral values text double precision float real string_agg trim upper lower position for to_char date_part
date_trunc current_date filter within least greatest mod power sqrt ln log exp ceil floor sign length char_length
returning into table temporary temp public information_schema columns column_name data_type table_name
table_schema ordinal_position""".split())


def norm_sql(s):
    s = re.sub(r"--[^\n]*", " ", s or "")
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S)
    s = re.sub(r"'(?:[^']|'')*'", " $ ", s)  # string literals
    return s


def tokens(s):
    """Normalized token list for R2: identifiers/keywords lowercased, literals as placeholders."""
    s = norm_sql(s).lower()
    out = []
    for t in re.findall(r"[a-z_][a-z0-9_]*|\d+(?:\.\d+)?|\$|[^\s\w]", s):
        out.append("#" if re.fullmatch(r"\d+(?:\.\d+)?", t) else t)
    return out


def idents(s):
    return {t.lower() for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", norm_sql(s))}


def latest(run):
    return sorted(glob.glob(str(ROOT / run / "2*/")))[-1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--obf", action="store_true")
    ap.add_argument("--tpcds", action="store_true")
    ap.add_argument("--wl", action="append", default=[], help="NAME=RUN_DIR: check these recordings instead (E9 Part C)")
    ap.add_argument("--out", default=None, help="output file (default: per mode)")
    a = ap.parse_args()
    obf, tpcds = a.obf, a.tpcds
    runs, shop_names, rename = RUNS, set(), (lambda sql: sql)
    tasks_file, out_file = "data/datasets/tpch/tasks.json", "results/recall_summary.json"
    if obf:
        import sys
        sys.path.insert(0, str(ROOT / "pilot/agentdb_obf"))
        import mapping
        runs = {"H4o": "runs/agentdb_obf/SF10_N4"}
        shop_names = set(mapping.RENAME.values()) | {mapping.SCHEMA}
        rename = mapping.obfuscate_sql
        tasks_file, out_file = "pilot/agentdb_obf/tasks_obf.json", "results/recall_obf_summary.json"
    schema_names, gold_file = SCHEMA_NAMES, "runs/agentdb_tpch/gold_sf10.json"
    if tpcds:
        runs, gold_file, out_file = TPCDS_RUNS, "runs/agentdb_tpcds/gold_sf10.json", "results/recall_tpcds_summary.json"
        schema_names = TPCDS_SCHEMA
    if a.wl:
        runs = dict(x.split("=", 1) for x in a.wl)
    if a.out:
        out_file = a.out
    gold = {g["query_nr"]: g["sql"] for g in json.load(open(ROOT / gold_file)) if g.get("sql")}
    if tpcds:  # per workload: the task file named in its (latest) recording's config
        tasks_by_wl = {wl: {t["question_id"]: t for t in json.load(open(ROOT / json.load(open(Path(latest(run)) / "config.json"))["tasks"]))}
                       for wl, run in runs.items()}
    else:
        t = {t["question_id"]: t for t in json.load(open(ROOT / tasks_file))}
        tasks_by_wl = {wl: t for wl in runs}
    out = {}
    for wl, run in runs.items():
        tasks = tasks_by_wl[wl]
        qwords = {q: idents(tasks[q]["question"] + " " + " ".join(tasks[q].get("params", []))) for q in tasks}
        canon = {q: {t for t in idents(gold[q]) if t not in schema_names and t not in SQL_WORDS and len(t) >= 3
                     and t not in qwords[q] and t not in shop_names} for q in tasks if q in gold}
        out.setdefault("canonical_only_identifiers", {})[wl] = {q: sorted(v) for q, v in canon.items()}
        d = latest(run)
        att = [json.loads(l) for l in open(Path(d) / "attempts.jsonl")]
        steps = [json.loads(l) for l in open(Path(d) / "steps.jsonl")]
        stmts = [s for s in steps if s.get("tool") == "execute_sql" and s.get("sql")]
        qs = sorted({a["question_id"] for a in att})

        def ctrl_set(q, adjusted):
            other = set().union(*(canon[p] for p in canon if p != q)) - canon[q]
            return other - qwords[q] if adjusted else other

        def rates(items, sqlkey):
            r = {"n": len(items), "with_canonical_only": 0, "control_plan": 0, "control_adjusted": 0,
                 "mean_fraction_of_canonical_only": []}
            for x in items:
                q, ids = x["question_id"], idents(x[sqlkey])
                r["with_canonical_only"] += bool(ids & canon[q])
                r["control_plan"] += bool(ids & ctrl_set(q, False))
                r["control_adjusted"] += bool(ids & ctrl_set(q, True))
                if canon[q]:
                    r["mean_fraction_of_canonical_only"].append(len(ids & canon[q]) / len(canon[q]))
            for k in ("with_canonical_only", "control_plan", "control_adjusted"):
                r[k + "_pct"] = 100 * r[k] / max(1, r["n"])
            r["mean_fraction_of_canonical_only"] = st.mean(r["mean_fraction_of_canonical_only"] or [0])
            return r

        finals = [a for a in att if a.get("final_sql")]
        sim_gold = [difflib.SequenceMatcher(None, tokens(a["final_sql"]), tokens(rename(gold[a["question_id"]]))).ratio()
                    for a in finals]
        sib = []
        for q in qs:
            fq = [tokens(a["final_sql"]) for a in finals if a["question_id"] == q]
            sib += [difflib.SequenceMatcher(None, x, y).ratio() for x, y in itertools.combinations(fq, 2)]
        res = {
            "questions": qs, "attempts": len(att), "final_queries": len(finals),
            "R1_final": rates(finals, "final_sql"), "R1_statements": rates(stmts, "sql"),
            "R2": {"median_sim_to_reference": st.median(sim_gold), "share_ge_0.9_pct": 100 * sum(x >= 0.9 for x in sim_gold) / len(sim_gold),
                   "median_sibling_pairwise_sim": st.median(sib), "n_sibling_pairs": len(sib)},
        }
        r1 = res["R1_final"]
        res["indicated"] = {"a": r1["with_canonical_only_pct"] - r1["control_plan_pct"] >= 20,
                            "b": res["R2"]["share_ge_0.9_pct"] >= 25}
        # per question: which canonical-only identifiers the final queries used
        res["per_question"] = {q: {"canonical_only": sorted(canon[q]),
                                   "used_in_finals": sorted(set().union(*[idents(a["final_sql"]) & canon[q] for a in finals if a["question_id"] == q] or [set()]))}
                               for q in qs}
        if obf:  # leakage: attempts with any statement naming a TPC-H table/column or 'tpch'
            leak = {(s["question_id"], s["attempt"]) for s in stmts if idents(s["sql"]) & (SCHEMA_NAMES | {"tpch"})}
            res["leakage"] = {"attempts_with_tpch_names": len(leak), "pct_of_attempts": 100 * len(leak) / len(att)}
        out[wl] = res
    out["recall_indicated"] = any(out[w]["indicated"]["a"] or out[w]["indicated"]["b"] for w in runs)
    (ROOT / "results").mkdir(exist_ok=True)
    json.dump(out, open(ROOT / out_file, "w"), indent=1)
    for wl in runs:
        r = out[wl]
        print(wl, "finals", r["final_queries"], "R1 final:", {k: round(v, 1) for k, v in r["R1_final"].items() if k.endswith("pct")},
              "R1 stmts:", {k: round(v, 1) for k, v in r["R1_statements"].items() if k.endswith("pct")},
              "R2:", {k: round(v, 3) for k, v in r["R2"].items()}, "indicated:", r["indicated"])
    print("recall_indicated:", out["recall_indicated"])


if __name__ == "__main__":
    main()
