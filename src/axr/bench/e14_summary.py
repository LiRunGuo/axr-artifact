#!/usr/bin/env python3
"""PLAN_E14.md Parts A-E (and the replays of H/F when present): per experiment prefix, workload and variant, mean over
the repeat blocks of database time, mean attempt end-to-end time, makespan proxy (longest attempt, mean over
questions), question completion time, workload span, GB written and in-flight waits; reductions against C0 of the
same prefix, workload and variant (budget variants use plain C0), as ratio of means and paired per block;
Delta = C6 - C1i in points of C0 database time; correctness against the union of the C0 digests of the workload
(every E14 prefix and the warm-ups: data and statistics are identical in all jobs).

  e14_summary.py  ->  results/E14_summary.json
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

QUESTIONS = {"N4": 22, "N16": 8, "H4o": 22, "H4oR2": 22, "H4oPro": 22, "DS4": 30, "DS4b": 30, "DS4bR2": 30,
             "DS4bPro": 30, "DS4c": 30, "DS4cR2": 30, "DS4cPro": 30}
KEYS = ("db_s", "e2e_mean_s", "makespan_mean_s", "completion_mean_s", "span_s", "gb_written", "gb_read", "waits",
        "wait_s")
TAG = re.compile(r"(E14[A-Za-z]+)_([A-Za-z0-9]+)_((?:C\d[a-z]?)|P0|P)((?:@[a-z]+\d+)*)_r(\d+)_\d{8}_\d{6}$")


def expected(wl, variant):
    per_q = 16 if wl == "N16" else 4
    k = re.search(r"@k(\d+)", variant)
    return QUESTIONS[wl] * (min(per_q, int(k[1])) if k else per_q)


def run_metrics(d):
    S, A = load(d)[:2]
    m = metrics(S, A)
    by_task = defaultdict(list)
    for r in A:
        by_task[r["task"]].append(r)
    m["completion_mean_s"] = st.mean(max(r["t_end"] for r in v) - min(r["t_begin"] for r in v)
                                     for v in by_task.values())
    m["span_s"] = max(r["t_end"] for r in A) - min(r["t_begin"] for r in A)
    m["gb_read"] = sum((s.get("axr") or {}).get("bytes_read", 0) for s in S) / 2**30  # GiB read back through Reuse nodes (as gb_written)
    return m, S


def main():
    runs, excluded = defaultdict(dict), []
    for d in sorted(glob.glob(str(ROOT / "runs/axr_bench/E14*_*"))):
        m = TAG.match(Path(d).name)
        if not (m and (Path(d) / "summary.json").exists()):
            continue
        prefix, wl, cfg, variant, block = m[1], m[2], m[3], m[4], int(m[5])
        n_att = sum(1 for line in open(Path(d) / "attempts.jsonl") if "failed" not in line)
        if not complete(d) or n_att != expected(wl, variant):
            excluded.append(Path(d).name)
            continue
        runs[(prefix, wl, variant, cfg)][block] = d
    ref = defaultdict(lambda: defaultdict(set))  # wl -> statement key -> digests of C0 runs
    for (prefix, wl, variant, cfg), v in runs.items():
        if cfg == "C0":
            for d in v.values():
                for s in load(d)[0]:
                    if s["digest"]:
                        ref[wl][s["key"]].add(s["digest"])
    for d in glob.glob(str(ROOT / "runs/axr_bench/E14*warmup_*_C0_*")):
        if not (Path(d) / "summary.json").exists() or not complete(d):  # warm-up still running
            continue
        wl = Path(d).name.split("_")[1]
        for s in load(d)[0]:
            if s["digest"]:
                ref[wl][s["key"]].add(s["digest"])
    M = {k: {b: run_metrics(d) for b, d in v.items()} for k, v in runs.items()}
    out = {"excluded_runs": excluded, "results": {}}
    for (prefix, wl, variant, cfg), R in sorted(M.items()):
        base_variant = re.sub(r"@b\d+", "", variant)
        c0 = M.get((prefix, wl, base_variant, "C0")) or M.get(("E14A", wl, base_variant, "C0")) or {}
        e = {"blocks": sorted(R), "mean": {k: st.mean(R[b][0].get(k, 0) for b in R) for k in KEYS}}
        if cfg != "C0" and c0:
            c0m = {k: st.mean(c0[b][0].get(k, 0) for b in c0) for k in KEYS}
            e["reduction_pct"] = {}
            for k in ("db_s", "e2e_mean_s", "makespan_mean_s", "completion_mean_s", "span_s"):
                paired = [100 * (1 - R[b][0][k] / c0[b][0][k]) for b in R if b in c0 and c0[b][0][k]]
                e["reduction_pct"][k] = {"mean": 100 * (1 - e["mean"][k] / c0m[k]) if c0m[k] else None,
                                         "paired": [min(paired), max(paired)] if paired else None}
        mism = lim = 0
        for b in R:
            for s in R[b][1]:
                if s["digest"] and s["key"] in ref[wl] and s["digest"] not in ref[wl][s["key"]]:
                    if "limit" in s["key"].lower() or s["key"].lstrip().lower().startswith("explain"):
                        lim += 1
                    else:
                        mism += 1
        e["true_mismatches"], e["limit_or_explain_diffs"] = mism, lim
        out["results"][f"{prefix}|{wl}|{variant or '-'}|{cfg}"] = e
    # Delta = C6 - C1i (points of C0 database time), paired per block
    for key, e in list(out["results"].items()):
        prefix, wl, variant, cfg = key.split("|")
        if not cfg.startswith("C6"):
            continue
        v = "" if variant == "-" else variant
        r6, r1, r0 = M.get((prefix, wl, v, "C6")), M.get((prefix, wl, v, "C1i")), M.get((prefix, wl, v, "C0"))
        if r6 and r1 and r0:
            d = [100 * (r1[b][0]["db_s"] - r6[b][0]["db_s"]) / r0[b][0]["db_s"] for b in r6 if b in r1 and b in r0]
            e["delta_c6_c1i"] = {"mean": st.mean(d), "paired": [min(d), max(d)], "blocks": len(d)}
    json.dump(out, open(ROOT / "results/E14_summary.json", "w"), indent=1)
    for key, e in out["results"].items():
        red = e.get("reduction_pct", {}).get("db_s", {})
        print(f"{key:40s} n={len(e['blocks'])} db {e['mean']['db_s']:8.1f}s red {red.get('mean') or 0:6.1f} "
              f"{red.get('paired')} delta {e.get('delta_c6_c1i', {}).get('mean')} mism {e['true_mismatches']}")
    print("excluded", excluded)


if __name__ == "__main__":
    main()
