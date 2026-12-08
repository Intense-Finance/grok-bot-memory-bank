# SPDX-License-Identifier: GPL-3.0-or-later
# Shared settings for the memory-bank service scripts. All paths come from the
# config file / environment (see README), resolved by `python3 -m grobie_memory_bank config`.
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
export PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}"
# The scripts must never trigger the client's auto-start (start.sh -> status.sh -> client would loop).
export MEMORY_BANK_NO_AUTOSTART=1

if ! eval "$("$PYTHON" -m grobie_memory_bank config --shell 2>/dev/null)" || [ -z "${MB_STATE:-}" ]; then
    echo "error: could not read settings (is python3 3.9+ installed?)" >&2
    exit 2
fi
STATE="$MB_STATE"
SOCK="$MB_SOCK"
DB="$MB_DB"
LOG="$STATE/service.log"
SUP_PID="$STATE/supervisor.pid"
SRV_PID="$STATE/server.pid"
CLIENT="$STATE/bin/gmb"
REINDEX_INTERVAL="$MB_INTERVAL"
# Health-check queries (space-separated), tried in order; healthy if any returns a result.
HEALTH_QUERIES="${MEMORY_BANK_HEALTH_QUERY:-$MB_HEALTH_QUERY}"

mkdir -p -m 700 "$STATE"
export MEMORY_BANK_DIR="$MB_DATA" MEMORY_BANK_CONFIG="$MB_CONFIG"

ts() { date +%Y-%m-%dT%H:%M:%S%:z; }

pid_alive() {  # pid_alive FILE PATTERN
    local f="$1" pat="$2" p
    [ -f "$f" ] || return 1
    p="$(cat "$f" 2>/dev/null)"
    [ -n "$p" ] && kill -0 "$p" 2>/dev/null || return 1
    tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | grep -q -- "$pat"
}

# Install the `gmb` client into $STATE/bin: the C build when a compiler exists,
# otherwise the pure-Python client (MEMORY_BANK_NO_CC=1 forces it). Rebuilt when the source is newer.
build_client() {
    mkdir -p -m 700 "$STATE/bin"
    local csrc="$REPO/client/gmb.c" pysrc="$REPO/client/gmb.py"
    if [ -z "${MEMORY_BANK_NO_CC:-}" ] && command -v cc >/dev/null 2>&1; then
        if [ ! -x "$CLIENT" ] || [ "$csrc" -nt "$CLIENT" ] || head -c 2 "$CLIENT" | grep -q '^#!'; then
            if cc -O2 -o "$CLIENT.tmp" "$csrc" 2>/dev/null; then
                mv -f "$CLIENT.tmp" "$CLIENT"; return 0
            fi
            rm -f "$CLIENT.tmp"
        else
            return 0
        fi
    fi
    # no compiler (or the build failed): pure-Python client
    if [ ! -x "$CLIENT" ] || [ "$pysrc" -nt "$CLIENT" ] || ! head -c 2 "$CLIENT" | grep -q '^#!'; then
        { printf '#!/usr/bin/env python3\n'; cat "$pysrc"; } > "$CLIENT.tmp" && chmod +x "$CLIENT.tmp" && mv -f "$CLIENT.tmp" "$CLIENT"
        echo "note: no C compiler, installed the pure-Python gmb client (slower start-up, same results)" >&2
    fi
}
