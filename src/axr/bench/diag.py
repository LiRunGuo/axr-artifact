#!/usr/bin/env python3
"""Break down a correctness/timing replay (src/axr/test/correctness.py output with per-statement axr_last()):
where AXR saved time (reuse), where it cost time (materialization), and how much was missed because only the
projection differed (proj_miss)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def main():
    f = Path(sys.argv[1]) if len(sys.argv) > 1 else sorted((ROOT / "runs/axr_tests").glob("correctness_*.json"))[-1]
    d = json.load(open(f))
    per = [p for p in d["per_statement"] if "axr" in p]
    tot_off = sum(p["t_off_ref"] for p in per)
    tot_on = sum(p["t_on"] for p in per)
    groups = {"reuse": [], "store_only": [], "reuse_and_store": [], "none": []}
    for p in per:
        a = p["axr"]
        r, s_ = a["planned_reuse"] > 0, a["planned_store"] > 0
        if r and s_:
            groups["reuse_and_store"].append(p)
        elif r:
            groups["reuse"].append(p)
        elif s_:
            groups["store_only"].append(p)
        else:
            groups["none"].append(p)
    print(f"{f.name}: mode={d['mode']} min_cost={d['min_cost']} statements={len(per)} "
          f"off={tot_off:.1f}s on={tot_on:.1f}s delta={100 * (tot_on - tot_off) / tot_off:+.1f}%")
    print(f"{'group':<17}{'n':>5}{'t_off':>9}{'t_on':>9}{'delta':>9}{'MB written':>12}{'store_s':>9}{'superset':>9}")
    for g, ps in groups.items():
        if not ps:
            continue
        off = sum(p["t_off_ref"] for p in ps)
        on = sum(p["t_on"] for p in ps)
        mb = sum(p["axr"]["bytes_written"] for p in ps) / 2**20
        sm = sum(p["axr"]["store_ms"] for p in ps) / 1000
        sup = sum(p["axr"].get("planned_superset", 0) for p in ps)
        print(f"{g:<17}{len(ps):>5}{off:>9.1f}{on:>9.1f}{on - off:>+9.1f}{mb:>12.0f}{sm:>9.1f}{sup:>9}")
    print("axr_stats:", d["axr_stats"])


if __name__ == "__main__":
    main()
