#!/usr/bin/env bash
# Logic test of the E9 Part E pipeline (PLAN_E9.md Amendment 1) on the SF1 TPC-H recording, 4-server; not reported.
set -euo pipefail
cd "$(dirname "$0")/../.."
PGR=/tmp/sigmod_pg16
PY=.venv/bin/python
D=/tmp/sigmod_tpch_sf1
U="postgresql://postgres@/tpch?host=$D"
R=runs/agentdb_tpch/SF1_N4
C5="--set axr.coverage=full --set axr.superset=on --set axr.policy=cost --set axr.evict=lru --set axr.max_entry_mb=0"
$PGR/bin/pg_ctl -D $D -m fast stop >/dev/null 2>&1 || true
$PGR/bin/pg_ctl -D $D -o "-k $D -h '' -c shared_preload_libraries=axr" -l $D/logfile -w start >/dev/null
P="$PGR/bin/psql -h $D -U postgres -d tpch -v ON_ERROR_STOP=1 -Atqc"
$P "ALTER SYSTEM SET axr.event_log = on" >/dev/null; $P "SELECT pg_reload_conf()" >/dev/null
rm -f $D/axr_events.csv
$PY src/axr/test/correctness.py --db_uri "$U" --run $R --mode subplan --min_cost 100000 --exact $C5 | tail -1
cp "$(ls -t runs/axr_tests/correctness_*.json | head -1)" runs/axr_tests/e9test_N4_seq_C5.json
mv $D/axr_events.csv runs/axr_tests/events_e9test_N4_seq_C5.csv
$PY src/axr/bench/replay.py --db_uri "$U" --run $R --mode off --tag E9testc0_N4_C0_r1 --digest | tail -c 300
for c in C5 C6; do
  inf=off; [ $c = C6 ] && inf=on
  rm -f $D/axr_events.csv
  $PY src/axr/bench/replay.py --db_uri "$U" --run $R --mode subplan --min_cost 100000 --tag E9test_N4_${c}_r1 --digest \
    $C5 --set axr.inflight=$inf | tail -c 300
  mv $D/axr_events.csv runs/axr_tests/events_e9test_N4_conc_$c.csv
done
$P "ALTER SYSTEM SET axr.event_log = off" >/dev/null; $P "SELECT pg_reload_conf()" >/dev/null
$PY src/axr/bench/attribution.py --wls N4 --tag e9test --prefix E9test --c0prefix E9testc0 \
  --out runs/axr_tests/e9test_attribution.json
$PGR/bin/pg_ctl -D $D -m fast stop >/dev/null
echo E9TEST_DONE
