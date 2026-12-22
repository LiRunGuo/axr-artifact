#!/usr/bin/env python3
"""PLAN_E11.md T3: the build that compares stored descriptions on every hit, C0 and C6 on N4 and DS4b (14-server).
Per workload: C6's reduction of database time vs C0 (mean, paired min/max) next to E10's C6 on the same server; true
mismatches against the union of C0 digests (as analyze_E1.py); and, per C6 run, the description counters of
axr_stats (checks, mismatches, bytes, ms) with the time as a share of the run's database time and per check.

  e11_summary.py  ->  results/E11_summary.json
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

P = "E11"
EXPECTED = {"N4": 88, "DS4b": 120}


def main():
    runs = defaultdict(dict)
    excluded = []
    for d in sorted(glob.glob(str(ROOT / f"runs/axr_bench/{P}_*"))):
        m = re.match(rf"{P}_([A-Za-z0-9]+)_(C\d[a-z]?)_r(\d+)_", Path(d).name)
        if not (m and (Path(d) / "summary.json").exists()):
            continue
        n_att = sum(1 for line in open(Path(d) / "attempts.jsonl") if "failed" not in line)
        if not complete(d) or n_att != EXPECTED[m[1]]:
            excluded.append(Path(d).name)
            continue
        runs[(m[1], m[2])][int(m[3])] = d
    e10 = json.load(open(ROOT / "results/E10_summary.json"))
    out = {"excluded_runs": excluded}
    for wl in EXPECTED:
        if (wl, "C0") not in runs or (wl, "C6") not in runs:
            continue
        ref = defaultdict(set)
        for d in list(runs[(wl, "C0")].values()) + glob.glob(str(ROOT / f"runs/axr_bench/{P}warmup_{wl}_C0_*")):
            for s in load(d)[0]:
                if s["digest"]:
                    ref[s["key"]].add(s["digest"])
        data = {c: {r: load(d) for r, d in runs[(wl, c)].items()} for c in ("C0", "C6")}
        db = {c: {r: metrics(S, A)["db_s"] for r, (S, A, _) in reps.items()} for c, reps in data.items()}
        paired = [100 * (1 - db["C6"][r] / db["C0"][r]) for r in db["C6"] if r in db["C0"]]
        mism, lim = [], 0
        for S, _, _ in data["C6"].values():
            for s in S:
                if s["digest"] and s["key"] in ref and s["digest"] not in ref[s["key"]]:
                    if "limit" in s["key"].lower():
                        lim += 1
                    else:
                        mism.append(s["key"][:160])
        desc = {}
        for r, (_, _, summ) in data["C6"].items():
            a = summ.get("axr_stats") or {}
            desc[r] = {k: a.get(k) for k in ("hits", "desc_checks", "desc_mismatches", "desc_bytes", "desc_ms")}
            desc[r]["db_s"] = db["C6"][r]
            desc[r]["desc_share_pct"] = 100 * (a.get("desc_ms") or 0) / 1000 / db["C6"][r]
            desc[r]["ms_per_check"] = (a.get("desc_ms") or 0) / a["desc_checks"] if a.get("desc_checks") else None
        e10r = e10.get(wl, {}).get("C6", {}).get("reduction_pct", {})
        out[wl] = {
            "repeats": {c: sorted(db[c]) for c in db},
            "db_s_runs": {c: [db[c][r] for r in sorted(db[c])] for c in db},
            "E10_db_s_runs": {c: [x["db_s"] for x in e10.get(wl, {}).get(c, {}).get("repeats", {}).values()]
                              for c in ("C0", "C6")},
            "C0_db_s_mean": st.mean(db["C0"].values()), "C6_db_s_mean": st.mean(db["C6"].values()),
            "C6_reduction_pct": 100 * (1 - st.mean(db["C6"].values()) / st.mean(db["C0"].values())),
            "C6_reduction_paired": [min(paired), max(paired)],
            "E10_C6_reduction_pct": e10r.get("db_s"),
            "mismatches": mism, "limit_diffs_vs_union_C0": lim, "desc": desc,
            "desc_checks": sum(v["desc_checks"] or 0 for v in desc.values()),
            "desc_mismatches": sum(v["desc_mismatches"] or 0 for v in desc.values()),
            "desc_share_pct_max": max(v["desc_share_pct"] for v in desc.values()),
            "ms_per_check_max": max(v["ms_per_check"] or 0 for v in desc.values()),
            "bytes_per_check_mean": (sum(v["desc_bytes"] or 0 for v in desc.values())
                                     / max(1, sum(v["desc_checks"] or 0 for v in desc.values()))),
        }
    # T1/T2 (15-server, assert build): the random-query test on this build and the description mismatches logged
    rq = ROOT / "runs/axr_tests/randq_20261015_013046.json"
    if rq.exists():
        rq = json.load(open(rq))
        out["tests"] = {"randq": {"generated": rq["n"], **rq["stats"], "failures": len(rq["failures"])}}
        log, tj = ROOT / "runs/logs/e11_tests_15.log", ROOT / "results/E11_tests.json"  # the artifact has the json only
        if log.exists():
            log = log.read_text()
            m1 = re.search(r"T1 unforced description mismatches: (\d+)", log)
            m2 = re.search(r"T2 forced: (\d+); unforced: (\d+)", log)
            tests = {"t1_unforced": int(m1[1]) if m1 else None, "t2_forced": int(m2[1]) if m2 else None,
                     "t2_unforced": int(m2[2]) if m2 else None, "done": "E11_TESTS_DONE" in log}
            json.dump(tests, open(tj, "w"), indent=1)
        else:
            tests = json.load(open(tj))
        out["tests"] |= tests
    json.dump(out, open(ROOT / "results/E11_summary.json", "w"), indent=1)
    for wl in EXPECTED:
        if wl in out:
            o = out[wl]
            print(wl, {k: (round(v, 4) if isinstance(v, float) else v) for k, v in o.items()
                       if k not in ("desc", "repeats", "mismatches")}, "mismatches", len(o["mismatches"]))
    print("excluded", excluded)
    print("tests", out.get("tests"))


if __name__ == "__main__":
    main()
