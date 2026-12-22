#!/usr/bin/env python3
"""G2 (pilot/go_nogo/PLAN.md): upper bounds of near-miss reuse (generalized materialization) on the C3 plans.

Same method as pilot C3's `sub_axr_rules`: statements of a task in execution order; a node at an AXR candidate type
(never below a Gather) counts as saved if an earlier statement of the task computed a subtree with the same
signature; saved time = node's inclusive actual time / plan time × isolated statement time; no descent below a
saved node. Signature variants: exact (S_axr), constants abstracted (S_const), + scan-local filters removed
(S_nofilter), roll-up of aggregates (S_rollup), any (S_gen).
"""
import hashlib
import json
import re
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb_tpch"))
from analyze_c3 import AXR_CANDIDATES, COND_KEYS, alias_map, node_ms, task_events  # noqa: E402

SCANS = {"Seq Scan", "Index Scan", "Index Only Scan", "Bitmap Heap Scan"}
SCAN_FILTERS = {"Filter", "Index Cond", "Recheck Cond"}
LIT = re.compile(r"'(?:[^']|'')*'")
NUM = re.compile(r"(?<![\w.$])-?\d+(?:\.\d+)?(?![\w.])")


def abstract(s):
    return NUM.sub("?", LIT.sub("'?'", s))


def local_only(cond):
    """True if a scan condition references only the scanned relation (no join column, no parameter)."""
    return not re.search(r"\b[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*\b", cond) and "$" not in cond


def sig(node, am, mode):
    """mode: 'exact' | 'const' | 'nofilter'"""
    nt = node["Node Type"].replace("Parallel ", "")
    kids = node.get("Plans", [])
    if nt in ("Gather", "Gather Merge") and len(kids) == 1:
        return sig(kids[0], am, mode)
    if mode == "nofilter" and nt in SCANS:
        nt = "Scan"
        kids = [k for k in kids if k["Node Type"] != "Bitmap Index Scan"]
    parts = [nt]
    for k in COND_KEYS:
        v = node.get(k)
        if v is None or k == "Parent Relationship":
            continue
        if mode == "nofilter" and node["Node Type"].replace("Parallel ", "") in SCANS:
            if k == "Index Name" or (k in SCAN_FILTERS and local_only(json.dumps(v))):
                continue
        s = json.dumps(v, sort_keys=True)
        for al, rel in am.items():
            s = re.sub(rf"\b{re.escape(al)}\.", rel + ".", s)
        if mode in ("const", "nofilter"):
            s = abstract(s)
        parts.append(f"{k}={s}")
    parts += [sig(c, am, mode) for c in kids]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


def conjuncts(cond):
    """Top-level AND conjuncts of a PostgreSQL EXPLAIN condition string, outer parentheses stripped."""
    c = cond.strip()
    while c.startswith("(") and c.endswith(")"):
        depth, ok = 0, True
        for i, ch in enumerate(c):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and i < len(c) - 1:
                ok = False
                break
        if not ok:
            break
        c = c[1:-1].strip()
    out, depth, cur, i = [], 0, "", 0
    while i < len(c):
        if depth == 0 and c.startswith(" AND ", i):
            out.append(cur.strip())
            cur, i = "", i + 5
            continue
        depth += c[i] == "("
        depth -= c[i] == ")"
        cur += c[i]
        i += 1
    out.append(cur.strip())
    return {x.strip("()") for x in out if x}


def scan_preds(node, am):
    """Per scan (DFS order, Gather transparent, Bitmap Index Scan folded): set of local filter conjuncts."""
    res = []

    def walk(n):
        nt = n["Node Type"].replace("Parallel ", "")
        if nt in SCANS:
            ps = set()
            for k in SCAN_FILTERS:
                for m in [n] + [c for c in n.get("Plans", []) if c["Node Type"] == "Bitmap Index Scan"]:
                    v = m.get(k)
                    if v and local_only(json.dumps(v)):
                        ps |= conjuncts(v)
            res.append(frozenset(ps))
            return
        for c in n.get("Plans", []):
            walk(c)
    walk(node)
    return tuple(res)


def agg_input(node):
    """Input of an aggregate for roll-up matching: skip Gather / Sort / Partial Aggregate wrappers."""
    n = node["Plans"][0] if node.get("Plans") else None
    while n is not None and (n["Node Type"].replace("Parallel ", "") in ("Gather", "Gather Merge", "Sort",
                                                                        "Incremental Sort")
                             or (n["Node Type"] == "Aggregate" and n.get("Partial Mode") == "Partial")):
        n = n["Plans"][0] if n.get("Plans") else None
    return n


def group_keys(node, am):
    ks = node.get("Group Key") or []
    out = set()
    for k in ks:
        for al, rel in am.items():
            k = re.sub(rf"\b{re.escape(al)}\.", rel + ".", k)
        out.add(re.sub(r"^\w+\.", "", k))  # unqualified: GROUP BY p_brand vs part.p_brand
    return frozenset(out)


def all_nodes(n):
    yield n
    for c in n.get("Plans", []):
        yield from all_nodes(c)


def statement_saving(plan, comp, aggs, variants):
    """Saved fraction per variant for one plan, given the task's earlier signatures."""
    root = plan["Plan"]
    am = alias_map(root)
    cap = max(root.get("Actual Total Time", 0.0), 1e-9)
    out = {}
    for v in variants:
        saved = 0.0

        def hit(n):
            nt = n["Node Type"]
            if v in ("exact", "const", "nofilter"):
                return sig(n, am, v) in comp[v]
            if v == "subsume":
                if sig(n, am, "exact") in comp["exact"]:
                    return True
                later = scan_preds(n, am)
                return any(len(e) == len(later) and all(a <= b for a, b in zip(e, later))
                           for e in comp["preds"].get(sig(n, am, "nofilter"), ()))
            if v == "rollup":
                if sig(n, am, "exact") in comp["exact"]:
                    return True
                if nt == "Aggregate" and n.get("Partial Mode") != "Partial":
                    inp = agg_input(n)
                    if inp is not None:
                        g = group_keys(n, am)
                        return any(g <= g0 for g0 in aggs.get(sig(inp, am, "exact"), ()))
                return False
            if v == "gen":
                return any(hit_v(n, w) for w in ("exact", "const", "nofilter", "rollup"))
            if v == "realistic":  # exact, subsumption (residual filter on an existing result), or roll-up
                return any(hit_v(n, w) for w in ("exact", "subsume", "rollup"))
            raise ValueError(v)

        def hit_v(n, w):
            nonlocal v
            old, v = v, w
            try:
                return hit(n)
            finally:
                v = old

        def walk(n, below_gather=False):
            nonlocal saved
            nt = n["Node Type"]
            if not below_gather and nt in AXR_CANDIDATES and hit(n):
                saved += node_ms(n, cap)
                return
            for c in n.get("Plans", []):
                walk(c, below_gather or nt in ("Gather", "Gather Merge"))

        walk(root)
        out[v] = min(saved / cap, 1.0)
    return out


def register(plan, comp, aggs):
    root = plan["Plan"]
    am = alias_map(root)
    for n in all_nodes(root):
        for m in ("exact", "const", "nofilter"):
            comp[m].add(sig(n, am, m))
        comp["preds"][sig(n, am, "nofilter")].add(scan_preds(n, am))
        if n["Node Type"] == "Aggregate" and n.get("Partial Mode") != "Partial" and n.get("Group Key"):
            inp = agg_input(n)
            if inp is not None:
                aggs[sig(inp, am, "exact")].add(group_keys(n, am))


VARIANTS = ("exact", "const", "nofilter", "rollup", "gen", "subsume", "realistic")


def task_savings(events, M):
    T = 0.0
    sv = dict.fromkeys(VARIANTS, 0.0)
    comp = {m: set() for m in ("exact", "const", "nofilter")}
    comp["preds"] = defaultdict(set)
    aggs = defaultdict(set)
    seen = set()
    for _, key, _ in events:
        m = M.get(key)
        if not m or m.get("time_s") is None:
            continue
        t = m["time_s"]
        T += t
        plan = m.get("plan")
        if isinstance(plan, dict) and "Plan" in plan:
            fr = statement_saving(plan, comp, aggs, VARIANTS)
            for v in VARIANTS:
                sv[v] += fr[v] * t
            register(plan, comp, aggs)
        elif key in seen:  # no valid plan (multi-statement string): exact repeats only, as in C3
            for v in VARIANTS:
                sv[v] += t
        seen.add(key)
    return T, sv


def main():
    M = {}
    for l in open(ROOT / "runs/agentdb_tpch/c3_measure.jsonl"):
        r = json.loads(l)
        M[r["key"]] = r
    res = {}
    for run in ("SF10_N4", "SF10_N16"):
        per = {v: [] for v in VARIANTS}
        tot, totT = defaultdict(float), 0.0
        for q, evs in task_events(f"runs/agentdb_tpch/{run}").items():
            T, sv = task_savings(evs, M)
            if T <= 0:
                continue
            totT += T
            for v in VARIANTS:
                per[v].append(sv[v] / T)
                tot[v] += sv[v]
        med = {v: 100 * st.median(per[v]) for v in VARIANTS}
        res[run] = {"tasks": len(per["exact"]), "task_median_pct": med,
                    "all_tasks_pct": {v: 100 * tot[v] / totT for v in VARIANTS},
                    "delta_gen_minus_axr_median_pt": med["gen"] - med["exact"],
                    "delta_each_minus_axr_median_pt": {v: med[v] - med["exact"] for v in VARIANTS}}
        print(run, json.dumps(res[run], indent=1))
    # descriptive (not part of the pre-registered rule): how much of the near-miss potential needs no speculative
    # generalization, i.e. an earlier result with weaker scan predicates already exists
    d = res["SF10_N4"]["delta_gen_minus_axr_median_pt"]
    each = res["SF10_N4"]["delta_each_minus_axr_median_pt"]
    if d >= 10:
        verdict = "pursue generalized materialization"
    elif d >= 5:
        verdict = "pursue only variants with >= 5 pt alone: " + str([v for v in ("const", "nofilter", "rollup")
                                                                      if each[v] >= 5])
    else:
        verdict = "not justified (< 5 pt)"
    res["G2_verdict"] = verdict
    print("G2 verdict (N4, task median, Δ = S_gen − S_axr = %.1f pt): %s" % (d, verdict))
    out = ROOT / "results/go_nogo_g2.json"
    json.dump(res, open(out, "w"), indent=1)


if __name__ == "__main__":
    main()
