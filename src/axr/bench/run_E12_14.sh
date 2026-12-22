#!/usr/bin/env bash
# PLAN_E12.md on 14-server (Amendment 0): DS4c questions, the DS4c and DS4cR2 recordings (flash), the DS4cR2 replays,
# then the DS4cPro recording if the balance allows, recall checks and the DS4cPro replays (C0, C1, C1i, C6; 3 blocks; E10 load gate). The final build is installed here
# since E11. The API key is read from ~/.deepseek_env (mode 600); it is never printed.   run_E12_14.sh
set -euo pipefail
cd "$(dirname "$0")/../../.."
PY=.venv/bin/python
S=/tmp/sigmod_tpcds_sf10
DS="postgresql://postgres@/tpcds?host=$S"
CUTOFF=$(date -d "2026-10-17 06:00" +%s)  # server time (CST)
log() { echo "== $* $(date '+%F %T') load $(cut -d' ' -f1-3 /proc/loadavg)"; }
wait_low() {
  local ok=0 t0=$(date +%s)
  while :; do
    read l1 l5 l15 _ < /proc/loadavg
    if awk "BEGIN{exit !($l1 < 32 && $l15 < 32)}"; then ok=$((ok+1)); else ok=0; fi
    echo "  $(date +%H:%M) load $l1 $l5 $l15 ok=$ok"
    [ $ok -ge 3 ] && return 0
    [ $(( $(date +%s) - t0 )) -gt $((12*3600)) ] && { log "LOAD_TIMEOUT"; exit 3; }
    sleep 600
  done
}
blocks() {  # $1 = workload, $2 = prefix, $3 = configs
  for b in 1 2 3; do
    [ $(date +%s) -ge $CUTOFF ] && { log "CUTOFF before $1 block $b"; return 0; }
    log "$1 block $b: waiting for low load"; wait_low; log "$1 block $b"
    $PY src/axr/bench/run_E1.py --plan E7 --prefix $2 --workloads $1 --configs $3 --blocks $b \
      $([ $b = 1 ] || echo --no_warmup) --db_uri "$DS"
  done
}
set +x; . ~/.deepseek_env; export DEEPSEEK_API_KEY
B0=$($PY pilot/platform2/balance.py)
log "E12 $(hostname) $(git log --oneline -1) balance_cny=$B0"
spent() { awk "BEGIN{print $B0 - $($PY pilot/platform2/balance.py)}"; }

log "DS4c questions"
$PY pilot/agentdb_tpcds/make_tasks.py --gold runs/agentdb_tpcds/gold_sf10.json --max_s 120 --n 30 --seed 2 \
  --exclude runs/agentdb_tpcds/tasks_selection.json,runs/agentdb_tpcds/tasks_selection_b.json --tag _c | tail -1

record() {  # $1 = name, $2 = model, $3 = output directory, $4 = minimum balance (CNY; Amendment 0)
  local bal; bal=$($PY pilot/platform2/balance.py)
  if awk "BEGIN{exit !($bal < $4)}"; then log "BUDGET_STOP: balance $bal CNY < $4, $1 not recorded"; return 0; fi
  log "recording $1 ($2), balance $bal CNY, spent so far $(spent) CNY"
  $PY pilot/agentdb/agent.py --bench tpcds --db_uri "$DS" --gold runs/agentdb_tpcds/gold_sf10.json \
    --tasks data/datasets/tpcds/tasks_c.json --timeout_s 300 --n_tasks 30 --attempts 4 --workers 4 \
    --max_steps 15 --temperature 0.8 --seed 0 --model $2 --out $3 | tail -1
  log "RECORDED $1, spent $(spent) CNY"
}
record DS4c deepseek-flash runs/agentdb_tpcds/SF10_N4c 2.2
record DS4cR2 deepseek-flash runs/agentdb_tpcds/SF10_N4c_r2 2.2
[ -d runs/agentdb_tpcds/SF10_N4c_r2 ] && blocks DS4cR2 E12 C0,C1,C1i,C6
record DS4cPro deepseek-v4-pro runs/agentdb_tpcds/SF10_N4c_pro 9.6
log "E12 recordings done, spent $(spent) CNY"

log "recall checks"
args="--wl DS4c=runs/agentdb_tpcds/SF10_N4c"
for s in r2:R2 pro:Pro; do
  [ -d runs/agentdb_tpcds/SF10_N4c_${s%%:*} ] && args="$args --wl DS4c${s#*:}=runs/agentdb_tpcds/SF10_N4c_${s%%:*}"
done
$PY pilot/recall/recall_check.py --tpcds $args --out results/recall_e12_ds4c.json | tail -3
[ -d runs/agentdb_tpcds/SF10_N4c_pro ] && blocks DS4cPro E12 C0,C1,C1i,C6
log "E12_14_DONE"
