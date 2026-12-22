#!/usr/bin/env bash
# E4 step 1: collect admission/eviction traces with ghost hits (release build, sequential replays, admit-all,
# 24 GB budget, LRU) on TPC-DS SF10 (DS4) and TPC-H SF10 (N4), then simulate policies (policy_sim2.py).
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
(cd src/axr && make PG_CONFIG=$PGR/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGR/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGR/bin/pg_config install >/dev/null)
trace() {  # pgdata db run tag
  local D=$1 DB=$2 RUN=$3 TAG=$4
  $PGR/bin/pg_ctl -D $D -m fast restart -l $D/logfile -w >/dev/null
  $PGR/bin/psql -h $D -U postgres -d $DB -Atc "ALTER SYSTEM SET axr.event_log = on" >/dev/null
  $PGR/bin/psql -h $D -U postgres -d $DB -Atc "SELECT pg_reload_conf()" >/dev/null
  rm -f $D/axr_events.csv
  $PY src/axr/test/correctness.py --db_uri "postgresql://postgres@/$DB?host=$D" --run $RUN --mode subplan \
    --min_cost 100000 --set axr.policy=all --set axr.evict=lru
  cp $D/axr_events.csv runs/axr_tests/events_e4_$TAG.csv
  $PY src/axr/bench/policy_sim2.py runs/axr_tests/events_e4_$TAG.csv "$(ls -t runs/axr_tests/correctness_*.json | head -1)"
  $PGR/bin/psql -h $D -U postgres -d $DB -Atc "SELECT axr_reset()" >/dev/null
  $PGR/bin/psql -h $D -U postgres -d $DB -Atc "ALTER SYSTEM SET axr.event_log = off" >/dev/null
  $PGR/bin/psql -h $D -U postgres -d $DB -Atc "SELECT pg_reload_conf()" >/dev/null
}
trace /tmp/sigmod_tpcds_sf10 tpcds runs/agentdb_tpcds/SF10_N4 ds4
trace /tmp/sigmod_tpch_sf10 tpch runs/agentdb_tpch/SF10_N4 n4
echo E4_TRACE_DONE
