#!/usr/bin/env python3
"""Run the E1 matrix of PLAN_E1.md: workloads × configs × repeats, randomized config order per repeat block.

  run_E1.py --db_uri ... [--repeats 3] [--workloads N4,N16] [--configs C0,C1,...] [--dry]
"""
import argparse
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKLOADS = {"N4": "runs/agentdb_tpch/SF10_N4", "N16": "runs/agentdb_tpch/SF10_N16",
             "DS4": "runs/agentdb_tpcds/SF10_N4", "DS4b": "runs/agentdb_tpcds/SF10_N4b",
             "H4o": "runs/agentdb_obf/SF10_N4",
             # E9 Part C (PLAN_E9.md): new recordings, same flash model (R2) and a second LLM (Pro)
             "H4oR2": "runs/agentdb_obf/SF10_N4_r2", "H4oPro": "runs/agentdb_obf/SF10_N4_pro",
             "DS4bR2": "runs/agentdb_tpcds/SF10_N4b_r2", "DS4bPro": "runs/agentdb_tpcds/SF10_N4b_pro",
             # PLAN_E12.md: third held-out TPC-DS question set and its re-recordings
             "DS4c": "runs/agentdb_tpcds/SF10_N4c", "DS4cR2": "runs/agentdb_tpcds/SF10_N4c_r2",
             "DS4cPro": "runs/agentdb_tpcds/SF10_N4c_pro"}  # H4o: de-benchmarked TPC-H (pilot/agentdb_obf/PLAN.md)  # DS4: TPC-DS workload W2 (pilot/agentdb_tpcds/PLAN.md)
CONFIGS_E1 = {
    "C0": ("off", []),
    "C1": ("stmt", ["axr.policy=all", "axr.inflight=off", "axr.superset=off"]),
    "C2": ("subplan", ["axr.policy=all", "axr.inflight=off", "axr.superset=off"]),
    "C3": ("subplan", ["axr.policy=all", "axr.inflight=off", "axr.superset=on"]),
    "C4": ("subplan", ["axr.policy=cost", "axr.inflight=off", "axr.superset=on"]),
    "C5": ("subplan", ["axr.policy=cost", "axr.inflight=on", "axr.superset=on"]),
}
_B = ["axr.coverage=basic", "axr.superset=off", "axr.policy=all", "axr.inflight=off"]
CONFIGS_E2 = {  # PLAN_E2.md: each rung adds one feature to the previous one
    "C0": ("off", []),
    "C1": ("stmt", ["axr.coverage=full", "axr.superset=off", "axr.policy=all", "axr.inflight=off"]),
    "C2": ("subplan", _B),
    "C3": ("subplan", ["axr.coverage=basic", "axr.superset=on", "axr.policy=all", "axr.inflight=off"]),
    "C4": ("subplan", ["axr.coverage=full", "axr.superset=on", "axr.policy=all", "axr.inflight=off"]),
    "C5": ("subplan", ["axr.coverage=full", "axr.superset=on", "axr.policy=cost", "axr.inflight=off"]),
    "C6": ("subplan", ["axr.coverage=full", "axr.superset=on", "axr.policy=cost", "axr.inflight=on"]),
}
CONFIGS_E4 = {  # PLAN_E4.md
    "C0": ("off", []),
    "C1": CONFIGS_E2["C1"][:1] + (CONFIGS_E2["C1"][1],),
    "C6": ("subplan", CONFIGS_E2["C6"][1] + ["axr.evict=lru", "axr.max_entry_mb=0"]),
    "C7": ("subplan", CONFIGS_E2["C6"][1] + ["axr.evict=gdsf", "axr.max_entry_mb=512"]),
}
CONFIGS_E5 = CONFIGS_E2 | {"C7": CONFIGS_E4["C7"]}  # PLAN_E5.md: E2 ladder + AXR v3 on the fixed build
CONFIGS_E6 = {  # PLAN_E6.md: statement cache with in-flight sharing, paired with C0, C1 and C6
    "C0": CONFIGS_E2["C0"], "C1": CONFIGS_E4["C1"],
    "C1i": ("stmt", [x for x in CONFIGS_E2["C1"][1] if not x.startswith("axr.inflight")] + ["axr.inflight=on"]),
    "C6": CONFIGS_E4["C6"],
}
CONFIGS_E7 = CONFIGS_E6 | {"C5": ("subplan", CONFIGS_E2["C5"][1] + ["axr.evict=lru", "axr.max_entry_mb=0"])}  # PLAN W3/E7
# PLAN_E10.md: the E2/E5 ladder with C0, C1i and E9's C5/C6 (LRU, no size cap: the defaults, stated explicitly)
CONFIGS_E10 = CONFIGS_E2 | {"C1i": CONFIGS_E6["C1i"], "C5": CONFIGS_E7["C5"], "C6": CONFIGS_E7["C6"]}
# PLAN_E14.md (PVLDB revision, Yokota): C0, C1i and C6 as in E10; variants via "@" (see replay())
CONFIGS_E14 = {k: CONFIGS_E10[k] for k in ("C0", "C1", "C1i", "C6")}
# Part F: pgpool-II in front of PostgreSQL without AXR (P0 = its query cache off, P = on); the connection target per
# configuration comes from --cfg_uri, the cache reset from --pre
CONFIGS_E14 |= {"P0": ("off", []), "P": ("off", [])}
# Part H: C6 under axr.invalidation = global / table (server-level; set by the --pre restart)
CONFIGS_E14 |= {"C6g": CONFIGS_E10["C6"], "C6t": CONFIGS_E10["C6"]}
CONFIGS = CONFIGS_E1
PLANS = {"E14": CONFIGS_E14, "E1": CONFIGS_E1, "E2": CONFIGS_E2, "E4": CONFIGS_E4, "E5": CONFIGS_E5, "E6": CONFIGS_E6,
         "E7": CONFIGS_E7, "E10": CONFIGS_E10}


def set_budget(db_uri, mb):
    """axr.budget_mb is PGC_SIGHUP: ALTER SYSTEM + reload (PLAN_E14.md E5); the build default is 24576."""
    import psycopg2
    c = psycopg2.connect(db_uri)
    c.autocommit = True
    cur = c.cursor()  # two calls: a multi-statement string runs as one implicit transaction, which ALTER SYSTEM refuses
    cur.execute(f"ALTER SYSTEM SET axr.budget_mb = {int(mb)}")
    cur.execute("SELECT pg_reload_conf()")
    c.close()
    time.sleep(1.0)


def replay(a, wl, cfg, tag):
    # PLAN_E14.md variants: <cfg>@k<K> = K attempts per question, @cl<W> = closed loop with W workers,
    # @b<MB> = result budget in MB (e.g. C6@k1, C1i@cl8, C6@b4096)
    base, *variants = cfg.split("@")
    attempts, workers, budget = 0, 0, None
    for v in variants:
        if v.startswith("k"):
            attempts = int(v[1:])
        elif v.startswith("cl"):
            workers = int(v[2:])
        elif v.startswith("b"):
            budget = int(v[1:])
        else:
            raise SystemExit(f"unknown variant {v} in {cfg}")
    cfg = base
    closed = cfg.endswith("cl")  # PLAN_E13.md: <cfg>cl = the same configuration replayed closed loop
    mode, sets = PLANS[a.plan][cfg[:-2] if closed else cfg]
    uri = dict(x.split("=", 1) for x in a.cfg_uri).get(cfg, a.db_uri)
    pre = dict(x.split("=", 1) for x in a.pre).get(cfg)
    if pre and not a.dry:
        subprocess.run(pre, shell=True, check=True)
    cmd = [sys.executable, str(ROOT / "src/axr/bench/replay.py"), "--db_uri", uri, "--run", WORKLOADS[wl],
           "--mode", mode, "--min_cost", str(a.min_cost), "--tag", tag, "--digest"]
    for s in sets:
        cmd += ["--set", s]
    if a.timeout_s:
        cmd += ["--timeout_s", str(a.timeout_s)]
    if closed:
        cmd += ["--closed_loop", "4"]
    if workers:
        cmd += ["--closed_loop", str(workers)]
    if attempts:
        cmd += ["--attempts", str(attempts)]
    if budget is not None and not a.dry:
        set_budget(a.db_uri, budget)
    rec = {"tag": tag, "workload": wl, "config": cfg, "variants": variants, "budget_mb": budget, "uri": uri, "cmd": cmd[2:], "loadavg_before": os.getloadavg(),
           "t_start": time.strftime("%Y-%m-%d %H:%M:%S")}
    print(json.dumps(rec), flush=True)
    if a.dry:
        return
    t = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True)
    rec |= {"seconds": time.time() - t, "returncode": p.returncode, "stdout_tail": p.stdout[-2000:],
            "stderr_tail": p.stderr[-2000:]}
    if budget is not None:
        set_budget(a.db_uri, 24576)
    with open(ROOT / f"runs/axr_bench/{a.prefix}_runs.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")
    print(f"  done {tag} rc={p.returncode} {rec['seconds']:.0f}s", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--workloads", default="N4,N16")
    ap.add_argument("--plan", default="E1", choices=list(PLANS))
    ap.add_argument("--configs", default=None)
    ap.add_argument("--min_cost", type=float, default=1e5)
    ap.add_argument("--no_warmup", action="store_true")
    ap.add_argument("--blocks", default=None, help="run only these blocks, e.g. 2,3 (default 1..repeats)")
    ap.add_argument("--timeout_s", type=int, default=None, help="statement timeout passed to replay.py (default 300 s)")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--cfg_uri", action="append", default=[], help="CFG=URI: connection target of one configuration")
    ap.add_argument("--pre", action="append", default=[], help="CFG=shell command run before every run of CFG")
    ap.add_argument("--prefix", default="E1", help="run-name prefix (E1 = v1; E1v2 after Amendment 1)")
    a = ap.parse_args()
    (ROOT / "runs/axr_bench").mkdir(parents=True, exist_ok=True)
    wls = a.workloads.split(",")
    cfgs = a.configs.split(",") if a.configs else list(PLANS[a.plan])
    if not a.no_warmup:
        for wl in wls:
            replay(a, wl, "C0", f"{a.prefix}warmup_{wl}_C0")
    for r in map(int, a.blocks.split(",")) if a.blocks else range(1, a.repeats + 1):
        order = cfgs[:]
        random.Random(r).shuffle(order)
        for wl in wls:
            for cfg in order:
                replay(a, wl, cfg, f"{a.prefix}_{wl}_{cfg}_r{r}")
    print(f"{a.prefix}_DONE", flush=True)


if __name__ == "__main__":
    main()
