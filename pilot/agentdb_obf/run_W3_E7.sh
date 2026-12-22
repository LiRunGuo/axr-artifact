#!/usr/bin/env bash
# W3 / E7 (pilot/agentdb_obf/PLAN.md). Waits for E6 to finish (no DDL on the TPC-H database while E6 runs), then:
# views + role on TPC-H SF10, database renamed to 'shop' for the recording only, de-benchmarked recording H4o,
# rename back, recall check, sequential correctness pre-check (C6 settings), E7 matrix, event-log replay.
set -euo pipefail
cd "$(dirname "$0")/../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
D=/tmp/sigmod_tpch_sf10
P="$PGR/bin/psql -h $D -U postgres -v ON_ERROR_STOP=1 -q"
echo "== waiting for E6 $(date)"
until grep -q E6_CHAIN_DONE runs/logs/axr_E6.log 2>/dev/null; do
  pgrep -f run_E6_chain.sh >/dev/null || { echo "E6 neither running nor done: abort"; exit 1; }
  sleep 120
done
echo "== W3 $(git log --oneline -1) $(date)"
$PY pilot/agentdb_obf/mapping.py views | $P -d tpch
$PY pilot/agentdb_obf/mapping.py check "postgresql://postgres@/tpch?host=$D"
$P -d postgres -c "ALTER DATABASE tpch RENAME TO shop"
trap '$P -d postgres -c "ALTER DATABASE shop RENAME TO tpch" || true' EXIT
echo "== recording H4o $(date)"
$PY pilot/agentdb/agent.py --bench shop --schema shop --tasks pilot/agentdb_obf/tasks_obf.json \
  --gold runs/agentdb_tpch/gold_sf10.json --n_tasks 22 --attempts 4 --workers 4 --max_steps 15 --temperature 0.8 \
  --seed 0 --timeout_s 300 --db_uri "postgresql://analyst@/shop?host=$D" --out runs/agentdb_obf/SF10_N4
$P -d postgres -c "ALTER DATABASE shop RENAME TO tpch"
trap - EXIT
echo "== recall check (O1)"
$PY pilot/recall/recall_check.py --obf
H="postgresql://postgres@/tpch?host=$D&options=-csearch_path%3Dshop%2Cpublic"
echo "== H4o sequential correctness, C6 settings $(date)"
$PY src/axr/test/correctness.py --db_uri "$H" --run runs/agentdb_obf/SF10_N4 --mode subplan --min_cost 100000 \
  --set axr.evict=lru --set axr.max_entry_mb=0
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
