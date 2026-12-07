# grobie-memory-bank

A searchable long-term memory bank for the Grobie crew: it indexes plain-text files (notes, research, drafts, logs, code) into a single SQLite database with FTS5 full-text search and returns bm25-ranked results as `path:line` plus a snippet.

This is the **SQLite benchmark build**. It exists to measure what an FTS5 index actually gains over `rg -i` for recall queries, so the benchmark (in `bench/`) is as much a part of the project as the tool. Pure Python 3 standard library, no dependencies, GPLv3.

## Install

Needs Python 3.9+ whose `sqlite3` module was built with FTS5 (true for stock Debian, Ubuntu and python.org builds).

```sh
git clone https://github.com/Intense-Finance/grobie-memory-bank
cd grobie-memory-bank
pip install .            # installs the `grobie-memory-bank` command
# or run without installing:
python3 -m grobie_memory_bank --help
```

## Usage

The database defaults to `/workspace/grobie/memory-bank-data/mb.sqlite` (outside the repo). Override with `--db PATH` (placed before the subcommand) or the `GROBIE_MB_DB` environment variable.

```sh
# index folders or files; re-running only re-reads files whose mtime/size changed
grobie-memory-bank index ~/notes ~/projects --exclude 'drafts-old' --max-mb 2

# ranked search
grobie-memory-bank search "jetson thor memory"
grobie-memory-bank search "gearbox torque" -n 5 --path '*/research/*' --since 2026-11-01
grobie-memory-bank search "dmarc policy" --json
grobie-memory-bank search '"exact phrase" other' --mode and
grobie-memory-bank search 'thor NEAR(memory gb, 5)' --raw      # raw FTS5 syntax

grobie-memory-bank stats
```

Search options: `-n/--limit`, `--path GLOB` (or substring), `--since/--until YYYY-MM-DD` (file mtime), `--mode auto|and|or`, `--raw`, `--chunks` (every matching chunk instead of the best chunk per file), `--json`.

Plain queries are split into terms and ANDed; `"double quotes"` make phrases and `host.name.example` style tokens are matched as phrases of their parts. In the default `auto` mode, if no chunk contains every term the search falls back to matching any term and says so.

### What is indexed

- Indexed: files with a text-like extension (`md txt json csv html xml yaml py sh sql log css js ...`, see `TEXT_EXTENSIONS` in `core.py`) plus extensionless files that pass a NUL-byte sniff.
- Each file is stored with path, mtime, size and SHA-256, and cut into chunks of at most about 1,200 characters / 40 lines, each remembering its start and end line. Over-long single lines (minified HTML/JSON) are split by characters and keep their line number.
- Skipped: binaries (NUL bytes), media and archives (by extension), `node_modules`, `.git`, virtualenvs, caches, directories named `backups`, `*.bak` / `*.bak-*` backups, files larger than the cap (default 2 MB), and anything that looks like a secret: names such as `.env*`, `*credential*`, `*secret*`, `*password*`, `*.pem`, `*.key`, `id_rsa*`, and files that begin with a private-key block. The database file itself is never indexed.
- Incremental: unchanged files (same mtime and size) are skipped without being read; files whose mtime changed but whose hash did not only get their metadata refreshed; vanished files are pruned from the scanned roots (`--no-prune` to keep them).

### Limits

- Keyword search with bm25 ranking, not semantic search: it will not find a synonym you did not write. It ranks by term rarity and density, so an unrelated document that repeats your words can outrank the one that holds the answer (the benchmark shows misses).
- The index lags the disk until you run `index` again. Search never writes to the database (it is opened read-only).
- Filename-based secret skipping is a safety net, not a guarantee. Secrets inside ordinary text files are indexed like any other text. Keep the database private (it is a searchable copy of your files) and never commit it; `.gitignore` excludes database files.
- The database is about 1.5x the size of the indexed text.
- Single writer: run one `index` at a time.

## Benchmark

`bench/bench.py` builds a fresh index, times it, runs the queries in `bench/queries.json` against the index and against `rg -i`, and writes `bench/RESULTS.md`. Correctness is judged by reading each returned file for the query's required strings, not by either tool's own ranking. The corpus used for the published results is private (about 11.6k files, 389 MiB of text); the script runs on any folders you give it, with your own `queries.json`:

```sh
python3 bench/bench.py --roots ~/notes ~/projects --db /tmp/bench.sqlite --force --queries my-queries.json
```

Headline numbers from the published run (details, method and caveats in [`bench/RESULTS.md`](bench/RESULTS.md); one machine, 8 CPUs, warm cache, 20 queries):

| | median latency | worst p95 | right file in top 5 | mean precision@5 |
|---|---:|---:|---:|---:|
| grobie-memory-bank, in-process | 1.1 ms | 4.4 ms | 16 / 20 | 0.69 |
| grobie-memory-bank, one CLI process per query | 34 ms | 48 ms | 16 / 20 | 0.69 |
| `rg -i`, scoped to the same files | 60 ms | 1,006 ms | 14.4 / 20 | 0.45 |
| `rg -i`, plain, as typed today | 4,886 ms | 12,995 ms | 13.4 / 20 | 0.41 |

Index: 11,600 files, 358,906 chunks, 601 MiB database from 389 MiB of text, built in 36.8 s; a no-change re-index takes 0.81 s.

What this does and does not show: the index is much faster than plain `rg` over everything (which walks virtual environments, media and backups), and has sub-millisecond latency when held in a long-lived process. Against a well-scoped `rg` the one-shot CLI advantage is small (the process start-up dominates), and rg is exact while the index can miss on ranking: 4 of the 20 queries did not surface a correct file in the top 5. The real gain here is ranking and far less output to read, not raw speed.

## Development

```sh
python3 -m unittest discover -s tests
```

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
