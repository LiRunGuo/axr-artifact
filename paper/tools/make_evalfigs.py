#!/usr/bin/env python3
"""Data files of the two evaluation figures, computed from results/*_summary.json (no hand-entered values).

  figures/layers.dat         Fig. layers: reduction of DB time vs PG (%) of Stmt (C1), Stmt+Sh (C1i) and AXR (C6) on the
                             twelve workloads: the same result files and values as Table main.
  figures/shape_single.dat   Fig. shape (a): E14 Part B, one attempt per question; Part A (all attempts) for reference.
  figures/shape_{k,w}_*.dat  Fig. shape (b)-(e): E14 Parts C (attempts per question) and D (closed-loop connections).
  Columns *lo / *hi: distance from the mean to the paired minimum / maximum over the repeat blocks (error bars).

  python3 paper/tools/make_evalfigs.py
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIG = ROOT / "paper/figures"
MAIN = [  # paper name, result file, workload id: the runs that Table main reports
    ("TPCH-4", "E9", "N4"), ("TPCH-16", "E9", "N16"), ("Shop", "E9L", "H4o"), ("Shop-r2", "E9rL", "H4oR2"),
    ("Shop-pro", "E9rL", "H4oPro"), ("DS-A", "E9L", "DS4"), ("DS-B", "E9L", "DS4b"), ("DS-B-r2", "E9r", "DS4bR2"),
    ("DS-B-pro", "E9r", "DS4bPro"), ("DS-C", "E12", "DS4c"), ("DS-C-r2", "E12", "DS4cR2"), ("DS-C-pro", "E12", "DS4cPro")]


def load(name):
    return json.load(open(ROOT / f"results/{name}_summary.json"))


def main():
    rows = ["workload stmt sh axr"]
    for name, f, wl in MAIN:
        d = load(f)[wl]
        rows.append(f"{{{name}}} " + " ".join(f"{d[c]['reduction_pct']['db_s']:.2f}" for c in ("C1", "C1i", "C6")))
    (FIG / "layers.dat").write_text("\n".join(rows) + "\n")

    res = load("E14")["results"]

    def cells(key):
        r = res[key]["reduction_pct"]["db_s"]
        return f"{r['mean']:.2f} {r['mean'] - r['paired'][0]:.2f} {r['paired'][1] - r['mean']:.2f}"

    head = "sh shlo shhi axr axrlo axrhi"
    rows = [f"workload {head} allsh allaxr"]
    for name, wl in (("TPCH-4", "N4"), ("TPCH-16", "N16"), ("Shop", "H4o"), ("DS-B", "DS4b"), ("DS-C", "DS4c")):
        al = [res[f"E14A|{wl}|-|{c}"]["reduction_pct"]["db_s"]["mean"] for c in ("C1i", "C6")]
        rows.append(f"{{{name}}} {cells(f'E14B|{wl}|@k1|C1i')} {cells(f'E14B|{wl}|@k1|C6')} {al[0]:.2f} {al[1]:.2f}")
    (FIG / "shape_single.dat").write_text("\n".join(rows) + "\n")
    for out, part, wl, var, xs in (("k_tpch16", "E14C", "N16", "k", (1, 2, 4, 8, 16)), ("k_dsb", "E14C", "DS4b", "k", (1, 2, 4)),
                                   ("w_tpch4", "E14D", "N4", "cl", (1, 2, 4, 8)), ("w_dsb", "E14D", "DS4b", "cl", (1, 2, 4, 8))):
        rows = [f"x {head}"]
        rows += [f"{x} {cells(f'{part}|{wl}|@{var}{x}|C1i')} {cells(f'{part}|{wl}|@{var}{x}|C6')}" for x in xs]
        (FIG / f"shape_{out}.dat").write_text("\n".join(rows) + "\n")


if __name__ == "__main__":
    main()
