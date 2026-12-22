#!/usr/bin/env python3
"""Where does the reuse potential go? Compare, statement by statement, the C3 upper bound of AXR-rule reuse
(isolated times, pilot C3) with what a sequential AXR replay (test/correctness.py, with axr_last diagnostics)
actually saved, and attribute the missed bound to the planner's recorded reasons.

  gap.py [runs/axr_tests/correctness_<ts>.json]  ->  runs/axr_tests/gap_<ts>.json (copied to results/ when committed)
"""
import importlib.util
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pilot" / "agentdb_tpch"))
sys.path.insert(0, str(ROOT / "pilot" / "agentdb"))
from analyze import norm  # noqa: E402
from analyze_c3 import axr_like_saving_fraction, sub_saving_fraction  # noqa: E402

REASONS = ["unvisited", "unsupported", "colmiss", "density", "limit_parent", "exists", "mj_inner"]


def main():
    f = Path(sys.argv[1]) if len(sys.argv) > 1 else sorted((ROOT / "runs/axr_tests").glob("correctness_*.json"))[-1]
    d = json.load(open(f))
    spec = importlib.util.spec_from_file_location("corr", ROOT / "src/axr/test/correctness.py")
    corr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(corr)
    seq = corr.sequence(d["run"])
    per = d["per_statement"]
    assert len(seq) == len(per)
    M = {json.loads(l)["key"]: json.loads(l) for l in open(ROOT / "runs/agentdb_tpch/c3_measure.jsonl")}
    computed, seen = defaultdict(set), defaultdict(set)
    rows = []
    for (_, qid, _, sql), p in zip(seq, per):
        k = norm(sql)
        m = M.get(k)
        b = 0.0
        if m and isinstance(m.get("plan"), dict) and m.get("time_s") is not None:
            b = axr_like_saving_fraction(m["plan"], computed[qid]) * m["time_s"]
            computed[qid] |= sub_saving_fraction(m["plan"], computed[qid])[1]
        elif m and m.get("time_s") and k in seen[qid]:
            b = m["time_s"]
        seen[qid].add(k)
        a = p["axr"]
        rows.append({"q": qid, "sql": sql[:200], "bound_s": b, "realized_s": p["t_off_ref"] - p["t_on"],
                     "t_off_s": p["t_off_ref"], "reuse": a.get("planned_reuse", 0), "why": a.get("why", {})})
    out = {"file": f.name, "t_off_s": sum(r["t_off_s"] for r in rows), "bound_s": sum(r["bound_s"] for r in rows),
           "realized_s": sum(r["realized_s"] for r in rows)}
    # statements with potential (bound > 0.5 s) that AXR did not reuse at all: attribute their bound to the first
    # reason (in REASONS order) the planner recorded for them
    attr = defaultdict(lambda: {"n": 0, "bound_s": 0.0, "realized_s": 0.0})
    for r in rows:
        if r["bound_s"] <= 0.5:
            continue
        if r["reuse"] > 0:
            key = "reused"
        else:
            key = next((x for x in REASONS if r["why"].get(x, [0])[0] > 0), "none recorded")
        attr[key]["n"] += 1
        attr[key]["bound_s"] += r["bound_s"]
        attr[key]["realized_s"] += r["realized_s"]
    out["by_reason"] = dict(attr)
    # unsupported statements: which kind of construct (largest estimated cost among the unsupported subtrees)
    unsup = defaultdict(lambda: {"n": 0, "bound_s": 0.0})
    for r in rows:
        if r["bound_s"] > 0.5 and r["reuse"] == 0 and r["why"].get("unsupported", [0])[0] > 0:
            by = r["why"].get("unsupported_by", {})
            k = max(by, key=lambda x: by[x][1]) if by and any(v[0] for v in by.values()) else "unknown"
            unsup[k]["n"] += 1
            unsup[k]["bound_s"] += r["bound_s"]
    out["unsupported_by"] = dict(unsup)
    out["examples"] = {k: [r["sql"][:120] for r in rows if r["bound_s"] > 0.5 and r["reuse"] == 0 and
                           next((x for x in REASONS if r["why"].get(x, [0])[0] > 0), "none recorded") == k][:4]
                       for k in attr if k != "reused"}
    print(f"{f.name}: off {out['t_off_s']:.0f}s, bound {out['bound_s']:.0f}s, realized {out['realized_s']:.0f}s")
    for k, v in sorted(attr.items(), key=lambda kv: -kv[1]["bound_s"]):
        print(f"  {k:<14} n={v['n']:>3}  bound={v['bound_s']:6.1f}s  realized={v['realized_s']:6.1f}s")
    for k, v in sorted(unsup.items(), key=lambda kv: -kv[1]["bound_s"]):
        print(f"    unsupported/{k:<10} n={v['n']:>3}  bound={v['bound_s']:6.1f}s")
    for k, ex in out["examples"].items():
        print(" ", k, ex[:2])
    json.dump(out | {"rows": rows}, open(ROOT / f"runs/axr_tests/gap_{f.stem.split('_', 1)[1]}.json", "w"), indent=1)


if __name__ == "__main__":
    main()
