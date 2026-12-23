#!/usr/bin/env python3
"""Stock-SQLite evidence for the bundled scenarios.

This test is independent of the Blood implementation and of the bloodwitness
binary. It parses the scenario TOML files, replays concrete schedules on two
stock Python sqlite3 connections (WAL, autocommit, timeout=0, busy_timeout=0),
and checks:

  * every buggy scenario has an interleaved schedule that violates its
    invariant on stock SQLite, while single-instance and serialized schedules
    pass;
  * every fixed scenario passes in both serialized orders and its lock
    behaviour on stock SQLite matches the explorer's folded lock-wait model
    (every non-serial interleaving hits SQLITE_BUSY at BEGIN IMMEDIATE);
  * the full interleaving counts on stock SQLite match the counts documented
    in the examples and expected by the host tests.

Run directly:  python3 tests/host/test_stock_repro.py
"""

from __future__ import annotations

import itertools
import sqlite3
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"


def load_scenario(name: str) -> dict:
    path = EXAMPLES / name
    with path.open("rb") as f:
        return tomllib.load(f)


def count_placeholders(sql: str) -> int:
    """Count positional `?` placeholders outside single/double quoted literals."""
    count = 0
    i = 0
    quote = None
    while i < len(sql):
        ch = sql[i]
        if quote is not None:
            if ch == quote:
                if i + 1 < len(sql) and sql[i + 1] == quote:
                    i += 2
                    continue
                quote = None
        else:
            if ch in ("'", '"'):
                quote = ch
            elif ch == "?":
                count += 1
        i += 1
    return count


def leading_keyword(sql: str) -> str:
    s = sql.lstrip()
    while True:
        if s.startswith("--"):
            nl = s.find("\n")
            s = "" if nl < 0 else s[nl + 1 :].lstrip()
        elif s.startswith("/*"):
            end = s.find("*/")
            s = "" if end < 0 else s[end + 2 :].lstrip()
        else:
            break
    if not s:
        return ""
    return s.split(None, 1)[0].upper()


def row_returning(sql: str) -> bool:
    return leading_keyword(sql) in ("SELECT", "WITH", "VALUES", "PRAGMA")


def guard_ok(guard: dict | None, variables: dict) -> bool:
    if guard is None:
        return True
    var = guard["var"]
    if var not in variables:
        return False
    op = guard.get("op", "eq")
    value = guard["value"]
    got = variables[var]
    if op == "eq":
        return got == value
    if op == "ne":
        return got != value
    if op == "lt":
        return got < value
    if op == "le":
        return got <= value
    if op == "gt":
        return got > value
    if op == "ge":
        return got >= value
    raise AssertionError(f"unknown guard op {op!r}")


class EvalResult:
    def __init__(self, outcome: str, violations: list | None = None, detail: str = ""):
        self.outcome = outcome  # completed | lock_wait | tx_failed
        self.violations = violations or []
        self.detail = detail

    def __repr__(self) -> str:
        return f"EvalResult({self.outcome!r}, violations={self.violations!r}, detail={self.detail!r})"


def setup_db(path: Path, scenario: dict) -> None:
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=0.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        schema = scenario.get("schema", "")
        data = scenario.get("data", "")
        if schema.strip():
            conn.executescript(schema)
        if data.strip():
            conn.executescript(data)
    finally:
        conn.close()


def evaluate_invariants(db_path: Path, scenario: dict) -> list[tuple[str, str, str]]:
    conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=0.0)
    try:
        failed = []
        for inv in scenario["invariants"]:
            rows = conn.execute(inv["sql"]).fetchall()
            kind = inv.get("kind", "scalar")
            if kind == "empty":
                if rows:
                    failed.append((inv["id"], f"{len(rows)} rows", "0 rows"))
            elif kind == "scalar":
                expected = inv["expected"]
                if not rows:
                    failed.append((inv["id"], "no row", repr(expected)))
                else:
                    got = rows[0][0]
                    same = type(got) is type(expected) and got == expected
                    # Python bool is not expected here; sqlite returns int/str/None.
                    if not same:
                        failed.append((inv["id"], repr(got), repr(expected)))
            else:
                raise AssertionError(f"unsupported invariant kind {kind!r}")
        return failed
    finally:
        conn.close()


def execute_schedule(scenario: dict, actions: list[tuple[int, int]]) -> EvalResult:
    """Execute (conn_index, step_index) actions on a fresh stock WAL database."""
    templates = {t["name"]: t for t in scenario["templates"]}
    instances = scenario["instances"]
    conns: list[sqlite3.Connection] = []
    variables: list[dict] = [{}, {}]
    with tempfile.TemporaryDirectory(prefix="bw-stock-") as td:
        db_path = Path(td) / "scenario.db"
        setup_db(db_path, scenario)
        try:
            for _ in range(2):
                c = sqlite3.connect(
                    str(db_path), isolation_level=None, timeout=0.0
                )
                c.execute("PRAGMA busy_timeout=0")
                conns.append(c)
            for conn_idx, step_idx in actions:
                inst = instances[conn_idx]
                template = templates[inst["template"]]
                step = template["steps"][step_idx]
                if not guard_ok(step.get("when"), variables[conn_idx]):
                    continue
                sql = step["sql"]
                k = count_placeholders(sql)
                params = list(inst.get("params", []))[:k]
                if len(params) < k:
                    return EvalResult("tx_failed", detail="not enough params")
                try:
                    if row_returning(sql):
                        cur = conns[conn_idx].execute(sql, params) if k else conns[conn_idx].execute(sql)
                        row = cur.fetchone()
                        if "save" in step:
                            if (
                                row is None
                                or row[0] is None
                                or isinstance(row[0], bool)
                                or not isinstance(row[0], int)
                            ):
                                return EvalResult(
                                    "tx_failed",
                                    detail=f"save {step['save']!r} failed (row={row!r})",
                                )
                            variables[conn_idx][step["save"]] = row[0]
                    else:
                        if k:
                            conns[conn_idx].execute(sql, params)
                        else:
                            conns[conn_idx].execute(sql)
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if "locked" in msg or "busy" in msg:
                        return EvalResult("lock_wait", detail=str(exc))
                    return EvalResult("tx_failed", detail=str(exc))
                except sqlite3.Error as exc:
                    return EvalResult("tx_failed", detail=str(exc))
            if any(c.in_transaction for c in conns):
                return EvalResult(
                    "tx_failed", detail="uncommitted transaction at end of schedule"
                )
        finally:
            for c in conns:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
        violations = evaluate_invariants(db_path, scenario)
        return EvalResult("completed", violations=violations)


def template_step_count(scenario: dict) -> list[int]:
    templates = {t["name"]: t for t in scenario["templates"]}
    return [len(templates[i["template"]]["steps"]) for i in scenario["instances"]]


def all_interleavings(n0: int, n1: int):
    total = n0 + n1
    for t1_positions in itertools.combinations(range(total), n1):
        t1_pos = set(t1_positions)
        nexts = [0, 0]
        actions = []
        for pos in range(total):
            conn = 1 if pos in t1_pos else 0
            actions.append((conn, nexts[conn]))
            nexts[conn] += 1
        yield actions


def canonical_schedule(scenario: dict, order: tuple[int, ...]) -> list[tuple[int, int]]:
    """Run each instance's template to completion in the given instance order."""
    counts = template_step_count(scenario)
    actions = []
    for conn in order:
        for step in range(counts[conn]):
            actions.append((conn, step))
    return actions


def interleaved_two_phase(scenario: dict) -> list[tuple[int, int]]:
    """T1 step 0, T2 step 0, T1 step 1, T2 step 1, ... then any extras."""
    counts = template_step_count(scenario)
    actions = []
    for step in range(max(counts)):
        for conn in (0, 1):
            if step < counts[conn]:
                actions.append((conn, step))
    return actions


def enumerate_stock(scenario: dict) -> dict:
    n0, n1 = template_step_count(scenario)
    stats = {
        "total": 0,
        "completed": 0,
        "failing": 0,
        "lock_waits": 0,
        "tx_failed": 0,
        "stale_like": 0,
    }
    for actions in all_interleavings(n0, n1):
        stats["total"] += 1
        res = execute_schedule(scenario, actions)
        if res.outcome == "completed":
            stats["completed"] += 1
            if res.violations:
                stats["failing"] += 1
        elif res.outcome == "lock_wait":
            stats["lock_waits"] += 1
        else:
            stats["tx_failed"] += 1
    return stats


class StockReproTest(unittest.TestCase):
    maxDiff = None

    # Exact schedule counts derived from stock SQLite enumeration. `failing`
    # counts completed schedules that violate an invariant; lock waits and
    # stale aborts are not violations.
    BUGGY = {
        "booking.toml": {
            "invariant": "no_double_booking",
            "total": 6,
            "failing": 4,
            "lock_waits": 0,
        },
        "oversell.toml": {
            "invariant": "stock_non_negative",
            "total": 20,
            "failing": 18,
            "lock_waits": 0,
        },
        "ledger.toml": {
            "invariant": "no_negative_balance",
            "total": 20,
            "failing": 12,
            "lock_waits": 0,
        },
        "job_queue.toml": {
            "invariant": "no_duplicate_claim",
            "total": 20,
            "failing": 12,
            "lock_waits": 0,
        },
    }

    FIXED = {
        "booking_fixed.toml": {"invariant": "no_double_booking", "total": 70, "lock_waits": 68},
        "oversell_fixed.toml": {"invariant": "stock_non_negative", "total": 252, "lock_waits": 250},
        "ledger_fixed.toml": {"invariant": "no_negative_balance", "total": 252, "lock_waits": 250},
        "job_queue_fixed.toml": {"invariant": "no_duplicate_claim", "total": 252, "lock_waits": 250},
    }

    def test_buggy_interleaved_schedule_fails_on_stock_sqlite(self):
        for filename, meta in self.BUGGY.items():
            with self.subTest(scenario=filename):
                scenario = load_scenario(filename)
                actions = interleaved_two_phase(scenario)
                res = execute_schedule(scenario, actions)
                self.assertEqual(res.outcome, "completed", msg=res)
                self.assertTrue(res.violations, msg=f"{filename}: expected a violation")
                ids = [v[0] for v in res.violations]
                self.assertIn(meta["invariant"], ids)

    def test_buggy_serial_and_single_schedules_pass(self):
        for filename in self.BUGGY:
            scenario = load_scenario(filename)
            with self.subTest(scenario=filename, mode="serial-0-1"):
                res = execute_schedule(scenario, canonical_schedule(scenario, (0, 1)))
                self.assertEqual(res.outcome, "completed", msg=res)
                self.assertEqual(res.violations, [])
            with self.subTest(scenario=filename, mode="serial-1-0"):
                res = execute_schedule(scenario, canonical_schedule(scenario, (1, 0)))
                self.assertEqual(res.outcome, "completed", msg=res)
                self.assertEqual(res.violations, [])
            counts = template_step_count(scenario)
            for conn in (0, 1):
                with self.subTest(scenario=filename, mode=f"single-{conn}"):
                    actions = [(conn, step) for step in range(counts[conn])]
                    res = execute_schedule(scenario, actions)
                    self.assertEqual(res.outcome, "completed", msg=res)
                    self.assertEqual(res.violations, [])

    def test_buggy_exhaustive_counts_on_stock_sqlite(self):
        for filename, meta in self.BUGGY.items():
            scenario = load_scenario(filename)
            with self.subTest(scenario=filename):
                stats = enumerate_stock(scenario)
                self.assertEqual(stats["total"], meta["total"])
                self.assertEqual(stats["lock_waits"], meta["lock_waits"])
                self.assertEqual(stats["tx_failed"], 0)
                self.assertEqual(stats["completed"], meta["total"])
                self.assertEqual(stats["failing"], meta["failing"])
                self.assertGreater(stats["failing"], 0)

    def test_fixed_serialized_schedules_pass(self):
        for filename, meta in self.FIXED.items():
            scenario = load_scenario(filename)
            for order in ((0, 1), (1, 0)):
                with self.subTest(scenario=filename, order=order):
                    res = execute_schedule(scenario, canonical_schedule(scenario, order))
                    self.assertEqual(res.outcome, "completed", msg=res)
                    self.assertEqual(res.violations, [])

    def test_fixed_second_begin_immediate_is_locked(self):
        for filename in self.FIXED:
            scenario = load_scenario(filename)
            with self.subTest(scenario=filename):
                actions = [(0, 0), (1, 0)]
                res = execute_schedule(scenario, actions)
                self.assertEqual(res.outcome, "lock_wait", msg=res)
                self.assertIn("locked", res.detail.lower())

    def test_fixed_exhaustive_counts_on_stock_sqlite(self):
        for filename, meta in self.FIXED.items():
            scenario = load_scenario(filename)
            with self.subTest(scenario=filename):
                stats = enumerate_stock(scenario)
                self.assertEqual(stats["total"], meta["total"])
                self.assertEqual(stats["lock_waits"], meta["lock_waits"])
                self.assertEqual(stats["completed"], 2)
                self.assertEqual(stats["failing"], 0)
                self.assertEqual(stats["tx_failed"], 0)

    def test_stale_snapshot_scenario_is_clean_on_stock_sqlite(self):
        scenario = load_scenario("stale_snapshot.toml")
        # Serial schedules both succeed and stay non-negative.
        for order in ((0, 1), (1, 0)):
            res = execute_schedule(scenario, canonical_schedule(scenario, order))
            self.assertEqual(res.outcome, "completed")
            self.assertEqual(res.violations, [])
        # Concurrent read-then-write: stock SQLite refuses the second write,
        # either as SQLITE_BUSY while the writer is open or as SQLITE_BUSY_SNAPSHOT
        # after the first commits. Either way no invariant is violated.
        concurrent = [(0, 0), (1, 0), (0, 1), (1, 1), (0, 2), (0, 3), (1, 2), (1, 3)]
        res = execute_schedule(scenario, concurrent)
        self.assertIn(res.outcome, ("lock_wait", "completed"), msg=res)
        if res.outcome == "completed":
            self.assertEqual(res.violations, [])
        # Enumerate and confirm no completed schedule ever violates the invariant.
        stats = enumerate_stock(scenario)
        self.assertEqual(stats["total"], 70)
        self.assertEqual(stats["failing"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
