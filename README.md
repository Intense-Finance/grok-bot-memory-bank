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

## Always-on service (fast lookups from the shell)

The one-shot CLI spends most of its ~34 ms starting Python and opening the database. The `serve` mode keeps the database open in a long-lived process and answers searches over a Unix domain socket, so a lookup from the shell costs about 2–3 ms end to end (see the service table under [Benchmark](#benchmark)).

### Pieces

| Piece | Path |
|---|---|
| Server | `python3 -m grobie_memory_bank serve` (module `grobie_memory_bank/server.py`) |
| Fast client (C, standard library only) | source `client/gmb.c`; built to `<state>/bin/gmb` |
| Supervisor loop (restarts the server on crash, backoff 1 s → 60 s) | `service/supervise.sh` |
| Control scripts | `service/start.sh`, `service/stop.sh`, `service/status.sh` (shared settings in `service/common.sh`) |
| State directory (`<state>`, mode 700) | `/workspace/grobie/memory-bank-data/service` (override `GROBIE_MB_STATE`) |
| Socket (mode 600, Unix domain only, never TCP) | `<state>/mb.sock` (override `--socket` / `GROBIE_MB_SOCKET`) |
| Log | `<state>/service.log` |
| Pidfiles | `<state>/supervisor.pid`, `<state>/server.pid` |
| Re-index roots / extra excludes (one per line) | `<state>/roots.txt`, `<state>/excludes.txt` |

There is no systemd on the box, so `supervise.sh` is the supervisor. It runs detached (`setsid nohup`), holds a `flock` so only one supervisor runs, and closes that lock for the server so a server orphaned by a killed supervisor does not block a new supervisor. A new supervisor adopts a server that is still running instead of starting a second one.

### Commands

```sh
service/start.sh     # idempotent: builds the client if needed, starts the supervisor if not running, health-checks
service/status.sh    # supervisor + server alive, and a real search through the socket returns results; exit 0 healthy, 1 not
service/status.sh --wait 15
service/stop.sh      # stops supervisor and server (removes only its own pid/socket files)

<state>/bin/gmb "jetson thor memory"          # same text output as `search`
<state>/bin/gmb --json -n 5 "gearbox torque"
<state>/bin/gmb ping | status | reindex
```

`start.sh` is safe to call from a periodic health check: if everything is running it changes nothing; if the box was rebooted or replaced it brings the service back. Typical check: `service/status.sh || service/start.sh`.

The client takes the same search options as the CLI (`-n/--limit`, `--path`, `--since`, `--until`, `--mode`, `--raw`, `--chunks`, `--json`) and returns the same output and exit codes (0 results, 1 no results, 2 error). Exit code 3 means the server could not be reached. If no C compiler is available, `start.sh` warns and the status check falls back to a small Python socket client.

### Automatic re-indexing

Inside the server a background thread runs the normal incremental `index` (same mtime/size check, same built-in skips and secret-name exclusions, plus the globs in `excludes.txt`) over the roots in `roots.txt`:

- first pass about 5 s after start, then every 600 s (10 min); change with `--reindex-interval SECONDS`, 0 disables the schedule;
- `gmb reindex` asks for a pass right away;
- a no-change pass takes about 0.8–1.4 s on the current corpus; searches keep answering while it runs (measured median unchanged, occasional single lookup up to ~20 ms);
- the roots list is read on every pass, so adding a root to `roots.txt` takes effect without a restart.

Limits: only the roots listed in `roots.txt` are scanned. A new top-level project folder is not picked up until it is added to that list. Files that disappear are pruned only inside the scanned roots, as with the CLI.

### Wire protocol

One request and one reply per connection. Request: `GMB1 <json object>\n`, for example `GMB1 {"op":"search","query":"jetson thor","limit":5,"json":true}\n`. Reply: `GMB1 <exit-code> <nbytes>\n` followed by exactly `<nbytes>` bytes of body. Ops: `search`, `ping`, `status` (JSON with uptime, request count and the last re-index result), `reindex`.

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

### Service client latency

Measured 2026-12-07 ~21:40 CST on the same box and the same 20 queries (`bench/queries.json`, `limit` 10, `--json`), modes interleaved per query, 15 timed runs each after warm-ups. "Median" = median over the 20 per-query medians. The machine was busier during this run (load average ~0.9 to ~3.6) than during the published benchmark above, which is why the one-shot CLI reads higher here (30–42 ms) than the 34.3 ms there.

| lookup from the shell / process | median latency |
|---|---:|
| `gmb` client → always-on service (Unix socket) | 2.7 ms |
| in-process `core.search` | 1.5–1.7 ms |
| one-shot CLI `python3 -m grobie_memory_bank search --json` | 30–42 ms |

The `gmb` round trip adds about 1 ms over the in-process search (process start of the small C client plus socket). That is roughly 11–15x faster than the one-shot CLI.

## Development

```sh
python3 -m unittest discover -s tests
```

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
