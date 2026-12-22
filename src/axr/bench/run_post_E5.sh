#!/usr/bin/env bash
# After E5 (decision log 2026-10-07): (1) assert-build test suite on the current code (write-consistency change),
# (2) release build: sequential N16 replay with C6 settings, compared statement by statement with E5's pre-check
# replay (old build) to show that read-only behaviour is unchanged, (3) event-log replays (admit-all, 24 GB, LRU)
# of N16 and DS4b for the reuse-source figure. Stops at the first failure.
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
echo "== assert suite $(git log --oneline -1)"
src/axr/test/run_E4_tests.sh
PGA=/tmp/sigmod_pg16_assert
$PGA/bin/pg_ctl -D /tmp/sigmod_tpch_sf1 -o "-k /tmp/sigmod_tpch_sf1 -h '' -c shared_preload_libraries=axr" \
  -l /tmp/sigmod_tpch_sf1/logfile -w start >/dev/null
$PY src/axr/test/writes.py --db_uri 'postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf1'
$PGA/bin/pg_ctl -D /tmp/sigmod_tpch_sf1 -m fast stop >/dev/null

echo "== release build"
(cd src/axr && make PG_CONFIG=$PGR/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGR/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGR/bin/pg_config install >/dev/null)
$PGR/bin/pg_ctl -D /tmp/sigmod_tpch_sf10 -m fast restart -l /tmp/sigmod_tpch_sf10/logfile -w >/dev/null
H='postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf10'
echo "== N16 sequential, C6 settings (new build)"
$PY src/axr/test/correctness.py --db_uri "$H" --run runs/agentdb_tpch/SF10_N16 --mode subplan --min_cost 100000 \
  --set axr.evict=lru --set axr.max_entry_mb=0

trace() {  # pgdata db run tag
  local D=$1 DB=$2 RUN=$3 TAG=$4
  $PGR/bin/pg_ctl -D $D -m fast restart -l $D/logfile -w >/dev/null
  $PGR/bin/psql -h $D -U postgres -d $DB -Atc "ALTER SYSTEM SET axr.event_log = on" >/dev/null
  $PGR/bin/psql -h $D -U postgres -d $DB -Atc "SELECT pg_reload_conf()" >/dev/null
  rm -f $D/axr_events.csv
  $PY src/axr/test/correctness.py --db_uri "postgresql://postgres@/$DB?host=$D" --run $RUN --mode subplan \
    --min_cost 100000 --set axr.policy=all --set axr.evict=lru --set axr.max_entry_mb=0
  cp $D/axr_events.csv runs/axr_tests/events_e5_$TAG.csv
  $PGR/bin/psql -h $D -U postgres -d $DB -Atc "SELECT axr_reset()" >/dev/null
  $PGR/bin/psql -h $D -U postgres -d $DB -Atc "ALTER SYSTEM SET axr.event_log = off" >/dev/null
  $PGR/bin/psql -h $D -U postgres -d $DB -Atc "SELECT pg_reload_conf()" >/dev/null
}
echo "== event-log replays"
trace /tmp/sigmod_tpch_sf10 tpch runs/agentdb_tpch/SF10_N16 n16
trace /tmp/sigmod_tpcds_sf10 tpcds runs/agentdb_tpcds/SF10_N4b ds4b
echo POST_E5_DONE
