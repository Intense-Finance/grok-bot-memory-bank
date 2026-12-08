#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# grok-bot-memory-bank installer: one command, safe to re-run.
#
#   curl -fsSL https://raw.githubusercontent.com/Intense-Finance/grok-bot-memory-bank/main/install.sh | bash
#   # or, from a clone:   ./install.sh
#
# What it does: gets/updates the code, writes a config (if there is none), builds the
# `gmb` client (C when a compiler exists, pure Python otherwise), makes the first index,
# starts the always-on service and health-checks it. Standard library Python only.
#
# Options (or the matching environment variables):
#   --install-dir DIR   where the code lives         (MEMORY_BANK_INSTALL_DIR; default
#                       /workspace/tools/grok-bot-memory-bank, else ~/.local/share/grok-bot-memory-bank)
#   --data-dir DIR      index, socket, log           (MEMORY_BANK_DIR; default /workspace/memory-bank,
#                       else ~/.local/share/memory-bank)
#   --workspace DIR     folder whose top-level folders get indexed (MEMORY_BANK_WORKSPACE;
#                       default /workspace, else $HOME)
#   --no-index          skip the first synchronous index (the service fills it in the background)
#   --no-start          install only
#   --no-link           do not symlink gmb into ~/.local/bin
set -euo pipefail

REPO_URL="${MEMORY_BANK_REPO_URL:-https://github.com/Intense-Finance/grok-bot-memory-bank.git}"
TARBALL_URL="${MEMORY_BANK_TARBALL_URL:-https://codeload.github.com/Intense-Finance/grok-bot-memory-bank/tar.gz/refs/heads/main}"

say()  { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

main() {
    local install_dir="${MEMORY_BANK_INSTALL_DIR:-}" data_dir="${MEMORY_BANK_DIR:-}" workspace="${MEMORY_BANK_WORKSPACE:-}"
    local do_index=1 do_start=1 do_link=1
    while [ $# -gt 0 ]; do
        case "$1" in
            --install-dir) install_dir="${2:?}"; shift ;;
            --data-dir) data_dir="${2:?}"; shift ;;
            --workspace) workspace="${2:?}"; shift ;;
            --no-index) do_index=0 ;;
            --no-start) do_start=0 ;;
            --no-link) do_link=0 ;;
            -h|--help) sed -n '2,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; return 0 ;;
            *) die "unknown option: $1" ;;
        esac
        shift
    done

    # ---- python -----------------------------------------------------------
    command -v python3 >/dev/null 2>&1 || die "python3 is required (3.9 or newer)"
    python3 - <<'PY' || die "python3 3.9+ with sqlite3 FTS5 is required"
import sqlite3, sys
if sys.version_info < (3, 9):
    raise SystemExit(1)
c = sqlite3.connect(":memory:")
c.execute("create virtual table t using fts5(x)")
PY

    # ---- code -------------------------------------------------------------
    local here=""
    if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
        here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    fi
    if [ -n "$here" ] && [ -d "$here/grobie_memory_bank" ] && [ -z "$install_dir" ]; then
        install_dir="$here"   # running from a clone: use it in place
        say "using the code in $install_dir"
    else
        if [ -z "$install_dir" ]; then
            if [ -d /workspace ]; then install_dir=/workspace/tools/grok-bot-memory-bank
            else install_dir="$HOME/.local/share/grok-bot-memory-bank"; fi
        fi
        install_dir="$(mkdir -p "$(dirname "$install_dir")" && cd "$(dirname "$install_dir")" && pwd)/$(basename "$install_dir")"
        if [ -d "$install_dir/.git" ]; then
            say "updating $install_dir"
            git -C "$install_dir" pull --ff-only --quiet || warn "could not fast-forward; keeping the current code"
        elif [ -d "$install_dir/grobie_memory_bank" ]; then
            say "using existing code in $install_dir"
        elif [ -e "$install_dir" ] && [ -n "$(ls -A "$install_dir" 2>/dev/null)" ]; then
            die "$install_dir exists and is not a memory-bank checkout; choose another --install-dir"
        elif command -v git >/dev/null 2>&1; then
            say "cloning into $install_dir"
            git clone --quiet --depth 1 "$REPO_URL" "$install_dir"
        elif command -v curl >/dev/null 2>&1 && command -v tar >/dev/null 2>&1; then
            say "downloading into $install_dir (no git found)"
            mkdir -p "$install_dir"
            curl -fsSL "$TARBALL_URL" | tar -xz --strip-components=1 -C "$install_dir"
        else
            die "need git, or curl and tar, to fetch the code"
        fi
    fi
    chmod +x "$install_dir"/service/*.sh "$install_dir/install.sh" 2>/dev/null || true

    # ---- config -----------------------------------------------------------
    local cfg="${MEMORY_BANK_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/memory-bank/config}"
    if [ -z "$data_dir" ]; then
        if [ -d /workspace ]; then data_dir=/workspace/memory-bank; else data_dir="$HOME/.local/share/memory-bank"; fi
    fi
    if [ -f "$cfg" ]; then
        say "keeping the existing config $cfg"
        grep -q '^[[:space:]]*repo[[:space:]]*=' "$cfg" || printf 'repo = %s\n' "$install_dir" >> "$cfg"
    else
        say "writing config $cfg"
        mkdir -p "$(dirname "$cfg")"
        {
            echo "# grok-bot-memory-bank config. Plain 'key = value' lines; see the README for every key."
            echo "data_dir = $data_dir"
            echo "repo = $install_dir"
            [ -n "$workspace" ] && echo "workspace = $workspace"
            echo "# Every top-level folder of the workspace is indexed automatically. Add more:"
            echo "# root = /some/other/folder"
            echo "# exclude = some-folder-name-or-glob"
            echo "# reindex_interval = 600"
        } > "$cfg"
    fi
    export MEMORY_BANK_CONFIG="$cfg"
    [ -n "$workspace" ] && export MEMORY_BANK_WORKSPACE="$workspace"

    # ---- client, first index, service ------------------------------------
    # shellcheck disable=SC1091
    . "$install_dir/service/common.sh"
    say "data dir: $MB_DATA"
    build_client
    if [ -x "$CLIENT" ]; then say "client: $CLIENT ($(head -c 2 "$CLIENT" | grep -q '^#!' && echo 'pure Python' || echo 'C'))"; fi

    if [ "$do_index" = 1 ] && [ ! -s "$DB" ]; then
        say "making the first index (this can take a while on a big workspace)"
        "$PYTHON" -m grobie_memory_bank index
    elif [ "$do_index" = 1 ]; then
        say "index already exists; the service keeps it current"
    fi

    if [ "$do_start" = 1 ]; then
        say "starting the service"
        bash "$install_dir/service/start.sh" || die "the service did not become healthy; see $LOG"
    fi

    # ---- put gmb on PATH --------------------------------------------------
    if [ "$do_link" = 1 ] && [ -x "$CLIENT" ]; then
        local bindir="$HOME/.local/bin"
        mkdir -p "$bindir"
        if [ -e "$bindir/gmb" ] && [ ! -L "$bindir/gmb" ]; then
            warn "$bindir/gmb already exists and is not a link; leaving it. Use $CLIENT"
        else
            ln -sfn "$CLIENT" "$bindir/gmb"
            case ":$PATH:" in *":$bindir:"*) ;; *) warn "$bindir is not on your PATH; add it, or call $CLIENT" ;; esac
        fi
    fi

    cat <<DONE

Installed.
  search:   gmb "what you are looking for"      (starts the service itself if it is down)
  health:   $install_dir/service/status.sh
  stop:     $install_dir/service/stop.sh
  config:   $cfg
  data:     $MB_DATA
Teach your Grok Bot to use it: save skills/memory-bank/SKILL.md from the repo as a skill (see the README).
DONE
}

main "$@"
