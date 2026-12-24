# bloodwitness v0.1 — engineering design & module contract

This document is the coordination contract for the build. The user-facing pitch is
"A runnable repro for SQLite concurrency bugs in 5 seconds — no cluster." The v0.1
implementation is deliberately small and honest: bounded statement-level exploration of
two bsqlite connections over one MemFs WAL database, a serial oracle, a shrinker, a
replay token, and a stock-Python-`sqlite3` reproducer that must actually fail before a
finding is reported.

Everything runs on Blood **0.0.19** pinned in `package.blood`. No crypto, TLS, JWT,
network calls, or FFI.

## 1. Scenario format (TOML)

`scenario.parse(text)` returns a fully validated `model.Scenario` or `model.Error`.
Top-level keys:

| key | type | required | meaning |
|---|---|---|---|
| `version` | int | yes | must be `1` |
| `name` | str | yes | non-empty, stable scenario id |
| `description` | str | no (default `""`) | human summary |
| `schema` | str | yes (may be empty only if no table is referenced) | SQLite DDL executed once on a fresh WAL database |
| `data` | str | no (default `""`) | seed INSERTs executed after `schema` |
| `[[templates]]` | array of tables | yes | named transaction templates |
| `[[instances]]` | array of tables | yes, exactly 2 | concrete connections |
| `[[invariants]]` | array of tables | yes, at least 1 | checks evaluated at quiescence |
| `[connection]` | table | no | settings of both connections: `foreign_keys` (default `false`), `on_stale_snapshot` (default `"report"`) |
| `[limits]` | table | no | `max_schedules` (default 1000), `max_depth` (default 16) |

Template table:

```toml
[[templates]]
name = "book"                    # unique, non-empty
steps = [                        # 1..=16 steps; total steps over both instances <= max_depth
  { id = "check", sql = "SELECT count(*) FROM bookings WHERE room = 1 AND day = 5", save = "existing" },
  { id = "insert", sql = "INSERT INTO bookings(room, day, who) VALUES (1, 5, ?)",
    when = { var = "existing", op = "eq", value = 0 } },
]
```

Step keys:
- `id` optional str, default `"s<n>"` (0-based within template); unique within template is nice but not required.
- `sql` required non-empty str: exactly one SQLite statement (a trailing `;` is allowed;
  an internal `;` outside string literals is rejected with a clear diagnostic).
- `params` optional list: where each `?` of the step gets its value, in order. An entry is a
  literal int or str, `{ param = <i> }` (0-based index into the instance's `params`), or
  `{ var = "<name>" }` (a variable saved by an earlier step of the same template). The list
  must have exactly one entry per placeholder. Without `params`, see "Parameter binding".
- `save` optional str: only valid on row-returning steps (`SELECT`/`WITH`/`VALUES`, or
  `INSERT`/`UPDATE`/`DELETE`/`REPLACE` with a top-level `RETURNING` clause); saves
  the first cell of the first row, which may be an integer, text, or NULL. No row saves NULL.
  A REAL or BLOB cell is a runtime scenario error. Variable names are per-instance.
- `when` optional inline table `{ var = "<name>", op = "<op>", value = <int or str> }`. `op`
  is one of `eq`, `ne`, `lt`, `le`, `gt`, `ge` (default `eq` if omitted), or `is_null` /
  `not_null`, which take no `value`. `lt`/`le`/`gt`/`ge` need an integer `value`. As in SQL,
  comparing a saved NULL is never true. Comparing text with an integer is a runtime scenario
  error. An undefined variable makes the guard false (so shrinking can never turn a guarded
  step into an unguarded one); for the same reason a step whose `params` name an unset
  variable is skipped.

Instance table:

```toml
[[instances]]
name = "T1"          # unique, non-empty (usually T1, T2)
template = "book"    # must name a template
params = ["alice"]   # optional, default []; values are int or str (TOML has no null literal)
```

Parameter binding: a step's SQL may use positional `?` placeholders (count `?` outside
single/double-quoted SQL literals). A step with `params` binds them as listed. A step
without `params` and with `k > 0` placeholders binds the instance's first `k` params (in
order); fewer params than placeholders is a validation error. Zero placeholders means no
binding (do not call a binding exec with unused params). Numbered (`?1`) and named (`:x`,
`@x`, `$x`) placeholders are rejected.

Connection table:

```toml
[connection]
foreign_keys = true              # default false, as in SQLite and in Python's sqlite3
on_stale_snapshot = "report"     # "report" (default), "retry", or "fail"
```

`PRAGMA foreign_keys` is a per-connection setting, so running it in `schema` or `data` would
affect only the setup connection. A scenario that does so without setting
`[connection] foreign_keys` is rejected, because its foreign keys would silently not be
enforced. The setting applies to the setup connection, both instance connections, and the
emitted repro.

`on_stale_snapshot` says what a stale-snapshot abort (`SQLITE_BUSY_SNAPSHOT`) means for the
application:

- `report`: the check passes (exit 0) with its own status, `stale_aborts`.
- `retry`: the application rolls back and restarts the transaction, so aborts are only
  counted. No extra schedules are needed: an aborted transaction wrote nothing, so the retry
  is equivalent to another enumerated interleaving, the one where it starts later.
- `fail`: if no invariant is violated, the first abort becomes the finding, with the reserved
  invariant id `sqlite_busy_snapshot`.

Invariant table:

```toml
[[invariants]]
id = "no_double_booking"         # unique, non-empty, not "sqlite_busy_snapshot"
description = "..."              # optional, default ""
sql = "SELECT count(*) FROM ..." # single row-returning statement
expected = 0                     # scalar form: int or str (TOML has no null literal)
# kind = "empty"                 # alternative predicate form: query must return zero rows
```

If `kind = "empty"` is present, `expected` must be absent and a non-empty result is a
violation. If `kind` is absent or `"scalar"`, `expected` is required and the first cell of
the first row must equal it. Any other `kind` is an error. Applying scalar expectations
to a query returning more than one row is allowed (only the first cell of the first row is
compared) but `empty` expresses row predicates. `expected` types: integer (i64) or string
(TOML has no null literal; `model.ParamValue.Null` exists for internal/test use)
— reject floats/bools with a clear message.

Limits: `max_schedules` > 0 (capped at 100000 for safety), `max_depth` >= 2 and <= 24.
Both instances' total step count must be <= `max_depth`; otherwise report a scenario error
saying how many steps were found and what limit to raise. A template may have at most 16
steps. `version` must be 1. Unknown top-level keys are rejected to catch typos; unknown keys
inside templates/steps/invariants/limits are also rejected.

Validation messages must be specific, e.g. `scenario: [[instances]] must contain exactly 2
entries (found 1)` and include template/step context for SQL restrictions. Unsupported SQL
is diagnosed by the engine at setup/execution time, never skipped silently.

Canonical examples: `examples/booking.toml` (autocommit check-then-insert, 2 steps per
instance = 4 total, C(4,2)=6 interleavings, 4 of them fail) and
`examples/booking_fixed.toml` (BEGIN IMMEDIATE + COMMIT, 4 steps per instance = 8 total,
C(8,4)=70 interleavings, 68 lock-waits folded, 2 completed serialized schedules, 0 findings).

## 2. Engine semantics (`src/engine.blood`)

- `create_template(s)` builds `/bw-template.db` in the ambient `Fs` (MemFs in tests and,
  via `provide { std.sys.MemFs }`, in the CLI as well). Use
  `Database.open_writer("/bw-template.db", "/")`, execute
  `PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;`, then `PRAGMA foreign_keys=ON` or
  `OFF` from `s.connection.foreign_keys`, then `s.schema_sql`, then
  `s.data_sql` (non-empty parts). Any SQLite error becomes a `model.Error.Message` with
  the stage (`schema`, `data`), `bsqlite.error_text`, and an excerpt of the statement that
  failed. bsqlite does not say which one it was, so on an error the script is run again
  statement by statement on a scratch database. **Checkpoint before closing**:
  `bsqlite`'s `Database.close` does not checkpoint the WAL, so committed schema/data
  would otherwise live only in `-wal` and copying just the main file would fail. Execute
  `PRAGMA wal_checkpoint(TRUNCATE)` (stage `checkpoint`), then close the writer and return
  the self-contained main file bytes via `std.sys.Fs.read`. Check that read errors are
  converted to `model.Error`.
- `evaluate_plan(s, template, plan, run_id)` writes `template` to
  `/bw-run-<run_id>.db`, opens two writer connections on it with `busy_timeout=0` and
  scratch `"/"` and the scenario's `foreign_keys` setting, and executes `plan` actions in order. Each action `{conn, step}` executes
  `s.templates[instance[conn].template].steps[action.step]` with `conn`'s params and saved
  variables. It must close both connections on every path and never leak a live bsqlite
  `Database` (linear values must be consumed).
- Classification of each step before execution:
  - leading keyword (after whitespace/comments, case-insensitive) determines row-returning:
    `SELECT`, `WITH`, `VALUES`. `PRAGMA` is executed through `exec` as a non-row-returning
    step with its result rows discarded (the locked bsqlite 0.0.19 package rejects PRAGMA
    through `query`); it never marks a read snapshot. Everything else is non-row-returning.
    `INSERT`/`UPDATE`/`DELETE`/`REPLACE ... RETURNING` with `save` executes through
    `Database.returning` / `returning_params` to capture the first cell of the first row
    (without `save` it executes with `exec` and discards rows).
  - Two kinds of step are a fatal `model.Error` that says how to rewrite them, because
    bsqlite 0.0.19 locks or takes snapshots differently from SQLite there and the result
    could be a false clean: `SAVEPOINT`, `RELEASE`, and `ROLLBACK TO` anywhere, and `PRAGMA`
    inside an explicit transaction.
  - transaction state is tracked per connection (also use `Database.is_in_transaction`
    where helpful): explicit transaction opened by `BEGIN`/`BEGIN DEFERRED/IMMEDIATE/EXCLUSIVE`;
    `has_read` set when a row-returning step with a `FROM` succeeds inside an explicit
    transaction (a query that reads no table takes no snapshot);
    `has_write` set when a non-row-returning non-transaction-control step succeeds inside
    an explicit transaction; `writer_conn` is the connection that successfully ran
    `BEGIN IMMEDIATE`/`BEGIN EXCLUSIVE` or a write inside an explicit transaction and has
    not yet committed/rolled back.
  - **Snapshot timing.** SQLite does nothing at `BEGIN`/`BEGIN DEFERRED`; the first statement
    that reads or writes the database takes the snapshot. bsqlite 0.0.19 takes it at `BEGIN`,
    which would report aborts that SQLite does not have and leave those schedules unchecked.
    The engine therefore holds a deferred `BEGIN` back (`pending_begin`) and runs it right
    before that connection's next statement, except a query without `FROM`.
  - `.Busy` from bsqlite is classified explicitly:
    - if this connection is inside an explicit transaction and `has_read && !has_write`
      and does not hold `writer_conn` and the step is a write or `COMMIT`: this is an
      immediate abort without waiting for `busy_timeout` (`SQLITE_BUSY_SNAPSHOT` after a
      concurrent commit, or immediate read-upgrade `SQLITE_BUSY` while another connection
      holds the write lock). Best-effort `ROLLBACK`; return `EvalOutcome.StaleSnapshot`.
      Checking this before `writer_conn` ensures read-upgrade aborts are not folded into
      lock waits even when the lock holder commits no change.
    - else if another connection currently holds `writer_conn` (static interleaving attempts a
      blocked step while the other writer is still open): return `EvalOutcome.LockWait`
      for this candidate. Do not wait or retry inside the engine. The explorer folds this
      candidate into the equivalent post-commit order, which is enumerated separately.
      This assumes that the application waits (e.g. via `busy_timeout`).
    - otherwise return `EvalOutcome.LockWait` (e.g. contended `BEGIN IMMEDIATE` when the
      lock holder was not tracked, or an autocommit write busy).
  - `.Constraint` (or other expected application-level failure?) — `.Constraint` returns
    `EvalOutcome.TxFailed` with a concise reason; best-effort rollback if in a transaction.
    Any other bsqlite error (`.Sql`, `.Unsupported`, `.Usage`, `.Transaction`, `.Io`,
    `.Corrupt`, `.Mismatch`, `.IntegerOverflow`, `.ResourceLimit`, etc.) is a fatal
    `model.Error` diagnostic naming the instance, step id and `bsqlite.error_text`; never
    silently skip unsupported SQL. (`.NotFound` has no application meaning here; fatal.)
  - guard false, or a param names an unset variable: do not run SQL; append TraceEvent status `"skipped"`; continue.
  - on success: append TraceEvent status `"ok"` and a short value summary
    (`"0"` for a saved scalar, `"rows=N"` for an unsaved query, `"changes=N"` for DML,
    `"ok"` for transaction control). Update saved vars / flags.
- LockWait/StaleSnapshot/TxFailed return immediately with the trace so far (plus an event
  for the blocked/failed step with matching status). Do not evaluate invariants for them.
- After all actions: if either connection is still in a transaction, rollback both and
  return `EvalOutcome.TxFailed` with reason `"uncommitted transaction at end of schedule"`
  (never evaluate invariants on uncommitted state). Otherwise close both writer
  connections, open a fresh read connection `Database.open(path)`, evaluate **all**
  invariants, close it, and return `EvalOutcome.Completed { violations, trace }` where
  `violations` contains only failed invariants. Invariant query errors are fatal
  `model.Error` diagnostics naming the invariant. Empty kind: violation when rows exist
  (`got` `"N rows"`, `expected` `"0 rows"`). Scalar kind: compare first cell (i64 / str /
  null) to expected; `got`/`expected` are concise strings (int decimal, string as-is or
  quoted, `"NULL"`). A query returning no row is a mismatch for scalar form.
- `run_id` must be unique per evaluation within one Fs; callers increment a counter.

## 3. Explorer (`src/explore.blood`)

`run_check(s, max_schedules_override: Option<u64>) -> CheckReport`.

1. Resolve limits: override if `.Some(n)` (n > 0) else `s.limits.max_schedules`; apply
   the 100000 cap consistently. `depth` = total step count across the 2 instances
   (validated <= max_depth).
2. Build template once with `engine.create_template(s)`.
3. **Serial oracle** (fresh DB each evaluation; run IDs from a local counter starting at 0):
   - Single-instance: for each instance i, replay its own steps alone on connection i
     (`Action { conn: i, step: s }` for s in 0..len(template_i)) so the engine selects
     that instance's own template and params. If that evaluation is not `Completed`
     (e.g. open tx, error, constraint) or has violations, record a `SerialFailure` with
     order `"single:<instance name>"` (and violations; for non-completed/error use a
     synthetic violation with id `"serial"` and detail in got).
   - Serial orders for 2 instances: `[0,1]` (conn0 all steps then conn1 all steps) and
     `[1,0]`, same fresh DB. Record failures with order `"serial:<name0>-><name1>"`, etc.
   - `single_instance_tested = 2`, `serial_orders_tested = 2`.
   - If any serial failure exists: return report with `serial_failures` populated, no
     finding, zero schedules explored. CLI treats this as a scenario/invariant bug, not a
     concurrency finding.
4. **Bounded interleavings**: total = n0 + n1 (<= max_depth, up to 24; each template has
   at most 16 steps). Candidate
   count = C(total, n0). Enumerate canonical binary interleavings in deterministic
   lexicographic order of mask `0 .. (1u64 << total)`: popcount(mask) must equal n0; bit
   `p` (from most-significant used bit? define clearly) chooses which instance acts at
   position p. Document mapping in code; any consistent mapping is fine. Stop when
   evaluated candidates reach `max_schedules`; if unenumerated candidates remain, set
   `bounded = true`. `schedules_explored` counts every evaluated candidate (including
   lock-wait/stale/failed candidates); `schedules_total = C(total, n0)`; `max_schedules`
   is the cap used; `depth` total actions.
   `completed_schedules` counts `Completed` candidates, the only ones whose invariants are
   evaluated.
   For each candidate: build an action plan interleaving the per-connection steps in that
   order, call `engine.evaluate_plan` with a new run_id. Count `lock_waits`,
   `stale_snapshots`, `tx_failures`. If `Completed` with violations non-empty (and no
   previous serial failures), increment `failing_schedules`; keep the first failing plan
   as the shrink seed.
5. **Shrink** (only if a failing plan exists): greedily remove actions. For i from 0 while
   i < plan.len(): candidate = plan without index i; replay on fresh run_id; accept iff
   - the outcome is `Completed` and its first violation id equals the first violation id of
     the current best (not merely any violation), and
   - the candidate passes the serial oracle: both instances still have steps, and those steps
     hold every invariant alone and in both serial orders. Without this rule a race can
     shrink to half a transaction that is wrong with no concurrency at all.

   Removing a step can leave SQL that does not run, such as `COMMIT` without its `BEGIN`. An
   error during a shrink replay rejects the candidate; it does not fail the check. Count each
   candidate in `shrink_replays`; do not count its serial-oracle runs or the initial
   exploration. On accept, replace best and restart the scan from 0 until one full pass
   removes nothing. The engine's open-transaction guard prevents shrinking away COMMIT. Guard
   undefined=fail prevents shrinking away reads that only feed skips. Store
   `initial_actions = total`, `final_actions = best.len()`, trace/violations from the
   final best replay, `invariant_id` = first violation id, description from that
   invariant, and `replay_token = repro.replay_token(best)`. A finding is left as
   `.None` if no failing candidate.

   With `on_stale_snapshot = "fail"` and no failing schedule, the first `StaleSnapshot` plan,
   cut after the aborting action, is the shrink seed instead. A candidate is accepted iff the
   same step of the same connection still aborts as its last action. The finding has one
   violation: id `sqlite_busy_snapshot`, got `SQLITE_BUSY_SNAPSHOT`, expected `ok`.
6. Timing: measure wall ns around serial oracle + exploration + shrink with
   `std.perf.now_ns()`. `elapsed_ns` in report.

Important: the template is built in the ambient Fs at `/bw-template.db`. Each evaluation in a
`run_check` gets a `provide { std.sys.MemFs }` of its own for `/bw-run-<id>.db`; run IDs are
unique across serial + exploration + shrink all the same. In one shared MemFs the files and
descriptor slots of finished runs stay behind, and the time per schedule grows with the number
of schedules. The CLI wraps the whole `run_check` in `provide { std.sys.MemFs }`, so all scratch
DB files stay in memory and only scenario input/output use host Fs.

## 4. Repro emitter & stock verifier (`src/repro.blood`)

- `replay_token(plan) -> str`: `bw1:<count>:<conn>.<step>,<conn>.<step>,...` (e.g.
  `bw1:4:0.0,1.0,0.1,1.1`). Empty plan → `bw1:0:`. Deterministic.
- `parse_token(token) -> Vec<Action> fails { model.Error }`: strict parser; validates prefix
  `bw1:`, count, two decimal integers per comma-separated pair, no trailing garbage;
  rejects invalid tokens with clear message. Does not validate against scenario (caller
  validates step indices < template length and conn in 0..1).
- `emit_python(s, plan, expected_ids) -> str`: pure, deterministic standalone Python 3
  source. Requirements:
  - shebang `#!/usr/bin/env python3`, docstring noting generated by bloodwitness, scenario
    name, and that it uses only the standard library and stock `sqlite3`.
  - Embed schema and data scripts, the concrete executed actions (conn index, SQL string
    with `?` placeholders, params list) derived from `s` and `plan`, and invariants. The CLI
    passes only actions that ran: skipped steps, and anything after an abort, are left out.
    Params come from `engine.step_bindings`. A param bound to a saved variable is emitted as
    `{"saved": "<name>"}`, and `SAVES` maps the action that reads it to that name, so the
    script uses the value stock SQLite returned and not the one bsqlite returned.
  - Create a temporary directory (tempfile.TemporaryDirectory) and DB file; one setup
    connection with `isolation_level=None`: `PRAGMA journal_mode=WAL`, `executescript`
    schema then data if non-empty; close. Open two stock connections with
    `sqlite3.connect(path, isolation_level=None, timeout=0.0)`, and
    `PRAGMA busy_timeout=0`, and set `PRAGMA foreign_keys` on every connection from the
    scenario; execute actions in order (`conn.execute(sql, params)`; fetch
    rows when `cursor.description is not None` to consume SELECTs). Execute every action
    in the plan (guards were resolved during exploration; shrunk plan contains only
    executed actions; skipped actions were removed).
  - Close both action connections. Then open a fresh read connection and evaluate
    invariants. On `sqlite3.Error` anywhere: print a line starting
    `BLOODWITNESS_REPRO_ERROR:` with the error and `sys.exit(2)` (not a violation).
  - For each failed invariant print exactly one line:
    `BLOODWITNESS_REPRO: invariant <id> violated sqlite=<sqlite3.sqlite_version> got=<...>
    expected=<...>` (single line, keep details simple). If any invariant fails, print all
    failed-marker lines and `sys.exit(1)`. If none fail, print
    `BLOODWITNESS_REPRO: no violation scenario=<name> sqlite=<version>` and exit 0.
  - For a stale-snapshot finding (`expected_ids` contains `sqlite_busy_snapshot`),
    `STALE_ABORT_AT` is the index of the last action. If that action fails with extended
    code 517 (`SQLITE_BUSY_SNAPSHOT`), or with code 5 (`SQLITE_BUSY`) inside a transaction
    that fails immediately under `PRAGMA busy_timeout=100` (< 50ms, distinguishing a
    read-upgrade abort from a lock wait), print the marker line with id
    `sqlite_busy_snapshot`, `got=SQLITE_BUSY_SNAPSHOT expected=ok`, and exit 1. Python
    before 3.11 does not expose the code, so there the script accepts the message
    `database is locked`.
  - If `expected_ids` is non-empty, the Python script still checks all invariants, but
    the stock verifier requires one of the expected ids to appear violated. (Marker format
    must let the verifier check both marker and id.)
  - No network, no third-party modules, no shell, deterministic output.
- `stock_verify(source, probe_path, expected_invariant, python_exe) -> StockResult needs {
  std.sys.Fs, std.sys.Process } fails { model.Error }`:
  write `source` to `probe_path` (convert Fs errors), run `python_exe -I -B probe_path`
  via `std.sys.Process.run_status` with a bounded timeout (e.g. 10 s) and captured output.
  `StockResult { verified, exit_code, sqlite_version, marker, detail }`: verified iff exit
  code is exactly 1, stdout contains `BLOODWITNESS_REPRO: invariant <expected_invariant>
  violated`, and `sqlite=` version token can be extracted (or still verified with version
  `"unknown"` if marker matched). `exit_code = -1` for non-code exits. `marker` =
  first line containing `BLOODWITNESS_REPRO:`. `detail` includes concise stdout/stderr.
  Missing python binary/spawn failure is a `model.Error` with clear message "cannot run
  Python ...; install Python 3 or pass --python".
- HARD RULE: CLI only reports a finding when `stock_verify.verified` is true.

## 5. CLI, init, reports (`src/init.blood`, `src/report.blood`, `src/main.blood`)

`bloodwitness 0.1.0` usage:

```
bloodwitness check <scenario.toml> [--json] [--max-schedules N] [--repro PATH] [--python EXE]
bloodwitness replay <scenario.toml> <token> [--json] [--repro PATH] [--python EXE]
bloodwitness init [<trace.txt|trace.json>] [--schema PATH] [--data PATH] [-o PATH] [--name NAME]
bloodwitness --help | -h | --version | -V
```

No interactive prompts; all flags parse anywhere after the subcommand; `--` ends flags.
Default repro path: `repro.py` in current working directory. `--python` default:
`BLOODWITNESS_PYTHON` env var if set, else `python3`. `--max-schedules` must be a positive
integer. Unknown flags/commands/missing args → stderr diagnostic + exit 2.

Exit codes:
- `0`: clean (no finding in explored bounded schedules), regardless of bounded flag (text
  and JSON clearly say BOUNDED when cap hit). Also `stale_aborts`: no invariant violation,
  but SQLite aborted transactions in some schedules.
- `1`: verified finding (check) or reproduced token (replay), only after stock verification.
- `2`: usage error, scenario/parse/IO/runtime/unsupported SQL error, serial-oracle
  scenario/invariant bug, or a candidate that did not reproduce on stock SQLite
  (unverified — never reported as a finding).

`check` pipeline in main:
1. parse args; load scenario with `scenario.load` (host Fs).
2. build template + explore (all scratch DB work inside `provide { std.sys.MemFs }`; the
   template + evaluation need Fs; call `explore.run_check` there; report carries no live
   handles). Scenario parsing can happen on host Fs before/after.
3. If `report.serial_failures` non-empty: status `"serial_bug"`; print text/JSON; exit 2.
4. If finding exists: get violated ids (at least the first `invariant_id`), emit Python
   with `repro.emit_python`. Ensure `.blood` dir exists, probe path `.blood/verify.py`
   (overwrite each run). Call `repro.stock_verify(source, ".blood/verify.py", first_id,
   python_exe)`. If verified: write source to the repro output path (create parent dir if
   needed; `Fs.write` takes bytes), status `"finding"`, exit 1. If not verified: status
   `"unverified"`, do NOT write/overwrite the final repro path with a false repro, print
   a clear divergence message (and JSON), exit 2. (The probe file may remain under
   `.blood/` for debugging.)
5. If no finding: status `"stale_aborts"` if `stale_snapshots > 0` and the policy is not
   `retry`, else `"bounded_clean"` if `report.bounded`, else `"clean"`; exit 0. The
   `stale_aborts` text report says how many schedules aborted, how to fix it, and how to set
   the policy; it says BOUNDED when the cap was hit, and JSON has `exploration.bounded`.
6. While the scenario still has what `init` left to replace (the invariant `placeholder` with
   `SELECT 0`, or `"TODO"` step params), `check` prints a warning on stderr that the result says
   nothing about the application. Status, stdout, and exit code do not change.
7. `--json`: stdout must be a single valid JSON object and nothing else (diagnostics on
   stderr only). Without `--json`: readable report on stdout; usage/errors on stderr.

`replay` pipeline:
1. load scenario, parse token with `repro.parse_token`, validate each action (conn < 2,
   step < template step count) and plan non-empty; error exit 2 otherwise.
2. inside MemFs `provide`: build template and `engine.evaluate_plan(... run_id 0)`. If not
   Completed or no violations: print "token did not reproduce a violation" (JSON status
   `"not_reproduced"`, `reproduced:false`), exit 2. If violations: emit Python for the plan,
   stock verify; if verified: write repro to path (default `repro.py`), print replay report,
   exit 1; if unverified: exit 2. JSON includes token, plan, output, stock fields,
   reproduced true/false.
   `replay` exit 1 when reproduced mirrors `check` and `repro.py` (nonzero when bug present).
   With `on_stale_snapshot = "fail"`, a plan that ends in a stale-snapshot abort counts as
   reproduced, with the `sqlite_busy_snapshot` violation. Under the other policies it does not.
3. Replay should not rerun serial oracle/explorer/shrink; exact plan only.

`check` text report should include: tool/version/engine line, scenario name/description,
templates × instances count, steps, invariant count; serial oracle summary; "explored N of
M interleavings (depth d, max_schedules L)" + bounded/exhaustive-within-model wording
(avoid unqualified "exhaustive"); lock-waits folded, stale snapshots, tx failures, failing
schedules; shrink summary; finding block with invariant id, violated values, minimal plan
numbered steps (instance name, step id, SQL, value), stock verification + SQLite version,
repro path, replay token + exact replay command; clear clean/bounded/serial/unverified
messages. JSON schema fields (at minimum):
`tool`, `version`, `scenario` {name,path,description}, `status`, `model` {engine, journal_mode:"wal",
instances:2, busy_timeout_ms:0, foreign_keys, lock_wait_policy:"folded_to_post_commit_order",
on_stale_snapshot},
`exploration` {schedules_explored, schedules_total, max_schedules, depth, max_depth, bounded,
completed_schedules, lock_waits, stale_snapshots, tx_failures, failing_schedules, single_instance_tested,
serial_orders_tested, serial_failures:[{order, violations:[{id,got,expected}]}]},
`finding` (object or null) with invariant_id, description, actions, minimal_schedule
[{conn, instance, step, step_id, sql, status, value}], violations [{id,description,got,expected}],
shrink {initial_actions, final_actions, replays}, `repro` {path, stock_verified,
stock_sqlite_version, marker} or null, `replay_token` (string or null), `timing`
{elapsed_ms, schedules_per_sec}. Only `status == "finding"` (stock-verified) may populate
`finding`, `repro`, or `replay_token`; for `status == "unverified"` all three are `null`
(and for `clean`/`bounded_clean`/`stale_aborts`/`serial_bug` as well), so no JSON consumer can mistake a
rejected candidate for a reported finding. Text mode may still show the rejected
candidate under an explicit `CANDIDATE VIOLATION (UNVERIFIED - not reported as a finding)`
heading. For error output under `--json`:
`{"tool":"bloodwitness","version":"0.1.0","status":"error","error":{"kind":"...","message":"..."}}`.
JSON escaping must be correct (backslash, quote, control chars, newlines).

`init`: `initcmd.render(input) -> str fails { model.Error }` writes a scenario TOML template
from `Input { trace, schema, data, name }`. Main reads the files. The CLI needs a trace or
`--schema`; either can be used without the other.

- `--schema PATH` and `--data PATH` are SQL files that become the scenario's `schema` and `data`
  unchanged, except that CRLF becomes LF and surrounding blank space is dropped. They are
  written as a TOML multi-line literal (`'''`), or as an escaped string if the SQL contains
  `'''` or control characters. An empty file is an error. Without them, `schema` and `data` are
  placeholders commented `-- TODO`.
- After writing the output, main loads an embedded schema and data in the engine (MemFs). If
  that fails, it prints a warning with the engine's error on stderr. The output is kept and the
  exit code stays 0, because that file is what the user has to edit.
- `[connection]` is always written. `foreign_keys` is `false`, or the value that
  `PRAGMA foreign_keys` has in the schema or else the data.
- Without a trace there is one template `tx` with the placeholder step `SELECT 1`, used by the
  instances `T1` and `T2`.
- When `--schema` contains `CREATE TABLE` statements, `init` lists up to 12 tables (with up to
  12 column names each, skipping table-level constraints) in a `# Tables found in schema:`
  comment block, and adds commented starter `INSERT INTO` lines for up to 3 tables when
  `--data` is omitted.
- **The output always parses with `scenario.parse`.** Input for which that is impossible, such
  as a statement with named placeholders, is an error (exit 2), and nothing is written.

Text trace format: one statement per line;
optional connection/transaction label `T1:` / `T2:` (`A:`, `B:`, `conn1:`, `conn2:` and similar
work too; a line without a label belongs to `T1`). Lines whose trimmed text starts with `--` or
`#` are comments; blank lines ignored. JSON trace format (detected by first non-space char `[`
or `{`): either an array of objects `[{"tx":"T1","sql":"..."}, ...]` (also accept keys `conn` or
`t` and `stmt`/`statement`) or `{"statements":[...]}`. Error on empty trace or malformed
JSON/entry. Infer templates: group statements by label in first-seen order; if only one label
(or no labels) exists, emit one template (name `"tx"`) used by both instances; if two+ labels,
emit one template per label (sanitized name e.g. `t1`, `t2`) and one matching instance each.
The instances of the third and later labels are commented out, because a scenario has exactly
two. If exactly two labels have identical ordered SQL, merge into one template with two
instances. Preserve statement order, strip surrounding whitespace. Each step
gets `id = "s0"`, `id = "s1"`, ...; no guards/saves. A step with `?` placeholders gets `params`
with one `"TODO"` for each. Invariants: always include one active trivial placeholder
`id = "placeholder"`, `sql = "SELECT 0"`, `expected = 0`, description explaining it must
be replaced, plus commented examples for duplicate check / value non-negative / balance
preserved / stored total matches its rows. `[limits]` defaults written explicitly. TOML string
quoting must escape backslashes/quotes/newlines correctly. Main handles `-o PATH` (create
parent dirs if needed) and stdout otherwise, `--name NAME` override; default name derived
from the trace filename stem, or the schema's without a trace (lowercase alnum/underscore;
fallback `trace`).

## 6. Ownership map for parallel agents

Base (already in repo): `package.blood`, `package.lock`, `src/model.blood`,
`examples/booking.toml`, `examples/booking_fixed.toml`, `docs/DESIGN.md`, stub files.

| agent | owns | do not touch |
|---|---|---|
| scenario | `src/scenario.blood`, `src/scenario_tests.blood` | other modules |
| engine | `src/engine.blood`, `src/engine_tests.blood` | other modules |
| explore | `src/explore.blood`, `src/explore_tests.blood` | other modules |
| repro | `src/repro.blood`, `src/repro_tests.blood` | other modules |
| cli | `src/report.blood`, `src/main.blood`, `src/report_tests.blood`, maybe `src/main_tests.blood` | other modules |
| init | `src/init.blood`, `src/init_tests.blood`, `templates/invariants/*.toml` | other modules |
| examples | `examples/*.toml` (all except canonical booking pair unless fixing a clear bug), `tests/host/*`, `scripts/demo.sh` | `src/` |
| probe | `docs/BSQLITE-NOTES.md`, `tests/host/probe_*` | `src/` |
| docs | `README.md`, `AGENTS.md`, `skills/bloodwitness/SKILL.md`, `.github/workflows/ci.yml` | `src/` |
| verifier | `docs/VERIFICATION.md`, `tests/host/test_verify_*` | `src/` |

Agents must work only in their assigned git worktree and edit only owned files. If a
contract change is needed in base/model, note it in the commit message/report rather than
editing outside ownership (orchestrator integrates). Stub modules exist so each file can
be checked individually as long as signatures used by other agents match this contract.
Tests live in sibling `*_tests.blood` files, namespace matching, and use `provide {
std.sys.MemFs }` where DB/Fs is needed. Run `blood check` and `blood test <file>` on owned
targets; full integration is done by the orchestrator.

Install the pinned toolchain as described in `README.md` and put `$HOME/.blood/bin` on `PATH`.
Never modify anything outside the assigned worktree. Use `git add` + `git commit` in the
worktree with a clear message.
