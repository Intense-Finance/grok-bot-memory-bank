# SPDX-License-Identifier: GPL-3.0-or-later
# Shared settings for the memory-bank service scripts.
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE="${GROBIE_MB_STATE:-/workspace/grobie/memory-bank-data/service}"
SOCK="${GROBIE_MB_SOCKET:-$STATE/mb.sock}"
LOG="$STATE/service.log"
SUP_PID="$STATE/supervisor.pid"
SRV_PID="$STATE/server.pid"
CLIENT="$STATE/bin/gmb"
DB="${GROBIE_MB_DB:-/workspace/grobie/memory-bank-data/mb.sqlite}"
REINDEX_INTERVAL="${GROBIE_MB_REINDEX_INTERVAL:-600}"
# Health-check queries (space-separated), tried in order; healthy if any returns a result.
HEALTH_QUERIES="${GROBIE_MB_HEALTH_QUERY:-the}"
PYTHON="${PYTHON:-python3}"

mkdir -p -m 700 "$STATE"
export PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}"

ts() { date +%Y-%m-%dT%H:%M:%S%:z; }

pid_alive() {  # pid_alive FILE PATTERN
    local f="$1" pat="$2" p
    [ -f "$f" ] || return 1
    p="$(cat "$f" 2>/dev/null)"
    [ -n "$p" ] && kill -0 "$p" 2>/dev/null || return 1
    tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | grep -q -- "$pat"
}

build_client() {  # build the C client into $STATE/bin if missing or older than the source
    local src="$REPO/client/gmb.c"
    mkdir -p -m 700 "$STATE/bin"
    if [ ! -x "$CLIENT" ] || [ "$src" -nt "$CLIENT" ]; then
        if command -v cc >/dev/null 2>&1; then
            cc -O2 -o "$CLIENT.tmp" "$src" && mv -f "$CLIENT.tmp" "$CLIENT"
        else
            return 1
        fi
    fi
}
