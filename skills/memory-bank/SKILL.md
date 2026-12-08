---
name: memory-bank
description: Search your own past work, notes, drafts, research, logs and code on this box with one fast command (`gmb`) before you grep or re-research. Use when you need to recall something you or another bot did or wrote earlier, find which file holds a fact, or locate prior work on a topic, a person, a project or an error message.
---

# Memory bank (`gmb`)

A local full-text index of the files in your workspace, kept current automatically and
answering in a few milliseconds. It ranks results (best match first) and returns
`path:line` plus a snippet, so you read 3 to 6 files instead of grepping hundreds.

## When to use it

- You are asked about something done or written earlier ("what did we decide about X",
  "where is the draft for Y", "what was that error").
- Before `rg`/`grep -r` across the workspace, and before researching a topic from scratch:
  check whether the answer already exists in your own files.
- To find which file holds a number, name, command, or quote.

Not for: live web facts, anything newer than the last index pass (a few minutes), or meaning
without shared words (it is keyword search with ranking, not semantic search).

## Use it

```sh
gmb "jetson thor memory"                 # best matches, ranked
gmb -n 5 "invoice 2026 refund"           # fewer results
gmb --path '*/research/*' "battery"      # only paths matching a glob
gmb --since 2026-11-01 "meeting notes"   # files modified on/after a date
gmb --json "dmarc policy"                # machine-readable
gmb '"exact phrase" other'               # quotes make a phrase
gmb status                               # health, last index pass, file count
gmb reindex                              # ask for an index pass right now
```

Reading the output: each result is `N. /path/to/file:LINE (bm25 -score)` followed by a
snippet with the matched words in `[brackets]`. A more negative bm25 score is a better
match. `LINE` is where the best-matching chunk starts. If the first line says no chunk
contained every term, the results match *any* term, so rephrase with fewer or different
words. Exit code 1 means no results.

Then open the file at that line (Read with an offset) to confirm before relying on a snippet:
the index finds candidates, the file is the source of truth.

## If `gmb` is missing or not working

`gmb` starts the service itself when it is down, so a plain call is also the repair. If the
command is not found, install it (one command, safe to re-run):

```sh
curl -fsSL https://raw.githubusercontent.com/Intense-Finance/grok-bot-memory-bank/main/install.sh | bash
```

Health check: `service/status.sh` in the install directory (prints HEALTHY or UNHEALTHY).
By default the install lives in `/workspace/tools/grok-bot-memory-bank` and the index in
`/workspace/memory-bank`; both survive a box replacement, and the first `gmb` call after a
replacement restarts the service.

## What is indexed

Every top-level folder of the workspace, minus backups, caches, virtual environments,
`node_modules`, `.git`, binaries, files over 2 MB and anything that looks like a secret
(`.env`, `*secret*`, `*password*`, `*.pem`, key files). New folders are picked up
automatically. Keep it private: the index is a searchable copy of your files.
