#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Stop the supervisor and the server. Deletes nothing except its own pid/socket files.
set -u
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"

if pid_alive "$SUP_PID" "supervise.sh"; then
    p="$(cat "$SUP_PID")"
    kill -TERM "$p" 2>/dev/null
    for _ in $(seq 1 100); do kill -0 "$p" 2>/dev/null || break; sleep 0.1; done
    kill -0 "$p" 2>/dev/null && { echo "supervisor $p did not stop" >&2; exit 1; }
    echo "supervisor stopped (pid $p)"
else
    echo "supervisor not running"
fi

if pid_alive "$SRV_PID" "grobie_memory_bank"; then
    p="$(cat "$SRV_PID")"
    kill -TERM "$p" 2>/dev/null
    for _ in $(seq 1 50); do kill -0 "$p" 2>/dev/null || break; sleep 0.1; done
    echo "server stopped (pid $p)"
fi
exit 0
