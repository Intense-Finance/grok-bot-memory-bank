# SPDX-License-Identifier: GPL-3.0-or-later
"""gmb (pure Python): the fallback client when no C compiler is available.

Same options, output, exit codes and auto-start behaviour as client/gmb.c
(see the header of that file). Standard library only; heavy imports are lazy.
"""
import json
import os
import socket
import sys

USAGE = ("usage: gmb [options] QUERY...\n"
         "       gmb ping | gmb status | gmb reindex\n"
         "options: -n N  --limit N  --path GLOB  --since DATE  --until DATE\n"
         "         --mode auto|and|or  --raw  --chunks  --json  --socket PATH  --no-autostart\n")


def load_config():
    e = os.environ.get("MEMORY_BANK_CONFIG")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    path = os.path.expanduser(e) if e else os.path.join(base, "memory-bank", "config")
    cfg = {"_path": path}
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
                cfg[k.strip().lower()] = os.path.expanduser(v)
    except OSError:
        pass
    return cfg


def resolve_socket(cfg):
    s = os.environ.get("MEMORY_BANK_SOCKET") or os.environ.get("GROBIE_MB_SOCKET")
    if s:
        return s
    data = os.environ.get("MEMORY_BANK_DIR") or cfg.get("data_dir")
    if not data:
        data = ("/workspace/memory-bank" if os.path.isdir("/workspace")
                else os.path.join(os.path.expanduser("~"), ".local", "share", "memory-bank"))
    return os.path.join(data, "service", "mb.sock")


def connect(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(path)
    except OSError:
        s.close()
        raise
    return s


def autostart_and_connect(path, cfg):
    import subprocess
    import time
    repo = os.environ.get("MEMORY_BANK_REPO") or cfg.get("repo")
    if not repo:
        sys.stderr.write("gmb: server is down and no install dir is known; run install.sh or set MEMORY_BANK_REPO\n")
        return None
    script = os.path.join(repo, "service", "start.sh")
    if not os.path.exists(script):
        sys.stderr.write(f"gmb: cannot auto-start: {script} not found\n")
        return None
    env = dict(os.environ)
    env.setdefault("MEMORY_BANK_CONFIG", cfg["_path"])
    subprocess.run(["bash", script, "--no-wait"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, env=env, start_new_session=True)
    for _ in range(400):
        try:
            return connect(path)
        except OSError:
            time.sleep(0.05)
    return None


def main(argv):
    cfg = load_config()
    sock_path = resolve_socket(cfg)
    autostart = not os.environ.get("MEMORY_BANK_NO_AUTOSTART")
    req = {"op": "search"}
    words = []
    i = 0
    no_more = False
    flags = {"--raw": "raw", "--chunks": "chunks"}
    vals = {"-n": "limit", "--limit": "limit", "--path": "path", "--since": "since",
            "--until": "until", "--mode": "mode"}
    as_json = False
    saw_search_opt = False
    while i < len(argv):
        a = argv[i]
        if not no_more and a.startswith("-") and len(a) > 1:
            if a == "--":
                no_more = True
            elif a in ("-h", "--help"):
                sys.stderr.write(USAGE)
                return 0
            else:
                val = None
                if a.startswith("--") and "=" in a:
                    a, val = a.split("=", 1)
                if a in vals or a == "--socket":
                    if val is None:
                        i += 1
                        if i >= len(argv):
                            sys.stderr.write(USAGE)
                            return 2
                        val = argv[i]
                    if a == "--socket":
                        sock_path = val
                    else:
                        req[vals[a]] = int(val) if a in ("-n", "--limit") and val.lstrip("-").isdigit() else val
                        saw_search_opt = True
                elif a in flags:
                    req[flags[a]] = True
                    saw_search_opt = True
                elif a == "--json":
                    as_json = True
                elif a == "--no-autostart":
                    autostart = False
                else:
                    sys.stderr.write(f"gmb: unknown option {argv[i]}\n" + USAGE)
                    return 2
            i += 1
            continue
        if not words and a in ("ping", "status", "reindex") and i == len(argv) - 1 and not saw_search_opt:
            req["op"] = a
        else:
            words.append(a)
        i += 1
    if req["op"] == "search":
        if not words:
            sys.stderr.write(USAGE)
            return 2
        req["query"] = " ".join(words)
        if as_json:
            req["json"] = True
    else:
        req = {"op": req["op"]}

    try:
        s = connect(sock_path)
    except OSError as e:
        s = None
        err = e
        if autostart and e.errno in (2, 111):  # ENOENT, ECONNREFUSED
            s = autostart_and_connect(sock_path, cfg)
    if s is None:
        sys.stderr.write(f"gmb: cannot reach memory-bank server at {sock_path} ({err.strerror})\n")
        return 3
    s.sendall(b"GMB1 " + json.dumps(req).encode() + b"\n")
    data = bytearray()
    while True:
        part = s.recv(65536)
        if not part:
            break
        data += part
    s.close()
    hdr, _, body = bytes(data).partition(b"\n")
    try:
        _, code, n = hdr.split()
        code, n = int(code), int(n)
    except ValueError:
        sys.stderr.write(f"gmb: bad reply header: {hdr!r}\n")
        return 3
    if len(body) < n:
        sys.stderr.write("\ngmb: short reply\n")
        return 3
    out = sys.stderr if code == 2 else sys.stdout
    out.write(body[:n].decode("utf-8", "replace"))
    out.flush()
    return code


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)
