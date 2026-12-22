#!/usr/bin/env python3
"""PLAN_E13.md: closed-loop vs open-loop replay (C0, C1i, C6 on N4, N16, DS4b; final build). Per workload, loop and
configuration: mean over the blocks of database time, mean attempt end-to-end time, question completion time (first
attempt's start to last attempt's end, mean over questions), the makespan proxy of Table 3 (longest attempt, mean
over questions), workload span (first start to last end) and in-flight waits; reductions against C0 of the same
loop (ratio of means, and paired per block); Δ = C6 − C1i in points of C0 database time; correctness against the
union of the C0 digests of the same workload (both loops and the warm-up).

  e13_summary.py  ->  results/E13_summary.json
"""
import glob
import json
import re
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_E1 import complete, load, metrics  # noqa: E402

P = "E13"
EXPECTED = {"N4": 88, "N16": 128, "DS4b": 120}
KEYS = ("db_s", "e2e_mean_s", "completion_mean_s", "makespan_mean_s", "span_s", "waits", "wait_hits", "wait_s")


def run_metrics(S, A):
    m = metrics(S, A)
    by_task = defaultdict(list)
    for r in A:
        by_task[r["task"]].append(r)
    m["completion_mean_s"] = st.mean(max(r["t_end"] for r in v) - min(r["t_begin"] for r in v)
                                     for v in by_task.values())
    m["span_s"] = max(r["t_end"] for r in A) - min(r["t_begin"] for r in A)
    m["wait_hits"] = sum((s["axr"] or {}).get("wait_hits", 0) for s in S)
    return m


def main():
    runs, excluded = defaultdict(dict), []
    for d in sorted(glob.glob(str(ROOT / f"runs/axr_bench/{P}_*"))):
        m = re.match(rf"{P}_([A-Za-z0-9]+)_(C\d[a-z]?)(cl)?_r(\d+)_", Path(d).name)
        if not (m and (Path(d) / "summary.json").exists()):
            continue
        n_att = sum(1 for line in open(Path(d) / "attempts.jsonl") if "failed" not in line)
        if not complete(d) or n_att != EXPECTED[m[1]]:
            excluded.append(Path(d).name)
            continue
        runs[(m[1], "closed" if m[3] else "open", m[2])][int(m[4])] = d
    out = {"excluded_runs": excluded}
    for wl in EXPECTED:
        if not any(k[0] == wl for k in runs):
            continue
        ref = defaultdict(set)
        for d in [d for k, v in runs.items() if k[0] == wl and k[2] == "C0" for d in v.values()] + \
                glob.glob(str(ROOT / f"runs/axr_bench/{P}warmup_{wl}_C0_*")):
            for s in load(d)[0]:
                if s["digest"]:
                    ref[s["key"]].add(s["digest"])
        res = {}
        for loop in ("open", "closed"):
            M = {c: {r: run_metrics(*load(d)[:2]) for r, d in runs.get((wl, loop, c), {}).items()}
                 for c in ("C0", "C1i", "C6")}
            if not M["C0"]:
                continue
            L = {"blocks": {c: sorted(M[c]) for c in M}}
            for c in M:
                if not M[c]:
                    continue
                L[c] = {"mean": {k: st.mean(x[k] for x in M[c].values()) for k in KEYS}}
                if c != "C0":
                    red = {}
                    for k in ("db_s", "e2e_mean_s", "completion_mean_s", "makespan_mean_s", "span_s"):
                        paired = [100 * (1 - M[c][r][k] / M["C0"][r][k]) for r in M[c] if r in M["C0"]]
                        red[k] = {"mean": 100 * (1 - L[c]["mean"][k] / L["C0"]["mean"][k]),
                                  "paired": [min(paired), max(paired)] if paired else None}
                    L[c]["reduction_pct"] = red
                    mism, lim = 0, 0
                    for d in runs[(wl, loop, c)].values():
                        for s in load(d)[0]:
                            if s["digest"] and s["key"] in ref and s["digest"] not in ref[s["key"]]:
                                if "limit" in s["key"].lower() or s["key"].lstrip().lower().startswith("explain"):
                                    lim += 1
                                else:
                                    mism += 1
                    L[c]["true_mismatches"], L[c]["limit_or_explain_diffs"] = mism, lim
            if M["C1i"] and M["C6"]:
                d6 = [100 * (M["C1i"][r]["db_s"] - M["C6"][r]["db_s"]) / M["C0"][r]["db_s"]
                      for r in M["C6"] if r in M["C1i"] and r in M["C0"]]
                L["delta_c6_c1i"] = {"mean": L["C6"]["reduction_pct"]["db_s"]["mean"]
                                     - L["C1i"]["reduction_pct"]["db_s"]["mean"],
                                     "paired": [min(d6), max(d6)] if d6 else None}
            res[loop] = L
        out[wl] = res
    json.dump(out, open(ROOT / "results/E13_summary.json", "w"), indent=1)
    for wl in EXPECTED:
        for loop, L in out.get(wl, {}).items():
            print(wl, loop, {c: {k: round(v["mean"], 1) for k, v in L[c].get("reduction_pct", {}).items()}
                             for c in ("C1i", "C6") if c in L}, "delta", L.get("delta_c6_c1i"))
    print("excluded", excluded)


if __name__ == "__main__":
    main()
