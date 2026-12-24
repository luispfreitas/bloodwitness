# AGENTS.md — working in bloodwitness

bloodwitness is a v0.1 pre-alpha CLI that explores bounded statement-level interleavings of two SQLite connections in-process (via pure-Blood `bsqlite` over `MemFs`), checks SQL invariants at quiescence, shrinks the first failing schedule, and emits a standalone Python `repro.py` that must fail on **stock** `sqlite3` before any finding is reported. Tagline: "A runnable repro for SQLite concurrency bugs in 5 seconds — no cluster." It is built on the pre-alpha **Blood 0.0.19** toolchain pinned in `package.blood`.

The coordination contract for scenario format, engine semantics, explorer, repro emitter, and CLI/JSON is [`docs/DESIGN.md`](docs/DESIGN.md). Read it before changing cross-module behavior. If you must change a contract, update `docs/DESIGN.md` with the change (or, if you do not own that file, report it in your commit message for the orchestrator). See [`README.md`](README.md) for the user-facing description and limitations.

## Environment and commands

Install Blood 0.0.19 as described in `README.md`, then:

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood --version   # expect: blood 0.0.19 (#...)
```

Keep the pin (`toolchain: "0.0.19"` in `package.blood`; `package.lock` pins `toml` and `bsqlite`). Do not bump the toolchain or dependencies casually.

| Command | Purpose |
|---|---|
| `blood pkg fetch` | Fetch the locked packages. Needed once on a fresh clone: the other commands refuse to run without it. |
| `blood check` | Type, ownership, and capability checks. |
| `blood lint` | Lints; keep the tree lint-clean. |
| `blood test` | Run Blood tests (sibling `*_tests.blood` plus 1-hop callers). Focused: `blood test src/explore.blood` or `blood test -k NAME`. Exits **2** when a target matches zero tests. |
| `blood build --release` | Builds the release binary to `./bloodwitness` in the repo root (gitignored); use `-o PATH` to override. |
| `python3 tests/host/run_host_tests.py` | Host Python tests against stock `sqlite3` (runs all `tests/host/test_*.py`; needs built `./bloodwitness` or `BLOODWITNESS_BIN`). Individual files also run directly (e.g. `python3 tests/host/test_stock_repro.py`). |
| `BLOODWITNESS_FUZZ=2000 python3 tests/host/test_differential.py` | Compare the engine with stock SQLite on more random scenarios (default 150). Run it after any change to `src/engine.blood` or `src/explore.blood`. |
| `python3 repro.py` | Run a generated repro: exit 1 = bug reproduced, 0 = no violation, 2 = `BLOODWITNESS_REPRO_ERROR:` (SQLite error). |
| `./bloodwitness check examples/booking.toml` | Canonical demo check: verified finding, exit 1. |
| `./bloodwitness check examples/booking_fixed.toml` | Canonical fixed check: clean, exit 0. |

Native builds need Clang 16+ (`$BLOOD_CC` overrides the compiler). Blood's prebuilt toolchains target macOS 15+ arm64, Linux x86-64-v3, and Linux arm64 where an archive exists; Windows is experimental upstream. `blood pkg fetch` puts the pinned packages into `.blood/` (gitignored, large).

## Architecture and file map

| Path | Responsibility |
|---|---|
| `src/model.blood` | Shared types: `Error`, `Scenario`, `Action`, `TraceEvent`, `EvalOutcome` (`Completed`, `LockWait`, `StaleSnapshot`, `TxFailed`), `SerialFailure`, `Finding`, `CheckReport`. |
| `src/scenario.blood` | `scenario.parse(text)` / `scenario.load(path)`: strict TOML parsing and validation (version 1, exactly 2 instances, ≥1 invariant, guards, step params, `[connection]`, limits, unknown-key rejection, specific error messages). |
| `src/engine.blood` | `create_template(s)`: builds the seeded WAL template DB in ambient `Fs` (MemFs in CLI) at `/bw-template.db`, runs `PRAGMA wal_checkpoint(TRUNCATE)` before closing (bsqlite `Database.close` does not checkpoint), and returns self-contained main-file bytes. `evaluate_plan(s, template, plan, run_id)`: runs a plan on two fresh writer connections at `/bw-run-<run_id>.db`, classifies `.Busy`/`.Constraint`/errors, treats `PRAGMA` steps as `exec` (rows discarded), tracks transaction state, holds a deferred `BEGIN` back until the connection's next statement, evaluates invariants at quiescence. |
| `src/explore.blood` | `run_check(s, max_schedules_override)`: serial oracle (each instance alone + both serial orders), bounded enumeration of canonical interleavings, greedy shrink of the first failing plan, report fields. |
| `src/repro.blood` | `replay_token(plan)` / `parse_token(token)`: strict deterministic `bw1:` token. `emit_python(s, plan, expected_ids)`: standalone stdlib Python repro. `stock_verify(source, probe_path, ...)`: write the probe (CLI uses `.blood/verify.py`), run Python with bounded timeout, verify exit 1 + marker. |
| `src/init.blood` | `initcmd.render(input)`: schema/data SQL files and/or a text/JSON trace → scenario TOML that always parses, with inferred templates, `"TODO"` params, and a placeholder invariant. |
| `src/report.blood` | Text and JSON report rendering; error JSON; JSON escaping (backslash, quote, control chars, newlines). |
| `src/main.blood` | CLI entry and exit codes (`check`, `replay`, `init`, help/version). |
| `src/*_tests.blood` | Blood tests colocated with their modules; use `provide { std.sys.MemFs }` where DB/Fs is needed. |
| `examples/` | Canonical `booking.toml` / `booking_fixed.toml`; `oversell*`, `ledger*`, `job_queue*`, `lost_update*`, `stale_snapshot.toml`. |
| `templates/invariants/` | Copy-paste invariant TOML snippets (`no_overlap.toml`, `non_negative.toml`, `row_count_preserved.toml`, `unique_claim.toml`, `total_matches_rows.toml`, `limit_respected.toml`). `tests/host/test_init.py` runs each one. |
| `tests/host/` | Python host tests: stock-`sqlite3` evidence, engine-vs-stock differential tests, bsqlite probes, verification checks. |
| `scripts/` | `demo.sh`, `demo_session.sh`, `measure.sh`, and sample traces (`scripts/fixtures/trace.txt`, `trace.json`). |
| `docs/` | `DESIGN.md` (contract), `BSQLITE-NOTES.md` (bsqlite subset/probe notes), `VERIFICATION.md` (verification report). |
| `package.blood`, `package.lock` | Package manifest (toolchain pin, `toml` and `bsqlite` deps with caps) and lock. |
| `skills/bloodwitness/SKILL.md` | Short agent-skill snippet for using the CLI in other projects. |
| `action.yml` | Reusable GitHub Action: builds bloodwitness and checks the caller's scenarios. |
| `.github/workflows/ci.yml` | CI: every gate below, then a test of `action.yml`. No publishing. |

Pipeline (CLI `check`): `scenario.load` → (inside `provide { std.sys.MemFs }`) `engine.create_template` → serial oracle → bounded interleavings → greedy shrink → `repro.emit_python` → `repro.stock_verify` via local Python → only if verified, write `--repro` path and report finding (exit 1); otherwise `unverified` (exit 2). Clean results are `clean`, `bounded_clean`, or `stale_aborts` (exit 0). Serial-oracle failures are `serial_bug` (exit 2).

## Scenario format essentials

Authoritative rules: [`docs/DESIGN.md`](docs/DESIGN.md) §1. In brief:

- `version = 1`; `name` non-empty; optional `description`; `schema` DDL; optional `data` seed SQL.
- `[[templates]]`: `name` + `steps` (1..=16 steps; total steps over both instances ≤ `max_depth`). Each step has `sql` (exactly one statement; trailing `;` OK, internal `;` outside quotes rejected), optional `id` (default `s<n>`), optional `save` (on `SELECT`/`WITH`/`VALUES`, or `INSERT`/`UPDATE`/`DELETE`/`REPLACE` with top-level `RETURNING`), optional `params` (one entry per `?`: a literal, `{ param = <index> }`, or `{ var = "<saved>" }`), optional `when = { var, op, value }` with `op` in `eq/ne/lt/le/gt/ge` (default `eq`) or `is_null`/`not_null` (no value). An undefined variable makes the guard false, and skips a step that binds it.
- `save` stores the first cell of the first row: integer, text, or NULL (no row is NULL; REAL/BLOB is a runtime scenario error). Variables are per-instance.
- `[[instances]]`: exactly 2 entries, each `name`, `template`, optional `params` (TOML-authored values are int/str; TOML has no null literal). Only positional `?` placeholders are supported; a step without its own `params` binds the first `k` instance params to its `k` placeholders; fewer params than placeholders is a validation error. No `?NNN` or named parameters.
- `[[invariants]]`: at least one; `id`, optional `description`, `sql` (single `SELECT`/`WITH`/`VALUES` query), and either scalar `expected` (int/str; TOML has no null literal; floats/bools rejected; first cell of first row must equal it) or `kind = "empty"` (query must return zero rows; `expected` absent). All invariants are evaluated at quiescence; all failures are reported.
- `[connection]`: `foreign_keys` (default false; `PRAGMA foreign_keys` in `schema`/`data` is rejected without it) and `on_stale_snapshot` = `report` (default) / `retry` / `fail`.
- `[limits]`: `max_schedules` default 1000 (> 0, capped at 100000), `max_depth` default 16 (2..=24). Both instances' total steps must be ≤ `max_depth`.
- Unknown keys at any level are rejected. Unsupported SQL is diagnosed at setup/execution time, never skipped silently.

## Critical invariants and hard rules

1. **Only report findings that fail on stock SQLite.** A finding (`check`) or reproduced token (`replay`) is reported, and `--repro` written, only when `stock_verify.verified` is true: the emitted Python script exits with code **1** and stdout contains `BLOODWITNESS_REPRO: invariant <expected_id> violated`. Otherwise status is `unverified` (exit 2), do **not** write/overwrite the final repro path, and never report the candidate as a finding. In check JSON, any status other than stock-verified `finding` must keep `finding`, `repro`, and `replay_token` `null`; text mode may describe the rejected candidate only under an explicit unverified, not-a-finding heading. Never ship a bsqlite-only finding.
2. **A serial-oracle failure is not a concurrency finding.** If an instance alone or either serial order fails/violates an invariant, the scenario or invariant is buggy: `status: "serial_bug"`, populate `serial_failures`, emit no finding, explore zero schedules, exit 2. Do not shrink or report such a case.
3. **Claim wording is part of the product.** Say "bounded schedule exploration (N of M interleavings, depth d)" and "reproduces on stock SQLite 3.x". Never claim proofs, exhaustive correctness, "SQLite-faithful", or "Jepsen"-style results. Text and JSON must clearly say **BOUNDED** when the schedule cap is hit (exit stays 0). Clean means "no invariant violation in the explored schedules".
4. **Lock-wait vs. stale snapshot classification.** bsqlite exposes only one `.Busy` variant without extended error codes, so classification is explicit and heuristic:
   - This connection is inside an explicit transaction with `has_read && !has_write` and does not hold `writer_conn`, and a write or `COMMIT` hits `.Busy` → best-effort `ROLLBACK`, `EvalOutcome.StaleSnapshot` (terminal; counted in `stale_snapshots`). Checked **before** `writer_conn` so immediate read-upgrade aborts while another connection holds the write lock are not folded into lock waits even when the lock holder commits no change. With `on_stale_snapshot = "report"` the status is `stale_aborts` (exit 0), with `retry` it is only counted, and with `fail` the first abort becomes the finding `sqlite_busy_snapshot`, stock-verified like any other (for code 5, `repro.py` checks that it fails immediately under `PRAGMA busy_timeout=100`). Never print a plain CLEAN for a `report` scenario with aborts.
   - Other connection holds `writer_conn` and this step hits `.Busy` (e.g. contended `BEGIN IMMEDIATE`, autocommit write, or write-first transaction) → `EvalOutcome.LockWait`; the explorer folds this candidate into the equivalent post-commit order. This models an app that waits for the lock; a bare `busy_timeout=0` app would instead see a `database is locked` error (`docs/DESIGN.md` §2).
   - SQLite takes a deferred transaction's snapshot at the first statement that uses the database; bsqlite 0.0.19 takes it at `BEGIN`. Keep the held-back `BEGIN` (`flush_begin`) unless a newer bsqlite fixes this and the differential tests pass without it.
   - Any other `.Busy` (e.g. untracked contended `BEGIN IMMEDIATE`) → `LockWait`.
   - `.Constraint` → best-effort rollback if in a transaction, `EvalOutcome.TxFailed` with a concise reason. Any other bsqlite error (`.Sql`, `.Unsupported`, `.Usage`, `.Transaction`, `.Io`, `.Corrupt`, `.Mismatch`, `.IntegerOverflow`, `.ResourceLimit`, `.NotFound`, ...) is a fatal `model.Error` naming the instance, step id, and `bsqlite.error_text`; never silently skip unsupported SQL.
   - `SAVEPOINT`/`RELEASE`/`ROLLBACK TO` steps, and `PRAGMA` inside a transaction, are fatal errors that name the rewrite: bsqlite 0.0.19 differs from SQLite there and the result could be a false clean (`docs/BSQLITE-NOTES.md` §13).
   - Never evaluate invariants for `LockWait`, `StaleSnapshot`, `TxFailed`, or uncommitted state. If either connection is still in a transaction after all actions, roll back both and return `TxFailed` with reason `"uncommitted transaction at end of schedule"`.
   - A finding is a `Completed` schedule with non-empty violations. Invariants are evaluated on a fresh read connection after both writer connections are closed/committed.
5. **MemFs for scratch databases; close linear handles.** All template and run DB files (`/bw-template.db`, `/bw-run-<run_id>.db`) must live in the ambient `Fs`; in the CLI wrap template + exploration in `provide { std.sys.MemFs }` so no scratch files land in the project directory. Only scenario input, `.blood/verify.py`, and the verified repro path use host Fs. bsqlite `Database` handles are linear: close/consume both connections on every path (including errors and early returns); never leak a live handle. `run_id` must be unique across serial oracle + exploration + shrink within one Fs.
6. **No network, crypto, TLS, JWT, or FFI.** Do not add dependencies or capabilities without a contract change. The tool uses `std` plus pinned `toml` and `bsqlite` (`caps: [.Clock, .Fs, .Stdio]`). Stock verification is local only: it runs the local Python interpreter on the generated probe; no network. The emitted repro uses only the Python standard library (`sqlite3`, `tempfile`, ...), no shell, no third-party modules.
7. **Determinism and output discipline.** Exploration order, shrink order, replay token, and emitted Python must be deterministic. `--json` stdout is exactly one valid JSON object and nothing else; diagnostics and errors go to stderr. Exit codes: `0` clean (even when bounded; also `init`/help/version success), `1` verified finding or reproduced token, `2` usage/scenario/parse/IO/runtime/unsupported SQL/serial bug/unverified/not-reproduced. Missing Python interpreter is a `model.Error` with a clear "install Python 3 or pass --python" message (exit 2).
8. **Shrink contract.** Greedy removal of actions only; accept a candidate iff replay is `Completed`, its first violation id equals the current best's first violation id (not merely "any violation"), and the remaining steps pass the serial oracle. An error during a shrink replay rejects the candidate. Count each candidate in `shrink_replays`; do not count its serial checks or the initial exploration. Keep `initial_actions`/`final_actions`. Open-transaction and undefined-guard rules prevent shrinking away `COMMIT` or the read feeding a skip. Only the first failing invariant is tied to the minimal schedule; record/emit all failed invariants of the final schedule. `repro.py` checks all invariants, and stock verification requires the expected id marker.
9. **Ownership.** Stay inside the files you own (module ownership map in `docs/DESIGN.md` §6). Do not edit other agents' modules, examples, or docs unless your task explicitly owns them. Work in your assigned git worktree and commit only your files.

## Blood 0.0.19 conventions and pitfalls

Read the `blood` skill or docs that ship with the toolchain before writing Blood. The traps that bite most in this repo:

- **Bindings are mutable by default.** Write `let i: u64 = 0` and `i += 1`; there is no `let mut`. Use stateful `loop (i: u64 = 0) { ... continue(i + 1) }`, not recursion.
- **Signature order.** `fn f(...) -> U needs { S } fails { E }` — `needs`/`fails` come **after** the return type. `fail .Message { msg: "..." }` picks the variant named in `fails`.
- **No imports.** Call items by dot path (`scenario.parse`, `engine.create_template`, `std.sys.Fs.read_text`); `@prelude` names (`Vec`, `Option`, `Map`, `Set`) are bare. Never use `::`. `pub` exports items/fields.
- **Annotate numeric literals when the type is not fixed by context** (`0u64`, `let n: u64 = 0`, `i + 1u64`). The compiler reports **one error at a time**, and `callee_facts` errors cascade: fix the first reported fault, then re-run, rather than chasing echoes.
- **Closures are second-class.** Pass closure literals directly as call arguments; never store them in locals or fields. Zero-arg trailing closures use `retry() { ... }`; parenthesize callbacks and calls in `if`/`while`/`match`/`for` headers (`if (f { x => ... }) { ... }`).
- **`try` only catches failures raised with `?` or explicit `fail`.** Calling a fallible function bare inside `try { ... }` is rejected (`unhandled_failure`); add `?` so `try`/`catch` can handle it. Catch arms must name the error type (`model.Error.Message { msg } => ...`), not a bare/leading-dot variant. Join patterns with `|`; re-propagate the rest with `_ => ?`.
- **Canonical variants/patterns.** Write `.Some(x)`, `.None`, `.Ok(v)`, `.Err(e)` when the type is known (otherwise qualify `Option.Some(x)`); patterns in `match`/`catch`/`is`/`let ... else` use leading dots (`let .Some(v) = x else { return }`, `if x is .Some(v)`). `match` must be exhaustive.
- **Syntax details.** `//` and `///` comments only (no `/* */`); one statement per line; omit trailing `;`; string interpolation is `"$name"` or `"${expr}"`; concatenate with `s.push(t)`, not `+`; `.len()` is a method on `str`/`Vec`/`Map`; `.clone()` for owned copies; no `as` (use `x.to_u64()`).
- **Ownership at calls.** Parameters borrow unless marked `mut` or `move` at the call site (dot receivers supply `mut` automatically). Prefer `.get_view(i)`/`.get_cloned(i)` over `v[i]` (which traps) or `.get(i)` (which clones and fails). `defer`/`errdefer` run on structured exits; linear bsqlite handles must still be consumed explicitly on all paths.
- **IO and errors.** `std.sys.Fs` calls fail with `IoError`; convert to `model.Error` at boundaries as `docs/DESIGN.md` specifies (e.g. `std.sys.Fs.read_text` catch). `main() -> u8` returns the exit code; use `std.sys.Stdio` / `std.sys.Host`; `std.os.args()[0]` is the first CLI argument (not the program name). Native `main` gets default host layers when `needs { std.sys.Host }` is declared.
- **Tests.** Put tests in sibling `*_tests.blood` files with the same `namespace`. Use `provide { std.sys.MemFs }` for DB/Fs tests; `assert`, `std.test.assert_eq(label, got, want)`. `blood test` defaults to the native engine; use `--engine vm` only for tests needing VM features (tape parameters, fibers), since tape-parameter tests are refused on native and VT/effectful packages are refused in the VM. `blood test` exits 2 on zero matches.

## Testing

- **Blood tests:** cover parsing/validation, engine classification (`Completed`, `LockWait`, `StaleSnapshot`, `TxFailed`), serial oracle vs. concurrency findings, bounded caps, shrink, token round-trips, emitted Python, `init`, report/JSON escaping, and CLI argument/exit-code behavior. Keep tests deterministic and reasonably fast. Run focused (`blood test src/<module>.blood`) while editing, and full `blood test` before handing off.
- **Host tests:** under `tests/host/`, using Python 3.11+ (`tomllib`) and stock `sqlite3`. They verify bundled scenarios reproduce on stock SQLite, check fixed scenarios stay clean (including lock behavior), and exercise generated `repro.py` files. Run `python3 tests/host/run_host_tests.py` after `blood build --release` (`test_examples.py`, `test_init.py`, `test_differential.py`, and the standalone verifier look for `./bloodwitness` or `BLOODWITNESS_BIN`; `test_stock_repro.py` is standalone), or run an individual file directly. Tests must not need network access.
- **CI:** `.github/workflows/ci.yml` runs the Blood gates, host tests, demo, example checks, and `action.yml` on `ubuntu-24.04`. `docs/VERIFICATION.md` §10 records how to run it locally with `act` and what has run where.

## Definition of done

- [ ] `blood check`, `blood lint`, and `blood test` pass with no new warnings or errors.
- [ ] `blood build --release` succeeds and produces `./bloodwitness`.
- [ ] `./bloodwitness check examples/booking.toml` reports the verified finding for invariant `no_double_booking` (6 of 6 interleavings, depth 4, serial oracle 2/2 + 2/2, shrink 4 replays → 4 actions, token `bw1:4:0.0,1.0,0.1,1.1`) and writes `repro.py` that exits 1 on stock Python `sqlite3`.
- [ ] `./bloodwitness check examples/booking_fixed.toml` is clean (70 interleavings, 2 completed, 68 lock-waits folded, exit 0).
- [ ] `--json` output is exactly one valid JSON object matching `docs/DESIGN.md` §5; exit codes 0/1/2 behave as specified; `replay` reproduces the token and `init` output parses with `scenario.parse`.
- [ ] New or changed behavior has Blood tests and, where applicable, host tests; `docs/DESIGN.md`, `README.md`, `AGENTS.md`, or the skill are updated if contracts, commands, or claims changed.
- [ ] Wording review: bounded exploration phrasing only; no proof/exhaustive/fidelity/Jepsen claims; limitations remain honest; measured numbers are real or clearly marked placeholders (never invented).
- [ ] No network/crypto/TLS/FFI added; scratch DBs use `MemFs`; all linear bsqlite handles are closed.
- [ ] Host tests pass: `python3 tests/host/run_host_tests.py`; `scripts/demo.sh` exits 0; `scripts/demo_session.sh` and `scripts/measure.sh` are syntax-checked (`bash -n`) and usable against the release binary.
- [ ] Only owned files changed in your worktree; committed locally with a clear message.
