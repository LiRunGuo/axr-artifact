#!/usr/bin/env python3
"""Pilot C3 analysis (PLAN_C3.md): per-task savings upper bounds for (甲) sharing and (乙) approximate exploration,
from runs/agentdb_tpch/c3_measure.jsonl (isolated re-execution) and the C2 SF10 logs. Writes c3_summary.json."""
import hashlib
import json
import re
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from analyze import norm  # noqa: E402

COND_KEYS = ["Filter", "Index Cond", "Recheck Cond", "Hash Cond", "Merge Cond", "Join Filter", "Group Key",
             "Sort Key", "Join Type", "Strategy", "Index Name", "Relation Name", "Subplan Name", "CTE Name",
             "Parent Relationship"]


def alias_map(plan, m=None):
    m = {} if m is None else m
    if plan.get("Alias") and plan.get("Relation Name") and plan["Alias"] != plan["Relation Name"]:
        m[plan["Alias"]] = plan["Relation Name"]
    for c in plan.get("Plans", []):
        alias_map(c, m)
    return m


def signature(node, am):
    nt = node["Node Type"].replace("Parallel ", "")
    kids = node.get("Plans", [])
    if nt in ("Gather", "Gather Merge") and len(kids) == 1:
        return signature(kids[0], am)
    parts = [nt]
    for k in COND_KEYS:
        v = node.get(k)
        if v is None or k == "Parent Relationship":
            continue
        s = json.dumps(v, sort_keys=True)
        for al, rel in am.items():
            s = re.sub(rf"\b{re.escape(al)}\.", rel + ".", s)
        parts.append(f"{k}={s}")
    parts += [signature(c, am) for c in kids]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


def node_ms(node, cap):
    return min(node.get("Actual Total Time", 0.0) * max(1, node.get("Actual Loops", 1)), cap)


JOIN_AGG = ("Hash Join", "Merge Join", "Nested Loop", "Aggregate", "WindowAgg")


def has_join_agg(n):
    return n["Node Type"].replace("Parallel ", "") in JOIN_AGG or any(has_join_agg(c) for c in n.get("Plans", []))


AXR_CANDIDATES = ("Aggregate", "Hash Join", "Merge Join", "Nested Loop", "Sort", "Unique", "Gather", "Gather Merge")


def axr_like_saving_fraction(plan, computed):
    """Like sub_saving_fraction, but only at AXR's candidate node types and never below a Gather (AXR's MVP
    rules); signatures still treat Gather as transparent, as in the C3 bound."""
    root = plan["Plan"]
    am = alias_map(root)
    cap = max(root.get("Actual Total Time", 0.0), 1e-9)
    saved = 0.0

    def walk(n, below_gather=False):
        nonlocal saved
        nt = n["Node Type"]
        if not below_gather and nt in AXR_CANDIDATES and signature(n, am) in computed:
            saved += node_ms(n, cap)
            return
        for c in n.get("Plans", []):
            walk(c, below_gather or nt in ("Gather", "Gather Merge"))

    walk(root)
    return min(saved / cap, 1.0)


def sub_saving_fraction(plan, computed, nontrivial_only=False):
    """Fraction of this statement's plan time covered by subtrees already computed earlier (top-down, no descent
    below a reused subtree). Returns (fraction, set of all subtree signatures of this plan)."""
    root = plan["Plan"]
    am = alias_map(root)
    cap = max(root.get("Actual Total Time", 0.0), 1e-9)
    saved, sigs = 0.0, set()

    def walk(n, reuse_possible=True):
        nonlocal saved
        sg = signature(n, am)
        sigs.add(sg)
        if reuse_possible and sg in computed and (not nontrivial_only or has_join_agg(n)):
            saved += node_ms(n, cap)
            reuse_possible = False  # descendants are covered
        for c in n.get("Plans", []):
            walk(c, reuse_possible)

    walk(root)
    return min(saved / cap, 1.0), sigs


def task_events(run_dir):
    d = sorted((ROOT / run_dir).glob("2*/"))[-1]
    steps = [json.loads(l) for l in open(d / "steps.jsonl")]
    A = [json.loads(l) for l in open(d / "attempts.jsonl")]
    ev = defaultdict(list)
    executed = defaultdict(set)
    last_t = defaultdict(float)
    for s in steps:
        k = (s["question_id"], s["attempt"])
        last_t[k] = max(last_t[k], s["llm_t_done"])
        if s.get("tool") == "execute_sql" and s.get("sql") and s.get("ok"):
            ev[s["question_id"]].append((s["t_exec"], norm(s["sql"]), "explore"))
            executed[k].add(norm(s["sql"]))
    for a in A:
        k = (a["question_id"], a["attempt"])
        if a.get("final_sql") and norm(a["final_sql"]) not in executed[k]:
            ev[a["question_id"]].append((last_t[k] + 1e-3, norm(a["final_sql"]), "final"))
    return {q: sorted(v) for q, v in ev.items()}


def savings(events, M):
    T = 0.0
    sv = {"exact": 0.0, "canon": 0.0, "result": 0.0, "sub": 0.0, "sub_joinagg": 0.0, "sub_axr_rules": 0.0, "approx": 0.0}
    seen = {"exact": set(), "canon": set(), "result": set()}
    computed = set()
    seen_sub_exact = set()
    missing = 0
    for _, key, kind in events:
        m = M.get(key)
        if not m or m.get("time_s") is None:
            missing += 1
            continue
        t = m["time_s"]
        T += t
        trivial = (m.get("n_rows", 0) < 2 and m.get("n_cols", 0) < 2)
        keys = {"exact": key, "canon": m.get("canonical") or key,
                "result": key if (trivial or not m.get("ok")) else ("R:" + m["result_hash"])}
        for name, kk in keys.items():
            if kk in seen[name]:
                sv[name] += t
            seen[name].add(kk)
        plan = m.get("plan")
        if isinstance(plan, dict) and "Plan" in plan:
            frac, sigs = sub_saving_fraction(plan, computed)
            frac_nt, _ = sub_saving_fraction(plan, computed, nontrivial_only=True)
            sv["sub_axr_rules"] += axr_like_saving_fraction(plan, computed) * t
            sv["sub"] += frac * t
            sv["sub_joinagg"] += frac_nt * t
            computed |= sigs
        else:
            # no valid plan (multi-statement strings: EXPLAIN applied to the first statement only, 11 cases):
            # count only an exact repeat, no sub-plan reuse (conservative; keeps S_sub >= S_exact)
            sv["sub"] += t if key in seen_sub_exact else 0.0
            sv["sub_joinagg"] += t if key in seen_sub_exact else 0.0
            sv["sub_axr_rules"] += t if key in seen_sub_exact else 0.0
        seen_sub_exact.add(key)
        ap = m.get("approx") or {}
        if kind == "explore" and ap.get("max_rel_err") is not None and ap["max_rel_err"] <= 0.10:
            sv["approx"] += max(0.0, t - ap["time_s"])
    return T, sv, missing


def main():
    M = {}
    for l in open(ROOT / "runs/agentdb_tpch/c3_measure.jsonl"):
        r = json.loads(l)
        M[r["key"]] = r
    res = {"n_measured": len(M),
           "n_invalid_plans_multi_statement": sum(1 for r in M.values() if "plan" in r and not isinstance(r["plan"], dict)),
           "n_eligible_approx": sum(1 for r in M.values() if r.get("approx")),
           "n_approx_ok_err10": sum(1 for r in M.values() if (r.get("approx") or {}).get("max_rel_err") is not None
                                    and r["approx"]["max_rel_err"] <= 0.10),
           "runs": {}}
    for run in ["SF10_N4", "SF10_N16"]:
        per = {k: [] for k in ["exact", "canon", "result", "sub", "sub_joinagg", "sub_axr_rules", "approx"]}
        totT, tot = 0.0, defaultdict(float)
        miss = 0
        for q, evs in task_events(f"runs/agentdb_tpch/{run}").items():
            T, sv, mi = savings(evs, M)
            miss += mi
            if T <= 0:
                continue
            totT += T
            for k in per:
                per[k].append(sv[k] / T)
                tot[k] += sv[k]
        res["runs"][run] = {
            "tasks": len(per["exact"]), "missing_statements": miss, "task_db_time_total_s": totT,
            "median": {k: st.median(v) for k, v in per.items()},
            "total": {k: tot[k] / totT for k in per},
            "potential_jia": max(st.median(per["canon"]), st.median(per["sub"])),
            "potential_yi": st.median(per["approx"]),
        }
    errs = sorted(r["approx"]["max_rel_err"] for r in M.values() if (r.get("approx") or {}).get("max_rel_err") is not None)
    res["approx_error_quantiles"] = {q: errs[min(len(errs) - 1, int(q * len(errs)))] for q in (0.25, 0.5, 0.75)} if errs else {}
    res["approx_speedup_median"] = st.median(r["time_s"] / max(r["approx"]["time_s"], 1e-6) for r in M.values()
                                             if (r.get("approx") or {}).get("time_s")) if errs else None
    json.dump(res, open(ROOT / "runs/agentdb_tpch/c3_summary.json", "w"), indent=1)
    print("approx: max-rel-error quartiles", res["approx_error_quantiles"], "median speedup", res["approx_speedup_median"])
    print(json.dumps({k: v for k, v in res.items() if k != "runs"}))
    for run, r in res["runs"].items():
        f = lambda d: {k: f"{100 * v:.1f}%" for k, v in d.items()}  # noqa: E731
        print(f"{run}: tasks={r['tasks']} missing={r['missing_statements']} DB={r['task_db_time_total_s']:.0f}s")
        print(f"  task-median savings: {f(r['median'])}")
        print(f"  all-task savings:    {f(r['total'])}")
        print(f"  potential 甲 (max canon, sub) = {100 * r['potential_jia']:.1f}%   potential 乙 (approx) = "
              f"{100 * r['potential_yi']:.1f}%")


if __name__ == "__main__":
    main()
