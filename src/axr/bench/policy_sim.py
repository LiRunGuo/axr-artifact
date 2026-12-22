#!/usr/bin/env python3
"""Trace-driven simulation of AXR admission/eviction policies from an "admit-all, no-eviction" run.

Inputs: the event log (P = published, H = hit, E = evicted) written by axr.event_log=on, and the per-statement
replay file (correctness_*.json) of the same run, used to fit the per-byte write and read costs:
  c_write = (time of statements that stored) - (their off-time), per byte written
  c_read  = (time of statements served by reuse) per byte read
For a policy (admit predicate + budget + eviction rule), events are replayed in time order:
  P(k): if admitted -> pay c_write*bytes, insert (evicting as needed); else not cached.
  H(k): cached -> gain build_ms - c_read*bytes; else miss (no gain) and, if admitted, the requester re-stores it.
Output: net seconds saved per policy (and as % of the run's off-time). This is an estimate for choosing a policy;
the chosen one is then measured for real.
"""
import argparse
import csv
import json
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def load_events(path):
    ev = []
    for row in csv.reader(open(path)):
        if row[0] in ("P", "R"):  # R = built but rejected by the cost policy (same fields)
            _, ts, key, core, task, tag, ncols, nrows, nbytes, build_ms, est_cost, est_rows, est_width = row[:13]
            ev.append({"kind": "P", "rejected_in_run": row[0] == "R", "ts": float(ts), "key": key, "task": task, "tag": int(tag), "nrows": int(nrows),
                       "nbytes": int(nbytes), "build_ms": float(build_ms), "est_cost": float(est_cost),
                       "est_rows": float(est_rows), "est_width": int(est_width)})
        elif row[0] in ("H", "E"):
            ev.append({"kind": row[0], "ts": float(row[1]), "key": row[2], "task": row[4] if len(row) > 4 else ""})
    return sorted(ev, key=lambda e: e["ts"])


def fit_costs(replay):
    per = [p for p in replay["per_statement"] if "axr" in p]
    st = [p for p in per if p["axr"]["planned_store"] > 0 and p["axr"]["planned_reuse"] == 0]
    rd = [p for p in per if p["axr"]["planned_reuse"] > 0 and p["axr"]["planned_store"] == 0]
    wb = sum(p["axr"]["bytes_written"] for p in st)
    rb = sum(p["axr"]["bytes_read"] for p in rd)
    c_write = max(0.0, sum(p["t_on"] - p["t_off_ref"] for p in st)) / max(1, wb)
    c_read = sum(p["t_on"] for p in rd) / max(1, rb)
    return c_write, c_read, sum(p["t_off_ref"] for p in per)


def simulate(events, meta, admit, budget, evict, c_write, c_read, keep=None):
    """admit(m): materialize at all (decided at planning, from estimates); keep(m): publish after the build (decided
    with the measured build time and size). A build that is not kept still pays its write cost."""
    cache = OrderedDict()  # key -> meta (LRU order: oldest first)
    used = gain = cost = 0.0
    hits = misses = stored = 0

    rejected = set()

    def insert(k):
        nonlocal used, cost, stored
        m = meta[k]
        if keep is not None and not keep(m):
            cost += c_write * m["nbytes"]
            rejected.add(k)
            return
        if m["nbytes"] > budget:
            return
        while used + m["nbytes"] > budget and cache:
            victim = evict(cache)
            used -= cache.pop(victim)["nbytes"]
        cache[k] = m
        used += m["nbytes"]
        cost += c_write * m["nbytes"]
        stored += 1

    for e in events:
        k = e["key"]
        if e["kind"] == "P":
            if admit(meta[k]):
                insert(k)
        elif e["kind"] == "H":
            m = meta.get(k)
            if m is None:
                continue
            if k in cache:
                cache.move_to_end(k)
                cache[k]["hits_sim"] = cache[k].get("hits_sim", 0) + 1
                gain += m["build_ms"] / 1000 - c_read * m["nbytes"]
                hits += 1
            else:
                misses += 1
                if admit(m) and k not in rejected:
                    insert(k)
    return {"net_s": gain - cost, "gain_s": gain, "write_cost_s": cost, "hits": hits, "misses": misses,
            "stored": stored}


def lru(cache):
    return next(iter(cache))


def benefit_density(cache):
    # evict the entry with the lowest (build time x (1 + hits so far)) per byte
    return min(cache, key=lambda k: cache[k]["build_ms"] * (1 + cache[k].get("hits_sim", 0)) / max(1, cache[k]["nbytes"]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("events")
    ap.add_argument("replay")
    a = ap.parse_args()
    events = load_events(a.events)
    meta = {}
    for e in events:
        if e["kind"] == "P":
            meta[e["key"]] = e
    replay = json.load(open(a.replay))
    c_write, c_read, off_total = fit_costs(replay)
    n_p = sum(1 for e in events if e["kind"] == "P")  # includes builds the run itself rejected
    n_h = sum(1 for e in events if e["kind"] == "H")
    same_task = sum(1 for e in events if e["kind"] == "H" and e["key"] in meta and e["task"] == meta[e["key"]]["task"])
    print(f"events: P={n_p} H={n_h} (same-task hits {same_task}/{n_h}); off_total={off_total:.1f}s; "
          f"c_write={c_write * 1e9:.2f}s/GB c_read={c_read * 1e9:.2f}s/GB")
    # who reuses whose result: task tags are "question/attempt"
    who = {"same attempt": 0, "same question, other attempt": 0, "other question": 0, "untagged": 0}
    for e in events:
        if e["kind"] != "H" or e["key"] not in meta:
            continue
        a, b = meta[e["key"]]["task"], e["task"]
        if "/" not in a or "/" not in b:
            who["untagged"] += 1
        elif a == b:
            who["same attempt"] += 1
        elif a.split("/")[0] == b.split("/")[0]:
            who["same question, other attempt"] += 1
        else:
            who["other question"] += 1
    print("hits by producer/consumer:", who)
    measured = off_total - sum(p["t_on"] for p in replay["per_statement"] if "axr" in p)
    print(f"measured saving of this run: {measured:.1f}s ({100 * measured / off_total:.1f}% of off)")
    GB = 2 ** 30
    est_bytes = lambda m: m["est_rows"] * (m["est_width"] + 24)  # noqa: E731
    policies = {
        "admit-all": lambda m: True,
        "est<=64MB": lambda m: est_bytes(m) <= 64 * 2**20,
        "est<=256MB": lambda m: est_bytes(m) <= 256 * 2**20,
        "density>=1e-3": lambda m: m["est_cost"] / max(1.0, est_bytes(m)) >= 1e-3,
        "density>=1e-2": lambda m: m["est_cost"] / max(1.0, est_bytes(m)) >= 1e-2,
        "est<=256MB & density>=1e-3": lambda m: est_bytes(m) <= 256 * 2**20 and m["est_cost"] / max(1.0, est_bytes(m)) >= 1e-3,
        "oracle(hit later)": None,  # filled below
    }
    hit_keys = {e["key"] for e in events if e["kind"] == "H"}
    policies["oracle(hit later)"] = lambda m: m["key"] in hit_keys
    keeps = {name: None for name in policies}
    for ratio in (1.0, 2.0, 4.0):
        name = f"cost(density>=1e-3, keep>={ratio:g}x read)"
        policies[name] = lambda m: m["est_cost"] / max(1.0, est_bytes(m)) >= 1e-3
        keeps[name] = (lambda r: lambda m: m["build_ms"] / 1000 >= r * c_read * m["nbytes"])(ratio)
    print(f"{'policy':<30}{'budget':>8}{'evict':>16}{'net_s':>9}{'% off':>8}{'gain_s':>9}{'write_s':>9}{'hits':>6}{'stored':>8}")
    for name, adm in policies.items():
        for budget in (4 * GB, 24 * GB):
            for ev_name, ev in (("lru", lru), ("benefit-density", benefit_density)):
                r = simulate(events, meta, adm, budget, ev, c_write, c_read, keeps[name])
                print(f"{name:<30}{budget // GB:>6}GB{ev_name:>16}{r['net_s']:>9.1f}{100 * r['net_s'] / off_total:>7.1f}%"
                      f"{r['gain_s']:>9.1f}{r['write_cost_s']:>9.1f}{r['hits']:>6}{r['stored']:>8}")


if __name__ == "__main__":
    main()
