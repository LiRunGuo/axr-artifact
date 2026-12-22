#!/bin/bash
#YBATCH -r threadripper-3960x_4
#SBATCH -N 1
#SBATCH -J sigmod-2pc
#SBATCH --time=06:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/2pc_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/2pc_%j.err
# Two-phase commit fix (decision_log.md 2026-12-21): correctness tests only, no timing. Runs from its own copy of the
# code ($W: base/ = commit 26a6fc5, fix/ = the same with the patch) and node-local copies of the assertion build, so
# neither the checkout nor the shared PostgreSQL installations change. Four groups in parallel, one server each.
#   base: twophase.py (P3 must fail: the race)          fix1: 2PC + write tests in both modes, regress, in-flight, N4 trace
#   fix2: 2,000 random queries (three shards)           fix3: TPC-H and TPC-DS official queries, TPC-DS trace
set -uo pipefail
source $HOME/workspace/sigmod/scripts/yokota/env.sh
W=$SIGMOD_RUNS/twophase_20261221
L=$SIGMOD_LOCAL/2pc_$SLURM_JOB_ID; mkdir -p $L $W/out; trap 'for d in $L/pgd_*; do $L/pga_fix/bin/pg_ctl -D $d -m immediate stop; done >/dev/null 2>&1; rm -rf $L' EXIT
echo "== $(hostname) nproc $(nproc) $(date)"; free -g | sed -n 2p; df -h $L | tail -1
for v in base fix; do
  cp -r $SIGMOD_ENV/pg16_assert $L/pga_$v; cp -r $W/$v/src/axr $L/axr_$v
  (cd $L/axr_$v && make PG_CONFIG=$L/pga_$v/bin/pg_config clean >/dev/null && make PG_CONFIG=$L/pga_$v/bin/pg_config 2>&1 \
    | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$L/pga_$v/bin/pg_config install >/dev/null) || exit 1
  echo "$v axr.c $(sha256sum $W/$v/src/axr/axr.c | cut -c1-16) lib $(sha256sum $($L/pga_$v/bin/pg_config --pkglibdir)/axr.so | cut -c1-16)"
done
cd $W/fix
build() { $PY pilot/platform2/build_dbs.py --bench $1 --sf 1 --pgdata $L/pgd_$1 --csvdir $L/csv_$1 --pg $L/pga_fix \
  --budget_mb 4096 >$W/out/build_$1.log 2>&1; echo "build $1 exit $?"; $L/pga_fix/bin/pg_ctl -D $L/pgd_$1 -m fast -w stop >/dev/null; }
build tpch & build tpcds & wait
for d in base fix1 r0 r1 r2 fix3; do cp -r $L/pgd_tpch $L/pgd_$d; done
up() { # <data dir> <build> <invalidation>
  $L/pga_$2/bin/pg_ctl -D $L/pgd_$1 -m fast -w stop >/dev/null 2>&1
  $L/pga_$2/bin/pg_ctl -D $L/pgd_$1 -l $L/pgd_$1/logfile -w -o "-k $L/pgd_$1 -h '' -c shared_preload_libraries=axr \
    -c axr.invalidation=$3 -c shared_buffers=4GB -c max_prepared_transactions=10" start >/dev/null || echo "START FAILED $1"; }
U() { echo "postgresql://postgres@/${2:-tpch}?host=$L/pgd_$1"; }
t() { # <log> <code version> <test> args...
  local log=$1 v=$2; shift 2
  echo "## $*" >>$W/out/$log.log; (cd $W/$v && $PY src/axr/test/"$@") >>$W/out/$log.log 2>&1; echo "$log | $(echo $* | sed 's/--db_uri [^ ]* *//') | exit $?" | tee -a $W/out/summary.txt; }
rm -f $W/out/*.log.done $W/out/summary.txt $W/out/{base,fix1,fix2_?,fix3}.log
g_base() { for m in global table; do up base base $m; t base base twophase.py --db_uri "$(U base)"; done; }
g_fix1() {
  for m in global table; do up fix1 fix $m
    t fix1 fix twophase.py --db_uri "$(U fix1)"; t fix1 fix writes.py --db_uri "$(U fix1)"; t fix1 fix regress.py --db_uri "$(U fix1)"; done
  t fix1 fix writes_table.py --db_uri "$(U fix1)"; t fix1 fix inflight.py --db_uri "$(U fix1)"
  t fix1 fix correctness.py --db_uri "$(U fix1)" --run runs/agentdb_tpch/SF1_N4 --mode subplan --min_cost 0 --set axr.policy=all --exact; }
g_fix2() { for k in 0 1 2; do (up r$k fix global; t fix2_$k fix randq.py --db_uri "$(U r$k)" --n 2000 --seed 0 --shard $k/3) & done; wait; }
g_fix3() { up fix3 fix table; t fix3 fix tpch_gold.py --db_uri "$(U fix3)" --min_cost 0 --set axr.policy=all
  up tpcds fix table; t fix3 fix tpch_gold.py --db_uri "$(U tpcds tpcds)" --gold runs/agentdb_tpcds/gold_sf1.json --min_cost 0 --set axr.policy=all
  t fix3 fix correctness.py --db_uri "$(U tpcds tpcds)" --run runs/agentdb_tpcds/SF10_N4 --mode subplan --min_cost 0 --set axr.policy=all; }
g_base & g_fix1 & g_fix2 & g_fix3 & wait
echo "traps/crashes: $(cat $L/pgd_*/logfile | grep -c 'TRAP\|server process .* was terminated')"
mkdir -p $W/out/logfiles; for d in $L/pgd_*; do grep -E "TRAP|PANIC|FATAL|terminated" $d/logfile > $W/out/logfiles/$(basename $d).txt; done
echo "2PC_TESTS_DONE $(date)"
