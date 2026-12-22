#!/usr/bin/env python3
"""E9 Part E (src/axr/bench/PLAN_E9.md): why does a concurrent replay realize less of the redundancy than a
sequential one? Written before the Part E runs.

Inputs per workload W (N4, H4o), from 16-server:
  runs/axr_tests/e9diag_W_seq_C5.json  + events_e9diag_W_seq_C5.csv     sequential replay, C5 settings
  runs/axr_bench/E9diag_W_C5_r1_*/     + events_e9diag_W_conc_C5.csv    one concurrent run, C5 (no in-flight sharing)
  runs/axr_bench/E9diag_W_C6_r1_*/     + events_e9diag_W_conc_C6.csv    one concurrent run, C6
  runs/axr_bench/E9_W_C0_r*_*/                                           Part A C0 runs (per-statement baseline)
Event log rows (src/axr/axr.c event_locked): P/R kind,ts,key,core,task,...; H/E kind,ts,key,,task,wait_ms;
ts = seconds since 2000-01-01 (PostgreSQL epoch).

1. Lost reuse. For every (statement, result key) that the sequential replay reused, look at the same statement
   (task, attempt, normalized SQL, occurrence) in the concurrent run and classify:
     realized   - it reused the same key;
     in_flight  - the key's first publish happened after the statement started, by a statement that had started
                  before it (the producer was still running);
     inverted   - the first publish came from a statement that started after it, or from the statement itself
                  (the replay timing reversed the order in which the two were issued);
     evicted    - an evict event for the key precedes the statement and no later publish does;
     rejected   - the key was built and rejected (cost policy) before or during the statement;
     other      - none of these (e.g. never built in the concurrent run).
   Each class is weighted by the sequential saving of the statement's reuses, split evenly over its reused keys:
   (t_off_ref - t_on) of the sequential replay, in seconds and in % of the sequential off time.
2. Time decomposition of each concurrent run against Part A's C0 (mean per statement over the three C0 runs):
   C0 time - run time, summed over statements that reused (hit), only stored (store), waited without a hit
   (wait), or were untouched by AXR (untouched); in seconds and in % of C0 total.
Output: results/E9diag_attribution.json and a printed table.
"""
import csv
import glob
import json
import statistics as st
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pilot/agentdb"))
from analyze import norm  # noqa: E402

PG_EPOCH = 946684800.0  # 2000-01-01 in Unix seconds
TOL = 0.05  # s, slack when placing an event into a statement's interval


def events(path):
    out = []
    for r in csv.reader(open(path)):
        k = r[0]
        out.append({"kind": k, "ts": float(r[1]) + PG_EPOCH, "key": r[2], "task": r[4]})
    return sorted(out, key=lambda e: e["ts"])


def with_ids(stmts):
    """Statement id = (task, attempt, normalized SQL, occurrence within the attempt)."""
    seen = Counter()
    for s in stmts:
        k = (str(s["task"]), str(s["attempt"]), s["sql"])
        s["id"] = k + (seen[k],)
        seen[k] += 1
    return stmts


def place(evs, stmts):
    """Attach each event to the statement of its task whose interval contains it. The statements of one task run one
    after another, so with the slack TOL an event can fall into two intervals (one statement ended within TOL before
    the next started); it belongs to the statement whose exact interval contains it, else to the nearest interval
    (the first version took the earliest candidate)."""
    by_task = defaultdict(list)
    for s in stmts:
        s["ev"] = []
        by_task[f"{s['task']}/{s['attempt']}"].append(s)
    lost = 0
    for e in evs:
        if e["kind"] == "E":
            continue  # evictions belong to no statement
        cand = [s for s in by_task.get(e["task"], []) if s["t0"] - TOL <= e["ts"] <= s["t1"] + TOL]
        if cand:
            dist = lambda s: max(s["t0"] - e["ts"], e["ts"] - s["t1"], 0.0)  # noqa: E731
            min(cand, key=lambda s: (dist(s), -s["t0"]))["ev"].append(e)
        else:
            lost += 1
    return lost


def seq_run(a, wl):
    r = json.load(open(ROOT / f"runs/axr_tests/{a.tag}_{wl}_seq_C5.json"))
    stmts = [{"task": p["qid"], "attempt": p["attempt"], "sql": p["sql_norm"], "t0": p["t_wall"],
              "t1": p["t_wall"] + p["t_on"], "t_on": p["t_on"], "t_off": p["t_off_ref"]} for p in r["per_statement"]]
    return with_ids(stmts), r


def conc_run(a, wl, cfg):
    d = sorted(glob.glob(str(ROOT / f"runs/axr_bench/{a.prefix}_{wl}_{cfg}_r1_*/")))[-1]
    base = json.load(open(Path(d) / "summary.json"))["t_base_unix"]
    stmts = []
    for l in open(Path(d) / "statements.jsonl"):
        s = json.loads(l)
        stmts.append({"task": s["task"], "attempt": s["attempt"], "sql": s["key"], "t0": base + s["t_start"],
                      "t1": base + s["t_start"] + s["db_s"], "db_s": s["db_s"], "axr": s["axr"] or {}})
    stmts.sort(key=lambda s: (str(s["task"]), str(s["attempt"]), s["t0"]))
    return with_ids(stmts)


def c0_times(a, wl):
    acc = defaultdict(list)
    for d in glob.glob(str(ROOT / f"runs/axr_bench/{a.c0prefix}_{wl}_C0_r*_*/")):
        S = [json.loads(l) for l in open(Path(d) / "statements.jsonl")]
        S.sort(key=lambda s: (str(s["task"]), str(s["attempt"]), s["t_start"]))
        for s in with_ids([{"task": x["task"], "attempt": x["attempt"], "sql": x["key"], "db_s": x["db_s"]} for x in S]):
            acc[s["id"]].append(s["db_s"])
    return {k: st.mean(v) for k, v in acc.items()}


def classify(seq, conc, conc_evs):
    by_id = {s["id"]: s for s in conc}
    first_pub, evict_ts, reject_ts = {}, defaultdict(list), defaultdict(list)
    owner = {}  # (task, ts) of an event -> conc statement
    for s in conc:
        for e in s["ev"]:
            owner[id(e)] = s
    for e in conc_evs:
        if e["kind"] == "P" and e["key"] not in first_pub:
            first_pub[e["key"]] = e
        elif e["kind"] == "E":
            evict_ts[e["key"]].append(e["ts"])
        elif e["kind"] == "R":
            reject_ts[e["key"]].append(e["ts"])
    cls, weight = Counter(), Counter()
    for s in seq:
        hits = {e["key"] for e in s["ev"] if e["kind"] == "H"}
        if not hits:
            continue
        w = max(0.0, s["t_off"] - s["t_on"]) / len(hits)
        c = by_id.get(s["id"])
        for k in hits:
            if c is None:
                kind = "other"
            elif any(e["kind"] == "H" and e["key"] == k for e in c["ev"]):
                kind = "realized"
            elif any(t <= c["t1"] for t in reject_ts.get(k, [])):
                kind = "rejected"
            elif k in first_pub:
                p = first_pub[k]
                prod = owner.get(id(p))
                if prod is not None and prod is not c and prod["t0"] < c["t0"] <= p["ts"]:
                    kind = "in_flight"
                elif prod is c or (prod is not None and prod["t0"] >= c["t0"]):
                    kind = "inverted"
                elif any(t < c["t0"] for t in evict_ts.get(k, [])) and p["ts"] < c["t0"]:
                    kind = "evicted"
                else:
                    kind = "other"
            else:
                kind = "other"
            cls[kind] += 1
            weight[kind] += w
    return cls, weight


def decompose(conc, c0):
    parts, total_c0, total_run = Counter(), 0.0, 0.0
    for s in conc:
        b = c0.get(s["id"])
        if b is None:
            continue
        a = s["axr"]
        if a.get("planned_reuse", 0) > 0 and a.get("fallbacks", 0) == 0:
            g = "hit"
        elif a.get("published", 0) > 0 or a.get("planned_store", 0) > 0:
            g = "store"
        elif a.get("waits", 0) > 0:
            g = "wait"
        else:
            g = "untouched"
        parts[g] += b - s["db_s"]
        total_c0 += b
        total_run += s["db_s"]
    return {"saving_s": dict(parts), "saving_pct_of_c0": {g: 100 * v / total_c0 for g, v in parts.items()},
            "c0_total_s": total_c0, "run_total_s": total_run, "reduction_pct": 100 * (1 - total_run / total_c0)}


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--wls", default="N4,H4o")
    ap.add_argument("--tag", default="e9diag", help="file tag of the sequential runs and event logs")
    ap.add_argument("--prefix", default="E9diag", help="run prefix of the concurrent C5/C6 runs")
    ap.add_argument("--c0prefix", default="E9", help="run prefix of the C0 baseline runs")
    ap.add_argument("--out", default="results/E9diag_attribution.json")
    a = ap.parse_args()
    out = {}
    for wl in a.wls.split(","):
        seq, raw = seq_run(a, wl)
        r = {"seq_saving_pct": 100 * (1 - raw["time_on_s"] / raw["time_off_replayed_s"]),
             "seq_unplaced_events": place(events(ROOT / f"runs/axr_tests/events_{a.tag}_{wl}_seq_C5.csv"), seq)}
        c0 = c0_times(a, wl)
        for cfg in ("C5", "C6"):
            conc = conc_run(a, wl, cfg)
            evs = events(ROOT / f"runs/axr_tests/events_{a.tag}_{wl}_conc_{cfg}.csv")
            unplaced = place(evs, conc)
            cls, w = classify(seq, conc, evs)
            off = raw["time_off_replayed_s"]
            r[cfg] = {"unplaced_events": unplaced, "lost_reuse_count": dict(cls), "lost_reuse_seq_saving_s": dict(w),
                      "lost_reuse_pct_of_seq_off": {k: 100 * v / off for k, v in w.items()},
                      "decomposition": decompose(conc, c0)}
        out[wl] = r
        print(wl, f"sequential saving {r['seq_saving_pct']:.1f}%")
        for cfg in ("C5", "C6"):
            x = r[cfg]
            print(f"  {cfg}: reduction vs C0 {x['decomposition']['reduction_pct']:.1f}%;",
                  "reuses of the sequential replay:", {k: f"{v:.1f}%" for k, v in x["lost_reuse_pct_of_seq_off"].items()},
                  "| saving by group (% of C0):", {k: f"{v:.1f}" for k, v in x["decomposition"]["saving_pct_of_c0"].items()})
    (ROOT / "results").mkdir(exist_ok=True)
    json.dump(out, open(ROOT / a.out, "w"), indent=1)


if __name__ == "__main__":
    main()
