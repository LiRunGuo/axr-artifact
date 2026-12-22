#!/usr/bin/env python3
"""Estimate (review r1, W6): how much of AXR's reuse would its admission rule keep if subtrees were built k times
faster (as on a columnar engine; the agents' statements of >= 1 s ran a median of 18.7x faster on DuckDB, Sec. 2.3)
while reading a result back cost the same? An estimate from existing sequential event logs, not a measurement.

Publish-time rule of the cost policy (Sec. 3.5): keep a built result iff build_ms >= 2 * read_ms, with
read_ms = 1 ms per MB. For every built result (P and R events) and every reuse of it (H events), under speed-up k:
  kept_share   = share of results built with the rule at k=1 that still pass at k;
  saving_share = share of the reuses' net saving (build_ms - read_ms per hit, k=1 values) that comes from results
                 that still pass at k.
  python3 src/axr/bench/columnar_admission.py  -> results/columnar_admission.json
"""
import csv
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LOGS = {  # sequential event-log replays (runs/axr_tests)
    "N4": "events_v3_sf10_n4_cost.csv", "N16": "events_e5_n16.csv", "DS4": "events_e4_ds4.csv",
    "DS4b": "events_e5_ds4b.csv", "H4o": "events_e7_h4o.csv"}
KS = [1, 5, 18.7, 50]


def main():
    out = {}
    for wl, fn in LOGS.items():
        built, hits = {}, defaultdict(int)
        for r in csv.reader(open(ROOT / "runs/axr_tests" / fn)):
            if r[0] in "PR":
                built[r[2]] = (float(r[9]), int(r[8]) / 2**20)  # build_ms, MB
            elif r[0] == "H":
                hits[r[2]] += 1
        read = {k: mb * 1.0 for k, (_, mb) in built.items()}
        passes = {k: {key: b / k >= 2 * read[key] for key, (b, _) in built.items()} for k in KS}
        base = [key for key in built if passes[1][key]]
        sav = {key: hits[key] * max(0.0, built[key][0] - read[key]) for key in base}
        tot = sum(sav.values()) or 1.0
        out[wl] = {"log": fn, "built": len(built), "pass_k1": len(base),
                   **{f"k{k}": {"kept_share": sum(passes[k][key] for key in base) / max(1, len(base)),
                                "saving_share": sum(v for key, v in sav.items() if passes[k][key]) / tot} for k in KS}}
        print(wl, {k: (round(v["kept_share"], 2), round(v["saving_share"], 2)) for k, v in out[wl].items()
                   if k.startswith("k")}, "built", len(built), "pass", len(base))
    json.dump(out, open(ROOT / "results/columnar_admission.json", "w"), indent=1)


if __name__ == "__main__":
    main()
