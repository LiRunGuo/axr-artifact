#!/usr/bin/env python3
"""Build a TPC-H database in a local PostgreSQL (pgserver binaries) and compute gold answers.

  python build_db.py --sf 10 --pgdata /tmp/sigmod_tpch_sf10 --csvdir /tmp/sigmod_tpch_csv_sf10

Steps: DuckDB `tpch` dbgen -> '|' CSV -> initdb + settings (PLAN.md) -> DDL -> server-side COPY -> PK/FK indexes ->
ANALYZE -> run DuckDB's 22 official queries (validation parameters) on PG: timing + result rows (gold).
Writes runs/agentdb_tpch/build_sf<SF>_<ts>.json and runs/agentdb_tpch/gold_sf<SF>.json.
"""
import argparse
import json
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

DDL = """
CREATE TABLE region   (r_regionkey INTEGER PRIMARY KEY, r_name CHAR(25), r_comment VARCHAR(152));
CREATE TABLE nation   (n_nationkey INTEGER PRIMARY KEY, n_name CHAR(25), n_regionkey INTEGER, n_comment VARCHAR(152));
CREATE TABLE part     (p_partkey INTEGER PRIMARY KEY, p_name VARCHAR(55), p_mfgr CHAR(25), p_brand CHAR(10),
                       p_type VARCHAR(25), p_size INTEGER, p_container CHAR(10), p_retailprice DECIMAL(15,2),
                       p_comment VARCHAR(23));
CREATE TABLE supplier (s_suppkey INTEGER PRIMARY KEY, s_name CHAR(25), s_address VARCHAR(40), s_nationkey INTEGER,
                       s_phone CHAR(15), s_acctbal DECIMAL(15,2), s_comment VARCHAR(101));
CREATE TABLE partsupp (ps_partkey INTEGER, ps_suppkey INTEGER, ps_availqty INTEGER, ps_supplycost DECIMAL(15,2),
                       ps_comment VARCHAR(199), PRIMARY KEY (ps_partkey, ps_suppkey));
CREATE TABLE customer (c_custkey INTEGER PRIMARY KEY, c_name VARCHAR(25), c_address VARCHAR(40), c_nationkey INTEGER,
                       c_phone CHAR(15), c_acctbal DECIMAL(15,2), c_mktsegment CHAR(10), c_comment VARCHAR(117));
CREATE TABLE orders   (o_orderkey BIGINT PRIMARY KEY, o_custkey INTEGER, o_orderstatus CHAR(1),
                       o_totalprice DECIMAL(15,2), o_orderdate DATE, o_orderpriority CHAR(15), o_clerk CHAR(15),
                       o_shippriority INTEGER, o_comment VARCHAR(79));
CREATE TABLE lineitem (l_orderkey BIGINT, l_partkey INTEGER, l_suppkey INTEGER, l_linenumber INTEGER,
                       l_quantity DECIMAL(15,2), l_extendedprice DECIMAL(15,2), l_discount DECIMAL(15,2),
                       l_tax DECIMAL(15,2), l_returnflag CHAR(1), l_linestatus CHAR(1), l_shipdate DATE,
                       l_commitdate DATE, l_receiptdate DATE, l_shipinstruct CHAR(25), l_shipmode CHAR(10),
                       l_comment VARCHAR(44));
"""
POST = """
ALTER TABLE lineitem ADD PRIMARY KEY (l_orderkey, l_linenumber);
CREATE INDEX ON nation(n_regionkey); CREATE INDEX ON supplier(s_nationkey); CREATE INDEX ON customer(c_nationkey);
CREATE INDEX ON partsupp(ps_suppkey); CREATE INDEX ON orders(o_custkey); CREATE INDEX ON lineitem(l_partkey, l_suppkey);
CREATE INDEX ON lineitem(l_suppkey);
ANALYZE;
"""
TABLES = ["region", "nation", "part", "supplier", "partsupp", "customer", "orders", "lineitem"]
SETTINGS = {"shared_buffers": "32GB", "work_mem": "256MB", "maintenance_work_mem": "4GB",
            "effective_cache_size": "64GB", "max_parallel_workers_per_gather": "4", "jit": "off",
            "max_wal_size": "16GB", "checkpoint_timeout": "30min"}


def pg_bin():
    from pgserver._commands import POSTGRES_BIN_PATH
    return Path(POSTGRES_BIN_PATH)


def socket_uri(pgdata, db="postgres"):
    return f"postgresql://postgres@/{db}?host={pgdata}"


def init_and_configure(pgdata):
    """pgserver only for initdb + first start; then ALTER SYSTEM, stop and start with pg_ctl.
    (Calling pgserver.get_server() again after an external restart hangs.)"""
    import pgserver
    srv = pgserver.get_server(str(pgdata), cleanup_mode=None)
    for k, v in SETTINGS.items():
        srv.psql(f"ALTER SYSTEM SET {k} = '{v}';")
    ctl = str(pg_bin() / "pg_ctl")
    subprocess.run([ctl, "-D", str(pgdata), "stop", "-m", "fast", "-w"], check=True, capture_output=True)
    subprocess.run([ctl, "-D", str(pgdata), "start", "-w", "-l", str(pgdata / "server.log"),
                    "-o", f"-k {pgdata} -h ''"], check=True, capture_output=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sf", type=float, required=True)
    ap.add_argument("--pgdata", required=True)
    ap.add_argument("--csvdir", required=True)
    a = ap.parse_args()
    import duckdb
    import psycopg2
    sf_tag = str(a.sf).rstrip("0").rstrip(".")
    log = {"sf": a.sf, "settings": SETTINGS, "steps": {}}
    csv = Path(a.csvdir)
    csv.mkdir(parents=True, exist_ok=True)

    t = time.time()
    con = duckdb.connect()
    con.sql("INSTALL tpch; LOAD tpch;")
    if not all((csv / (tb + ".csv")).exists() for tb in TABLES):  # reuse an earlier export of the same SF
        con.sql(f"CALL dbgen(sf={a.sf})")
        for tb in TABLES:
            con.sql(f"COPY {tb} TO '{csv / (tb + '.csv')}' (HEADER false, DELIMITER '|')")
    queries = con.sql("SELECT query_nr, query FROM tpch_queries() ORDER BY query_nr").fetchall()
    log["steps"]["dbgen_export_s"] = round(time.time() - t, 1)

    pgdata = Path(a.pgdata)
    pgdata.parent.mkdir(parents=True, exist_ok=True)
    init_and_configure(pgdata)
    c0 = psycopg2.connect(socket_uri(pgdata))
    c0.autocommit = True
    c0.cursor().execute("DROP DATABASE IF EXISTS tpch")
    c0.cursor().execute("CREATE DATABASE tpch")
    c0.close()
    conn = psycopg2.connect(socket_uri(pgdata, "tpch"))
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SHOW shared_buffers")
    log["shared_buffers_effective"] = cur.fetchone()[0]
    cur.execute(DDL)
    t = time.time()
    for tb in TABLES:
        cur.execute(f"COPY {tb} FROM '{csv / (tb + '.csv')}' WITH (FORMAT csv, DELIMITER '|')")
    log["steps"]["copy_s"] = round(time.time() - t, 1)
    t = time.time()
    cur.execute(POST)
    log["steps"]["index_analyze_s"] = round(time.time() - t, 1)
    cur.execute("SELECT pg_size_pretty(pg_database_size('tpch'))")
    log["db_size"] = cur.fetchone()[0]

    gold = []
    cur.execute("SET statement_timeout = '600s'")
    for nr, q in queries:
        rec = {"query_nr": nr, "sql": q}
        try:
            times = []
            for rep in range(2):  # 1st run warms the cache; repeat only if it was fast (< 30 s)
                t = time.perf_counter()
                cur.execute(q)
                rows = cur.fetchall()
                times.append(round(time.perf_counter() - t, 3))
                if times[-1] >= 30:
                    break
            rec |= {"times_s": times, "n_rows": len(rows), "rows": [[str(v) for v in r] for r in rows],
                    "cols": [d[0] for d in cur.description]}
        except Exception as e:
            rec["error"] = str(e).splitlines()[0][:300]
        gold.append(rec)
        print(nr, rec.get("times_s"), rec.get("n_rows"), rec.get("error", ""), flush=True)
    out = ROOT / "runs/agentdb_tpch"
    out.mkdir(parents=True, exist_ok=True)
    json.dump(gold, open(out / f"gold_sf{sf_tag}.json", "w"))
    log["pg_uri"] = "postgresql://postgres@/tpch?host=<pgdata>"
    log["gold_times_warm_s"] = {g["query_nr"]: (g.get("times_s") or [None])[-1] for g in gold}
    json.dump(log, open(out / f"build_sf{sf_tag}_{time.strftime('%Y%m%d_%H%M%S')}.json", "w"), indent=1)
    print(json.dumps({k: v for k, v in log.items() if k != "gold_times_warm_s"}))


if __name__ == "__main__":
    main()
