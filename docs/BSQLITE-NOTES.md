# bsqlite realism probe notes (v0.1)

Evidence for the README, examples, and verification report. Everything under
**Verified** was measured on this machine with:

- Blood `0.0.19` (`#5e13f0cd`), locked `bsqlite` package
  (`blake3:4f8d49e1...`, loaded from `.blood/pkgs/4f8d49e1.../`). Upstream's
  current source (`988de6d` when this was written) differs in several features; see
  caveat at the end.
- A scratch probe program (not in this repository) using `provide { std.sys.MemFs,
  Clock.Fixed }`. Outputs below are verbatim excerpts.
- Stock SQLite probe: `tests/host/probe_bsqlite_semantics.py` (Python 3.14.10,
  `sqlite3` 3.54.1), exit 0, all 36 checks matched.

The scenario-facing conclusions (which claims to make, what to narrow) are in
§9. Assumptions and untested areas are kept separate in §10.

## 1. Fresh writer, DDL, and schema features

`Database.open_writer(path, "/")` creates a fresh DB. `PRAGMA journal_mode=WAL;
PRAGMA wal_autocheckpoint=0;` works through `exec`. A realistic combined schema
(rooms/bookings with `PRIMARY KEY`, `NOT NULL`, `CHECK`, `DEFAULT`, `UNIQUE`,
`REFERENCES`, composite `UNIQUE`, composite `INDEX`, `AUTOINCREMENT`, `STRICT`
and a `WITHOUT ROWID` ledger with composite PK and `CHECK`) executed with
`OK`.

| Feature | Result | Evidence / error |
|---|---|---|
| `PRIMARY KEY` (inline and composite), `NOT NULL`, `CHECK`, `DEFAULT` | accepted | `DDL pk_notnull_default_check :: OK` |
| `UNIQUE`, composite `UNIQUE` | accepted | `DDL unique_composite :: OK` |
| `FOREIGN KEY ... REFERENCES` clause | accepted | `DDL foreign_key_clause :: OK` |
| `CREATE [UNIQUE] INDEX`, composite, partial (`WHERE`), `IF NOT EXISTS` | accepted | `DDL create_index_* :: OK`, `partial_index :: OK` |
| `STRICT` table (with `INTEGER PRIMARY KEY`, types) | accepted | `DDL strict_table :: OK` |
| `WITHOUT ROWID` (single/composite PK, `WITHOUT ROWID, STRICT`) | accepted | `DDL without_rowid* :: OK` |
| `AUTOINCREMENT` (`sqlite_sequence` populated) | accepted | `DDL autoincrement :: OK` |
| generated columns `GENERATED ALWAYS AS (...) VIRTUAL` / `STORED` | accepted; simple select returns computed value | `SQL generated_virtual_value :: OK|rows=1|first=[6]` (same for stored) |
| `CREATE TRIGGER`, `CREATE VIEW` | accepted | `DDL trigger :: OK`, `view :: OK` |
| `COLLATE NOCASE UNIQUE` | accepted; duplicate case-variant rejected | `ERR Constraint|text=constraint failed|ckind=Option.Some { value: ConstraintKind.Unique }` |
| `DEFAULT CURRENT_TIMESTAMP` | accepted; fixed clock value `2026-12-15 16:00:00` | `SQL default_current_timestamp_value :: ... first=[2026-12-15 16:00:00]` |
| `ALTER TABLE ... ADD COLUMN ... DEFAULT` | accepted | `DDL alter_add_column :: OK` |
| **expression index** `CREATE INDEX i ON t(a+1)` | **rejected** | `ERR Unsupported|text=unsupported SQLite feature` |
| **`CREATE TABLE ... AS SELECT`** | **rejected** | `ERR Unsupported|text=unsupported SQLite feature` |
| **`CREATE TEMP TABLE`** | **rejected** | `ERR Unsupported|text=unsupported SQLite feature` |

`PRAGMA foreign_keys` defaults **OFF** on each connection. `PRAGMA
foreign_keys=ON` inside the same `exec` enforces FK and raises
`Constraint` with `ConstraintKind.ForeignKey`. Connection-local PRAGMAs do
**not** persist in the copied template DB (see §5).

## 2. SQL subset matrix (verified)

Accepted through `query`/`query_params`/`exec`/`exec_params` as noted:

| SQL feature | Result |
|---|---|
| `SELECT count(*)`, `GROUP BY ... HAVING`, subquery in `FROM` | accepted |
| `CASE WHEN`, scalar subquery in `CASE`/`SELECT`/`WHERE` | accepted |
| correlated SELECT projection, correlated `EXISTS`/`IN` predicates | accepted (`OK|rows=...`) |
| `WITH` (non-recursive), `VALUES`, `UNION [ALL]`, `INTERSECT`, `EXCEPT` | accepted |
| `INNER JOIN`, `LEFT JOIN`, `ORDER BY ... LIMIT/OFFSET` | accepted |
| `LIKE`, `COALESCE`/`IFNULL`/`sum`/`max`/`min`, window `row_number() OVER` | accepted |
| `INSERT ... ON CONFLICT DO UPDATE` / `DO NOTHING` (also with `?` params) | accepted |
| `INSERT OR IGNORE` / `REPLACE`, `UPDATE ... WHERE`, `DELETE ... WHERE` | accepted |
| `INSERT ... SELECT`, `INSERT ... DEFAULT VALUES` | accepted |
| `UPDATE ... SET x = (SELECT ...)` correlated scalar subquery | accepted |
| correlated scalar subquery in `WHERE` with `sum(x)` or `count(*)` | accepted |
| the same with `coalesce(sum(x), 0)` | `Unsupported`; use `LEFT JOIN ... GROUP BY ... HAVING` |
| `INSERT/UPDATE/DELETE ... RETURNING` via `exec` and `exec_params` | accepted; `exec` returns `changes=1, rows=1` |
| `SAVEPOINT` / `ROLLBACK TO` / `RELEASE` | accepted by bsqlite, but rejected in scenarios (§13) |
| `PRAGMA ...` via `exec` (e.g. `PRAGMA table_info(t)`, `wal_checkpoint(TRUNCATE)`) | accepted; result rows discarded (`rows=0`) |
| `glob()` scalar **function** | accepted (`SELECT glob('1*', ...)`) |

Rejected / limited (exact bsqlite error names and `error_text`):

| SQL feature | Error |
|---|---|
| `WITH RECURSIVE` | `Unsupported` — `unsupported SQLite feature` |
| `WITH ... INSERT`/`UPDATE`/`DELETE` | `Sql` — `SQL syntax error at byte N` |
| `RIGHT JOIN`, `FULL JOIN`, `NATURAL JOIN` | `Unsupported` — `unsupported SQLite feature` |
| `GLOB`, `REGEXP`, `MATCH` **operators** | `Unsupported` — `unsupported SQLite feature` |
| `UPDATE a SET ... FROM b WHERE ...` | `NotFound` — `not found` (odd class; use a correlated `SET (SELECT ...)` or separate steps) |
| `PRAGMA ...` via `Database.query`/`query_params` (`journal_mode`, `table_info`, `foreign_keys`, `wal_autocheckpoint`) | `Sql` — `SQL syntax error at byte 0` on the locked v0.0.19 package |

Note: the locked package's `README.md` differs from upstream's current
README; the latter documents query-PRAGMA support added after the locked
snapshot. Do not promise `PRAGMA` step queries or unseen features in v0.1 docs.

## 3. Binding, arity, and errors

From the probe output:

- Exact positional `?`: `OK`. `?1` numbering and reuse `?1, ?1`: `OK`.
  Named `:a, :b` with positional params: **accepted** in the locked package
  (the scenario format rejects both numbered and named placeholders).
- Fewer params, extra params, or **any param with zero placeholders**:
  `Usage` — `usage error` (`exec_params` and `query_params` both exact-arity).
- Multi-statement SQL in `exec_params`: `Usage` (single statement only).
  Trailing `;` and trailing `-- comment` are accepted by `exec_params`/
  `query_params`.
- `SELECT` passed to `exec_params` executes and discards rows; its returned
  `changes()` can be a **stale value from earlier DML** (observed `changes=2`),
  not `0`. Only use `exec_params` for non-row-returning steps.
- `exec` on `INSERT ... RETURNING` works and returns `rows=1, changes=1`.

Constraint errors reach `exec_params` as `.Constraint` (`error_text` always
`constraint failed`; detailed SQLite text is not exposed). `Database.last_constraint_kind()`
gives the subkind:

| Case | bsqlite | Stock SQLite code |
|---|---|---|
| duplicate UNIQUE | `Constraint`, `ConstraintKind.Unique` | `2067 SQLITE_CONSTRAINT_UNIQUE` |
| duplicate PK | `Constraint`, `ConstraintKind.PrimaryKey` | — |
| NULL into NOT NULL | `Constraint`, `ConstraintKind.NotNull` | — |
| `CHECK (balance >= 0)` violated | `Constraint`, `ConstraintKind.Check` | `275 SQLITE_CONSTRAINT_CHECK` |
| FK orphan with `foreign_keys=ON` | `Constraint`, `ConstraintKind.ForeignKey` | — |
| STRICT wrong type (`'oops'` into INT) | `Constraint`, `ConstraintKind.DataType` | — |

Inside an explicit transaction, a constraint failure aborts only the statement:
`in_tx_after=true`, prior writes remain (`bal_in_tx=5`), and `COMMIT` succeeds;
outside a transaction the connection remains usable. This matches SQLite's
default `ABORT` conflict behavior.

## 4. Busy / WAL / transaction semantics (bsqlite)

Verbatim evidence (`== BUSY / SNAPSHOT / WAL FILE PROBES ==`):

- Autocommit check-then-insert: both read 0, both inserts `OK`, invariant count
  of overlapping groups `= 1`.
- `BEGIN IMMEDIATE` held by A: B's `BEGIN IMMEDIATE` and `BEGIN EXCLUSIVE` both
  fail `.Busy` (`database is locked`); B's autocommit `UPDATE` and
  `exec_params` `UPDATE` fail `.Busy`; B's `SELECT` still works and sees the
  last committed value (0), including after A's uncommitted `UPDATE`; after A
  commits, B sees 7 and a retried `BEGIN IMMEDIATE` succeeds.
- `BEGIN DEFERRED` stale snapshot: both read 0; A updates to 1 and commits; B's
  read still returns 0; B's `UPDATE` fails `.Busy`; `in_tx_after_busy=true`;
  `ROLLBACK` succeeds (`in_tx_after_rollback=false`); final value 1. Same for a
  stale `INSERT` (`.Busy`, tx stays open, no row added). A read-only `COMMIT`
  after the Busy **also succeeds** and clears the transaction (both bsqlite
  and stock SQLite); a later `ROLLBACK` then fails `.Transaction`
  (`invalid transaction state`).
- Closing a connection with an open write transaction releases the lock and
  rolls back (`v=0`), and another writer can then `BEGIN IMMEDIATE`.
- `Database.open(path)` is read-only and usable as a fresh invariant reader:
  after writers close it reads committed rows (`OK|v=42`). While a writer is
  open it sees committed state, not uncommitted changes, and sees new commits
  on its next statement (`ro_v_initial=1 ... ro_v_after_commit=2`). Writes and
  `BEGIN IMMEDIATE` on a reader fail `.Transaction` (`invalid transaction
  state`); plain `BEGIN; SELECT; COMMIT` succeeds. Opening a missing path gives
  `.Io` (`i/o error`), not `.NotFound`.

### Busy classification caveats

`bsqlite.Error` exposes only one `.Busy` variant, with `error_text` always
`database is locked`. There is **no public extended code** (stock SQLite
distinguishes `SQLITE_BUSY = 5` from `SQLITE_BUSY_SNAPSHOT = 517`, and the
message is the same). The engine's heuristic (writer tracking +
`has_read && !has_write` inside an explicit transaction) therefore cannot be
checked against `err_ext` from the public API. The probes confirm the two
observable shapes it relies on:

- stale snapshot: connection is in an explicit transaction, has read, has not
  written; write returns `.Busy`; `is_in_transaction()` stays true;
- contention: other connection holds `writer_conn`, or `BEGIN IMMEDIATE` fails
  before opening a transaction (`is_in_transaction()` remains false; verified
  in stock SQLite; bsqlite tests assert the same).

Folded-wait honesty: stock SQLite with `timeout=0` / `PRAGMA busy_timeout=0`
returns error code 5 in ~0.015 ms for a contended `BEGIN IMMEDIATE` or
autocommit write; it does not wait. bloodwitness folds that candidate into the
post-commit order, which models an app that retries or uses a positive
`busy_timeout`, not an app that treats `SQLITE_BUSY` as fatal. README must say
so.

## 5. WAL file lifecycle and template copying (critical engine finding)

**Verified: `Database.close` does not checkpoint the WAL.**

```
WAL file_lifecycle :: create=OK after_close main=4096 wal_exists=true shm_exists=false wal_len=12392 shm_len=999999
WAL template_no_checkpoint_copy :: create=OK main=4096 wal=12392 copy_read=ERR:NotFound|text=not found
WAL copy_before_close :: wal_present_while_open=true before_len=4096 after_len=4096 bytes_equal=true
  copy_before_read=ERR NotFound|text=not found  copy_after_read=ERR NotFound|text=not found
WAL copy_main_plus_wal :: main_len=4096 wal_len=12392 copy_main_plus_wal_read=OK:1
```

Consequences:

- Copying only main-DB bytes after closing a fresh WAL template **loses the
  schema and data** (they live in `-wal`; main stays 4096 bytes). This affects
  the DESIGN §2 `create_template` flow (close writer, `Fs.read` main bytes).
  Without a fix, every `/bw-run-<id>.db` copy is missing its tables. (It also
  means the old exp2 `TIMING2 ... bad=0` figure was a false positive: its
  `copy_round` treats positive error codes `<= 100` as not-bad, so the
  `4.94 ms/round` was a failing query loop, not a real schedule.)
- Adding `PRAGMA wal_checkpoint(TRUNCATE)` before close (or `PASSIVE`, which
  also produced a readable main copy) makes the main file self-contained:

```
WAL template_checkpoint_copy :: create=OK main=8192 hdr=[ver=2,2 page=4096] wal_len_after_close=0
  wal_exists=true copy_read=OK:1
WAL copy_after_checkpoint_20x :: template_wal_exists=true template_shm_exists=false
  copy0_wal_exists=true copy0_shm_exists=false rounds=20 bad=0 template_bytes=12288
```

- After checkpoint + close, a 0-byte `-wal` may remain next to the template;
  `-shm` is removed. Copying only main bytes (as the engine does) avoids
  leftovers at run paths. The copy's header has WAL format `ver=2,2`; when two
  writers open the copy they create their own `-wal`, and all 20 rounds of
  double-check-then-insert + fresh-read invariant succeeded.
- Alternative: copy main **and** `-wal` bytes; read-only open then worked
  (`copy_main_plus_wal_read=OK:1`). Not recommended for the engine: checkpoint
  is simpler and yields one artifact.
- **Engine note for orchestrator:** `src/engine.blood` (DESIGN §2) should
  execute `PRAGMA wal_checkpoint(TRUNCATE)` (or otherwise copy WAL) before
  closing the template writer; document the contract change in DESIGN/commit.
  Run paths must stay unique so stale `-wal`/`-shm` files are never reused.

### Foreign-key PRAGMA persistence

```
WAL fk_pragma_not_persisted :: fresh_writer_after_template_pragma_on orphan_insert=OK (FK NOT enforced)
  after_per_connection_pragma=ERR Constraint|text=constraint failed
```

`PRAGMA foreign_keys=ON` in `schema` runs only on the template-creation
connection; new evaluation connections default OFF, as does stock Python
(`PRAGMA foreign_keys` -> 0). Scenarios therefore set `[connection] foreign_keys`,
which the engine and the emitted repro apply to every connection, and a
`PRAGMA foreign_keys` in `schema` or `data` without that setting is rejected
(DESIGN §1). Other connection-local PRAGMAs in `schema` still have no effect on the
instance connections.

## 6. Stock SQLite probe (honest contrast)

`python3 tests/host/probe_bsqlite_semantics.py` (exit 0, 36 checks) records
(abridged; full output in `tests/host/probe_bsqlite_semantics.py` run):

```
autocommit double-booking: reads=(0,0) rows=2 overlap_groups=1
autocommit oversell: reads=(1,1) orders=2 final_qty=-1 negative_stock=1
autocommit ledger: reads=(10,10) final_balance=-6 negative_balance=1
CHECK race: reads=(10,10) second_writer=IntegrityError code=275 name=SQLITE_CONSTRAINT_CHECK
  msg="CHECK constraint failed: balance >= 0" final_balance=2
UNIQUE race: second_writer=IntegrityError code=2067 name=SQLITE_CONSTRAINT_UNIQUE
  msg="UNIQUE constraint failed: bookings.room, bookings.day" rows=1
BEGIN DEFERRED: stale reads=(0,0,0); stale write OperationalError code=517
  name=SQLITE_BUSY_SNAPSHOT msg="database is locked" in_tx=True; rows=1 overlap=0;
  read-only COMMIT after busy succeeds
BEGIN IMMEDIATE contention: code=5 name=SQLITE_BUSY msg="database is locked"
  in_tx=False; autocommit write under lock also code=5; reader sees 0 then 7 after commit
fresh connection foreign_keys=0; journal_mode=wal; read-only read=42; read-only write
  code=8 name=SQLITE_READONLY msg="attempt to write a readonly database"
```

This reproduces the bsqlite observations and explains the folded-wait model:
with `busy_timeout=0`, stock SQLite reports `SQLITE_BUSY` immediately; with
`BEGIN DEFERRED`, stock SQLite reports `SQLITE_BUSY_SNAPSHOT` (517), not a
double booking. `bsqlite` reports both as `.Busy`, so classification must be
structural.

## 7. Constraint realism (important for findings)

`CHECK (balance >= 0)` and `UNIQUE(room, day)` **prevent** the corresponding
invariant from being violated: the second writer gets a constraint error
(TxFailed), the invariant holds, and bloodwitness reports no finding. The
canonical `booking.toml` and ledger-style examples must therefore omit the
protective `UNIQUE`/`CHECK` constraints (and instead express the invariant as
a query), or explicitly expect a TxFailed outcome rather than a finding. Stock
SQLite shows the same behavior (codes 275 and 2067 above); this is not a
bsqlite quirk.

Also note `BEGIN DEFERRED` changes the race shape: check-then-act wrapped in a
single deferred transaction gets stale-snapshot `.Busy` rather than
double-booking, so the double-booking scenario must use autocommit steps (as
the canonical examples do), while `BEGIN IMMEDIATE` serializes and yields
lock-waits folded onto post-commit orders.

## 8. Timings (MemFs, measured on this machine)

Full probe includes 100 template creations and 300 evaluate-style rounds
(copy 12,288-byte checkpointed template, open two writers, 4-step booking
check-then-insert, close, open fresh read connection, evaluate overlap
invariant). All rounds `ok`:

| Mode | Template creation (per op) | Evaluate-style round (per op) |
|---|---|---|
| release (`blood run --release`) | ~0.27 ms (100 rounds, 26.6 ms) | ~0.78 ms (300 rounds, 234 ms) |
| dev (`blood run` default) | ~4.1 ms (100 rounds) | ~18.5 ms (300 rounds) |

Release throughput is ~1,280 rounds/s on this probe, above the 100
schedules/s target; dev-build numbers are much slower and are not
representative of the release CLI. Stock-Python process startup for
`stock_verify` is additional and was not timed here. Template creation must
include the checkpoint (see §5).

## 9. README / claims recommendations

Verified claims we can make:

- Fresh WAL DB creation and the listed DDL/SQL subset work in pure-Blood
  bsqlite over `MemFs`; representative schemas with PK/NOT NULL/CHECK/DEFAULT/
  FK/UNIQUE/indexes/STRICT/WITHOUT ROWID/AUTOINCREMENT/generated columns work.
- Two writer connections reproduce autocommit check-then-act double booking,
  oversell, negative balance; `BEGIN IMMEDIATE` contention and autocommit
  writes return `.Busy`; `BEGIN DEFERRED` stale writes return `.Busy` and keep
  the transaction open; read-only `Database.open` serves fresh snapshots;
  constraint errors surface as `.Constraint` with `last_constraint_kind`.
- Stock Python `sqlite3` reproduces the bookkeeping-free races and produces
  codes 5 and 517 for the lock/snapshot cases.

Things to narrow / state explicitly:

- **Subset, not SQLite fidelity:** no `WITH RECURSIVE`, `RIGHT`/`FULL`/`NATURAL`
  joins, `GLOB`/`REGEXP`/`MATCH` operators, expression indexes, `CREATE TABLE
  AS SELECT`, `TEMP` tables, or `UPDATE ... FROM` (returns `NotFound`);
  `PRAGMA` query steps fail with `Sql at byte 0` on the locked package. Do not
  use "SQLite-faithful" or claim general schema support.
- **Folded lock-waits:** say lock-wait candidates are folded to post-commit
  order, assuming the app waits/retries; a bare `busy_timeout=0` app would
  instead see `database is locked` (stock code 5). State this in Limitations.
- **Stale snapshots are reported apart from invariant violations:** they match stock
  517 and get the status `stale_aborts`, or a stock-verified finding if the scenario
  sets `on_stale_snapshot = "fail"`.
- **One `.Busy`, no 517 code:** classification is heuristic (tx/read/write
  tracking); mention error taxonomy limits. bsqlite's `Constraint` message is
  generic (`constraint failed`); subkind is available separately.
- **Constraints preempt findings:** document that `CHECK`/`UNIQUE` make bad
  writes TxFailed instead of invariant violations; examples rely on unconstrained
  tables plus invariant queries.
- **Internal template copy requires checkpoint:** user-invisible if engine
  adds it, but note in verification/engine docs; do not cite the old
  `4.94 ms/round` figure.
- **Locked bsqlite vs upstream:** upstream was at `988de6d`
  (newer) while `package.lock` pins bsqlite `4f8d49e1...` (753-line
  `database.blood`, no query-PRAGMA or listed later features). Tailor README
  limitations to the locked package; if upgrading later re-run these probes.
- **Clock:** bsqlite's clock defaults/`Clock.Fixed` gave deterministic
  `2026-12-15 16:00:00` for `CURRENT_TIMESTAMP`; stock SQLite uses live time.
  If scenarios use date/time defaults, stock repro output can differ in that
  column (not tested for finding equivalence).
- **FK pragma:** connection-local; use `[connection] foreign_keys = true` if the app
  enforces foreign keys. Stock Python default is also 0.

## 10. Assumptions and not verified

- Probes ran on `MemFs` with two connections in one process and `Clock.Fixed`;
  host-file locking, checkpoint concurrency, `busy_timeout` sleeping, 3+
  connections, crash/recovery, FTS5/virtual tables, `json_each`/`json_tree`,
  UTF-16, `VACUUM`, trigger-body edge cases, and expression/generated-column
  edge cases were not exhaustively tested (simple VIRTUAL/STORED select did
  work, contrary to the older README's general warning).
- `ATTACH`, super-journals, rollback-journal mode (`DELETE`) concurrency, and
  Windows/macOS lock differences were not probed.
- Timing numbers are single-machine, in-process MemFs measurements; release
  vs dev differences are real but machine-dependent. Stock-verification
  process startup cost was not measured.
- `last_constraint_kind()` was verified as a read after each catch by the
  probe; whether it resets as documented in every case was not re-audited.

## 11. Schemas of real applications (2026-12-23)

Schema and migration files were taken from the default branches of these projects on
2026-12-23. The migrations were applied with stock SQLite, and the resulting tables,
indexes, triggers, and views were loaded as one scenario `schema`. "Constant defaults"
means computed defaults such as `DEFAULT (strftime('%s','now'))` were replaced by a
constant.

| Project | Objects loaded as is | With constant defaults | What fails |
|---|---|---|---|
| Vaultwarden | 32 of 32 | 32 of 32 | |
| Headscale | 15 of 15 | 15 of 15 | |
| Karakeep | 133 of 137 | 133 of 137 | one table with no comma between two `FOREIGN KEY` clauses, which SQLite tolerates, and its three indexes |
| Atuin (four databases) | 31 of 36 | 32 of 36 | an expression index; the AI session `messages` table and its two indexes; one computed default |
| Codex (seven databases) | 85 of 91 | 85 of 91 | upserts inside three triggers; three expression indexes |
| opencode (two small databases) | 6 of 6 | 6 of 6 | |
| Total | 302 of 317 | 303 of 317 | |

This covers loading a schema, not running the applications' transactions. opencode's
main migrations are not included: 35 statements failed on stock SQLite in the test
harness, so there was no reference to compare with. The failures are errors that name the
statement, so none of them can produce a wrong result. A scenario needs only the tables
its transactions touch, so an object that does not load can usually be left out or
rewritten:

- `DEFAULT (expression)`: use a constant default, or insert the value explicitly.
- Expression index: leave it out, unless it is `UNIQUE` and the race depends on it.
- Upsert inside a trigger: `INSERT OR IGNORE` the initial row, then `UPDATE` it. (`INSERT
  ... SELECT ... WHERE NOT EXISTS` inside a trigger is not supported either.)

Upstream has since added `DEFAULT (expression)`, but 0.0.19 is the latest release.

## 12. Snapshot timing of `BEGIN DEFERRED` (differs from SQLite)

SQLite does nothing at `BEGIN DEFERRED`: the first statement that uses the database takes
the read snapshot. bsqlite 0.0.19 takes it at `BEGIN`. When the other connection commits
between the `BEGIN` and the first read, SQLite sees the new data and can write, while
bsqlite sees the old data and its write fails with `.Busy`. Without a workaround,
bloodwitness would count aborts that SQLite does not have, and would never check the
invariants of those schedules.

The engine holds the `BEGIN` back until the connection's next statement that uses the
database (DESIGN §2). A query without `FROM`, such as `SELECT datetime('now')`, does not
count, as in SQLite.

`tests/host/test_differential.py` checks this and the other outcome classes: it runs every
interleaving of the examples and of random scenarios on stock SQLite as well and compares
the counts. On 2026-12-23, 2,400 random scenarios gave no difference with SQLite 3.54.1.

## 13. Other differences found by the differential tests

A sweep of statement forms against SQLite 3.54.1 (2026-12-23) found these. The forms that
match are in `test_statement_forms_match_stock_sqlite`.

| Statement | Difference | bloodwitness |
|---|---|---|
| `SAVEPOINT`, `RELEASE`, `ROLLBACK TO` | the snapshot is taken too early, and a write inside a savepoint does not notice a stale snapshot | rejected with the rewrite |
| `PRAGMA` inside a transaction | some take a read snapshot in SQLite and some do not | rejected; run it before `BEGIN` |
| `WITH ... INSERT`/`UPDATE`/`DELETE` | syntax error in bsqlite | error |
| `json_each`, `json_tree` | unsupported in every form tried; `json_extract` works | error |
| `EXPLAIN`, `ANALYZE` | unsupported | error |
| `DELETE FROM t` without `WHERE` when `t` is already empty | takes no write lock, so a stale-snapshot abort is missed | **not detected** |
| `DROP TABLE IF EXISTS` on a missing table | bsqlite takes a write lock, SQLite does not: extra lock waits | not detected |
| query whose `FROM` names no table, such as `SELECT * FROM (SELECT 1)` | counted as a read, so an abort can be reported that SQLite does not have | not detected; rejected by stock verification under `fail` |
| `PRAGMA wal_checkpoint` as a step | different outcome counts while the other connection is active | not detected |

Leaving out a nested `SAVEPOINT`/`RELEASE` pair is safe: on stock SQLite, all 2,772
interleavings of three nested scenarios had the same outcome with and without the pair, and
an outermost pair behaved exactly like `BEGIN`/`COMMIT`.
