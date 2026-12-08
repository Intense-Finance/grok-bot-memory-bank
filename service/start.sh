#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Idempotent start: builds the fast client if needed, starts the supervisor
# (which runs the server) unless it is already running, then health-checks.
# Safe to run any time, e.g. from a periodic health check after a reboot.
set -u
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"

if ! build_client; then
    echo "warning: no C compiler; the fast client is unavailable (use: python3 -m grobie_memory_bank search)" >&2
fi

if pid_alive "$SUP_PID" "supervise.sh"; then
    echo "supervisor already running (pid $(cat "$SUP_PID"))"
else
    echo "$(ts) [start] launching supervisor" >>"$LOG"
    setsid nohup bash "$REPO/service/supervise.sh" >/dev/null 2>&1 < /dev/null &
    for _ in $(seq 1 50); do
        pid_alive "$SUP_PID" "supervise.sh" && break
        sleep 0.1
    done
    if pid_alive "$SUP_PID" "supervise.sh"; then
        echo "supervisor started (pid $(cat "$SUP_PID"))"
    else
        echo "supervisor failed to start; see $LOG" >&2
        exit 1
    fi
fi

exec bash "$REPO/service/status.sh" --wait 15
