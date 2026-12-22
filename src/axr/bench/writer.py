#!/usr/bin/env python3
"""PLAN_E14.md Part H background writer: every --period seconds one committed transaction whose net effect on the data
is nil, so result digests must still equal those of runs without writes.
  unrelated: INSERT a row into agent_log, then DELETE it (agent_log is read by no workload; must exist beforehand)
  related:   UPDATE one row of --table to its current values (a real write: a new row version)
Reconnects after errors (the server is restarted between configurations). Runs until killed.

  writer.py --db_uri ... --mode unrelated|related [--table orders] [--period 10]
"""
import argparse
import json
import sys
import time

import psycopg2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db_uri", required=True)
    ap.add_argument("--mode", choices=["unrelated", "related"], required=True)
    ap.add_argument("--table", default="orders")
    ap.add_argument("--period", type=float, default=10.0)
    a = ap.parse_args()
    n = err = 0
    while True:
        t = time.time()
        try:
            c = psycopg2.connect(a.db_uri)
            cur = c.cursor()
            cur.execute("SET axr.mode = off")
            if a.mode == "unrelated":
                # agent_log must exist already (created once by the job script): a CREATE TABLE IF NOT EXISTS here
                # would be a utility statement every period, which clears every entry by design (PLAN_E14 Amd. 3)
                cur.execute("INSERT INTO agent_log VALUES (%s, 'step') RETURNING ctid", (n,))
                tid = cur.fetchone()[0]
                cur.execute("DELETE FROM agent_log WHERE ctid = %s", (tid,))
            else:
                cur.execute(f"SELECT ctid, * FROM {a.table} LIMIT 1")
                row = cur.fetchone()
                col = cur.description[1].name
                cur.execute(f"UPDATE {a.table} SET {col} = {col} WHERE ctid = %s", (row[0],))
            c.commit()
            c.close()
            n += 1
        except Exception as e:  # noqa: BLE001  (server restarts between configurations)
            err += 1
            print(json.dumps({"t": time.time(), "error": str(e).splitlines()[0][:200]}), flush=True)
        if n % 30 == 0:
            print(json.dumps({"t": time.time(), "commits": n, "errors": err}), flush=True)
        time.sleep(max(0.0, a.period - (time.time() - t)))


if __name__ == "__main__":
    sys.exit(main())
