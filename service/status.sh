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
        out="$("$CLIENT" --socket "$SOCK" -n 3 "$1" 2>&1)"; rc=$?
    else
        out="$(GROBIE_MB_SOCKET="$SOCK" "$PYTHON" -c '
import json, os, socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.connect(os.environ["GROBIE_MB_SOCKET"])
s.sendall(b"GMB1 " + json.dumps({"op": "search", "query": sys.argv[1], "limit": 3}).encode() + b"\n")
data = b""
while True:
    part = s.recv(65536)
    if not part: break
    data += part
hdr, body = data.split(b"\n", 1)
sys.stdout.write(body.decode())
sys.exit(int(hdr.split()[1]))
' "$1" 2>&1)"; rc=$?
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
echo "log:        $LOG"
case "$sup$srv$query" in
    yes*yes*ok) echo "status:     HEALTHY"; exit 0 ;;
    *) echo "status:     UNHEALTHY"; exit 1 ;;
esac
