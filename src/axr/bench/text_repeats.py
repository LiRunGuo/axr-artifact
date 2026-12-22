#!/usr/bin/env python3
"""Review r2 (R4, offline, from existing replays): how much of the statement cache's saving would a cache outside the
database obtain, one that recognizes only statements whose normalized text (sqlglot, as replay.py's `key`) equals that
of an earlier statement of the same run and coalesces concurrent ones?

For every main run (PLAN_E9.md Amendment 3) of C1 and C1i and every statement that reused a result or waited for one,
the saving is the statement's DB time in the C0 run of the same block minus its DB time in this run. A statement is a
textual repeat if a statement with the same key started earlier in the run (any question, any attempt). Reported per
workload (mean over blocks, % of C0 DB time): the saving of reusing statements that are textual repeats and of those
that are not, and the C0 DB time of all textual repeats (what a perfect textual cache could at most save).

  python3 src/axr/bench/text_repeats.py  -> results/E9_text_repeats.json
"""
import glob
import json
import re
import statistics as st
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MAIN = {"N4": "E9", "N16": "E9", "DS4": "E9L", "DS4b": "E9L", "H4o": "E9L", "DS4bR2": "E9r", "DS4bPro": "E9r",
        "H4oR2": "E9rL", "H4oPro": "E9rL",
        "DS4c": "E12", "DS4cR2": "E12", "DS4cPro": "E12"}  # PLAN_E12.md (final build)


def load(d):
    S = [json.loads(line) for line in open(Path(d) / "statements.jsonl")]
    by_id, seen = {}, Counter()
    for s in sorted(S, key=lambda s: (str(s["task"]), str(s["attempt"]), s["t_start"])):
        k = (str(s["task"]), str(s["attempt"]), s["key"])
        by_id[k + (seen[k],)] = s
        seen[k] += 1
    return by_id


def runs(p, wl, cfg):
    return {int(re.search(r"_r(\d+)_", Path(d).name)[1]): load(d)
            for d in sorted(glob.glob(str(ROOT / f"runs/axr_bench/{p}_{wl}_{cfg}_r[0-9]_*/")))}


def main():
    out = {}
    for wl, p in MAIN.items():
        c0 = runs(p, wl, "C0")
        res = {}
        for cfg in ("C1", "C1i"):
            per = []
            for r, S in runs(p, wl, cfg).items():
                base = c0[r]
                tot = sum(s["db_s"] for s in base.values())
                first = {}
                for s in S.values():
                    first[s["key"]] = min(first.get(s["key"], s["t_start"]), s["t_start"])
                text = {i: s["t_start"] > first[s["key"]] for i, s in S.items()}
                sav = Counter()
                for i, s in S.items():
                    a = s["axr"] or {}
                    if i in base and (a.get("planned_reuse", 0) > 0 or a.get("waits", 0) > 0):
                        sav["text" if text[i] else "nontext"] += base[i]["db_s"] - s["db_s"]
                bound = sum(base[i]["db_s"] for i in S if text[i] and i in base)
                per.append({"text_pct": 100 * sav["text"] / tot, "nontext_pct": 100 * sav["nontext"] / tot,
                            "text_bound_pct": 100 * bound / tot})
            res[cfg] = {k: st.mean(x[k] for x in per) for k in per[0]} | {"blocks": len(per)}
        out[wl] = res
        c = res["C1i"]
        share = 100 * c["text_pct"] / (c["text_pct"] + c["nontext_pct"]) if c["text_pct"] + c["nontext_pct"] else 0
        print(f"{wl:8s} C1i saving from textual repeats {c['text_pct']:5.1f}%, from other reuses {c['nontext_pct']:5.1f}%"
              f" (textual share {share:4.0f}%); C0 time of textual repeats {c['text_bound_pct']:5.1f}%")
    json.dump(out, open(ROOT / "results/E9_text_repeats.json", "w"), indent=1)


if __name__ == "__main__":
    main()
