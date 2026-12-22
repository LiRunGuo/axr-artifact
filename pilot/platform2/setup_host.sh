#!/usr/bin/env bash
# Platform P2 host setup (src/axr/bench/PLAN_E9.md): PostgreSQL 16.6 (release) + AXR built in a host-local copy of
# src/axr, then the databases named as arguments, on the local NVMe RAID with the /tmp paths that the scripts use.
#   setup_host.sh tpch10 tpcds10      (14-, 16-server)
#   setup_host.sh tpch100             (15-server)
set -euo pipefail
cd "$(dirname "$0")/../.."
PG=/tmp/sigmod_pg16
PY=.venv/bin/python
DATA=<data>/sigmod_db
mkdir -p "$DATA"
echo "== $(hostname) $(git log --oneline -1) $(date) load $(cut -d' ' -f1-3 /proc/loadavg)"
if [ ! -x $PG/bin/postgres ]; then
  scripts/build_pg.sh $PG release
fi
sha256sum /tmp/pg_src_16.6/postgresql-16.6.tar.bz2 || true
$PG/bin/pg_config --version --configure
B=/tmp/axr_build_$(hostname); rm -rf "$B"; cp -r src/axr "$B"
(cd "$B" && make PG_CONFIG=$PG/bin/pg_config clean >/dev/null && make PG_CONFIG=$PG/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PG/bin/pg_config install >/dev/null)
sha256sum $($PG/bin/pg_config --pkglibdir)/axr.so
link() { mkdir -p "$DATA/$1"; [ -L "/tmp/$2" ] || ln -s "$DATA/$1" "/tmp/$2"; }
for db in "$@"; do
  echo "== $db $(date)"
  case $db in
    tpch10)  link tpch_sf10 sigmod_tpch_sf10
             $PY pilot/platform2/build_dbs.py --bench tpch --sf 10 --pgdata /tmp/sigmod_tpch_sf10 \
               --csvdir "$DATA/csv_tpch_sf10" --shop --validate ;;
    tpcds10) link tpcds_sf10 sigmod_tpcds_sf10
             $PY pilot/platform2/build_dbs.py --bench tpcds --sf 10 --pgdata /tmp/sigmod_tpcds_sf10 \
               --csvdir "$DATA/csv_tpcds_sf10" --validate ;;
    tpch100) link tpch_sf100 sigmod_tpch_sf100
             $PY pilot/platform2/build_dbs.py --bench tpch --sf 100 --pgdata /tmp/sigmod_tpch_sf100 \
               --csvdir "$DATA/csv_tpch_sf100" --budget_mb 245760 ;;
    *) echo "unknown database $db"; exit 1 ;;
  esac
done
echo "SETUP_DONE $(hostname) $(date)"
