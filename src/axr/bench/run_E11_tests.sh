#!/usr/bin/env bash
# PLAN_E11.md T1 and T2 on 15-server: rebuild the assert build and the SF1 databases if missing, then the assert suite,
# writes and random queries (T1), then TPC-H tests with every description comparison forced to fail (T2).
# Stops at the first failure.   run_E11_tests.sh
set -euo pipefail
cd "$(dirname "$0")/../../.."
PGA=/tmp/sigmod_pg16_assert
PY=.venv/bin/python
H1=/tmp/sigmod_tpch_sf1
DS1=/tmp/sigmod_tpcds_sf1
HU="postgresql://postgres@/tpch?host=$H1"
log() { echo "== $* $(date '+%F %T') load $(cut -d' ' -f1-3 /proc/loadavg)"; }
hstart() { $PGA/bin/pg_ctl -D $H1 -o "-k $H1 -h '' -c shared_preload_libraries=axr $1" -l $H1/logfile -w start >/dev/null; }
hstop() { $PGA/bin/pg_ctl -D $H1 -m fast stop >/dev/null 2>&1 || true; }
# the builders rewrite the committed gold_sf1.json files: keep the committed ones
keep_gold() { cp runs/agentdb_$1/gold_sf1.json /tmp/hy_e11_gold_$1.json; }
restore_gold() { cp /tmp/hy_e11_gold_$1.json runs/agentdb_$1/gold_sf1.json; }
# inflight.py prints PASS or FAIL and exits 0 either way
passed() { grep -qx PASS $1 && ! grep -qx FAIL $1 || { log "INFLIGHT_FAILED"; exit 1; }; }
unforced() { cat $H1/logfile $DS1/logfile 2>/dev/null | grep -c "axr: description mismatch for" || true; }

log "E11 tests $(hostname) $(git log --oneline -1)"
[ -x $PGA/bin/postgres ] || { log "build assert"; scripts/build_pg.sh $PGA assert; }
if [ ! -d $H1 ]; then
  log "build TPC-H SF1"; keep_gold tpch
  $PY pilot/agentdb_tpch/build_db.py --sf 1 --pgdata $H1 --csvdir /tmp/sigmod_tpch_csv_sf1 | tail -1
  restore_gold tpch; rm -rf /tmp/sigmod_tpch_csv_sf1
  $($PY -c "import pgserver._commands as c; print(c.POSTGRES_BIN_PATH)")/pg_ctl -D $H1 -m fast stop >/dev/null
fi
log "install axr into the assert build"  # the TPC-DS builder starts the server with axr preloaded
(cd src/axr && make PG_CONFIG=$PGA/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGA/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGA/bin/pg_config install >/dev/null)
if [ ! -d $DS1 ]; then
  log "build TPC-DS SF1"; keep_gold tpcds
  $PY pilot/agentdb_tpcds/build_db.py --sf 1 --pgdata $DS1 --csvdir /tmp/sigmod_tpcds_csv_sf1 --pg $PGA \
    --timeout_s 120 | tail -1
  restore_gold tpcds; rm -rf /tmp/sigmod_tpcds_csv_sf1
  $PGA/bin/pg_ctl -D $DS1 -m fast stop >/dev/null 2>&1 || true
fi
git diff --quiet -- runs/agentdb_tpch/gold_sf1.json runs/agentdb_tpcds/gold_sf1.json || { log "GOLD_CHANGED"; exit 1; }

# the TPC-H builder does not create the extension (the earlier SF1 database had it)
hstop; hstart ""; $PGA/bin/psql -h $H1 -U postgres -d tpch -Atc "CREATE EXTENSION IF NOT EXISTS axr"; hstop
# --tpch-only: rerun after a setup failure in the TPC-H part; the TPC-DS part of the same build passed (log _try2)
log "T1 assert suite ${1:-}"
bash src/axr/test/run_E4_tests.sh ${1:-} 2>&1 | tee /tmp/hy_e11_e4.out
passed /tmp/hy_e11_e4.out
log "T1 writes"; hstop; hstart ""
$PY src/axr/test/writes.py --db_uri "$HU"
log "T1 randq $($PGA/bin/psql -h $H1 -U postgres -d tpch -Atc 'SHOW debug_assertions')"
$PY src/axr/test/randq.py --db_uri "$HU" --n 2000 --seed 0 || { log "RANDQ_FAILED"; exit 1; }
hstop
n=$(unforced); log "T1 unforced description mismatches: $n"; [ "$n" = 0 ] || { log "UNFORCED_MISMATCH"; exit 1; }

log "T2 forced mismatches"; hstart "-c axr.test_desc_mismatch=on"
$PY src/axr/test/regress.py --db_uri "$HU"
$PY src/axr/test/tpch_gold.py --db_uri "$HU" --min_cost 0 --set axr.policy=all
$PY src/axr/test/correctness.py --db_uri "$HU" --run runs/agentdb_tpch/SF1_N4 --mode subplan --min_cost 0 \
  --set axr.policy=all
$PY src/axr/test/inflight.py --db_uri "$HU" | tee /tmp/hy_e11_inflight.out
passed /tmp/hy_e11_inflight.out
$PGA/bin/psql -h $H1 -U postgres -d tpch -Atc "SELECT axr_stats()"
hstop
log "T2 forced: $(grep -c 'axr: description mismatch (forced)' $H1/logfile || true); unforced: $(unforced)"
[ "$(unforced)" = 0 ] || { log "UNFORCED_MISMATCH"; exit 1; }
log "E11_TESTS_DONE"
