# grok-bot-memory-bank

> **Renamed:** this project was called `grobie-memory-bank`. It is now `grok-bot-memory-bank` because it works for any Grok Bot, one bot or many, not just the one it was first written for. The old GitHub URL redirects here.
>
> **Community project by INTENSE FINANCE, LLC. It is not an official xAI or Grok product.**

**See also:** Grobie's open hardware drawings, CAD and studies are public at [github.com/Intense-Finance/grobie-open-hardware](https://github.com/Intense-Finance/grobie-open-hardware).

A searchable long-term memory for Grok Bots. It indexes the plain-text files in your bot's workspace (notes, research, drafts, logs, code) into one SQLite database with FTS5 full-text search and answers bm25-ranked queries as `path:line` plus a snippet, in about 2.7 ms from the shell, through a small always-on local service. Pure Python 3 standard library plus an optional tiny C client. GPLv3.

```sh
curl -fsSL https://raw.githubusercontent.com/Intense-Finance/grok-bot-memory-bank/main/install.sh | bash
gmb "what you are looking for"
```

That is the whole setup. The installer fetches the code, builds the `gmb` client, indexes your workspace, starts the service and health-checks it. Re-running it is safe.

## Contents

[Install](#install) · [Use it](#use-it-gmb) · [Add it as a Grok Bot skill](#add-it-as-a-grok-bot-skill) · [Configuration](#configuration) · [How it works](#how-it-works) · [One bot or many](#one-bot-or-many-on-one-box) · [Box replacement](#box-replacement-and-self-healing) · [Commands](#service-commands) · [CLI](#usage) · [Benchmark](#benchmark) · [Development](#development)

## Install

Needs Python 3.9+ whose `sqlite3` was built with FTS5 (stock Debian, Ubuntu and python.org builds are), `bash`, and `git` (or `curl` and `tar`). A C compiler is optional: with one you get the C client (about 2 ms per lookup); without one the installer uses a pure-Python client (same results, slower start-up).

```sh
# one command
curl -fsSL https://raw.githubusercontent.com/Intense-Finance/grok-bot-memory-bank/main/install.sh | bash

# or from a clone
git clone https://github.com/Intense-Finance/grok-bot-memory-bank && cd grok-bot-memory-bank && ./install.sh
```

Options: `--install-dir DIR`, `--data-dir DIR`, `--workspace DIR`, `--no-index`, `--no-start`, `--no-link` (or the environment variables `MEMORY_BANK_INSTALL_DIR`, `MEMORY_BANK_DIR`, `MEMORY_BANK_WORKSPACE`). Defaults on a Grok Bot box: code in `/workspace/tools/grok-bot-memory-bank`, data in `/workspace/memory-bank`, the `gmb` command linked into `~/.local/bin`. Elsewhere: `~/.local/share/...` and `$HOME` as the workspace.

What the installer does, in order: checks Python and FTS5; clones (or updates) the code; writes `~/.config/memory-bank/config` if there is none (an existing config is never overwritten); builds the client; makes the first index; starts the service; checks health with a real query; links `gmb`. It deletes nothing.

## Use it (`gmb`)

```sh
gmb "jetson thor memory"                 # ranked results: path:line and a snippet
gmb -n 5 "gearbox torque" --path '*/research/*' --since 2026-11-01
gmb --json "dmarc policy"
gmb status                               # uptime, last index pass, file count
gmb reindex                              # index pass now
gmb looks [NAME]                         # locked crew looks: LOOK.md + reference stills
```

It takes the same search options as the CLI (`-n/--limit`, `--path`, `--since`, `--until`, `--mode auto|and|or`, `--raw`, `--chunks`, `--json`) and returns the same output and exit codes (0 results, 1 none, 2 error, 3 server unreachable). **If the service is down, `gmb` starts it and retries**, so any bot that just calls `gmb` keeps it alive.

## Add it as a Grok Bot skill

The repo ships a ready-made skill at [`skills/memory-bank/SKILL.md`](skills/memory-bank/SKILL.md). It tells a bot when to use `gmb` (recall earlier work, find the file holding a fact, before `rg`), how to read results, and how to install it if missing. To add it, tell your Grok Bot something like: *"Save the skill at https://github.com/Intense-Finance/grok-bot-memory-bank/blob/main/skills/memory-bank/SKILL.md as a skill called memory-bank"*, or paste the file's text when asked for a skill's content. After that, your bot reaches for `gmb` by itself. With several bots on one box, add it to each (or to your shared skills).

## Configuration

Settings come from environment variables first, then the config file, then built-in defaults. Nothing is tied to one machine.

Config file: `~/.config/memory-bank/config` (or `$XDG_CONFIG_HOME/memory-bank/config`, or the path in `MEMORY_BANK_CONFIG`). Plain `key = value` lines; `#` starts a comment; `root` and `exclude` can repeat.

| Key | Meaning | Default |
|---|---|---|
| `data_dir` | holds `mb.sqlite` and `service/` (socket, log, pidfiles, client) | `/workspace/memory-bank` if `/workspace` exists, else `~/.local/share/memory-bank` |
| `repo` | install directory (how `gmb` finds `service/start.sh` to auto-start) | written by the installer |
| `workspace` | folder whose top-level folders are indexed automatically | `/workspace` if it exists, else `$HOME` |
| `auto_roots` | `1`: index every top-level folder of `workspace`; `0`: only the `root` lines | `1` |
| `root` | extra folder or file to index (repeatable) | none |
| `exclude` | extra glob, matched on names or full paths (repeatable) | none |
| `reindex_interval` | seconds between incremental passes, `0` = off | `600` |
| `max_mb` | skip files larger than this | `2` |
| `health_query` | query `service/status.sh` runs | `the` |

Environment: `MEMORY_BANK_CONFIG`, `MEMORY_BANK_DIR`, `MEMORY_BANK_DB`, `MEMORY_BANK_SOCKET`, `MEMORY_BANK_WORKSPACE`, `MEMORY_BANK_REINDEX_INTERVAL`, `MEMORY_BANK_REPO`, and `MEMORY_BANK_NO_AUTOSTART=1` to stop `gmb` from starting the service.

Inspect what is in force: `python3 -m grobie_memory_bank config` (settings) and `python3 -m grobie_memory_bank roots` (the folders that will be indexed and the excludes).

**What gets indexed by default.** Every top-level folder of the workspace, recomputed on every pass, so a folder you create tomorrow is picked up with no config change. Skipped: dot-named folders; `dist`, `build`, `out`, `coverage`, `target`, `browser-cdp` and `screenshots` at the top level (Grok Bot boxes wipe these on replacement); folders matching `*backup*`, `squashfs-root`, `wp-includes`, `wp-admin`, `wordpress`, `vendor`, `node_modules`, `.git`, virtual environments and caches at any depth; the data directory and the install directory; loose files directly in the workspace. If `~/agent-data/workflows` exists (a Grok Bot's skills folder) it is indexed too. File-level skips (binaries, media, archives, files over the size cap, secret-like names and key files) are listed under [What is indexed](#what-is-indexed).

Files that disappear, and folders you newly exclude, are dropped from the index on the next pass. A safety guard refuses to drop more than half the index in one pass (for example if a disk was briefly not mounted) and logs a warning instead.

## How it works

- `python3 -m grobie_memory_bank serve` keeps the SQLite database open (read-only) in one long-lived process and answers searches over a **Unix domain socket** (`<data_dir>/service/mb.sock`, mode 600, in a mode 700 directory; never a network port). The `gmb` client sends one request and prints the reply, so a lookup avoids Python start-up and costs about 2.7 ms.
- A background thread in the same process runs the normal incremental index every `reindex_interval` seconds (first pass at start). A no-change pass over about 13,000 files takes about 1 second and searches keep answering while it runs.
- `service/supervise.sh` is a small supervisor loop (there is usually no systemd or cron on a Grok Bot box): it restarts the server on a crash with backoff (1 s, doubling to 60 s), holds a lock so only one supervisor runs, and adopts a server that is still running if the supervisor itself was killed.
- On a brand-new data directory the server creates an empty index and fills it right away, so even a service started with no prior install step becomes useful within a minute.

The Python package keeps its original name, `grobie_memory_bank`, so existing installs and scripts keep working; the commands are `gmb` and `grok-bot-memory-bank` (alias `grobie-memory-bank`).

## One bot or many on one box

One service per box serves every bot on it: they all call the same `gmb` and share the same index of the shared workspace, so one bot finds what another wrote. A single bot on its own box uses exactly the same setup. Nothing needs configuring either way. To keep a bot's folders private from the others, put them outside the workspace root or add an `exclude` line.

## Box replacement and self-healing

Grok Bot boxes have no cron and are replaced from time to time. Under `/workspace`, folders named `dist`, `build`, `out`, `coverage`, `target`, dot-named caches, `browser-cdp` and `screenshots` are wiped when that happens, so the defaults keep code and data in `/workspace/tools/...` and `/workspace/memory-bank`, which are not. After a replacement the processes are gone but the index and config survive: the next `gmb` call finds the socket dead, runs `service/start.sh`, waits for the service and retries the query. If the data directory is gone too, the server rebuilds the index from scratch. A health check can always call `service/status.sh || service/start.sh`.

## Service commands

All scripts live in `service/` of the install directory and take their paths from the config.

```sh
service/start.sh     # idempotent: installs the client if needed, starts the supervisor if not running, health-checks
service/status.sh    # supervisor + server alive, and a real search through the socket works; exit 0 healthy, 1 not
service/stop.sh      # stops supervisor and server (removes only its own pid/socket files)
```

Runtime files under `<data_dir>/service/`: `mb.sock`, `service.log`, `supervisor.pid`, `server.pid`, `bin/gmb`.

Wire protocol (one request and one reply per connection): request `GMB1 <json object>\n`, for example `GMB1 {"op":"search","query":"jetson thor","limit":5,"json":true}\n`; reply `GMB1 <exit-code> <nbytes>\n` followed by `<nbytes>` bytes of body. Ops: `search`, `ping`, `status`, `reindex`. Unix socket paths are limited to about 100 characters; keep the data directory path short.

## Usage

The database defaults to `<data dir>/mb.sqlite` (see [Configuration](#configuration)). Override with `--db PATH` (placed before the subcommand) or `MEMORY_BANK_DB`.

```sh
# index folders or files; re-running only re-reads files whose mtime/size changed.
# With no paths it indexes the configured / auto-detected folders (what the service does).
grok-bot-memory-bank index
grok-bot-memory-bank index ~/notes ~/projects --exclude 'drafts-old' --max-mb 2

# ranked search
grok-bot-memory-bank search "jetson thor memory"
grok-bot-memory-bank search "gearbox torque" -n 5 --path '*/research/*' --since 2026-11-01
grok-bot-memory-bank search "dmarc policy" --json
grok-bot-memory-bank search '"exact phrase" other' --mode and
grok-bot-memory-bank search 'thor NEAR(memory gb, 5)' --raw      # raw FTS5 syntax

grok-bot-memory-bank stats
```

Search options: `-n/--limit`, `--path GLOB` (or substring), `--since/--until YYYY-MM-DD` (file mtime), `--mode auto|and|or`, `--raw`, `--chunks` (every matching chunk instead of the best chunk per file), `--json`.

Plain queries are split into terms and ANDed; `"double quotes"` make phrases and `host.name.example` style names are matched as phrases of their parts. In the default `auto` mode, if no chunk contains every term the search falls back to matching any term and says so.

### What is indexed

- Indexed: files with a text-like extension (`md txt json csv html xml yaml py sh sql log css js ...`, see `TEXT_EXTENSIONS` in `core.py`) plus extensionless files that pass a NUL-byte sniff.
- Each file is stored with path, mtime, size and SHA-256, and cut into chunks of at most about 1,200 characters / 40 lines, each remembering its start and end line. Over-long single lines (minified HTML/JSON) are split by characters and keep their line number.
- Skipped: binaries (NUL bytes), media and archives (by extension), `node_modules`, `.git`, virtualenvs, caches, directories named `backups`, `*.bak` / `*.bak-*` backups, files larger than the cap (default 2 MB), and anything that looks like a secret: names such as `.env*`, `*credential*`, `*secret*`, `*password*`, `*.pem`, `*.key`, `id_rsa*`, and files that begin with a private-key block. The database file itself is never indexed.
- Incremental: unchanged files (same mtime and size) are skipped without being read; files whose mtime changed but whose hash did not only get their metadata refreshed; vanished files are pruned from the scanned roots (`--no-prune` to keep them).

### Limits

- Keyword search with bm25 ranking, not semantic search: it will not find a synonym you did not write. It ranks by term rarity and density, so an unrelated document that repeats your words can outrank the one that holds the answer (the benchmark shows misses).
- The index lags the disk until the next index pass (the service runs one every 10 minutes by default). Search never writes to the database (it is opened read-only).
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
| grok-bot-memory-bank, in-process | 1.1 ms | 4.4 ms | 16 / 20 | 0.69 |
| grok-bot-memory-bank, one CLI process per query | 34 ms | 48 ms | 16 / 20 | 0.69 |
| `rg -i`, scoped to the same files | 60 ms | 1,006 ms | 14.4 / 20 | 0.45 |
| `rg -i`, plain, as typed today | 4,886 ms | 12,995 ms | 13.4 / 20 | 0.41 |

Index: 11,600 files, 358,906 chunks, 601 MiB database from 389 MiB of text, built in 36.8 s; a no-change re-index takes 0.81 s.

What this does and does not show: the index is much faster than plain `rg` over everything (which walks virtual environments, media and backups), and has sub-millisecond latency when held in a long-lived process. Against a well-scoped `rg` the one-shot CLI advantage is small (the process start-up dominates), and rg is exact while the index can miss on ranking: 4 of the 20 queries did not surface a correct file in the top 5. The real gain here is ranking and far less output to read, not raw speed.

### Service client latency

Measured on the same box and the same 20 queries (`bench/queries.json`, `limit` 10, `--json`), modes interleaved per query, 15 timed runs each after warm-ups; "median" is the median over the 20 per-query medians.

| lookup from the shell / process | median latency |
|---|---:|
| `gmb` (C client) to the always-on service | about 2.7 ms |
| in-process `core.search` | about 1.5 ms |
| one-shot CLI `python3 -m grobie_memory_bank search --json` | 30 to 42 ms |

The `gmb` round trip adds about 1 ms over the in-process search (start of the small client plus the socket), roughly 11 to 15 times faster than the one-shot CLI. The pure-Python client costs about 20 ms per call (interpreter start-up), still faster than a full CLI process.

## Development

```sh
python3 -m unittest discover -s tests   # includes a real install into a temporary home and data dir
```

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
