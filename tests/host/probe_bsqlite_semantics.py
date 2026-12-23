#!/usr/bin/env python3
"""Stock-SQLite semantics probe for bloodwitness (stdlib only).

Run directly:

    python3 tests/host/probe_bsqlite_semantics.py

It uses two stock ``sqlite3`` connections on one WAL database with
``isolation_level=None``, ``timeout=0.0`` and ``PRAGMA busy_timeout=0`` and
records what SQLite 3 actually does for the concurrency patterns bloodwitness
models:

1. Autocommit check-then-act double booking (no UNIQUE constraint).
2. Autocommit oversell of inventory (no CHECK constraint).
3. Autocommit withdrawal that drives a ledger balance negative (no CHECK).
4. The same races when a UNIQUE or CHECK constraint exists: the bad write
   fails with a constraint error instead of producing an invariant violation.
5. BEGIN DEFERRED check-then-act under WAL: the stale writer gets
   SQLITE_BUSY_SNAPSHOT (517), not a second successful insert.
6. BEGIN IMMEDIATE contention: the second writer gets SQLITE_BUSY (5) with
   busy_timeout=0; a reader still sees the last committed snapshot.
7. Connection-local PRAGMA foreign_keys default and read-only connections.

The script prints one line per observation and exits 0 only if every
expectation matches.  It writes only inside a temporary directory.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time


def connect_rw(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, isolation_level=None, timeout=0.0)
    con.execute("PRAGMA busy_timeout=0")
    return con


def connect_ro(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(
        f"file:{path}?mode=ro", uri=True, isolation_level=None, timeout=0.0
    )
    con.execute("PRAGMA busy_timeout=0")
    return con


def make_db(path: str, schema: str, data: str = "") -> None:
    con = sqlite3.connect(path, isolation_level=None, timeout=0.0)
    try:
        mode = con.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if mode.lower() != "wal":
            raise AssertionError(f"could not enable WAL, got {mode!r}")
        con.execute("PRAGMA wal_autocheckpoint=0")
        con.executescript(schema)
        if data:
            con.executescript(data)
    finally:
        con.close()


def explain(exc: BaseException) -> dict:
    return {
        "type": type(exc).__name__,
        "code": getattr(exc, "sqlite_errorcode", None),
        "name": getattr(exc, "sqlite_errorname", None),
        "msg": str(exc),
    }


CHECKS = 0
FAILURES: list[str] = []


def record(case: str, detail: str, ok: bool = True) -> None:
    global CHECKS
    CHECKS += 1
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {case}: {detail}")
    if not ok:
        FAILURES.append(f"{case}: {detail}")


def expect_eq(case: str, got, want) -> None:
    record(case, f"got={got!r} want={want!r}", got == want)


def case_double_booking(tmp: str) -> None:
    path = os.path.join(tmp, "booking.db")
    make_db(
        path,
        "CREATE TABLE bookings("
        " id INTEGER PRIMARY KEY, room INTEGER NOT NULL, day INTEGER NOT NULL,"
        " who TEXT NOT NULL);",
    )
    a = connect_rw(path)
    b = connect_rw(path)
    try:
        ra = a.execute(
            "SELECT count(*) FROM bookings WHERE room=1 AND day=5"
        ).fetchone()[0]
        rb = b.execute(
            "SELECT count(*) FROM bookings WHERE room=1 AND day=5"
        ).fetchone()[0]
        a.execute("INSERT INTO bookings(room,day,who) VALUES(1,5,'alice')")
        b.execute("INSERT INTO bookings(room,day,who) VALUES(1,5,'bob')")
        overlaps = a.execute(
            "SELECT count(*) FROM ("
            " SELECT room, day FROM bookings GROUP BY room, day HAVING count(*) > 1)"
        ).fetchone()[0]
        rows = a.execute("SELECT count(*) FROM bookings").fetchone()[0]
        expect_eq("autocommit double-booking reads", (ra, rb), (0, 0))
        expect_eq("autocommit double-booking inserted rows", rows, 2)
        expect_eq("autocommit double-booking overlap groups", overlaps, 1)
    finally:
        a.close()
        b.close()


def case_oversell(tmp: str) -> None:
    path = os.path.join(tmp, "oversell.db")
    make_db(
        path,
        "CREATE TABLE inventory(id INTEGER PRIMARY KEY, qty INTEGER NOT NULL);"
        "CREATE TABLE orders("
        " id INTEGER PRIMARY KEY, sku INTEGER NOT NULL, qty INTEGER NOT NULL);",
        "INSERT INTO inventory(id, qty) VALUES(1, 1);",
    )
    a = connect_rw(path)
    b = connect_rw(path)
    try:
        qa = a.execute("SELECT qty FROM inventory WHERE id=1").fetchone()[0]
        qb = b.execute("SELECT qty FROM inventory WHERE id=1").fetchone()[0]
        # Both read qty=1 and pass the application's stock check.
        a.execute("INSERT INTO orders(sku, qty) VALUES(1, 1)")
        a.execute("UPDATE inventory SET qty = qty - 1 WHERE id=1")
        b.execute("INSERT INTO orders(sku, qty) VALUES(1, 1)")
        b.execute("UPDATE inventory SET qty = qty - 1 WHERE id=1")
        qty = a.execute("SELECT qty FROM inventory WHERE id=1").fetchone()[0]
        orders = a.execute("SELECT count(*) FROM orders").fetchone()[0]
        neg = a.execute(
            "SELECT count(*) FROM inventory WHERE qty < 0"
        ).fetchone()[0]
        expect_eq("autocommit oversell reads", (qa, qb), (1, 1))
        expect_eq("autocommit oversell orders placed", orders, 2)
        expect_eq("autocommit oversell final inventory qty", qty, -1)
        expect_eq("autocommit oversell negative-stock invariant", neg, 1)
    finally:
        a.close()
        b.close()


def case_ledger(tmp: str) -> None:
    path = os.path.join(tmp, "ledger.db")
    make_db(
        path,
        "CREATE TABLE accounts("
        " id INTEGER PRIMARY KEY, balance INTEGER NOT NULL);",
        "INSERT INTO accounts(id, balance) VALUES(1, 10);",
    )
    a = connect_rw(path)
    b = connect_rw(path)
    try:
        ba = a.execute("SELECT balance FROM accounts WHERE id=1").fetchone()[0]
        bb = b.execute("SELECT balance FROM accounts WHERE id=1").fetchone()[0]
        # Both see balance=10, both decide an 8 withdrawal is allowed.
        a.execute("UPDATE accounts SET balance = balance - 8 WHERE id=1")
        b.execute("UPDATE accounts SET balance = balance - 8 WHERE id=1")
        balance = a.execute(
            "SELECT balance FROM accounts WHERE id=1"
        ).fetchone()[0]
        neg = a.execute(
            "SELECT count(*) FROM accounts WHERE balance < 0"
        ).fetchone()[0]
        expect_eq("autocommit ledger reads", (ba, bb), (10, 10))
        expect_eq("autocommit ledger final balance", balance, -6)
        expect_eq("autocommit ledger negative-balance invariant", neg, 1)
    finally:
        a.close()
        b.close()


def case_constraints(tmp: str) -> None:
    # A CHECK constraint turns the ledger race into a constraint error.
    path = os.path.join(tmp, "ledger_check.db")
    make_db(
        path,
        "CREATE TABLE accounts("
        " id INTEGER PRIMARY KEY,"
        " balance INTEGER NOT NULL CHECK (balance >= 0));",
        "INSERT INTO accounts(id, balance) VALUES(1, 10);",
    )
    a = connect_rw(path)
    b = connect_rw(path)
    try:
        a.execute("PRAGMA busy_timeout=0")
        b.execute("PRAGMA busy_timeout=0")
        r1 = a.execute("SELECT balance FROM accounts WHERE id=1").fetchone()[0]
        r2 = b.execute("SELECT balance FROM accounts WHERE id=1").fetchone()[0]
        a.execute("UPDATE accounts SET balance = balance - 8 WHERE id=1")
        try:
            b.execute("UPDATE accounts SET balance = balance - 8 WHERE id=1")
            err = None
        except sqlite3.Error as exc:
            err = explain(exc)
        final = a.execute("SELECT balance FROM accounts WHERE id=1").fetchone()[0]
        expect_eq("CHECK race stale reads", (r1, r2), (10, 10))
        expect_eq(
            "CHECK race second writer",
            (err["code"] if err else None, err["name"] if err else None),
            (275, "SQLITE_CONSTRAINT_CHECK"),
        )
        expect_eq("CHECK race final balance", final, 2)
        record("CHECK race detail", f"error={err}")
    finally:
        a.close()
        b.close()

    # A UNIQUE constraint turns double booking into a constraint error.
    path = os.path.join(tmp, "booking_unique.db")
    make_db(
        path,
        "CREATE TABLE bookings("
        " id INTEGER PRIMARY KEY, room INTEGER NOT NULL, day INTEGER NOT NULL,"
        " who TEXT NOT NULL, UNIQUE(room, day));",
    )
    a = connect_rw(path)
    b = connect_rw(path)
    try:
        a.execute("INSERT INTO bookings(room,day,who) VALUES(1,5,'alice')")
        try:
            b.execute("INSERT INTO bookings(room,day,who) VALUES(1,5,'bob')")
            err = None
        except sqlite3.Error as exc:
            err = explain(exc)
        rows = a.execute("SELECT count(*) FROM bookings").fetchone()[0]
        expect_eq(
            "UNIQUE booking second writer",
            (err["code"] if err else None, err["name"] if err else None),
            (2067, "SQLITE_CONSTRAINT_UNIQUE"),
        )
        expect_eq("UNIQUE booking final rows", rows, 1)
        record(
            "UNIQUE booking detail",
            f"error={err}",
        )
    finally:
        a.close()
        b.close()


def case_deferred(tmp: str) -> None:
    path = os.path.join(tmp, "deferred.db")
    make_db(
        path,
        "CREATE TABLE bookings("
        " id INTEGER PRIMARY KEY, room INTEGER NOT NULL, day INTEGER NOT NULL,"
        " who TEXT NOT NULL);",
    )
    a = connect_rw(path)
    b = connect_rw(path)
    try:
        a.execute("BEGIN DEFERRED")
        b.execute("BEGIN DEFERRED")
        ra = a.execute(
            "SELECT count(*) FROM bookings WHERE room=1 AND day=5"
        ).fetchone()[0]
        rb = b.execute(
            "SELECT count(*) FROM bookings WHERE room=1 AND day=5"
        ).fetchone()[0]
        a.execute("INSERT INTO bookings(room,day,who) VALUES(1,5,'alice')")
        a.execute("COMMIT")
        rb_after = b.execute(
            "SELECT count(*) FROM bookings WHERE room=1 AND day=5"
        ).fetchone()[0]
        try:
            b.execute("INSERT INTO bookings(room,day,who) VALUES(1,5,'bob')")
            err = None
        except sqlite3.Error as exc:
            err = explain(exc)
        in_tx_after_busy = b.in_transaction
        overlap = a.execute(
            "SELECT count(*) FROM ("
            " SELECT room, day FROM bookings GROUP BY room, day HAVING count(*) > 1)"
        ).fetchone()[0]
        rows_before_rollback = a.execute(
            "SELECT count(*) FROM bookings"
        ).fetchone()[0]
        # A stale transaction with only reads commits as a no-op (both stock
        # SQLite and bsqlite allow this); a rollback would also clear it.
        commit_ok = True
        try:
            b.execute("COMMIT")
        except sqlite3.Error:
            commit_ok = False
        if b.in_transaction:
            b.execute("ROLLBACK")
        expect_eq("BEGIN DEFERRED stale reads", (ra, rb, rb_after), (0, 0, 0))
        expect_eq(
            "BEGIN DEFERRED stale write error",
            (err["code"] if err else None, err["name"] if err else None),
            (517, "SQLITE_BUSY_SNAPSHOT"),
        )
        expect_eq(
            "BEGIN DEFERRED stale write message and tx state",
            (err["msg"] if err else None, in_tx_after_busy),
            ("database is locked", True),
        )
        expect_eq("BEGIN DEFERRED final rows", rows_before_rollback, 1)
        expect_eq("BEGIN DEFERRED overlap groups", overlap, 0)
        expect_eq("BEGIN DEFERRED read-only COMMIT after busy", commit_ok, True)
        record(
            "BEGIN DEFERRED detail",
            f"error={err} overlap=0 rows=1 (no double booking; second writer aborted)",
        )
    finally:
        a.close()
        b.close()


def case_immediate(tmp: str) -> None:
    path = os.path.join(tmp, "immediate.db")
    make_db(
        path,
        "CREATE TABLE t(k INTEGER PRIMARY KEY, v INTEGER NOT NULL);",
        "INSERT INTO t(k, v) VALUES(1, 0);",
    )
    a = connect_rw(path)
    b = connect_rw(path)
    try:
        a.execute("BEGIN IMMEDIATE")
        t0 = time.perf_counter()
        try:
            b.execute("BEGIN IMMEDIATE")
            err_begin = None
        except sqlite3.Error as exc:
            err_begin = explain(exc)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        in_tx_after_failed_begin = b.in_transaction
        try:
            b.execute("UPDATE t SET v = 9 WHERE k=1")
            err_write = None
        except sqlite3.Error as exc:
            err_write = explain(exc)
        in_tx_after_failed_write = b.in_transaction
        read_locked = b.execute("SELECT v FROM t WHERE k=1").fetchone()[0]
        a.execute("UPDATE t SET v = 7 WHERE k=1")
        read_uncommitted = b.execute("SELECT v FROM t WHERE k=1").fetchone()[0]
        a.execute("COMMIT")
        read_committed = b.execute("SELECT v FROM t WHERE k=1").fetchone()[0]
        b.execute("BEGIN IMMEDIATE")
        read_in_retry = b.execute("SELECT v FROM t WHERE k=1").fetchone()[0]
        b.execute("ROLLBACK")
        expect_eq(
            "BEGIN IMMEDIATE contention error",
            (err_begin["code"] if err_begin else None,
             err_begin["name"] if err_begin else None,
             err_begin["msg"] if err_begin else None),
            (5, "SQLITE_BUSY", "database is locked"),
        )
        expect_eq(
            "BEGIN IMMEDIATE failed begin tx state",
            in_tx_after_failed_begin,
            False,
        )
        expect_eq(
            "autocommit write under write lock error",
            (err_write["code"] if err_write else None,
             err_write["name"] if err_write else None),
            (5, "SQLITE_BUSY"),
        )
        expect_eq(
            "autocommit write under write lock tx state",
            in_tx_after_failed_write,
            False,
        )
        expect_eq(
            "WAL reader snapshots around writer",
            (read_locked, read_uncommitted, read_committed, read_in_retry),
            (0, 0, 7, 7),
        )
        record(
            "BEGIN IMMEDIATE contention timing",
            f"elapsed_ms={elapsed_ms:.3f} (busy_timeout=0; no wait)",
        )
        record(
            "BEGIN IMMEDIATE detail",
            f"begin_error={err_begin} write_error={err_write}",
        )
    finally:
        a.close()
        b.close()


def case_reader_pragmas(tmp: str) -> None:
    path = os.path.join(tmp, "reader.db")
    make_db(
        path,
        "CREATE TABLE t(k INTEGER PRIMARY KEY, v INTEGER NOT NULL);",
        "INSERT INTO t(k, v) VALUES(1, 42);",
    )
    a = connect_rw(path)
    try:
        fk = a.execute("PRAGMA foreign_keys").fetchone()[0]
        mode = a.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        a.close()
    ro = connect_ro(path)
    try:
        val = ro.execute("SELECT v FROM t WHERE k=1").fetchone()[0]
        try:
            ro.execute("UPDATE t SET v = 0 WHERE k=1")
            ro_err = None
        except sqlite3.Error as exc:
            ro_err = explain(exc)
    finally:
        ro.close()
    expect_eq("fresh connection foreign_keys default", fk, 0)
    expect_eq("WAL journal_mode persisted", mode.lower(), "wal")
    expect_eq("read-only fresh invariant read", val, 42)
    expect_eq(
        "read-only write error",
        (ro_err["code"] if ro_err else None,
         ro_err["name"] if ro_err else None),
        (8, "SQLITE_READONLY"),
    )
    record("read-only detail", f"write_error={ro_err}")


def main() -> int:
    print(
        "stock sqlite probe: python=%s sqlite=%s"
        % (sys.version.split()[0], sqlite3.sqlite_version)
    )
    with tempfile.TemporaryDirectory(prefix="bw-stock-semantics-") as tmp:
        case_double_booking(tmp)
        case_oversell(tmp)
        case_ledger(tmp)
        case_constraints(tmp)
        case_deferred(tmp)
        case_immediate(tmp)
        case_reader_pragmas(tmp)
    if FAILURES:
        print(f"RESULT: {len(FAILURES)} of {CHECKS} checks FAILED")
        for f in FAILURES:
            print(f"  MISMATCH {f}")
        return 1
    print(f"RESULT: all {CHECKS} checks matched expectations (exit 0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
