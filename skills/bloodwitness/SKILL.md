---
name: bloodwitness
description: Find, shrink, and reproduce SQLite concurrency bugs as a runnable stock-sqlite3 Python script. Use when reviewing or changing SQLite schema/transaction logic, check-then-act code, BEGIN DEFERRED/IMMEDIATE usage, busy_timeout/retry behavior, or when a local-first SQLite app has double-write, oversell, double-booking, or intermittent "database is locked" issues.
---

# bloodwitness

Bounded schedule exploration for two SQLite connections in a local-first app. Give it a schema, seed data, two transaction templates, and invariants; it runs real `bsqlite` connections in-process, shrinks the first failing statement-level interleaving, and emits a standalone `repro.py` using stock Python `sqlite3`. **A finding is reported only when `repro.py` fails on stock SQLite.**

v0.1 pre-alpha, built on pre-alpha Blood 0.0.19. Not production, not a security boundary, and not a proof of correctness.

## When to use

- You changed multi-statement SQLite logic: check-then-act, read-modify-write, bookings, inventory, ledgers, job claims.
- You want a deterministic failing schedule and runnable stock-SQLite repro for a bug report or CI regression check.
- You need to tell a concurrency race apart from a broken invariant or data assumption (the serial oracle does this).

Do not use for Postgres/MySQL, distributed systems, single-statement SQL bugs, more than two connections, or security/audit claims.

## Quickstart

```sh
# In a bloodwitness checkout (Blood 0.0.19 pinned; Python 3 required for stock verification)
blood build --release
./bloodwitness --version

# Start from a captured trace, or copy examples/booking.toml
./bloodwitness init trace.txt -o scenario.toml
# Edit schema/data, steps, and replace the placeholder invariant, then:
./bloodwitness check scenario.toml            # exit 0 clean, 1 verified finding, 2 error/unverified/serial bug
python3 repro.py                               # exit 1 = bug reproduces on stock SQLite
./bloodwitness check scenario.toml --json      # single JSON object on stdout
./bloodwitness replay scenario.toml bw1:4:0.0,1.0,0.1,1.1
```

Flags: `--json`, `--max-schedules N` (cap 100000), `--repro PATH` (default `repro.py`), `--python EXE` (default `$BLOODWITNESS_PYTHON` or `python3`). `init` takes `-o PATH` and `--name NAME`. No interactive prompts; flags parse anywhere after the subcommand; `--` ends flags.

## Scenario skeleton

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
description = "Stock never goes negative."
sql = "SELECT id FROM items WHERE qty < 0"
kind = "empty"          # violation when the query returns rows

[limits]
max_schedules = 1000
max_depth = 16
```

- Exactly **2** `[[instances]]`; at least 1 invariant; `version = 1`; unknown keys rejected.
- Each step is one SQLite statement (trailing `;` allowed). `save` is valid only on `SELECT`/`WITH`/`VALUES` steps and saves the first cell of the first row as an integer; non-integer/NULL/no-row is a runtime scenario error.
- `when` is an integer guard: `op` in `eq`, `ne`, `lt`, `le`, `gt`, `ge` (default `eq`); an undefined variable makes it false. Variables are per-instance.
- Params: positional `?` only; a step with `k` placeholders binds the instance's first `k` params (int/str; TOML has no null literal).
- Invariants: `sql` is a single `SELECT`/`WITH`/`VALUES` query; scalar `expected` (int/str, compares first cell of first row) or `kind = "empty"` (no rows allowed). All invariants are evaluated at quiescence after both connections are out of transactions.
- `[limits]`: `max_schedules` default 1000, `max_depth` default 16 (total steps across both instances ≤ `max_depth`).
- Full rules and validation messages: `docs/DESIGN.md` §1.

## Interpreting results

| Status / output | Exit | Meaning | What to do |
|---|---|---|---|
| `finding` | 1 | Shrunk schedule violates an invariant and `repro.py` failed on stock SQLite (marker `BLOODWITNESS_REPRO: invariant <id> violated`, exit 1). | Read the minimal schedule and violated values; run `python3 repro.py`; fix the transaction (e.g. `BEGIN IMMEDIATE`, single-statement update, constraint, guard) and re-check. |
| `clean` | 0 | No invariant violation in the interleavings explored within this 2-instance model. | Not a proof of correctness; add invariants/scenarios for more coverage. |
| `bounded_clean` (report says **BOUNDED**) | 0 | Hit `max_schedules`; only N of M interleavings were explored. | Not a proof. Raise `--max-schedules N` (cap 100000) or simplify the scenario. |
| `serial_bug` | 2 | An instance alone or a serial order already fails/violates the invariant. | Fix the scenario invariant/data/template; this is a scenario/data bug, not a concurrency finding. |
| `unverified` | 2 | Candidate failed in bsqlite but did not reproduce on stock Python `sqlite3` (or Python is missing). | No finding is reported and `repro.py` is not written. Check `--python`/stock SQLite error output and bsqlite notes. |
| `not_reproduced` (replay) | 2 | The token no longer violates an invariant against this scenario. | Re-run `check`; scenario or SQL changed. |
| `error` | 2 | Usage, parse/validation, IO, runtime, unsupported SQL, or missing Python. | Fix the reported issue; unsupported SQL is diagnosed, never skipped. |

JSON output has `tool`, `version`, `scenario`, `status`, `model`, `exploration`, `finding` (or null), `repro`, `replay_token`, and `timing`; errors are `{"tool":"bloodwitness","version":"0.1.0","status":"error","error":{"kind":"...","message":"..."}}`.

## Hard rules

- **Only trust stock-verified findings.** Report a finding only when the emitted script exits 1 on stock `sqlite3` with the expected invariant marker; never report a bsqlite-only result.
- **Say "bounded schedule exploration (N of M interleavings, depth d)"** and "reproduces on stock SQLite 3.x". Never claim proof, exhaustive correctness, SQLite fidelity, or Jepsen-style results.
- **Model scope:** single process, WAL, exactly 2 connections, statement-level interleavings, `busy_timeout=0` in the emitted repro. Lock-acquisition `.Busy` (contended `BEGIN IMMEDIATE`, autocommit write) is folded into post-commit ordering — it models busy-wait/retry, while a bare zero-timeout app would get an error. Stale-snapshot `.Busy` after a read is terminal and **not** reported as a finding.
- **bsqlite SQL subset applies:** no `WITH RECURSIVE`, `RIGHT`/`FULL`/`NATURAL` joins, `GLOB`/`REGEXP`/`MATCH`, custom collations, most virtual tables (some FTS5/`json_each`/`json_tree` only), UTF-16, evaluating `VIRTUAL` columns; writes refuse expression indexes, non-FTS5 virtual tables, auto-vacuum. See `docs/BSQLITE-NOTES.md`.
- **Shrinking is greedy/local** and tied to the first violated invariant; all failed invariants are still checked by `repro.py`. It only removes actions.
- **No network, crypto, TLS, or FFI.** Stock verification runs local Python only and needs Python 3 installed. Pre-alpha toolchain (Blood 0.0.19 pinned); platform floors apply (macOS 15+ arm64, Linux x86-64-v3, Linux arm64 where available).

## Links

- [`README.md`](../../README.md) — demo transcript, build/install, CLI reference, honest limitations, measured numbers
- [`docs/DESIGN.md`](../../docs/DESIGN.md) — scenario format and engine/explorer/repro/CLI/JSON contract
- [`docs/BSQLITE-NOTES.md`](../../docs/BSQLITE-NOTES.md) — bsqlite SQL subset and probe notes
- [`docs/VERIFICATION.md`](../../docs/VERIFICATION.md) — verification report
- [`templates/invariants/`](../../templates/invariants/) — reusable invariant snippets
- [`examples/booking.toml`](../../examples/booking.toml), [`examples/booking_fixed.toml`](../../examples/booking_fixed.toml) — canonical buggy and fixed scenarios
