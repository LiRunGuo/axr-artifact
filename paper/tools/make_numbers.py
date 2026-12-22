#!/usr/bin/env python3
"""Generate paper/numbers.tex: one LaTeX macro per reported number, computed from results/*_summary.json.
The paper text uses only these macros for experimental numbers, so every number is traceable to a result file.
Missing results (e.g. an experiment still running) produce a red \\todo marker instead of a number.

Macro names: \\r<EXP><WL><CFG><Metric>, e.g. \\rEfiveNfourCsixDb = DB-time reduction (%) of C6 vs C0 on N4 in E5.
  Metrics: Db, DbMin, DbMax (paired min/max over repeats), Ete (median attempt end-to-end), Mk (median task
  makespan), MkMin, MkMax, Gb (GB written per run, mean), Waits (in-flight waits per run, mean),
  WaitShare (% of reuses that waited for an in-flight result).
  \\r<EXP><WL>Gain<CFG_A><CFG_B>: Db(A) - Db(B) in points, e.g. \\rEfiveNfourGainCsixCone; ...Min/...Max: the
  paired per-block differences. EteMin/EteMax: paired range of the Ete reduction.
  \\rEsix<WL>GoneDelta, \\rEseven[b]HfouroGoneDelta: mean of E6-G1 / E7-O3 (= Gain C6 C1i), 2 decimals.
  \\rSeq<WL><CFG>: saving (%) of a sequential replay, 1 - time_on / time_off (E6 Part B, PLAN_E6.md).
  \\rChecked{Conc,Seq,SeqFiles,Total}: statement executions checked for correctness (results/correctness_totals.json,
  written by src/axr/bench/count_checked.py); \\rCheckedBuggyBuild: those on builds with the Q88 bug.

  python3 paper/tools/make_numbers.py          (all but E14; needs the raw runs of the artifact under runs/)
  python3 paper/tools/make_numbers.py --e14    (E14 only, second platform: paper/numbers_e14.tex)
"""
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXPS = {"E2": "Etwo", "E3": "Ethree", "E4": "Efour", "E5": "Efive", "E6": "Esix", "E7": "Eseven", "E7b": "Esevenb",
        "E9": "Enine", "E9r": "Eniner", "E9pw": "Eninepw", "E9sf": "Eninesf",  # E9: PLAN_E9.md parts A, C, B, D
        "E9L": "EnineL", "E9rL": "EninerL", "E9pwL": "EninepwL", "E9sfL": "EninesfL",  # Amendment 3: low-load re-runs
        "E10": "Eten", "E12": "Etwelve"}  # PLAN_E10.md: ablation on one server; PLAN_E12.md: third TPC-DS set
WLS = {"N4": "Nfour", "N16": "Nsixteen", "DS4": "DSfour", "DS4b": "DSfourb", "H4o": "Hfouro",
       "H4oR2": "HfouroRtwo", "H4oPro": "HfouroPro", "DS4bR2": "DSfourbRtwo", "DS4bPro": "DSfourbPro",
       "DS4c": "DSfourc", "DS4cR2": "DSfourcRtwo", "DS4cPro": "DSfourcPro"}
CFGS = {f"C{i}": "C" + w for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven"])}
CFGS["C1i"] = "Conei"
WANT = {  # experiment -> workloads x configs that the paper may cite
    "E2": (["N4", "N16"], ["C0", "C1", "C2", "C3", "C4", "C5", "C6"]),
    "E3": (["DS4"], ["C0", "C1", "C4", "C6"]),
    "E4": (["DS4", "DS4b", "N4"], ["C0", "C1", "C6", "C7"]),
    "E5": (["N4", "N16"], ["C0", "C1", "C2", "C3", "C4", "C5", "C6"]),
    "E6": (["N4", "N16"], ["C0", "C1", "C1i", "C6"]),
    "E7": (["H4o"], ["C0", "C1", "C1i", "C5", "C6"]),  # H4o under high external load (PLAN Amendment 2)
    "E7b": (["H4o"], ["C0", "C1", "C1i", "C5", "C6"]),  # H4o rerun under low load (cancelled before any run)
    "E9": (["DS4", "DS4b", "H4o", "N4", "N16"], ["C0", "C1", "C1i", "C5", "C6"]),  # quiet server, main results
    "E9r": (["H4o", "H4oR2", "H4oPro", "DS4b", "DS4bR2", "DS4bPro"], ["C0", "C1", "C1i", "C6"]),  # recordings
    "E9pw": (["N4", "DS4b"], ["C0", "C1i", "C6"]),  # 16 parallel workers
    "E9sf": (["N4"], ["C0", "C1i", "C6"]),  # SF100
    "E9L": (["DS4", "DS4b", "H4o", "N4", "N16"], ["C0", "C1", "C1i", "C5", "C6"]),
    "E9rL": (["H4o", "H4oR2", "H4oPro", "DS4b", "DS4bR2", "DS4bPro"], ["C0", "C1", "C1i", "C6"]),
    "E9pwL": (["N4", "DS4b"], ["C0", "C1i", "C6"]),
    "E9sfL": (["N4"], ["C0", "C1i", "C6"]),
    "E10": (["DS4b", "DS4bR2", "N4", "DS4bPro", "N16"], ["C0", "C1", "C1i", "C2", "C3", "C4", "C5", "C6"]),
    "E12": (["DS4c", "DS4cR2", "DS4cPro"], ["C0", "C1", "C1i", "C6"]),  # final build; DS4c 16-, the others 14-server
}
RECALL = {"N4": "recall_summary", "N16": "recall_summary", "DS4": "recall_tpcds_summary",
          "DS4b": "recall_tpcds_summary", "H4o": "recall_obf_summary", "H4oR2": "recall_e9_h4o",
          "H4oPro": "recall_e9_h4o", "DS4bR2": "recall_e9_ds4b", "DS4bPro": "recall_e9_ds4b",
          "DS4c": "recall_e12_ds4c", "DS4cR2": "recall_e12_ds4c", "DS4cPro": "recall_e12_ds4c"}
# E9 main results per workload (PLAN_E9.md Amendment 3: low-load re-run where the first run was flagged);
# \rMain<WL><CFG><Metric> and \rMain<WL>Gain<A><B>[Min|Max] alias the macros of that experiment
MAIN = {"N4": "E9", "N16": "E9", "DS4": "E9L", "DS4b": "E9L", "H4o": "E9L", "DS4bR2": "E9r", "DS4bPro": "E9r",
        "H4oR2": "E9rL", "H4oPro": "E9rL", "DS4c": "E12", "DS4cR2": "E12", "DS4cPro": "E12"}  # E12: PLAN_E12.md
METRICS = ("Db", "DbMin", "DbMax", "Ete", "EteMin", "EteMax", "EteMean", "MkMean", "Mk", "MkMin", "MkMax", "Gb",
           "Waits", "DbSec", "WaitShare")
NUMW = {0: "Zero", 1: "One", 2: "Two", 3: "Three", 4: "Four"}
# E6 Part B and the post-E5 check (PLAN_E6.md): sequential replays on the final build, each statement compared with
# AXR off; (workload, config) -> correctness file, with the settings it must have been run with
SEQ = {
    ("N4", "C1"): ("correctness_20261008_115213.json", "stmt", "full", "all"),
    ("N4", "C3"): ("correctness_20261008_120815.json", "subplan", "basic", "all"),
    ("N4", "C5"): ("correctness_20261008_122317.json", "subplan", "full", "cost"),
    ("N16", "C1"): ("correctness_20261008_124532.json", "stmt", "full", "all"),
    ("N16", "C3"): ("correctness_20261008_131017.json", "subplan", "basic", "all"),
    ("N16", "C5"): ("correctness_20261008_051001.json", "subplan", "full", "cost"),  # defaults: full, cost
    ("H4o", "C5"): ("correctness_20261008_140225.json", "subplan", "full", "cost"),  # E7 pre-check (C6 settings)
}
TODO = r"\todo{n/a}"


def fmt(x, nd=1):
    s = f"{x:.{nd}f}"
    if float(s) == 0:
        return s.lstrip("-")
    return "\\ensuremath{-}" + s[1:] if s.startswith("-") else s  # a minus sign, not a hyphen


def up(x, sig=1):
    """x rounded up to `sig` significant digits, for bounds stated as "at most" or "under"."""
    e = math.floor(math.log10(x)) - sig + 1
    return f"{math.ceil(x / 10 ** e - 1e-9) * 10 ** e:.{max(0, -e)}f}"


def num(n):
    return f"{n:,}".replace(",", "{,}")


def load(name):
    f = ROOT / "results" / name
    return json.load(open(f)) if f.exists() else {}


def e9_macros():
    """E9 (PLAN_E9.md): main-result aliases, ranges over the twelve recordings (E12 included), workload table, Parts B/D/E,
    read-back, random queries, tails, and the post-hoc per-question breakdown. Sources: results/E9*_summary.json,
    E9_extras.json (src/axr/bench/e9_extras.py), E9_per_question.json (per_question.py), E9_by_outcome.json
    (by_outcome.py), E9diag_attribution*.json (attribution.py), E9*_tails.json (tails.py)."""
    L = []

    def m(name, v):
        L.append(f"\\newcommand{{\\{name}}}{{{TODO if v is None else v}}}")

    for wl, exp in MAIN.items():  # aliases \rMain...
        have = WANT[exp][1]
        for c in ("C0", "C1", "C1i", "C5", "C6"):
            for k in METRICS:
                m(f"rMain{WLS[wl]}{CFGS[c]}{k}", f"\\r{EXPS[exp]}{WLS[wl]}{CFGS[c]}{k}" if c in have else None)
        for i, a in enumerate(have):
            for b in have[:i]:
                for s in ("", "Min", "Max"):
                    m(f"rMain{WLS[wl]}Gain{CFGS[a]}{CFGS[b]}{s}", f"\\r{EXPS[exp]}{WLS[wl]}Gain{CFGS[a]}{CFGS[b]}{s}")
    S = {wl: load(f"{exp}_summary.json").get(wl, {}) for wl, exp in MAIN.items()}
    red = {wl: {c: s[c]["reduction_pct"]["db_s"] for c in ("C1", "C1i", "C6") if c in s} for wl, s in S.items()}
    if all(len(v) == 3 for v in red.values()):  # ranges over the twelve recordings (PLAN_E12.md reporting)
        for k, f in (("Csix", lambda r: r["C6"]), ("Conei", lambda r: r["C1i"]), ("Cone", lambda r: r["C1"]),
                     ("GainCsixConei", lambda r: r["C6"] - r["C1i"])):
            v = [f(r) for r in red.values()]
            m(f"rRange{k}Min", fmt(min(v)))
            m(f"rRange{k}Max", fmt(max(v)))
            m(f"rRange{k}MinAbs", fmt(abs(min(v))))
        for k, key in (("CsixEteMean", "e2e_mean_s"), ("CsixMkMean", "makespan_mean_s")):
            v = [s["C6"]["reduction_pct"][key] for s in S.values()]
            m(f"rRange{k}Min", fmt(min(v)))
            m(f"rRange{k}Max", fmt(max(v)))
    lmax = []
    for wl, exp in MAIN.items():  # load before the runs the paper reports (largest of the 1/5/15-min averages)
        if exp == "E12":  # E10's gate before every block, nothing re-run: below
            continue
        f = ROOT / f"runs/axr_bench/{exp}_runs.jsonl"
        if f.exists():
            lmax += [max(r["loadavg_before"]) for r in map(json.loads, open(f))
                     if r["tag"].startswith(f"{exp}_{wl}_C")]
    m("rLoadMainMax", fmt(max(lmax), 0) if lmax else None)
    f = ROOT / "runs/axr_bench/E10_runs.jsonl"  # E10: load before the runs of the complete workloads
    done = load("E10_summary.json").get("hypotheses", {}).get("complete_workloads", [])
    lt = [max(r["loadavg_before"]) for r in map(json.loads, open(f))
          if any(r["tag"].startswith(f"E10_{wl}_C") for wl in done)] if f.exists() else []
    m("rLoadTenMax", fmt(max(lt)) if lt else None)
    lrep = list(lmax) + lt  # reported runs on the three servers: Table 3 (E9), Part B (16 workers), SF100, E10
    gate = list(lt)  # E10, E12, E13: E10's gate before every block, nothing re-run
    for exp, n in (("E12", "Twelve"), ("E13", "Thirteen")):
        f = ROOT / f"runs/axr_bench/{exp}_runs.jsonl"
        v = [max(r["loadavg_before"]) for r in map(json.loads, open(f)) if "warmup" not in r["tag"]] if f.exists() else []
        m(f"rLoad{n}Max", fmt(max(v), 0) if v else None)
        gate += v  # not in rLoadReportedMax: the text gives these separately
    m("rLoadGateGeforty", sum(x >= 40 for x in gate) if gate else None)
    m("rLoadGateMax", fmt(max(gate), 0) if gate else None)
    e1213 = gate[len(lt):]
    for exp, wls in (("E9pw", ["N4", "DS4b"]), ("E9sfL", ["N4"])):
        f = ROOT / f"runs/axr_bench/{exp}_runs.jsonl"
        if f.exists():
            lrep += [max(r["loadavg_before"]) for r in map(json.loads, open(f))
                     if any(r["tag"].startswith(f"{exp}_{wl}_C") for wl in wls)]
    m("rLoadReportedMax", fmt(max(lrep), 0) if lrep else None)
    m("rLoadAboveReported", sum(x > max(lrep) for x in e1213) if lrep and e1213 else None)  # E12/E13 runs above it
    # Amendment 3: the flagged first runs of the workloads that were run again, reported alongside
    first = {"E9": ("E9L", ["DS4", "DS4b", "H4o"]), "E9r": ("E9rL", ["H4o", "H4oR2", "H4oPro"]),
             "E9sf": ("E9sfL", ["N4"])}
    fl, diff = [], []
    for exp, (rexp, wls) in first.items():
        f = ROOT / f"runs/axr_bench/{exp}_runs.jsonl"
        if f.exists():
            fl += [max(r["loadavg_before"]) for r in map(json.loads, open(f))
                   if any(r["tag"].startswith(f"{exp}_{wl}_C") for wl in wls)]
        s0, s1 = load(f"{exp}_summary.json"), load(f"{rexp}_summary.json")
        for wl in wls:
            if wl in ("DS4", "DS4b"):  # given separately in the text
                continue
            g = [s[wl]["C6"]["reduction_pct"]["db_s"] - s[wl]["C1i"]["reduction_pct"]["db_s"]
                 for s in (s0, s1) if wl in s]
            if len(g) == 2:
                diff.append(abs(g[0] - g[1]))
    m("rFirstLoadMax", fmt(max(fl), 0) if fl else None)
    m("rFirstOtherDiffMax", fmt(max(diff)) if diff else None)
    x = load("E9_extras.json")
    for wl, w in x.get("workloads", {}).items():  # Table 1
        m(f"rWl{WLS[wl]}Quest", w["questions"])
        m(f"rWl{WLS[wl]}Att", w["attempts"])
        m(f"rWl{WLS[wl]}Sql", fmt(w["sql_per_attempt"]))
        m(f"rWl{WLS[wl]}Acc", fmt(w["accuracy_pct"]))
        m(f"rWl{WLS[wl]}Share", fmt(w["db_share_pct"], 0))
    sf = x.get("sf100", {})
    if sf:
        m("rSfCzeroSec", num(round(sf["E9sfL/C0"]["db_s"])))
        m("rSfShare", fmt(100 * sf["E9sfL/C0"]["share_e2e_median"]))
        m("rSfShareTen", fmt(100 * sf["E9/C0"]["share_e2e_median"]))
        m("rSfTimeouts", round(max(v["timeouts"] for k, v in sf.items() if k.startswith("E9sfL"))))
        m("rSfGb", fmt(sf["E9sfL/C6"]["gb_written"], 0))
    pw = x.get("pw", {}).get("N4")
    m("rPwCzeroSec", num(round(pw["E9pw_C0_db_s"])) if pw else None)
    m("rPwBaseSec", num(round(pw["E9_C0_db_s"])) if pw else None)
    ex = x.get("exact", {})
    for wl in ("N4", "H4o"):
        v = {r["statements"] for k, r in ex.items() if f"_{wl}_" in k}
        m(f"rExact{WLS[wl]}", num(v.pop()) if len(v) == 1 else None)
    m("rExactDiffs", sum(r["mismatches"] + r["exact_only_diffs"] for r in ex.values()) if ex else None)
    rb = x.get("readback")
    if rb:
        m("rReadMsMin", fmt(rb["ms_per_mb_min"], 2))
        m("rReadMsMax", fmt(rb["ms_per_mb_max"], 2))
        m("rReadMaxGb", fmt(rb["max_mb"] / 1024))
        m("rColdFirst", fmt(rb["cold_gb_s"][0]))
        m("rColdWarm", fmt(max(rb["cold_gb_s"][1:])))
    rq = x.get("randq")
    if rq:
        m("rRandqGen", num(rq["generated"]))
        m("rRandqN", num(rq["queries"]))
        m("rRandqTimeout", num(rq["timeout"]))
        m("rRandqReuseFirst", num(rq["reuse_rep1"]))
        m("rRandqFail", rq["failures"])
    for wl in ("N4", "H4o"):  # Part E sequential replays (C1 and C5 settings): \rSeqNine<WL><CFG>
        for c in ("C1", "C5"):
            f = ROOT / f"runs/axr_tests/e9diag_{wl}_seq_{c}.json"
            r = json.load(open(f)) if f.exists() else None
            m(f"rSeqNine{WLS[wl]}{CFGS[c]}", fmt(100 * (1 - r["time_on_s"] / r["time_off_replayed_s"])) if r else None)
    for wl, fn in (("N4", "E9diag_attribution.json"), ("H4o", "E9diag_attribution_H4o_c0E9L.json")):  # Part E
        r = load(fn).get(wl)
        f = ROOT / f"runs/axr_tests/e9diag_{wl}_seq_C5.json"
        if not r or not f.exists():
            continue
        seq = json.load(open(f))
        n = f"rAttr{WLS[wl]}"
        m(f"{n}Seq", fmt(r["seq_saving_pct"]))
        m(f"{n}SeqSec", num(round(seq["time_off_replayed_s"] - seq["time_on_s"])))
        m(f"{n}Infl", fmt(r["C6"]["decomposition"]["c0_total_s"] / seq["time_off_replayed_s"]))
        for c in ("C5", "C6"):
            w = r[c]["lost_reuse_seq_saving_s"]
            tot = sum(w.values())
            for k, key in (("Realized", "realized"), ("InFlight", "in_flight"), ("Inverted", "inverted")):
                m(f"{n}{CFGS[c]}{k}", fmt(100 * w.get(key, 0) / tot, 0))
            d = r[c]["decomposition"]
            for k, key in (("Hit", "hit"), ("Store", "store"), ("Untouched", "untouched")):
                m(f"{n}{CFGS[c]}{k}", fmt(d["saving_pct_of_c0"].get(key, 0)))
            m(f"{n}{CFGS[c]}HitSec", num(round(d["saving_s"].get("hit", 0))))
            m(f"{n}{CFGS[c]}Red", fmt(d["reduction_pct"]))
    tails, tails1 = {}, {}  # C6 (and C1i) against C0 of the same block, on the main runs
    for wl, exp in MAIN.items():
        t = load(f"{exp}_tails.json")
        if f"{wl}/C6" in t:
            tails[wl] = t[f"{wl}/C6"]
        if f"{wl}/C1i" in t:
            tails1[wl] = t[f"{wl}/C1i"]
    v = [t["ratio_vs_C0"]["untouched"]["p99"] for t in tails1.values() if "untouched" in t["ratio_vs_C0"]]
    m("rTailConeiUntouchedPninetynineMin", fmt(min(v), 2) if v else None)
    m("rTailConeiUntouchedPninetynineMax", fmt(max(v), 2) if v else None)
    for g, gn in (("untouched", "Untouched"), ("store_only", "Store")):
        for p, pn in (("p50", "Pfifty"), ("p99", "Pninetynine")):
            v = [t["ratio_vs_C0"][g][p] for t in tails.values() if g in t["ratio_vs_C0"]]
            m(f"rTail{gn}{pn}Min", fmt(min(v), 2) if v else None)
            m(f"rTail{gn}{pn}Max", fmt(max(v), 2) if v else None)
    m("rTailWorkloads", len(tails))
    v = [t["waits"]["p99_s"] for t in tails.values() if t["waits"]["p99_s"] is not None]
    m("rTailWaitPninetynineMax", fmt(max(v)) if v else None)
    v = [t["waits"]["max_s"] for t in tails.values() if t["waits"]["max_s"] is not None]
    m("rTailWaitMax", fmt(max(v)) if v else None)  # review r3: longest wait at SF10 (none at the 300 s limit)
    sfw = load("E9sfL_tails.json").get("N4/C6", {}).get("waits", {})
    m("rSfWaits", sfw.get("n"))  # SF100: waits of the three C6 runs, and those that reached the 300 s limit
    m("rSfWaitLimit", sfw.get("at_limit"))
    sw = load("E9sfL_waits.json")  # review r4 N1: SF100 waits that reached the 300 s limit (sf100_waits.py)
    for c, cn in (("C6", "Csix"), ("C1i", "Conei")):
        x = sw.get(c)
        m(f"rSfTo{cn}", x["timeouts"] if x else None)
        m(f"rSfToPts{cn}Min", fmt(x["pts_min"]) if x else None)
        m(f"rSfToPts{cn}Max", fmt(x["pts_max"]) if x else None)
        m(f"rSfNoWait{cn}", fmt(x["reduction_if_no_timeout_wait_pct"], 0) if x else None)  # an estimate: whole %
    xs = [sw[c] for c in ("C6", "C1i") if c in sw]
    m("rSfBuilderIdent", sum(x["builder_identified"] for x in xs) if xs else None)
    m("rSfBuilderSooner", sum(x["builder_sooner_than_recompute"] for x in xs) if xs else None)
    m("rSfBuilderLateMin", f"{min(x['builder_late_s_min'] for x in xs):.0f}" if xs else None)
    m("rSfBuilderLateMax", f"{max(x['builder_late_s_max'] for x in xs):.0f}" if xs else None)
    e11 = load("E11_summary.json")  # PLAN_E11.md T3: the build that compares stored descriptions on every hit
    w11 = [e11[w] for w in ("N4", "DS4b") if w in e11]
    m("rElevenChecks", num(sum(x["desc_checks"] for x in w11)) if len(w11) == 2 else None)
    m("rElevenDescMismatches", sum(x["desc_mismatches"] for x in w11) if len(w11) == 2 else None)
    m("rElevenMsPerCheckMax", up(max(x["ms_per_check_max"] for x in w11), 2) if len(w11) == 2 else None)
    m("rElevenSharePctMax", up(max(x["desc_share_pct_max"] for x in w11)) if len(w11) == 2 else None)
    m("rElevenKbPerCheck", fmt(sum(x["bytes_per_check_mean"] for x in w11) / len(w11) / 1024, 1)
      if len(w11) == 2 else None)
    for w, n_ in (("N4", "Nfour"), ("DS4b", "DSfourb")):
        m(f"rEleven{n_}CsixDb", fmt(e11[w]["C6_reduction_pct"]) if w in e11 else None)
        m(f"rEleven{n_}TrueMismatches", len(e11[w]["mismatches"]) if w in e11 else None)
    for w, n_ in (("N4", "Nfour"), ("DS4b", "DSfourb")):  # review r4 N3: run times of C0 and C6, E11 vs E10
        x = e11.get(w, {})
        for c, cn in (("C0", "Czero"), ("C6", "Csix")):
            for src, k in (("Eleven", "db_s_runs"), ("Ten", "E10_db_s_runs")):
                v = x.get(k, {}).get(c)
                m(f"r{src}{n_}{cn}SecMin", num(round(min(v))) if v else None)
                m(f"r{src}{n_}{cn}SecMax", num(round(max(v))) if v else None)
    t11 = e11.get("tests", {}) if e11.get("tests", {}).get("done") else {}  # T1/T2: only once the tests finished
    m("rElevenRandqN", num(t11["randq"]["queries"]) if t11 else None)
    m("rElevenRandqReuseFirst", num(t11["randq"]["reuse_rep1"]) if t11 else None)
    m("rElevenRandqFail", t11["randq"]["failures"] if t11 else None)
    m("rElevenForced", num(t11["t2_forced"]) if t11 and t11["t2_forced"] is not None else None)
    tr = load("E9_text_repeats.json")  # review r2 R4 (text_repeats.py): C1i reuse saving from textual repeats
    sh = {}
    for wl, r in tr.items():
        c = r["C1i"]
        s = c["text_pct"] + c["nontext_pct"]
        sh[wl] = 100 * c["text_pct"] / s if s else None
        m(f"rTxt{WLS[wl]}Share", fmt(sh[wl], 0) if sh[wl] is not None else None)
        m(f"rTxt{WLS[wl]}Bound", fmt(c["text_bound_pct"]))
    v = [sh[w] for w in ("DS4", "DS4b", "H4o", "DS4bR2", "DS4bPro", "H4oR2", "DS4c", "DS4cR2", "DS4cPro")
         if sh.get(w) is not None]
    m("rTxtShareOtherMin", fmt(min(v), 0) if v else None)
    m("rTxtShareOtherMax", fmt(max(v), 0) if v else None)
    v = [x for x in sh.values() if x is not None]  # review r5 N6: over all twelve workloads
    m("rTxtShareAllMax", fmt(max(v), 0) if len(v) == 12 else None)
    pq = load("E9_per_question.json")  # post hoc
    for wl, r in pq.items():
        n = f"rPq{WLS[wl]}"
        m(f"{n}Keighty", r["k80"])
        m(f"{n}TopTwoShare", fmt(r["top2_share_of_delta"], 0) if r["top2_share_of_delta"] is not None else None)
        for i, k in ((0, "TopOne"), (1, "TopTwo")):
            q = r["rows"][i]
            m(f"{n}{k}Q", q["question"])
            m(f"{n}{k}Contrib", fmt(q["contrib"]))
            m(f"{n}{k}Conei", fmt(q["c1i_red"], 0))
            m(f"{n}{k}Csix", fmt(q["c6_red"], 0))
        q = r["largest_c0_share"]
        m(f"{n}LargestQ", q["question"])
        m(f"{n}LargestShare", fmt(q["c0_share"], 0))
        m(f"{n}LargestConei", fmt(q["c1i_red"], 0))
        m(f"{n}LargestCsix", fmt(q["c6_red"], 0))
    fam = [pq[w] for w in ("DS4c", "DS4cR2", "DS4cPro") if w in pq]  # post hoc on DS4c (PLAN_E12.md): a question
    common = set.intersection(*({r["question"] for r in x["rows"][:2]} for x in fam)) if len(fam) == 3 else set()
    q = min(common) if len(common) == 1 else None  # among the two largest contributors on every DS4c recording
    m("rPqDSfourcCommonQ", q)
    for w in ("DS4c", "DS4cR2", "DS4cPro"):
        c = next((r["contrib"] for r in pq.get(w, {}).get("rows", []) if r["question"] == q), None) if q else None
        m(f"rPq{WLS[w]}CommonContrib", fmt(c) if c is not None else None)
    bo = load("E9_by_outcome.json")  # post hoc (r2 S7): Δ by attempt outcome, DS4b family
    fam = [bo[w] for w in ("DS4b", "DS4bR2", "DS4bPro") if w in bo]
    if len(fam) == 3:
        mm = [w["all"]["mean"] for w in fam]
        inc = [100 * x["incorrect"]["contrib"] / (x["incorrect"]["contrib"] + x["correct"]["contrib"]) for x in mm]
        db = [x["incorrect"]["c0_share"] for x in mm]
        cg = [x["correct"]["c6_red"] - x["correct"]["c1i_red"] for x in mm]
        m("rOutIncShareMin", fmt(min(inc), 0))
        m("rOutIncShareMax", fmt(max(inc), 0))
        m("rOutIncDbMin", fmt(min(db), 0))
        m("rOutIncDbMax", fmt(max(db), 0))
        m("rOutCorGainMin", fmt(min(cg)))
        m("rOutCorGainMax", fmt(max(cg)))
        # the text says that none of these attempts ended correct: TODO if any did
        m("rOutKeightyAtt", sum(w["k80_attempts"] for w in fam)
          if sum(w["k80_correct_attempts"] for w in fam) == 0 else None)
    return L


def e12_e13_macros():
    """E12 correctness detail (limit_check.py --prefix E12, e12_limit_ties.py) and E13 (PLAN_E13.md, e13_summary.py):
    \\rEthirteen<WL><Open|Closed><CFG><Db|Ete|Compl|Mk|Span> reductions vs C0 of the same loop (%),
    ...Gain (C6 - C1i, points) with Min/Max (paired), ...<CFG>Waits (in-flight waits per run), and ranges over the
    three workloads: \\rEthirteen<Open|Closed><CFG><Metric>{Min,Max}."""
    L = []

    def m(name, v):
        L.append(f"\\newcommand{{\\{name}}}{{{TODO if v is None else v}}}")

    lc, lt = load("E12_limit_check.json"), load("E12_limit_ties.json")
    # DS4c, DS4cR2: LIMIT statements per reuse run that no C0 run returned (C0 leave-one-out: 0); DS4cPro as before
    per = [n for w in ("DS4c", "DS4cR2") if w in lc for c in lc[w]["configs"].values() for n in c["per_run"]]
    loo = [n for w in ("DS4c", "DS4cR2") if w in lc for n in lc[w]["c0_leave_one_out_per_run"]]
    m("rTwelveLimDiffMax", max(per) if per and loo and max(loo) == 0 else None)
    t = [r for r in lt.get("DS4c", [])]
    rp = lt.get("DS4c_C6_replay_71_1", {})
    ok = t and rp.get("answer_all_in_tie") and rp.get("answer_distinct") == rp.get("limit") == t[0]["limit"] \
        and all(r["rows_before_tie"] == 0 and r["tied_rows"] == t[0]["tied_rows"] for r in t)
    m("rTwelveTieRows", t[0]["tied_rows"] if ok else None)  # the text: the reproduced C6 answer consists of tied rows
    m("rTwelveTieLimit", t[0]["limit"] if ok else None)
    r2 = lt.get("DS4cR2", [])
    ok = r2 and all(all(v for v in r["observed_valid"].values()) for r in r2) and \
        all(len(set().union(*map(set, r["axr_off_digests_by_workers"].values()))) == r["valid_answers"] for r in r2)
    m("rTwelveGsetsAnswers", "both" if ok and r2[0]["valid_answers"] == 2 else None)  # valid, returned with AXR off
    pro = lc.get("DS4cPro", {})  # its reuse runs differ no more often than its C0 runs do from each other
    m("rTwelveProLimOk", "yes" if pro and max(n for c in pro["configs"].values() for n in c["per_run"])
      <= max(pro["c0_leave_one_out_per_run"]) else None)
    for wl, g in load("E12_summary.json").get("hypotheses", {}).get("G1", {}).items():  # 4.99 must not print as 5.0
        m(f"rTwelve{WLS[wl]}GainTwo", fmt(g["delta"], 2))
        m(f"rTwelve{WLS[wl]}Gone", "holds" if g["holds"] else "fails")
    s12 = load("E12_summary.json")  # review r5 N5 (post hoc): DS4c's paired gain without blocks with a run at load >= 40
    flag, w = set(s12.get("load_before", {}).get("flagged_ge_40", [])), s12.get("DS4c", {})
    rep = {c: w.get(c, {}).get("repeats", {}) for c in ("C0", "C1i", "C6")}
    keep = [b for b in rep["C0"] if b in rep["C1i"] and b in rep["C6"]
            and not any(f"E12_DS4c_{c}_r{b}" in flag for c in rep)]
    d = [100 * (rep["C1i"][b]["db_s"] - rep["C6"][b]["db_s"]) / rep["C0"][b]["db_s"] for b in keep]
    m("rTwelveDSfourcGainGated", fmt(sum(d) / len(d)) if d and len(keep) == len(rep["C0"]) - 1 else None)
    e = load("E13_summary.json")
    rng = {}
    for wl in ("N4", "N16", "DS4b"):
        for loop, ln in (("open", "Open"), ("closed", "Closed")):
            L_ = e.get(wl, {}).get(loop, {})
            n = f"rEthirteen{WLS[wl]}{ln}"
            for c in ("C1i", "C6"):
                x = L_.get(c)
                for k, key in (("Db", "db_s"), ("Ete", "e2e_mean_s"), ("Compl", "completion_mean_s"),
                               ("Mk", "makespan_mean_s"), ("Span", "span_s")):
                    v = x["reduction_pct"][key]["mean"] if x else None
                    m(f"{n}{CFGS[c]}{k}", fmt(v) if v is not None else None)
                    if v is not None:
                        rng.setdefault(f"{ln}{CFGS[c]}{k}", []).append(v)
                m(f"{n}{CFGS[c]}Waits", fmt(x["mean"]["waits"], 0) if x else None)
                m(f"{n}{CFGS[c]}Mism", x["true_mismatches"] if x else None)
            g = L_.get("delta_c6_c1i")
            m(f"{n}GainCsixConei", fmt(g["mean"]) if g else None)
            m(f"{n}GainCsixConeiMin", fmt(g["paired"][0]) if g else None)
            m(f"{n}GainCsixConeiMax", fmt(g["paired"][1]) if g else None)
            if g:
                rng.setdefault(f"{ln}Gain", []).append(g["mean"])
    for k, v in rng.items():
        m(f"rEthirteen{k}Min", fmt(min(v)) if len(v) == 3 else None)
        m(f"rEthirteen{k}Max", fmt(max(v)) if len(v) == 3 else None)
    mism = [L_[c]["true_mismatches"] for w in ("N4", "N16", "DS4b") for L_ in e.get(w, {}).values() for c in ("C1i", "C6")
            if c in L_]
    m("rEthirteenMism", sum(mism) if len(mism) == 12 else None)
    m("rEthirteenExcluded", len(e["excluded_runs"]) if e else None)
    return L


def e14_macros():
    """E14 (PLAN_E14.md, second platform; src/axr/bench/e14_summary.py). Names: \\rS<PART><WL><VAR><CFG><Metric>.
    PART: A (reference), B (one attempt), C (K attempts), D (closed loop), E (budget), F (pgpool-II), Hb / Hu (writer to
    a table the workload reads / to an unrelated table; Ha is the invalid first writer-(a) run, PLAN_E14 Amd. 3).
    VAR: '' | K<n> (@k) | W<n> (@cl) | B<n> (@b, n in GB). CFG: Czero Cone Conei Csix Csixg Csixt Pzero (through
    pgpool, cache off) Pon (cache on). Metrics: Db, DbMin, DbMax (reduction vs C0 of the same block, %), EteMean,
    MkMean (mean attempt time / question makespan reduction), Gb, GbRead (GiB per run), DbSec; on C6 rows also Delta,
    DeltaMin, DeltaMax (C6 - C1i, points of C0 DB time, paired). Totals: \\rSRuns, \\rSMism, \\rSLimDiff."""
    out = []
    res = load("E14_summary.json").get("results", {})
    nw = {1: "one", 2: "two", 4: "four", 8: "eight", 16: "sixteen"}
    cf = dict(CFGS, C6g="Csixg", C6t="Csixt", P0="Pzero", P="Pon")

    def var(v):
        if v == "-":
            return ""
        k, n = v[1:].rstrip("0123456789"), int(v[1:].lstrip("abcdefghijklmnopqrstuvwxyz"))
        return f"B{nw[n // 1024]}" if k == "b" else f"{'K' if k == 'k' else 'W'}{nw[n]}"

    want = {  # part -> (workloads, variants, configs) the paper may cite; missing results print \todo
        "E14A": (["N4", "N16", "H4o", "DS4b", "DS4c"], ["-"], ["C0", "C1i", "C6"]),
        "E14B": (["N4", "N16", "H4o", "DS4b", "DS4c"], ["@k1"], ["C0", "C1i", "C6"]),
        "E14C": (["N16"], ["@k1", "@k2", "@k4", "@k8", "@k16"], ["C0", "C1i", "C6"]),
        "E14D": (["N4", "DS4b"], ["@cl1", "@cl2", "@cl4", "@cl8"], ["C0", "C1i", "C6"]),
        "E14E": (["N4", "DS4b"], ["-", "@b1024", "@b4096", "@b8192"], ["C0", "C6"]),
        "E14F": (["N4", "H4o", "DS4b", "DS4c"], ["-"], ["C0", "C1", "C1i", "P0", "P"]),
        "E14Hb": (["N4", "DS4b"], ["-"], ["C0", "C6g", "C6t"]),
        "E14Hu": (["N4", "DS4b"], ["-"], ["C0", "C6g", "C6t"]),
    }
    want["E14C"][0].append("DS4b")
    for part, (wls, vs, cfgs) in want.items():
        for wl in wls:
            for v in vs:
                if part == "E14C" and wl == "DS4b" and v in ("@k8", "@k16"):
                    continue
                for c in cfgs:
                    if part == "E14E" and c == "C0" and v != "-":
                        continue
                    e = res.get(f"{part}|{wl}|{v}|{c}")
                    name = f"rS{part[3:]}{WLS[wl]}{var(v)}{cf[c]}"
                    vals = {}
                    if e:
                        rd, m = e.get("reduction_pct", {}), e["mean"]
                        vals = {"Gb": fmt(m["gb_written"]), "GbRead": fmt(m["gb_read"]), "DbSec": fmt(m["db_s"], 0)}
                        if rd:
                            vals |= {"Db": fmt(rd["db_s"]["mean"]), "DbMin": fmt(rd["db_s"]["paired"][0]),
                                     "DbMax": fmt(rd["db_s"]["paired"][1]), "EteMean": fmt(rd["e2e_mean_s"]["mean"]),
                                     "MkMean": fmt(rd["makespan_mean_s"]["mean"])}
                        if "delta_c6_c1i" in e:
                            dl = e["delta_c6_c1i"]
                            vals |= {"Delta": fmt(dl["mean"]), "DeltaMin": fmt(dl["paired"][0]),
                                     "DeltaMax": fmt(dl["paired"][1])}
                    ks = ["Db", "DbMin", "DbMax", "EteMean", "MkMean", "Gb", "GbRead", "DbSec"]
                    ks += ["Delta", "DeltaMin", "DeltaMax"] if c == "C6" else []
                    out += [f"\\newcommand{{\\{name}{k}}}{{{vals.get(k, TODO)}}}" for k in ks]
    def red(key, k="db_s"):
        e = res.get(key)
        return e["reduction_pct"][k]["mean"] if e and e.get("reduction_pct") else None

    def rng(name, vals, absval=False):  # \<name>Min, \<name>Max over a set of values (all must be present)
        ok = vals and all(v is not None for v in vals)
        vals = [abs(v) for v in vals] if ok and absval else vals
        out.append(f"\\newcommand{{\\{name}Min}}{{{fmt(min(vals)) if ok else TODO}}}")
        out.append(f"\\newcommand{{\\{name}Max}}{{{fmt(max(vals)) if ok else TODO}}}")

    def delta(key):
        e = res.get(key)
        return e["delta_c6_c1i"]["mean"] if e and "delta_c6_c1i" in e else None

    # C: Delta over K on N16; D: Delta and workload-span reduction over W; F: through pgpool
    rng("rSCNsixteenDelta", [delta(f"E14C|N16|@k{k}|C6") for k in (1, 2, 4, 8, 16)])
    for wl in ("N4", "DS4b"):
        rng(f"rSD{WLS[wl]}Delta", [delta(f"E14D|{wl}|@cl{w}|C6") for w in (1, 2, 4, 8)])
        for c in ("C1i", "C6"):
            for w in (1, 2, 4, 8):
                v = red(f"E14D|{wl}|@cl{w}|{c}", "span_s")
                out.append(f"\\newcommand{{\\rSD{WLS[wl]}W{nw[w]}{CFGS[c]}Span}}{{{fmt(v) if v is not None else TODO}}}")
    rng("rSDCsixDb", [red(f"E14D|{wl}|@cl{w}|C6") for wl in ("N4", "DS4b") for w in (1, 2, 4, 8)])
    fw = ("N4", "H4o", "DS4b", "DS4c")
    rng("rSFPzeroAbs", [red(f"E14F|{wl}|-|P0") for wl in fw], absval=True)
    rng("rSFPonOther", [red(f"E14F|{wl}|-|P") for wl in fw[1:]])
    rng("rSFCone", [red(f"E14F|{wl}|-|C1") for wl in fw])
    rng("rSFConeOther", [red(f"E14F|{wl}|-|C1") for wl in fw[1:]])
    if res:
        out.append(f"\\newcommand{{\\rSRuns}}{{{num(sum(len(e['blocks']) for e in res.values()))}}}")
        axr = [e for k, e in res.items() if k.split("|")[3] not in ("C0", "P0", "P")]  # runs with AXR enabled
        out.append(f"\\newcommand{{\\rSRunsAxr}}{{{num(sum(len(e['blocks']) for e in axr))}}}")
        out.append(f"\\newcommand{{\\rSMism}}{{{sum(e['true_mismatches'] for e in res.values())}}}")
        out.append(f"\\newcommand{{\\rSLimDiff}}{{{sum(e['limit_or_explain_diffs'] for e in res.values())}}}")
    # largest |reduction difference| between Part A and the first platform's main results, over the five workloads
    s1 = {wl: load(f"{MAIN[wl]}_summary.json").get(wl, {}) for wl in ("N4", "N16", "H4o", "DS4b", "DS4c")}
    diffs = [abs(res[f"E14A|{wl}|-|{c}"]["reduction_pct"]["db_s"]["mean"] - s1[wl][c]["reduction_pct"]["db_s"])
             for wl in s1 for c in ("C1i", "C6") if f"E14A|{wl}|-|{c}" in res and s1[wl].get(c)]
    out.append(f"\\newcommand{{\\rSPlatformDiffMax}}{{{fmt(max(diffs)) if len(diffs) == 10 else TODO}}}")
    # H4o: where C6 loses to C1i (src/axr/bench/e14_pairdiff.py --json)
    pdiff = load("E14A_H4o_pairdiff.json").get("split", {})
    for k, n in (("writes_gt_1gb", "Big"), ("waits", "Wait"), ("reuses", "Reuse"), ("other", "Other")):
        v = pdiff.get(k)
        out.append(f"\\newcommand{{\\rSDiag{n}N}}{{{fmt(v['n'], 0) if v else TODO}}}")
        out.append(f"\\newcommand{{\\rSDiag{n}Sec}}{{{fmt(abs(v['diff_s']), 0) if v else TODO}}}")
    for wl in ("H4o", "DS4b"):  # share of the data written that is read back
        e = res.get(f"E14A|{wl}|-|C6")
        out.append(f"\\newcommand{{\\rSReadShare{WLS[wl]}}}"
                   f"{{{fmt(100 * e['mean']['gb_read'] / e['mean']['gb_written'], 0) if e else TODO}}}")
    g = load("E14G_summary.json")  # Part G: trace-level predictor (rule G1: rho >= 0.7)
    for k, n in (("rho_R_delta", "GRhoR"), ("rho_X_C1i", "GRhoX")):
        out.append(f"\\newcommand{{\\rS{n}}}{{{fmt(g[k], 2) if k in g else TODO}}}")
    return out


def main():
    lines = ["% generated by paper/tools/make_numbers.py from results/*_summary.json; do not edit by hand"]
    for exp, (wls, cfgs) in WANT.items():
        f = ROOT / f"results/{exp}_summary.json"
        d = json.load(open(f)) if f.exists() else {}
        for wl in wls:
            for c in cfgs:
                r = d.get(wl, {}).get(c)
                name = f"r{EXPS[exp]}{WLS[wl]}{CFGS[c]}"
                vals = {}
                if r:
                    rd, m = r["reduction_pct"], r["mean"]
                    vals = {"Db": fmt(rd["db_s"]), "DbMin": fmt(rd["db_s_paired_min"]),
                            "DbMax": fmt(rd["db_s_paired_max"]), "Ete": fmt(rd["e2e_med_s"]),
                            "EteMin": fmt(rd["e2e_med_s_paired_min"]), "EteMax": fmt(rd["e2e_med_s_paired_max"]),
                            "Mk": fmt(rd["makespan_med_s"]), "MkMin": fmt(rd["makespan_med_s_paired_min"]),
                            "MkMax": fmt(rd["makespan_med_s_paired_max"]), "Gb": fmt(m["gb_written"]),
                            **({"EteMean": fmt(rd["e2e_mean_s"]), "MkMean": fmt(rd["makespan_mean_s"])}
                               if "e2e_mean_s" in rd else {}),
                            "Waits": fmt(m["waits"], 0), "DbSec": fmt(m["db_s"], 0)}
                    st_ = [x.get("axr_stats") or {} for x in r["repeats"].values()]
                    hits = sum(x.get("hits", 0) for x in st_)
                    if hits:  # share of reuses that waited for an in-flight result (%)
                        vals["WaitShare"] = fmt(100 * sum(x.get("wait_hits", 0) for x in st_) / hits, 0)
                for k in METRICS:
                    lines.append(f"\\newcommand{{\\{name}{k}}}{{{vals.get(k, TODO)}}}")
            for i, a in enumerate(cfgs):
                for b in cfgs[:i]:
                    ra, rb, r0 = (d.get(wl, {}).get(c) for c in (a, b, "C0"))
                    v = fmt(ra["reduction_pct"]["db_s"] - rb["reduction_pct"]["db_s"]) if ra and rb else TODO
                    name = f"r{EXPS[exp]}{WLS[wl]}Gain{CFGS[a]}{CFGS[b]}"
                    lines.append(f"\\newcommand{{\\{name}}}{{{v}}}")
                    # paired per repeat block: reduction(a) - reduction(b) vs that block's C0, in points
                    pv = [100 * (rb["repeats"][k]["db_s"] - ra["repeats"][k]["db_s"]) / r0["repeats"][k]["db_s"]
                          for k in ra["repeats"] if k in rb["repeats"] and k in r0["repeats"]] if ra and rb and r0 else []
                    lines.append(f"\\newcommand{{\\{name}Min}}{{{fmt(min(pv)) if pv else TODO}}}")
                    lines.append(f"\\newcommand{{\\{name}Max}}{{{fmt(max(pv)) if pv else TODO}}}")
            h5 = d.get(wl, {}).get("H5_untouched_median_ratio")
            lines.append(f"\\newcommand{{\\r{EXPS[exp]}{WLS[wl]}Untouched}}{{{fmt(h5, 3) if h5 else TODO}}}")
    g1 = json.load(open(ROOT / "results/E6_summary.json")).get("hypotheses", {}).get("G1", {}) \
        if (ROOT / "results/E6_summary.json").exists() else {}
    for wl in ("N4", "N16"):
        g = g1.get(wl)
        lines.append(f"\\newcommand{{\\rEsix{WLS[wl]}GoneDelta}}{{{fmt(g['delta'], 2) if g else TODO}}}")
    for exp in ("E7", "E7b"):  # O3 = C6 - C1i on H4o, as E6-G1
        f = ROOT / f"results/{exp}_summary.json"
        g = json.load(open(f)).get("hypotheses", {}).get("O3") if f.exists() else None
        n = f"r{EXPS[exp]}Hfouro"
        lines.append(f"\\newcommand{{\\{n}GoneDelta}}{{{fmt(g['delta'], 2) if g else TODO}}}")
    # benchmark-recall measures (pilot/recall/PLAN.md, pilot/agentdb_obf/PLAN.md O1): \rcl<WL>{Final,Ctrl,Sim,Ge,Sib}
    for wl, fn in RECALL.items():
        f = ROOT / f"results/{fn}.json"
        r = json.load(open(f)).get(wl) if f.exists() else None
        v = {"Final": fmt(r["R1_final"]["with_canonical_only_pct"]), "Ctrl": fmt(r["R1_final"]["control_plan_pct"]),
             "Sim": fmt(r["R2"]["median_sim_to_reference"], 2), "Ge": fmt(r["R2"]["share_ge_0.9_pct"], 0),
             "Sib": fmt(r["R2"]["median_sibling_pairwise_sim"], 2)} if r else {}
        for k in ("Final", "Ctrl", "Sim", "Ge", "Sib"):
            lines.append(f"\\newcommand{{\\rcl{WLS[wl]}{k}}}{{{v.get(k, TODO)}}}")
    for (wl, c), (fn, mode, cov, pol) in SEQ.items():
        f = ROOT / "runs/axr_tests" / fn
        v = TODO
        if f.exists():
            r = json.load(open(f))
            st_ = dict(x.split("=", 1) for x in r["settings"])
            assert r["mode"] == mode and st_.get("axr.coverage", "full") == cov and st_.get("axr.policy", "cost") == pol \
                and all(m["sql"].lstrip().upper().startswith("EXPLAIN") for m in r["mismatches"]), fn
            v = fmt(100 * (1 - r["time_on_s"] / r["time_off_replayed_s"]))
        lines.append(f"\\newcommand{{\\rSeq{WLS[wl]}{CFGS[c]}}}{{{v}}}")
    # offline reuse bounds of the TPC-H traces (Sec. 2.4; pilot/agentdb_tpch/analyze_c3.py): per question (median)
    # and in total database time; \rBound<WL>{Med,Tot}{Exact,Canon,Joinagg,Sub}
    f = ROOT / "runs/agentdb_tpch/c3_summary.json"
    c3 = json.load(open(f))["runs"] if f.exists() else {}
    for wl, run in (("N4", "SF10_N4"), ("N16", "SF10_N16")):
        for agg, a in (("median", "Med"), ("total", "Tot")):
            for k, m in (("exact", "Exact"), ("canon", "Canon"), ("sub_joinagg", "Joinagg"), ("sub", "Sub")):
                v = c3.get(run, {}).get(agg, {}).get(k)
                lines.append(f"\\newcommand{{\\rBound{WLS[wl]}{a}{m}}}{{{fmt(100 * v, 0) if v is not None else TODO}}}")
    # columnar estimate (review r1 W6; src/axr/bench/columnar_admission.py): builds 18.7x faster, same read-back;
    # range over workloads of the share of kept results and of their reuse saving: \rCol{Kept,Save}{Min,Max}
    f = ROOT / "results/columnar_admission.json"
    col = json.load(open(f)) if f.exists() else {}
    for m, k in (("Kept", "kept_share"), ("Save", "saving_share")):
        v = [100 * w["k18.7"][k] for w in col.values()]
        lines.append(f"\\newcommand{{\\rCol{m}Min}}{{{fmt(min(v), 0) if v else TODO}}}")
        lines.append(f"\\newcommand{{\\rCol{m}Max}}{{{fmt(max(v), 0) if v else TODO}}}")
    f = ROOT / "results/correctness_totals.json"
    t = json.load(open(f)) if f.exists() else {}
    for k, key in (("Conc", "concurrent_axr_on_checked"), ("Seq", "sequential_statements"),
                   ("SeqFiles", "sequential_files"), ("Total", "total_checked")):
        v = f"{t[key]:,}".replace(",", "{,}") if key in t else TODO
        lines.append(f"\\newcommand{{\\rChecked{k}}}{{{v}}}")
    # executions checked on the builds with the look-alike column bug (resolved signatures, before the fix):
    # E1 v2, E2, E3 (decision log, 2026-10-07)
    pe = t.get("per_experiment", {})
    n = sum(pe.get(f"{e}/axr", {}).get("digested", 0) for e in ("E1v2", "E2", "E3"))
    lines.append(f"\\newcommand{{\\rCheckedBuggyBuild}}{{{f'{n:,}'.replace(',', '{,}') if n else TODO}}}")
    lines += e9_macros()
    lines += e12_e13_macros()
    out = ROOT / "paper/numbers.tex"
    out.write_text("\n".join(lines) + "\n")
    print(f"wrote {out} ({len(lines) - 1} macros)")


def main_e14():
    """E14 macros only, into paper/numbers_e14.tex: numbers.tex also draws on raw runs of the first platform that live
    in the artifact (runs/ is not in git), so it is regenerated only where those runs are present."""
    lines = ["% generated by paper/tools/make_numbers.py --e14 from results/E14*_summary.json; do not edit by hand"]
    lines += e14_macros()
    out = ROOT / "paper/numbers_e14.tex"
    out.write_text("\n".join(lines) + "\n")
    print(f"wrote {out} ({len(lines) - 1} macros)")


if __name__ == "__main__":
    import sys
    main_e14() if "--e14" in sys.argv[1:] else main()
