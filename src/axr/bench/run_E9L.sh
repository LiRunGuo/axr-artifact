#!/usr/bin/env bash
# PLAN_E9.md Amendment 3: after this host's E9 chain, re-run under low load every workload with a run that started
# at load >= 40.   run_E9L.sh 16|14|15
set -euo pipefail
cd "$(dirname "$0")/../../.."
H=$1
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
T=/tmp/sigmod_tpch_sf10
S=/tmp/sigmod_tpcds_sf10
HU="postgresql://postgres@/tpch?host=$T"
HO="postgresql://postgres@/tpch?host=$T&options=-csearch_path%3Dshop%2Cpublic"
DS="postgresql://postgres@/tpcds?host=$S"
log() { echo "== $* $(date '+%F %T') load $(cut -d' ' -f1-3 /proc/loadavg)"; }
pgstart() { $PGR/bin/pg_ctl -D $1 -o "-k $1 -h '' -c shared_preload_libraries=axr $2" -l $1/logfile -w start >/dev/null; }
pgstop() { $PGR/bin/pg_ctl -D $1 -m fast stop >/dev/null 2>&1 || true; }
sql() { $PGR/bin/psql -h $1 -U postgres -d $2 -v ON_ERROR_STOP=1 -Atqc "$3"; }
uri() { case $1 in DS*) echo "$DS" ;; H4o*) echo "$HO" ;; *) echo "$HU" ;; esac; }
flagged() { $PY - "$1" <<'PY'
import json, sys
from pathlib import Path
f = Path(f"runs/axr_bench/{sys.argv[1]}_runs.jsonl")
w = {}
for r in map(json.loads, open(f)) if f.exists() else []:
    if "warmup" not in r["tag"]:
        w[r["workload"]] = w.get(r["workload"], False) or max(r["loadavg_before"]) >= 40
print(" ".join(k for k, v in w.items() if v))
PY
}
T0=
wait_low() {
  local ok=0
  while [ $ok -lt 3 ]; do
    read l1 l5 l15 _ < /proc/loadavg
    if awk "BEGIN{exit !($l1 < 32 && $l15 < 32)}"; then ok=$((ok+1)); else ok=0; fi
    echo "  $(date +%H:%M) load $l1 $l5 $l15 ok=$ok"
    [ $ok -ge 3 ] && break
    [ $(( $(date +%s) - T0 )) -gt $((48*3600)) ] && { echo "LOAD_TIMEOUT"; exit 3; }
    sleep 600
  done
}
case $H in 16) DONE=E9_16_DONE ;; 14) DONE=E9_14_DONE ;; 15) DONE=E9_15_DONE ;; esac
log "waiting for the E9 chain of $H"
until grep -q $DONE runs/logs/e9_run_$H.log 2>/dev/null; do
  pgrep -f "^bash src/axr/bench/run_E9_$H.sh" >/dev/null || { echo "E9 chain neither running nor done: abort"; exit 1; }
  sleep 300
done
T0=$(date +%s)
log "E9L $(hostname) $(git log --oneline -1)"
case $H in
  16)
    pgstop $T; pgstop $S; pgstart $T ""; pgstart $S ""
    for wl in $(flagged E9); do
      log "flagged Part A $wl: waiting for low load"; wait_low; log "Part A $wl (E9L)"
      $PY src/axr/bench/run_E1.py --plan E7 --prefix E9L --workloads $wl --configs C0,C1,C1i,C5,C6 --db_uri "$(uri $wl)"
    done
    pw=$(flagged E9pw)
    if [ -n "$pw" ]; then
      pgstop $T; pgstop $S
      pgstart $T "-c max_worker_processes=24 -c max_parallel_workers=16"
      pgstart $S "-c max_worker_processes=24 -c max_parallel_workers=16"
      for wl in $pw; do
        log "flagged Part B $wl: waiting for low load"; wait_low; log "Part B $wl (E9pwL)"
        $PY src/axr/bench/run_E1.py --plan E7 --prefix E9pwL --workloads $wl --configs C0,C1i,C6 --db_uri "$(uri $wl)"
      done
      pgstop $T; pgstop $S; pgstart $T ""; pgstart $S ""
    fi
    if awk '/^== Part E/ {if ($NF+0 >= 40 || $(NF-1)+0 >= 40 || $(NF-2)+0 >= 40) f=1} END {exit !f}' runs/logs/e9_run_16.log; then
      sql $T tpch "ALTER SYSTEM SET axr.event_log = on" >/dev/null; sql $T tpch "SELECT pg_reload_conf()" >/dev/null
      for wl in N4 H4o; do
        case $wl in H4o) R=runs/agentdb_obf/SF10_N4 ;; *) R=runs/agentdb_tpch/SF10_N4 ;; esac
        U=$(uri $wl)
        for cfg in C1 C5; do
          log "Part E $wl sequential $cfg (e9diagL): waiting for low load"; wait_low; rm -f $T/axr_events.csv
          if [ $cfg = C1 ]; then
            $PY src/axr/test/correctness.py --db_uri "$U" --run $R --mode stmt --min_cost 100000 --exact \
              --set axr.evict=lru --set axr.max_entry_mb=0 --set axr.coverage=full --set axr.superset=off --set axr.policy=all
          else
            $PY src/axr/test/correctness.py --db_uri "$U" --run $R --mode subplan --min_cost 100000 --exact \
              --set axr.evict=lru --set axr.max_entry_mb=0 --set axr.coverage=full --set axr.superset=on --set axr.policy=cost
          fi
          cp "$(ls -t runs/axr_tests/correctness_*.json | head -1)" runs/axr_tests/e9diagL_${wl}_seq_${cfg}.json
          mv $T/axr_events.csv runs/axr_tests/events_e9diagL_${wl}_seq_${cfg}.csv
        done
        for cfg in C5 C6; do
          log "Part E $wl concurrent $cfg (E9diagL): waiting for low load"; wait_low; rm -f $T/axr_events.csv
          $PY src/axr/bench/run_E1.py --plan E7 --prefix E9diagL --workloads $wl --configs $cfg --repeats 1 --no_warmup \
            --db_uri "$U"
          mv $T/axr_events.csv runs/axr_tests/events_e9diagL_${wl}_conc_${cfg}.csv
        done
      done
      sql $T tpch "ALTER SYSTEM SET axr.event_log = off" >/dev/null; sql $T tpch "SELECT pg_reload_conf()" >/dev/null
    fi ;;
  14)
    pgstop $T; pgstop $S; pgstart $T ""; pgstart $S ""
    for wl in $(flagged E9r); do
      log "flagged Part C $wl: waiting for low load"; wait_low; log "Part C $wl (E9rL)"
      $PY src/axr/bench/run_E1.py --plan E7 --prefix E9rL --workloads $wl --configs C0,C1,C1i,C6 --db_uri "$(uri $wl)"
    done ;;
  15)
    T=/tmp/sigmod_tpch_sf100
    pgstop $T; pgstart $T ""
    for wl in $(flagged E9sf); do
      log "flagged Part D $wl: waiting for low load"; wait_low; log "Part D $wl (E9sfL)"
      $PY src/axr/bench/run_E1.py --plan E7 --prefix E9sfL --workloads $wl --configs C0,C1i,C6 --timeout_s 1800 \
        --db_uri "postgresql://postgres@/tpch?host=$T"
    done ;;
esac
log "E9L_${H}_DONE"
