# SPDX-License-Identifier: GPL-3.0-or-later
"""Command line interface."""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__, core, server


def _human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _db(args) -> str:
    return args.db or os.environ.get("GROBIE_MB_DB") or core.DEFAULT_DB


def cmd_index(args) -> int:
    conn = core.connect(_db(args))
    opts = core.Options(max_bytes=int(args.max_mb * 1024 * 1024), extra_exclude=args.exclude or [])

    def progress(rep):
        if not args.quiet:
            print(f"  ... {rep.seen} files seen, {rep.added} added, {rep.updated} updated",
                  file=sys.stderr)

    rep = core.index_paths(conn, args.paths, opts, prune=not args.no_prune,
                           db_path=_db(args), progress=progress)
    if args.optimize:
        core.optimize(conn)
    out = {
        "seconds": round(rep.seconds, 2), "seen": rep.seen, "added": rep.added,
        "updated": rep.updated, "unchanged": rep.unchanged, "touched": rep.touched,
        "removed": rep.removed, "skipped_binary": rep.skipped_binary,
        "skipped_secret": rep.skipped_secret, "chunks_written": rep.chunks_written,
        "bytes_read": rep.bytes_read, "errors": rep.errors, **rep.walk_counters,
    }
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"indexed in {rep.seconds:.1f}s: {rep.seen} candidate files "
              f"({rep.added} new, {rep.updated} changed, {rep.unchanged} unchanged, "
              f"{rep.touched} touched, {rep.removed} removed), "
              f"{rep.chunks_written} chunks written, {_human(rep.bytes_read)} read")
        skipped = {k: v for k, v in rep.walk_counters.items()}
        skipped.update({"binary": rep.skipped_binary, "secret_key": rep.skipped_secret})
        print("skipped: " + ", ".join(f"{k}={v}" for k, v in skipped.items() if v))
    return 0


def cmd_search(args) -> int:
    try:
        conn = core.connect(_db(args), create=False)
        since = core.parse_date(args.since) if args.since else None
        until = core.parse_date(args.until) if args.until else None
    except (FileNotFoundError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:
        hits, mode = core.search(conn, " ".join(args.query), limit=args.limit,
                                 path_glob=args.path, since=since, until=until,
                                 mode=args.mode, raw=args.raw, per_file=not args.chunks)
    except Exception as e:  # FTS5 syntax errors in --raw mode
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"query": " ".join(args.query), "mode": mode,
                          "results": [h.as_dict() for h in hits]}, indent=2, ensure_ascii=False))
        return 0 if hits else 1
    if not hits:
        print("no results")
        return 1
    if mode == "or" and args.mode == "auto":
        print("(no chunk contained every term; showing matches for any term)")
    for i, h in enumerate(hits, 1):
        print(f"{i:>2}. {h.path}:{h.start_line}  (bm25 {h.score:.2f})")
        print(f"      {h.snippet}")
    return 0


def cmd_stats(args) -> int:
    try:
        conn = core.connect(_db(args), create=False)
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    s = core.stats(conn, _db(args))
    if args.json:
        print(json.dumps(s, indent=2))
        return 0
    print(f"database:     {s['db_path']}")
    print(f"db size:      {_human(s['db_bytes'])} ({s['db_free_pages']} free pages of {s['db_pages']})")
    print(f"files:        {s['files']}  ({_human(s['source_bytes'])} of source text)")
    print(f"chunks:       {s['chunks']}")
    print(f"last index:   {s['last_index']}")
    print(f"sqlite:       {s['sqlite_version']}   schema {s['schema_version']}")
    print("top extensions by size:")
    for e, v in list(s["by_extension"].items())[:10]:
        print(f"  {e:<8} {v['files']:>7} files  {_human(v['bytes']):>10}")
    return 0


def cmd_serve(args) -> int:
    paths = server.state_paths(args.state_dir)
    interval = server.DEFAULT_REINDEX_INTERVAL if args.reindex_interval is None else args.reindex_interval
    srv = server.Server(
        db_path=_db(args),
        socket_path=args.socket or os.environ.get("GROBIE_MB_SOCKET") or paths["socket"],
        roots_file=args.roots_file or paths["roots"],
        excludes_file=args.excludes_file or paths["excludes"],
        reindex_interval=interval,
        max_bytes=int(args.max_mb * 1024 * 1024),
    )
    try:
        return srv.run()
    except (FileNotFoundError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="grobie-memory-bank",
                                description="Searchable long-term memory bank (SQLite FTS5).")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--db", help=f"database file (env GROBIE_MB_DB; default {core.DEFAULT_DB})")
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("index", help="index (or incrementally re-index) files and folders")
    i.add_argument("paths", nargs="+")
    i.add_argument("--max-mb", type=float, default=core.DEFAULT_MAX_BYTES / 1048576,
                   help="skip files larger than this (default %(default)s MB)")
    i.add_argument("--exclude", action="append", metavar="GLOB",
                   help="extra glob to skip, matched on file/dir name or full path (repeatable)")
    i.add_argument("--no-prune", action="store_true", help="keep rows for files that vanished")
    i.add_argument("--optimize", action="store_true", help="merge FTS segments after indexing")
    i.add_argument("--json", action="store_true")
    i.add_argument("-q", "--quiet", action="store_true")
    i.set_defaults(fn=cmd_index)

    s = sub.add_parser("search", help="ranked (bm25) search")
    s.add_argument("query", nargs="+")
    s.add_argument("-n", "--limit", type=int, default=10)
    s.add_argument("--path", help="only paths matching this glob (or substring)")
    s.add_argument("--since", help="files modified on/after YYYY-MM-DD")
    s.add_argument("--until", help="files modified before YYYY-MM-DD")
    s.add_argument("--mode", choices=["auto", "and", "or"], default="auto",
                   help="auto = all terms, falling back to any term (default)")
    s.add_argument("--raw", action="store_true", help="pass the query to FTS5 MATCH unchanged")
    s.add_argument("--chunks", action="store_true",
                   help="show every matching chunk, not just the best one per file")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_search)

    v = sub.add_parser("serve", help="run the always-on search server on a Unix domain socket")
    v.add_argument("--socket", help="Unix socket path (env GROBIE_MB_SOCKET; default <state>/mb.sock)")
    v.add_argument("--state-dir", help="state directory for socket, pidfiles, roots list "
                                       "(env GROBIE_MB_STATE; default " + server.DEFAULT_STATE_DIR + ")")
    v.add_argument("--roots-file", help="roots to re-index, one per line (default <state>/roots.txt)")
    v.add_argument("--excludes-file", help="extra exclude globs, one per line (default <state>/excludes.txt)")
    v.add_argument("--reindex-interval", type=float, default=None, metavar="SECONDS",
                   help="seconds between incremental re-index runs; 0 disables (default 600)")
    v.add_argument("--max-mb", type=float, default=core.DEFAULT_MAX_BYTES / 1048576,
                   help="re-index skips files larger than this (default %(default)s MB)")
    v.set_defaults(fn=cmd_serve)

    t = sub.add_parser("stats", help="database statistics")
    t.add_argument("--json", action="store_true")
    t.set_defaults(fn=cmd_stats)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
