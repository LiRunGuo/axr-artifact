#!/usr/bin/env python3
"""Build the TPC-H / TPC-DS databases of platform P2 (src/axr/bench/PLAN_E9.md) with the generators, DDL, indexes and
settings of the 4-server databases (pilot/agentdb_tpch/build_db.py, pilot/agentdb_tpcds/build_db.py), our PostgreSQL
build for initdb, and the locale of the 4-server clusters. Gold answers are not recomputed: the existing gold files
are used to check the new database instead (multisets of rows; queries whose gold run took > --gold_max_s skipped).

  build_dbs.py --bench tpch --sf 10 --pgdata /tmp/sigmod_tpch_sf10 --csvdir <dir> [--shop] [--validate]
  build_dbs.py --bench tpcds --sf 10 --pgdata /tmp/sigmod_tpcds_sf10 --csvdir <dir> --validate
Writes runs/platform2/build_<host>_<bench>_sf<SF>_<ts>.json.
"""
import argparse
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


tpch_build = _load("tpch_build", "pilot/agentdb_tpch/build_db.py")  # DDL, POST, TABLES, SETTINGS (TPC-H)
tpcds_build = _load("tpcds_build", "pilot/agentdb_tpcds/build_db.py")  # FACT, FACT_INDEX (TPC-DS)

assert tpch_build.SETTINGS == tpcds_build.SETTINGS
LOCALE = ["--encoding=UTF8", "--lc-collate=en_US.UTF-8",
          f"--lc-ctype={os.environ.get('AXR_LC_CTYPE', 'zh_CN.UTF-8')}",  # Yokota has no zh_CN locale: en_US.UTF-8
          "--lc-messages=en_US.UTF-8", "--lc-monetary=en_US.UTF-8", "--lc-numeric=en_US.UTF-8",
          "--lc-time=C.UTF-8"]  # as on 4-server


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", choices=["tpch", "tpcds"], required=True)
    ap.add_argument("--sf", type=float, required=True)
    ap.add_argument("--pgdata", required=True)
    ap.add_argument("--csvdir", required=True)
    ap.add_argument("--pg", default="/tmp/sigmod_pg16")
    ap.add_argument("--budget_mb", type=int, default=24576)
    ap.add_argument("--shop", action="store_true", help="tpch: H4o views and role (pilot/agentdb_obf/mapping.py)")
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--gold_max_s", type=float, default=60)
    a = ap.parse_args()
    import duckdb
    import psycopg2
    sf_tag = str(a.sf).rstrip("0").rstrip(".")
    db = a.bench
    log = {"host": socket.gethostname(), "bench": db, "sf": a.sf, "settings": tpch_build.SETTINGS,
           "budget_mb": a.budget_mb, "locale": LOCALE, "steps": {}}
    csv = Path(a.csvdir)
    csv.mkdir(parents=True, exist_ok=True)

    t = time.time()
    con = duckdb.connect()
    con.sql(f"INSTALL {db}; LOAD {db};")
    if db == "tpch":
        tables = tpch_build.TABLES
        if not all((csv / f"{tb}.csv").exists() for tb in tables):
            con.sql(f"CALL dbgen(sf={a.sf})")
    else:
        con.sql(f"CALL dsdgen(sf={a.sf})")
        tables = [r[0] for r in con.sql("SHOW TABLES").fetchall()]
        schema = {tb: con.sql(f"DESCRIBE {tb}").fetchall() for tb in tables}
    for tb in tables:
        if not (csv / f"{tb}.csv").exists():
            con.sql(f"COPY {tb} TO '{csv / (tb + '.csv')}' (HEADER false, DELIMITER '|')")
    log["duckdb"] = duckdb.__version__
    log["steps"]["generate_s"] = round(time.time() - t, 1)
    con.close()

    pg, pgdata = Path(a.pg) / "bin", Path(a.pgdata)
    if not (pgdata / "PG_VERSION").exists():
        subprocess.run([str(pg / "initdb"), "-D", str(pgdata), "-U", "postgres", "--auth=trust", *LOCALE], check=True,
                       capture_output=True)
        with open(pgdata / "postgresql.auto.conf", "a") as f:
            for k, v in {**tpch_build.SETTINGS, "axr.budget_mb": str(a.budget_mb), "axr.event_log": "off"}.items():
                f.write(f"{k} = '{v}'\n")
    subprocess.run([str(pg / "pg_ctl"), "-D", str(pgdata), "-l", str(pgdata / "logfile"), "-w", "-o",
                    f"-k {pgdata} -h '' -c shared_preload_libraries=axr", "start"], check=True, capture_output=True)
    c0 = psycopg2.connect(f"postgresql://postgres@/postgres?host={pgdata}")
    c0.autocommit = True
    c0.cursor().execute(f"DROP DATABASE IF EXISTS {db}")
    c0.cursor().execute(f"CREATE DATABASE {db}")
    c0.close()
    conn = psycopg2.connect(f"postgresql://postgres@/{db}?host={pgdata}")
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("CREATE EXTENSION IF NOT EXISTS axr")
    if db == "tpch":
        cur.execute(tpch_build.DDL)
        post = [tpch_build.POST]
    else:
        ddl, post = [], []
        for tb, cols in schema.items():
            ddl.append(f"CREATE TABLE {tb} ({', '.join(f'{c[0]} {c[1]}' for c in cols)});")
            names = [c[0] for c in cols]
            if tb in tpcds_build.FACT:
                post += [f"CREATE INDEX ON {tb}({n});" for n in names if n.endswith(tpcds_build.FACT_INDEX)]
            else:
                post.append(f"ALTER TABLE {tb} ADD PRIMARY KEY ({names[0]});")
        cur.execute("\n".join(ddl))
        post.append("ANALYZE;")
    t = time.time()
    for tb in tables:
        cur.execute(f"COPY {tb} FROM '{csv / (tb + '.csv')}' WITH (FORMAT csv, DELIMITER '|')")
    log["steps"]["copy_s"] = round(time.time() - t, 1)
    t = time.time()
    for s in post:
        cur.execute(s)
    log["steps"]["index_analyze_s"] = round(time.time() - t, 1)
    cur.execute(f"SELECT pg_size_pretty(pg_database_size('{db}')), "
                "(SELECT datcollate || '/' || datctype FROM pg_database WHERE datname = current_database())")
    log["db_size"], log["db_locale"] = cur.fetchone()
    log["rows"] = {}
    for tb in tables:
        cur.execute(f"SELECT count(*) FROM {tb}")
        log["rows"][tb] = cur.fetchone()[0]
    if a.shop:
        sql = subprocess.run([sys.executable, str(ROOT / "pilot/agentdb_obf/mapping.py"), "views"], check=True,
                             capture_output=True, text=True).stdout
        cur.execute(sql)
        subprocess.run([sys.executable, str(ROOT / "pilot/agentdb_obf/mapping.py"), "check",
                        f"postgresql://postgres@/{db}?host={pgdata}"], check=True)
        log["shop_views"] = True

    if a.validate:
        gold = json.load(open(ROOT / f"runs/agentdb_{db}/gold_sf{sf_tag}.json"))
        res = {"same": [], "differ": [], "skipped": [], "error": []}
        cur.execute("SET statement_timeout = '600s'")
        for g in gold:
            if "rows" not in g or (g.get("times_s") or [1e9])[-1] > a.gold_max_s:
                res["skipped"].append(g["query_nr"])
                continue
            try:
                cur.execute(g["sql"])
                rows = [[str(v) for v in r] for r in cur.fetchall()]
            except Exception as e:  # noqa: BLE001
                res["error"].append([g["query_nr"], str(e).splitlines()[0][:200]])
                continue
            same = Counter(map(tuple, rows)) == Counter(map(tuple, g["rows"]))
            res["same" if same else "differ"].append(g["query_nr"])
            print(g["query_nr"], "same" if same else "DIFFER", flush=True)
        log["validation"] = res
    out = ROOT / "runs/platform2"
    out.mkdir(parents=True, exist_ok=True)
    f = out / f"build_{log['host']}_{db}_sf{sf_tag}_{time.strftime('%Y%m%d_%H%M%S')}.json"
    json.dump(log, open(f, "w"), indent=1)
    v = log.get("validation", {})
    print(json.dumps({"out": str(f), "db_size": log["db_size"], "locale": log["db_locale"], "steps": log["steps"],
                      **{k: len(x) for k, x in v.items()}, "differ": v.get("differ"), "error": v.get("error")}))
    if v.get("differ") or v.get("error"):
        sys.exit(2)


if __name__ == "__main__":
    main()
