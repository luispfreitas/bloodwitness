---
name: bloodwitness
description: Find, shrink, and reproduce SQLite concurrency bugs as a runnable stock-sqlite3 Python script. Use when reviewing or changing SQLite schema/transaction logic, check-then-act code, BEGIN DEFERRED/IMMEDIATE usage, busy_timeout/retry behavior, or when a local-first SQLite app has double-write, oversell, double-booking, or intermittent "database is locked" issues.
---

# bloodwitness

Bounded schedule exploration for two SQLite connections. You describe what the app does in a TOML scenario: schema, seed rows, the statements of two transactions, and SQL invariants. bloodwitness runs the interleavings in-process on `bsqlite`, shrinks the first failing one, and emits a standalone `repro.py` for stock Python `sqlite3`. **A finding is reported only when `repro.py` fails on stock SQLite.**

v0.1 pre-alpha. Not a proof of correctness, not production, not a security boundary.

Use it for multi-statement SQLite logic: check-then-act, read-modify-write, bookings, inventory, ledgers, job claims. Not for Postgres/MySQL, distributed systems, bugs inside one statement, more than two connections, or security claims.

## 1. Find the tool

```sh
command -v bloodwitness && bloodwitness --version   # installed on PATH
```

If it is not on `PATH`, look for `./bloodwitness` in a bloodwitness checkout, or build it there with `blood pkg fetch && blood build --release` (needs Blood 0.0.19 and Clang 16+). If you have neither, ask the user where it is; do not search the whole filesystem. Checking a finding needs `python3`.

`bloodwitness --help` lists the flags. The `docs/`, `examples/`, and `templates/` paths below are in the bloodwitness checkout; a copy of this skill does not include them, and you can work without them.

## 2. Read what the app sends to SQLite

Find these in the application code before writing the scenario:

- **Each statement of the operation, in order**, and which values are computed in the app between them.
- **How transactions start.** The driver decides this, so look at the driver as well as the SQL:

  | Driver | What it sends |
  |---|---|
  | Python `sqlite3`, `isolation_level=None` | Only what the code sends. Without `BEGIN`, every statement commits on its own. |
  | Python `sqlite3`, default | Plain `BEGIN` before the first `INSERT`/`UPDATE`/`DELETE`. A `SELECT` before it is outside the transaction. |
  | better-sqlite3 `db.transaction(fn)()` | Plain `BEGIN`; `BEGIN IMMEDIATE` with `.immediate()` |
  | Rust `rusqlite` `conn.transaction()` | `BEGIN DEFERRED` unless a behavior is given |
  | Go `mattn/go-sqlite3` | Plain `BEGIN` unless the DSN has `_txlock=immediate` |

- **Whether `PRAGMA foreign_keys = ON` is set** on its connections.
- **Whether two of these can overlap at all.** An in-process mutex, a single-writer queue, or one shared connection can prevent a race that the SQL alone allows.

## 3. Write the scenario

Start from the app's schema file (or dump one with `sqlite3 app.db '.schema --nosys' > schema.sql`). Use a scratch or `bloodwitness/` directory: `check` writes `.blood/verify.py` there and, for a finding, `repro.py`.

```sh
bloodwitness init --schema path/to/schema.sql --name redeem -o redeem.toml
```

`--data seed.sql` embeds seed rows; it cannot be used alone (a trace or `--schema` is required). `init trace.txt --schema schema.sql` also fills in the steps from a captured trace (one statement per line, labels `T1:` / `T2:`). Then replace every TODO and the placeholder invariant. A filled-in scenario:

```toml
version = 1
name = "redeem"

schema = '''
CREATE TABLE coupons (code TEXT PRIMARY KEY, max_uses INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE redemptions (id INTEGER PRIMARY KEY, code TEXT NOT NULL, customer INTEGER NOT NULL);
'''
data = '''
INSERT INTO coupons (code, max_uses) VALUES ('ONCE', 1);
'''

[connection]
foreign_keys = false

[[templates]]
name = "redeem"
steps = [
  # { id = "begin", sql = "BEGIN" },      only if the app or its driver sends it
  { id = "read", sql = "SELECT used FROM coupons WHERE code = 'ONCE'", save = "used" },
  { id = "insert", sql = "INSERT INTO redemptions (code, customer) VALUES ('ONCE', ?)", params = [{ param = 0 }], when = { var = "used", op = "lt", value = 1 } },
  { id = "write", sql = "UPDATE coupons SET used = ? + 1 WHERE code = 'ONCE'", params = [{ var = "used" }], when = { var = "used", op = "lt", value = 1 } },
  # { id = "commit", sql = "COMMIT" },
]

[[instances]]
name = "T1"
template = "redeem"
params = [1]

[[instances]]
name = "T2"
template = "redeem"
params = [2]

[[invariants]]
id = "max_uses_respected"
description = "A coupon is never redeemed more often than max_uses."
sql = "SELECT c.code FROM coupons c JOIN redemptions r ON r.code = c.code GROUP BY c.code HAVING count(*) > c.max_uses"
kind = "empty"          # a violation when the query returns rows
```

**Copy what the app does, not what it means.**

- If the app reads a value, changes it in code, and writes it back, bind the saved value, as `write` does above. `SET used = used + 1` would hide the lost update.
- Seed one contested thing: a coupon with one use left, one queued job, a balance that covers one withdrawal.
- A guard (`when`) compares a saved value with a constant only. For `used >= max_uses`, seed `max_uses` and write its value in the guard.
- If the app returns early or raises, put the same guard on every step after that point. Leave `COMMIT` unguarded: with nothing written it equals the app's `ROLLBACK`. Exception: if `BEGIN` comes after that point too, as with Python's default, guard both `BEGIN` and `COMMIT`.
- If the app branches on the number of changed rows (`cursor.rowcount`), add a step `SELECT changes()` with `save` right after the write, and guard the later steps with that.
- If doing the operation twice leaves no trace (a second claim overwrites the first), add a model-only table and, right after the app's last write, a step that records what the app returned. Say in your report that the table is not the app's. Leave it out when you use `on_stale_snapshot = "fail"`, or the repro may rest on it.

**Rules**

- `schema` and `data` are SQL scripts; seed rows can be in either.
- Exactly 2 instances, which may use different templates. At most 16 steps per template; `[limits] max_depth` (default 16, at most 24) caps the steps of both together. Unknown keys are errors.
- One SQLite statement per step. `save` works on `SELECT`/`WITH`/`VALUES` and keeps the first cell of the first row: integer, text, or NULL (also when there is no row).
- `when`: `op` is `eq`, `ne`, `lt`, `le`, `gt`, `ge` with a `value`, or `is_null`, `not_null` without. A variable that was never saved makes it false.
- Only plain `?` placeholders. `params` has one entry per `?`: a literal, `{ param = 0 }` (instance param by index), or `{ var = "used" }`.
- Invariants: one query each, with `kind = "empty"` (no rows allowed) or `expected = <int or string>` (compared with the first cell). They run after both connections have finished.
- No `SAVEPOINT`/`RELEASE`/`ROLLBACK TO`, and no `PRAGMA` inside a transaction. Leave out a nested savepoint pair; write an outermost one as `BEGIN`/`COMMIT`.

**Useful invariants**

| Check | Query (with `kind = "empty"`) |
|---|---|
| Nothing taken twice | `SELECT job_id FROM claims GROUP BY job_id HAVING count(*) > 1` |
| Never negative | `SELECT id FROM accounts WHERE balance < 0` |
| Stored total matches its rows | `SELECT a.id FROM accounts a LEFT JOIN entries e ON e.account_id = a.id GROUP BY a.id HAVING a.balance <> coalesce(sum(e.amount), 0)` |
| Limit respected (count the rows, not a counter) | `SELECT e.id FROM events e JOIN tickets t ON t.event_id = e.id GROUP BY e.id HAVING count(*) > e.seats` |

**"unsupported SQLite feature"** means the pinned bsqlite cannot run that SQL. Rewrite it; the race is usually unaffected, but say what you changed:

- Schema: make `DEFAULT (datetime('now'))` and other `DEFAULT (expression)` a constant (`DEFAULT CURRENT_TIMESTAMP` is fine). Leave out expression indexes unless they are `UNIQUE`, tables the operation does not touch, and `sqlite_sequence`. No upsert inside triggers.
- Queries: no `coalesce(sum(...), 0)` inside a subquery that refers to the outer row (use the join above; plain `sum` or `count(*)` works). No `WITH RECURSIVE`, `RIGHT`/`FULL`/`NATURAL` joins, `GLOB`/`REGEXP`/`MATCH`, `json_each`, custom collations, or `WITH` before `INSERT`/`UPDATE`/`DELETE`.

## 4. Check and interpret

```sh
bloodwitness check redeem.toml --repro redeem_repro.py    # add --json for one JSON object on stdout
python3 redeem_repro.py                                   # after a finding: exit 1 = the bug reproduces
```

Give each scenario its own `--repro` path. The default is `repro.py`, which the next finding overwrites and a clean check leaves alone.

| Status | Exit | Meaning | What to do |
|---|---|---|---|
| `finding` | 1 | A shrunk schedule violates an invariant, and `repro.py` failed on stock SQLite. | Read the schedule and run `repro.py`. Confirm that the app really overlaps these statements. Model the fix (`BEGIN IMMEDIATE`, one conditional `UPDATE`, a constraint) in a copy and check that too. |
| `clean` | 0 | No violation in the interleavings of this model. | Not a proof. Run the control below before you report it. |
| `bounded_clean` (**BOUNDED**) | 0 | Stopped at `max_schedules`: only N of M were explored. | Raise `--max-schedules N` (at most 100000) or remove steps. |
| `stale_aborts` | 0 | No violation, but SQLite aborted a transaction with "database is locked": it had read, another connection committed, then it wrote. A busy timeout does not help. | Not clean: tell the user. Fix with `BEGIN IMMEDIATE`, or retry the whole transaction (`on_stale_snapshot = "retry"`). For a `repro.py`, set `on_stale_snapshot = "fail"` under `[connection]`. |
| `serial_bug` | 2 | It already fails with no concurrency. | Fix the scenario: seed rows, invariant, or a missing step. Or the app is wrong even for one user. |
| `unverified` | 2 | Failed in bsqlite, but not on stock SQLite. | Not a finding. Do not report it as one. |
| `not_reproduced` | 2 | `replay` only: the token no longer fails. | Run `check` again. |
| `error` | 2 | Scenario, unsupported SQL, file, or Python problem. | Fix what the message names. |

**Control for `clean`:** copy the scenario, take away what protects it, and check the copy. It should become a `finding`. If it stays clean, the invariant or the seed rows do not capture the race, and the first result means nothing. What to take away: the `BEGIN` and `COMMIT` steps, or, where one conditional `UPDATE ... WHERE qty >= 1` does the work, that condition (split it into a `SELECT` with `save` and a write of the computed value).

**Constraints.** A step that a `UNIQUE` or `CHECK` constraint rejects ends its schedule and counts as a `tx failure`, not as a violation. So a clean result with tx failures means that the constraint stopped the race and the app gets an error there.

**Lock waits.** The model assumes that a blocked connection waits until the other one commits. That holds with a busy timeout for `BEGIN IMMEDIATE`, for writes outside a transaction, and when a transaction's first statement writes. It does not hold for a transaction that has already read: its write fails at once with "database is locked", whatever the timeout. That usually shows up as `stale_aborts`, but not when the other transaction holds the lock and commits nothing. So mention plain `BEGIN` + read + write as a risk even if the check is clean. With no busy timeout, any blocked statement fails. The `busy_timeout=0ms` in the report is how the tool itself runs, not a setting to match to the app.

## 5. Report

- Say "bounded schedule exploration (N of M interleavings, depth d)" and "reproduces on stock SQLite 3.x". For `clean`, say "no violation in the explored interleavings", not "safe" or "correct". Never claim a proof, exhaustive correctness, SQLite fidelity, or Jepsen-style results.
- Say what the model leaves out: two connections in one process, one statement at a time, only the SQL you wrote down. Locks, retries, and side effects in the app are not in it. State what you found when you looked for them.
- If the app has a lock that prevents a finding, say so first: the SQL races, but the lock prevents it as long as there is one process and every caller takes it. That is a weakness, not a bug the user has today.
- Give the user the scenario and `repro.py`, and list where the scenario differs from the app: changed defaults, tables left out, model-only tables. Do not commit `.blood/`.
- Shrinking is greedy: the schedule is small, not minimal, and tied to the first violated invariant.

## More detail (in a bloodwitness checkout)

`docs/DESIGN.md` §1 (every scenario rule) and §5 (CLI and JSON fields), `docs/BSQLITE-NOTES.md` (SQL subset), `README.md` (limitations), `examples/booking.toml` and `examples/booking_fixed.toml` (a bug and its fix), `templates/invariants/` (`no_overlap.toml`, `non_negative.toml`, `row_count_preserved.toml`, `unique_claim.toml`, `total_matches_rows.toml`, `limit_respected.toml`; commented snippets). In CI, `action.yml` checks scenarios as a GitHub Action.
