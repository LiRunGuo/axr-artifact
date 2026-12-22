#!/usr/bin/env bash
# PLAN_E9.md Amendment 2: random-query differential test on 4-server, TPC-H SF1, assertion-enabled build.
set -euo pipefail
cd "$(dirname "$0")/../.."
PGA=/tmp/sigmod_pg16_assert
D=/tmp/sigmod_tpch_sf1
until grep -q E9TEST_DONE runs/logs/e9_test_attr.log 2>/dev/null; do
  pgrep -f "^bash pilot/platform2/test_attr" >/dev/null || { echo "attribution test neither running nor done: abort"; exit 1; }
  sleep 60
done
B=/tmp/axr_build_assert; rm -rf $B; cp -r src/axr $B
(cd $B && make PG_CONFIG=$PGA/bin/pg_config clean >/dev/null && make PG_CONFIG=$PGA/bin/pg_config 2>&1 \
  | { grep -E "warning:|error:" || true; } && make PG_CONFIG=$PGA/bin/pg_config install >/dev/null)
$PGA/bin/pg_ctl -D $D -m fast stop >/dev/null 2>&1 || true
$PGA/bin/pg_ctl -D $D -o "-k $D -h '' -c shared_preload_libraries=axr" -l $D/logfile -w start >/dev/null
echo "== randq $(git log --oneline -1) $(date) $($PGA/bin/psql -h $D -U postgres -d tpch -Atc 'SHOW debug_assertions')"
.venv/bin/python src/axr/test/randq.py --db_uri "postgresql://postgres@/tpch?host=$D" --n 2000 --seed 0 || echo "RANDQ_FAILED rc=$?"
$PGA/bin/pg_ctl -D $D -m fast stop >/dev/null
echo "RANDQ_DONE $(date)"
