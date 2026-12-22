#!/usr/bin/env bash
# E3 (pilot/agentdb_tpcds/PLAN.md, W2 on TPC-DS): sequential correctness replay + gap decomposition, then the
# concurrent replay matrix with E2's configs C0, C1, C4, C6 (3 repeats). Stops at the first failing step.
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
DS='postgresql://postgres@/tpcds?host=/tmp/sigmod_tpcds_sf10'
PY=.venv/bin/python
$PGR/bin/psql -h /tmp/sigmod_tpcds_sf10 -U postgres -d tpcds -Atc "CREATE EXTENSION IF NOT EXISTS axr" >/dev/null
# same AXR budget as the TPC-H database (E1/E2)
$PGR/bin/psql -h /tmp/sigmod_tpcds_sf10 -U postgres -d tpcds -Atc "ALTER SYSTEM SET axr.budget_mb = 24576" >/dev/null
$PGR/bin/psql -h /tmp/sigmod_tpcds_sf10 -U postgres -d tpcds -Atc "SELECT pg_reload_conf()" >/dev/null
$PGR/bin/psql -h /tmp/sigmod_tpcds_sf10 -U postgres -d tpcds -Atc "SHOW axr.budget_mb"
$PY src/axr/test/correctness.py --db_uri "$DS" --run runs/agentdb_tpcds/SF10_N4 --mode subplan --min_cost 100000
$PY src/axr/bench/run_E1.py --plan E2 --prefix E3 --workloads DS4 --configs C0,C1,C4,C6 --db_uri "$DS"
$PGR/bin/psql -h /tmp/sigmod_tpcds_sf10 -U postgres -d tpcds -Atc "select axr_reset()" >/dev/null
echo E3_CHAIN_DONE
