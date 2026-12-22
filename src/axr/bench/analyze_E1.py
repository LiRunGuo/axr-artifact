#!/usr/bin/env python3
"""Evaluate E1 (PLAN_E1.md) from runs/axr_bench/E1_<wl>_<cfg>_r<k>_*: per-config means over repeats, reductions vs
C0 (ratio of means, and paired per repeat block), correctness against the union of C0 digests, and H1-H6.

  analyze_E1.py [--prefix E1v2]  ->  results/<prefix>_summary.json, results/<prefix>_table.md
Runs with a failed or missing attempt are excluded (and listed): their workload differs from the others.
"""
import argparse
import glob
import json
import re
import statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CFGS = ["C0", "C1", "C1i", "C2", "C3", "C4", "C5", "C6", "C7"]


def load(d):
    S = [json.loads(l) for l in open(Path(d) / "statements.jsonl")]
    A = [json.loads(l) for l in open(Path(d) / "attempts.jsonl")]
    summ = json.load(open(Path(d) / "summary.json"))
    return S, A, summ


def metrics(S, A):
    by_task = defaultdict(list)
    for r in A:
        by_task[r["task"]].append(r["e2e_s"])
    ax = [s["axr"] or {} for s in S]
    return {"db_s": sum(s["db_s"] for s in S),
            "e2e_med_s": st.median(r["e2e_s"] for r in A),
            "makespan_med_s": st.median(max(v) for v in by_task.values()),
            "e2e_mean_s": st.mean(r["e2e_s"] for r in A),  # means: additive, comparable with DB time (E9)
            "makespan_mean_s": st.mean(max(v) for v in by_task.values()),
            "errors": sum(1 for s in S if s["error"]),
            "gb_written": sum(a.get("bytes_written", 0) for a in ax) / 2**30,
            "waits": sum(a.get("waits", 0) for a in ax), "wait_s": sum(a.get("wait_ms", 0) for a in ax) / 1000}


def complete(d):
    summ = json.load(open(Path(d) / "summary.json"))
    return summ.get("attempts_failed", 0) == 0 and summ["attempts"] == summ.get("attempts_expected", summ["attempts"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prefix", default="E1")
    a = ap.parse_args()
    P = a.prefix
    expected = {"N4": 88, "N16": 128, "DS4": 120, "DS4b": 120, "H4o": 88,
                "H4oR2": 88, "H4oPro": 88, "DS4bR2": 120, "DS4bPro": 120,
                "DS4c": 120, "DS4cR2": 120, "DS4cPro": 120}  # PLAN_E12.md
    runs, excluded = defaultdict(dict), []  # (wl, cfg) -> rep -> dir
    for d in sorted(glob.glob(str(ROOT / f"runs/axr_bench/{P}_*"))):
        m = re.match(rf"{P}_([A-Z]+\d+[a-z]?(?:R2|Pro)?)_(C\d[a-z]?)_r(\d+)_", Path(d).name)
        if not (m and (Path(d) / "summary.json").exists()):
            continue
        n_att = sum(1 for l in open(Path(d) / "attempts.jsonl") if "failed" not in l)
        if not complete(d) or n_att != expected[m[1]]:
            excluded.append(f"{Path(d).name}: {n_att}/{expected[m[1]]} attempts")
            continue
        runs[(m[1], m[2])][int(m[3])] = d  # latest dir per repeat wins
    out, table = {}, []
    for wl in sorted({k[0] for k in runs}):
        data = {c: {r: load(d) for r, d in runs[(wl, c)].items()} for c in CFGS if (wl, c) in runs}
        ref = defaultdict(set)  # union of C0 digests (all repeats + warm-up)
        c0_dirs = list(runs[(wl, "C0")].values()) + glob.glob(str(ROOT / f"runs/axr_bench/{P}warmup_{wl}_C0_*"))
        for d in c0_dirs:
            for s in load(d)[0]:
                if s["digest"]:
                    ref[s["key"]].add(s["digest"])
        res = {}
        for c, reps in data.items():
            per = {r: metrics(S, A) | {"axr_stats": summ.get("axr_stats")} for r, (S, A, summ) in reps.items()}
            mism, lim, expl = [], 0, 0
            for S, _, _ in reps.values():
                for s in S:
                    if s["digest"] and s["key"] in ref and s["digest"] not in ref[s["key"]]:
                        if s["key"].lstrip().lower().startswith("explain"):
                            expl += 1  # plan description shows AXR's nodes by design (H4o PLAN.md Amendment 1)
                        elif "limit" in s["key"].lower():
                            lim += 1
                        else:
                            mism.append(s["key"][:160])
            mean = {k: st.mean(p[k] for p in per.values()) for k in ("db_s", "e2e_med_s", "makespan_med_s", "e2e_mean_s",
                                                                    "makespan_mean_s", "gb_written", "waits", "wait_s")}
            res[c] = {"repeats": per, "mean": mean, "mismatches": mism, "limit_diffs_vs_union_C0": lim,
                      "explain_plan_diffs": expl}
        c0 = res["C0"]
        for c in res:
            red = {}
            for k in ("db_s", "e2e_med_s", "makespan_med_s", "e2e_mean_s", "makespan_mean_s"):
                red[k] = 100 * (1 - res[c]["mean"][k] / c0["mean"][k])
                paired = [100 * (1 - res[c]["repeats"][r][k] / c0["repeats"][r][k])
                          for r in res[c]["repeats"] if r in c0["repeats"]]
                red[k + "_paired_min"], red[k + "_paired_max"] = min(paired), max(paired)
            res[c]["reduction_pct"] = red
        # H5: per-statement latency ratio C5/C0 for statements without AXR involvement in C5 (paired by repeat)
        ratios = []
        full = "C6" if P.startswith("E10") else {"E2": "C6", "E3": "C6", "E4": "C7", "E5": "C6", "E6": "C6", "E7": "C6",
                                                  "E8": "C6", "E9": "C6"}.get(P[:2], "C5")
        for r, (S5, _, _) in data.get(full, {}).items():
            if r not in data["C0"]:
                continue
            base = {(s["task"], s["attempt"], s["i"]): s["db_s"] for s in data["C0"][r][0]}
            for s in S5:
                a = s["axr"] or {}
                if (a.get("planned_reuse", 0) == 0 and a.get("planned_store", 0) == 0 and a.get("waits", 0) == 0
                        and not s["error"]):
                    b = base.get((s["task"], s["attempt"], s["i"]))
                    if b and b > 0:
                        ratios.append(s["db_s"] / b)
        res["H5_untouched_median_ratio"] = st.median(ratios) if ratios else None
        res["H5_untouched_n"] = len(ratios)
        out[wl] = res
        for c in CFGS:
            if c not in res:
                continue
            m, rd = res[c]["mean"], res[c]["reduction_pct"]
            table.append(f"| {wl} | {c} | {m['db_s']:.0f} | {rd['db_s']:+.1f} [{rd['db_s_paired_min']:+.1f}, "
                         f"{rd['db_s_paired_max']:+.1f}] | {m['e2e_med_s']:.1f} | {rd['e2e_med_s']:+.1f} | "
                         f"{m['makespan_med_s']:.1f} | {rd['makespan_med_s']:+.1f} [{rd['makespan_med_s_paired_min']:+.1f}, "
                         f"{rd['makespan_med_s_paired_max']:+.1f}] | {m['gb_written']:.1f} | {m['waits']:.1f} | "
                         f"{len(res[c]['mismatches'])} | {res[c]['limit_diffs_vs_union_C0']} |")
    # hypotheses
    out["excluded_runs"] = excluded
    R = lambda wl, c, k="db_s": out[wl][c]["reduction_pct"][k]  # noqa: E731
    wls = [w for w in out if w in expected]
    mism_any = sum(len(out[wl][c]["mismatches"]) for wl in wls for c in out[wl] if c in CFGS)
    def paired(wl, a, b):  # per-block difference of reductions vs the same block's C0, in points
        rep = lambda c: out[wl][c]["repeats"]  # noqa: E731
        return [100 * (rep(b)[r]["db_s"] - rep(a)[r]["db_s"]) / rep("C0")[r]["db_s"]
                for r in sorted(rep(a)) if r in rep(b) and r in rep("C0")]

    # load before each run (largest of the 1/5/15-min averages); runs starting at >= 40 are flagged (H4o PLAN Am. 2)
    rl = ROOT / f"runs/axr_bench/{P}_runs.jsonl"
    lavg = {r["tag"]: max(r["loadavg_before"]) for r in map(json.loads, open(rl))} if rl.exists() else {}
    out["load_before"] = {"median": st.median(lavg.values()) if lavg else None,
                          "range": [min(lavg.values()), max(lavg.values())] if lavg else None,
                          "flagged_ge_40": sorted(t for t, v in lavg.items() if v >= 40 and "warmup" not in t)}
    if P.startswith("E4"):  # src/axr/bench/PLAN_E4.md
        H = {
            "E4-H1": {"value": R("DS4b", "C7") - R("DS4b", "C6"), "pass": R("DS4b", "C7") - R("DS4b", "C6") >= 3},
            "E4-H2": {"value": R("N4", "C7") - R("N4", "C6"), "pass": R("N4", "C7") - R("N4", "C6") >= -2},
            "E4-H3": {"value": R("DS4", "C7"), "pass": R("DS4", "C7") >= 20},
            "E4-H4": {"value": R("DS4b", "C7"), "pass": R("DS4b", "C7") >= 15},
            "mismatches_all": mism_any,
        }
    elif P.startswith("E6") or P.startswith("E7"):  # PLAN_E6.md (C1i); pilot/agentdb_obf/PLAN.md (E7, H4o)
        e5 = json.load(open(ROOT / "results/E5_summary.json")) if P.startswith("E6") else {}
        G1 = {}
        for wl in wls:
            pv = paired(wl, "C6", "C1i")
            d = R(wl, "C6") - R(wl, "C1i")
            G1[wl] = {"delta": d, "paired": pv, "subtree_claim_allowed": d >= 5 and all(v > 0 for v in pv)}
        if P.startswith("E7"):
            H = {
                "O2": {"value": R("H4o", "C6"), "mismatches_all_configs": mism_any,
                       "pass": R("H4o", "C6") >= 20 and mism_any == 0},
                "O3": G1["H4o"],
                "O4": {"C6_minus_C5": R("H4o", "C6") - R("H4o", "C5"), "C5_minus_C1": R("H4o", "C5") - R("H4o", "C1"),
                       "C1i_minus_C1": R("H4o", "C1i") - R("H4o", "C1"),
                       "C6_makespan": R("H4o", "C6", "makespan_med_s"), "C6_ete": R("H4o", "C6", "e2e_med_s"),
                       "untouched_ratio_C6": out["H4o"].get("H5_untouched_median_ratio")},
            }
        else:
          H = {
            "G1": G1,
            "G2": {wl: {"delta": R(wl, "C1i") - R(wl, "C1"), "paired": paired(wl, "C1i", "C1")} for wl in wls},
            "G3": {"mismatches_all_configs": mism_any, "pass": mism_any == 0},
            "G4": {wl: {c: {"E6": R(wl, c), "E5": e5[wl][c]["reduction_pct"]["db_s"],
                            "within_3": abs(R(wl, c) - e5[wl][c]["reduction_pct"]["db_s"]) <= 3} for c in ("C1", "C6")}
                   for wl in wls},
        }
    elif P.startswith("E8"):  # src/axr/bench/PLAN_E8.md: C1i on the held-out TPC-DS workload DS4b
        e4 = json.load(open(ROOT / "results/E4_summary.json"))["DS4b"]
        pv, d = paired("DS4b", "C6", "C1i"), R("DS4b", "C6") - R("DS4b", "C1i")
        H = {
            "I1": {"delta": d, "paired": pv, "subtree_claim_allowed": d >= 5 and all(v > 0 for v in pv)},
            "I2": {"delta": R("DS4b", "C1i") - R("DS4b", "C1"), "paired": paired("DS4b", "C1i", "C1")},
            "I3": {"mismatches_all_configs": mism_any, "pass": mism_any == 0},
            "I4": {c: {"E8": R("DS4b", c), "E4": e4[c]["reduction_pct"]["db_s"],
                       "within_5": abs(R("DS4b", c) - e4[c]["reduction_pct"]["db_s"]) <= 5} for c in ("C1", "C6")},
            "load_flagged_ge_40": out["load_before"]["flagged_ge_40"],
        }
    elif P.startswith("E9"):  # src/axr/bench/PLAN_E9.md (E9: Part A, E9r: Part C, E9pw: Part B, E9sf: Part D)
        def a1(wl):
            pv, d = paired(wl, "C6", "C1i"), R(wl, "C6") - R(wl, "C1i")
            return {"delta": d, "paired": pv, "holds": d >= 5 and all(v > 0 for v in pv)}
        H = {"A1": {wl: a1(wl) for wl in wls if "C1i" in out[wl] and "C6" in out[wl]},
             "A3": {"mismatches_all_configs": mism_any, "pass": mism_any == 0},
             "A4": {wl: {c: {k: R(wl, c, k) for k in ("db_s", "e2e_mean_s", "e2e_med_s", "makespan_med_s")}
                         for c in out[wl] if c in CFGS} for wl in wls},
             "C1i_minus_C1": {wl: R(wl, "C1i") - R(wl, "C1") for wl in wls if "C1" in out[wl] and "C1i" in out[wl]},
             "C6_minus_C5": {wl: R(wl, "C6") - R(wl, "C5") for wl in wls if "C5" in out[wl] and "C6" in out[wl]},
             "load_flagged_ge_40": out["load_before"]["flagged_ge_40"]}
        if P in ("E9", "E9L"):
            no_recall = [w for w in ("DS4", "DS4b", "H4o") if w in H["A1"]]
            H["A2"] = {"evaluated_on": no_recall, "holds_on": [w for w in no_recall if H["A1"][w]["holds"]],
                       "pause_and_ask": len(no_recall) == 3 and not any(H["A1"][w]["holds"] for w in no_recall)}
        if P in ("E9r", "E9rL"):  # C1: replication over recordings of a family (same machine)
            H["C1"] = {fam: {w: H["A1"][w] for w in (fam, fam + "R2", fam + "Pro") if w in H["A1"]}
                       for fam in ("H4o", "DS4b")}
    elif P.startswith("E10"):  # src/axr/bench/PLAN_E10.md: ablation ladder on the DS4b family and TPC-H (14-server)
        def step(wl, a, b):  # B1/B2: reduction(b) - reduction(a) in points of C0 DB time, paired per block
            pv, d = paired(wl, b, a), R(wl, b) - R(wl, a)
            same_sign = all(v > 0 for v in pv) or all(v < 0 for v in pv)
            return {"delta": d, "paired": pv, "measurable": len(pv) == 3 and same_sign and abs(d) >= 1}
        pairs = [("C1", "C2"), ("C2", "C3"), ("C3", "C4"), ("C4", "C5"), ("C5", "C6"), ("C1", "C1i"), ("C1i", "C6")]
        B1 = {wl: {f"{b}-{a}": step(wl, a, b) for a, b in pairs if a in out[wl] and b in out[wl]} for wl in wls}
        fam = [w for w in ("DS4b", "DS4bR2", "DS4bPro") if w in B1]
        B3 = {}
        for k in (f"{b}-{a}" for a, b in pairs[:5]):
            pos = [w for w in fam if k in B1[w] and B1[w][k]["measurable"] and B1[w][k]["delta"] > 0]
            B3[k] = {"positive_measurable_on": pos, "evaluated_on": fam,
                     "verdict": ("attributed" if {"DS4b", "DS4bR2"} <= set(fam) and pos == fam
                                 else "depends_on_recording" if pos else "not_attributed")}
        B4 = {w: B1[w]["C6-C1i"] | {"holds": B1[w]["C6-C1i"]["delta"] >= 5 and all(v > 0 for v in B1[w]["C6-C1i"]["paired"])}
              for w in fam if "C6-C1i" in B1[w]}
        H = {"B1": B1, "B3": B3,
             "B4": {"A1_on_family": B4, "pause_and_ask": any(not v["holds"] for w, v in B4.items() if w in ("DS4b", "DS4bR2"))},
             "B5": {"mismatches_all_configs": mism_any, "pass": mism_any == 0},
             "complete_workloads": [w for w in wls if all(len(out[w].get(c, {}).get("repeats", {})) == 3 for c in
                                                          ("C0", "C1", "C1i", "C2", "C3", "C4", "C5", "C6"))],
             "load_flagged_ge_40": out["load_before"]["flagged_ge_40"]}
    elif P.startswith("E12"):  # src/axr/bench/PLAN_E12.md: third held-out TPC-DS set; G1 = E9's A1, G2 over its recordings
        def g1(wl):
            pv, d = paired(wl, "C6", "C1i"), R(wl, "C6") - R(wl, "C1i")
            return {"delta": d, "paired": pv, "holds": d >= 5 and all(v > 0 for v in pv)}
        G1 = {wl: g1(wl) for wl in wls if "C1i" in out[wl] and "C6" in out[wl]}
        fam = ("DS4c", "DS4cR2", "DS4cPro")
        H = {"G1": G1,
             "G2": {"recordings": [w for w in fam if w in G1], "holds_on": [w for w in fam if w in G1 and G1[w]["holds"]],
                    "replicated": all(w in G1 and G1[w]["holds"] for w in fam)},
             "correctness": {"mismatches_all_configs": mism_any, "pass": mism_any == 0},
             "C1i_minus_C1": {wl: R(wl, "C1i") - R(wl, "C1") for wl in wls if "C1" in out[wl] and "C1i" in out[wl]},
             "load_flagged_ge_40": out["load_before"]["flagged_ge_40"]}
    elif P.startswith("E5"):  # src/axr/bench/PLAN_E5.md (Amendment 1): E2 ladder on the fixed build
        F4 = {
            "H2": R("N4", "C4") - R("N4", "C3") >= 5,
            "H3": any(R(wl, "C6") - R(wl, "C5") >= 5 for wl in wls),
            "H4": R("N4", "C6", "makespan_med_s") >= 15,
            "H5": out["N4"]["H5_untouched_median_ratio"] <= 1.05,
            "H6": R("N4", "C6") - R("N4", "C1") >= 20,
        }
        H = {
            "F1": {"value": R("N4", "C6"), "mismatches_all_configs": mism_any,
                   "pass": R("N4", "C6") >= 35 and mism_any == 0},
            "F2": {"value": R("N16", "C6"), "pass": R("N16", "C6") >= 35},  # Amendment 1 (C7 dropped)
            "F4": {"value": {"H2": R("N4", "C4") - R("N4", "C3"),
                             "H3": {wl: R(wl, "C6") - R(wl, "C5") for wl in wls},
                             "H4": R("N4", "C6", "makespan_med_s"), "H5": out["N4"]["H5_untouched_median_ratio"],
                             "H6": R("N4", "C6") - R("N4", "C1")},
                   "replicated": F4, "pass": all(F4.values())},
            "C6_makespan": {wl: R(wl, "C6", "makespan_med_s") for wl in wls},
        }
    elif P.startswith("E3"):  # pilot/agentdb_tpcds/PLAN.md (W2), workload DS4
        H = {
            "W-H1": {"value": R("DS4", "C6"), "mismatches": mism_any,
                     "pass": R("DS4", "C6") >= 25 and mism_any == 0},
            "W-H2": {"value": R("DS4", "C6") - R("DS4", "C1"), "pass": R("DS4", "C6") - R("DS4", "C1") >= 10},
            "W-H3": {"value": R("DS4", "C6") - R("DS4", "C4"), "pass": R("DS4", "C6") - R("DS4", "C4") >= 3},
            "makespan_C6": R("DS4", "C6", "makespan_med_s"),
            "untouched_ratio_C6": out["DS4"]["H5_untouched_median_ratio"],
        }
    elif P.startswith("E2"):
        H = {
            "H1": {"value": R("N4", "C6"), "mismatches_all_configs": mism_any,
                   "pass": R("N4", "C6") >= 35 and mism_any == 0,
                   "stop_or_report": mism_any > 0 or R("N4", "C6") < 25},
            "H2": {"value": R("N4", "C4") - R("N4", "C3"), "pass": R("N4", "C4") - R("N4", "C3") >= 5},
            "H3": {"value": {wl: R(wl, "C6") - R(wl, "C5") for wl in wls},
                   "pass": any(R(wl, "C6") - R(wl, "C5") >= 5 for wl in wls)},
            "H4": {"value": R("N4", "C6", "makespan_med_s"), "pass": R("N4", "C6", "makespan_med_s") >= 15},
            "H5": {"value": out["N4"]["H5_untouched_median_ratio"], "pass": out["N4"]["H5_untouched_median_ratio"] <= 1.05},
            "H6": {"value": R("N4", "C6") - R("N4", "C1"), "pass": R("N4", "C6") - R("N4", "C1") >= 20},
            "admission_C5_minus_C4": {wl: R(wl, "C5") - R(wl, "C4") for wl in wls},
        }
    else:
        H = None
    if H is None:
      H = {
        "H1": {"value": R("N4", "C5"), "mismatches_all_configs": mism_any,
               "pass": R("N4", "C5") >= 25 and mism_any == 0, "stop_rule_triggered": R("N4", "C5") < 15 or mism_any > 0},
        "H2": {"value": R("N4", "C5", "makespan_med_s"), "pass": R("N4", "C5", "makespan_med_s") >= 10},
        "H3": {"value": {wl: R(wl, "C5") - R(wl, "C4") for wl in wls},
               "pass": any(R(wl, "C5") - R(wl, "C4") >= 5 for wl in wls)},
        "H4": {"value": R("N4", "C5") - R("N4", "C1"), "pass": R("N4", "C5") - R("N4", "C1") >= 15},
        "H5": {"value": out["N4"]["H5_untouched_median_ratio"], "n": out["N4"]["H5_untouched_n"],
               "value_N16": out.get("N16", {}).get("H5_untouched_median_ratio"),
               "pass": out["N4"]["H5_untouched_median_ratio"] <= 1.05},
        "H6": {"value": R("N4", "C4") - R("N4", "C3"), "pass": R("N4", "C4") - R("N4", "C3") >= 3},
    }
    out["hypotheses"] = H
    (ROOT / "results").mkdir(exist_ok=True)
    json.dump(out, open(ROOT / f"results/{P}_summary.json", "w"), indent=1, default=str)
    hdr = ("| wl | cfg | DB s (mean) | ΔDB % [paired min, max] | attempt e2e med s | Δ % | task makespan med s | "
           "Δ % [paired min, max] | GB written | waits | mismatches | LIMIT diffs |\n|" + "---|" * 12)
    md = (f"# {P} results (mean of 3 repeats; Δ = reduction vs C0, positive = faster)\n\n" + hdr + "\n"
          + "\n".join(table) + "\n\nExcluded (incomplete) runs: " + (", ".join(excluded) or "none"))
    plan = {'E10': 'src/axr/bench/PLAN_E10.md', 'E1': 'src/axr/bench/PLAN_E1.md', 'E2': 'src/axr/bench/PLAN_E2.md', 'E3': 'pilot/agentdb_tpcds/PLAN.md', 'E4': 'src/axr/bench/PLAN_E4.md', 'E5': 'src/axr/bench/PLAN_E5.md', 'E6': 'src/axr/bench/PLAN_E6.md', 'E7': 'pilot/agentdb_obf/PLAN.md', 'E8': 'src/axr/bench/PLAN_E8.md', 'E9': 'src/axr/bench/PLAN_E9.md', 'E12': 'src/axr/bench/PLAN_E12.md'}[P[:3] if P[:3] in ("E10", "E12") else P[:2]]
    md += f"\n\n## Hypotheses ({plan})\n" + "\n".join(f"- {k}: {json.dumps(v)}" for k, v in H.items()) + "\n"
    open(ROOT / f"results/{P}_table.md", "w").write(md)
    print(md)


if __name__ == "__main__":
    main()
