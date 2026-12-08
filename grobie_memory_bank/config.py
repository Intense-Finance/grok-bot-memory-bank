# SPDX-License-Identifier: GPL-3.0-or-later
"""Settings: where the data lives, what gets indexed, how the service behaves.

Resolution order for every setting: environment variable, then the config
file, then a built-in default. Nothing here depends on one particular box.

Config file (plain ``key = value`` lines, ``#`` comments, repeatable keys for
lists), default ``~/.config/memory-bank/config``:

    data_dir          where mb.sqlite and service/ (socket, log, pidfiles) live
    repo              the install directory (used by `gmb` to auto-start the service)
    workspace         parent whose top-level folders are indexed automatically
    auto_roots        1 (default) or 0: index every top-level folder of `workspace`
    root              extra folder or file to index (repeatable)
    exclude           extra glob to skip, matched on names or full paths (repeatable)
    reindex_interval  seconds between incremental passes (default 600; 0 = off)
    max_mb            skip files larger than this (default 2)
    health_query      query used by service/status.sh (default: the)

Environment: MEMORY_BANK_CONFIG, MEMORY_BANK_DIR, MEMORY_BANK_DB,
MEMORY_BANK_SOCKET, MEMORY_BANK_WORKSPACE, MEMORY_BANK_REINDEX_INTERVAL.
"""

from __future__ import annotations

import fnmatch
import os
import shlex

from . import core

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Skipped everywhere (in addition to the built-in skips in core.py).
DEFAULT_EXCLUDES = ["*backup*", "squashfs-root", "wp-includes", "wp-admin", "wordpress", "vendor"]

# Top-level folders that are never indexed automatically: they are wiped when a
# Grok Bot box is replaced, or are tool caches. Dot-named folders are skipped too.
VOLATILE_TOP_LEVEL = ["dist", "build", "out", "coverage", "target", "browser-cdp", "screenshots"]

# Optional skills folder of a Grok Bot box, indexed when it exists.
SKILLS_DIRS = ["~/agent-data/workflows"]

DEFAULT_INTERVAL = 600.0


def config_path() -> str:
    p = os.environ.get("MEMORY_BANK_CONFIG")
    if p:
        return os.path.expanduser(p)
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "memory-bank", "config")


def parse_config(path: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                out.setdefault(k.strip().lower(), []).append(os.path.expanduser(v) if v.startswith("~") else v)
    except FileNotFoundError:
        pass
    return out


def default_data_dir() -> str:
    if os.path.isdir("/workspace"):
        return "/workspace/memory-bank"
    return os.path.join(os.path.expanduser("~"), ".local", "share", "memory-bank")


def _first(cfg, key, default=None):
    v = cfg.get(key)
    return v[-1] if v else default


def _flag(v, default=True):
    if v is None:
        return default
    return str(v).strip().lower() not in ("0", "no", "false", "off", "")


class Settings:
    def __init__(self, cfg_path: str | None = None):
        self.config_file = cfg_path or config_path()
        self.cfg = parse_config(self.config_file)
        env = os.environ
        self.data_dir = os.path.abspath(os.path.expanduser(
            env.get("MEMORY_BANK_DIR") or _first(self.cfg, "data_dir") or default_data_dir()))
        self.state_dir = os.path.join(self.data_dir, "service")
        self.db = os.path.abspath(os.path.expanduser(
            env.get("MEMORY_BANK_DB") or env.get("GROBIE_MB_DB") or os.path.join(self.data_dir, "mb.sqlite")))
        self.socket = (env.get("MEMORY_BANK_SOCKET") or env.get("GROBIE_MB_SOCKET")
                       or os.path.join(self.state_dir, "mb.sock"))
        self.repo = os.path.abspath(os.path.expanduser(env.get("MEMORY_BANK_REPO") or _first(self.cfg, "repo") or REPO_DIR))
        ws = env.get("MEMORY_BANK_WORKSPACE") or _first(self.cfg, "workspace")
        if not ws:
            ws = "/workspace" if os.path.isdir("/workspace") else os.path.expanduser("~")
        self.workspace = os.path.abspath(os.path.expanduser(ws))
        self.auto_roots = _flag(_first(self.cfg, "auto_roots"), True)
        self.extra_roots = list(self.cfg.get("root", []))
        self.extra_excludes = list(self.cfg.get("exclude", []))
        iv = env.get("MEMORY_BANK_REINDEX_INTERVAL") or _first(self.cfg, "reindex_interval")
        self.reindex_interval = float(iv) if iv not in (None, "") else DEFAULT_INTERVAL
        self.max_mb = float(_first(self.cfg, "max_mb", core.DEFAULT_MAX_BYTES / 1048576))
        self.health_query = _first(self.cfg, "health_query", "the")

    # ---- what to index --------------------------------------------------
    def excludes(self) -> list[str]:
        """Globs passed to the indexer: defaults, config, plus the data dir and the install dir."""
        out = list(DEFAULT_EXCLUDES) + self.extra_excludes
        for p in (self.data_dir, self.repo, os.path.dirname(self.db)):
            if p not in out:
                out.append(p)
        return out

    def roots(self) -> list[str]:
        """Folders to scan this pass: every top-level folder of the workspace (recomputed
        each time, so new folders appear automatically), the skills folder if present,
        and the explicit roots from the config. Roots inside another root are dropped."""
        ex = self.excludes()
        found: list[str] = []
        if self.auto_roots and os.path.isdir(self.workspace):
            try:
                names = sorted(os.listdir(self.workspace))
            except OSError:
                names = []
            for name in names:
                full = os.path.join(self.workspace, name)
                if name.startswith(".") or name in VOLATILE_TOP_LEVEL or name in core.SKIP_DIRS:
                    continue
                if core._match_any(name, core.SKIP_DIR_GLOBS):
                    continue
                if any(fnmatch.fnmatch(full, g) or fnmatch.fnmatch(name, g) for g in ex):
                    continue
                if os.path.islink(full) or not os.path.isdir(full):
                    continue
                found.append(full)
        for d in SKILLS_DIRS:
            d = os.path.expanduser(d)
            if os.path.isdir(d):
                found.append(os.path.abspath(d))
        for r in self.extra_roots:
            r = os.path.abspath(os.path.expanduser(r))
            if os.path.exists(r):
                found.append(r)
        return dedupe_roots(found)

    def prune_scope(self) -> list[str]:
        """Index rows under these prefixes that were not seen in a pass are removed
        (so a deleted or newly excluded top-level folder drops out of the index)."""
        return [self.workspace] if self.auto_roots else []

    def shell_vars(self) -> str:
        pairs = {
            "MB_CONFIG": self.config_file, "MB_DATA": self.data_dir, "MB_STATE": self.state_dir,
            "MB_DB": self.db, "MB_SOCK": self.socket, "MB_REPO": self.repo,
            "MB_INTERVAL": f"{self.reindex_interval:g}", "MB_HEALTH_QUERY": self.health_query,
        }
        return "\n".join(f"{k}={shlex.quote(v)}" for k, v in pairs.items())


def dedupe_roots(roots: list[str]) -> list[str]:
    roots = sorted(set(roots), key=lambda p: (p.count(os.sep), p))
    kept: list[str] = []
    for r in roots:
        if any(r == k or r.startswith(k.rstrip(os.sep) + os.sep) for k in kept if os.path.isdir(k)):
            continue
        kept.append(r)
    return kept
