#!/usr/bin/env bash
# Pilot C runs (pilot/agentdb/PLAN.md): nested task sets, same seeded order: 100 tasks x N=4, first 30 x N=16, first 10 x N=50.
set -euo pipefail
cd "$(dirname "$0")/../.."
for cfg in "100 4" "30 16" "10 50"; do
  set -- $cfg
  echo "== n_tasks=$1 attempts=$2 $(date -u +%FT%TZ)"
  .venv/bin/python pilot/agentdb/agent.py --n_tasks "$1" --attempts "$2" --workers 16 --out "runs/agentdb/N$2" 2>&1 | tail -1
done
echo "== done $(date -u +%FT%TZ)"
