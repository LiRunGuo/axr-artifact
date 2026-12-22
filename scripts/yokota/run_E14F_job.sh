#!/bin/bash
#YBATCH -r threadripper-3960x_8
#SBATCH -N 1
#SBATCH -J sigmod-e14f
#SBATCH --time=4-00:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/e14f_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/e14f_%j.err
# PLAN_E14.md Part F: pgpool-II 4.7.3 query cache. Builds pgpool once into $SIGMOD_ENV/pgpool, then per workload
# runs C0, C1, C1i (direct) and P0, P (through pgpool, cache off/on; P's cache emptied by a restart before every run).
#   ybatch scripts/yokota/run_E14F_job.sh N4,H4o,DS4b,DS4c
set -euo pipefail
WLS=${1:-N4,H4o,DS4b,DS4c}
source $HOME/workspace/sigmod/scripts/yokota/env.sh
cd $SIGMOD_CODE
log() { echo "== $* $(date '+%F %T') load $(cut -d' ' -f1-3 /proc/loadavg)"; }
if [ ! -x $SIGMOD_ENV/pgpool/bin/pgpool ]; then
  log "build pgpool-II"
  rm -rf $SIGMOD_LOCAL/pgpool_src; mkdir -p $SIGMOD_LOCAL/pgpool_src
  tar xzf $SIGMOD_ROOT/src/pgpool/pgpool2_4.7.3.orig.tar.gz -C $SIGMOD_LOCAL/pgpool_src --strip-components=1
  (cd $SIGMOD_LOCAL/pgpool_src && ./configure --prefix=$SIGMOD_ENV/pgpool --with-pgsql=$PG >/dev/null \
    && make -s -j32 >/dev/null 2>&1 && make -s install >/dev/null) || { echo "PGPOOL_BUILD_FAILED"; exit 2; }
fi
$SIGMOD_ENV/pgpool/bin/pgpool --version
mkdir -p $SIGMOD_RUNS/axr_bench $SIGMOD_LOCAL
[ -e runs/axr_bench ] || ln -s $SIGMOD_RUNS/axr_bench runs/axr_bench
ln -sfn $PG /tmp/sigmod_pg16
pgstart() { $PG/bin/pg_ctl -D $1 -o "-k $1 -h '' -c shared_preload_libraries=axr" -l $1/logfile -w start >/dev/null; }
pgstop() { $PG/bin/pg_ctl -D $1 -m fast stop >/dev/null 2>&1 || true; }
for db in tpch_sf10 tpcds_sf10; do
  log "extract $db"; rm -rf $SIGMOD_LOCAL/$db
  zstd -dc -T8 $SIGMOD_DATA/pgdata/$db.tar.zst | tar -C $SIGMOD_LOCAL -xf -
  ln -sfn $SIGMOD_LOCAL/$db /tmp/sigmod_$db; pgstart /tmp/sigmod_$db
done
C=scripts/yokota/pgpool_ctl.sh
trap 'for x in p0h ph p0d pd; do bash $C $SIGMOD_LOCAL/$x 1 /tmp 0 stop || true; done; pgstop /tmp/sigmod_tpch_sf10; pgstop /tmp/sigmod_tpcds_sf10' EXIT
T=/tmp/sigmod_tpch_sf10; S=/tmp/sigmod_tpcds_sf10
bash $C $SIGMOD_LOCAL/p0h 9991 $T off start; bash $C $SIGMOD_LOCAL/ph 9992 $T on start
bash $C $SIGMOD_LOCAL/p0d 9993 $S off start; bash $C $SIGMOD_LOCAL/pd 9994 $S on start
for wl in ${WLS//,/ }; do
  case $wl in
    H4o*) DB=tpch; B=$T; PO=$SIGMOD_LOCAL/p0h; PC=$SIGMOD_LOCAL/ph; P0P=9991; PP=9992; OPT="&options=-csearch_path%3Dshop%2Cpublic" ;;
    DS*)  DB=tpcds; B=$S; PO=$SIGMOD_LOCAL/p0d; PC=$SIGMOD_LOCAL/pd; P0P=9993; PP=9994; OPT="" ;;
    *)    DB=tpch; B=$T; PO=$SIGMOD_LOCAL/p0h; PC=$SIGMOD_LOCAL/ph; P0P=9991; PP=9992; OPT="" ;;
  esac
  log "E14F $wl"
  $PY src/axr/bench/run_E1.py --plan E14 --prefix E14F --workloads $wl --configs C0,C1,C1i,P0,P \
    --db_uri "postgresql://postgres@/$DB?host=$B$OPT" \
    --cfg_uri "P0=postgresql://postgres@/$DB?host=$PO&port=$P0P$OPT" \
    --cfg_uri "P=postgresql://postgres@/$DB?host=$PC&port=$PP$OPT" \
    --pre "P=bash $C $PC $PP $B on restart"
  grep -h "query cache\|memqcache" $PC/pgpool.log | tail -3 || true
done
log "E14F_JOB_DONE"
