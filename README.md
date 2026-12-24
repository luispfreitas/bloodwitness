# bloodwitness

**A runnable repro for SQLite concurrency bugs in 5 seconds — no cluster.**

`bloodwitness check scenario.toml` takes a SQLite schema, seed rows, two transaction templates, and SQL invariants. It runs real `bsqlite` connections in-process over an in-memory WAL database, explores statement-level interleavings, checks the invariants at quiescence, separates concurrency bugs from scenario/data bugs with a serial oracle, shrinks the first failing schedule, and emits a standalone Python `repro.py` that uses stock `sqlite3`. A finding is reported only after `repro.py` actually fails on stock SQLite. It is for SQLite and local-first developers, CI pipelines, and coding agents who want a deterministic local check for check-then-act races, transaction-boundary mistakes, and broken data invariants without standing up a cluster.

> **Status: v0.1 pre-alpha.** Built on the pre-alpha Blood toolchain (pinned to **0.0.19** in `package.blood`); syntax, behavior, and output may change without notice. This is a developer tool, **not a production or security boundary**. Results are **bounded schedule exploration**, not a guarantee that a scenario is bug-free.

## 90-second demo

The transcript below was captured from the release binary on the build host (Linux x86_64, Python 3.14.10 with stock SQLite 3.54.1). Timings vary between runs; the [measured numbers](#measured-numbers) table reports medians over three runs.

**1. Build**

```console
$ blood build --release
ok: built bloodwitness.main -> bloodwitness
$ ./bloodwitness --version
bloodwitness 0.1.0
```

**2. Check the buggy scenario.** Two autocommit bookers each check availability and insert; 2 steps per instance, 4 actions total, `C(4,2) = 6` interleavings.

```console
$ ./bloodwitness check examples/booking.toml
bloodwitness 0.1.0 | engine: bsqlite two-connection statement-level explorer
scenario: booking (examples/booking.toml)
description: Double-booking: two check-then-act bookers both reserve room 1 on day 5.
model: 2 connections, journal_mode=wal, busy_timeout=0ms, foreign_keys=off, lock_wait_policy=folded_to_post_commit_order, on_stale_snapshot=report
shape: 1 template(s) x 2 instance(s), 4 total step(s), 1 invariant(s), max_depth 16
serial oracle: 2 single-instance check(s), 2 serial order(s) tested, 0 failure(s)
bounded schedule exploration: explored 6 of 6 interleavings (depth 4, max_schedules 1000)
coverage: COMPLETE within this two-instance model - all 6 interleavings evaluated (exhaustive within this model only, not a general proof).
activity: ran to completion=6, lock-waits folded=0, stale snapshots=0, tx failures=0, failing schedules=4
shrink: 4 -> 4 action(s), replays=4; minimal plan: 4 step(s)
FINDING (verified on stock SQLite):
  invariant: no_double_booking
  description: A room can have at most one booking per day.
  violated:
    - no_double_booking: got=1 expected=0
      A room can have at most one booking per day.
  minimal plan (4 step(s)):
    1. [T1] check (conn 0, step 0, status=ok, value=0)
       SQL: SELECT count(*) FROM bookings WHERE room = 1 AND day = 5
    2. [T2] check (conn 1, step 0, status=ok, value=0)
       SQL: SELECT count(*) FROM bookings WHERE room = 1 AND day = 5
    3. [T1] insert (conn 0, step 1, status=ok, value=changes=1)
       SQL: INSERT INTO bookings(room, day, who) VALUES (1, 5, ?)
    4. [T2] insert (conn 1, step 1, status=ok, value=changes=1)
       SQL: INSERT INTO bookings(room, day, who) VALUES (1, 5, ?)
stock verification: VERIFIED with stock SQLite 3.54.1 (marker: BLOODWITNESS_REPRO: invariant no_double_booking violated sqlite=3.54.1 got=1 expected=0)
repro: repro.py
replay token: bw1:4:0.0,1.0,0.1,1.1
replay command: bloodwitness replay examples/booking.toml bw1:4:0.0,1.0,0.1,1.1
run repro: python3 repro.py
timing: 2.889 ms, 2076 schedules/sec
result: FINDING - verified on stock SQLite; repro written to repro.py (exit 1)
$ echo $?
1
```

The serial-oracle line means both single-instance runs (2/2) and both serial orders (2/2) pass with 0 failures; the 6 explored interleavings contain 4 failing schedules; the shrinker tries 4 removals and keeps all 4 actions. Only after `repro.py` exits 1 on stock Python `sqlite3` is the finding reported.

**3. Run the standalone reproducer on stock Python `sqlite3`.**

```console
$ python3 repro.py
BLOODWITNESS_REPRO: invariant no_double_booking violated sqlite=3.54.1 got=1 expected=0
$ echo $?
1
```

**4. Check the fixed scenario.** The same check-and-insert is wrapped in `BEGIN IMMEDIATE ... COMMIT`; the second writer's lock acquisition is folded into the post-commit order, where it reads `existing = 1` and skips its insert.

```console
$ ./bloodwitness check examples/booking_fixed.toml
bloodwitness 0.1.0 | engine: bsqlite two-connection statement-level explorer
scenario: booking_fixed (examples/booking_fixed.toml)
description: Double-booking fixed: BEGIN IMMEDIATE serializes the check-then-act transaction.
model: 2 connections, journal_mode=wal, busy_timeout=0ms, foreign_keys=off, lock_wait_policy=folded_to_post_commit_order, on_stale_snapshot=report
shape: 1 template(s) x 2 instance(s), 8 total step(s), 1 invariant(s), max_depth 16
serial oracle: 2 single-instance check(s), 2 serial order(s) tested, 0 failure(s)
bounded schedule exploration: explored 70 of 70 interleavings (depth 8, max_schedules 1000)
coverage: COMPLETE within this two-instance model - all 70 interleavings evaluated (exhaustive within this model only, not a general proof).
activity: ran to completion=2, lock-waits folded=68, stale snapshots=0, tx failures=0, failing schedules=0
shrink: not run (no failing schedule)
stock verification: not run (no candidate finding)
timing: 7.278 ms, 9617 schedules/sec
result: CLEAN - no invariant violation in all 70 interleavings (complete within this model) (exit 0)
$ echo $?
0
```

Of the 70 explored candidates, 68 are folded lock-waits and **2 run to completion**. Invariants are checked only on schedules that complete; both satisfy the invariant, so there is no failing schedule.

**5. Machine-readable output.** `--json` prints exactly one JSON object on stdout (the check still exits 1 on a finding; use `set -o pipefail` in CI when piping).

```console
$ ./bloodwitness check examples/booking.toml --json | python3 -c 'import json, sys; d = json.load(sys.stdin); print(d["status"], d["exploration"]["schedules_explored"], d["finding"]["invariant_id"], d["replay_token"])'
finding 6 no_double_booking bw1:4:0.0,1.0,0.1,1.1
```

**6. Replay the token.** `replay` reruns the exact plan, stock-verifies it, rewrites `repro.py`, and exits 1 only if the violation reproduces on stock SQLite.

```console
$ ./bloodwitness replay examples/booking.toml bw1:4:0.0,1.0,0.1,1.1
bloodwitness 0.1.0 | engine: bsqlite two-connection statement-level explorer
scenario: booking (examples/booking.toml)
replay token: bw1:4:0.0,1.0,0.1,1.1
plan: 4 action(s)
  1. [T1] check (conn 0, step 0, status=ok, value=0)
     SQL: SELECT count(*) FROM bookings WHERE room = 1 AND day = 5
  2. [T2] check (conn 1, step 0, status=ok, value=0)
     SQL: SELECT count(*) FROM bookings WHERE room = 1 AND day = 5
  3. [T1] insert (conn 0, step 1, status=ok, value=changes=1)
     SQL: INSERT INTO bookings(room, day, who) VALUES (1, 5, ?)
  4. [T2] insert (conn 1, step 1, status=ok, value=changes=1)
     SQL: INSERT INTO bookings(room, day, who) VALUES (1, 5, ?)
evaluation: outcome=completed, violations=1
  violated invariant no_double_booking: got=1 expected=0
stock verification: VERIFIED with stock SQLite 3.54.1 (marker: BLOODWITNESS_REPRO: invariant no_double_booking violated sqlite=3.54.1 got=1 expected=0)
repro: repro.py
run repro: python3 repro.py
result: REPRODUCED - token plan violated an invariant and reproduced on stock SQLite; repro written to repro.py (exit 1)
$ echo $?
1
```

**7. Start your own scenario.** `init` writes a scenario around your schema file, and fills in the steps if you also have a trace of the SQL. The rest is marked `TODO`. Until you replace it, `check` warns that its result means nothing.

```console
$ cat schema.sql
CREATE TABLE accounts (id INTEGER PRIMARY KEY, balance INTEGER NOT NULL);
$ cat trace.txt
T1: SELECT balance FROM accounts WHERE id = ?
T1: UPDATE accounts SET balance = ? WHERE id = ?
$ ./bloodwitness init trace.txt --schema schema.sql -o scenario.toml
$ grep -A 5 'templates' scenario.toml
[[templates]]
name = "tx"
steps = [
  { id = "s0", sql = "SELECT balance FROM accounts WHERE id = ?", params = ["TODO"] },
  { id = "s1", sql = "UPDATE accounts SET balance = ? WHERE id = ?", params = ["TODO", "TODO"] },
]
$ ./bloodwitness check scenario.toml | tail -n 1
bloodwitness: warning: this scenario still has the invariant "placeholder" and 3 "TODO" step param(s) from init; the result says nothing about your application until they are replaced
result: CLEAN - no invariant violation in all 6 interleavings (complete within this model) (exit 0)
```

## Build and install

### Download (Linux x86-64)

```sh
base=https://github.com/luispfreitas/bloodwitness/releases/download/v0.1.0
curl -fsSLO "$base/bloodwitness-v0.1.0-linux-x86_64.tar.gz"
curl -fsSLO "$base/SHA256SUMS.txt"
sha256sum -c SHA256SUMS.txt
tar -xzf bloodwitness-v0.1.0-linux-x86_64.tar.gz
./bloodwitness-v0.1.0-linux-x86_64/bloodwitness --version
```

It needs glibc 2.38 or newer (Ubuntu 24.04 works, 22.04 does not), a CPU with AVX2 and BMI2 (x86-64-v3), and `python3` for stock verification. The archive also holds `SKILL.md`; the example scenarios are only in this repository. All versions are on the [releases page](https://github.com/luispfreitas/bloodwitness/releases).

### Build from source

Requires **Blood 0.0.19** (pre-alpha, pinned by `toolchain: "0.0.19"` in `package.blood`) and **Clang 16+** for native builds (`$BLOOD_CC` overrides the compiler). Blood provides prebuilt toolchains for macOS 15+ arm64 and Linux x86-64-v3, and Linux arm64 where an archive exists (programs built there need Armv8.2 with dot product unless `BLOOD_CPU=generic`). Windows support in Blood 0.x is experimental and is not covered by these build instructions. See Blood's install docs for current platform floors.

Install Blood 0.0.19 (download and inspect the installer before running it):

```sh
curl -fsSLO https://raw.githubusercontent.com/anomalyco/blood/HEAD/tools/install/install.sh
sh install.sh --version 0.0.19
export PATH="$HOME/.blood/bin:$PATH"
blood --version    # expect blood 0.0.19
```

Then build from the repository root:

```sh
blood pkg fetch          # once per clone; the other commands refuse to run without it
blood build --release
./bloodwitness --version

# To work on bloodwitness itself:
blood check
blood lint
blood test
```

`blood build --release` writes `./bloodwitness` in the repository root (ignored by git; pass `-o PATH` to put it elsewhere). `blood pkg fetch` downloads the packages pinned in `package.lock` (`toml`, `bsqlite`) into the local `.blood/` store, which is gitignored and can be large. On Linux, the binary runs only where glibc is recent enough: one built on Ubuntu 24.04 needs glibc 2.38 and does not start on Ubuntu 22.04. The built `bloodwitness` binary makes **no network calls** (its only subprocess is the local Python interpreter used for stock verification). Pushing a `v*` tag builds and publishes a release with [`.github/workflows/release.yml`](.github/workflows/release.yml); `v0.*` versions are marked as pre-releases.

## Quickstart

```sh
# Run the bundled buggy scenario; it writes repro.py only after stock verification
./bloodwitness check examples/booking.toml      # exit 1: verified finding
# (or run the whole scripted demo: bash scripts/demo.sh)
python3 repro.py                                 # exit 1: repro fails on stock SQLite
./bloodwitness check examples/booking_fixed.toml # exit 0: clean

# Bring your own SQL
sqlite3 app.db '.schema --nosys' > schema.sql    # or use the schema file you already have
./bloodwitness init --schema schema.sql -o scenario.toml
# replace each TODO (seed rows, the app's statements) and the placeholder invariant, then:
./bloodwitness check scenario.toml
```

To write a scenario by hand, see [Scenario format](#scenario-format) below and the full contract in [docs/DESIGN.md](docs/DESIGN.md).

### With a coding agent

[`skills/bloodwitness/SKILL.md`](skills/bloodwitness/SKILL.md) teaches an agent to read your transaction code, write the scenario, and report the result with its limits. It is one self-contained file. For Claude Code, from your project:

```sh
mkdir -p .claude/skills/bloodwitness
cp /path/to/bloodwitness/skills/bloodwitness/SKILL.md .claude/skills/bloodwitness/
install -m 755 /path/to/bloodwitness/bloodwitness ~/.local/bin/    # any directory on PATH
```

Then ask, for example: "Use the bloodwitness skill to check whether `redeem()` has a concurrency bug."

### In GitHub Actions

[`action.yml`](action.yml) builds bloodwitness from source and checks your scenarios. The job fails on a verified finding and on a scenario that cannot be checked.

```yaml
jobs:
  sqlite-races:
    runs-on: ubuntu-24.04      # needs Clang 16+, so not ubuntu-22.04
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - uses: luispfreitas/bloodwitness@main      # better: a full commit SHA
        with:
          scenarios: |
            bloodwitness/*.toml
      - if: failure()
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: bloodwitness-repros
          path: ${{ runner.temp }}/bloodwitness-repros
```

Transactions that abort on a stale snapshot do not fail the job unless the scenario sets `on_stale_snapshot = "fail"`. It has been run locally with `act` and on GitHub's runners, but not yet from another repository; see [docs/VERIFICATION.md](docs/VERIFICATION.md) §10.

## CLI reference

Contract from [docs/DESIGN.md](docs/DESIGN.md) §5:

```text
bloodwitness check <scenario.toml> [--json] [--max-schedules N] [--repro PATH] [--python EXE]
bloodwitness replay <scenario.toml> <token> [--json] [--repro PATH] [--python EXE]
bloodwitness init [<trace.txt|trace.json>] [--schema PATH] [--data PATH] [-o PATH] [--name NAME]
bloodwitness --help | -h | --version | -V
```

There are no interactive prompts. Flags parse anywhere after the subcommand; `--` ends flag parsing. Unknown flags, unknown commands, and missing arguments print a diagnostic to stderr and exit 2.

| Flag / command | Meaning |
|---|---|
| `check <scenario.toml>` | Parse the scenario, run the serial oracle, explore bounded interleavings, shrink the first failing schedule, stock-verify it, and report. |
| `replay <scenario.toml> <token>` | Re-evaluate the exact plan encoded by a `bw1:` token (no oracle, explorer, or shrink), stock-verify it, and write the repro when reproduced. |
| `init [<trace>]` | Write a scenario TOML skeleton from a schema file, a text or JSON SQL trace, or both (stdout, or `-o PATH`). |
| `--json` | Print exactly one valid JSON object on stdout and nothing else; diagnostics go to stderr. |
| `--max-schedules N` | Positive integer override for `limits.max_schedules` for this run (capped at 100000). |
| `--repro PATH` | Where to write the verified Python reproducer. Default: `repro.py` in the current working directory. Never written for an unverified candidate. |
| `--python EXE` | Python interpreter used for stock verification. Default: `BLOODWITNESS_PYTHON` if set, else `python3`. |
| `--schema PATH` | SQL file that `init` embeds as the scenario's `schema`. With it, the trace is optional. |
| `--data PATH` | SQL file that `init` embeds as the seed `data`. Cannot be used alone; requires a trace or `--schema`. |
| `-o, --output PATH` | `init` output path (parent directories are created); stdout when omitted. |
| `--name NAME` | `init` scenario name override; default is derived from the trace filename stem, or the schema's without a trace (lowercase alnum/underscore, fallback `trace`). |
| `-h`, `--help`, `-V`, `--version` | Help / version. |

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Clean: no invariant violation in the explored schedules. Also returned when the exploration hit a cap (`--max-schedules` / `limits.max_schedules`); text and JSON clearly say **BOUNDED** in that case. Also status `stale_aborts`: no violation, but SQLite aborted transactions in some schedules (see [Stale snapshots](#stale-snapshots)). Also used by `init`, `--help`, and `--version` on success. |
| `1` | Verified finding (`check`) or reproduced token (`replay`): a failing schedule was found **and** `repro.py` failed on stock SQLite through Python. |
| `2` | Usage error; scenario parse/validation/IO/runtime error; unsupported SQL; serial-oracle failure (a scenario/invariant bug, not a concurrency finding); a candidate that did **not** reproduce on stock SQLite (`unverified`); a replay token that is invalid or no longer reproduces; missing Python interpreter. |

For `--json`, an error uses `{"tool":"bloodwitness","version":"0.1.0","status":"error","error":{"kind":"...","message":"..."}}`. Check status values are `finding`, `clean`, `bounded_clean`, `stale_aborts`, `serial_bug`, `unverified`, and `error`; replay status values are `reproduced`, `unverified`, and `not_reproduced` (with `reproduced: true/false`). When a check exits 2 with status `unverified`, `finding`, `repro`, and `replay_token` are `null` — the rejected candidate is never reported as a finding in JSON (text output may describe it as an unverified candidate diagnostic). See [docs/DESIGN.md](docs/DESIGN.md) §5 for the full JSON schema (`scenario`, `model`, `exploration`, `finding`, `repro`, `replay_token`, `timing`).

## Scenario format

A scenario is a TOML file validated by `scenario.parse`. The authoritative rules, validation messages, and limits are in [docs/DESIGN.md](docs/DESIGN.md) §1. Summary:

| Key | Type | Meaning |
|---|---|---|
| `version` | int | required; must be `1` |
| `name` | str | required; non-empty scenario id |
| `description` | str | optional |
| `schema` | str | SQLite DDL executed once on a fresh WAL database (may be empty only if no table is referenced) |
| `data` | str | optional seed `INSERT`s executed after `schema` |
| `[[templates]]` | array | named transaction templates: `name` and `steps` |
| `[[instances]]` | array | exactly **2** concrete connections: `name`, `template`, optional `params` |
| `[[invariants]]` | array | at least one check: `id`, optional `description`, `sql`, plus scalar `expected` or `kind = "empty"` |
| `[connection]` | table | optional; `foreign_keys` (default `false`) and `on_stale_snapshot` (`"report"` default, `"retry"`, `"fail"`) for both connections |
| `[limits]` | table | `max_schedules` (default 1000, must be > 0, capped at 100000), `max_depth` (default 16, 2..=24) |

- A template has 1..=16 steps; the total step count across both instances must be ≤ `max_depth`.
- Step keys: `id` (optional, default `"s<n>"`), `sql` (required; exactly one SQLite statement, trailing `;` allowed, internal `;` outside string literals rejected), optional `params`, `when`, and `save`.
- `save = "<name>"` is valid on row-returning steps (`SELECT`, `WITH`, `VALUES`, or `INSERT`/`UPDATE`/`DELETE`/`REPLACE` with a top-level `RETURNING` clause). It saves the **first cell of the first row**: an integer, text, or NULL. No row saves NULL. A REAL or BLOB cell is a runtime scenario error. Variables are per-instance and reset for each evaluation.
- `when = { var = "<name>", op = "<op>", value = <int or str> }` runs the step only if the guard is true. `op` is `eq` (default), `ne`, `lt`, `le`, `gt`, `ge`, or `is_null` / `not_null`, which take no `value`. The ordering operators need an integer. As in SQL, comparing NULL is never true. An undefined variable makes the guard false, which keeps shrinking from removing the read that feeds a skip.
- `params = [...]` on a step says where each `?` gets its value: a literal int or str, `{ param = 0 }` (an instance param by 0-based index), or `{ var = "<name>" }` (a value saved by an earlier step). This is how to model read → compute in the app → write back; see [`examples/lost_update.toml`](examples/lost_update.toml). A step that needs a variable nobody saved is skipped.
- Placeholders are positional `?` only; `?1` and `:name` are rejected. A step without its own `params` binds the instance's first `k` params in order; fewer params than placeholders is a validation error. Values are int or str (TOML has no null literal).
- Invariants: `sql` must be a single `SELECT`, `WITH`, or `VALUES` query. Scalar form requires `expected` (int or str; TOML has no null literal, and floats/bools are rejected) and compares the first cell of the first row; `kind = "empty"` requires zero rows and forbids `expected`. All invariants are evaluated at quiescence after both connections are out of transactions; all failed invariants are reported.
- Unknown keys are rejected at every level to catch typos. Unsupported SQL is diagnosed by the engine at setup or execution time, never skipped silently.

- `foreign_keys = true` turns enforcement on for both connections and in `repro.py`. SQLite and Python's `sqlite3` default to off, so set it if your app does. `PRAGMA foreign_keys` inside `schema` affects only the setup connection, so a scenario that relies on it without this setting is rejected.

### Stale snapshots

A transaction that starts with plain `BEGIN`, reads, and then writes fails with `SQLITE_BUSY_SNAPSHOT` ("database is locked") if another connection committed in between. `busy_timeout` does not help. The data is not corrupted, but the operation is lost unless the app retries it. `on_stale_snapshot` says how to treat this:

| Value | Meaning | Result |
|---|---|---|
| `"report"` (default) | You want to know. | Status `stale_aborts`, exit 0, with the count and the fix |
| `"retry"` | The app rolls back and restarts the transaction. | Counted only; `clean` if nothing else is wrong |
| `"fail"` | An abort is a bug here, for example in CI. | Verified finding `sqlite_busy_snapshot`, exit 1, with a `repro.py` |

The usual fix is `BEGIN IMMEDIATE`.

### Minimal skeleton

```toml
version = 1
name = "my_scenario"
description = "..."

schema = """
CREATE TABLE items (id INTEGER PRIMARY KEY, qty INTEGER NOT NULL);
"""
data = """
INSERT INTO items(id, qty) VALUES (1, 1);
"""

[[templates]]
name = "buy"
steps = [
  { id = "check", sql = "SELECT qty FROM items WHERE id = 1", save = "q" },
  { id = "update", sql = "UPDATE items SET qty = qty - 1 WHERE id = 1", when = { var = "q", op = "gt", value = 0 } },
]

[[instances]]
name = "T1"
template = "buy"

[[instances]]
name = "T2"
template = "buy"

[[invariants]]
id = "non_negative"
sql = "SELECT id FROM items WHERE qty < 0"
kind = "empty"   # violation when the query returns rows
```

## Examples

| File | What it models | Expected behavior |
|---|---|---|
| [`examples/booking.toml`](examples/booking.toml) | Autocommit check-then-insert double booking (2 steps per instance, depth 4) | Finding `no_double_booking`; 6 of 6 interleavings explored (4 failing); token `bw1:4:0.0,1.0,0.1,1.1` |
| [`examples/booking_fixed.toml`](examples/booking_fixed.toml) | Same booking wrapped in `BEGIN IMMEDIATE ... COMMIT` (4 steps per instance, depth 8) | Clean; 70 interleavings explored, 68 lock-waits folded, 2 completed |
| `examples/oversell.toml` | Inventory oversell: two buyers read `stock.qty = 1` and both insert an order and decrement (3 steps per instance, depth 6) | Finding `stock_non_negative`; 20 of 20 interleavings explored (18 failing) |
| `examples/oversell_fixed.toml` | Same purchase wrapped in `BEGIN IMMEDIATE ... COMMIT` (5 steps per instance, depth 10) | Clean; 252 interleavings explored, 250 lock-waits folded, 2 completed |
| `examples/ledger.toml` | Ledger withdrawal race: two 80 withdrawals against balance 100 (3 steps per instance, depth 6) | Finding `no_negative_balance`; 20 of 20 interleavings explored (12 failing) |
| `examples/ledger_fixed.toml` | Same withdrawal wrapped in `BEGIN IMMEDIATE ... COMMIT` (5 steps per instance, depth 10) | Clean; 252 interleavings explored, 250 lock-waits folded, 2 completed |
| `examples/job_queue.toml` | Job queue double claim: two workers observe zero claims and both claim job 1 (3 steps per instance, depth 6) | Finding `no_duplicate_claim`; 20 of 20 interleavings explored (12 failing) |
| `examples/job_queue_fixed.toml` | Same claim wrapped in `BEGIN IMMEDIATE ... COMMIT` (5 steps per instance, depth 10) | Clean; 252 interleavings explored, 250 lock-waits folded, 2 completed |
| `examples/lost_update.toml` | Lost update: two deposits read the balance, add in the app, and write it back (3 steps per instance, depth 6) | Finding `balance_matches_deposits`; 20 of 20 interleavings explored (12 failing); token `bw1:6:0.0,1.0,0.1,0.2,1.1,1.2` |
| `examples/lost_update_fixed.toml` | Same deposit wrapped in `BEGIN IMMEDIATE ... COMMIT` (5 steps per instance, depth 10) | Clean; 252 interleavings explored, 250 lock-waits folded, 2 completed |
| `examples/stale_snapshot.toml` | Explicit `DEFERRED` transactions read and then write; the stale writer is aborted instead of corrupting the balance (4 steps per instance, depth 8) | Status `stale_aborts`, exit 0; 70 interleavings explored: 10 completed, 0 lock-waits folded, 60 stale-snapshot aborts |

Sample traces for `init` live at `scripts/fixtures/trace.txt` and `scripts/fixtures/trace.json`. `scripts/demo.sh` runs the demo (check → repro fails → fixed check clean), and `scripts/measure.sh` collects the measured numbers below. `scripts/demo_session.sh` stages the 90-second demo as a typed terminal session; record it with `asciinema rec --cols 128 --rows 40 -c scripts/demo_session.sh <out.cast>`.

## `init`: schema files, trace formats, and invariant templates

`bloodwitness init [<trace>] [--schema PATH] [--data PATH] [-o|--output PATH] [--name NAME]` writes a scenario TOML template. Give it a schema file, a captured SQL trace, or both; `--data` cannot be used alone (it requires a trace or `--schema`). The output always parses; input that cannot become a scenario is an error.

**Schema and data files** are embedded as they are. `init` tries to load them, and warns on stderr with the failing statement if the pinned bsqlite cannot (most often a `DEFAULT (expression)`; see the [limitations](#limitations-honest)). The file is still written, so you can edit that statement in it. `sqlite3 app.db '.schema --nosys'` dumps the schema of an existing database. If a file sets `PRAGMA foreign_keys`, `[connection] foreign_keys` gets the same value. Without `--schema` or `--data`, that part is a `-- TODO` placeholder.

**Text trace** (one statement per line; optional `T1:` / `T2:` labels; a line with no label belongs to `T1`):

```text
T1: BEGIN IMMEDIATE
T1: SELECT balance FROM accounts WHERE id = 1
T1: UPDATE accounts SET balance = balance - 80 WHERE id = 1
T1: COMMIT
T2: BEGIN IMMEDIATE
T2: SELECT balance FROM accounts WHERE id = 1
T2: UPDATE accounts SET balance = balance - 80 WHERE id = 1
T2: COMMIT
```

Lines whose trimmed text starts with `--` or `#` are comments; blank lines are ignored.

**JSON trace** (detected by the first non-space character being `[` or `{`): either an array of objects `[{"tx":"T1","sql":"..."}, ...]` (keys `conn` or `t` and `stmt`/`statement` are also accepted) or `{"statements":[...]}`. Empty traces and malformed JSON/entries are errors.

**Inference:** statements are grouped by label in first-seen order. With one label (or none), `init` emits one template named `tx` used by both instances. With exactly two labels carrying identical ordered SQL, it merges them into one template `tx` with two instances. With two or more labels otherwise, it emits one template per label (sanitized name such as `t1`, `t2`) and one matching instance each. A scenario has exactly two instances, so those of a third and later label are commented out. Steps keep statement order, strip surrounding whitespace, get ids `s0`, `s1`, ..., and have no guards or saves. A `?` gets the param `"TODO"`. Without a trace there is one placeholder step. `[limits]` is written explicitly. The generated file always contains an active placeholder invariant (`id = "placeholder"`, `sql = "SELECT 0"`, `expected = 0`) plus commented examples (duplicate check, value non-negative, balance preserved, stored total matches its rows). While the placeholder or a `"TODO"` param is left, `check` warns on stderr that its result says nothing about your application.

**Invariant templates:** ready-made `[[invariants]]` snippets live in `templates/invariants/`: `no_overlap.toml` (group duplicate / overlap checks), `non_negative.toml` (balances and stock), `row_count_preserved.toml`, `unique_claim.toml` (single owner per job), `total_matches_rows.toml` (a counter or balance equals its rows; this is what a lost update breaks), and `limit_respected.toml` (never more rows than a limit). Copy a snippet into your scenario and adapt table and column names.

## How it works

Pipeline: parse & validate scenario → build one seeded WAL template DB in memory → serial oracle → enumerate bounded interleavings → shrink first failing schedule → emit standalone Python reproducer → verify it on stock SQLite via Python → report text/JSON, write `repro.py` only if verified, print replay token.

**bsqlite in-process, two connections, MemFs.** `bsqlite` is a pure-Blood SQLite engine linked into the binary. `engine.create_template` writes `/bw-template.db` in an in-memory filesystem (`std.sys.MemFs`) with `PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;`, then the scenario's `schema` and `data`. Because bsqlite's `Database.close` does not checkpoint the WAL, the template builder runs `PRAGMA wal_checkpoint(TRUNCATE)` before closing, so the copied main-file bytes are self-contained. Every schedule evaluates against a fresh copy at `/bw-run-<run_id>.db` with two fresh writer connections (`busy_timeout=0`, the scenario's `foreign_keys` setting, scratch `/`). In the CLI, all database scratch files stay in MemFs; host disk is used only for the scenario file, the `.blood/verify.py` probe, and the verified repro output. Both connections are closed on every path.

**Statement-level interleavings.** Each instance executes its template's steps in order. With `n0` and `n1` steps (depth `d = n0 + n1`), the explorer enumerates the canonical merges of the two sequences, `C(n0+n1, n0)` candidates, in deterministic order, stopping after `max_schedules`. Each step is classified by its leading keyword (after whitespace/comments, case-insensitive): `SELECT`/`WITH`/`VALUES` are row-returning; everything else is not (`INSERT ... RETURNING` is executed without capture, and `PRAGMA` is executed through `exec` with result rows discarded because the locked bsqlite 0.0.19 package rejects `PRAGMA` through its query API). Transaction state, read/write state, and the current lock holder are tracked per connection. A step whose guard is false is recorded as `skipped` and its SQL does not run.

**Folded lock-waits vs. stale snapshots.** This is the engine's concurrency model:

- **Lock acquisition `.Busy` is folded into post-commit ordering.** If bsqlite returns `.Busy` because the other connection currently holds the writer lock (for example a contended `BEGIN IMMEDIATE` or an autocommit write while another writer is open), the engine does not wait or retry; it returns `LockWait` for that candidate, and the explorer folds that candidate into the equivalent post-commit order, which is enumerated separately. This models an application that waits until the lock is released, which a busy timeout does in most cases ([not all](#limitations-honest)). A bare `busy_timeout=0` application would instead get an immediate `database is locked` error.
- **Stale-snapshot `.Busy` ends the schedule.** If a connection is inside an explicit transaction, has read but not written (`has_read && !has_write`), and a write or `COMMIT` returns `.Busy`, the engine classifies it as `StaleSnapshot` (stock SQLite's `SQLITE_BUSY_SNAPSHOT`), issues a best-effort `ROLLBACK`, and ends that candidate. It is counted in `stale_snapshots`, and `on_stale_snapshot` decides whether that is reported, accepted, or a finding.
- **The snapshot is taken at the first statement after a deferred `BEGIN` that uses the database, as in SQLite.** bsqlite 0.0.19 takes it at `BEGIN`, so the engine holds the `BEGIN` back until then.
- A `.Constraint` failure becomes `TxFailed` with a best-effort rollback. Any other bsqlite error is a fatal diagnostic naming the instance, step id, and `bsqlite.error_text`; unsupported SQL is never skipped silently. If either connection is still in a transaction after all actions, both are rolled back and the candidate is a `TxFailed` (`uncommitted transaction at end of schedule`) — invariants are never evaluated on uncommitted state.

Only a `Completed` candidate (both connections out of transactions) has its invariants evaluated, using a fresh read connection at quiescence.

**Serial oracle.** Before exploration, `run_check` evaluates each instance alone (`single:<name>`) and both serial instance orders (`serial:<name0>-><name1>`, `serial:<name1>-><name0>`) on fresh databases. `single_instance_tested = 2`, `serial_orders_tested = 2`. If any serial run fails or violates an invariant, that is a scenario/invariant bug (`status: "serial_bug"`, exit 2), not a concurrency finding: the report populates `serial_failures`, emits no finding, and explores zero schedules.

**Bounded exploration (N of M interleavings, depth d).** The report states how many of the `M = C(n0+n1, n0)` interleavings were explored and the depth. If the `max_schedules` cap stops enumeration with candidates remaining, `bounded` is `true`; a clean result is then `bounded_clean`, exit 0, clearly marked **BOUNDED** in text and JSON. `max_schedules` defaults to 1000 (override with `--max-schedules N` or `limits.max_schedules`, capped at 100000).

**Greedy shrink.** If a failing schedule exists, the explorer takes the first failing plan and greedily tries removing one action at a time, replaying each candidate on a fresh database. It accepts a removal only when the replay is `Completed`, its **first** violated invariant id equals the current best plan's first violated id, and the remaining steps still hold every invariant when run serially, so the result is always a race and never just half a transaction. Every attempt counts in `shrink_replays`. An open transaction at the end of a schedule is a `TxFailed`, so `COMMIT` cannot be shrunk away; an undefined guard variable makes a guard false, so reads that feed skips cannot be shrunk away. The result is greedy/local, not globally minimal. The minimal schedule is tied to the first failing invariant id, while all failed invariants of the final schedule are recorded and checked by the reproducer.

**Stock verification (hard rule).** The explorer emits a standalone, deterministic Python 3 reproducer (`repro.emit_python`) containing only the shrunk plan's executed actions (guards already resolved; values read by one step and written by another are read again by the script), the schema/data, and all invariants. The CLI writes it to `.blood/verify.py` and runs `python3 -I -B .blood/verify.py` (the `--python` executable, bounded timeout, captured output). A candidate is verified only if the process exits with code **1** and stdout contains `BLOODWITNESS_REPRO: invariant <expected_id> violated`. Only then is the source written to `--repro` (default `repro.py`), and only then does the CLI report a finding or reproduced replay and exit 1 — a finding therefore reproduces on stock SQLite 3.x through the emitted Python reproducer, not only inside bsqlite. If verification fails (exit code 0, a `BLOODWITNESS_REPRO_ERROR:` line with exit 2, or any other result), status is `unverified`, the final repro path is **not** written or overwritten, and the CLI exits 2. Stock verification needs Python 3 installed (or `--python` / `BLOODWITNESS_PYTHON`); no network is used.

**The emitted `repro.py`.** Standard library only (`sqlite3`, `tempfile`, `sys`, ...), shebang `#!/usr/bin/env python3`, no network, shell, or third-party modules. It creates a temp directory and WAL database, executes the schema/data, opens two `sqlite3.connect(..., isolation_level=None, timeout=0.0)` connections with `PRAGMA busy_timeout=0`, executes the shrunk actions in order (consuming rows when present), closes both action connections, then opens a fresh read connection and checks every invariant. On success it prints one line per failed invariant, `BLOODWITNESS_REPRO: invariant <id> violated sqlite=<version> got=<...> expected=<...>`, and exits 1. If no invariant fails it prints `BLOODWITNESS_REPRO: no violation scenario=<name> sqlite=<version>` and exits 0. Any `sqlite3.Error` prints `BLOODWITNESS_REPRO_ERROR: ...` and exits 2.

**Replay token.** `repro.replay_token(plan)` encodes a plan deterministically as `bw1:<count>:<conn>.<step>,<conn>.<step>,...`, for example `bw1:4:0.0,1.0,0.1,1.1` (empty plan: `bw1:0:`). `bloodwitness replay` parses the token strictly, validates connection and step bounds against the scenario, evaluates exactly that plan on a fresh MemFs database (no serial oracle, explorer, or shrink), then stock-verifies and writes the repro. If the token no longer reproduces a violation, replay reports `not_reproduced` and exits 2.

## Limitations (honest)

- **Pre-alpha toolchain and pre-alpha tool.** Blood 0.0.19 is pre-alpha with no back-compat before 1.0 and ownership-checker gaps; the pinned toolchain is the only supported build. Prebuilt Blood toolchains target macOS 15+ arm64, Linux x86-64-v3, and Linux arm64 where an archive exists; Windows is experimental upstream. Native builds need Clang 16+. `.blood/` stores are large. `bloodwitness` itself is v0.1 pre-alpha and is **not** a production system or a security boundary.
- **Bounded exploration is not a proof and may miss bugs.** The explorer checks at most `max_schedules` interleavings (default 1000, max 100000). A clean result means only that no violation was found in the schedules actually explored; when the cap is hit, the report says **BOUNDED**. There is no soundness or completeness guarantee, no claim of "exhaustive correctness", and no "SQLite-faithful" or "Jepsen"-style claim.
- **Static statement-level interleavings within your model.** Steps are atomic at SQL statement boundaries; there are no thread timings, preemptions inside statements, or concurrent effects outside the two modeled templates. If your scenario's templates, guards, parameters, or invariants do not capture the behavior, bloodwitness cannot find the bug. Single-statement bugs and multi-statement logic split across more than two connections are out of scope.
- **Only the SQL you model is visible; application locks can prevent a finding.** bloodwitness does not read or execute the surrounding application code. An in-process mutex, single-writer queue, or other lock outside SQLite can prevent a race that the SQL templates alone allow; verify the application around the SQL before calling a finding a bug. Side effects outside SQLite (files, network, in-memory caches) are likewise outside the model.
- **Single-process WAL, exactly two connections.** It checks schedules over two `bsqlite` connections in one process using an in-memory filesystem; there is no cross-process locking, no multiple threads, and no more or fewer than 2 instances. Emitted reproducers use `busy_timeout=0` and `timeout=0.0`.
- **Lock waits are assumed to succeed.** A step blocked by the other connection's write lock is folded into the order in which that connection commits first. With a busy timeout, SQLite does wait like that for `BEGIN IMMEDIATE`, for a write outside a transaction, and for a transaction whose first statement writes. A transaction that has already read cannot wait on a write lock — SQLite fails its write at once whatever the timeout — so bloodwitness classifies that case as an immediate stale-snapshot abort instead of folding it as a lock wait (including when the lock holder commits no change). An application with `busy_timeout=0` gets `database is locked` on ordinary lock contention too. bloodwitness does not run your retry code: `on_stale_snapshot = "retry"` takes your word that the whole transaction is restarted, including its reads.
- **bsqlite SQL subset.** bsqlite is a pure-Blood SQLite implementation, not the C SQLite library. Unsupported features include `WITH RECURSIVE`, `RIGHT`/`FULL`/`NATURAL` joins, `GLOB`/`REGEXP`/`MATCH`, custom collations, `WITH` in front of `INSERT`/`UPDATE`/`DELETE`, `json_each`/`json_tree`, most virtual tables (external-content FTS5 with the default `unicode61` tokenizer was the only form tried; FTS5 is not exhaustively tested), UTF-16, generated-column edge cases beyond simple `VIRTUAL`/`STORED` selects (simple generated columns do work), and most correlated subqueries beyond plain per-row projections, `EXISTS`/`IN`, and a bare `sum` or `count(*)` (`coalesce(sum(x), 0)` is not supported there; use a `LEFT JOIN` with `GROUP BY`). Schemas are refused when they use `DEFAULT (expression)`, expression indexes, an upsert inside a trigger, `TEMP` tables, or `CREATE TABLE ... AS SELECT`; the notes list what real schemas ran into and the workarounds. Writes refuse non-FTS5 virtual tables, and auto-vacuum; schema format 4 and UTF-8 are required. `PRAGMA` steps run through `exec` and discard rows; `CURRENT_TIMESTAMP` uses bsqlite's fixed clock (`2026-12-15 16:00:00`) rather than stock wall time. Unsupported SQL produces a diagnostic, never a silent skip. A few rare statements still behave differently without an error; they are listed in [docs/BSQLITE-NOTES.md](docs/BSQLITE-NOTES.md) §13, next to the measured probe notes. See also [tests/host/probe_bsqlite_semantics.py](tests/host/probe_bsqlite_semantics.py) for the stock-SQLite side of the probe.
- **No savepoints, and no `PRAGMA` inside a transaction.** Both are rejected with an error, because bsqlite 0.0.19 locks differently from SQLite there. Leaving out a nested `SAVEPOINT`/`RELEASE` pair does not change locking; write an outermost pair as `BEGIN`/`COMMIT`. `ROLLBACK TO` cannot be modeled.
- **Heuristic `.Busy` classification, verified on stock SQLite.** bsqlite has a single `.Busy` error without extended error codes, so classifying a `.Busy` as a lock wait versus a stale snapshot is inferred from statement context and tracked transaction state. `tests/host/test_differential.py` compares the counts with stock SQLite over every interleaving of the examples and of random scenarios. Every finding is also re-verified on stock SQLite through Python before it is reported; unverified candidates exit 2 and are not reported as findings. Stock verification requires a local `python3` (or `--python`); if it is missing, the run errors with exit 2. No network is used.
- **Protective constraints preempt findings.** A schema `CHECK` or `UNIQUE` constraint can reject the racing write before an invariant is violated; the engine records that candidate as a constraint failure (`TxFailed`), not a finding. Both bsqlite and stock SQLite agree on this behavior (for example `CHECK` gives `SQLITE_CONSTRAINT_CHECK`). Bundled buggy examples therefore omit protective constraints; add them when you want to check that the constraint holds under concurrency.
- **Minimal scenario language.** Guards compare one saved value with one constant; `save` stores one cell; the app's own computation can only be expressed in SQL (`SET balance = ? + ?`); TOML-authored parameters and expected values are int or str only (TOML has no null literal; no floats/bools); placeholders are positional `?` only (`?NNN` and named placeholders are rejected); there is no SQL parsing beyond leading-keyword statement classification, top-level `RETURNING` detection, and placeholder counting.
- **Shrinker is greedy and local.** It removes actions from the first failing schedule; it does not minimize SQL text, parameters, or seed data, and it does not search globally for the smallest schedule. Minimality is defined with respect to the first violated invariant id; other violated invariants in the final schedule are still emitted and checked by `repro.py`, and stock verification requires the expected id to appear.
- **Not a general database or distributed-systems tool.** No Postgres/MySQL/other engines, no Adya/Elle-style classification, no distributed systems, no migrations as a headline feature, no SimFs/DST or WAL-engine simulation, no TUI, no sync engine, no security/audit claims, no crypto/TLS, and no production claims.

## Not in v0.1

Explicit non-goals:

- Postgres or MySQL support (and engines other than SQLite via bsqlite/stock `sqlite3`).
- Adya/Elle-style isolation classification.
- Distributed systems, clusters, or multi-host testing.
- Migrations as a headline feature.
- SimFs, deterministic WAL-engine simulation, or DST (a possible v2 direction, not here).
- TUI.
- Sync engine.
- Security or audit claims.
- Crypto, TLS, or JWT (and no network calls or FFI in the tool).
- Production claims or a production/security boundary.
- No "Jepsen" branding and no unqualified "exhaustive" or "SQLite-faithful" claims.

## Measured numbers

Measured on the build host with the release binary from this tree. `bash scripts/measure.sh` runs the same measurements: `--version` startup uses 5 runs per invocation and each `check` (booking and booking_fixed) runs once per invocation; the medians in the table are over three separate invocations of the script (individual runs vary, especially in-process timings on a shared machine). Timings include process startup where marked "wall"; "in-process" is the `timing` block in `--json`.

| Metric | Measured value | How to reproduce |
|---|---|---|
| Platform | Linux x86_64, AMD Ryzen 7 8745HS (16 logical CPUs), Clang 23.1.5 | `uname -sm`; `lscpu`; `clang --version` |
| Blood toolchain | `blood 0.0.19 (#5e13f0cd, store vintage #c0ae8ad1)` | `blood --version` |
| Stock SQLite (Python) | Python 3.14.10, `sqlite3` 3.54.1 | `python3 -c 'import sqlite3, sys; print(sys.version.split()[0], sqlite3.sqlite_version)'` |
| Release binary size | 6,281,248 bytes (5.99 MiB) | `ls -l bloodwitness`; `scripts/measure.sh` |
| Startup (`--version`) | median 0.81 ms wall (three runs: 0.63, 0.81, 0.86 ms) | `scripts/measure.sh`; `time ./bloodwitness --version` |
| `check examples/booking.toml` | median 31.9 ms wall end-to-end (31.2, 31.9, 32.9 ms) including Python stock verification; median 2.78 ms in-process explorer time (2.72, 2.78, 3.30 ms) | `scripts/measure.sh`; `time ./bloodwitness check examples/booking.toml` |
| `check examples/booking_fixed.toml` | median 9.69 ms wall (7.49, 9.69, 10.2 ms); median 7.68 ms in-process (5.80, 7.68, 8.14 ms) | `scripts/measure.sh` |
| Schedules/sec | booking: median 2,161 in-process schedules/sec (1,819–2,203; 188/s wall including stock verification). booking_fixed: median 9,114 in-process schedules/sec (8,597–12,074; 7,223/s wall) | `scripts/measure.sh`; `timing.schedules_per_sec` in `--json` |

The shipped buggy booking check runs in about 32 ms end-to-end on this machine (the target was under 5 s), most of which is spawning local Python to verify `repro.py` on stock SQLite. In-process timing varies between runs on this shared machine (observed single-run ranges differ from the medians above). These are measurements on one machine, not general performance guarantees.

## Roadmap and status (30 days)

This records the 30-day plan and its current status — what is done and what remains. No launch or announcement work is part of this repository.

- **Days 1–5 — v0.1 vertical slice (done).** Scenario format, bsqlite two-connection engine, folded lock-wait/stale-snapshot handling, serial oracle, bounded exploration, greedy shrink, replay token, stock-verified `repro.py`, `init`, CLI/JSON, Blood + host tests, realistic scenarios, docs. Remaining polish: broaden adversarial edge-case tests beyond the initial suite and tighten diagnostics found by external trials.
- **Days 6–12 — credibility and external schema trials (round 1 done).** Done: the schemas of six open-source SQLite apps were loaded (results in [docs/BSQLITE-NOTES.md](docs/BSQLITE-NOTES.md) §11; the kill/park rule was not met), stale-snapshot policies, `foreign_keys` per connection, saved values as step params, differential tests against stock SQLite, and real-instance transaction trials on Vaultwarden 1.38.0/testing ([docs/VERIFICATION.md](docs/VERIFICATION.md) §9). Remaining: earlier SQL-only trials stay out of tracked docs pending upstream review.
- **Days 13–18 — agent loop and GitHub Action (done).** Done: cold-start trials of the agent skill and the fixes they led to ([docs/VERIFICATION.md](docs/VERIFICATION.md) §10); a tested CI workflow and a reusable action, run locally with `act` and on GitHub's runners; `init --schema`/`--data`; two more invariant templates.
- **Days 19–30 — demo and external validation (done).** Done: the 90-second demo session script ([scripts/demo_session.sh](scripts/demo_session.sh)) and local recordings (kept out of git); the Round 2 external validation of five open-source SQLite applications, all five live-reproduced (anonymized pending upstream disclosure) with stock-reproducible findings plus clean `BEGIN IMMEDIATE` controls, recorded in [docs/VERIFICATION.md](docs/VERIFICATION.md) §11. No launch/announcement work is included here.

## Testing

**Blood tests.** Sibling `*_tests.blood` files cover modules and use `provide { std.sys.MemFs }` where database/Fs access is needed. Run them with:

```sh
blood test
blood test src/explore.blood    # focused: sibling tests plus 1-hop callers
blood check
blood lint
```

`blood build --release` is part of the finish gate. Note that `blood test` exits 2 when a target matches zero tests (Blood 0.0.19 behavior).

**Host Python tests.** `tests/host/` holds stock-SQLite evidence tests, bsqlite probes, CLI/example integration tests, and verification checks. Build the binary first (`blood build --release`); `test_examples.py` looks for `./bloodwitness` (override with `BLOODWITNESS_BIN`). Run all host tests with:

```sh
python3 tests/host/run_host_tests.py
```

`run_host_tests.py` discovers and runs every `tests/host/test_*.py` (optionally pass module names, e.g. `python3 tests/host/run_host_tests.py test_stock_repro`): the unittest modules (`test_differential.py`, `test_examples.py`, `test_init.py`, and `test_stock_repro.py`) run first, then the independent verifier (`test_verify_bloodwitness.py`) runs as a standalone harness (26 checks + 1 optional slow-timeout check; prebuilt binary required). You can also run the verifier directly: `python3 tests/host/test_verify_bloodwitness.py`, or `BLOODWITNESS_RUN_SLOW=1 python3 tests/host/test_verify_bloodwitness.py` to include the roughly 10-second timeout check. Individual files are runnable directly too (for example `python3 tests/host/test_stock_repro.py`, which needs no binary). `BLOODWITNESS_FUZZ=2000 python3 tests/host/test_differential.py` compares more random scenarios with stock SQLite (default 150). Host tests use Python 3.11+ (`tomllib`) and stock `sqlite3`; they use no network. [docs/VERIFICATION.md](docs/VERIFICATION.md) records the independent verification checklist and results, and [docs/BSQLITE-NOTES.md](docs/BSQLITE-NOTES.md) records bsqlite probe findings. The stock-SQLite semantics probe is a standalone script: `python3 tests/host/probe_bsqlite_semantics.py` (36 checks). CI (`.github/workflows/ci.yml`) runs `blood check`, `blood lint`, `blood test`, `blood build --release`, host tests, the demo, example checks, and the reusable action. `scripts/demo.sh` runs the demo and `scripts/measure.sh` collects timings.

## Repository layout

```text
bloodwitness/
├── README.md                  # this file
├── LICENSE                    # MIT
├── AGENTS.md                  # practical guide for coding agents and contributors
├── package.blood              # Blood package manifest; pins toolchain 0.0.19 and deps
├── package.lock               # pinned dependency lock
├── src/
│   ├── model.blood            # shared types: Scenario, Action, TraceEvent, EvalOutcome, CheckReport, Finding
│   ├── scenario.blood         # TOML parse + validation (scenario.load / scenario.parse)
│   ├── engine.blood           # template DB creation; evaluate_plan over 2 bsqlite connections
│   ├── explore.blood          # serial oracle, bounded interleavings, greedy shrink
│   ├── repro.blood            # replay token, Python repro emitter, stock verifier
│   ├── init.blood             # schema and/or trace -> scenario TOML (initcmd.render)
│   ├── report.blood           # text and JSON reports, error JSON
│   ├── main.blood             # CLI: check, replay, init
│   └── *_tests.blood          # Blood tests beside their modules
├── examples/                  # booking*, oversell*, ledger*, job_queue*, lost_update*, stale_snapshot.toml
├── templates/invariants/      # invariant TOML snippets (no_overlap, non_negative, ...)
├── scripts/                   # demo.sh, demo_session.sh, measure.sh, fixtures/trace.{txt,json}
├── tests/host/                # Python host tests (run_host_tests.py, test_*.py, probe_*)
├── docs/
│   ├── DESIGN.md              # scenario/engine/CLI/JSON contract
│   ├── BSQLITE-NOTES.md       # bsqlite SQL subset and behavior notes
│   └── VERIFICATION.md        # verification report
├── skills/bloodwitness/SKILL.md # self-contained agent skill
├── action.yml                 # reusable GitHub Action: check scenarios
└── .github/workflows/
    ├── ci.yml                 # CI (no publishing)
    └── release.yml            # tag-triggered Linux x86-64 release packaging
```

## License

[MIT](LICENSE)
