#!/usr/bin/env bash
# E7b (PLAN.md Amendment 2): wait for the E7 chain and for low server load, then rerun the E7 matrix (prefix E7b)
# and two sequential replays of H4o (C1 and C5 settings).
set -euo pipefail
cd "$(dirname "$0")/../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
D=/tmp/sigmod_tpch_sf10
P="$PGR/bin/psql -h $D -U postgres -v ON_ERROR_STOP=1 -q"
H="postgresql://postgres@/tpch?host=$D&options=-csearch_path%3Dshop%2Cpublic"
echo "== waiting for E7 chain $(date)"
until grep -q W3_E7_DONE runs/logs/e7_resume.log 2>/dev/null; do
  pgrep -f run_E7_resume.sh >/dev/null || { echo "E7 chain neither running nor done: abort"; exit 1; }
  sleep 120
done
echo "== waiting for load: 1-min and 15-min load < 20 at 3 consecutive checks, 10 min apart $(date)"
ok=0; t0=$(date +%s)
while [ $ok -lt 3 ]; do
  read l1 l5 l15 _ < /proc/loadavg
  if awk "BEGIN{exit !($l1 < 20 && $l15 < 20)}"; then ok=$((ok+1)); else ok=0; fi
  echo "  $(date +%H:%M) load $l1 $l5 $l15 ok=$ok"
  [ $ok -ge 3 ] && break
  [ $(( $(date +%s) - t0 )) -gt $((48*3600)) ] && { echo "LOAD_TIMEOUT: not started"; exit 3; }
  sleep 600
done
echo "== E7b $(git log --oneline -1) $(date)"
$P -d tpch -Atc "SELECT axr_reset()" >/dev/null
$PY src/axr/bench/run_E1.py --plan E7 --prefix E7b --workloads H4o --configs C0,C1,C1i,C5,C6 --db_uri "$H"
$P -d tpch -Atc "SELECT axr_reset()" >/dev/null
echo E7b_MATRIX_DONE
echo "== sequential H4o C1 settings $(date) load $(cut -d' ' -f1-3 /proc/loadavg)"
$PY src/axr/test/correctness.py --db_uri "$H" --run runs/agentdb_obf/SF10_N4 --mode stmt --min_cost 100000 \
  --set axr.evict=lru --set axr.max_entry_mb=0 --set axr.coverage=full --set axr.superset=off --set axr.policy=all
echo "== sequential H4o C5 settings $(date) load $(cut -d' ' -f1-3 /proc/loadavg)"
$PY src/axr/test/correctness.py --db_uri "$H" --run runs/agentdb_obf/SF10_N4 --mode subplan --min_cost 100000 \
  --set axr.evict=lru --set axr.max_entry_mb=0 --set axr.coverage=full --set axr.superset=on --set axr.policy=cost
$P -d tpch -Atc "SELECT axr_reset()" >/dev/null
echo "E7b_DONE $(date)"
