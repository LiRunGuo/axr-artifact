#!/usr/bin/env bash
# PLAN_E10.md: ablation ladder (C0, C1, C1i, C2-C6) on DS4b, DS4bR2, N4, DS4bPro, N16 (in this order) on 14-server.
# Before every block: wait until the 1- and 15-minute load averages are < 32 at three consecutive checks 10 minutes
# apart (gate timeout 12 h: stop and ask). No block starts after the cut-off; nothing is re-run.   run_E10.sh
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
T=/tmp/sigmod_tpch_sf10
S=/tmp/sigmod_tpcds_sf10
HU="postgresql://postgres@/tpch?host=$T"
DS="postgresql://postgres@/tpcds?host=$S"
CUTOFF=$(date -d "2026-10-16 12:00" +%s)  # server time (CST)
log() { echo "== $* $(date '+%F %T') load $(cut -d' ' -f1-3 /proc/loadavg)"; }
pgstart() { $PGR/bin/pg_ctl -D $1 -o "-k $1 -h '' -c shared_preload_libraries=axr $2" -l $1/logfile -w start >/dev/null; }
pgstop() { $PGR/bin/pg_ctl -D $1 -m fast stop >/dev/null 2>&1 || true; }
uri() { case $1 in DS*) echo "$DS" ;; *) echo "$HU" ;; esac; }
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
log "E10 $(hostname) $(git log --oneline -1)"
pgstop $T; pgstop $S; pgstart $T ""; pgstart $S ""
for wl in DS4b DS4bR2 N4 DS4bPro N16; do
  for b in 1 2 3; do
    [ $(date +%s) -ge $CUTOFF ] && { log "CUTOFF before $wl block $b"; break 2; }
    log "$wl block $b: waiting for low load"; wait_low; log "$wl block $b"
    # block 1 starts with the discarded C0 warm-up
    $PY src/axr/bench/run_E1.py --plan E10 --prefix E10 --workloads $wl --blocks $b $([ $b = 1 ] || echo --no_warmup) \
      --db_uri "$(uri $wl)"
  done
done
log "E10_14_DONE"
