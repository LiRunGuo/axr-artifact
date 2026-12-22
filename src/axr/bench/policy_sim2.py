#!/usr/bin/env python3
"""Trace-driven admission/eviction simulation with ghost hits (E4).

Input: the event log of a sequential replay with admit-all (`axr.policy=all`, `axr.event_log=on`) and ghost
entries: P = result built (fields incl. bytes, build_ms, planner estimates), H = hit on a cached result,
G = request for a result that had been evicted ("ghost hit": a larger budget or another policy would have hit),
E = eviction, R = rejected (cost policy; absent under admit-all). The request stream of a key is its P events
(a build = the plan asked for it and nothing was cached) plus its H and G events, in time order.

Per policy (admission x eviction x budget): a request for a cached key gains build_ms - c_read*bytes; otherwise
it is a miss, and the result is built (its build time is paid anyway) and stored if admitted (write cost
c_write*bytes). Costs c_write/c_read are fitted from the replay as in policy_sim.py, but c_read only from
statements whose whole result came from one reuse (no parent work), to avoid the bias found on 2026-10-05.

  policy_sim2.py <events.csv> <correctness_*.json> [--budgets 4,24]
"""
import argparse
import csv
import json
from collections import defaultdict

GB = 2 ** 30


def load(path):
    ev, meta = [], {}
    for row in csv.reader(open(path)):
        k = row[0]
        if k in ("P", "R"):
            _, ts, key, core, task, tag, ncols, nrows, nbytes, build_ms, est_cost, est_rows, est_width = row[:13]
            m = {"key": key, "nbytes": int(nbytes), "build_ms": float(build_ms), "est_cost": float(est_cost),
                 "est_rows": float(est_rows), "est_width": int(est_width), "task": task}
            meta[key] = m
            ev.append(("req_build", float(ts), key, task))
        elif k in ("H", "G"):
            ev.append(("req" if k == "H" else "ghost", float(row[1]), row[2], row[4] if len(row) > 4 else ""))
    ev.sort(key=lambda e: e[1])
    return ev, meta


def fit_costs(replay):
    per = [p for p in replay["per_statement"] if "axr" in p]
    st = [p for p in per if p["axr"]["planned_store"] > 0 and p["axr"]["planned_reuse"] == 0]
    wb = sum(p["axr"]["bytes_written"] for p in st)
    c_write = max(0.0, sum(p["t_on"] - p["t_off_ref"] for p in st)) / max(1, wb)
    # read cost: statements answered by reuse alone (one reuse, nothing stored, result ~ the reused rows)
    rd = [p for p in per if p["axr"]["planned_reuse"] == 1 and p["axr"]["planned_store"] == 0
          and p["axr"]["bytes_read"] > 2 ** 20]
    c_read = sum(p["t_on"] for p in rd) / max(1, sum(p["axr"]["bytes_read"] for p in rd)) if rd else 1e-9
    return c_write, c_read, sum(p["t_off_ref"] for p in per)


def simulate(ev, meta, admit, evict, budget, c_write, c_read):
    cache, used, seen = {}, 0, defaultdict(int)  # key -> state dict
    clock_L, t = 0.0, 0
    gain = cost = 0.0
    hits = stores = 0

    def prio(k):
        m, c = meta[k], cache[k]
        return clock_L + (c["hits"] + 1) * m["build_ms"] / max(1, m["nbytes"])

    pending = set()  # a ghost hit is followed by the rebuild of the same request (a P event): not a new request
    for kind, ts, k, task in ev:
        m = meta.get(k)
        if m is None:
            continue
        if kind == "ghost":
            pending.add(k)
        elif kind == "req_build" and k in pending:
            pending.discard(k)
            continue
        t += 1
        seen[k] += 1
        if k in cache:
            c = cache[k]
            c["hits"] += 1
            c["last"] = t
            c["prio"] = prio(k)
            gain += m["build_ms"] / 1000 - c_read * m["nbytes"]
            hits += 1
            continue
        if not admit(m, seen[k]) or m["nbytes"] > budget:
            continue
        while used + m["nbytes"] > budget and cache:
            v = min(cache, key=(lambda x: cache[x]["last"]) if evict == "lru" else (lambda x: cache[x]["prio"]))
            if evict == "gdsf":
                clock_L = cache[v]["prio"]
            used -= meta[v]["nbytes"]
            del cache[v]
        cache[k] = {"hits": 0, "last": t, "prio": 0.0}
        cache[k]["prio"] = prio(k)
        used += m["nbytes"]
        cost += c_write * m["nbytes"]
        stores += 1
    return {"net_s": gain - cost, "gain_s": gain, "write_s": cost, "hits": hits, "stores": stores}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("events")
    ap.add_argument("replay")
    ap.add_argument("--budgets", default="4,24")
    a = ap.parse_args()
    ev, meta = load(a.events)
    c_write, c_read, off = fit_costs(json.load(open(a.replay)))
    n_req = sum(1 for e in ev if e[0] in ("req", "ghost"))
    print(f"keys {len(meta)}, builds {sum(1 for e in ev if e[0] == 'req_build')}, hits+ghost hits {n_req}; "
          f"off {off:.0f}s; c_write {c_write * GB:.2f}s/GB, c_read {c_read * GB:.2f}s/GB")
    eb = lambda m: m["est_rows"] * (m["est_width"] + 24)  # noqa: E731
    keep = lambda m: m["build_ms"] / 1000 >= 2 * c_read * m["nbytes"]  # noqa: E731
    adm = {
        "all": lambda m, n: True,
        "cost (density>=1e-3)": lambda m, n: m["est_cost"] / max(1, eb(m)) >= 1e-3,
        "cost + keep>=2x read": lambda m, n: m["est_cost"] / max(1, eb(m)) >= 1e-3 and keep(m),
        "size<=1GB": lambda m, n: m["nbytes"] <= GB,
        "size<=budget/8": None,
        "size<=1GB + cost": lambda m, n: m["nbytes"] <= GB and m["est_cost"] / max(1, eb(m)) >= 1e-3 and keep(m),
        "size<=512MB": lambda m, n: m["nbytes"] <= GB / 2,
        "size<=256MB": lambda m, n: m["nbytes"] <= GB / 4,
        "size<=2GB": lambda m, n: m["nbytes"] <= 2 * GB,
        "2nd request": lambda m, n: n >= 2,
        "2nd request + keep": lambda m, n: n >= 2 and keep(m),
    }
    print(f"{'admission':<24}{'budget':>7}{'evict':>6}{'net_s':>9}{'%off':>7}{'gain_s':>9}{'write_s':>9}"
          f"{'hits':>6}{'stores':>7}")
    res = {}
    for b in [float(x) * GB for x in a.budgets.split(",")]:
        for name, f in adm.items():
            if f is None:
                f = (lambda bb: lambda m, n: m["nbytes"] <= bb / 8)(b)
            for evn in ("lru", "gdsf"):
                r = simulate(ev, meta, f, evn, b, c_write, c_read)
                res[f"{name}|{b / GB:.0f}GB|{evn}"] = r
                print(f"{name:<24}{b / GB:>5.0f}GB{evn:>6}{r['net_s']:>9.1f}{100 * r['net_s'] / off:>6.1f}%"
                      f"{r['gain_s']:>9.1f}{r['write_s']:>9.1f}{r['hits']:>6}{r['stores']:>7}")
    # unlimited budget, admit all: the reuse that is there at all
    r = simulate(ev, meta, adm["all"], "lru", 1e18, c_write, c_read)
    print(f"{'all (unlimited budget)':<24}{'inf':>7}{'-':>6}{r['net_s']:>9.1f}{100 * r['net_s'] / off:>6.1f}%"
          f"{r['gain_s']:>9.1f}{r['write_s']:>9.1f}{r['hits']:>6}{r['stores']:>7}")
    res["all|inf"] = r
    json.dump({"c_write": c_write, "c_read": c_read, "off_s": off, "results": res},
              open(a.events.replace(".csv", "_sim2.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
