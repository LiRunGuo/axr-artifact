#!/usr/bin/env bash
# E2 (PLAN_E2.md) end to end on the server: SF1 assert-build checks of the final code (both coverage levels),
# then the SF10 release build: sequential correctness replay + gap decomposition, then the E2 matrix.
# Stops at the first failing step (correctness.py / tpch_gold.py exit non-zero on any mismatch).
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGA=/tmp/sigmod_pg16_assert
PGR=/tmp/sigmod_pg16
SF1='postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf1'
SF10='postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf10'
PY=.venv/bin/python

build() { (cd src/axr && make PG_CONFIG=$1/bin/pg_config clean >/dev/null && make PG_CONFIG=$1/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$1/bin/pg_config install >/dev/null); }

echo "== SF1 assert build: $(git log --oneline -1)"
build $PGA
$PGA/bin/pg_ctl -D /tmp/sigmod_tpch_sf1 -m fast stop >/dev/null 2>&1 || true
$PGA/bin/pg_ctl -D /tmp/sigmod_tpch_sf1 -o "-k /tmp/sigmod_tpch_sf1 -h '' -c shared_preload_libraries=axr" \
  -l /tmp/sigmod_tpch_sf1/logfile -w start >/dev/null
$PY src/axr/test/tpch_gold.py --db_uri "$SF1" --min_cost 0 --set axr.policy=all
$PY src/axr/test/tpch_gold.py --db_uri "$SF1" --min_cost 0 --set axr.policy=all --set axr.coverage=basic
$PY src/axr/test/correctness.py --db_uri "$SF1" --run runs/agentdb_tpch/SF1_N4 --mode subplan --min_cost 0 \
  --set axr.policy=all --set axr.coverage=basic
$PY src/axr/test/correctness.py --db_uri "$SF1" --run runs/agentdb_tpch/SF1_N4 --mode stmt --min_cost 0 \
  --set axr.policy=all
$PGA/bin/pg_ctl -D /tmp/sigmod_tpch_sf1 -m fast stop >/dev/null

echo "== SF10 release build"
build $PGR
$PGR/bin/pg_ctl -D /tmp/sigmod_tpch_sf10 -m fast restart -l /tmp/sigmod_tpch_sf10/logfile -w >/dev/null
$PY src/axr/test/correctness.py --db_uri "$SF10" --run runs/agentdb_tpch/SF10_N4 --mode subplan --min_cost 100000
$PY src/axr/bench/gap.py
$PY src/axr/bench/run_E1.py --plan E2 --prefix E2 --db_uri "$SF10"
$PGR/bin/psql -h /tmp/sigmod_tpch_sf10 -U postgres -d tpch -Atc "select axr_reset()" >/dev/null
echo E2_CHAIN_DONE
