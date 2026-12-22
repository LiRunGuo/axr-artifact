#!/bin/bash
#YBATCH -r threadripper-3960x_8
#SBATCH -N 1
#SBATCH -J sigmod-e14
#SBATCH --time=7-00:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/e14_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/e14_%j.err
# PLAN_E14.md runs on one whole Threadripper node:  ybatch run_E14_job.sh <prefix> <workloads> <configs> [run_E1 args]
#   e.g. ybatch scripts/yokota/run_E14_job.sh E14A N4,N16,H4o,DS4b,DS4c C0,C1i,C6
# Extracts the archived databases (identical data and statistics in every job) to the node-local SSD, starts
# PostgreSQL with the installed AXR, and runs src/axr/bench/run_E1.py --plan E14 once per workload.
set -euo pipefail
PREFIX=${1:?prefix}; WLS=${2:?workloads}; CFGS=${3:?configs}; shift 3
source $HOME/workspace/sigmod/scripts/yokota/env.sh
cd $SIGMOD_CODE
log() { echo "== $* $(date '+%F %T') load $(cut -d' ' -f1-3 /proc/loadavg)"; }
log "$PREFIX $(hostname) $(git log --oneline -1) axr.so $(sha256sum $($PG/bin/pg_config --pkglibdir)/axr.so | cut -c1-16)"
mkdir -p $SIGMOD_RUNS/axr_bench $SIGMOD_LOCAL
[ -e runs/axr_bench ] || ln -s $SIGMOD_RUNS/axr_bench runs/axr_bench
ln -sfn $PG /tmp/sigmod_pg16
need_h=0; need_ds=0
for wl in ${WLS//,/ }; do case $wl in DS*) need_ds=1 ;; *) need_h=1 ;; esac; done
pgstart() { $PG/bin/pg_ctl -D $1 -o "-k $1 -h '' -c shared_preload_libraries=axr $PGOPTS" -l $1/logfile -w start >/dev/null; }
pgstop() { $PG/bin/pg_ctl -D $1 -m fast stop >/dev/null 2>&1 || true; }
PGOPTS=${PGOPTS:-}
for db in tpch_sf10 tpcds_sf10; do
  [ $db = tpch_sf10 ] && [ $need_h = 0 ] && continue
  [ $db = tpcds_sf10 ] && [ $need_ds = 0 ] && continue
  log "extract $db"
  rm -rf $SIGMOD_LOCAL/$db
  zstd -dc -T8 $SIGMOD_DATA/pgdata/$db.tar.zst | tar -C $SIGMOD_LOCAL -xf -
  ln -sfn $SIGMOD_LOCAL/$db /tmp/sigmod_$db
  pgstart /tmp/sigmod_$db
done
trap 'pgstop /tmp/sigmod_tpch_sf10; pgstop /tmp/sigmod_tpcds_sf10' EXIT
T=/tmp/sigmod_tpch_sf10; S=/tmp/sigmod_tpcds_sf10
for wl in ${WLS//,/ }; do
  case $wl in
    H4o*) U="postgresql://postgres@/tpch?host=$T&options=-csearch_path%3Dshop%2Cpublic" ;;
    DS*)  U="postgresql://postgres@/tpcds?host=$S" ;;
    *)    U="postgresql://postgres@/tpch?host=$T" ;;
  esac
  log "$PREFIX $wl"
  $PY src/axr/bench/run_E1.py --plan E14 --prefix $PREFIX --workloads $wl --configs $CFGS --db_uri "$U" "$@"
done
log "${PREFIX}_JOB_DONE"
