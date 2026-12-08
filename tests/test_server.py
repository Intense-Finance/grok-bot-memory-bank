# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLIENT_SRC = os.path.join(REPO, "client", "gmb.c")
CLIENT_PY = os.path.join(REPO, "client", "gmb.py")


def ask(sock_path, req):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(sock_path)
    s.sendall(b"GMB1 " + json.dumps(req).encode() + b"\n")
    data = b""
    while True:
        part = s.recv(65536)
        if not part:
            break
        data += part
    s.close()
    hdr, body = data.split(b"\n", 1)
    _, code, n = hdr.split()
    assert int(n) == len(body)
    return int(code), body.decode()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


class Sandbox:
    """A throw-away workspace + data dir + config, all selected through the environment."""

    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="mb")
        self.ws = os.path.join(self.tmp, "ws")
        self.data = os.path.join(self.tmp, "data")
        self.home = os.path.join(self.tmp, "home")
        self.cfg = os.path.join(self.tmp, "config")
        os.makedirs(self.home)
        write(os.path.join(self.ws, "corpus", "a.md"), "the quick brown fox\n")
        write(self.cfg, f"data_dir = {self.data}\nrepo = {REPO}\nworkspace = {self.ws}\n")
        self.env = dict(os.environ, HOME=self.home, MEMORY_BANK_CONFIG=self.cfg)
        for k in ("MEMORY_BANK_DIR", "MEMORY_BANK_DB", "MEMORY_BANK_SOCKET", "MEMORY_BANK_WORKSPACE",
                  "MEMORY_BANK_NO_AUTOSTART", "GROBIE_MB_DB", "GROBIE_MB_SOCKET", "MEMORY_BANK_REPO"):
            self.env.pop(k, None)
        self.sock = os.path.join(self.data, "service", "mb.sock")

    def run(self, *args, **kw):
        return subprocess.run(args, cwd=REPO, env=kw.pop("env", self.env), capture_output=True, text=True, **kw)

    def cli(self, *args):
        return self.run(sys.executable, "-m", "grobie_memory_bank", *args)

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sb = Sandbox()
        r = cls.sb.cli("index", "-q")
        assert r.returncode == 0, r.stderr
        cls.sock = cls.sb.sock
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "grobie_memory_bank", "serve", "--reindex-interval", "2"],
            cwd=REPO, env=cls.sb.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(100):
            if os.path.exists(cls.sock):
                break
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(10)
        cls.sb.cleanup()

    def test_socket_permissions(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.sock).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.sock)).st_mode), 0o700)

    def test_search_matches_cli(self):
        for as_json in (False, True):
            code, body = ask(self.sock, {"op": "search", "query": "brown fox", "json": as_json})
            cli = self.sb.cli("search", *(["--json"] if as_json else []), "brown fox")
            self.assertEqual(code, cli.returncode)
            self.assertEqual(body, cli.stdout)
        code, body = ask(self.sock, {"op": "search", "query": "zzqqxx"})
        self.assertEqual((code, body), (1, "no results\n"))

    def test_errors_do_not_stop_server(self):
        code, _ = ask(self.sock, {"op": "search", "query": "x", "since": "not-a-date"})
        self.assertEqual(code, 2)
        code, _ = ask(self.sock, {"op": "bogus"})
        self.assertEqual(code, 2)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.sock)
        s.sendall(b"garbage\n")
        s.shutdown(socket.SHUT_WR)
        self.assertIn(b"GMB1 2", s.recv(100))
        s.close()
        self.assertEqual(ask(self.sock, {"op": "ping"}), (0, "pong\n"))

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_c_client_matches_cli(self):
        exe = os.path.join(self.sb.tmp, "gmb")
        subprocess.run(["cc", "-O2", "-o", exe, CLIENT_SRC], check=True)
        self.check_client([exe])

    def test_python_client_matches_cli(self):
        self.check_client([sys.executable, CLIENT_PY])

    def check_client(self, cmd):
        env = dict(self.sb.env, MEMORY_BANK_NO_AUTOSTART="1")
        for extra in ([], ["--json"], ["-n", "1"], ["--mode", "or"]):
            got = subprocess.run([*cmd, *extra, "brown", "fox"], capture_output=True, text=True, env=env)
            cli = self.sb.cli("search", *extra, "brown", "fox")
            self.assertEqual(got.returncode, cli.returncode, extra)
            self.assertEqual(got.stdout, cli.stdout, extra)
        got = subprocess.run([*cmd, 'quo"te\\ back'], capture_output=True, text=True, env=env)
        self.assertIn(got.returncode, (0, 1))
        down = subprocess.run([*cmd, "--socket", os.path.join(self.sb.tmp, "none.sock"), "fox"],
                              capture_output=True, text=True, env=env)
        self.assertEqual(down.returncode, 3)

    def test_scheduled_reindex_picks_up_new_file_and_new_top_level_folder(self):
        time.sleep(0.01)
        write(os.path.join(self.sb.ws, "corpus", "b.md"), "giraffes at dawn\n")
        write(os.path.join(self.sb.ws, "brand-new-project", "c.md"), "okapi notes\n")  # no config edit needed
        deadline = time.time() + 20
        found = {}
        while time.time() < deadline and len(found) < 2:
            for q in ("giraffes", "okapi"):
                code, body = ask(self.sock, {"op": "search", "query": q})
                if code == 0:
                    found[q] = body
            time.sleep(0.3)
        self.assertIn("b.md", found.get("giraffes", ""))
        self.assertIn("brand-new-project", found.get("okapi", ""))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        for d in (".hidden", "dist", "build", "target", "node_modules", "my-venv", "old-backup",
                  "keep-me", "data", "link-target"):
            os.makedirs(os.path.join(self.sb.ws, d), exist_ok=True)
        write(os.path.join(self.sb.ws, "loose-file.txt"), "not a folder")
        os.symlink(os.path.join(self.sb.ws, "link-target"), os.path.join(self.sb.ws, "a-link"))

    def tearDown(self):
        self.sb.cleanup()

    def roots(self):
        r = self.sb.cli("roots", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        return {os.path.basename(p) for p in json.loads(r.stdout)["roots"]}

    def test_auto_roots_skip_volatile_hidden_and_excluded(self):
        got = self.roots()
        self.assertTrue({"corpus", "keep-me", "link-target"} <= got, got)
        for bad in (".hidden", "dist", "build", "target", "node_modules", "my-venv", "old-backup",
                    "loose-file.txt", "a-link"):
            self.assertNotIn(bad, got)

    def test_config_excludes_and_extra_roots(self):
        extra = os.path.join(self.sb.tmp, "elsewhere")
        write(os.path.join(extra, "x.md"), "outside the workspace")
        with open(self.sb.cfg, "a") as fh:
            fh.write(f"exclude = keep-me\nroot = {extra}\n")
        got = self.roots()
        self.assertNotIn("keep-me", got)
        self.assertIn("elsewhere", got)

    def test_data_dir_and_repo_are_never_indexed(self):
        with open(self.sb.cfg, "w") as fh:
            fh.write(f"data_dir = {os.path.join(self.sb.ws, 'mydata')}\nworkspace = {self.sb.ws}\n")
        os.makedirs(os.path.join(self.sb.ws, "mydata"))
        self.assertNotIn("mydata", self.roots())

    def test_env_overrides_config(self):
        env = dict(self.sb.env, MEMORY_BANK_DIR=os.path.join(self.sb.tmp, "other"))
        r = self.sb.run(sys.executable, "-m", "grobie_memory_bank", "config", env=env)
        self.assertEqual(json.loads(r.stdout)["data_dir"], os.path.join(self.sb.tmp, "other"))

    def test_prune_guard_protects_index(self):
        r = self.sb.cli("index", "-q")
        self.assertEqual(r.returncode, 0, r.stderr)
        sys.path.insert(0, REPO)
        from grobie_memory_bank import core
        conn = core.connect(self.sb.cli("config").stdout and json.loads(self.sb.cli("config").stdout)["db"])
        for i in range(200):
            conn.execute("INSERT INTO files(path, mtime, size, sha256, indexed_at) VALUES (?,?,?,?,?)",
                         (os.path.join(self.sb.ws, "gone", f"{i}.md"), 1, 1, "x", 1))
        conn.commit()
        opts = core.Options()
        rep = core.index_paths(conn, [os.path.join(self.sb.ws, "corpus")], opts,
                               prune_scope=[self.sb.ws], prune_guard=0.5)
        self.assertEqual((rep.removed, rep.prune_skipped), (0, 200))
        rep = core.index_paths(conn, [os.path.join(self.sb.ws, "corpus")], opts, prune_scope=[self.sb.ws])
        self.assertEqual(rep.removed, 200)
        conn.close()


class InstallTests(unittest.TestCase):
    """A real install into a fresh HOME and data dir, then auto-start after a kill."""

    def install_and_check(self, no_cc):
        sb = Sandbox()
        os.unlink(sb.cfg)  # fresh: the installer must write it
        env = dict(sb.env, MEMORY_BANK_DIR=sb.data, MEMORY_BANK_WORKSPACE=sb.ws)
        env.pop("MEMORY_BANK_CONFIG", None)
        if no_cc:
            env["MEMORY_BANK_NO_CC"] = "1"
        try:
            r = subprocess.run(["bash", os.path.join(REPO, "install.sh")], env=env, capture_output=True,
                               text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            cfg = os.path.join(sb.home, ".config", "memory-bank", "config")
            self.assertTrue(os.path.exists(cfg))
            gmb = os.path.join(sb.home, ".local", "bin", "gmb")
            self.assertTrue(os.path.islink(gmb))
            with open(os.path.realpath(gmb), "rb") as fh:
                is_py = fh.read(2) == b"#!"
            self.assertEqual(is_py, no_cc)
            genv = dict(env, MEMORY_BANK_CONFIG=cfg)
            genv.pop("MEMORY_BANK_DIR")
            genv.pop("MEMORY_BANK_WORKSPACE")
            got = subprocess.run([gmb, "brown", "fox"], env=genv, capture_output=True, text=True)
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertIn("a.md", got.stdout)
            # kill the whole service; the next lookup must bring it back
            subprocess.run(["bash", os.path.join(REPO, "service", "stop.sh")], env=genv, capture_output=True)
            self.assertFalse(os.path.exists(sb.sock))
            got = subprocess.run([gmb, "brown", "fox"], env=genv, capture_output=True, text=True, timeout=60)
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertIn("a.md", got.stdout)
            # re-running the installer is safe
            r = subprocess.run(["bash", os.path.join(REPO, "install.sh")], env=env, capture_output=True,
                               text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        finally:
            subprocess.run(["bash", os.path.join(REPO, "service", "stop.sh")],
                           env=dict(env, MEMORY_BANK_CONFIG=os.path.join(sb.home, ".config", "memory-bank", "config")),
                           capture_output=True)
            sb.cleanup()

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_install_c_client(self):
        self.install_and_check(no_cc=False)

    def test_install_python_client(self):
        self.install_and_check(no_cc=True)


if __name__ == "__main__":
    unittest.main()
