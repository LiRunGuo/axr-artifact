#!/usr/bin/env python3
"""E9 numbers that analyze_E1.py does not compute (PLAN_E9.md), collected for paper/tools/make_numbers.py:
  workloads  - per recording: questions, attempts, SQL statements per attempt and accuracy per attempt (recording),
               DB share (median over attempts of db / (db + think), mean over the three C0 replays of the main runs);
  sf100      - Part D (E9sfL): C0 DB seconds per run, DB share of the median attempt (db / end-to-end, also for SF10
               N4 of Part A), statement errors and timeouts per run, GB written per run;
  pw         - Part B: C0 DB seconds per run with 16 parallel workers and in Part A;
  exact      - Part E sequential replays: statements compared, true mismatches, exact-only differences;
  readback   - Amendment 1: cold O_DIRECT read of 5 GB (GB/s) and AXR read-back (ms per MB, range over sizes);
  randq      - Amendment 2: random-query differential test.

  python3 src/axr/bench/e9_extras.py  -> results/E9_extras.json
"""
import glob
import json
import re
import statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
B = ROOT / "runs/axr_bench"
MAIN = {"N4": "E9", "N16": "E9", "DS4": "E9L", "DS4b": "E9L", "H4o": "E9L", "DS4bR2": "E9r", "DS4bPro": "E9r",
        "H4oR2": "E9rL", "H4oPro": "E9rL",
        "DS4c": "E12", "DS4cR2": "E12", "DS4cPro": "E12"}  # PLAN_E12.md (final build)
REC = {"N4": "agentdb_tpch/SF10_N4", "N16": "agentdb_tpch/SF10_N16", "H4o": "agentdb_obf/SF10_N4",
       "H4oR2": "agentdb_obf/SF10_N4_r2", "H4oPro": "agentdb_obf/SF10_N4_pro", "DS4": "agentdb_tpcds/SF10_N4",
       "DS4b": "agentdb_tpcds/SF10_N4b", "DS4bR2": "agentdb_tpcds/SF10_N4b_r2", "DS4bPro": "agentdb_tpcds/SF10_N4b_pro",
       "DS4c": "agentdb_tpcds/SF10_N4c", "DS4cR2": "agentdb_tpcds/SF10_N4c_r2", "DS4cPro": "agentdb_tpcds/SF10_N4c_pro"}


def runs(prefix, wl, cfg):
    return sorted(glob.glob(str(B / f"{prefix}_{wl}_{cfg}_r[0-9]_*/")))


def run_stats(d):
    S = [json.loads(line) for line in open(Path(d) / "statements.jsonl")]
    A = [json.loads(line) for line in open(Path(d) / "attempts.jsonl")]
    db = defaultdict(float)
    for s in S:
        db[(s["task"], s["attempt"])] += s["db_s"]
    err = [s for s in S if s["error"]]
    return {"db_s": sum(s["db_s"] for s in S),
            "share_e2e_median": st.median(db[(a["task"], a["attempt"])] / a["e2e_s"] for a in A if a["e2e_s"] > 0),
            "errors": len(err),
            "timeouts": sum(any(w in str(s["error"]).lower() for w in ("timeout", "cancel")) for s in err),
            "gb_written": sum((s["axr"] or {}).get("bytes_written", 0) for s in S) / 2**30}


def main():
    out = {"workloads": {}}
    for wl, rec in REC.items():
        d = sorted(glob.glob(str(ROOT / "runs" / rec / "2*/")))[-1]  # as replay.py
        A = [json.loads(line) for line in open(Path(d) / "attempts.jsonl")]
        shares = [json.load(open(Path(x) / "summary.json"))["db_share_median"] for x in runs(MAIN[wl], wl, "C0")]
        out["workloads"][wl] = {"recording": str(Path(d).relative_to(ROOT)), "questions": len({a["question_id"] for a in A}),
                                "attempts": len(A), "sql_per_attempt": st.mean(a["n_sql"] for a in A),
                                "accuracy_pct": 100 * st.mean(bool(a.get("correct")) for a in A),
                                "db_share_pct": 100 * st.mean(shares), "db_share_runs": len(shares)}
    out["sf100"] = {}
    for p, wl in (("E9sfL", "N4"), ("E9sf", "N4"), ("E9", "N4")):
        for c in ("C0", "C1i", "C6"):
            r = [run_stats(d) for d in runs(p, wl, c)]
            out["sf100"][f"{p}/{c}"] = {k: st.mean(x[k] for x in r) for k in r[0]} | {"runs": len(r)}
    out["pw"] = {wl: {"E9pw_C0_db_s": st.mean(run_stats(d)["db_s"] for d in runs("E9pw", wl, "C0")),
                      "E9_C0_db_s": st.mean(run_stats(d)["db_s"] for d in runs("E9", wl, "C0"))} for wl in ("N4",)}
    out["exact"] = {}
    for f in sorted(glob.glob(str(ROOT / "runs/axr_tests/e9diag_*_seq_C*.json"))):
        r = json.load(open(f))
        out["exact"][Path(f).stem] = {"statements": r["statements"], "exact": r["exact"],
                                      "mismatches": len(r["mismatches"]), "exact_only_diffs": len(r["exact_only_diffs"])}
    cold = [float(m[1]) for m in re.finditer(r"([\d.]+) GB/s", open(ROOT / "runs/axr_tests/e9_coldread.txt").read())]
    rb = json.load(open(sorted(glob.glob(str(B / "read_bench_2026101[0-9]_*.json")))[-1]))
    ms = [s["read_ms_per_mb"] for s in rb["sizes"]]
    out["readback"] = {"cold_gb_s": cold, "ms_per_mb_min": min(ms), "ms_per_mb_max": max(ms),
                       "max_mb": max(s["bytes_read"] for s in rb["sizes"]) / 2**20}
    # the E9 run (Amendment 2, hash-only build); the E11 rerun on the build that compares descriptions is later
    rq = json.load(open(ROOT / "runs/axr_tests/randq_20261010_103611.json"))
    out["randq"] = {"generated": rq["n"], **rq["stats"], "failures": len(rq["failures"])}
    json.dump(out, open(ROOT / "results/E9_extras.json", "w"), indent=1)
    for k, v in out["workloads"].items():
        print(k, {a: round(b, 1) if isinstance(b, float) else b for a, b in v.items() if a != "recording"})
    print(json.dumps({k: v for k, v in out.items() if k != "workloads"}, indent=0, default=lambda x: round(x, 2))[:2500])


if __name__ == "__main__":
    main()
