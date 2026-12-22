#!/usr/bin/env bash
# W2 (pilot/agentdb_tpcds/PLAN.md): build TPC-DS SF10 in PostgreSQL, generate tasks, run the agent (N = 4).
set -euo pipefail
cd "$(dirname "$0")/../.."
PGDATA=/tmp/sigmod_tpcds_sf10
CSV=/tmp/sigmod_tpcds_csv_sf10
URI="postgresql://postgres@/tpcds?host=$PGDATA"
echo "== build $(date -u +%FT%TZ)"
.venv/bin/python pilot/agentdb_tpcds/build_db.py --sf 10 --pgdata $PGDATA --csvdir $CSV --timeout_s 120
rm -rf $CSV
echo "== tasks $(date -u +%FT%TZ)"
.venv/bin/python pilot/agentdb_tpcds/make_tasks.py --gold runs/agentdb_tpcds/gold_sf10.json --max_s 120 --n 30
echo "== agent N=4 $(date -u +%FT%TZ)"
.venv/bin/python pilot/agentdb/agent.py --bench tpcds --db_uri "$URI" --gold runs/agentdb_tpcds/gold_sf10.json \
  --tasks data/datasets/tpcds/tasks.json --timeout_s 300 --n_tasks 30 --attempts 4 --workers 4 \
  --out runs/agentdb_tpcds/SF10_N4 2>&1 | tail -1
echo "== done $(date -u +%FT%TZ)"
