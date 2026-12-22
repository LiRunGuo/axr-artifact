#!/usr/bin/env bash
# W2b (pilot/agentdb_tpcds/PLAN.md, Amendment 1): held-out TPC-DS task set, same protocol as W2.
set -euo pipefail
cd "$(dirname "$0")/../.."
URI="postgresql://postgres@/tpcds?host=/tmp/sigmod_tpcds_sf10"
.venv/bin/python pilot/agentdb_tpcds/make_tasks.py --gold runs/agentdb_tpcds/gold_sf10.json --max_s 120 --n 30 \
  --seed 1 --exclude runs/agentdb_tpcds/tasks_selection.json --tag _b
.venv/bin/python pilot/agentdb/agent.py --bench tpcds --db_uri "$URI" --gold runs/agentdb_tpcds/gold_sf10.json \
  --tasks data/datasets/tpcds/tasks_b.json --timeout_s 300 --n_tasks 30 --attempts 4 --workers 4 \
  --out runs/agentdb_tpcds/SF10_N4b 2>&1 | tail -1
echo W2B_DONE
