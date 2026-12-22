#!/usr/bin/env bash
# PLAN_E13.md on 15-server: build the TPC-H SF10 database and the final build (pilot/platform2/setup_host.sh), then the
# closed-loop experiment on N4 and N16 (C0, C1i, C6, each open and closed loop; 3 blocks; E10 load gate).
#   run_E13_15.sh
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
T=/tmp/sigmod_tpch_sf10
HU="postgresql://postgres@/tpch?host=$T"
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
log "E13 $(hostname) $(git log --oneline -1)"
LIB=$($PGR/bin/pg_config --pkglibdir)
[ -f $LIB/axr.so.e9 ] || cp $LIB/axr.so $LIB/axr.so.e9
[ -d $T ] || bash pilot/platform2/setup_host.sh tpch10
# setup_host.sh builds and installs AXR from src/axr only when it runs; install the final build in any case
B=/tmp/hy_axr_build_e13; rm -rf $B; cp -r src/axr $B
(cd $B && make PG_CONFIG=$PGR/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGR/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGR/bin/pg_config install >/dev/null)
pgstop $T; pgstart $T
log "final build installed: $(sha256sum $LIB/axr.so | cut -c1-16)"
for wl in N4 N16; do
  for b in 1 2 3; do
    [ $(date +%s) -ge $CUTOFF ] && { log "CUTOFF before $wl block $b"; break 2; }
    log "$wl block $b: waiting for low load"; wait_low; log "$wl block $b"
    $PY src/axr/bench/run_E1.py --plan E7 --prefix E13 --workloads $wl --configs C0,C0cl,C1i,C1icl,C6,C6cl \
      --blocks $b $([ $b = 1 ] || echo --no_warmup) --db_uri "$HU"
  done
done
pgstop $T
log "E13_15_DONE"
