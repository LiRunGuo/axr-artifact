#!/usr/bin/env bash
# E9 on 16-server (src/axr/bench/PLAN_E9.md): Part A main matrices, Part B parallel workers, Part E attribution
# runs with the event log, and the read-back micro-benchmarks (Amendment 1).
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
T=/tmp/sigmod_tpch_sf10
S=/tmp/sigmod_tpcds_sf10
H="postgresql://postgres@/tpch?host=$T"
HO="postgresql://postgres@/tpch?host=$T&options=-csearch_path%3Dshop%2Cpublic"
DS="postgresql://postgres@/tpcds?host=$S"
log() { echo "== $* $(date '+%F %T') load $(cut -d' ' -f1-3 /proc/loadavg)"; }
pgstart() { $PGR/bin/pg_ctl -D $1 -o "-k $1 -h '' -c shared_preload_libraries=axr $2" -l $1/logfile -w start >/dev/null; }
pgstop() { $PGR/bin/pg_ctl -D $1 -m fast stop >/dev/null 2>&1 || true; }
sql() { $PGR/bin/psql -h $1 -U postgres -d $2 -v ON_ERROR_STOP=1 -Atqc "$3"; }
newest() { ls -t runs/axr_tests/correctness_*.json | head -1; }

log "waiting for setup"
until grep -q SETUP_DONE runs/logs/e9_setup_16.log 2>/dev/null; do
  pgrep -f "^bash pilot/platform2/setup_host.sh" >/dev/null || { echo "setup neither running nor done: abort"; exit 1; }
  sleep 120
done
pgstop $T; pgstop $S; pgstart $T ""; pgstart $S ""
log "E9 Part A $(hostname) $(git log --oneline -1) max_parallel_workers=$(sql $T tpch 'SHOW max_parallel_workers')"
sql $T tpch "SELECT axr_reset()" >/dev/null; sql $S tpcds "SELECT axr_reset()" >/dev/null
for wl in DS4b H4o DS4 N4 N16; do
  case $wl in DS*) U=$DS ;; H4o) U=$HO ;; *) U=$H ;; esac
  log "Part A $wl"
  $PY src/axr/bench/run_E1.py --plan E7 --prefix E9 --workloads $wl --configs C0,C1,C1i,C5,C6 --db_uri "$U"
done
echo E9_PART_A_DONE

log "Part B: max_worker_processes=24, max_parallel_workers=16"
pgstop $T; pgstop $S
pgstart $T "-c max_worker_processes=24 -c max_parallel_workers=16"
pgstart $S "-c max_worker_processes=24 -c max_parallel_workers=16"
echo "  max_parallel_workers=$(sql $T tpch 'SHOW max_parallel_workers')/$(sql $S tpcds 'SHOW max_parallel_workers')"
$PY src/axr/bench/run_E1.py --plan E7 --prefix E9pw --workloads N4 --configs C0,C1i,C6 --db_uri "$H"
$PY src/axr/bench/run_E1.py --plan E7 --prefix E9pw --workloads DS4b --configs C0,C1i,C6 --db_uri "$DS"
pgstop $T; pgstop $S; pgstart $T ""; pgstart $S ""
echo E9_PART_B_DONE

log "Part E: attribution runs with the event log"
sql $T tpch "ALTER SYSTEM SET axr.event_log = on" >/dev/null; sql $T tpch "SELECT pg_reload_conf()" >/dev/null
for wl in N4 H4o; do
  case $wl in H4o) U=$HO; R=runs/agentdb_obf/SF10_N4 ;; *) U=$H; R=runs/agentdb_tpch/SF10_N4 ;; esac
  for cfg in C1 C5; do
    rm -f $T/axr_events.csv
    log "Part E $wl sequential $cfg"
    if [ $cfg = C1 ]; then
      $PY src/axr/test/correctness.py --db_uri "$U" --run $R --mode stmt --min_cost 100000 --exact --set axr.evict=lru \
        --set axr.max_entry_mb=0 --set axr.coverage=full --set axr.superset=off --set axr.policy=all
    else
      $PY src/axr/test/correctness.py --db_uri "$U" --run $R --mode subplan --min_cost 100000 --exact --set axr.evict=lru \
        --set axr.max_entry_mb=0 --set axr.coverage=full --set axr.superset=on --set axr.policy=cost
    fi
    cp "$(newest)" runs/axr_tests/e9diag_${wl}_seq_${cfg}.json
    mv $T/axr_events.csv runs/axr_tests/events_e9diag_${wl}_seq_${cfg}.csv
  done
  for cfg in C5 C6; do
    rm -f $T/axr_events.csv
    log "Part E $wl concurrent $cfg"
    $PY src/axr/bench/run_E1.py --plan E7 --prefix E9diag --workloads $wl --configs $cfg --repeats 1 --no_warmup \
      --db_uri "$U"
    mv $T/axr_events.csv runs/axr_tests/events_e9diag_${wl}_conc_${cfg}.csv
  done
done
sql $T tpch "ALTER SYSTEM SET axr.event_log = off" >/dev/null; sql $T tpch "SELECT pg_reload_conf()" >/dev/null
echo E9_PART_E_DONE

log "read-back micro-benchmarks (Amendment 1): cold reads with O_DIRECT, then warm AXR read-back"
f=$T/axr_coldtest.bin
dd if=/dev/urandom of=$f bs=8M count=640 status=none; sync
for i in 1 2 3; do dd if=$f of=/dev/null bs=8M iflag=direct 2>&1 | tail -1; done | tee runs/axr_tests/e9_coldread.txt
rm -f $f
$PY src/axr/bench/read_bench.py --db_uri "$H"
sql $T tpch "SELECT axr_reset()" >/dev/null
echo "E9_16_DONE $(date)"
