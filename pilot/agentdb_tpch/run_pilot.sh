#!/usr/bin/env bash
# Pilot C2 runs (pilot/agentdb_tpch/PLAN.md): SF10 N=4 (22 tasks), SF10 N=16 (8 seeded tasks), SF1 N=4 (contrast);
# at most 4 concurrent attempts; then isolated replay of up to 100 distinct SF10 statements.
set -euo pipefail
cd "$(dirname "$0")/../.."
U10="postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf10"
U1="postgresql://postgres@/tpch?host=/tmp/sigmod_tpch_sf1"
run() {  # sf n_tasks attempts uri
  echo "== SF$1 n_tasks=$2 attempts=$3 $(date -u +%FT%TZ)"
  .venv/bin/python pilot/agentdb/agent.py --bench tpch --db_uri "$4" --gold "runs/agentdb_tpch/gold_sf$1.json" \
    --timeout_s 300 --n_tasks "$2" --attempts "$3" --workers 4 --out "runs/agentdb_tpch/SF$1_N$3" 2>&1 | tail -1
}
run 10 22 4 "$U10"
run 10 8 16 "$U10"
run 1 22 4 "$U1"
echo "== replay $(date -u +%FT%TZ)"
.venv/bin/python pilot/agentdb_tpch/replay.py --db_uri "$U10" --runs runs/agentdb_tpch/SF10_N4 runs/agentdb_tpch/SF10_N16 \
  --sample 100 2>&1 | tail -3
echo "== done $(date -u +%FT%TZ)"
