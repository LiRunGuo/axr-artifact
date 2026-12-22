#!/usr/bin/env python3
"""Compare concurrent replays (bench/replay.py output dirs) against a reference replay (normally axr.mode=off).

  compare.py <ref_dir> <dir> [<dir> ...]

Correctness: every statement's result digest must be one of the digests the reference produced for the same
statement text (LIMIT without ORDER BY and ORDER BY ... LIMIT ties are reported separately, as in
test/correctness.py). Performance: total DB time, median attempt end-to-end time, median task makespan
(slowest attempt of a task), and the AXR counters.
"""
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path


def load(d):
    d = Path(d)
    S = [json.loads(l) for l in open(d / "statements.jsonl")]
    A = [json.loads(l) for l in open(d / "attempts.jsonl")]
    summ = json.load(open(d / "summary.json")) if (d / "summary.json").exists() else {}
    return S, A, summ


def perf(S, A):
    by_task = defaultdict(list)
    for r in A:
        by_task[r["task"]].append(r["e2e_s"])
    return {"db_total_s": sum(s["db_s"] for s in S), "attempt_e2e_median_s": st.median(r["e2e_s"] for r in A),
            "attempt_e2e_mean_s": st.mean(r["e2e_s"] for r in A),
            "task_makespan_median_s": st.median(max(v) for v in by_task.values()),
            "errors": sum(1 for s in S if s["error"])}


def main():
    ref_S, ref_A, _ = load(sys.argv[1])
    ref = defaultdict(set)
    for s in ref_S:
        if s["digest"]:
            ref[s["key"]].add(s["digest"])
    p0 = perf(ref_S, ref_A)
    print(f"{'run':<44}{'db_s':>9}{'Δdb':>8}{'e2e_med':>9}{'Δe2e':>8}{'mkspan':>9}{'Δmk':>8}{'err':>5}{'mism':>6}"
          f"{'lim':>5}  axr")
    print(f"{Path(sys.argv[1]).name:<44}{p0['db_total_s']:>9.1f}{'':>8}{p0['attempt_e2e_median_s']:>9.1f}{'':>8}"
          f"{p0['task_makespan_median_s']:>9.1f}{'':>8}{p0['errors']:>5}")
    for d in sys.argv[2:]:
        S, A, summ = load(d)
        mism, lim = [], []
        for s in S:
            if s["digest"] and s["key"] in ref and s["digest"] not in ref[s["key"]]:
                (lim if "limit" in s["key"].lower() else mism).append(s["key"][:120])
        p = perf(S, A)
        ax = summ.get("axr_stats") or {}
        short = {k: ax.get(k) for k in ("stores", "hits", "waits", "wait_hits", "superset_hits", "evictions",
                                        "fallbacks") if k in ax}
        rel = lambda k: 100 * (p[k] - p0[k]) / p0[k]  # noqa: E731
        print(f"{Path(d).name:<44}{p['db_total_s']:>9.1f}{rel('db_total_s'):>+7.1f}%{p['attempt_e2e_median_s']:>9.1f}"
              f"{rel('attempt_e2e_median_s'):>+7.1f}%{p['task_makespan_median_s']:>9.1f}"
              f"{rel('task_makespan_median_s'):>+7.1f}%{p['errors']:>5}{len(mism):>6}{len(lim):>5}  {short}")
        for m in mism[:3]:
            print("   mismatch:", m)


if __name__ == "__main__":
    main()
