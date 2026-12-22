#!/usr/bin/env bash
# E6 (src/axr/bench/PLAN_E6.md): Part A, concurrent N4/N16 x {C0, C1, C1i, C6}; Part B, sequential replays S1-S5 on
# the final build. Release build, TPC-H SF10 only (the TPC-DS server is stopped). Stops at the first failure.
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
H='postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf10'
echo "== E6 $(git log --oneline -1)"
(cd src/axr && make PG_CONFIG=$PGR/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGR/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGR/bin/pg_config install >/dev/null)
$PGR/bin/pg_ctl -D /tmp/sigmod_tpcds_sf10 -m fast stop >/dev/null || true
$PGR/bin/pg_ctl -D /tmp/sigmod_tpch_sf10 -m fast restart -l /tmp/sigmod_tpch_sf10/logfile -w >/dev/null
echo "== Part A: E6 matrix"
$PY src/axr/bench/run_E1.py --plan E6 --prefix E6 --workloads N4,N16 --configs C0,C1,C1i,C6 --db_uri "$H"
$PGR/bin/psql -h /tmp/sigmod_tpch_sf10 -U postgres -d tpch -Atc "select axr_reset()" >/dev/null
echo E6_MATRIX_DONE
sequential() {  # label workload mode settings...
  local L=$1 W=$2 M=$3; shift 3
  echo "== Part B: $L"
  $PY src/axr/test/correctness.py --db_uri "$H" --run runs/agentdb_tpch/SF10_$W --mode $M --min_cost 100000 \
    --set axr.evict=lru --set axr.max_entry_mb=0 "$@"
}
C1=(--set axr.coverage=full --set axr.superset=off --set axr.policy=all)
C3=(--set axr.coverage=basic --set axr.superset=on --set axr.policy=all)
C5=(--set axr.coverage=full --set axr.superset=on --set axr.policy=cost)
sequential S1 N4 stmt "${C1[@]}"
sequential S2 N4 subplan "${C3[@]}"
sequential S3 N4 subplan "${C5[@]}"
sequential S4 N16 stmt "${C1[@]}"
sequential S5 N16 subplan "${C3[@]}"
$PGR/bin/psql -h /tmp/sigmod_tpch_sf10 -U postgres -d tpch -Atc "select axr_reset()" >/dev/null
echo E6_CHAIN_DONE
