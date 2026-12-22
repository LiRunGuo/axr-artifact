#!/usr/bin/env bash
# First SF10 numbers (release build): sequential replay of the C2 SF10_N4 statement sequence, each config compared
# statement-by-statement with axr.mode=off (correctness) and timed. Configs: stmt, subplan@1e5, subplan@1e6.
set -euo pipefail
cd "$(dirname "$0")/../../.."
U="postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf10"
for cfg in "stmt 0" "subplan 100000" "subplan 1000000"; do
  set -- $cfg
  echo "== mode=$1 min_cost=$2 $(date -u +%FT%TZ)"
  .venv/bin/python src/axr/test/correctness.py --db_uri "$U" --run runs/agentdb_tpch/SF10_N4 --mode "$1" --min_cost "$2" 2>&1 | tail -3
done
echo "== done $(date -u +%FT%TZ)"
