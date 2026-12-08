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

from grobie_memory_bank import core

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLIENT_SRC = os.path.join(REPO, "client", "gmb.c")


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


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.corpus = os.path.join(cls.tmp, "corpus")
        os.makedirs(cls.corpus)
        with open(os.path.join(cls.corpus, "a.md"), "w") as fh:
            fh.write("the quick brown fox\n")
        cls.state = os.path.join(cls.tmp, "state")
        os.makedirs(cls.state, mode=0o700)
        cls.db = os.path.join(cls.tmp, "mb.sqlite")
        conn = core.connect(cls.db)
        core.index_paths(conn, [cls.corpus], db_path=cls.db)
        conn.close()
        with open(os.path.join(cls.state, "roots.txt"), "w") as fh:
            fh.write(cls.corpus + "\n")
        cls.sock = os.path.join(cls.state, "mb.sock")
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "grobie_memory_bank", "--db", cls.db, "serve",
             "--state-dir", cls.state, "--reindex-interval", "2"],
            cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(100):
            if os.path.exists(cls.sock):
                break
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(10)
        shutil.rmtree(cls.tmp)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "grobie_memory_bank", "--db", self.db, *args],
                              cwd=REPO, capture_output=True, text=True)

    def test_socket_permissions(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.sock).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.state).st_mode), 0o700)

    def test_search_matches_cli(self):
        for as_json in (False, True):
            code, body = ask(self.sock, {"op": "search", "query": "brown fox", "json": as_json})
            cli = self.cli("search", *(["--json"] if as_json else []), "brown fox")
            self.assertEqual(code, cli.returncode)
            self.assertEqual(body, cli.stdout)
        code, body = ask(self.sock, {"op": "search", "query": "zzqqxx"})
        self.assertEqual((code, body), (1, "no results\n"))

    def test_errors_do_not_stop_server(self):
        code, body = ask(self.sock, {"op": "search", "query": "x", "since": "not-a-date"})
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
        exe = os.path.join(self.tmp, "gmb")
        subprocess.run(["cc", "-O2", "-o", exe, CLIENT_SRC], check=True)
        env = dict(os.environ, GROBIE_MB_SOCKET=self.sock)
        for extra in ([], ["--json"], ["-n", "1"], ["--mode", "or"]):
            got = subprocess.run([exe, *extra, "brown", "fox"], capture_output=True, text=True, env=env)
            cli = self.cli("search", *extra, "brown", "fox")
            self.assertEqual(got.returncode, cli.returncode, extra)
            self.assertEqual(got.stdout, cli.stdout, extra)
        got = subprocess.run([exe, 'quo"te\\ back'], capture_output=True, text=True, env=env)
        self.assertIn(got.returncode, (0, 1))
        down = subprocess.run([exe, "--socket", os.path.join(self.tmp, "none.sock"), "fox"],
                              capture_output=True, text=True, env=env)
        self.assertEqual(down.returncode, 3)

    def test_scheduled_reindex_picks_up_new_file(self):
        time.sleep(0.01)
        with open(os.path.join(self.corpus, "b.md"), "w") as fh:
            fh.write("giraffes at dawn\n")
        deadline = time.time() + 15
        code = 1
        while time.time() < deadline:
            code, body = ask(self.sock, {"op": "search", "query": "giraffes"})
            if code == 0:
                break
            time.sleep(0.3)
        self.assertEqual(code, 0)
        self.assertIn("b.md", body)


if __name__ == "__main__":
    unittest.main()
