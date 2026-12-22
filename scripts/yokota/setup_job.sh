#!/bin/bash
#YBATCH -r threadripper-3960x_8
#SBATCH -N 1
#SBATCH -J sigmod-setup
#SBATCH --time=06:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/setup_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/setup_%j.err
# One-off Yokota setup: PostgreSQL 16.6 + AXR into $PG, TPC-H SF10 (+H4o views) and TPC-DS SF10 databases built
# with pilot/platform2/build_dbs.py on the node-local SSD, validated against the gold answers, then archived to
# $SIGMOD_DATA/pgdata/*.tar.zst so that every experiment job starts from byte-identical data and statistics.
set -euo pipefail
source $HOME/workspace/sigmod/scripts/yokota/env.sh
cd $SIGMOD_CODE
echo "== $(hostname) $(git log --oneline -1) $(date) nproc $(nproc)"; free -g | head -2
# the paper's databases were generated with DuckDB 1.5.5 (pilot/agentdb_tpcds/PLAN.md); 2.0.1 generates other text
$PY -c "import duckdb, sys; print('duckdb', duckdb.__version__); sys.exit(duckdb.__version__ != '1.5.5')" || exit 1
mkdir -p $SIGMOD_LOCAL/pg_src; cp -n $SIGMOD_ROOT/src/pg/postgresql-16.6.tar.bz2 $SIGMOD_LOCAL/pg_src/ 2>/dev/null || true
if [ ! -x $PG/bin/postgres ]; then
  PG_SRC_DIR=$SIGMOD_LOCAL/pg_src scripts/build_pg.sh $PG release
fi
$PG/bin/pg_config --version
B=$SIGMOD_LOCAL/axr_build; rm -rf "$B"; cp -r src/axr "$B"
(cd "$B" && make PG_CONFIG=$PG/bin/pg_config clean >/dev/null && make PG_CONFIG=$PG/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PG/bin/pg_config install >/dev/null)
sha256sum $($PG/bin/pg_config --pkglibdir)/axr.so
ln -sfn $PG /tmp/sigmod_pg16
for db in tpch_sf10 tpcds_sf10; do
  mkdir -p $SIGMOD_LOCAL/$db; ln -sfn $SIGMOD_LOCAL/$db /tmp/sigmod_$db
done
$PY pilot/platform2/build_dbs.py --bench tpch --sf 10 --pgdata /tmp/sigmod_tpch_sf10 \
  --csvdir $SIGMOD_LOCAL/csv_tpch_sf10 --shop --validate || echo "TPCH_BUILD_EXIT $?"
$PG/bin/pg_ctl -D /tmp/sigmod_tpch_sf10 -w stop || true
$PY pilot/platform2/build_dbs.py --bench tpcds --sf 10 --pgdata /tmp/sigmod_tpcds_sf10 \
  --csvdir $SIGMOD_LOCAL/csv_tpcds_sf10 --validate || echo "TPCDS_BUILD_EXIT $?"
$PG/bin/pg_ctl -D /tmp/sigmod_tpcds_sf10 -w stop || true
mkdir -p $SIGMOD_DATA/pgdata $SIGMOD_RUNS/platform_yokota
cp runs/platform2/build_$(hostname)_* $SIGMOD_RUNS/platform_yokota/ 2>/dev/null || true
for db in tpch_sf10 tpcds_sf10; do
  rm -f $SIGMOD_LOCAL/$db/postmaster.pid
  tar -C $SIGMOD_LOCAL -cf - $db | zstd -T16 -3 -q -o $SIGMOD_DATA/pgdata/$db.tar.zst -f
  ls -la $SIGMOD_DATA/pgdata/$db.tar.zst
done
du -sh $SIGMOD_LOCAL/* 2>/dev/null
echo "SETUP_DONE $(hostname) $(date)"
