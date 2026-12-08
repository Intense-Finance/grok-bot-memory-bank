# grobie-memory-bank - searchable long-term memory bank on SQLite FTS5
# Copyright (C) 2026 Intense Finance
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""Indexing, storage and search."""

from __future__ import annotations

import datetime as _dt
import fnmatch
import hashlib
import os
import re
import sqlite3
import time
from typing import Iterable, Iterator

DEFAULT_MAX_BYTES = 2 * 1024 * 1024  # files larger than this are skipped
CHUNK_CHARS = 1200  # soft cap on characters per chunk
CHUNK_LINES = 40  # soft cap on lines per chunk
SCHEMA_VERSION = "1"

TEXT_EXTENSIONS = {
    ".md", ".markdown", ".txt", ".text", ".rst", ".json", ".jsonl", ".csv",
    ".tsv", ".html", ".htm", ".xhtml", ".xml", ".svg", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".py", ".sh", ".bash", ".zsh", ".js",
    ".mjs", ".ts", ".tsx", ".jsx", ".css", ".scss", ".php", ".sql", ".log",
    ".tex", ".srt", ".vtt", ".rb", ".go", ".rs", ".c", ".h", ".cpp", ".java",
    ".ps1", ".bat", ".diff", ".patch", ".eml", ".org", ".canvas",
}

SKIP_DIRS = {
    "node_modules", ".git", ".hg", ".svn", "__pycache__", ".cache", ".next",
    "site-packages", "backups", ".mypy_cache", ".pytest_cache", ".tox",
}
SKIP_DIR_GLOBS = ["*venv*", ".venv*"]

# Never index these, whatever the extension (secrets and backups).
SKIP_FILE_GLOBS = [
    "*.bak", "*.bak-*", "*.bak.*", "*-bak-*", "*.orig", "*.swp", "*~",
    ".env", ".env.*", "*.env", "*credential*", "*secret*", "*password*",
    "*passwd*", "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx", "id_rsa*",
    "id_ed25519*", "*.token", "*.sqlite", "*.sqlite-*", "*.db", "*.db-*",
    "*.min.js", "*.min.css", "*.map",
]

# Files whose first bytes look like key material are skipped too.
_SECRET_MARKERS = (b"-----BEGIN RSA PRIVATE KEY", b"-----BEGIN OPENSSH PRIVATE KEY",
                   b"-----BEGIN PRIVATE KEY", b"-----BEGIN EC PRIVATE KEY",
                   b"-----BEGIN PGP PRIVATE KEY")


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    indexed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_file ON chunks(file_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    content, content='chunks', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, content)
    VALUES ('delete', old.id, old.content);
END;
"""


def connect(db_path: str, create: bool = True) -> sqlite3.Connection:
    db_path = os.path.abspath(os.path.expanduser(db_path))
    if create:
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
    elif not os.path.exists(db_path):
        raise FileNotFoundError(f"database not found: {db_path} (run `index` first)")
    if not create:
        # read-only open: searching never writes to the database
        return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR IGNORE INTO meta(k, v) VALUES ('schema_version', ?)",
                 (SCHEMA_VERSION,))
    conn.commit()
    return conn


# --------------------------------------------------------------------------
# file discovery
# --------------------------------------------------------------------------

def _match_any(name: str, globs: Iterable[str]) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatch(low, g) for g in globs)


class Options:
    def __init__(self, max_bytes: int = DEFAULT_MAX_BYTES, extra_exclude: list[str] | None = None,
                 sniff_extensionless: bool = True):
        self.max_bytes = max_bytes
        self.extra_exclude = list(extra_exclude or [])  # globs on names/paths
        self.sniff_extensionless = sniff_extensionless


def is_candidate_name(name: str, opts: Options) -> bool:
    if _match_any(name, SKIP_FILE_GLOBS):
        return False
    ext = os.path.splitext(name)[1].lower()
    if ext in TEXT_EXTENSIONS:
        return True
    return ext == "" and opts.sniff_extensionless


def looks_binary(head: bytes) -> bool:
    return b"\x00" in head


def walk(roots: Iterable[str], opts: Options, skip_paths: set[str] | None = None,
         counters: dict | None = None) -> Iterator[tuple[str, os.stat_result]]:
    skip_paths = skip_paths or set()
    counters = counters if counters is not None else {}
    for root in roots:
        root = os.path.abspath(os.path.expanduser(root))
        if os.path.isfile(root):
            st = os.stat(root)
            yield root, st
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            keep = []
            for d in dirnames:
                full = os.path.join(dirpath, d)
                if d in SKIP_DIRS or _match_any(d, SKIP_DIR_GLOBS) or full in skip_paths \
                        or any(fnmatch.fnmatch(full, g) or fnmatch.fnmatch(d, g)
                               for g in opts.extra_exclude):
                    counters["skipped_dirs"] = counters.get("skipped_dirs", 0) + 1
                    continue
                keep.append(d)
            dirnames[:] = sorted(keep)
            for f in sorted(filenames):
                full = os.path.join(dirpath, f)
                if full in skip_paths or any(fnmatch.fnmatch(full, g) or fnmatch.fnmatch(f, g)
                                             for g in opts.extra_exclude):
                    counters["skipped_excluded"] = counters.get("skipped_excluded", 0) + 1
                    continue
                if not is_candidate_name(f, opts):
                    counters["skipped_type"] = counters.get("skipped_type", 0) + 1
                    continue
                try:
                    st = os.lstat(full)
                except OSError:
                    counters["errors"] = counters.get("errors", 0) + 1
                    continue
                if not os.path.isfile(full) or os.path.islink(full):
                    continue
                if st.st_size > opts.max_bytes:
                    counters["skipped_big"] = counters.get("skipped_big", 0) + 1
                    continue
                yield full, st


# --------------------------------------------------------------------------
# chunking
# --------------------------------------------------------------------------

def chunk_text(text: str, max_chars: int = CHUNK_CHARS,
               max_lines: int = CHUNK_LINES) -> Iterator[tuple[int, int, str]]:
    """Yield (start_line, end_line, text); line numbers are 1-based, inclusive.

    Lines are accumulated until either cap is hit.  A single over-long line
    (minified HTML, JSON on one line) is split by characters and every piece
    keeps that line's number.
    """
    buf: list[str] = []
    buf_chars = 0
    start = 1
    lineno = 0
    for line in text.splitlines():
        lineno += 1
        if len(line) > max_chars:
            if buf:
                yield start, lineno - 1, "\n".join(buf)
                buf, buf_chars = [], 0
            for i in range(0, len(line), max_chars):
                piece = line[i:i + max_chars]
                if piece.strip():
                    yield lineno, lineno, piece
            start = lineno + 1
            continue
        if not buf:
            start = lineno
        buf.append(line)
        buf_chars += len(line) + 1
        if buf_chars >= max_chars or len(buf) >= max_lines:
            body = "\n".join(buf)
            if body.strip():
                yield start, lineno, body
            buf, buf_chars = [], 0
    if buf:
        body = "\n".join(buf)
        if body.strip():
            yield start, lineno, body


def decode(data: bytes) -> str:
    for enc in ("utf-8", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------
# indexing
# --------------------------------------------------------------------------

class IndexReport:
    """Counters for one index run (touched = mtime changed but content identical)."""

    def __init__(self):
        self.seen = self.added = self.updated = self.unchanged = self.touched = 0
        self.removed = self.skipped_binary = self.skipped_secret = 0
        self.chunks_written = self.bytes_read = self.errors = 0
        self.prune_skipped = 0  # rows a guarded prune refused to remove
        self.walk_counters: dict = {}
        self.seconds = 0.0


def index_paths(conn: sqlite3.Connection, roots: list[str], opts: Options | None = None,
                prune: bool = True, db_path: str | None = None,
                progress=None, prune_scope: list[str] | None = None,
                prune_guard: float | None = None) -> IndexReport:
    """Incrementally index `roots`.

    Vanished files are pruned inside the scanned roots and, if given, inside
    `prune_scope` (prefixes such as the workspace, so a deleted or newly excluded
    top-level folder drops out). With `prune_guard` (e.g. 0.5) a prune that would
    remove more than that fraction of the known files is skipped, which protects
    the index when a mount is briefly missing.
    """
    opts = opts or Options()
    rep = IndexReport()
    t0 = time.perf_counter()
    skip = set()
    if db_path:
        base = os.path.abspath(db_path)
        skip.update({base, base + "-wal", base + "-shm", base + "-journal"})
    roots_abs = [os.path.abspath(os.path.expanduser(r)) for r in roots]
    known = {p: (i, m, s) for i, p, m, s in
             conn.execute("SELECT id, path, mtime, size FROM files")}
    seen_paths: set[str] = set()
    conn.execute("PRAGMA synchronous=OFF")
    pending = 0
    for path, st in walk(roots_abs, opts, skip, rep.walk_counters):
        rep.seen += 1
        seen_paths.add(path)
        prev = known.get(path)
        if prev and abs(prev[1] - st.st_mtime) < 1e-6 and prev[2] == st.st_size:
            rep.unchanged += 1
            continue
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            rep.errors += 1
            continue
        rep.bytes_read += len(data)
        head = data[:8192]
        if looks_binary(head) and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
            rep.skipped_binary += 1
            if prev:
                conn.execute("DELETE FROM files WHERE id=?", (prev[0],))
            continue
        if any(m in head for m in _SECRET_MARKERS):
            rep.skipped_secret += 1
            if prev:
                conn.execute("DELETE FROM files WHERE id=?", (prev[0],))
            continue
        digest = hashlib.sha256(data).hexdigest()
        if prev:
            old = conn.execute("SELECT sha256 FROM files WHERE id=?", (prev[0],)).fetchone()
            if old and old[0] == digest:
                conn.execute("UPDATE files SET mtime=?, size=?, indexed_at=? WHERE id=?",
                             (st.st_mtime, st.st_size, time.time(), prev[0]))
                rep.touched += 1
                pending += 1
                continue
            conn.execute("DELETE FROM files WHERE id=?", (prev[0],))
            rep.updated += 1
        else:
            rep.added += 1
        cur = conn.execute(
            "INSERT INTO files(path, mtime, size, sha256, indexed_at) VALUES (?,?,?,?,?)",
            (path, st.st_mtime, st.st_size, digest, time.time()))
        fid = cur.lastrowid
        rows = [(fid, a, b, c) for a, b, c in chunk_text(decode(data))]
        conn.executemany(
            "INSERT INTO chunks(file_id, start_line, end_line, content) VALUES (?,?,?,?)", rows)
        rep.chunks_written += len(rows)
        pending += 1
        if pending >= 500:
            conn.commit()
            pending = 0
            if progress:
                progress(rep)
    if prune:
        # remove files that vanished, but only inside the roots that were scanned
        scopes = roots_abs + [os.path.abspath(x) for x in (prune_scope or [])]
        victims = [fid for p, (fid, _m, _s) in known.items()
                   if p not in seen_paths
                   and any(p == r or p.startswith(r.rstrip(os.sep) + os.sep) for r in scopes)]
        if prune_guard is not None and len(known) > 100 and len(victims) > prune_guard * len(known):
            rep.prune_skipped = len(victims)
        else:
            for fid in victims:
                conn.execute("DELETE FROM files WHERE id=?", (fid,))
            rep.removed += len(victims)
    conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_index', ?)",
                 (_dt.datetime.now().astimezone().isoformat(timespec="seconds"),))
    conn.commit()
    rep.seconds = time.perf_counter() - t0
    return rep


def optimize(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('optimize')")
    conn.commit()


# --------------------------------------------------------------------------
# search
# --------------------------------------------------------------------------

_TOKEN = re.compile(r'"([^"]+)"|(\S+)')
_WORD = re.compile(r"\w+", re.UNICODE)


def build_match(query: str, mode: str = "and") -> str | None:
    """Turn a plain-text query into a safe FTS5 MATCH expression.

    Words are matched as terms; "double quoted" parts are phrases; a token such
    as host.example.com is treated as a phrase of its parts.  mode is "and" or "or".
    """
    parts = []
    for m in _TOKEN.finditer(query):
        quoted, bare = m.group(1), m.group(2)
        text = quoted if quoted is not None else bare
        words = _WORD.findall(text)
        if not words:
            continue
        if len(words) == 1:
            parts.append('"%s"' % words[0])
        else:
            parts.append('"%s"' % " ".join(words))
    if not parts:
        return None
    return (" OR " if mode == "or" else " AND ").join(parts)


class Hit:
    __slots__ = ("path", "start_line", "end_line", "score", "snippet", "mtime")

    def __init__(self, path, start_line, end_line, score, snippet, mtime):
        self.path = path
        self.start_line = start_line
        self.end_line = end_line
        self.score = score
        self.snippet = snippet
        self.mtime = mtime

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "line": self.start_line,
            "end_line": self.end_line,
            "score": round(self.score, 4),
            "mtime": _dt.datetime.fromtimestamp(self.mtime).astimezone().isoformat(timespec="seconds"),
            "snippet": self.snippet,
        }


def parse_date(s: str) -> float:
    s = s.strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return _dt.datetime.strptime(s, fmt).timestamp()
        except ValueError:
            pass
    raise ValueError(f"bad date {s!r}; use YYYY-MM-DD")


def search(conn: sqlite3.Connection, query: str, limit: int = 10, path_glob: str | None = None,
           since: float | None = None, until: float | None = None, mode: str = "auto",
           raw: bool = False, per_file: bool = True, snippet_tokens: int = 24) -> tuple[list[Hit], str]:
    """Return (hits, effective_mode).

    mode "auto" tries AND of all terms first and falls back to OR when nothing matches.
    Results are ranked by bm25 over chunks; with per_file (default) only the best
    chunk of each file is returned.
    """
    attempts = [("raw", query)] if raw else None
    if attempts is None:
        if mode == "auto":
            attempts = [("and", build_match(query, "and")), ("or", build_match(query, "or"))]
        else:
            attempts = [(mode, build_match(query, mode))]
    where, params = [], []
    if path_glob:
        where.append("f.path GLOB ?")
        params.append(path_glob if any(c in path_glob for c in "*?[") else f"*{path_glob}*")
    if since is not None:
        where.append("f.mtime >= ?")
        params.append(since)
    if until is not None:
        where.append("f.mtime < ?")
        params.append(until)
    extra = (" AND " + " AND ".join(where)) if where else ""
    fetch = max(limit * 25, 200) if per_file else limit
    sql = (
        "SELECT f.path, c.start_line, c.end_line, bm25(chunks_fts) AS s, "
        "snippet(chunks_fts, 0, '[', ']', ' … ', ?) AS snip, f.mtime "
        "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
        "JOIN files f ON f.id = c.file_id "
        "WHERE chunks_fts MATCH ?" + extra + " ORDER BY s LIMIT ?"
    )
    for name, expr in attempts:
        if not expr:
            continue
        rows = conn.execute(sql, [snippet_tokens, expr, *params, fetch]).fetchall()
        if not rows:
            continue
        hits, seen = [], set()
        for path, a, b, score, snip, mtime in rows:
            if per_file:
                if path in seen:
                    continue
                seen.add(path)
            hits.append(Hit(path, a, b, score, snip.replace("\n", " ⏎ "), mtime))
            if len(hits) >= limit:
                break
        return hits, name
    return [], attempts[-1][0]


def stats(conn: sqlite3.Connection, db_path: str) -> dict:
    files = conn.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files").fetchone()
    chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    by_ext: dict[str, list[int]] = {}
    for (p, s) in conn.execute("SELECT path, size FROM files"):
        e = os.path.splitext(p)[1].lower() or "(none)"
        x = by_ext.setdefault(e, [0, 0])
        x[0] += 1
        x[1] += s
    meta = dict(conn.execute("SELECT k, v FROM meta"))
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    pages = conn.execute("PRAGMA page_count").fetchone()[0]
    free = conn.execute("PRAGMA freelist_count").fetchone()[0]
    return {
        "db_path": os.path.abspath(db_path),
        "db_bytes": os.path.getsize(db_path),
        "db_pages": pages,
        "db_free_pages": free,
        "page_size": page_size,
        "files": files[0],
        "source_bytes": files[1],
        "chunks": chunks,
        "last_index": meta.get("last_index"),
        "schema_version": meta.get("schema_version"),
        "sqlite_version": sqlite3.sqlite_version,
        "by_extension": {e: {"files": v[0], "bytes": v[1]}
                         for e, v in sorted(by_ext.items(), key=lambda kv: -kv[1][1])},
    }
