#!/bin/bash
# pgpool_ctl.sh <dir> <port> <backend_socket_dir> <cache on|off> {start|restart|stop}
# One pgpool-II instance (raw mode, no pooling, one PostgreSQL backend over its unix socket), config and state in <dir>.
set -euo pipefail
D=$1; PORT=$2; BACK=$3; CACHE=$4; CMD=$5
source $HOME/workspace/sigmod/scripts/yokota/env.sh
PP=$SIGMOD_ENV/pgpool/bin/pgpool
mkdir -p $D/oiddir
stop() { [ -f $D/pgpool.pid ] && $PP -f $D/pgpool.conf -m fast stop >/dev/null 2>&1 || true; for i in $(seq 50); do [ -f $D/pgpool.pid ] || break; sleep 0.2; done; rm -rf $D/oiddir/*; }
writeconf() {
cat > $D/pgpool.conf <<CONF
backend_clustering_mode = 'raw'
listen_addresses = ''
port = $PORT
unix_socket_directories = '$D'
pcp_listen_addresses = ''
pcp_port = $((PORT + 100))
pcp_socket_dir = '$D'
backend_hostname0 = '$BACK'
backend_port0 = 5432
backend_weight0 = 1
backend_flag0 = 'DISALLOW_TO_FAILOVER'
num_init_children = 64
max_pool = 1
connection_cache = off
enable_pool_hba = off
load_balance_mode = off
health_check_period = 0
failover_on_backend_error = off
memory_cache_enabled = $CACHE
memqcache_method = 'shmem'
memqcache_oiddir = '$D/oiddir'
pid_file_name = '$D/pgpool.pid'
logdir = '$D'
log_destination = 'stderr'
CONF
}
start() { writeconf; $PP -f $D/pgpool.conf -n > $D/pgpool.log 2>&1 &
  for i in $(seq 100); do [ -S $D/.s.PGSQL.$PORT ] && return 0; sleep 0.2; done; echo "pgpool did not start"; tail $D/pgpool.log; exit 1; }
case $CMD in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
esac
