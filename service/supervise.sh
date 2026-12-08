#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Supervisor loop: keeps `grobie-memory-bank serve` running, restarting it with
# exponential backoff (1 s, 2 s, 4 s ... capped at 60 s; reset after 5 min up).
# Started by start.sh with setsid/nohup. Stop it with stop.sh.
set -u
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"

exec 8>"$STATE/supervisor.lock"
if ! flock -n 8; then
    echo "$(ts) [supervisor] another supervisor holds the lock; exiting" >>"$LOG"
    exit 0
fi
echo $$ >"$SUP_PID"

child=""
stopping=0
on_term() {
    stopping=1
    [ -n "$child" ] && kill -TERM "$child" 2>/dev/null
}
trap on_term TERM INT

backoff=1
echo "$(ts) [supervisor $$] started (repo $REPO, reindex every ${REINDEX_INTERVAL}s)" >>"$LOG"
while [ "$stopping" -eq 0 ]; do
    start=$(date +%s)
    if pid_alive "$SRV_PID" "grobie_memory_bank --db"; then
        # Adopt a server left behind by a previous supervisor (e.g. supervisor was killed).
        child="$(cat "$SRV_PID")"
        adopted=1
        echo "$(ts) [supervisor $$] adopting running server pid $child" >>"$LOG"
    else
        adopted=0
        "$PYTHON" -m grobie_memory_bank --db "$DB" serve --state-dir "$STATE" --socket "$SOCK" \
            --reindex-interval "$REINDEX_INTERVAL" >>"$LOG" 2>&1 8>&- &
        child=$!
    fi
    rc=0
    while kill -0 "$child" 2>/dev/null && tr '\0' ' ' < "/proc/$child/cmdline" 2>/dev/null | grep -q "serve"; do
        if [ "$adopted" -eq 0 ]; then
            wait "$child"; rc=$?
            # wait returns early when a trapped signal arrives; loop re-checks the child
        else
            sleep 2 & wait $!
        fi
        [ "$stopping" -eq 1 ] && ! kill -0 "$child" 2>/dev/null && break
    done
    [ "$adopted" -eq 1 ] && rc="adopted-exited"
    child=""
    [ "$stopping" -eq 1 ] && break
    ran=$(( $(date +%s) - start ))
    if [ "$ran" -ge 300 ]; then backoff=1; fi
    echo "$(ts) [supervisor $$] server exited rc=$rc after ${ran}s; restarting in ${backoff}s" >>"$LOG"
    sleep "$backoff" &
    wait $!
    backoff=$(( backoff * 2 )); [ "$backoff" -gt 60 ] && backoff=60
done
echo "$(ts) [supervisor $$] stopped" >>"$LOG"
[ "$(cat "$SUP_PID" 2>/dev/null)" = "$$" ] && rm -f "$SUP_PID"
exit 0
