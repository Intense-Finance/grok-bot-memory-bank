# SPDX-License-Identifier: GPL-3.0-or-later
"""Long-lived search server on a Unix domain socket, with scheduled incremental re-indexing.

Wire protocol (one request and one response per connection, then the server closes):

  request   GMB1 <json object> "\\n"          e.g. {"op": "search", "query": "jetson thor", "limit": 5}
  response  GMB1 <exit-code> <nbytes> "\\n"   followed by exactly <nbytes> bytes of body

<exit-code> matches the CLI: 0 = results, 1 = no results, 2 = error.
Body for search: the same text (or, with "json": true, the same JSON) that
`grobie-memory-bank search` prints.
"""

from __future__ import annotations

import datetime as _dt
import errno
import json
import os
import signal
import socket
import sqlite3
import stat
import sys
import threading
import time

from . import __version__, core

DEFAULT_STATE_DIR = "/workspace/grobie/memory-bank-data/service"
DEFAULT_REINDEX_INTERVAL = 600.0  # seconds
PROTO = b"GMB1"
MAX_REQUEST = 1024 * 1024


def state_paths(state_dir: str | None = None) -> dict:
    d = os.path.abspath(state_dir or os.environ.get("GROBIE_MB_STATE") or DEFAULT_STATE_DIR)
    return {
        "dir": d,
        "socket": os.path.join(d, "mb.sock"),
        "server_pid": os.path.join(d, "server.pid"),
        "supervisor_pid": os.path.join(d, "supervisor.pid"),
        "roots": os.path.join(d, "roots.txt"),
        "excludes": os.path.join(d, "excludes.txt"),
        "log": os.path.join(d, "service.log"),
    }


def default_socket() -> str:
    return os.environ.get("GROBIE_MB_SOCKET") or state_paths()["socket"]


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"{_now()} [server {os.getpid()}] {msg}", file=sys.stderr, flush=True)


def read_list(path: str) -> list[str]:
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#"):
                    out.append(line)
    except FileNotFoundError:
        pass
    return out


# --------------------------------------------------------------------------
# formatting (identical to the CLI's search output)
# --------------------------------------------------------------------------

def format_search(query: str, hits: list, mode: str, req_mode: str, as_json: bool) -> tuple[str, int]:
    if as_json:
        return json.dumps({"query": query, "mode": mode,
                           "results": [h.as_dict() for h in hits]}, indent=2,
                          ensure_ascii=False) + "\n", (0 if hits else 1)
    if not hits:
        return "no results\n", 1
    lines = []
    if mode == "or" and req_mode == "auto":
        lines.append("(no chunk contained every term; showing matches for any term)")
    for i, h in enumerate(hits, 1):
        lines.append(f"{i:>2}. {h.path}:{h.start_line}  (bm25 {h.score:.2f})")
        lines.append(f"      {h.snippet}")
    return "\n".join(lines) + "\n", 0


# --------------------------------------------------------------------------
# server
# --------------------------------------------------------------------------

class Server:
    def __init__(self, db_path: str, socket_path: str, roots_file: str | None = None,
                 excludes_file: str | None = None, reindex_interval: float = DEFAULT_REINDEX_INTERVAL,
                 max_bytes: int = core.DEFAULT_MAX_BYTES):
        self.db_path = os.path.abspath(db_path)
        self.socket_path = socket_path
        self.roots_file = roots_file
        self.excludes_file = excludes_file
        self.reindex_interval = reindex_interval
        self.max_bytes = max_bytes
        self.conn: sqlite3.Connection | None = None
        self.db_ident: tuple | None = None
        self.lock = threading.Lock()  # serialises all use of self.conn
        self.stop = threading.Event()
        self.wake = threading.Event()  # asks the indexer thread to run now
        self.started = time.time()
        self.requests = 0
        self.index_state = {"runs": 0, "last_started": None, "last_finished": None,
                            "last_seconds": None, "last_result": None, "last_error": None,
                            "running": False}
        self.sock: socket.socket | None = None

    # ---- database -------------------------------------------------------
    def _open_db(self) -> None:
        if not os.path.exists(self.db_path):
            raise FileNotFoundError(f"database not found: {self.db_path} (run `index` first)")
        # Read-only: the server never writes through this connection.
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, check_same_thread=False)
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            conn.execute("PRAGMA mmap_size=1073741824")
        except sqlite3.Error:
            pass
        st = os.stat(self.db_path)
        self.conn = conn
        self.db_ident = (st.st_dev, st.st_ino)

    def _db_replaced(self) -> bool:
        try:
            st = os.stat(self.db_path)
        except OSError:
            return False
        return (st.st_dev, st.st_ino) != self.db_ident

    # ---- request handling -----------------------------------------------
    def handle(self, req: dict) -> tuple[int, str]:
        op = req.get("op", "search")
        if op == "ping":
            return 0, "pong\n"
        if op == "status":
            return 0, json.dumps(self.status(), indent=2) + "\n"
        if op == "reindex":
            self.wake.set()
            return 0, "reindex requested\n"
        if op == "search":
            return self._search(req)
        return 2, f"error: unknown op {op!r}\n"

    def _search(self, req: dict) -> tuple[int, str]:
        query = str(req.get("query", ""))
        if not query.strip():
            return 2, "error: empty query\n"
        try:
            limit = int(req.get("limit", 10))
            mode = req.get("mode", "auto")
            if mode not in ("auto", "and", "or"):
                raise ValueError(f"bad mode {mode!r}")
            since = core.parse_date(req["since"]) if req.get("since") else None
            until = core.parse_date(req["until"]) if req.get("until") else None
        except (TypeError, ValueError) as e:
            return 2, f"error: {e}\n"
        try:
            with self.lock:
                if self._db_replaced():
                    log("database file was replaced; reopening")
                    try:
                        self.conn.close()
                    except Exception:
                        pass
                    self._open_db()
                hits, eff = core.search(self.conn, query, limit=limit,
                                        path_glob=req.get("path") or None, since=since, until=until,
                                        mode=mode, raw=bool(req.get("raw")),
                                        per_file=not bool(req.get("chunks")))
        except sqlite3.Error as e:
            return 2, f"error: {e}\n"
        body, code = format_search(query, hits, eff, mode, bool(req.get("json")))
        return code, body

    def status(self) -> dict:
        with self.lock:
            files = self.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            meta = dict(self.conn.execute("SELECT k, v FROM meta"))
        return {
            "version": __version__,
            "pid": os.getpid(),
            "started": _dt.datetime.fromtimestamp(self.started).astimezone().isoformat(timespec="seconds"),
            "uptime_s": round(time.time() - self.started, 1),
            "socket": self.socket_path,
            "db_path": self.db_path,
            "files": files,
            "last_index": meta.get("last_index"),
            "requests": self.requests,
            "reindex_interval_s": self.reindex_interval,
            "roots_file": self.roots_file,
            "roots": len(read_list(self.roots_file)) if self.roots_file else 0,
            "indexer": dict(self.index_state),
        }

    def serve_client(self, c: socket.socket) -> None:
        c.settimeout(10)
        try:
            buf = b""
            while b"\n" not in buf:
                part = c.recv(65536)
                if not part:
                    break
                buf += part
                if len(buf) > MAX_REQUEST:
                    self._reply(c, 2, "error: request too large\n")
                    return
            line = buf.split(b"\n", 1)[0]
            if not line.startswith(PROTO + b" "):
                self._reply(c, 2, "error: bad request (expected 'GMB1 <json>')\n")
                return
            try:
                req = json.loads(line[len(PROTO) + 1:].decode("utf-8"))
                if not isinstance(req, dict):
                    raise ValueError("request must be a JSON object")
            except (ValueError, UnicodeDecodeError) as e:
                self._reply(c, 2, f"error: bad JSON: {e}\n")
                return
            self.requests += 1
            try:
                code, body = self.handle(req)
            except Exception as e:  # never let one request take the server down
                log(f"request failed: {type(e).__name__}: {e}")
                code, body = 2, f"error: {type(e).__name__}: {e}\n"
            self._reply(c, code, body)
        except (OSError, socket.timeout):
            pass
        finally:
            try:
                c.close()
            except OSError:
                pass

    @staticmethod
    def _reply(c: socket.socket, code: int, body: str) -> None:
        data = body.encode("utf-8")
        c.sendall(PROTO + b" " + str(code).encode() + b" " + str(len(data)).encode() + b"\n" + data)

    # ---- indexer thread -------------------------------------------------
    def indexer_loop(self) -> None:
        # First incremental pass shortly after start, then every interval.
        delay = 5.0 if self.reindex_interval > 0 else None
        while not self.stop.is_set():
            if delay is None:
                self.wake.wait()
            else:
                self.wake.wait(delay)
            if self.stop.is_set():
                return
            self.wake.clear()
            self.run_reindex()
            delay = self.reindex_interval if self.reindex_interval > 0 else None

    def run_reindex(self) -> None:
        roots = [r for r in read_list(self.roots_file)] if self.roots_file else []
        roots = [r for r in roots if os.path.exists(r)]
        if not roots:
            self.index_state["last_error"] = f"no roots to index (roots file: {self.roots_file})"
            log(self.index_state["last_error"])
            return
        excludes = read_list(self.excludes_file) if self.excludes_file else []
        st = self.index_state
        st["running"] = True
        st["last_started"] = _now()
        conn = None
        try:
            # Own read-write connection; SQLite serialises it against readers.
            conn = core.connect(self.db_path)
            conn.execute("PRAGMA busy_timeout=30000")
            opts = core.Options(max_bytes=self.max_bytes, extra_exclude=excludes)
            rep = core.index_paths(conn, roots, opts, prune=True, db_path=self.db_path)
            res = {"seconds": round(rep.seconds, 2), "roots": len(roots), "seen": rep.seen,
                   "added": rep.added, "updated": rep.updated, "unchanged": rep.unchanged,
                   "touched": rep.touched, "removed": rep.removed, "errors": rep.errors}
            st["last_result"] = res
            st["last_error"] = None
            st["last_seconds"] = res["seconds"]
            log("reindex: " + json.dumps(res))
        except Exception as e:  # keep serving even if indexing fails
            st["last_error"] = f"{type(e).__name__}: {e}"
            log("reindex failed: " + st["last_error"])
        finally:
            if conn is not None:
                conn.close()
            st["runs"] += 1
            st["last_finished"] = _now()
            st["running"] = False

    # ---- socket ---------------------------------------------------------
    def _bind(self) -> socket.socket:
        d = os.path.dirname(self.socket_path)
        os.makedirs(d, mode=0o700, exist_ok=True)
        if os.path.lexists(self.socket_path):
            st = os.lstat(self.socket_path)
            if not stat.S_ISSOCK(st.st_mode):
                raise RuntimeError(f"{self.socket_path} exists and is not a socket; refusing to replace it")
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.connect(self.socket_path)
                probe.close()
                raise RuntimeError(f"another server is listening on {self.socket_path}")
            except ConnectionRefusedError:
                os.unlink(self.socket_path)  # stale socket left by a crashed server
            except FileNotFoundError:
                pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o077)
        try:
            s.bind(self.socket_path)
        finally:
            os.umask(old)
        os.chmod(self.socket_path, 0o600)
        s.listen(64)
        return s

    def run(self) -> int:
        self._open_db()
        self.sock = self._bind()
        self.sock.settimeout(1.0)
        pidfile = os.path.join(os.path.dirname(self.socket_path), "server.pid")
        with open(pidfile, "w") as fh:
            fh.write(f"{os.getpid()}\n")

        def _term(signum, frame):
            self.stop.set()

        signal.signal(signal.SIGTERM, _term)
        signal.signal(signal.SIGINT, _term)
        idx = threading.Thread(target=self.indexer_loop, name="indexer", daemon=True)
        idx.start()
        log(f"listening on {self.socket_path} (mode 600), db {self.db_path}, "
            f"reindex every {self.reindex_interval:g}s, roots file {self.roots_file}")
        try:
            while not self.stop.is_set():
                try:
                    c, _ = self.sock.accept()
                except socket.timeout:
                    continue
                except OSError as e:
                    if e.errno == errno.EINTR:
                        continue
                    raise
                self.serve_client(c)
        finally:
            self.stop.set()
            self.wake.set()
            try:
                self.sock.close()
            except OSError:
                pass
            for p, check in ((self.socket_path, True), (pidfile, False)):
                try:
                    if check and not stat.S_ISSOCK(os.lstat(p).st_mode):
                        continue
                    if not check:
                        with open(p) as fh:
                            if fh.read().strip() != str(os.getpid()):
                                continue
                    os.unlink(p)
                except OSError:
                    pass
            log("stopped")
        return 0
