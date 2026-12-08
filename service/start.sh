#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Idempotent start: installs the fast client if needed, starts the supervisor
# (which runs the server) unless it is already running, then health-checks.
# Safe to run any time, e.g. from a health check after a reboot or box replacement.
#   start.sh [--no-wait]   do not wait for / run the health check (used by `gmb` auto-start)
set -u
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"

build_client || echo "warning: could not install the gmb client" >&2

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

[ "${1:-}" = "--no-wait" ] && exit 0
exec bash "$REPO/service/status.sh" --wait 15
