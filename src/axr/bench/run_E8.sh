#!/usr/bin/env bash
# E8 (src/axr/bench/PLAN_E8.md): after the E7b chain, wait for low server load, then DS4b x {C0, C1, C1i, C6}.
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
D=/tmp/sigmod_tpcds_sf10
DS="postgresql://postgres@/tpcds?host=$D"
echo "== waiting for E7b chain $(date)"
until grep -q E7b_DONE runs/logs/e7b.log 2>/dev/null; do
  pgrep -f run_E7b.sh >/dev/null || { echo "E7b chain neither running nor done: E8 not started"; exit 1; }
  sleep 300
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
if ! $PGR/bin/pg_isready -h $D -q; then
  $PGR/bin/pg_ctl -D $D -o "-k $D -h '' -c shared_preload_libraries=axr" -l $D/logfile -w start >/dev/null
fi
P="$PGR/bin/psql -h $D -U postgres -v ON_ERROR_STOP=1 -q -d tpcds -Atc"
echo "== E8 $(git log --oneline -1) $(date) budget_mb=$($P 'SHOW axr.budget_mb') event_log=$($P 'SHOW axr.event_log')"
$P "SELECT axr_reset()" >/dev/null
$PY src/axr/bench/run_E1.py --plan E6 --prefix E8 --workloads DS4b --configs C0,C1,C1i,C6 --db_uri "$DS"
$P "SELECT axr_reset()" >/dev/null
echo "E8_DONE $(date)"
