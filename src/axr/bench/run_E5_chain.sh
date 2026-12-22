#!/usr/bin/env bash
# E5 (src/axr/bench/PLAN_E5.md): final TPC-H measurement on the fixed build. Release build, TPC-H SF10 only (the
# TPC-DS server is stopped for the duration). Read-back micro-benchmark on the idle database, sequential
# correctness replay of N16 with the C6 settings (stops on any mismatch), then the E2 ladder (Amendment 1).
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
H='postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf10'
echo "== E5 $(git log --oneline -1)"
(cd src/axr && make PG_CONFIG=$PGR/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGR/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGR/bin/pg_config install >/dev/null)
$PGR/bin/pg_ctl -D /tmp/sigmod_tpcds_sf10 -m fast stop >/dev/null || true
$PGR/bin/pg_ctl -D /tmp/sigmod_tpch_sf10 -m fast restart -l /tmp/sigmod_tpch_sf10/logfile -w >/dev/null
echo "== read-back micro-benchmark"
$PY src/axr/bench/read_bench.py --db_uri "$H"
echo "== N16 sequential correctness, C6 settings (Amendment 1)"
$PY src/axr/test/correctness.py --db_uri "$H" --run runs/agentdb_tpch/SF10_N16 --mode subplan --min_cost 100000 \
  --set axr.evict=lru --set axr.max_entry_mb=0
echo "== E5 matrix"
$PY src/axr/bench/run_E1.py --plan E5 --prefix E5 --workloads N4,N16 --configs C0,C1,C2,C3,C4,C5,C6 --db_uri "$H"
$PGR/bin/psql -h /tmp/sigmod_tpch_sf10 -U postgres -d tpch -Atc "select axr_reset()" >/dev/null
echo E5_MATRIX_DONE
