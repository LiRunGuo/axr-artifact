#!/bin/bash
#YBATCH -r threadripper-3960x_4
#SBATCH -N 1
#SBATCH -J sigmod-t1test
#SBATCH --time=04:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/t1test_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/t1test_%j.err
# PLAN_E14.md Part H, correctness first: assertion build of PostgreSQL 16.6 + the current AXR, TPC-H SF1 on the
# node-local SSD, then the write tests (writes.py in both invalidation modes, writes_table.py), the targeted
# regressions and a replay of the SF1 agent trace compared value by value with AXR off (table mode).
set -uo pipefail
source $HOME/workspace/sigmod/scripts/yokota/env.sh
cd $SIGMOD_CODE
PGA=$SIGMOD_ENV/pg16_assert
echo "== $(hostname) $(git log --oneline -1) $(date)"
mkdir -p $SIGMOD_LOCAL/pg_src; cp -n $SIGMOD_ROOT/src/pg/postgresql-16.6.tar.bz2 $SIGMOD_LOCAL/pg_src/ 2>/dev/null
[ -x $PGA/bin/postgres ] || PG_SRC_DIR=$SIGMOD_LOCAL/pg_src scripts/build_pg.sh $PGA assert || exit 1
B=$SIGMOD_LOCAL/axr_build_assert; rm -rf "$B"; cp -r src/axr "$B"
(cd "$B" && make PG_CONFIG=$PGA/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGA/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGA/bin/pg_config install >/dev/null) || exit 1
D=$SIGMOD_LOCAL/tpch_sf1; ln -sfn $D /tmp/sigmod_tpch_sf1
$PY pilot/platform2/build_dbs.py --bench tpch --sf 1 --pgdata $D --csvdir $SIGMOD_LOCAL/csv_tpch_sf1 --pg $PGA \
  --budget_mb 4096 --validate | tail -1
U="postgresql://postgres@/tpch?host=$D"
restart() {
  $PGA/bin/pg_ctl -D $D -m fast stop >/dev/null 2>&1
  $PGA/bin/pg_ctl -D $D -l $D/logfile -w -o "-k $D -h '' -c shared_preload_libraries=axr -c axr.invalidation=$1" \
    start >/dev/null && echo "== server up, axr.invalidation=$1"
}
fail=0
run() { echo "== $*"; "$@" || { echo "FAILED: $*"; fail=1; }; }
restart global
run $PY src/axr/test/writes.py --db_uri "$U"
run $PY src/axr/test/regress.py --db_uri "$U"
restart table
run $PY src/axr/test/writes.py --db_uri "$U"
run $PY src/axr/test/writes_table.py --db_uri "$U"
run $PY src/axr/test/regress.py --db_uri "$U"
run $PY src/axr/test/correctness.py --db_uri "$U" --run runs/agentdb_tpch/SF1_N4 --mode subplan --min_cost 0 \
  --set axr.policy=all
grep -c "TRAP\|server process .* was terminated" $D/logfile && { echo "ASSERTION/CRASH in server log"; fail=1; }
tail -n 3 $D/logfile
$PGA/bin/pg_ctl -D $D -m fast stop >/dev/null 2>&1
echo "T1_TESTS_DONE fail=$fail $(date)"
