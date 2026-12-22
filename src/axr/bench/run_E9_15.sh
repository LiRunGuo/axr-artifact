#!/usr/bin/env bash
# E9 Part D on 15-server (src/axr/bench/PLAN_E9.md): N4's recorded statements on TPC-H SF100.
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
T=/tmp/sigmod_tpch_sf100
until grep -q SETUP_DONE runs/logs/e9_setup_15.log 2>/dev/null; do
  pgrep -f "^bash pilot/platform2/setup_host.sh" >/dev/null || { echo "setup neither running nor done: abort"; exit 1; }
  sleep 120
done
$PGR/bin/pg_ctl -D $T -m fast stop >/dev/null 2>&1 || true
$PGR/bin/pg_ctl -D $T -o "-k $T -h '' -c shared_preload_libraries=axr" -l $T/logfile -w start >/dev/null
P="$PGR/bin/psql -h $T -U postgres -d tpch -v ON_ERROR_STOP=1 -Atqc"
echo "== E9 Part D $(hostname) $(git log --oneline -1) $(date) budget_mb=$($P 'SHOW axr.budget_mb') size=$($P "SELECT pg_size_pretty(pg_database_size('tpch'))") load $(cut -d' ' -f1-3 /proc/loadavg)"
$P "SELECT axr_reset()" >/dev/null
$PY src/axr/bench/run_E1.py --plan E7 --prefix E9sf --workloads N4 --configs C0,C1i,C6 --timeout_s 1800 \
  --db_uri "postgresql://postgres@/tpch?host=$T"
$P "SELECT axr_reset()" >/dev/null
echo "E9_15_DONE $(date)"
