#!/bin/bash
#YBATCH -r threadripper-3960x_8
#SBATCH -N 1
#SBATCH -J sigmod-e14h
#SBATCH --time=4-00:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/e14h_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/e14h_%j.err
# PLAN_E14.md Part H (measurement): N4 and DS4b replayed with C0, C6 under axr.invalidation = global (C6g) and = table
# (C6t), while writer.py commits a net-zero write every 10 s, (a) to the unrelated table agent_log, (b) to a table
# the workload reads (orders / store_sales). The server is restarted with the configuration's invalidation mode
# before every run (the writer reconnects).
set -euo pipefail
source $HOME/workspace/sigmod/scripts/yokota/env.sh
cd $SIGMOD_CODE
log() { echo "== $* $(date '+%F %T') load $(cut -d' ' -f1-3 /proc/loadavg)"; }
log "E14H $(hostname) $(git log --oneline -1) axr.so $(sha256sum $($PG/bin/pg_config --pkglibdir)/axr.so | cut -c1-16)"
mkdir -p $SIGMOD_RUNS/axr_bench $SIGMOD_LOCAL
[ -e runs/axr_bench ] || ln -s $SIGMOD_RUNS/axr_bench runs/axr_bench
ln -sfn $PG /tmp/sigmod_pg16
for db in tpch_sf10 tpcds_sf10; do
  log "extract $db"; rm -rf $SIGMOD_LOCAL/$db
  zstd -dc -T8 $SIGMOD_DATA/pgdata/$db.tar.zst | tar -C $SIGMOD_LOCAL -xf -
  ln -sfn $SIGMOD_LOCAL/$db /tmp/sigmod_$db
done
R=$SIGMOD_CODE/scripts/yokota/pg_restart.sh
cat > $R <<'SH'
#!/bin/bash
# pg_restart.sh <datadir> <global|table>
$HOME/workspace/envs/sigmod/pg16/bin/pg_ctl -D $1 -m fast stop >/dev/null 2>&1
$HOME/workspace/envs/sigmod/pg16/bin/pg_ctl -D $1 -o "-k $1 -h '' -c shared_preload_libraries=axr -c axr.invalidation=$2" -l $1/logfile -w start >/dev/null
SH
chmod +x $R
WP=""
trap '[ -n "$WP" ] && kill $WP 2>/dev/null; for d in /tmp/sigmod_tpch_sf10 /tmp/sigmod_tpcds_sf10; do $PG/bin/pg_ctl -D $d -m fast stop >/dev/null 2>&1 || true; done; rm -f $R' EXIT
for wl in N4 DS4b; do
  case $wl in
    DS*) D=/tmp/sigmod_tpcds_sf10; DB=tpcds; TB=store_sales ;;
    *)   D=/tmp/sigmod_tpch_sf10; DB=tpch; TB=orders ;;
  esac
  U="postgresql://postgres@/$DB?host=$D"
  bash $R $D global
  for mode in unrelated related; do
    P=E14Ha; [ $mode = related ] && P=E14Hb
    log "$P $wl writer=$mode"
    $PY src/axr/bench/writer.py --db_uri "$U" --mode $mode --table $TB --period 10 > $SIGMOD_LOGS/writer_${P}_${wl}_$SLURM_JOB_ID.log 2>&1 &
    WP=$!
    $PY src/axr/bench/run_E1.py --plan E14 --prefix $P --workloads $wl --configs C0,C6g,C6t --db_uri "$U" \
      --pre "C0=bash $R $D global" --pre "C6g=bash $R $D global" --pre "C6t=bash $R $D table"
    kill $WP; WP=""
    tail -n 2 $SIGMOD_LOGS/writer_${P}_${wl}_$SLURM_JOB_ID.log
  done
  $PG/bin/pg_ctl -D $D -m fast stop >/dev/null 2>&1 || true
done
log "E14H_JOB_DONE"
