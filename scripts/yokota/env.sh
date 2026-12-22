# Paths for the sigmod project on Yokota (sourced by every job; see "Yokota 项目目录说明").
export SIGMOD_ROOT=$HOME/workspace
export SIGMOD_CODE=$SIGMOD_ROOT/sigmod
export SIGMOD_ENV=$SIGMOD_ROOT/envs/sigmod
export SIGMOD_DATA=$SIGMOD_ROOT/data/sigmod
export SIGMOD_RUNS=$SIGMOD_ROOT/runs/sigmod
export SIGMOD_LOGS=$SIGMOD_ROOT/logs/sigmod
export PG=$SIGMOD_ENV/pg16                 # PostgreSQL 16.6 release build (+ AXR), shared via /home
export PY=$SIGMOD_ENV/venv/bin/python
export AXR_LC_CTYPE=en_US.UTF-8            # Yokota nodes have no zh_CN locale (old servers used zh_CN ctype)
# node-local work directory (local SSD); the scripts use the old /tmp/sigmod_* paths, which we symlink into it
export SIGMOD_LOCAL=${TMPDIR:-/tmp}/sigmod_local
