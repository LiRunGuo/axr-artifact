#!/usr/bin/env bash
# E9 Part C on 14-server (src/axr/bench/PLAN_E9.md): new recordings (second LLM first, then the same LLM again),
# recall checks, and replays of every recording of the H4o and DS4b families on this machine.
# The API key is read from ~/.deepseek_env (mode 600); it is never printed.
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
T=/tmp/sigmod_tpch_sf10
S=/tmp/sigmod_tpcds_sf10
HO="postgresql://postgres@/tpch?host=$T&options=-csearch_path%3Dshop%2Cpublic"
DS="postgresql://postgres@/tpcds?host=$S"
P="$PGR/bin/psql -h $T -U postgres -v ON_ERROR_STOP=1 -q"
log() { echo "== $* $(date '+%F %T') load $(cut -d' ' -f1-3 /proc/loadavg)"; }
pgstart() { $PGR/bin/pg_ctl -D $1 -o "-k $1 -h '' -c shared_preload_libraries=axr" -l $1/logfile -w start >/dev/null; }
pgstop() { $PGR/bin/pg_ctl -D $1 -m fast stop >/dev/null 2>&1 || true; }
set +x; . ~/.deepseek_env; export DEEPSEEK_API_KEY

log "waiting for setup"
until grep -q SETUP_DONE runs/logs/e9_setup_14.log 2>/dev/null; do
  pgrep -f "^bash pilot/platform2/setup_host.sh" >/dev/null || { echo "setup neither running nor done: abort"; exit 1; }
  sleep 120
done
pgstop $T; pgstop $S; pgstart $T; pgstart $S
B0=$($PY pilot/platform2/balance.py)
log "E9 Part C $(hostname) $(git log --oneline -1) balance_cny=$B0"
spent() { awk "BEGIN{print $B0 - $($PY pilot/platform2/balance.py)}"; }

record() {  # $1 = name, $2 = model, $3 = suffix of the recording directory
  local name=$1 model=$2 suf=$3 sp
  sp=$(spent)
  if awk "BEGIN{exit !($sp > 20)}"; then echo "BUDGET_STOP: $sp CNY spent, $name not recorded"; return 0; fi
  log "recording $name ($model), spent so far $sp CNY"
  case $name in
    H4o*)
      $P -d postgres -c "ALTER DATABASE tpch RENAME TO shop"
      trap '$P -d postgres -c "ALTER DATABASE shop RENAME TO tpch" || true' EXIT
      $PY pilot/agentdb/agent.py --bench shop --schema shop --tasks pilot/agentdb_obf/tasks_obf.json \
        --gold runs/agentdb_tpch/gold_sf10.json --n_tasks 22 --attempts 4 --workers 4 --max_steps 15 \
        --temperature 0.8 --seed 0 --timeout_s 300 --db_uri "postgresql://analyst@/shop?host=$T" --model $model \
        --out runs/agentdb_obf/SF10_N4_$suf | tail -1
      $P -d postgres -c "ALTER DATABASE shop RENAME TO tpch"
      trap - EXIT ;;
    DS4b*)
      $PY pilot/agentdb/agent.py --bench tpcds --db_uri "$DS" --gold runs/agentdb_tpcds/gold_sf10.json \
        --tasks data/datasets/tpcds/tasks_b.json --timeout_s 300 --n_tasks 30 --attempts 4 --workers 4 \
        --max_steps 15 --temperature 0.8 --seed 0 --model $model --out runs/agentdb_tpcds/SF10_N4b_$suf | tail -1 ;;
  esac
  echo "  $name done, spent $(spent) CNY"
}
record H4oPro deepseek-v4-pro pro
record DS4bPro deepseek-v4-pro pro
record H4oR2 deepseek-flash r2
record DS4bR2 deepseek-flash r2
echo "E9 Part C recordings done, spent $(spent) CNY"

log "recall checks"
args_h="--wl H4o=runs/agentdb_obf/SF10_N4"; args_d="--wl DS4b=runs/agentdb_tpcds/SF10_N4b"
for s in r2:R2 pro:Pro; do
  [ -d runs/agentdb_obf/SF10_N4_${s%%:*} ] && args_h="$args_h --wl H4o${s#*:}=runs/agentdb_obf/SF10_N4_${s%%:*}"
  [ -d runs/agentdb_tpcds/SF10_N4b_${s%%:*} ] && args_d="$args_d --wl DS4b${s#*:}=runs/agentdb_tpcds/SF10_N4b_${s%%:*}"
done
$PY pilot/recall/recall_check.py --obf $args_h --out results/recall_e9_h4o.json
$PY pilot/recall/recall_check.py --tpcds $args_d --out results/recall_e9_ds4b.json

log "Part C replays (prefix E9r)"
for wl in H4o H4oR2 H4oPro DS4b DS4bR2 DS4bPro; do
  case $wl in
    H4o) R=runs/agentdb_obf/SF10_N4 ;; H4oR2) R=runs/agentdb_obf/SF10_N4_r2 ;; H4oPro) R=runs/agentdb_obf/SF10_N4_pro ;;
    DS4b) R=runs/agentdb_tpcds/SF10_N4b ;; DS4bR2) R=runs/agentdb_tpcds/SF10_N4b_r2 ;; DS4bPro) R=runs/agentdb_tpcds/SF10_N4b_pro ;;
  esac
  [ -d $R ] || { echo "  $wl: no recording, skipped"; continue; }
  case $wl in H4o*) U=$HO ;; *) U=$DS ;; esac
  log "replays $wl"
  $PY src/axr/bench/run_E1.py --plan E7 --prefix E9r --workloads $wl --configs C0,C1,C1i,C6 --db_uri "$U"
done
echo "E9_14_DONE $(date)"
