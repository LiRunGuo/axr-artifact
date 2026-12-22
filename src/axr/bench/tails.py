#!/usr/bin/env python3
"""Tail latency (review r1, minor issue 1): per-statement latency of a configuration against C0 of the same repeat
block, for statements that AXR did not touch (no reuse, no store, no wait) and for statements that stored a result
without reusing one; and the distribution of waits for in-flight results.

  tails.py --prefix E9 --wls DS4b,H4o,N4 --cfgs C6,C1i  -> results/<prefix>_tails.json
"""
import argparse
import glob
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def q(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(p * len(v)))] if v else None


def load(prefix, wl, cfg):
    runs = {}
    for d in sorted(glob.glob(str(ROOT / f"runs/axr_bench/{prefix}_{wl}_{cfg}_r*_*/"))):
        r = int(re.search(r"_r(\d+)_", Path(d).name)[1])
        seen, S = Counter(), {}
        for l in open(Path(d) / "statements.jsonl"):
            s = json.loads(l)
            k = (s["task"], s["attempt"], s["key"])
            S[k + (seen[k],)] = s
            seen[k] += 1
        runs[r] = S  # latest directory per repeat wins
    return runs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--wls", required=True)
    ap.add_argument("--cfgs", default="C6")
    ap.add_argument("--min_s", type=float, default=0.1, help="only statements taking at least this long under C0")
    a = ap.parse_args()
    out = {}
    for wl in a.wls.split(","):
        c0 = load(a.prefix, wl, "C0")
        for cfg in a.cfgs.split(","):
            groups, waits = defaultdict(list), []
            for r, S in load(a.prefix, wl, cfg).items():
                for k, s in S.items():
                    b = c0.get(r, {}).get(k)
                    ax = s["axr"] or {}
                    if ax.get("waits", 0):
                        waits.append(ax.get("wait_ms", 0) / 1000)
                    if b is None or b["error"] or s["error"] or b["db_s"] < a.min_s:
                        continue
                    if ax.get("planned_reuse", 0) or ax.get("waits", 0):
                        g = "reuse_or_wait"
                    elif ax.get("planned_store", 0) or ax.get("published", 0):
                        g = "store_only"
                    else:
                        g = "untouched"
                    groups[g].append(s["db_s"] / b["db_s"])
            out[f"{wl}/{cfg}"] = {
                "ratio_vs_C0": {g: {"n": len(v), "p50": q(v, .5), "p90": q(v, .9), "p99": q(v, .99), "max": max(v)}
                                for g, v in groups.items()},
                "waits": {"n": len(waits), "total_s": sum(waits), "p50_s": q(waits, .5), "p99_s": q(waits, .99),
                          "max_s": max(waits) if waits else None,
                          "at_limit": sum(w >= 300 for w in waits)}}  # axr.wait_timeout_ms = 300 s (review r3)
            print(wl, cfg, json.dumps(out[f"{wl}/{cfg}"], default=lambda x: round(x, 3))[:600])
    json.dump(out, open(ROOT / f"results/{a.prefix}_tails.json", "w"), indent=1)


if __name__ == "__main__":
    main()
