#!/usr/bin/env bash
# Build PostgreSQL from source (server headers + PGXS are needed for the C extension; pgserver ships neither).
#   scripts/build_pg.sh <prefix> [release|assert]
# release: -O2 -g (performance experiments); assert: --enable-cassert -O0 -g (development/debugging).
set -euo pipefail
PREFIX=${1:?prefix}; KIND=${2:-release}; VER=${PG_VERSION:-16.6}
SRC=${PG_SRC_DIR:-/tmp/pg_src_$VER}
mkdir -p "$SRC"
[[ -s "$SRC/postgresql-$VER.tar.bz2" ]] || curl -fsSL -o "$SRC/postgresql-$VER.tar.bz2" \
  "https://ftp.postgresql.org/pub/source/v$VER/postgresql-$VER.tar.bz2"
B="$SRC/build_$KIND"; rm -rf "$B"; mkdir -p "$B"
tar -xjf "$SRC/postgresql-$VER.tar.bz2" -C "$B" --strip-components=1
cd "$B"
if [[ "$KIND" == assert ]]; then
  ./configure --prefix="$PREFIX" --enable-debug --enable-cassert --without-readline --without-icu CFLAGS="-O0 -g" >/dev/null
else
  ./configure --prefix="$PREFIX" --enable-debug --without-readline --without-icu CFLAGS="-O2 -g" >/dev/null
fi
make -s -j32 >/dev/null 2>&1 || make -j32
make -s install >/dev/null
make -s -C contrib/pg_stat_statements install >/dev/null
echo "installed $("$PREFIX/bin/pg_config" --version) ($KIND) -> $PREFIX"
