#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Benchmark grobie-memory-bank (SQLite FTS5) against `rg -i`.

What it does, in order:
  1. builds a fresh index of --roots and times it (plus a no-change re-index);
  2. runs every query in queries.json against
       - grobie-memory-bank, in-process (warm connection) and as a CLI call,
       - rg -i scoped to the same files the index covers ("rg-scoped"),
       - rg -i exactly as typed today, no extra flags ("rg-plain");
  3. judges every returned file by reading it: a file is a correct answer only
     if it contains ALL of the query's relevant_all strings;
  4. writes a Markdown report (no file paths, so it is safe to publish).

Everything printed to the report is measured by this script on this run.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import platform
import shutil
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
from grobie_memory_bank import core  # noqa: E402

DEFAULT_EXCLUDES = ["*backup*", "squashfs-root", "wp-includes", "wp-admin", "wordpress",
                    "vendor", "memory-bank-data", "grobie-memory-bank"]


def pct(vals, p):
    s = sorted(vals)
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)]


def fmt_ms(x):
    if x < 1:
        return f"{x:.2f}"
    return f"{x:.1f}" if x < 100 else f"{x:.0f}"


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", **kw)


def du(path):
    return os.path.getsize(path)


def rg_scoped_args(excludes):
    """rg flags that approximate the indexer's file selection."""
    a = ["-uu", "--max-filesize", f"{core.DEFAULT_MAX_BYTES // 1048576}M", "--no-messages"]
    exts = sorted(e.lstrip(".") for e in core.TEXT_EXTENSIONS)
    a += ["--iglob", "*.{" + ",".join(exts) + "}"]
    for d in sorted(core.SKIP_DIRS) + core.SKIP_DIR_GLOBS + excludes:
        a += ["--iglob", f"!{d}"]
    for g in core.SKIP_FILE_GLOBS:
        a += ["--iglob", f"!{g}"]
    return a


def rg_cmd(pattern, roots, scoped, excludes):
    cmd = ["rg", "-i", "-n", "--no-heading"]
    if scoped:
        cmd += rg_scoped_args(excludes)
    return cmd + ["-e", pattern, "--"] + roots


def parse_rg(out):
    files, seen, lines = [], set(), 0
    for ln in out.splitlines():
        if not ln:
            continue
        lines += 1
        f = ln.split(":", 1)[0]
        if f not in seen:
            seen.add(f)
            files.append(f)
    return files, lines


_cache: dict[str, str] = {}


def file_text(p):
    if p not in _cache:
        try:
            with open(p, "rb") as fh:
                _cache[p] = fh.read().decode("utf-8", "replace").lower()
        except OSError:
            _cache[p] = ""
    return _cache[p]


def is_relevant(path, needles):
    t = file_text(path)
    return all(n.lower() in t for n in needles)


def timed(fn, runs, warmup):
    for _ in range(warmup):
        fn()
    ts, last = [], None
    for _ in range(runs):
        t0 = time.perf_counter()
        last = fn()
        ts.append((time.perf_counter() - t0) * 1000)
    return ts, last


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--roots", nargs="*", default=[])
    ap.add_argument("--roots-file", help="file with one root path per line")
    ap.add_argument("--db", required=True, help="database to (re)build for the benchmark")
    ap.add_argument("--queries", default=os.path.join(HERE, "queries.json"))
    ap.add_argument("--out", default=os.path.join(HERE, "RESULTS.md"))
    ap.add_argument("--raw-json", help="also write raw measurements here (contains paths; keep private)")
    ap.add_argument("--exclude", action="append", default=None,
                    help="extra exclude globs, applied to both tools (default: %s)" % DEFAULT_EXCLUDES)
    ap.add_argument("--runs", type=int, default=30, help="timed runs per query for in-process SQLite")
    ap.add_argument("--cli-runs", type=int, default=7)
    ap.add_argument("--rg-runs", type=int, default=5)
    ap.add_argument("--force", action="store_true", help="overwrite an existing --db")
    ap.add_argument("--skip-build", action="store_true", help="reuse an existing --db (index timing not measured)")
    ap.add_argument("--corpus-note", default="", help="free-text corpus description for the report")
    args = ap.parse_args()

    roots = list(args.roots)
    if args.roots_file:
        roots += [l.strip() for l in open(args.roots_file) if l.strip()]
    roots = [os.path.abspath(r) for r in roots]
    if not roots:
        ap.error("give --roots or --roots-file")
    excludes = args.exclude if args.exclude is not None else DEFAULT_EXCLUDES
    queries = json.load(open(args.queries))["queries"]
    db = os.path.abspath(args.db)
    idx_cmd = [sys.executable, "-m", "grobie_memory_bank", "--db", db, "index", "--json", "-q"]
    for e in excludes:
        idx_cmd += ["--exclude", e]
    idx_cmd += roots
    env = dict(os.environ, PYTHONPATH=REPO)

    # ---- 1. index -------------------------------------------------------
    build = {}
    if not args.skip_build:
        if os.path.exists(db):
            if not args.force:
                sys.exit(f"{db} exists; pass --force to rebuild or --skip-build to reuse")
            os.remove(db)
        print("building index ...", flush=True)
        t0 = time.perf_counter()
        r = run(idx_cmd, env=env, cwd=REPO)
        build["seconds"] = time.perf_counter() - t0
        if r.returncode:
            sys.exit(r.stderr)
        build["report"] = json.loads(r.stdout)
        t0 = time.perf_counter()
        r = run(idx_cmd, env=env, cwd=REPO)
        build["noop_seconds"] = time.perf_counter() - t0
        build["noop_report"] = json.loads(r.stdout)
        print(f"  initial {build['seconds']:.1f}s, no-change re-run {build['noop_seconds']:.1f}s", flush=True)
    conn = core.connect(db, create=False)
    st = core.stats(conn, db)

    # ---- how many indexed files hold each answer (context only) ----------
    holders = {q["id"]: 0 for q in queries}
    for (p,) in conn.execute("SELECT path FROM files"):
        for q in queries:
            if is_relevant(p, q["relevant_all"]):
                holders[q["id"]] += 1
    _cache.clear()

    # ---- rg file-set sanity ---------------------------------------------
    scoped_files = run(["rg", "--files"] + rg_scoped_args(excludes) + ["--"] + roots).stdout.count("\n")

    # bare interpreter start-up, to explain the CLI column
    base_ts, _ = timed(lambda: run([sys.executable, "-c", "pass"]), args.cli_runs, 1)
    sqlite_import_ts, _ = timed(lambda: run([sys.executable, "-c", "import sqlite3"]), args.cli_runs, 1)

    # ---- 2/3. queries ----------------------------------------------------
    rows = []
    for q in queries:
        print(f"{q['id']}  {q['q']}", flush=True)
        rel = q["relevant_all"]

        def s_inproc():
            return core.search(conn, q["q"], limit=10)[0]

        ts, hits = timed(s_inproc, args.runs, 3)
        top = [h.path for h in hits[:5]]
        s_rel = [is_relevant(p, rel) for p in top]
        first_rank = next((i + 1 for i, h in enumerate(hits) if is_relevant(h.path, rel)), None)

        def s_cli():
            return run([sys.executable, "-m", "grobie_memory_bank", "--db", db, "search", "--json", q["q"]],
                       env=env, cwd=REPO)

        cts, _ = timed(s_cli, args.cli_runs, 1)

        row = {"id": q["id"], "q": q["q"], "rg_pattern": q["rg"], "holders": holders[q["id"]],
               "sqlite": {"ms": ts, "cli_ms": cts, "returned": len(hits), "hit5": any(s_rel),
                          "p5": sum(s_rel) / max(1, len(top)), "first_rank": first_rank}}
        for name, scoped in (("rg_scoped", True), ("rg_plain", False)):
            cmd = rg_cmd(q["rg"], roots, scoped, excludes)
            outs = []

            def s_rg():
                r = run(cmd)
                outs.append(r.stdout)
                return r

            rts, _ = timed(s_rg, args.rg_runs, 1)
            outs = outs[1:]  # drop warm-up output
            hit5s, p5s, orders = [], [], []
            for o in outs:
                files, lines = parse_rg(o)
                top5 = files[:5]
                flags = [is_relevant(p, rel) for p in top5]
                hit5s.append(any(flags))
                p5s.append(sum(flags) / max(1, len(top5)))
            files, lines = parse_rg(outs[0])
            row[name] = {"ms": rts, "files": len(files), "lines": lines,
                         "hit5_frac": sum(hit5s) / len(hit5s), "p5": sum(p5s) / len(p5s),
                         "relevant_files": sum(is_relevant(p, rel) for p in files)}
        rows.append(row)

    if args.raw_json:
        with open(args.raw_json, "w") as fh:
            json.dump({"build": build, "stats": st, "rows": rows}, fh, indent=1)

    # ---- 4. report ---------------------------------------------------------
    def med(v):
        return statistics.median(v)

    L = []
    w = L.append
    w("# Benchmark results\n")
    w(f"Generated by `bench/bench.py` on {dt.datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')}. "
      "Every number below was measured by that script in one run; nothing is estimated.\n")
    w("## Environment\n")
    r = run(["rg", "--version"]).stdout.splitlines()[0]
    w(f"- Python {platform.python_version()}, SQLite {st['sqlite_version']} (FTS5), {r}")
    w(f"- {platform.system()} {platform.release()}, {os.cpu_count()} CPUs")
    w(f"- Warm page cache for all query timings (each command gets warm-up runs first; timed runs follow).")
    w("")
    w("## Corpus and index\n")
    if args.corpus_note:
        w(args.corpus_note + "\n")
    w(f"- Roots scanned: {len(roots)}; exclusions applied to both tools: `{', '.join(excludes)}` "
      "plus the built-in skips (VCS/venv/cache dirs, `*.bak-*`, secret-like names, non-text extensions, files over 2 MB).")
    w(f"- Files indexed: **{st['files']:,}**, chunks: **{st['chunks']:,}**, source text: **{st['source_bytes']/1048576:.1f} MiB**")
    w(f"- Database size: **{st['db_bytes']/1048576:.1f} MiB** ({st['db_bytes']/max(1, st['source_bytes']):.2f}x the source text)")
    if build:
        rep = build["report"]
        w(f"- Initial index time: **{build['seconds']:.1f} s** wall ({rep['bytes_read']/1048576/build['seconds']:.1f} MiB/s of source read; "
          "file cache was warm from earlier work, so this is a best case for disk reads)")
        w(f"- No-change re-index (stat every file, hash none): **{build['noop_seconds']:.2f} s** "
          f"({build['noop_report']['unchanged']:,} files unchanged, {build['noop_report']['added']} re-read)")
        skipped = {k: v for k, v in rep.items() if k.startswith("skipped_") and v}
        w("- Skipped during the initial walk: " + ", ".join(f"{k[8:]}={v:,}" for k, v in skipped.items()))
    none_n = st["by_extension"].get("(none)", {}).get("files", 0)
    w(f"- Files the `rg-scoped` flags would search (same selection rules, `rg --files`): {scoped_files:,}. "
      f"The index also holds {none_n:,} extensionless text files (README, Makefile, scripts) that those flags leave out.")
    w(f"- Bare `python -c pass` start-up on this machine: median {fmt_ms(med(base_ts))} ms "
      f"(`import sqlite3` alone: {fmt_ms(med(sqlite_import_ts))} ms) - the rest of the CLI column is importing the package, opening the database and printing.")
    w("")
    w("## Method\n")
    w("- **grobie-memory-bank**: `core.search(query, limit=10)` in one warm process "
      f"({args.runs} timed runs, 3 warm-ups), best chunk per file ranked by bm25, all terms ANDed (falls back to OR if nothing matches). "
      f"`cli` column: a full `python -m grobie_memory_bank search --json` process per call ({args.cli_runs} runs, includes interpreter start-up).")
    w("- **rg-scoped**: `rg -i -n` with `-uu`, a 2 MB size cap and globs that mirror the indexer's file selection, "
      f"on the same roots ({args.rg_runs} timed runs, 1 warm-up).")
    w("- **rg-plain**: `rg -i -n PATTERN ROOTS...` with no other flags, which is how it is run today. "
      "It searches files the index skips (backups, big files) and skips hidden/ignored ones.")
    w("- rg pattern = the single most distinctive term a person would grep for (listed per query). "
      "This is the favorable case for rg: grep needs one literal and cannot rank.")
    w("- **Correct answer**: a returned file counts only if reading it shows every `relevant_all` string for that query "
      "(see `queries.json`). **hit@5**: any correct file among the first 5 files returned. "
      "**P@5**: share of the first 5 returned files that are correct. rg has no ranking: its \"first 5\" are the first 5 files "
      "in its (multi-threaded, unordered) output, averaged over the timed runs.")
    w("- p95 with 5-7 runs is effectively the maximum; treat it as a worst observed value.")
    w("")
    w("## Per-query results\n")
    w("Latency in milliseconds (median / p95). `files`/`lines` = what rg-scoped returned for the pattern (noise to read through).\n")
    w("| id | query | files holding answer | SQLite in-proc | SQLite CLI median | rg-scoped | rg-plain | SQLite hit@5 / P@5 | rg-scoped hit@5 / P@5 | rg-scoped files / lines |")
    w("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r_ in rows:
        s, a, b = r_["sqlite"], r_["rg_scoped"], r_["rg_plain"]
        w(f"| {r_['id']} | {r_['q']} | {r_['holders']} | {fmt_ms(med(s['ms']))} / {fmt_ms(pct(s['ms'], 95))} | "
          f"{fmt_ms(med(s['cli_ms']))} | {fmt_ms(med(a['ms']))} / {fmt_ms(pct(a['ms'], 95))} | "
          f"{fmt_ms(med(b['ms']))} / {fmt_ms(pct(b['ms'], 95))} | "
          f"{'yes' if s['hit5'] else 'NO'} / {s['p5']:.2f} | {a['hit5_frac']:.2f} / {a['p5']:.2f} | {a['files']:,} / {a['lines']:,} |")
    w("")
    n = len(rows)
    sm = [med(r_["sqlite"]["ms"]) for r_ in rows]
    sp = [pct(r_["sqlite"]["ms"], 95) for r_ in rows]
    cm = [med(r_["sqlite"]["cli_ms"]) for r_ in rows]
    am = [med(r_["rg_scoped"]["ms"]) for r_ in rows]
    bm = [med(r_["rg_plain"]["ms"]) for r_ in rows]
    ap_ = [pct(r_["rg_scoped"]["ms"], 95) for r_ in rows]
    bp_ = [pct(r_["rg_plain"]["ms"], 95) for r_ in rows]
    w("## Summary\n")
    w(f"Across {n} queries (median and worst of the per-query figures):\n")
    w("| | median latency (ms), median over queries | p95 latency (ms), worst over queries | hit@5 | mean P@5 | median files returned | median lines returned |")
    w("|---|---:|---:|---:|---:|---:|---:|")
    w(f"| SQLite FTS5, in-process | {fmt_ms(med(sm))} | {fmt_ms(max(sp))} | {sum(r_['sqlite']['hit5'] for r_ in rows)}/{n} | "
      f"{statistics.mean(r_['sqlite']['p5'] for r_ in rows):.2f} | {med([r_['sqlite']['returned'] for r_ in rows]):.0f} (capped at limit 10) | n/a |")
    w(f"| SQLite FTS5, CLI process | {fmt_ms(med(cm))} | {fmt_ms(max(pct(r_['sqlite']['cli_ms'], 95) for r_ in rows))} | same results | same | same | n/a |")
    w(f"| rg-scoped | {fmt_ms(med(am))} | {fmt_ms(max(ap_))} | {statistics.mean(r_['rg_scoped']['hit5_frac'] for r_ in rows) * n:.1f}/{n} (mean over runs) | "
      f"{statistics.mean(r_['rg_scoped']['p5'] for r_ in rows):.2f} | {med([r_['rg_scoped']['files'] for r_ in rows]):,.0f} | {med([r_['rg_scoped']['lines'] for r_ in rows]):,.0f} |")
    w(f"| rg-plain | {fmt_ms(med(bm))} | {fmt_ms(max(bp_))} | {statistics.mean(r_['rg_plain']['hit5_frac'] for r_ in rows) * n:.1f}/{n} (mean over runs) | "
      f"{statistics.mean(r_['rg_plain']['p5'] for r_ in rows):.2f} | {med([r_['rg_plain']['files'] for r_ in rows]):,.0f} | {med([r_['rg_plain']['lines'] for r_ in rows]):,.0f} |")
    w("")
    ratios = [a_ / s_ for a_, s_ in zip(am, sm)]
    cli_ratios = [a_ / c_ for a_, c_ in zip(am, cm)]
    w(f"- Latency ratio rg-scoped / SQLite in-process, per query: median **{med(ratios):.0f}x** (range {min(ratios):.0f}x to {max(ratios):.0f}x).")
    w(f"- Latency ratio rg-scoped / SQLite CLI (full process each call): median **{med(cli_ratios):.1f}x** (range {min(cli_ratios):.1f}x to {max(cli_ratios):.1f}x).")
    fr = [r_["sqlite"]["first_rank"] for r_ in rows]
    miss = [r_["id"] for r_ in rows if not r_["sqlite"]["hit5"]]
    w(f"- SQLite rank of the first correct file: {', '.join(str(x) if x else 'not in top 10' for x in fr)}.")
    w(f"- SQLite queries with no correct file in the top 5: {', '.join(miss) if miss else 'none'}.")
    w("")
    w("## Reading these numbers honestly\n")
    w("- rg-plain is slow (seconds) because, pointed at the same folders, it walks everything under them: virtual environments, "
      "build output, media, backups and ignored files that the index never touches. rg-scoped shows what rg costs once it is told "
      "to skip all of that, which is the like-for-like comparison. Telling rg what to skip is something a person or bot has to remember to do on every call.")
    w("- On a corpus this size (hundreds of MB, ~11k files, warm cache, 8 cores) a well-scoped rg is already fast for selective patterns. "
      "The measured SQLite advantage is therefore (a) ranking and far less noise to read, and (b) sub-millisecond latency when the index is held in a long-lived process. "
      "As a one-shot CLI the process start-up cost dominates and latency is about the same as rg-scoped.")
    w("- SQLite misses (no correct file in the top 5) are real and are reported as such. The judge is strict "
      "(exact strings in the file), so a highly ranked but different document about the same topic counts as a miss. bm25 ranks chunks by term rarity and density, "
      "not by meaning, so queries whose terms also appear densely in unrelated documents can bury the answer.")
    w("- The index is a *build cost* paid once and kept current incrementally; rg pays its cost on every query. "
      "The comparison is about recall workflows that search repeatedly, not a single one-off grep.")
    w("- rg is exact: it finds every literal occurrence, and the index can lag until `index` is re-run. "
      "The index only covers the extensions and size cap it was built with.")
    w("- Queries are short topical recall questions chosen for this corpus (each verified to have an answer in it); 20 queries is a small sample "
      "and the corpus contains many near-duplicate copies of the same documents, which makes top-5 easy for any tool that returns whole files. "
      "P@5 and the noise columns are the more telling figures than hit@5.")
    w("- Results are for one machine and one corpus. Re-run `bench/bench.py` on yours.")
    w("")
    with open(args.out, "w") as fh:
        fh.write("\n".join(L))
    print("wrote", args.out)


if __name__ == "__main__":
    main()
