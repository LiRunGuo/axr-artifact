#!/usr/bin/env bash
# E7 after PLAN.md Amendment 1: the steps of run_W3_E7.sh from the E7 matrix on (recording, recall check and the
# sequential pre-check already ran; the pre-check's only differences were the 2 EXPLAIN statements).
set -euo pipefail
cd "$(dirname "$0")/../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
D=/tmp/sigmod_tpch_sf10
P="$PGR/bin/psql -h $D -U postgres -v ON_ERROR_STOP=1 -q"
H="postgresql://postgres@/tpch?host=$D&options=-csearch_path%3Dshop%2Cpublic"
echo "== E7 resume $(git log --oneline -1) $(date)"
$P -d tpch -Atc "SELECT axr_reset()" >/dev/null
echo "== E7 matrix $(date)"
$PY src/axr/bench/run_E1.py --plan E7 --prefix E7 --workloads H4o --configs C0,C1,C1i,C5,C6 --db_uri "$H"
$P -d tpch -Atc "select axr_reset()" >/dev/null
echo E7_MATRIX_DONE
echo "== event-log replay H4o (admit all, LRU, no cap) $(date)"
$PGR/bin/pg_ctl -D $D -m fast restart -l $D/logfile -w >/dev/null
$P -d tpch -c "ALTER SYSTEM SET axr.event_log = on" -c "SELECT pg_reload_conf()" >/dev/null
rm -f $D/axr_events.csv
$PY src/axr/test/correctness.py --db_uri "$H" --run runs/agentdb_obf/SF10_N4 --mode subplan --min_cost 100000 \
  --set axr.policy=all --set axr.evict=lru --set axr.max_entry_mb=0
cp $D/axr_events.csv runs/axr_tests/events_e7_h4o.csv
$P -d tpch -Atc "SELECT axr_reset()" >/dev/null
$P -d tpch -c "ALTER SYSTEM SET axr.event_log = off" -c "SELECT pg_reload_conf()" >/dev/null
echo "W3_E7_DONE $(date)"
