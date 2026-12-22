"""E10, N4 (post hoc): which statements make C3 (column subsets) slower than C2.

Per statement (task, attempt, index), mean database time over the three runs of C2 and of C3, the difference, and
AXR's per-statement plan decisions (planned reuse, column-subset reuse, and "exists": an entry that is still being
built and, without in-flight sharing, cannot be used). Writes results/E10_N4_C3_diag.json.
"""
import glob
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def runs(cfg):
    return sorted(glob.glob(str(ROOT / f"runs/axr_bench/E10_N4_{cfg}_r[0-9]_*/")))


def per_statement(cfg):
    out = defaultdict(list)
    for d in runs(cfg):
        for line in open(Path(d) / "statements.jsonl"):
            s = json.loads(line)
            a = s["axr"]
            out[(s["task"], s["attempt"], s["i"])].append({
                "db_s": s["db_s"], "t_start": s["t_start"], "reuse": a["planned_reuse"],
                "superset": a["planned_superset"], "exists": a["why"]["exists"][0], "key": s["key"]})
    return out


def main():
    c0 = sum(json.load(open(Path(d) / "summary.json"))["db_total_s"] for d in runs("C0")) / len(runs("C0"))
    a, b = per_statement("C2"), per_statement("C3")
    rows = []
    for k in a:
        if len(a[k]) == 3 and len(b.get(k, [])) == 3:
            m2 = sum(x["db_s"] for x in a[k]) / 3
            m3 = sum(x["db_s"] for x in b[k]) / 3
            rows.append({"stmt": list(k), "c2_db_s": m2, "c3_db_s": m3, "diff_s": m3 - m2,
                         "c2": [{f: x[f] for f in ("db_s", "t_start", "reuse", "superset", "exists")} for x in a[k]],
                         "c3": [{f: x[f] for f in ("db_s", "t_start", "reuse", "superset", "exists")} for x in b[k]],
                         "key": a[k][0]["key"][:300]})
    rows.sort(key=lambda r: -r["diff_s"])
    total = sum(r["diff_s"] for r in rows)
    out = {"c0_db_s_mean": c0, "c3_minus_c2_db_s": total, "c3_minus_c2_points": 100 * total / c0,
           "top": rows[:10], "bottom": rows[-5:],
           "without_top_points": 100 * (total - rows[0]["diff_s"]) / c0}
    json.dump(out, open(ROOT / "results/E10_N4_C3_diag.json", "w"), indent=1)
    print(f"C3 - C2: {total:.1f} s per run = {out['c3_minus_c2_points']:.1f} points of C0 ({c0:.0f} s); "
          f"largest {rows[0]['stmt']}: {rows[0]['diff_s']:+.1f} s; without it {out['without_top_points']:+.1f} points")
    for side in ("c2", "c3"):
        print(side, [(x["reuse"], x["exists"], round(x["t_start"]), round(x["db_s"], 1)) for x in rows[0][side]])


if __name__ == "__main__":
    main()
