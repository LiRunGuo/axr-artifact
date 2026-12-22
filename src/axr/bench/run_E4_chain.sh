#!/usr/bin/env bash
# E4 (src/axr/bench/PLAN_E4.md): assert-build checks of the size cap, then the release build and the matrix.
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGA=/tmp/sigmod_pg16_assert
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
DS='postgresql://postgres@/tpcds?host=/tmp/sigmod_tpcds_sf10'
H='postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf10'
build() { (cd src/axr && make PG_CONFIG=$1/bin/pg_config clean >/dev/null && make PG_CONFIG=$1/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$1/bin/pg_config install >/dev/null); }

echo "== assert checks $(git log --oneline -1)"
build $PGA
D1=/tmp/sigmod_tpcds_sf1
$PGA/bin/pg_ctl -D $D1 -l $D1/logfile -w -o "-k $D1 -h '' -c shared_preload_libraries=axr" start >/dev/null
$PY src/axr/test/correctness.py --db_uri "postgresql://postgres@/tpcds?host=$D1" --run runs/agentdb_tpcds/SF10_N4 \
  --mode subplan --min_cost 0 --set axr.policy=all --set axr.evict=gdsf --set axr.max_entry_mb=16
$PGA/bin/pg_ctl -D $D1 -m fast stop >/dev/null
$PGA/bin/pg_ctl -D /tmp/sigmod_tpch_sf1 -o "-k /tmp/sigmod_tpch_sf1 -h '' -c shared_preload_libraries=axr" \
  -l /tmp/sigmod_tpch_sf1/logfile -w start >/dev/null
$PY src/axr/test/regress.py --db_uri 'postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf1'
$PY src/axr/test/inflight.py --db_uri 'postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf1'
$PGA/bin/pg_ctl -D /tmp/sigmod_tpch_sf1 -m fast stop >/dev/null

echo "== release build, both SF10 databases"
build $PGR
$PGR/bin/pg_ctl -D /tmp/sigmod_tpcds_sf10 -m fast restart -l /tmp/sigmod_tpcds_sf10/logfile -w >/dev/null
$PGR/bin/pg_ctl -D /tmp/sigmod_tpch_sf10 -m fast restart -l /tmp/sigmod_tpch_sf10/logfile -w >/dev/null
$PY src/axr/test/correctness.py --db_uri "$DS" --run runs/agentdb_tpcds/SF10_N4b --mode subplan --min_cost 100000 \
  --set axr.evict=gdsf --set axr.max_entry_mb=512

echo "== E4 matrix"
$PY src/axr/bench/run_E1.py --plan E4 --prefix E4 --workloads DS4 --configs C0,C6,C7 --db_uri "$DS"
$PY src/axr/bench/run_E1.py --plan E4 --prefix E4 --workloads DS4b --configs C0,C1,C6,C7 --db_uri "$DS"
$PY src/axr/bench/run_E1.py --plan E4 --prefix E4 --workloads N4 --configs C0,C6,C7 --db_uri "$H"
$PGR/bin/psql -h /tmp/sigmod_tpcds_sf10 -U postgres -d tpcds -Atc "select axr_reset()" >/dev/null
$PGR/bin/psql -h /tmp/sigmod_tpch_sf10 -U postgres -d tpch -Atc "select axr_reset()" >/dev/null
echo E4_MATRIX_DONE
