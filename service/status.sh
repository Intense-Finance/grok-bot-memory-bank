#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Health check: supervisor + server alive, and a real search through the socket
# returns results. Exit 0 = healthy, 1 = unhealthy.
#   status.sh [--wait SECONDS]   wait up to SECONDS for the service to become healthy
set -u
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"

wait_s=0
[ "${1:-}" = "--wait" ] && wait_s="${2:-10}"

run_query() {  # run_query QUERY -> sets out, rc
    if [ -x "$CLIENT" ]; then
        out="$("$CLIENT" --no-autostart --socket "$SOCK" -n 3 "$1" 2>&1)"; rc=$?
    else
        out="gmb client not installed (run service/start.sh)"; rc=3
    fi
}

check() {
    sup=no; srv=no; query=no; used=""
    pid_alive "$SUP_PID" "supervise.sh" && sup="yes (pid $(cat "$SUP_PID"))"
    pid_alive "$SRV_PID" "grobie_memory_bank --db" && srv="yes (pid $(cat "$SRV_PID"))"
    for q in $HEALTH_QUERIES; do
        [ -n "$q" ] || continue
        used="$q"
        run_query "$q"
        if [ "$rc" -eq 0 ] && printf '%s' "$out" | grep -qE '^ *1\. '; then
            query="ok"; break
        fi
        query="FAILED (rc=$rc)"
    done
}

deadline=$(( $(date +%s) + wait_s ))
while :; do
    check
    case "$sup$srv$query" in yes*yes*ok) break ;; esac
    [ "$(date +%s)" -ge "$deadline" ] && break
    sleep 0.5
done

echo "supervisor: $sup"
echo "server:     $srv"
echo "socket:     $SOCK $( [ -S "$SOCK" ] && stat -c '(%a)' "$SOCK" || echo '(missing)')"
echo "query:      $query  [\"$used\"]"
printf '%s\n' "$out" | head -2 | sed 's/^/            /'
echo "data:       $MB_DATA   (config: $MB_CONFIG)"
echo "log:        $LOG"
case "$sup$srv$query" in
    yes*yes*ok) echo "status:     HEALTHY"; exit 0 ;;
    *) echo "status:     UNHEALTHY"; exit 1 ;;
esac
