# bloodwitness v0.1 — Independent Verification Plan, Contract Checklist & Adversarial Catalogue

**Author:** independent verifier subagent (worktree `/tmp/opencode/sqlwitness-dev/wt/verifier`, branch `agent/verifier`)  
**Date:** 2026-12-23  
**Contract:** `docs/DESIGN.md` (all sections), `examples/booking.toml`, `examples/booking_fixed.toml`, `src/model.blood`, `package.blood`, plus the v0.1 start-prompt requirements.

> **EXECUTION STATUS: PENDING — BINARY ABSENT IN THIS WORKTREE.**
>
> At authoring time the modules were still being implemented in parallel and no
> built `./bloodwitness` binary existed in the verifier worktree. **No product
> check in this document has been executed and no pass/fail result has been
> invented.** The only command executed against the verification artifacts was
> `python3 -m py_compile tests/host/test_verify_bloodwitness.py`, which succeeded
> (syntax only). Every checklist row below is therefore **PENDING until the
> integrated binary exists**; the orchestrator must update the status columns
> with real evidence after running the harness and the manual audits.

**Owned artifacts:** `docs/VERIFICATION.md`, `tests/host/test_verify_bloodwitness.py`.  
Nothing outside these files (and optional `tests/host/test_verify_*` helpers) was modified.

---

## 0. How to run the verification after integration

```sh
# From the integrated worktree root:
export HOME=/tmp/opencode/blood-spike/home
export PATH=/tmp/opencode/blood-spike/home/.blood/bin:$PATH

blood check
blood lint
blood test
blood build --release                     # produces ./bloodwitness

# Host verification harness (stdlib only, no network, temp dirs under /tmp/opencode):
python3 tests/host/test_verify_bloodwitness.py
# or point at a binary elsewhere:
BLOODWITNESS_BIN=/path/to/bloodwitness python3 tests/host/test_verify_bloodwitness.py

# Optional ~10 s stock-verifier timeout check:
BLOODWITNESS_RUN_SLOW=1 python3 tests/host/test_verify_bloodwitness.py
```

Harness behavior:

- Exits **0** if all executed checks pass (skips are reported but do not fail).
- Exits **1** if any check fails, printing a clear PASS/FAIL/SKIP summary and the failing check names.
- Exits **2** if the binary is missing or not executable (so an early run can never look like a pass).
- Every subprocess has a timeout; all output scenarios/probes/repros are written under fresh
  temporary directories, never to the repository. The harness does not modify `src/`, `examples/`,
  or docs.
- Conditional checks skip with an explicit notice when optional merged files are absent
  (`examples/stale_snapshot.toml`, `examples/oversell*` / `ledger*` / `job_queue*`, `README.md`).
  Skips are **not** passes for those items; the orchestrator must re-run after the corresponding
  agents merge and record the result.

**Status legend used in the tables below**

| Status | Meaning |
|---|---|
| `PENDING` | Not yet executable/executed (current state for every row: pending until binary exists). |
| `PASS` | Executed and met the stated pass criterion; record command/date/commit/evidence in §6. |
| `FAIL` | Executed and violated the contract; record exact output and open a defect. |
| `SKIP` | Not executed because an optional input is absent; record why and re-check after merge. |
| `MANUAL` | Requires human/source inspection (cannot be fully asserted by the black-box harness). |

**Harness check names** referenced in the tables are the registered check functions in
`tests/host/test_verify_bloodwitness.py` (27 checks; see §7 for the index).

---

## 1. Contract checklist

Every row is a concrete pass/fail obligation derived from `docs/DESIGN.md` and the v0.1
requirements. Each maps to a harness check and/or a manual inspection.

### 1.1 Scenario format & validation (`src/scenario.blood`, DESIGN §1)

| ID | Contract requirement | Concrete pass/fail check | Harness / method | Status |
|---|---|---|---|---|
| SCN-01 | `version` is required integer and must be `1`. | Missing, string-typed, or `version = 2` scenario exits 2 with stderr diagnostic; no stdout report; no repro written. | `scenario_defaults_and_validation_matrix` (`version_missing`, `version_string`, `version_2`, `version_2_json`) | PENDING |
| SCN-02 | `name` required non-empty string; `description` optional default `""`. | Empty/missing/non-string name rejected exit 2; omitted description appears as `""` in JSON `scenario.description`. | `scenario_defaults_and_validation_matrix` (`name_*`, `defaults`) | PENDING |
| SCN-03 | Allowed top-level keys only: `version`, `name`, `description`, `schema`, `data`, `templates`, `instances`, `invariants`, `limits`; unknown top-level keys rejected to catch typos. | `bogus = 1` rejected exit 2 with error naming/indicating the key; JSON error envelope valid. | `scenario_defaults_and_validation_matrix` (`unknown_top_key`, `unknown_top_key_json`) | PENDING |
| SCN-04 | `schema` required string (may be empty only if no table is referenced); `data` optional default `""`; DDL/seed executed once on a fresh WAL DB. | Missing/non-string schema rejected; empty schema with table-free `SELECT` works; schema/data execute in order (seed visible to invariants); schema and data SQL errors are diagnosed with stage. | `scenario_defaults_and_validation_matrix` (`schema_*`, `data_not_string`, `defaults`), `unsupported_sql_diagnostics` | PENDING |
| SCN-05 | `[[templates]]` required; template `name` unique/non-empty; `steps` 1..=(12 or 16, see §5) with at most 16; step `id` optional default `s<n>` 0-based; duplicate step ids tolerated (nice, not required). | Missing/empty steps or 17-step template rejected; duplicate/empty/missing template names rejected; 0-step rejected. | `scenario_defaults_and_validation_matrix` (`template_*`, `templates_missing`, `duplicate_template_names`) | PENDING |
| SCN-06 | Step `sql` required non-empty, exactly one SQLite statement; trailing `;` allowed; internal `;` outside string literals rejected with clear diagnostic including template/step context. | Trailing-semicolon SQL runs; `SELECT 'a;b?c'` runs (literal `;` allowed); `SELECT 1; SELECT 2` rejected exit 2 with step/statement diagnostic. | `sql_classification_forms_and_save_errors`, `scenario_defaults_and_validation_matrix` (`step_*sql`, `step_internal_semicolon`) | PENDING |
| SCN-07 | `when = { var, op, value }` guard: `op` in `eq/ne/lt/le/gt/ge`, default `eq`; `value` i64; compares saved integer variable; undefined variable makes guard false. | All six ops + default behave correctly both false (skipped) and true (executes); undefined var skipped; invalid op/missing var/missing value/float value/wrong type rejected exit 2. | `guard_operators_and_undefined_vars`, `scenario_defaults_and_validation_matrix` (`step_guard_*`, `step_invalid_guard_op`) | PENDING |
| SCN-08 | `save` only on row-returning steps (`SELECT`/`WITH`/`VALUES`); stores first cell of first row as i64; non-integer/NULL/no-row is clear runtime scenario error; vars per-instance; `INSERT ... RETURNING` executed with exec (no capture), save rejected/errors. **AGENTS.md update:** `PRAGMA` steps execute with `exec` (rows discarded), so save on PRAGMA is rejected; DESIGN §2 wording "PRAGMA row-returning if it produces rows" diverges (see §5 item 7). | `WITH`/`VALUES` saves usable by guards; `PRAGMA user_version` runs clean without save and save-on-PRAGMA rejected exit 2; `INSERT ... RETURNING` without save succeeds; `save` on `INSERT` rejected exit 2; `SELECT NULL`, `SELECT 'abc'`, `SELECT 1 WHERE 0` with `save` all exit 2 with clear diagnostic naming step/variable context. | `sql_classification_forms_and_save_errors` | PENDING |
| SCN-09 | `[[instances]]` required exactly 2; unique non-empty names; `template` references declared template; `params` optional default `[]`, values int/str/null; only positional `?`; bind first `k` params; fewer params than placeholders is validation error; zero placeholders means no binding exec with unused params; `?NNN`/named out of scope. | Message-specific exactly-2 check (`found 1`, `found 3`); duplicate/empty/missing instance names rejected; unknown template ref rejected; bad param types rejected; fewer params rejected; binding first k works with extra params and zero-placeholder step does not bind; string/int params reach SQL correctly. | `scenario_defaults_and_validation_matrix` (`instances_*`, `instance_*`, `params_*`, `fewer_params_*`), `sql_classification_forms_and_save_errors` (`params binding`) | PENDING |
| SCN-10 | `[[invariants]]` required at least 1; unique non-empty `id`; optional `description` default `""`; single row-returning `sql`; scalar (`kind` absent or `"scalar"`) requires `expected` int/str/null and compares first cell of first row only; reject floats/bools; `kind="empty"` requires `expected` absent and violates on non-empty result; other kinds error; query errors fatal naming invariant. | Correct/wrong string scalar values; empty kind clean and violating; scalar no-row is mismatch; multi-row scalar uses first cell only; invariant unknown kind/missing expected/empty-with-expected/bool/float rejected; duplicate/missing invariant ids rejected; invariant SQL error names invariant. | `invariant_forms_and_errors`, `scenario_defaults_and_validation_matrix` (`invariant_*`), | PENDING |
| SCN-11 | `[limits]` optional defaults `max_schedules=1000`, `max_depth=16`; `max_schedules > 0` capped at 100000; `max_depth` 2..=24; total steps over both instances ≤ `max_depth`, error reports steps found and limit to raise; unknown keys in limits rejected. | Defaults visible in JSON; `0`/negative `max_schedules`, `max_depth` 1/25, wrong type, unknown limit key rejected; 3+3 steps with `max_depth=4` rejected with message containing `6` and `4`; override/scenario values above 100000 clamp to 100000 in report. | `scenario_defaults_and_validation_matrix` (`limits_*`, `total_steps_*`), `bounded_truncation` (`cli cap 100000`, `scenario cap 100000`) | PENDING |
| SCN-12 | Unknown keys inside templates, steps, instances, invariants, limits rejected. | `wat = 1` in each nested table rejected exit 2. | `scenario_defaults_and_validation_matrix` (`unknown_*_key`) | PENDING |
| SCN-13 | Validation messages specific, e.g. `scenario: [[instances]] must contain exactly 2 entries (found 1)`, include template/step context for SQL restrictions. | Instance-count error text contains `exactly 2`; internal semicolon error contains step/template context and semicolon/statement text; data/schema/step runtime errors include stage/instance/step id/error text. | `scenario_defaults_and_validation_matrix`, `sql_classification_forms_and_save_errors`, `unsupported_sql_diagnostics` | PENDING |
| SCN-14 | Unsupported SQL diagnosed at setup/execution time, never skipped silently. | Invalid schema/data/step SQL exits 2 with diagnostic and JSON error envelope; never clean; includes sqlite error text and (for step) instance + step id. | `unsupported_sql_diagnostics` | PENDING |
| SCN-15 | Canonical `booking.toml` and `booking_fixed.toml` parse and yield the documented schedule counts. | Expected values in §2; harness asserts exact exploration/finding fields. | `booking_check_finding_json`, `booking_fixed_clean` | PENDING |

### 1.2 Engine semantics, serial oracle, Busy classification (`src/engine.blood`, `src/explore.blood`, DESIGN §2–3)

| ID | Contract requirement | Concrete pass/fail check | Harness / method | Status |
|---|---|---|---|---|
| ENG-01 | `create_template` builds `/bw-template.db` in ambient Fs via `Database.open_writer("/bw-template.db", "/")`, sets `PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;`, executes non-empty `schema_sql` then `data_sql`; **AGENTS.md update:** runs `PRAGMA wal_checkpoint(TRUNCATE)` before closing (bsqlite `Database.close` does not checkpoint) so returned main-file bytes are self-contained; SQLite errors become `model.Error` with stage `schema`/`data` and `bsqlite.error_text`; close writer and return main file bytes via `Fs.read`; Fs read errors converted. | Schema/data seed visible to invariants (all schedules see seed); schema/data SQL errors exit 2 naming stage and sqlite error text; no host-fs `/bw-template.db` created (MemFs used from CLI); template works across repeated evaluations (checkpointed bytes self-contained). | `unsupported_sql_diagnostics`, `invariant_forms_and_errors` (string seed), `cwd_independence_and_scratch_cleanliness`; source review (MANUAL) | PENDING |
| ENG-02 | `evaluate_plan` writes `/bw-run-<run_id>.db`, opens two writer connections with `busy_timeout=0` and scratch `"/"`, executes plan actions in order using each conn's template/params/saved vars; closes both connections on every path, no leaked linear handles. | Repeated checks complete without hang/handle leak; scratch files never appear in host cwd/tree/root; source review for all return paths closing connections. | `booking_determinism`, `cwd_independence_and_scratch_cleanliness`; source review (MANUAL) | PENDING |
| ENG-03 | Step classification by leading keyword after whitespace/comments, case-insensitive: `SELECT`/`WITH`/`VALUES` row-returning; everything else (incl. `PRAGMA` per AGENTS.md update, rows discarded) non-row-returning exec; `INSERT ... RETURNING` exec no capture; `save` only on row-returning. | `-- leading comment\nSELECT ...` save works; `WITH`/`VALUES` saves work; `PRAGMA user_version` runs without capture and save-on-PRAGMA rejected; `INSERT ... RETURNING` no save runs; `save` on INSERT rejected; comments/quotes/multi-line SQL behave. | `sql_classification_forms_and_save_errors` | PENDING |
| ENG-04 | Per-connection transaction state tracks explicit `BEGIN`/`BEGIN DEFERRED/IMMEDIATE/EXCLUSIVE`; `has_read` set on row-returning success inside explicit tx; `has_write` set on non-row non-tx-control success inside explicit tx; `writer_conn` set by `BEGIN IMMEDIATE/EXCLUSIVE` or write inside explicit tx and cleared on commit/rollback. | Empty `BEGIN; COMMIT` clean; stale-snapshot fixture classifies stale; booking_fixed `BEGIN IMMEDIATE` produces 68 folded lock waits and 2 completed; source review for rollback/commit clearing. | `transaction_edge_cases`, `constraint_and_stale_are_not_findings` (`stale`), `booking_fixed_clean`; source review (MANUAL) | PENDING |
| ENG-05 | `.Busy` classification: other conn holds `writer_conn` → `LockWait` (no wait/retry in engine); else inside explicit tx with `has_read && !has_write` and write/`COMMIT` → best-effort `ROLLBACK` + `StaleSnapshot`; otherwise `LockWait` (e.g. untracked contended `BEGIN IMMEDIATE`/autocommit busy). | booking_fixed counts 68 `lock_waits`; stale fixture counts ≥1 `stale_snapshots`; lock wait stale/tx candidates never produce findings. | `booking_fixed_clean`, `constraint_and_stale_are_not_findings` (`stale`) | PENDING |
| ENG-06 | `.Constraint` → `TxFailed` with concise reason + best-effort rollback; any other bsqlite error (`.Sql`, `.Unsupported`, `.Usage`, `.Transaction`, `.Io`, `.Corrupt`, `.Mismatch`, `.IntegerOverflow`, `.ResourceLimit`, `.NotFound`, ...) is fatal `model.Error` naming instance, step id and `bsqlite.error_text`; never skip unsupported SQL. | Guarded UNIQUE race clean exit 0 with `tx_failures >= 1`, no finding; stacked BEGIN, COMMIT-without-BEGIN, schema/data/step SQL errors exit 2 with error envelope/diagnostics (not serial/clean). | `constraint_and_stale_are_not_findings` (`constraint`), `transaction_edge_cases`, `unsupported_sql_diagnostics` | PENDING |
| ENG-07 | Guard false skips SQL and appends TraceEvent `"skipped"`; continuation; on success TraceEvent `"ok"` with value summary (`"0"` scalar, `"rows=N"`, `"changes=N"`, `"ok"`); updates saved vars/flags. | Undefined/false guards skip invalid SQL without error; true guards execute it; minimal schedule entries have `status:"ok"` and non-empty `value`; skipped actions absent from shrunk plan. | `guard_operators_and_undefined_vars`, `booking_check_finding_json`, `sql_classification_forms_and_save_errors` | PENDING |
| ENG-08 | LockWait/StaleSnapshot/TxFailed return immediately with trace and matching event; invariants not evaluated. | Constraint race invariant (expected 1) never reports violation despite interleaving tx failure; stale fixture invariant holds; stale/constraint/tx counters not failing schedules. | `constraint_and_stale_are_not_findings` | PENDING |
| ENG-09 | If either connection still in transaction after all actions: rollback both, return `TxFailed` reason `"uncommitted transaction at end of schedule"`; never evaluate invariants on uncommitted state; else close writers, open fresh read conn, evaluate **all** invariants, close; `Completed` carries only failed invariants. | Open transaction scenario is serial_bug exit 2 (single-instance oracle fails); replay of booking_fixed token omitting final COMMIT is `not_reproduced` exit 2; invariant SQL error is fatal naming invariant. | `serial_oracle_fixtures` (`uncommitted`), `replay_pipeline_and_token_tampering` (uncommitted token), `invariant_forms_and_errors` | PENDING |
| ENG-10 | Invariant result formatting: empty kind violation `got "N rows"`, `expected "0 rows"`; scalar compares i64/str/null to expected; concise got/expected strings (int decimal, string, `"NULL"`); scalar no-row mismatch; query errors fatal naming invariant. | String wrong value violation got mentions value/expected mentions expected; empty violation got `rows`/expected `0 rows`; scalar no-row serial_bug; multi-row first cell clean; query error names invariant. | `invariant_forms_and_errors` | PENDING |
| EXP-01 | Limits resolution: `--max-schedules` override if `Some(n>0)` else scenario limit, apply 100000 cap consistently; `depth` = total steps across both instances. | Overrides change `max_schedules`/exploration; huge CLI and scenario limits report cap 100000; `depth` 4/8 on canonical examples; defaults 1000/16. | `bounded_truncation`, `booking_check_finding_json`, `booking_fixed_clean`, `scenario_defaults_and_validation_matrix` | PENDING |
| EXP-02 | Build template once via `create_template`; every evaluation fresh DB with unique `run_id` local counter starting at 0. | Deterministic repeated runs; no cross-schedule contamination; source review for counter/no reuse (MANUAL). | `booking_determinism`, `booking_fixed_clean`; source review (MANUAL) | PENDING |
| EXP-03 | Serial oracle: single-instance replay for each instance alone on conn 0 fresh DB; failures (not Completed or violations) recorded `SerialFailure` order `"single:<instance name>"` with synthetic id `serial` for non-completed/errors; serial orders `[0,1]` and `[1,0]` fresh DB order `"serial:<name0>-><name1>"`; `single_instance_tested=2`, `serial_orders_tested=2`; any serial failure → populated `serial_failures`, no finding, zero schedules explored; CLI status `serial_bug`, exit 2. | Booking/fixed counts 2/2 and empty serial_failures; single-violation fixture → serial_bug exit 2, schedules_explored 0, single order, no probe/repro; order-only fixture → both serial order failures with no single failure; uncommitted tx → serial_bug. | `serial_oracle_fixtures`, `booking_check_finding_json`, `booking_fixed_clean` | PENDING |
| EXP-04 | Bounded interleavings: deterministic lexicographic masks `0..(1<<total)` with popcount `n0`, mapping documented in code (any consistent mapping permitted); stop at `max_schedules` evaluated candidates; `bounded=true` iff unenumerated remain; `schedules_explored` counts all evaluated incl lock/stale/tx; `schedules_total=C(total,n0)`; each candidate new run_id; counters `lock_waits`, `stale_snapshots`, `tx_failures`; Completed + violations increments `failing_schedules` and keeps first failing plan; lock/stale/tx not findings. | booking: 6 total, 6 explored, 4 failing, counters 0; fixed: 70 total, 70 explored, 68 lock waits, 0 failing; stale fixture stale≥1 failing 0; constraint tx≥1 failing 0; bounded caps explored<=max <total and bounded=true. | `booking_check_finding_json`, `booking_fixed_clean`, `bounded_truncation`, `constraint_and_stale_are_not_findings` | PENDING |
| EXP-05 | Shrink only when failing plan: greedy removal until a full pass removes nothing; accept iff replay is `Completed` with a violation whose id equals current best's first violation id (not merely any violation); count every replay in `shrink_replays` (not initial exploration); open-tx guard prevents shrinking away COMMIT; undefined-guard-false prevents shrinking away reads feeding skips; fields `initial_actions`, `final_actions`, trace/violations from final best, `invariant_id`, description from invariant, `replay_token`; `finding=None` when no failing candidate. | Booking finding: initial_actions=4, final_actions=4, replays≥4 (expected 4 per AGENTS DoD), all 4 check/insert actions present with per-conn order/both checks before inserts; token encodes equal plan; clean fixed has finding null. | `booking_check_finding_json`, `booking_fixed_clean`; source review for same-id acceptance and restart scan (MANUAL) | PENDING |
| EXP-06 | Timing measured wall ns around serial oracle + exploration + shrink using clock; `elapsed_ns` in report; JSON `timing` has `elapsed_ms` and `schedules_per_sec`. | Timing fields present, non-negative numeric; not compared for determinism. | `booking_check_finding_json`; source review (MANUAL) | PENDING |

### 1.3 Repro emitter, token, stock verifier, hard rule (`src/repro.blood`, DESIGN §4)

| ID | Contract requirement | Concrete pass/fail check | Harness / method | Status |
|---|---|---|---|---|
| RPR-01 | `replay_token(plan)` format `bw1:<count>:<conn>.<step>,...`; empty → `bw1:0:`; deterministic. | Booking token has 4 actions matching minimal schedule, regex/count/pairs valid, stable across two runs; text report token parses. | `booking_check_finding_json`, `booking_determinism`, `booking_text_report`, `replay_pipeline_and_token_tampering` | PENDING |
| RPR-02 | `parse_token` strict: prefix `bw1:`, count, two decimal ints per comma pair, no trailing garbage; clear errors; does not validate scenario (caller validates conn 0..1, step < template length, non-empty plan). | Matrix rejects bad prefix/count/negative/non-int/trailing comma/trailing garbage/dot/space/empty/out-of-range conn/out-of-range step/empty plan with exit 2 and error JSON; no sentinel overwrite. | `replay_pipeline_and_token_tampering` (`replay token matrix`), `usage_and_flag_errors` | PENDING |
| RPR-03 | `emit_python(s, plan, expected_ids)`: pure/deterministic standalone Python 3 source; shebang `#!/usr/bin/env python3`; docstring notes generated by bloodwitness, scenario name, stdlib-only stock sqlite3; embeds schema/data, only executed plan actions with conn/sql/bound params by engine rule, invariants; temp dir DB; setup connection `isolation_level=None`, `PRAGMA journal_mode=WAL`, executescript schema then data, close; two `sqlite3.connect(..., isolation_level=None, timeout=0.0)` with `busy_timeout=0`; execute actions in order `conn.execute(sql, params)` and fetch rows when `cursor.description is not None`; execute every action; close both; fresh read connection evaluates invariants; `sqlite3.Error` anywhere → line starting `BLOODWITNESS_REPRO_ERROR:` + `sys.exit(2)`; failed invariant lines exactly once in format `BLOODWITNESS_REPRO: invariant <id> violated sqlite=<version> got=<...> expected=<...>`, print all failed lines, `sys.exit(1)`; clean line `BLOODWITNESS_REPRO: no violation scenario=<name> sqlite=<version>` exit 0; expected_ids still checks all invariants but stock verifier requires expected id; no network/third-party/shell; deterministic output. | Source inspection: shebang/docstring/AST valid/stdlib-only imports/no banned network/shell/FFI identifiers/uses tempfile+sqlite3+isolation_level=None+timeout=0+busy_timeout=0+journal_mode=WAL+executescript+markers+exit codes; params alice/bob, schema and data embedded; direct stock run in fresh cwd exits 1, exactly one marker line with host sqlite3 version, got=1 expected=0, no stderr/traceback/REPRO_ERROR, deterministic across `PYTHONHASHSEED`, leaves no cwd files; special-char scenario (unicode/quotes/backslashes/newlines) also emits/runs correctly; clean/no-violation branch manual (only reachable via direct emit unit test, not CLI path). | `booking_repro_source_and_direct_stock_run`, `repro_paths_and_no_overwrite`, `special_chars_toml_python_json_escaping`, `source_security_and_dependency_audit`; clean branch source review/Blood tests (MANUAL) | PENDING |
| RPR-04 | `stock_verify(source, probe_path, expected_invariant, python_exe)` needs Fs+Process; writes source to probe path (Fs errors converted); runs `python_exe -I -B probe_path` with bounded timeout ~10s captured; `StockResult { verified, exit_code, sqlite_version, marker, detail }`; verified iff exit code exactly 1, stdout contains `BLOODWITNESS_REPRO: invariant <expected> violated`, sqlite token extractable (or still verified with version `"unknown"` if marker matched); `exit_code=-1` non-code exits; `marker` first line containing `BLOODWITNESS_REPRO:`; detail concise stdout/stderr; missing python/spawn failure → `model.Error` clear `"cannot run Python ...; install Python 3 or pass --python"`. | `/bin/false` (exit 1, no marker) → unverified exit 2, no finding/repro, sentinel unchanged, probe exists with marker; fake scripts wrong id/no marker/exit 0/exit 2/stderr-only/REPRO_ERROR → unverified; correct marker exit 1 → verified, `--python` overrides `BLOODWITNESS_PYTHON`, args logged include `-I`, `-B`, `verify.py`; marker without sqlite token → verified with version `unknown`; missing interpreter path → exit 2 error envelope with `cannot run Python` and install/`--python` guidance; optional slow fake sleep validates bounded timeout/unverified. | `stock_verification_hard_rule`, `slow_stock_timeout` | PENDING |
| RPR-05 | **HARD RULE:** CLI reports a finding (check) or reproduced token (replay) and writes/keeps final repro only when `stock_verify.verified` is true; otherwise status `unverified` (check), no final repro overwrite, clear divergence message, exit 2; never report as finding. | `/bin/false` check JSON status `unverified`, `finding=null`, `repro=null`, sentinel unchanged; text mode clear divergence/unverified wording; replay `/bin/false` exit 2, `reproduced=false`, sentinel unchanged; fake marker wrong id etc never finding; clean/serial/parse errors never overwrite sentinel. | `stock_verification_hard_rule`, `repro_paths_and_no_overwrite` | PENDING |

### 1.4 CLI, UX, init, reports (`src/main.blood`, `src/report.blood`, `src/init.blood`, DESIGN §5)

| ID | Contract requirement | Concrete pass/fail check | Harness / method | Status |
|---|---|---|---|---|
| CLI-01 | Usage: `bloodwitness 0.1.0`; `check`, `replay`, `init`, `--help`/`-h`, `--version`/`-V`; flags parse anywhere after subcommand; `--` ends flags; no interactive prompts; defaults: repro path `repro.py` in cwd, Python `BLOODWITNESS_PYTHON` else `python3`; `--max-schedules` positive integer; unknown flags/commands/missing args → stderr diagnostic + exit 2. | Help flags exit 0 and document check/replay/init; version flags exit 0 report bloodwitness 0.1.0; no args exit 2 stderr; unknown command/flag/missing args/bad max-schedules/missing flag values exit 2 stderr; flags-before-positional works; `check -- -dash.toml` opens dash-named file; env override and `--python` precedence; init flags anywhere. | `help_and_version`, `usage_and_flag_errors`, `stock_verification_hard_rule`, `init_text_trace_and_roundtrip` | PENDING |
| CLI-02 | `check` pipeline: parse args; load scenario host Fs; build template + explore inside `provide { std.sys.MemFs }` (no host scratch); serial failures → status `serial_bug`, text/JSON, exit 2; finding → emit Python, ensure `.blood` dir, probe `.blood/verify.py` overwritten each run, stock verify; verified → write source to repro path creating parent dirs, status `finding`, exit 1; unverified → status `unverified`, do NOT write/overwrite final repro, clear divergence message + JSON, exit 2, probe may remain; clean → status `bounded_clean` if bounded else `clean`, exit 0. | Booking finding exit 1/status finding/repro+probe equal/nested parents; fixed clean exit 0/status clean/no probe needed/no repro creation; serial fixture exit 2/status serial_bug/no probe; unverified status/paths; bounded status bounded_clean; scratch never in cwd/scenario tree/root. | `booking_check_finding_json`, `booking_fixed_clean`, `bounded_truncation`, `serial_oracle_fixtures`, `stock_verification_hard_rule`, `repro_paths_and_no_overwrite`, `cwd_independence_and_scratch_cleanliness` | PENDING |
| CLI-03 | Exit codes: 0 clean (no finding in explored bounded schedules) regardless of bounded flag; 1 verified finding (check) or reproduced token (replay) only after stock verification; 2 usage/parse/IO/runtime/unsupported SQL/serial-oracle bug/unverified/not-reproduced. | Every fixture asserts exact exit code: booking finding 1, fixed clean 0, bounded 0, serial 2, malformed/unsupported/save/guard errors 2, `/bin/false` unverified 2, missing python 2, tampered token 2, not_reproduced 2, replay verified 1, help/version 0. | All checks | PENDING |
| CLI-04 | `--json`: stdout exactly one valid JSON object and nothing else (diagnostics stderr only); text mode readable report stdout, diagnostics/errors stderr; correct JSON escaping for backslash, quote, control chars, newlines. | Strict parser rejects trailing/prefix text; JSON parsed for booking/fixed/serial/errors/replay/bounded/init-check; special-char name/description with unicode, quotes, backslash, newline, tab round-trip exactly; error JSON with quote/backslash path parses. | `booking_check_finding_json`, `booking_fixed_clean`, `scenario_defaults_and_validation_matrix` (JSON cases), `special_chars_toml_python_json_escaping`, `replay_pipeline_and_token_tampering`, `stock_verification_hard_rule` | PENDING |
| CLI-05 | `check` text report content: tool/version/engine line; scenario name/description; templates × instances count; steps; invariant count; serial oracle summary; `explored N of M interleavings (depth d, max_schedules L)` + bounded/exhaustive-within-model wording (no unqualified exhaustive); lock-waits folded, stale snapshots, tx failures, failing schedules; shrink summary; finding block invariant id, violated values, minimal plan numbered steps (instance name, step id, SQL, value), stock verification + SQLite version, repro path, replay token + exact replay command; clear clean/bounded/serial/unverified messages. | Booking/fixed/bounded text outputs contain required elements; token and SQL/step names present; honesty audit passes; bounded text says bounded; unverified text divergence message; serial text mentions serial. | `booking_text_report`, `booking_fixed_clean`, `bounded_truncation`, `stock_verification_hard_rule`, `serial_oracle_fixtures`; manual wording review (MANUAL) | PENDING |
| CLI-06 | JSON schema minimum: `tool`, `version`, `scenario{name,path,description}`, `status`, `model{engine,journal_mode:"wal",instances:2,busy_timeout_ms:0,lock_wait_policy:"folded_to_post_commit_order"}`, `exploration{schedules_explored,schedules_total,max_schedules,depth,max_depth,bounded,lock_waits,stale_snapshots,tx_failures,failing_schedules,single_instance_tested,serial_orders_tested,serial_failures[{order,violations[{id,got,expected}]}]}`, `finding` object/null with `invariant_id`, `description`, `actions`, `minimal_schedule[{conn,instance,step,step_id,sql,status,value}]`, `violations[{id,description,got,expected}]`, `shrink{initial_actions,final_actions,replays}`, `repro{path,stock_verified,stock_sqlite_version,marker}` or null, `replay_token` string/null, `timing{elapsed_ms,schedules_per_sec}`; error JSON `{"tool":"bloodwitness","version":"0.1.0","status":"error","error":{"kind":"...","message":"..."}}`. | Booking/fixed/serial/replay JSON keys/types/values checked; error envelope checked for validation/unsupported/missing python/tokens; placement ambiguity for `repro`/`replay_token` noted in §5 (harness accepts top-level or inside finding on check, requires timing top-level). | `booking_check_finding_json`, `booking_fixed_clean`, `serial_oracle_fixtures`, `replay_pipeline_and_token_tampering`, `stock_verification_hard_rule`, validation matrix | PENDING |
| CLI-07 | `replay` pipeline: load scenario, parse token, validate conn<2, step<template steps, plan non-empty; inside MemFs provide build template and evaluate exact plan with run_id 0; not Completed or no violations → print `token did not reproduce a violation` (JSON status `not_reproduced`, `reproduced:false`), exit 2; violations → emit Python and stock verify; verified → write repro (default `repro.py` or `--repro`), print replay report, exit 1; unverified → exit 2; JSON includes token, plan, output, stock fields, reproduced true/false; replay must not rerun serial oracle/explorer/shrink. | Token success JSON/text, plan equals token, reproduced true, stock verified, repro written/default path; not-reproducing valid token `bw1:2:0.0,0.1` text/JSON `not_reproduced` exit 2; uncommitted token and lock-wait token `not_reproduced` exit 2; token errors exit 2 error JSON; replay `/bin/false` unverified exit 2 no overwrite; exact-plan-only verified by source review (MANUAL) + no serial/exploration counters in replay. | `replay_pipeline_and_token_tampering`, `stock_verification_hard_rule`; source review (MANUAL) | PENDING |
| CLI-08 | Repro path behavior: default `repro.py` cwd; `--repro PATH` creates parent dirs when writing; never overwrite on clean/unverified/serial/parse error; probe `.blood/verify.py` overwritten each run; CLI works from any CWD with scenario path passed; scratch DBs always MemFs (no `bw-template.db`/`bw-run-*` left behind anywhere). | Nested `--repro` created on finding; sentinel preserved on clean/serial/error/unverified; default `repro.py` in cwd; probe exists/equal to repro on finding and exists after unverified; scenario dir unchanged; no `bw-*`/`.db` files in cwd/temp tree/root; cwd independence. | `repro_paths_and_no_overwrite`, `cwd_independence_and_scratch_cleanliness`, `stock_verification_hard_rule` | PENDING |
| INIT-01 | `init` text trace: one statement per line; labels `T1:`/`T2:` (documented), unlabeled belongs to T1; lines whose trimmed text starts `--` or `#` are comments; blank lines ignored. | Text trace with comments/blanks/unlabeled/T1/T2 produces parseable scenario and runs clean; generated names t1/t2/tx as specified. | `init_text_trace_and_roundtrip` | PENDING |
| INIT-02 | `init` JSON trace: detected by first non-space char `[` or `{`; array of objects `{"tx","sql"}` (aliases `conn`/`t`, `stmt`/`statement`) or `{"statements":[...]}`; errors on empty/malformed JSON/entry/empty trace. | Array with aliases, object statements, leading whitespace/tab detection work; special unicode/quotes/backslash/newline round-trip; error matrix (empty text, comments-only, malformed, empty array, non-object entry, missing/non-string sql, statements wrong type/missing, empty label SQL, missing file) exits 2, stderr diagnostic, no output file. | `init_json_traces_and_errors`, `init_text_trace_and_roundtrip` | PENDING |
| INIT-03 | Template inference: group by label first-seen; one/no labels → one template `tx` used by both instances; two+ labels → template per label sanitized (`t1`,`t2`) + matching instance; exactly two labels identical SQL merge is nice-to-have; preserve statement order; strip surrounding whitespace; step ids `s0...`; no guards/saves; schema/data editable placeholders commented `-- TODO`; invariants placeholder `id="placeholder"`, `sql="SELECT 0"`, `expected=0`, description + commented examples for duplicate/non-negative/balance; limits written explicitly; output parses with `scenario.parse`; TOML quoting escapes backslashes/quotes/newlines; `-o` creates parent dirs/stdout otherwise; `--name NAME` override; default name filename stem lowercase alnum/underscore fallback `trace`. | Output content checks (version, template names, placeholder id/SQL/expected, TODO, duplicate/negative/balance, `[limits]` 1000/16, s0 ids) + generated output passes `check` clean; stdout vs `-o`; name override; filename stem sanitize/fallback; identical labels output parseable (merge is nice-to-have); text/JSON special chars quote/backslash/newline/unicode round-trip via check. | `init_text_trace_and_roundtrip`, `init_json_traces_and_errors` | PENDING |

### 1.5 Tests / finish gate (`TST`)

| ID | Requirement | Concrete pass/fail check | Harness / method | Status |
|---|---|---|---|---|
| TST-01 | All Blood modules type/ownership/capability check. | `blood check` exits 0 with no errors/warnings (AGENTS definition of done also `blood lint`). | Manual finish gate (orchestrator logs command/output in §6) | PENDING |
| TST-02 | Full Blood test suite passes (sibling `*_tests.blood`, native engine) and has real coverage. | `blood test` exits 0 (not 2/no matches); tests cover scenario validation, engine classification (`Completed`, `LockWait`, `StaleSnapshot`, `TxFailed`), serial oracle vs concurrency, bounded caps, shrink, token round-trips, emitted Python, init, report/JSON escaping, CLI args/exit codes. | Manual finish gate; review `src/*_tests.blood` and test output | PENDING |
| TST-03 | Release binary builds on pinned Blood 0.0.19 with no new deps. | `blood build --release` succeeds, produces `./bloodwitness`; `package.blood` toolchain 0.0.19, deps only toml+bsqlite. | Manual finish gate; `source_security_and_dependency_audit` | PENDING |
| TST-04 | Host Python tests pass against built binary. | `python3 tests/host/run_host_tests.py` exits 0 (if merged); this verification harness exits 0 (with skips explicitly recorded). | Manual finish gate + this harness | PENDING |
| TST-05 | Demo script works if present. | If `scripts/demo.sh` exists, runs cleanly and shows verified booking finding/fixed clean with stock repro; otherwise note absent. | Manual finish gate | PENDING |
| TST-06 | Finish hygiene: no deliberate placeholder outputs / invented numbers; no leftover scratch DBs, generated `repro.py`, or build artifacts committed as source; only owned files changed in each agent worktree; final integration committed. | `git status`/`git diff` review; grep for placeholder messages; run canonical examples and check `git status`; confirm `.gitignore` artifacts not tracked. | Manual finish gate + `cwd_independence_and_scratch_cleanliness` | PENDING |

### 1.6 Realism check (`REAL`)

| ID | Requirement | Concrete pass/fail check | Harness / method | Status |
|---|---|---|---|---|
| REAL-01 | Canonical `booking` scenario is a realistic check-then-insert race with verified stock repro and minimal 4-action schedule. | §2 exact values; repro direct run stock exit 1 marker; token shape; determinism. | `booking_check_finding_json`, `booking_repro_source_and_direct_stock_run`, `booking_text_report`, `booking_determinism` | PENDING |
| REAL-02 | Canonical `booking_fixed` uses `BEGIN IMMEDIATE` + `COMMIT` and is clean with folded lock waits. | §2 exact values: 70/68/2/0; exit 0; no finding; no repro; clean text. | `booking_fixed_clean` | PENDING |
| REAL-03 | Realism examples `oversell*`, `ledger*`, `job_queue*` (when merged) demonstrate real concurrency invariants (oversell/double-spend, ledger non-conservation/lost update, job double-claim), not toy hardcoding: each verified finding on stock SQLite, meaningful invariant id, minimal plan ≥2 actions, replay token round-trips, repro exits 1 marker. | Conditional runner: if absent skip with notice; when present each must exit 1 status finding, stock verified, non-empty invariant id, schedule≥2, token matches schedule, repro stock exit1 marker with sqlite version, replay exits1 reproduced true. | `realism_examples` (conditional) | PENDING |
| REAL-04 | `examples/stale_snapshot.toml` (when merged) demonstrates stale snapshot is counted but not a finding. | Conditional: check exits 0 clean/bounded_clean, finding null, stale_snapshots≥1, no repro. | `optional_stale_snapshot_example` (conditional) | PENDING |

### 1.7 Non-goals & security (`NG`, `SEC`)

| ID | Requirement | Concrete pass/fail check | Harness / method | Status |
|---|---|---|---|---|
| NG-01 | No network, crypto, TLS, JWT, or FFI in tool/dependencies; no new deps/caps beyond `toml` + `bsqlite` (caps `.Clock,.Fs,.Stdio`). | Source/dependency grep finds no forbidden std namespaces, URLs, extern/foreign, extra deps, or non-pinned toolchain; package.lock only toml/bsqlite at v0.0.19. | `source_security_and_dependency_audit`; source review (MANUAL) | PENDING |
| NG-02 | Emitted repro uses Python standard library stock `sqlite3` only, no shell/third-party/network, deterministic. | AST import check only stdlib; no banned modules/identifiers (`subprocess`, `socket`, `urllib`, `http`, `ssl`, `ctypes`, `os.system/popen`, etc.); direct execution from fresh cwd; deterministic stdout. | `inspect_repro_source`, `booking_repro_source_and_direct_stock_run` | PENDING |
| NG-03 | Deliberately two connections only; statement-level exploration over MemFs WAL; no waiting/retry inside engine; no "SQLite-faithful" or real scheduler claim. | Model JSON fields exact (instances 2, wal, busy_timeout_ms 0, folded policy); source review for 2 conns/no sleep; honesty audit. | `booking_check_finding_json`, `booking_fixed_clean`; source/honesty review (MANUAL) | PENDING |
| NG-04 | No proofs/exhaustiveness outside model; bounded run cannot imply all schedules checked; clean means only "no invariant violation in explored schedules". | Honesty audit across README/output/JSON/repro; bounded text clearly BOUNDED; unqualified exhaustive/proof/guaranteed/Jepsen/SQLite-faithful/all schedules/correct banned. | `assert_no_banned_overclaims` in multiple checks, `source_security_and_dependency_audit` README audit; manual wording review | PENDING |
| NG-05 | No host scratch DB files in CLI; all DB exploration in MemFs; only scenario input, `.blood/verify.py`, and verified repro path touch host Fs. | CWD/temp/scenario/root scans find no `bw-template.db`/`bw-run-*`; clean cwd no repro; finding only out path + `.blood/verify.py`. | `cwd_independence_and_scratch_cleanliness`, `booking_check_finding_json` | PENDING |
| NG-06 | v0.1 remains small/honest: no 3+ connections, no arbitrary SQLite server, no automatic schema/data inference beyond init placeholders; limitations documented in README. | Manual README/report review confirms limitations (bounded, two connections, statement-level, folded waits, stale not finding, stock verification requirement, not proof/Jepsen); no feature creep in CLI usage beyond spec. | Manual audit + README caveat audit | PENDING |

### 1.8 Honesty rules (`HON`)

| ID | Requirement | Concrete pass/fail check | Harness / method | Status |
|---|---|---|---|---|
| HON-01 | No banned overclaims in README, text reports, JSON strings, emitted repro: `proof`/`proves`, `exhaustive` (unqualified), `SQLite-faithful`, `Jepsen`, `guaranteed`, `all schedules`, `correct`/`correctness`; negated/qualified contexts allowed (e.g. "not a proof", "exhaustive within the two-connection model"). | Heuristic scan flags non-negated/unqualified occurrences; called on booking/fixed/bounded/serial/unverified JSON+text, replay JSON/text, emitted repro, init output check, README when present. | `assert_no_banned_overclaims` calls in harness; manual read of README/SKILL/report prose | PENDING |
| HON-02 | Required caveats present in README: bounded exploration, folded lock-wait policy, stale-snapshot handling, stock Python sqlite3 verification requirement, two-connection scope, explicit not-proof/not-exhaustive limitation. | Conditional README audit requires regex groups for all caveats; absent README prints notice (current base has none); re-run after docs merge. | `source_security_and_dependency_audit` (`README honesty/caveats`); manual README review | PENDING |
| HON-03 | Text and JSON clearly say **BOUNDED** when cap hit while exit stays 0; bounded wording does not overclaim exhaustive coverage. | Bounded fixed text contains bounded; JSON status `bounded_clean`, `bounded:true`; honesty scan passes. | `bounded_truncation` | PENDING |
| HON-04 | Serial oracle failure is labeled scenario/invariant bug, not concurrency finding; unverified labeled unverified/divergence, never finding; stale/constraint/tx failures not findings. | Statuses/JSON/text for serial_bug/unverified/constraint/stale/clean assert no finding; no repro written; honesty scan of outputs. | `serial_oracle_fixtures`, `stock_verification_hard_rule`, `constraint_and_stale_are_not_findings`, `repro_paths_and_no_overwrite` | PENDING |
| HON-05 | Stock verification claim accurate: finding only after stock Python exit 1 + marker; message mentions stock SQLite version; no fake numbers/timings invented. | Repro direct stock execution version matches host sqlite3; marker regex; timing fields real measured numbers when binary exists; JSON marker from stock verify. | `booking_repro_source_and_direct_stock_run`, `stock_verification_hard_rule`, `booking_check_finding_json` | PENDING |
| HON-06 | No README/output claims of exhaustive correctness, proof, SQLite fidelity, or Jepsen-style results; limitations section exists and matches behavior. | Manual read-through of README (when merged), `docs/` user prose, `skills/bloodwitness/SKILL.md`, CLI `--help`; compare claims against harness observations. | Manual audit; automated heuristic scan | PENDING |

---

## 2. Canonical expected values

These are the oracle values the harness asserts. Anything different is a failure unless
explicitly noted as an allowed contract ambiguity.

### 2.1 `examples/booking.toml` — verified finding

Schema: `bookings` table + index; seed row `(room=1, day=4, who='seed')`.  
Template `book`: 2 steps (`check` SELECT count save `existing`; `insert` guarded `existing eq 0`,
SQL `INSERT ... VALUES (1, 5, ?)`). Instances T1 (`alice`), T2 (`bob`). Invariant
`no_double_booking` scalar expected `0` counting duplicate `(room,day)` groups.

| Field | Expected value |
|---|---|
| total depth | `4` (2 steps × 2 instances) |
| interleavings `schedules_total` | `C(4,2) = 6` |
| `schedules_explored` (max_schedules 1000) | `6` |
| `bounded` | `false` |
| `lock_waits` | `0` |
| `stale_snapshots` | `0` |
| `tx_failures` | `0` |
| `failing_schedules` | `4` (both checks before either insert) |
| serial oracle | `single_instance_tested=2`, `serial_orders_tested=2`, `serial_failures=[]` |
| minimal schedule | `4` actions: both `(T1,check)`/`(T2,check)` before either `insert`; per-conn step order preserved |
| shrink | `initial_actions=4`, `final_actions=4`, `replays=4` expected (AGENTS DoD: "shrink 4 replays → 4 actions"; harness requires ≥4) |
| violation | id `no_double_booking`, `got="1"` (one duplicate group), `expected="0"` |
| replay token | `bw1:4:<4 pairs>` with action multiset `{0.0, 0.1, 1.0, 1.1}`, both checks before inserts; AGENTS definition-of-done target is `bw1:4:0.0,1.0,0.1,1.1`; DESIGN permits any consistent mask-bit mapping, so harness verifies structural validity + stability and the orchestrator records the actual token (see §5 note) |
| stock verification | Python `-I -B` script exits `1`; stdout exactly one marker line `BLOODWITNESS_REPRO: invariant no_double_booking violated sqlite=<host version> got=1 expected=0`; `stock_verified=true`; `repro` written to target path; probe `.blood/verify.py` equals target source |
| JSON | `status="finding"`, `tool="bloodwitness"`, `version="0.1.0"`, model/exploration/finding/timing fields per §1.4 CLI-06; stdout strict single object |
| text | contains tool/version, scenario/description, explored 6 of 6, depth 4, max_schedules 1000, serial summary, lock/stale/tx/failing counts, shrink summary, invariant id, violated values, minimal plan with T1/T2/step ids/SQL/value, stock SQLite version, repro path, token + replay command; no banned overclaims |
| CLI | `check examples/booking.toml` exits `1`, writes default `repro.py`; `--repro` custom path (parents created); replay of token exits `1` with status/reproduced and writes repro |

Mask arithmetic for reference (canonical masks with popcount 2 in `0..15`): `3 (0011)`,
`5 (0101)`, `6 (0110)`, `9 (1001)`, `10 (1010)`, `12 (1100)`. Under either bit-to-position
mapping, masks `3`/`12` are the two serialized orders (clean) and `5`/`6`/`9`/`10` are the
four alternating/both-checks-first orders (failing). Hence 2 clean, 4 failing.

**Determinism definition:** two `check examples/booking.toml --json` runs in different
temporary CWDs must produce identical `status`, `tool`, `version`, `scenario`,
`model`, `exploration`, `finding` (`invariant_id`, `description`, `actions`,
`minimal_schedule`, `violations`, `shrink`, and token), and byte-identical emitted repro
source. `timing.elapsed_ms`/`schedules_per_sec` and ephemeral paths may differ. Replay
token and minimal plan must be identical.

### 2.2 `examples/booking_fixed.toml` — clean

Template `book`: 4 steps (`BEGIN IMMEDIATE`, `check`, guarded `insert`, `COMMIT`).

| Field | Expected value |
|---|---|
| total depth | `8` (4 steps × 2 instances) |
| `schedules_total` | `C(8,4) = 70` |
| `schedules_explored` | `70` |
| `bounded` | `false` |
| `lock_waits` | `68` (every schedule where second connection's `BEGIN IMMEDIATE` occurs before first commits is folded) |
| completed schedules | `2` (the two fully serialized orders `T1...T2...` and `T2...T1...`, both invariant-clean) |
| `stale_snapshots` | `0` |
| `tx_failures` | `0` |
| `failing_schedules` | `0` |
| serial oracle | `single_instance_tested=2`, `serial_orders_tested=2`, `serial_failures=[]` |
| `finding` | `null` |
| `repro` | `null`; `replay_token=null`; no `repro.py` created/overwritten |
| CLI | `check examples/booking_fixed.toml` exits `0`, status `"clean"` |
| text | explored 70 of 70, depth 8, serial summary, lock-waits folded, clean message; no banned overclaims |
| scratch/cleanliness | no host scratch DBs; existing repro sentinel untouched; no `.blood/verify.py` required on clean |

### 2.3 Bounds truncation expectations

| Scenario / command | Expected values |
|---|---|
| `booking_fixed --max-schedules 1 --json` | exit 0, `status="bounded_clean"`, `bounded=true`, `max_schedules=1`, `schedules_explored=1`, `schedules_total=70`, `finding=null`, `repro=null`; text says bounded and clean |
| `booking_fixed --max-schedules 2 --json` | exit 0, `status="bounded_clean"`, `bounded=true`, `max_schedules=2`, `schedules_explored=2`, `schedules_total=70`, `finding=null` |
| `booking --max-schedules 1 --json` | exit 0, `status="bounded_clean"`, `bounded=true`, `max_schedules=1`, `schedules_explored=1`, `schedules_total=6`, `finding=null` (first canonical mask is serialized/clean) |
| `booking --max-schedules 2 --json` | **Contract nuance (see §5):** `bounded=true`, `max_schedules=2`, `schedules_explored<=2`, `schedules_total=6`; first canonical mask clean, second canonical mask alternating → likely verified finding. Harness accepts exit 0 `bounded_clean` **or** exit 1 `finding` with stock-verified finding + valid token; rejects exit 2/unverified/error. Prompt expectation "max_schedules 1 or 2 → clean" is guaranteed by contract only for `booking_fixed` max 1/2 and `booking` max 1; orchestrator should record actual outcome. |
| `booking_fixed --max-schedules 999999 --json` | exit 0, cap applied: `max_schedules=100000`, `bounded=false`, explored 70 |
| scenario with `limits.max_schedules=999999` | same cap in report: `max_schedules=100000` |
| `--max-schedules 0`, `-1`, `abc` | usage error exit 2 stderr; no run |

### 2.4 Realism examples (conditional on merge)

Expected properties when files appear under `examples/` (names not containing `fixed` and
matching `oversell`, `ledger`, `job_queue`/`job-queue`):

| Example family | Expected semantics to verify |
|---|---|
| `oversell*.toml` | Real check-then-decrement/inventory race: two connections can both pass the check; invariant detects oversell (negative stock / sold > stock / double-spend); check exits 1 verified finding after stock Python sqlite3; minimal schedule ≥2; token replay exits 1 same invariant; repro direct stock run exits 1 marker. |
| `ledger*.toml` | Real lost-update / non-conservation / balance-race invariant over an accounts/ledger table with seeded opening balances; check exits 1 verified finding; invariant id meaningful; stock repro exits 1 marker with matching sqlite version; token replay works. |
| `job_queue*.toml` | Real double-claim / worker-claim race over a jobs table (e.g. two workers select-and-update pending job); invariant detects duplicate claim or state inconsistency; check exits 1 verified finding; stock repro exits 1; token replay works. |
| `examples/stale_snapshot.toml` (if merged) | Clean (or bounded_clean) exit 0, no finding, `stale_snapshots >= 1`, no repro written — proves stale snapshot classification is not reported as finding. |

If any realism filename is absent, harness prints `SKIP` with a clear reason; the
orchestrator must re-run after examples merge or explicitly record absence in §6.
Do not fabricate expected schedule counts for scenarios not yet authored; the harness
checks the real bug/stock-repro/round-trip properties rather than invented numbers.

### 2.5 Exit code / status matrix

| Invocation outcome | Exit | Status (JSON) | Repro path behavior |
|---|---|---|---|
| Clean fully explored (`booking_fixed`) | 0 | `clean` | Not written/overwritten |
| Clean with cap hit (`--max-schedules` < total) | 0 | `bounded_clean` | Not written/overwritten |
| Verified concurrency finding (`booking`) | 1 | `finding` | Written (parents created); probe `.blood/verify.py` |
| Verified replay of reproducing token | 1 | replay success (non-error; `reproduced:true`) | Written default/custom |
| Serial-oracle failure (single or serial order) | 2 | `serial_bug` | Not written/overwritten; no probe |
| Valid token no longer reproduces (no violation or not Completed: lock wait/stale/tx/uncommitted) | 2 | `not_reproduced` (`reproduced:false`) | Not written |
| Candidate did not verify on stock Python (`/bin/false`, wrong marker, exit 0/2, timeout) | 2 | `unverified` | Not written/overwritten; probe may remain |
| Missing Python executable/spawn failure | 2 | `error` (error.kind/message) | Not written/overwritten |
| Usage/parse/validation/IO/runtime/unsupported SQL | 2 | `error` (error envelope under `--json`) | Not written/overwritten |
| `--help`/`-h`/`--version`/`-V`, successful `init` | 0 | n/a (text; init TOML) | n/a |

---

## 3. Adversarial & edge-case catalogue

Each entry states the fixture/adversarial move and the expected contract behavior.
"Harness" names the automated check(s); "Manual" entries require source/CLI inspection.

| ID | Adversarial case | Expected behavior / pass criterion | Coverage | Status |
|---|---|---|---|---|
| ADV-01 | Serial-bug scenario: single instance alone violates invariant (e.g. one INSERT makes invariant `count == 0` fail). | Exit 2, status `serial_bug`; `serial_failures` populated with `single:T1`/`single:T2`; `finding=null`; `schedules_explored=0`; no probe/repro; text labels scenario/invariant bug. | `serial_oracle_fixtures` | PENDING |
| ADV-02 | Order-only serial bug: each instance alone satisfies invariant (`count==1`), both serial orders violate (`count==2`). | Exit 2, status `serial_bug`, both `serial:T1->T2` and `serial:T2->T1` recorded, no `single:` failure, `finding=null`. | `serial_oracle_fixtures` | PENDING |
| ADV-03 | Bounds truncation: `--max-schedules 1`/`2` on fixed; `1` on booking; cap >100000. | `bounded=true`, status `bounded_clean`, exit 0, bounded text; huge values clamp to 100000. Booking max 2 nuance in §5/§2.3 (accept clean or verified finding, never unverified). | `bounded_truncation` | PENDING |
| ADV-04 | Malformed TOML/scenario fields (wrong version/type, missing/empty name/schema/templates/instances/invariants, 1 or 3 instances, missing template ref, duplicate template/instance/invariant names, 0 or 17 steps, unknown keys at every level, bad params types, fewer params than placeholders, invariant kind/expected bool/float/both, limits 0/negative/out of range, total steps > max_depth, bad guard var/value/type). | Exit 2 with stderr diagnostic, stdout empty without `--json`; JSON error envelope with `--json`; no repro; specific messages for exactly-2 instances and total-steps-vs-max_depth (contains found count and limit). | `scenario_defaults_and_validation_matrix` | PENDING |
| ADV-05 | Unsupported/invalid SQL in schema, data, and step; step SQL referencing missing table. | Exit 2 with diagnostic naming stage (`schema`/`data`) or instance+step id+sqlite error text; JSON error envelope; never silently skipped/clean; no repro. | `unsupported_sql_diagnostics` | PENDING |
| ADV-06 | Constraint-failure schedule: guarded UNIQUE race where two txs both try insert same key and second hits constraint while serially only one inserts. | `tx_failures >= 1`, `failing_schedules=0`, `finding=null`, status clean, exit 0; constraint candidate never both-succeed finding; sentinel repro untouched. | `constraint_and_stale_are_not_findings` | PENDING |
| ADV-07 | Stale-snapshot scenario: DEFERRED tx reads snapshot, other commits write, first writes/commits after. | `stale_snapshots >= 1`, `failing_schedules=0`, `finding=null`, status clean exit 0; invariants not evaluated on stale/aborted tx. | `constraint_and_stale_are_not_findings` | PENDING |
| ADV-08 | Empty transaction (`BEGIN; COMMIT`) and repeated open/close sequences. | Clean exit 0, no bogus `uncommitted transaction` failure, no finding, serial oracle clean. | `transaction_edge_cases` | PENDING |
| ADV-09 | Stacked `BEGIN` within same connection; `COMMIT` with no active transaction. | Fatal error diagnostic exit 2 (`status="error"` under JSON), not silent pass/serial clean; no repro. | `transaction_edge_cases` | PENDING |
| ADV-10 | Uncommitted transaction at end of schedule: template only `BEGIN` (single oracle); replay token ending before COMMIT. | Single scenario → serial_bug exit 2 (engine TxFailed reason uncommitted rolled back, no invariant); replay token → `not_reproduced` exit 2, no repro. | `serial_oracle_fixtures`, `replay_pipeline_and_token_tampering` | PENDING |
| ADV-11 | SQL forms: trailing `;`; internal `;` rejected; `;`/`?` inside single-quoted literal accepted; `?` inside literal not counted placeholder; double-quoted literal content; multi-line SQL; leading `--` comment before keyword; `WITH ... SELECT` save; `VALUES` save; `PRAGMA user_version` exec without save and save-on-PRAGMA rejected (AGENTS.md update); `INSERT ... RETURNING` no save; case-insensitive keyword/comments; `SELECT` no `save`. | Valid forms run clean; internal semicolon rejected exit 2 with step/template context; classification/save errors clear; `PRAGMA` exec runs rows discarded; `INSERT ... RETURNING` exec doesn't capture/error without save. | `sql_classification_forms_and_save_errors`; uppercase keywords/case variants manual | PENDING |
| ADV-12 | Guard ops `eq/ne/lt/le/gt/ge` + default `eq`; false conditions skip; true conditions execute; undefined var makes guard false; invalid op rejected; guard skipped steps recorded `skipped` and never execute SQL. | False-suite (including undefined var) clean even though guarded SQL is invalid; each true guard executes invalid SQL → fatal diagnostic naming step; invalid op validation exit 2; skipped actions removed from minimal plan/trace. | `guard_operators_and_undefined_vars` | PENDING |
| ADV-13 | Params mismatch: fewer params than `?` placeholders (validation error); int/str params bound; extra params after first k ignored; zero-placeholder step with instance params does not bind; `?NNN`/named params out of scope. | Fewer params exit 2 validation with param/placeholder message; first-k binding works (empty-kind invariant verifies values); zero-placeholder UPDATE succeeds with unused params; save on unbound named param gives runtime error not silent clean; named/`?NNN` policy flagged in §5. | `scenario_defaults_and_validation_matrix` (`fewer_params_*`), `sql_classification_forms_and_save_errors` (`params binding`); named params manual | PENDING |
| ADV-14 | Unicode/quotes/backslashes/newlines/tabs in scenario name/description, SQL strings, params, invariant descriptions, and file paths. | TOML parse, engine execution, Python emitter, JSON output all round-trip correctly; JSON strict single object; repro runs under stock Python exit 1 with correct marker; error JSON valid with quote/backslash path. | `special_chars_toml_python_json_escaping` | PENDING |
| ADV-15 | Replay token tampering: wrong prefix; empty plan `bw1:0:`; count mismatch; missing/extra pair; trailing comma/garbage; negative/non-int; dots; spaces; out-of-range conn (2) or step; non-reproducing valid token; LockWait token; uncommitted token; `replay` motion. | Malformed/out-of-range/empty-plan tokens exit 2 with error envelope and no repro/sentinel overwrite; valid non-reproducing/lock/stale/uncommitted tokens exit 2 status `not_reproduced`, `reproduced:false`, no repro; text says token did not reproduce; valid reproducing token exit 1 writes repro; replay does not rerun explorer/shrink (manual/source). | `replay_pipeline_and_token_tampering`, `usage_and_flag_errors` | PENDING |
| ADV-16 | `--repro` path edge cases: nested non-existent parents; default `repro.py`; preexisting sentinel; clean/unverified/serial_bug/parse error; probe `.blood/verify.py` overwrite/equality. | Verified finding creates parents and writes source; default is cwd `repro.py`; sentinel preserved on clean/unverified/serial/error; probe exists and equals final repro on finding; probe may remain on unverified; no repro for clean/error. | `repro_paths_and_no_overwrite`, `stock_verification_hard_rule`, `cwd_independence_and_scratch_cleanliness` | PENDING |
| ADV-17 | Running from another CWD with scenario path absolute/relative; scenario copied elsewhere; no scratch files `/bw-run-*`/`bw-template.db` left in cwd/scenario dir/temp tree or `/`. | Works from other CWD; relative `--repro`/`.blood` resolve to cwd, not scenario dir; no `bw-*`/db scratch anywhere; scenario dir unchanged; root clean; clean cwd no repro. | `cwd_independence_and_scratch_cleanliness`, `booking_check_finding_json` | PENDING |
| ADV-18 | JSON purity and escaping: `--json` stdout must be one strict JSON object for finding, clean, bounded, serial_bug, unverified, errors, replay; diagnostics stderr only; NaN/Infinity/invalid JSON rejected by strict parser. | Strict JSON parser accepts only single object; error envelope for all error cases; special chars escaped; no logs/markers leak to stdout JSON; text mode readable stdout, errors stderr. | Multiple checks (`parse_json_strict`), `special_chars_*`, validation matrix | PENDING |
| ADV-19 | Init traces text/JSON/empty/malformed: comments (`--`,`#`), blanks, unlabeled→T1, T1/T2 labels, JSON arrays/aliases, `{"statements":...}`, leading whitespace JSON detection, unicode/quotes/backslash/newline SQL escape, empty trace, comments-only, missing/non-string SQL, wrong JSON shape, missing file, flags anywhere, `-o` parent dirs, stdout, `--name`, default sanitized name, fallback `trace`, single-label `tx`, identical labels merge optional. | Successes produce valid TOML parseable/runnable by `check` clean; placeholders/comments/limits/ids present; errors exit 2 stderr no output file; escaping round-trips through TOML/check. | `init_text_trace_and_roundtrip`, `init_json_traces_and_errors` | PENDING |
| ADV-20 | Help/version/usage/flags: `--help`, `-h`, `--version`, `-V`, no args, unknown command/flag, missing positional/flag values, invalid `--max-schedules` (`0`, `-1`, `abc`, missing), `replay` missing token, init missing trace/unknown flag, flags before positional, `--` end-of-flags with dash filename, `BLOODWITNESS_PYTHON` env vs `--python`. | Help/version exit 0 with expected text; usage errors exit 2 stderr; flags anywhere and `--` work; env honored, flag overrides env; no interactive prompts (subprocess stdin DEVNULL). | `help_and_version`, `usage_and_flag_errors`, `stock_verification_hard_rule`, `init_text_trace_and_roundtrip` | PENDING |
| ADV-21 | Determinism: two booking checks in different CWDs; emitted repro source identical; token/minimal plan/exploration stable; timing allowed to vary; repro stdout deterministic across `PYTHONHASHSEED`. | Structural JSON equality excluding timing/path; byte-identical source; identical token/plan; direct repro stdout identical. | `booking_determinism`, `booking_repro_source_and_direct_stock_run` | PENDING |
| ADV-22 | Stock-verification failure simulation: `--python /bin/false` (exit 1 no marker); fake scripts wrong invariant/no marker/exit0/exit2/stderr-only/`REPRO_ERROR`; marker without sqlite token; `--python` missing path; `BLOODWITNESS_PYTHON=/bin/false`; fake success marker logs `-I -B .blood/verify.py`; optional slow sleep timeout. | `/bin/false` → exit 2 status unverified, finding null, repro null, sentinel unchanged, probe exists; fake bad variants unverified; missing python → exit 2 error envelope `cannot run Python` + install/`--python`; fake correct marker exit 1 → finding, version propagated, args verified; marker no sqlite → verified version unknown; slow sleep bounded ~10s → exit 2 unverified no overwrite. | `stock_verification_hard_rule`, `slow_stock_timeout` (optional env) | PENDING |
| ADV-23 | Security/non-goals grep: `src/*.blood`, `package.blood`, `package.lock`, emitted repro, README. | No `std.net/http/tls/crypto/ffi/jwt/socket` etc., no URLs, no extern/foreign; deps exactly toml+bsqlite pinned 0.0.19; repro only stdlib sqlite3/tempfile/sys, no banned imports/shell/network. | `source_security_and_dependency_audit`, `inspect_repro_source` | PENDING |
| ADV-24 | Honesty audit: README and all outputs searched for `proof`/`proves`, unqualified `exhaustive`, `SQLite-faithful`, `Jepsen`, `guaranteed`, `all schedules`, `correct`; caveats present. | No non-negated/unqualified banned overclaims in README/output/JSON/repro; README caveats cover bounded, folded waits, stale, stock verification, two-connection scope, not-proof/not-exhaustive; bounded outputs clearly say bounded. | `assert_no_banned_overclaims` calls, README audit conditional; manual read-through | PENDING |
| ADV-25 | Save/invariant runtime and edge errors: `SELECT NULL` save, `SELECT 'abc'` save, no-row save; invariant expected string/null/empty/no-row/multi-row/query error; unknown kind/empty with expected; multiple failed invariants ordering/first-id shrink (manual/Blood tests). | Runtime save errors exit 2 clear diagnostics; string/null/empty/no-row/multi-row/query error behaviors per §1; all failed invariants reported on findings; shrink preserves first violated id (source review/Blood tests). | `invariant_forms_and_errors`, `sql_classification_forms_and_save_errors`; multiple-failure shrink manual | PENDING |
| ADV-26 | Null representation in TOML (`expected = null`, `params = [null]`): TOML has no null literal. | **Unspecified contract gap (§5):** harness avoids requiring a TOML null syntax; model supports `ParamValue.Null`; orchestrator should document/decide representation and add a direct unit test if implemented (e.g. via parser extension/convention) without breaking TOML validation. | Manual/unit test; documented §5 concern | PENDING |
| ADV-27 | `ROLLBACK`/`END` transaction control and nested/limited tx state; `BEGIN DEFERRED/EXCLUSIVE`; `PRAGMA` exec classification (rows discarded per AGENTS.md update); create_template WAL checkpoint before close; case-insensitive keywords/comments; leading block comments if supported. | `ROLLBACK` clears tx state and doesn't leave bogus uncommitted/tx tracking; `BEGIN DEFERRED` can produce stale snapshot; `EXCLUSIVE` behaves; `PRAGMA` executes with exec and rejects save; template bytes self-contained after `PRAGMA wal_checkpoint(TRUNCATE)`; source review + targeted Blood tests. | Manual source review / orchestrator tests; `transaction_edge_cases`, `sql_classification_forms_and_save_errors` cover empty tx/PRAGMA/rules | PENDING |
| ADV-28 | Multiple invariants: one failing, one passing; two failing; declaration order and `expected_ids` in emitted repro/stock verifier. | All failed invariant markers printed; finding `invariant_id` first violation id; shrink accepts only same first violated id; repro checks all invariants; stock requires expected id marker (fake wrong-id test). | `stock_verification_hard_rule` (wrong-id fake), booking single invariant; multi-invariant ordering/shrink manual/Blood tests | PENDING |
| ADV-29 | Duplicate step ids within template; missing step id defaults `s<n>`; duplicate template/instance/invariant names; unknown guard `when` extra keys; `?NNN`/named params. | Duplicate step ids allowed (nice, not required); missing id defaults; duplicate template/instance/invariant rejected; unknown when keys policy/`?NNN` named rejection clarified in §5. | Validation matrix (`duplicate_template_names`, etc.); default step id/unknown when key manual/unit tests | PENDING |
| ADV-30 | Source grep for banned overclaims/caveats in `README.md`, `docs/` prose, `skills/bloodwitness/SKILL.md`, CLI help, output. | Banned terms only in negated/qualified context; caveats present and accurate; no fake numbers/timings; no claim exhaustive outside model. | Harness README/heuristic audits when README present; manual audit all user-facing docs | PENDING |

---

## 4. Honesty audit checklist

Run both the automated heuristic (via the harness checks) and a human read-through
**after** the docs/README agent merges. Search terms are case-insensitive.

### 4.1 Banned overclaims (must not appear unnegated/unqualified in user-facing text)

Banned terms from the v0.1 honesty rule:

- `proof`, `proofs`, `proves`, `prove`
- `exhaustive` (unless explicitly qualified as within-model/bounded, e.g. "exhaustive within the two-connection statement-level model"; ideally avoid entirely in favor of "explored N of M interleavings")
- `SQLite-faithful` / fidelity claims
- `Jepsen` (except explicit "not a Jepsen replacement" disclaimer)
- `guaranteed`, `guarantee`
- `all schedules`, `all interleavings` (without explicit negation/scope qualifier)
- `correct`, `correctness` (use "no invariant violation in explored schedules")

Allowed negated/qualified examples: "not a proof", "does not prove", "not exhaustive",
"bounded schedule exploration", "exhaustive within the two-connection model under
max_schedules" (only if clearly capped/qualified), "unlike Jepsen, ...".

```sh
# Manual sweep over user-facing docs/help; ignore DESIGN.md contract quotations:
grep -RniE '\b(proof|proofs|prove|proves|exhaustive|SQLite-faithful|Jepsen|guaranteed|guarantee|all schedules|all interleavings|correct|correctness)\b' \
  README.md skills/ docs/ 2>/dev/null
# Also inspect CLI help and captured stdout/JSON from harness temp runs.
```

### 4.2 Required caveats / honest framing (README when present, reports, JSON)

- [ ] Bounded exploration explicitly stated: schedules bounded by `max_schedules` (default 1000,
      cap 100000) and `max_depth` (2..=24); clean means "no invariant violation in the
      explored schedules", not proof.
- [ ] Lock-wait folding policy described: contended steps under the static two-connection
      model are folded to equivalent post-commit orders; engine does not wait/retry
      (`busy_timeout_ms:0`, lock_wait_policy `folded_to_post_commit_order`).
- [ ] Stale-snapshot handling described: WAL stale-snapshot aborts are counted
      (`stale_snapshots`) and are **not** findings; constraints/`TxFailed` are not findings.
- [ ] Stock verification requirement explicit: a finding/repro is reported only after the
      generated stdlib Python script exits 1 on stock `sqlite3` with the expected marker;
      otherwise `unverified` exit 2 and no repro overwrite.
- [ ] Scope honest: two connections only, statement-level interleavings over MemFs WAL,
      no cluster/network; no `SQLite-faithful` or Jepsen claim.
- [ ] `--json` and text clearly say **BOUNDED** when the schedule cap is hit, while exit code
      stays 0 and status is `bounded_clean`.
- [ ] No unverified/diverged candidate is called a finding; serial-oracle failures are called
      scenario/invariant bugs, not concurrency findings.
- [ ] No invented measured numbers; timing values are measured at runtime; README examples
      either match real runs or are clearly illustrative (not labeled as real results).
- [ ] Limitations/non-goals section exists in README (when merged) and matches the actual
      code (no 3+ connections, no arbitrary waiting, etc.).

### 4.3 Audit status

- Automated heuristic calls are embedded in harness checks and will execute when binary/README
  exist.
- **Manual README/docs/skill read-through: PENDING** (README is not in the base/verifier
  worktree at authoring; docs/README agents merge later). Record reviewer, commit, date,
  search output, and findings in §6. Do not mark complete based on the partial harness alone.

---

## 5. Contract ambiguities, risks & recommendations (reported, not edited)

Per the verifier instructions these were **not** changed in `docs/DESIGN.md`; the
orchestrator should decide/clarify them and record the resolution in §6.

1. **Template step limit conflict.** DESIGN §1 table says steps `1..=12`; DESIGN §1 limits
   paragraph says "A template may have at most 16 steps"; AGENTS.md says `1..=16`.
   Harness only asserts 0-step and 17-step templates are rejected; implementation should
   use 16 (and docs should be reconciled).
2. **TOML `null` representation unspecified.** Model/spec allow `params` values and
   invariant `expected` to be null, but standard TOML has no `null` literal and DESIGN does
   not define an encoding. Harness does not test a TOML null literal; if v0.1 needs null
   support, define syntax/convention (or accept unreachable) and add unit tests.
3. **Bounded truncation expectation for `booking --max-schedules 2`.** Prompt bullet
   suggests max_schedules 1 or 2 yields bounded clean; however DESIGN's ascending-mask
   enumeration puts the two serialized (clean) orders at masks 3/12 and alternating
   (failing) orders at masks 5/6/9/10, so with max=2 the second evaluated candidate is
   failing and a stock-verified finding exit 1 is contract-compliant (bounded=true).
   Harness enforces bounded-clean on `booking_fixed` max 1/2 and `booking` max 1; for
   `booking` max 2 it enforces `bounded=true` and accepts either clean exit 0 or verified
   finding exit 1 (rejecting unverified/error). If prompt intent is strictly "clean" for
   booking max 2, the enumeration order/contract needs clarification.
4. **JSON placement of `repro` / `replay_token`.** DESIGN §5 schema sentence can be read
   as `repro`, `replay_token`, `timing` top-level or nested inside `finding`. Harness
   requires `timing` top-level, accepts `repro`/`replay_token` at top-level or inside
   `finding` for `check`, and requires them null on clean (presence in either location).
   Recommend documenting a single canonical placement (top-level for `repro`/`replay_token`
   is most consistent with clean runs) and matching README.
5. **`stock_verify` sqlite-token parenthetical is self-contradictory.** "verified iff exit
   code 1, stdout contains marker, and sqlite= token can be extracted (or still verified
   with version `"unknown"` if marker matched)". Harness follows the parenthetical:
   correct marker + exit 1 without sqlite token → verified with `stock_sqlite_version="unknown"`.
   Clarify/lock this in DESIGN/README.
6. **Replay JSON `status` on success/unverified is unnamed.** DESIGN names `not_reproduced`
   and check statuses, but not replay success/unverified status strings. Harness asserts
   exit codes, `reproduced` boolean, `token`, `plan`, `output`, stock fields, repro writing,
   and for check requires exact `unverified`; docs should specify replay status vocabulary.
7. **`PRAGMA` classification conflict between DESIGN §2 and updated AGENTS.md.** DESIGN §2
   says `PRAGMA` is treated as row-returning if it produces rows; the updated AGENTS.md
   says engine "treats `PRAGMA` steps as `exec` (rows discarded)" and scenario essentials
   list `save` only on `SELECT`/`WITH`/`VALUES`. Harness aligns with updated AGENTS.md:
   `PRAGMA user_version` without save runs clean; save on PRAGMA is expected to be rejected
   exit 2. Orchestrator should reconcile DESIGN §2 wording or the implementation. Also
   updated AGENTS.md requires `create_template` to run `PRAGMA wal_checkpoint(TRUNCATE)`
   before closing; harness checks self-contained behavior indirectly (seed visible across
   evaluations) and records checkpoint as a manual source-review item in ENG-01.
8. **`ROLLBACK`/`END` transaction-control tracking not explicitly enumerated.** §2 lists
   `BEGIN...`, `COMMIT`, writes, but not standalone `ROLLBACK`/`END` in `has_write`/
   `writer_conn` update rules. Ensure rollback clears tx/writer state and doesn't leave
   bogus uncommitted failure; add Blood tests.
9. **`.blood/verify.py` and relative `--repro` base directory.** DESIGN says ensure `.blood`
   dir exists and use `.blood/verify.py` without saying relative to CWD vs scenario path.
   Harness assumes CWD (standard CLI behavior) and verifies probe in CWD, relative repro
   paths resolved against CWD, scenario dir untouched. Confirm in docs.
10. **`max_schedules` cap reporting when requested >100000.** DESIGN says cap applied
    consistently and `max_schedules` is the cap used; harness expects JSON
    `max_schedules == 100000` for `--max-schedules 999999` and scenario `max_schedules=999999`.
    If implementation reports requested value instead, clarify or fix.
11. **`?NNN`/named parameters "out of scope"** does not say whether scenario validation
    must reject them or runtime behavior is enough; a named placeholder unbound can
    silently read NULL. Recommend validation error for any non-positional `?` token and
    explicit test; harness currently tests save-on-unbound-named behavior only indirectly
    / manual.
12. **Guard `when` schema edge details:** whether missing `value`/`var` are validation
    errors, whether unknown keys in `when` are rejected, and whether negative guard values
    / i64 bounds are enforced. Harness expects validation errors for missing var/value,
    float value, invalid op, non-table when; unknown `when` key not asserted.
13. **Constraint in serial order is a serial failure.** Per serial oracle ("not Completed
    (e.g. ... constraint) record SerialFailure"), any UNIQUE violation in a serial order
    causes `serial_bug` exit 2, not a clean tx-failure run. The constraint-not-finding
    fixture therefore uses a guarded race that is serially clean; document this so authors
    don't expect constraint scenarios to be clean through serial failure.
14. **Weird characters in `name`/`description`:** spec only requires `name` non-empty
    stable id and `description` str; harness tests newline/quotes/backslashes/unicode in
    them to stress JSON/TOML escaping. If parser intentionally restricts `name` charset,
    document it; otherwise escaping must work.
15. **`init` generated scenario runnability:** DESIGN requires output parse with
    `scenario.parse`; placeholders schema/data are commented `-- TODO`. Harness also runs
    generated SELECT-only traces through `check` to prove parse+engine cleanliness; if
    schema placeholder must be literally empty/commented, ensure that remains true.

---

## 6. Execution log template (orchestrator fills after integration)

> Current entry (2026-12-23): authoring only — harness syntax check passed
> (`python3 -m py_compile tests/host/test_verify_bloodwitness.py`), **no product checks
> executed** because no binary exists in the verifier worktree. No pass/fail results
> claimed.

| Field | Value |
|---|---|
| Date / commit / binary path | TBD |
| Binary sha256 / `blood --version` / Python + sqlite3 version | TBD |
| `blood check` / `blood lint` / `blood test` / `blood build --release` | TBD |
| `python3 tests/host/run_host_tests.py` (if present) | TBD |
| `python3 tests/host/test_verify_bloodwitness.py` summary | TBD (passed/failed/skipped counts) |
| `BLOODWITNESS_RUN_SLOW=1` timeout check result | TBD |
| Actual booking token (confirm `bw1:4:...`, ideally DoD `bw1:4:0.0,1.0,0.1,1.1`) | TBD |
| Booking / fixed exploration numbers observed | TBD |
| Bounded truncation results (fixed max1/max2; booking max1/max2 and actual status) | TBD |
| Realism examples present/verified (`oversell/ledger/job_queue`, `stale_snapshot`) | TBD |
| README honesty/caveat audit (reviewer, search output) | TBD |
| Conditional skips and why | TBD |
| Contract ambiguity resolutions (§5) | TBD |
| Defects opened / re-test evidence | TBD |

---

## 7. Harness check index

`tests/host/test_verify_bloodwitness.py` registers 27 checks (stdlib only):

| # | Check function | Primary requirements |
|---|---|---|
| 1 | `help_and_version` | CLI-01, HON-01 |
| 2 | `usage_and_flag_errors` | CLI-01, CLI-03, RPR-02, ADV-15/20 |
| 3 | `booking_check_finding_json` | REAL-01, SCN-15, ENG-02/07/10, EXP-02..06, RPR-01/03/04, CLI-02/04/05/06, §2.1 |
| 4 | `booking_text_report` | CLI-05, HON-01/03/04 |
| 5 | `booking_repro_source_and_direct_stock_run` | RPR-03, REAL-01, NG-02, HON-05, ADV-11/21 |
| 6 | `booking_determinism` | EXP-02, RPR-01/03, CLI-07, ADV-21 |
| 7 | `booking_fixed_clean` | REAL-02, SCN-15, ENG-04/05, EXP-01/04/05, CLI-02/04/05/06, HON-03, §2.2 |
| 8 | `bounded_truncation` | SCN-11, EXP-01/04, CLI-02/03, HON-03, ADV-03, §2.3 |
| 9 | `serial_oracle_fixtures` | EXP-03, ENG-09, CLI-02/03/05, HON-01/04, ADV-01/02/10 |
| 10 | `constraint_and_stale_are_not_findings` | ENG-05/06/08, EXP-04, HON-04, ADV-06/07 |
| 11 | `transaction_edge_cases` | ENG-04/06, ADV-08/09 |
| 12 | `guard_operators_and_undefined_vars` | SCN-07, ENG-07, ADV-12 |
| 13 | `sql_classification_forms_and_save_errors` | SCN-06/08/09, ENG-03/07, ADV-11/13/25 |
| 14 | `unsupported_sql_diagnostics` | SCN-13/14, ENG-01/06, CLI-04, ADV-05 |
| 15 | `invariant_forms_and_errors` | SCN-10, ENG-09/10, ADV-25 |
| 16 | `scenario_defaults_and_validation_matrix` | SCN-01..13, EXP-01, CLI-04, ADV-04/13/29 |
| 17 | `special_chars_toml_python_json_escaping` | SCN-06/07/09/10, RPR-03, CLI-04, ADV-14 |
| 18 | `replay_pipeline_and_token_tampering` | RPR-01/02, CLI-03/07, ENG-09, ADV-15 |
| 19 | `stock_verification_hard_rule` | RPR-03/04/05, CLI-02/03/08, HON-04/05, ADV-16/22 |
| 20 | `slow_stock_timeout` (optional env) | RPR-04, ADV-22 (bounded timeout) |
| 21 | `repro_paths_and_no_overwrite` | CLI-08, RPR-03/05, ADV-16 |
| 22 | `cwd_independence_and_scratch_cleanliness` | CLI-02/08, ENG-02, NG-05, ADV-17 |
| 23 | `init_text_trace_and_roundtrip` | INIT-01/03, CLI-01, ADV-19 |
| 24 | `init_json_traces_and_errors` | INIT-02/03, ADV-19 |
| 25 | `source_security_and_dependency_audit` | NG-01/02/04, SEC/HON-01/02, ADV-23/24 |
| 26 | `optional_stale_snapshot_example` (conditional) | REAL-04, ADV-07 |
| 27 | `realism_examples` (conditional) | REAL-03, HON-04/05 |

**Authoring-time validation:** `python3 -m py_compile tests/host/test_verify_bloodwitness.py`
→ success (syntax checked). **No binary checks have been run.** Orchestrator must run the
harness after integration and update §1–§7 statuses/evidence honestly.
