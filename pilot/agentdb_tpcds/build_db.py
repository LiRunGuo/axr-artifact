#!/usr/bin/env python3
"""Build a TPC-DS database in PostgreSQL (our source build, with AXR preloaded) and compute gold answers.

  build_db.py --sf 10 --pgdata /tmp/sigmod_tpcds_sf10 --csvdir /tmp/sigmod_tpcds_csv_sf10 --pg /tmp/sigmod_pg16

Steps: DuckDB `tpcds` dsdgen -> '|' CSV -> initdb + the same settings as the TPC-H database -> DDL generated from
DuckDB's schema (types map 1:1) -> COPY -> primary keys of dimension tables, indexes on the fact tables' date,
item and customer keys -> ANALYZE -> DuckDB's 99 TPC-DS queries on PostgreSQL (timeout 300 s): time + rows (gold).
Writes runs/agentdb_tpcds/build_sf<SF>_<ts>.json and runs/agentdb_tpcds/gold_sf<SF>.json.
"""
import argparse
import json
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = {"shared_buffers": "32GB", "work_mem": "256MB", "maintenance_work_mem": "4GB",
            "effective_cache_size": "64GB", "max_parallel_workers_per_gather": "4", "jit": "off",
            "max_wal_size": "16GB", "checkpoint_timeout": "30min"}
FACT = {"store_sales", "store_returns", "catalog_sales", "catalog_returns", "web_sales", "web_returns", "inventory"}
FACT_INDEX = ("date_sk", "item_sk", "customer_sk")  # suffixes of fact-table columns that get an index


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sf", type=float, required=True)
    ap.add_argument("--pgdata", required=True)
    ap.add_argument("--csvdir", required=True)
    ap.add_argument("--pg", default="/tmp/sigmod_pg16", help="PostgreSQL installation (bin/ inside)")
    ap.add_argument("--timeout_s", type=int, default=300)
    a = ap.parse_args()
    import duckdb
    import psycopg2
    sf_tag = str(a.sf).rstrip("0").rstrip(".")
    log = {"sf": a.sf, "settings": SETTINGS, "steps": {}}
    csv = Path(a.csvdir)
    csv.mkdir(parents=True, exist_ok=True)

    t = time.time()
    con = duckdb.connect()
    con.sql("INSTALL tpcds; LOAD tpcds;")
    con.sql(f"CALL dsdgen(sf={a.sf})")
    tables = [r[0] for r in con.sql("SHOW TABLES").fetchall()]
    schema = {tb: con.sql(f"DESCRIBE {tb}").fetchall() for tb in tables}
    for tb in tables:
        if not (csv / f"{tb}.csv").exists():
            con.sql(f"COPY {tb} TO '{csv / (tb + '.csv')}' (HEADER false, DELIMITER '|')")
    queries = con.sql("SELECT query_nr, query FROM tpcds_queries() ORDER BY query_nr").fetchall()
    log["steps"]["dsdgen_export_s"] = round(time.time() - t, 1)
    con.close()

    pg, pgdata = Path(a.pg) / "bin", Path(a.pgdata)
    if not pgdata.exists():
        subprocess.run([str(pg / "initdb"), "-D", str(pgdata), "-U", "postgres", "--auth=trust"], check=True,
                       capture_output=True)
        with open(pgdata / "postgresql.auto.conf", "a") as f:
            for k, v in SETTINGS.items():
                f.write(f"{k} = '{v}'\n")
    subprocess.run([str(pg / "pg_ctl"), "-D", str(pgdata), "-l", str(pgdata / "logfile"), "-w", "-o",
                    f"-k {pgdata} -h '' -c shared_preload_libraries=axr", "start"], check=True, capture_output=True)
    c0 = psycopg2.connect(f"postgresql://postgres@/postgres?host={pgdata}")
    c0.autocommit = True
    c0.cursor().execute("DROP DATABASE IF EXISTS tpcds")
    c0.cursor().execute("CREATE DATABASE tpcds")
    c0.close()
    conn = psycopg2.connect(f"postgresql://postgres@/tpcds?host={pgdata}")
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("CREATE EXTENSION IF NOT EXISTS axr")  # SQL functions axr_stats/axr_reset/axr_last (mode stays off)
    ddl, post = [], []
    for tb, cols in schema.items():
        ddl.append(f"CREATE TABLE {tb} ({', '.join(f'{c[0]} {c[1]}' for c in cols)});")
        names = [c[0] for c in cols]
        if tb in FACT:
            post += [f"CREATE INDEX ON {tb}({n});" for n in names if n.endswith(FACT_INDEX)]
        else:
            post.append(f"ALTER TABLE {tb} ADD PRIMARY KEY ({names[0]});")  # dimension: surrogate key first
    cur.execute("\n".join(ddl))
    t = time.time()
    for tb in tables:
        cur.execute(f"COPY {tb} FROM '{csv / (tb + '.csv')}' WITH (FORMAT csv, DELIMITER '|')")
    log["steps"]["copy_s"] = round(time.time() - t, 1)
    t = time.time()
    for s in post:
        cur.execute(s)
    cur.execute("ANALYZE")
    log["steps"]["index_analyze_s"] = round(time.time() - t, 1)
    log["indexes"] = post
    cur.execute("SELECT pg_size_pretty(pg_database_size('tpcds'))")
    log["db_size"] = cur.fetchone()[0]

    gold = []
    cur.execute(f"SET statement_timeout = '{a.timeout_s}s'")
    for nr, q in queries:
        rec = {"query_nr": nr, "sql": q}
        try:
            times = []
            for _ in range(2):  # 1st run warms the cache; repeat only if it was fast (< 30 s)
                t = time.perf_counter()
                cur.execute(q)
                rows = cur.fetchall()
                times.append(round(time.perf_counter() - t, 3))
                if times[-1] >= 30:
                    break
            rec |= {"times_s": times, "n_rows": len(rows), "rows": [[str(v) for v in r] for r in rows],
                    "cols": [d[0] for d in cur.description]}
        except Exception as e:  # noqa: BLE001
            rec["error"] = str(e).splitlines()[0][:300]
        gold.append(rec)
        print(nr, rec.get("times_s"), rec.get("n_rows"), rec.get("error", ""), flush=True)
    out = ROOT / "runs/agentdb_tpcds"
    out.mkdir(parents=True, exist_ok=True)
    json.dump(gold, open(out / f"gold_sf{sf_tag}.json", "w"))
    log["gold_times_warm_s"] = {g["query_nr"]: (g.get("times_s") or [None])[-1] for g in gold}
    log["gold_errors"] = {g["query_nr"]: g["error"] for g in gold if "error" in g}
    json.dump(log, open(out / f"build_sf{sf_tag}_{time.strftime('%Y%m%d_%H%M%S')}.json", "w"), indent=1)
    print(json.dumps({k: v for k, v in log.items() if k not in ("gold_times_warm_s", "indexes")}))


if __name__ == "__main__":
    main()
