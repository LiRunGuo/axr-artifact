#!/usr/bin/env bash
# PLAN_E11.md T3 on 14-server: C0 and C6 with the build that compares descriptions, N4 then DS4b, 3 blocks each, with
# the E10 load gate before every block. The E10 build is kept as axr.so.e10. Nothing is re-run.   run_E11.sh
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
log "E11 $(hostname) $(git log --oneline -1)"
LIB=$($PGR/bin/pg_config --pkglibdir)
[ -f $LIB/axr.so.e10 ] || cp $LIB/axr.so $LIB/axr.so.e10
B=/tmp/hy_axr_build_e11; rm -rf $B; cp -r src/axr $B
(cd $B && make PG_CONFIG=$PGR/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGR/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGR/bin/pg_config install >/dev/null)
pgstop $T; pgstop $S; pgstart $T ""; pgstart $S ""
for wl in N4 DS4b; do
  for b in 1 2 3; do
    [ $(date +%s) -ge $CUTOFF ] && { log "CUTOFF before $wl block $b"; break 2; }
    log "$wl block $b: waiting for low load"; wait_low; log "$wl block $b"
    $PY src/axr/bench/run_E1.py --plan E10 --prefix E11 --configs C0,C6 --workloads $wl --blocks $b \
      $([ $b = 1 ] || echo --no_warmup) --db_uri "$(uri $wl)"
  done
done
log "description mismatches in the server logs: $(cat $T/logfile $S/logfile | grep -c 'axr: description mismatch' || true)"
log "E11_14_DONE"
