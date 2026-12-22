#!/usr/bin/env python3
"""Count the statement executions whose results were checked against PostgreSQL without AXR.
Concurrent: every statement with a result digest in an AXR-on run of the replay experiments (runs/axr_bench/E*),
compared by analyze_E1.py with the union of the C0 digests. Sequential: the correctness replays
(runs/axr_tests/correctness_*.json and E9 Part E's e9diag_*_seq_*.json, each statement compared with AXR off). Writes results/correctness_totals.json.

  python3 src/axr/bench/count_checked.py
"""
import glob
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def main():
    per = {}
    for d in sorted(glob.glob(str(ROOT / "runs/axr_bench/E*_*"))):
        p = Path(d)
        if not p.is_dir() or not (p / "statements.jsonl").exists() or not (p / "summary.json").exists():
            continue
        # E9 parts and low-load re-runs (PLAN_E9.md); Part E's concurrent runs (E9diag) are not digest-compared
        m = re.match(r"(E\d+(?:v2|L|r|rL|pw|pwL|sf|sfL)?)(?:warmup)?_", p.name)
        if not m:
            continue
        cfg = json.load(open(p / "config.json")) if (p / "config.json").exists() else {}
        mode = cfg.get("mode") or ("off" if "_C0_" in p.name else "?")
        n = nd = 0
        for line in open(p / "statements.jsonl"):
            s = json.loads(line)
            n += 1
            nd += bool(s.get("digest"))
        a = per.setdefault(f"{m[1]}/{'off' if mode == 'off' else 'axr'}", {"runs": 0, "stmts": 0, "digested": 0})
        a["runs"] += 1
        a["stmts"] += n
        a["digested"] += nd
    seq_files = sorted(glob.glob(str(ROOT / "runs/axr_tests/correctness_*.json")) +
                       glob.glob(str(ROOT / "runs/axr_tests/e9diag_*_seq_*.json")))  # E9 Part E, exact comparison
    seq = sum(json.load(open(f)).get("statements", 0) for f in seq_files)
    conc = sum(v["digested"] for k, v in per.items() if k.endswith("/axr"))
    out = {"per_experiment": per, "concurrent_axr_on_checked": conc, "sequential_files": len(seq_files),
           "sequential_statements": seq, "total_checked": conc + seq}
    f = ROOT / "results/correctness_totals.json"
    f.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps({k: v for k, v in out.items() if k != "per_experiment"}))


if __name__ == "__main__":
    main()
