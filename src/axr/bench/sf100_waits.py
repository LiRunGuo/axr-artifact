#!/usr/bin/env python3
"""Waits that reached axr.wait_timeout_ms (300 s) in the scale-factor-100 runs (E9sfL, N4), post hoc (review r4 N1).
Per C1i and C6 run: the waits that ended without the result (waits > wait_hits) and lasted >= 299 s, their total
wait time, and that time in points of the paired C0 run's database time. Estimate: the reduction if these waiters
had computed at once (statement time minus the wait; ignores the contention this would add). For timeouts whose
builder can be identified by statement text (an identical statement of another attempt that started earlier and was
still running), when the builder finished relative to the timeout, against the waiter's own recomputation (statement
time minus the wait).

  sf100_waits.py  ->  results/E9sfL_waits.json
"""
import glob
import json
import re
import statistics as st
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LIMIT_S = 299.0


def main():
    runs = {}
    for d in sorted(glob.glob(str(ROOT / "runs/axr_bench/E9sfL_N4_C*_r[0-9]_*"))):
        m = re.match(r"E9sfL_N4_(C\w+)_r(\d)_", Path(d).name)
        runs.setdefault(m[1], {})[int(m[2])] = [json.loads(line) for line in open(Path(d) / "statements.jsonl")]
    c0 = {r: sum(s["db_s"] for s in S) for r, S in runs["C0"].items()}
    out = {"limit_s": 300, "C0_db_s": c0}
    for c in ("C1i", "C6"):
        per, late, sooner = {}, [], 0
        for r, S in sorted(runs[c].items()):
            lim = []
            for s in S:
                a = s["axr"] or {}
                if a.get("waits", 0) > a.get("wait_hits", 0) and a.get("wait_ms", 0) / 1000 >= LIMIT_S:
                    w = a["wait_ms"] / 1000
                    lim.append(w)
                    b = [x for x in S if x is not s and x["key"] == s["key"] and x["t_start"] < s["t_start"]
                         and x["t_start"] + x["db_s"] > s["t_start"]]
                    if b:
                        b = min(b, key=lambda x: x["t_start"])
                        lt = b["t_start"] + b["db_s"] - (s["t_start"] + w)
                        late.append(lt)
                        sooner += lt < s["db_s"] - w
            db = sum(s["db_s"] for s in S)
            per[r] = {"db_s": db, "timeouts": len(lim), "timeout_wait_s": sum(lim),
                      "timeout_pts_of_c0": 100 * sum(lim) / c0[r], "reduction_pct": 100 * (1 - db / c0[r])}
        mc0 = st.mean(c0.values())
        out[c] = {"runs": per, "timeouts": sum(p["timeouts"] for p in per.values()),
                  "pts_min": min(p["timeout_pts_of_c0"] for p in per.values()),
                  "pts_max": max(p["timeout_pts_of_c0"] for p in per.values()),
                  "reduction_pct": 100 * (1 - st.mean(p["db_s"] for p in per.values()) / mc0),
                  "reduction_if_no_timeout_wait_pct": 100 * (1 - st.mean(p["db_s"] - p["timeout_wait_s"]
                                                                          for p in per.values()) / mc0),
                  "builder_identified": len(late), "builder_late_s_min": min(late), "builder_late_s_max": max(late),
                  "builder_sooner_than_recompute": sooner}
    json.dump(out, open(ROOT / "results/E9sfL_waits.json", "w"), indent=1)
    for c in ("C1i", "C6"):
        print(c, {k: (round(v, 1) if isinstance(v, float) else v) for k, v in out[c].items() if k != "runs"})


if __name__ == "__main__":
    main()
