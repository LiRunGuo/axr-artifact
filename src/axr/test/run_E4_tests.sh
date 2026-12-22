#!/usr/bin/env bash
# Correctness of the E4 code (WindowAgg/grouping sets/Group/BitmapAnd-Or coverage, ghost entries, GDSF eviction)
# on the assert build: TPC-DS SF1 (99 official queries off/store/reuse; agent-trace replay with a small budget so
# that evictions and ghosts happen, LRU and GDSF) and TPC-H SF1 regression. Stops at the first failure.
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGA=/tmp/sigmod_pg16_assert
PY=.venv/bin/python
DS1=/tmp/sigmod_tpcds_sf1
H1='postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf1'
U="postgresql://postgres@/tpcds?host=$DS1"
echo "== build assert $(git log --oneline -1)"
if [ "${1:-}" = "--tpch-only" ]; then SKIP_DS=1; else SKIP_DS=0; fi
(cd src/axr && make PG_CONFIG=$PGA/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGA/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGA/bin/pg_config install >/dev/null)
if [ $SKIP_DS = 1 ]; then :; elif [ ! -d $DS1 ]; then
  $PY pilot/agentdb_tpcds/build_db.py --sf 1 --pgdata $DS1 --csvdir /tmp/sigmod_tpcds_csv_sf1 --pg $PGA \
    --timeout_s 120 | tail -1
  rm -rf /tmp/sigmod_tpcds_csv_sf1
else
  $PGA/bin/pg_ctl -D $DS1 -l $DS1/logfile -w -o "-k $DS1 -h '' -c shared_preload_libraries=axr" restart >/dev/null
fi
if [ $SKIP_DS = 0 ]; then
echo "== TPC-DS SF1: official queries"
$PY src/axr/test/tpch_gold.py --db_uri "$U" --gold runs/agentdb_tpcds/gold_sf1.json --min_cost 0 --set axr.policy=all
echo "== TPC-DS SF1: agent replay, budget 256 MB, LRU then GDSF"
$PGA/bin/psql -h $DS1 -U postgres -d tpcds -Atc "ALTER SYSTEM SET axr.budget_mb = 256" >/dev/null
$PGA/bin/psql -h $DS1 -U postgres -d tpcds -Atc "SELECT pg_reload_conf()" >/dev/null
$PY src/axr/test/correctness.py --db_uri "$U" --run runs/agentdb_tpcds/SF10_N4 --mode subplan --min_cost 0 \
  --set axr.policy=all
$PY src/axr/test/correctness.py --db_uri "$U" --run runs/agentdb_tpcds/SF10_N4 --mode subplan --min_cost 0 \
  --set axr.policy=all --set axr.evict=gdsf
$PGA/bin/pg_ctl -D $DS1 -m fast stop >/dev/null
fi
echo "== TPC-H SF1 regression"
$PGA/bin/pg_ctl -D /tmp/sigmod_tpch_sf1 -m fast stop >/dev/null 2>&1 || true
$PGA/bin/pg_ctl -D /tmp/sigmod_tpch_sf1 -o "-k /tmp/sigmod_tpch_sf1 -h '' -c shared_preload_libraries=axr" \
  -l /tmp/sigmod_tpch_sf1/logfile -w start >/dev/null
$PY src/axr/test/regress.py --db_uri "$H1"
$PY src/axr/test/tpch_gold.py --db_uri "$H1" --min_cost 0 --set axr.policy=all
$PY src/axr/test/correctness.py --db_uri "$H1" --run runs/agentdb_tpch/SF1_N4 --mode subplan --min_cost 0 \
  --set axr.policy=all
$PY src/axr/test/inflight.py --db_uri "$H1"
$PGA/bin/pg_ctl -D /tmp/sigmod_tpch_sf1 -m fast stop >/dev/null
echo E4_TESTS_DONE
