"""Local PostgreSQL (via pgserver) holding BIRD mini-dev. Data dir is under data/ (git-ignored)."""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PGDATA = ROOT / "data" / "pg" / "bird"
DUMP = ROOT / "data/datasets/bird/minidev/MINIDEV_postgresql/BIRD_dev.sql"


def server():
    import pgserver
    PGDATA.parent.mkdir(parents=True, exist_ok=True)
    return pgserver.get_server(str(PGDATA), cleanup_mode=None)  # keep running across processes


def uri(db="bird"):
    base = server().get_uri()  # postgresql://postgres:@/postgres?host=<socket dir>
    return base.replace("/postgres?", f"/{db}?")


def load():
    import time
    from pgserver._commands import POSTGRES_BIN_PATH
    srv = server()
    srv.psql("DO $$BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='xiaolongli') THEN CREATE ROLE xiaolongli; END IF; END$$;")
    if "bird" not in srv.psql("SELECT datname FROM pg_database;"):
        srv.psql("CREATE DATABASE bird;")
    t = time.time()
    p = subprocess.run([str(Path(POSTGRES_BIN_PATH) / "psql"), uri("bird"), "-q", "-f", str(DUMP)],
                       capture_output=True, text=True)
    print("load seconds", round(time.time() - t, 1), "stderr lines", len(p.stderr.splitlines()))
    print(p.stderr[-1500:])
    import psycopg2
    with psycopg2.connect(uri("bird")) as c, c.cursor() as cur:
        cur.execute("ANALYZE;")
        cur.execute("SELECT count(*), pg_size_pretty(sum(pg_total_relation_size(c.oid))) FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='r'")
        print("tables, total size:", cur.fetchone())


if __name__ == "__main__":
    load()
