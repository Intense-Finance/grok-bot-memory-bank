# SPDX-License-Identifier: GPL-3.0-or-later
import os
import tempfile
import time
import unittest

from grobie_memory_bank import core


class BasicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "corpus")
        os.makedirs(os.path.join(self.root, "node_modules"))
        os.makedirs(os.path.join(self.root, "notes"))
        self.db = os.path.join(self.tmp.name, "data", "mb.sqlite")
        self.w("notes/a.md", "# Alpha\nthe quick brown fox\njumps over the lazy dog\n")
        self.w("notes/b.txt", "line one\n" * 100 + "needle-in-haystack zebra\n")
        self.w("notes/c.json", '{"host": "mail.example.com"}\n')
        self.w("node_modules/x.js", "zebra zebra zebra\n")
        self.w("notes/old.md.bak-1", "zebra backup\n")
        self.w(".env", "zebra=secret\n")
        with open(os.path.join(self.root, "notes", "img.png"), "wb") as fh:
            fh.write(b"\x89PNG\x00\x00zebra")
        with open(os.path.join(self.root, "notes", "bin.txt"), "wb") as fh:
            fh.write(b"zebra\x00\x01\x02")
        self.conn = core.connect(self.db)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def w(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)

    def index(self):
        return core.index_paths(self.conn, [self.root], db_path=self.db)

    def test_index_and_skips(self):
        rep = self.index()
        self.assertEqual(rep.added, 3)
        self.assertEqual(rep.skipped_binary, 1)
        hits, _ = core.search(self.conn, "zebra")
        self.assertEqual([os.path.basename(h.path) for h in hits], ["b.txt"])
        self.assertLessEqual(hits[0].start_line, 101)
        self.assertGreaterEqual(hits[0].end_line, 101)

    def test_incremental(self):
        self.index()
        rep = self.index()
        self.assertEqual((rep.added, rep.updated, rep.unchanged), (0, 0, 3))
        time.sleep(0.01)
        self.w("notes/a.md", "# Alpha\nnow about giraffes\n")
        rep = self.index()
        self.assertEqual((rep.updated, rep.unchanged), (1, 2))
        self.assertEqual(core.search(self.conn, "giraffes")[0][0].path.endswith("a.md"), True)
        self.assertEqual(core.search(self.conn, "fox")[0], [])
        os.remove(os.path.join(self.root, "notes", "c.json"))
        rep = self.index()
        self.assertEqual(rep.removed, 1)
        self.assertEqual(core.search(self.conn, "example")[0], [])

    def test_dotted_token_and_filters(self):
        self.index()
        hits, mode = core.search(self.conn, "mail.example.com")
        self.assertEqual(len(hits), 1)
        hits, _ = core.search(self.conn, "fox", path_glob="*.txt")
        self.assertEqual(hits, [])
        hits, _ = core.search(self.conn, "fox", since=core.parse_date("2999-01-01"))
        self.assertEqual(hits, [])
        hits, mode = core.search(self.conn, "fox nonexistentterm")
        self.assertEqual(mode, "or")
        self.assertEqual(len(hits), 1)

    def test_hostile_query_does_not_crash(self):
        self.index()
        for q in ['"', "AND OR NOT", "foo*(", "a:b", "'; DROP TABLE files;--", "()"]:
            core.search(self.conn, q)

    def test_chunk_lines(self):
        text = "\n".join(f"l{i}" for i in range(1, 101))
        chunks = list(core.chunk_text(text))
        self.assertEqual(chunks[0][0], 1)
        self.assertEqual(chunks[-1][1], 100)
        self.assertEqual(sum(b - a + 1 for a, b, _ in chunks), 100)


if __name__ == "__main__":
    unittest.main()
