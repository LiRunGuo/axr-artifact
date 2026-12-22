#!/usr/bin/env bash
# PLAN_E12.md / PLAN_E13.md on 16-server: install the final build (the evaluation build stays as axr.so.e9), wait for
# the DS4c recording on 14-server, replay DS4c (E12: C0, C1, C1i, C6), then E13 on DS4b (C0, C1i, C6, each open and
# closed loop). 3 blocks each, E10 load gate before every block.   run_E12_16.sh
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
T=/tmp/sigmod_tpch_sf10
S=/tmp/sigmod_tpcds_sf10
DS="postgresql://postgres@/tpcds?host=$S"
CUTOFF=$(date -d "2026-10-17 06:00" +%s)  # server time (CST)
log() { echo "== $* $(date '+%F %T') load $(cut -d' ' -f1-3 /proc/loadavg)"; }
pgstart() { $PGR/bin/pg_ctl -D $1 -o "-k $1 -h '' -c shared_preload_libraries=axr" -l $1/logfile -w start >/dev/null; }
pgstop() { $PGR/bin/pg_ctl -D $1 -m fast stop >/dev/null 2>&1 || true; }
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
log "E12/E13 $(hostname) $(git log --oneline -1)"
LIB=$($PGR/bin/pg_config --pkglibdir)
[ -f $LIB/axr.so.e9 ] || cp $LIB/axr.so $LIB/axr.so.e9
B=/tmp/hy_axr_build_e12; rm -rf $B; cp -r src/axr $B
(cd $B && make PG_CONFIG=$PGR/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGR/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGR/bin/pg_config install >/dev/null)
pgstop $T; pgstop $S; pgstart $T; pgstart $S
log "final build installed: $(sha256sum $LIB/axr.so | cut -c1-16)"

log "waiting for the DS4c recording (14-server)"
t0=$(date +%s)
until grep -q "RECORDED DS4c," runs/logs/e12_14.log 2>/dev/null; do
  grep -q "BUDGET_STOP\|Traceback" runs/logs/e12_14.log 2>/dev/null && { log "NO_DS4C_RECORDING"; break; }
  [ $(( $(date +%s) - t0 )) -gt $((6*3600)) ] && { log "NO_DS4C_RECORDING (timeout)"; break; }
  sleep 120
done
[ -d runs/agentdb_tpcds/SF10_N4c ] && grep -q "RECORDED DS4c," runs/logs/e12_14.log && blocks DS4c E12 C0,C1,C1i,C6
blocks DS4b E13 C0,C0cl,C1i,C1icl,C6,C6cl
log "E12_16_DONE"
