#!/usr/bin/env python3
"""Compare the engine with stock SQLite over every interleaving of a scenario.

bloodwitness explores schedules on bsqlite, so a schedule that behaves differently on
SQLite can hide a bug: stock verification only sees the candidates the engine reports.
These tests run each interleaving on stock sqlite3 as well and require the same number of
completed, blocked, aborted, failed, and invariant-violating schedules.

The random scenarios use fixed seeds. BLOODWITNESS_FUZZ=N checks N scenarios instead.
"""

from __future__ import annotations

import json
import os
import random
import tempfile
import tomllib
import unittest
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from test_examples import ROOT, find_binary, run_cmd
from test_stock_repro import enumerate_stock

SCENARIOS = int(os.environ.get("BLOODWITNESS_FUZZ", "150"))

SCHEMA = """
CREATE TABLE p(id INTEGER PRIMARY KEY, v INTEGER);
CREATE TABLE c(id INTEGER PRIMARY KEY, pid INTEGER REFERENCES p(id), u INTEGER UNIQUE);
CREATE TABLE log(x);
"""
DATA = "INSERT INTO p VALUES (1, 10), (2, 20); INSERT INTO c VALUES (1, 2, 7);"
ORPHANS = "SELECT count(*) FROM c WHERE pid NOT IN (SELECT id FROM p)"

READS = [
    ("SELECT v FROM p WHERE id = 1", "v"),
    ("SELECT count(*) FROM c", "n"),
    ("SELECT v FROM p WHERE id = 3", "maybe_null"),
    ("SELECT 'text'", "text"),
]
WRITES = [
    "UPDATE p SET v = v - 1 WHERE id = 1",
    "UPDATE p SET v = 5 WHERE id = 99",
    "INSERT INTO c(pid, u) VALUES (1, 8)",
    "INSERT INTO p VALUES (3, 30)",
    "INSERT INTO log VALUES (1)",
    "DELETE FROM p WHERE id = 1",
    "DELETE FROM c WHERE id = 1",
]


def step(sql: str, **keys) -> dict:
    return {"sql": sql, **keys}


def when(var: str, op: str, value: int | None = None) -> dict:
    return {"var": var, "op": op} if value is None else {"var": var, "op": op, "value": value}


# Check-then-act pairs that pass serially but can race: (read, write).
RACES = [
    (
        step("SELECT count(*) FROM c WHERE u = 8", save="k"),
        step("INSERT INTO c(pid, u) VALUES (1, 8)", when=when("k", "eq", 0)),
    ),
    (
        step("SELECT count(*) FROM c WHERE pid = 1", save="k"),
        step("DELETE FROM p WHERE id = 1", when=when("k", "eq", 0)),
    ),
    (
        step("SELECT id FROM p WHERE id = 1", save="k"),
        step(
            "INSERT INTO c(pid, u) VALUES (?, 9)",
            params=[{"var": "k"}],
            when=when("k", "not_null"),
        ),
    ),
    (
        step("SELECT v FROM p WHERE id = 1", save="k"),
        step("UPDATE p SET v = ? - 1 WHERE id = 1", params=[{"var": "k"}]),
    ),
]


def random_race(rng: random.Random) -> list[dict]:
    read, write = rng.choice(RACES)
    begin = step(rng.choice(["BEGIN", "BEGIN DEFERRED", "BEGIN IMMEDIATE"]))
    steps = [read, write]
    if rng.random() < 0.3:
        steps.append(step("INSERT INTO log VALUES (1)"))
    if rng.random() < 0.2:
        steps.insert(0, step("SELECT datetime('now')"))
    at = rng.choice([None, 0, steps.index(write)])
    if at is None:
        return steps
    return [*steps[:at], begin, *steps[at:], step("COMMIT")]


def random_steps(rng: random.Random) -> list[dict]:
    saved: list[str] = []

    def body(count: int) -> list[dict]:
        steps = []
        for _ in range(count):
            roll = rng.random()
            if roll < 0.45:
                sql, name = rng.choice(READS)
                saved.append(name)
                steps.append(step(sql, save=name))
            elif roll < 0.65 and saved:
                steps.append(step("INSERT INTO log VALUES (?)", params=[{"var": rng.choice(saved)}]))
            else:
                write = step(rng.choice(WRITES))
                if saved and rng.random() < 0.35:
                    var = rng.choice(saved)
                    if var in ("v", "n") and rng.random() < 0.7:
                        op = rng.choice(["eq", "ne", "lt", "le", "gt", "ge"])
                        write["when"] = when(var, op, rng.choice([0, 1, 5, 9, 10]))
                    else:
                        write["when"] = when(var, rng.choice(["is_null", "not_null"]))
                steps.append(write)
        return steps

    steps = body(rng.choice([0, 0, 1]))
    begin = rng.choice([None, "BEGIN", "BEGIN DEFERRED", "BEGIN IMMEDIATE"])
    if begin is None:
        return steps + body(rng.choice([1, 2, 3]))
    end = rng.choice(["COMMIT", "COMMIT", "END", "ROLLBACK"])
    return [*steps, step(begin), *body(rng.choice([1, 2, 3])), step(end)]


def random_scenario(seed: int) -> dict:
    rng = random.Random(seed)
    while True:
        templates = [rng.choice([random_race, random_steps])(rng) for _ in range(2)]
        if sum(map(len, templates)) <= 9:
            break
    return {
        "version": 1,
        "name": f"fuzz_{seed}",
        "schema": SCHEMA,
        "data": DATA,
        "connection": {
            "foreign_keys": rng.random() < 0.5,
            "on_stale_snapshot": rng.choice(["report", "fail"]),
        },
        "templates": [{"name": f"t{i}", "steps": s} for i, s in enumerate(templates)],
        "instances": [{"name": f"T{i}", "template": f"t{i}"} for i in range(2)],
        "invariants": [{"id": "no_orphans", "sql": ORPHANS, "expected": 0}],
    }


def toml_value(value) -> str:
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k} = {toml_value(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(map(toml_value, value)) + "]"
    return json.dumps(value)


def to_toml(scenario: dict) -> str:
    return "".join(f"{key} = {toml_value(value)}\n" for key, value in scenario.items())


def compare(binary: str, text: str) -> tuple[str, dict]:
    """Check one scenario; returns its status and the stock outcome counts."""
    with tempfile.TemporaryDirectory(prefix="bw-diff-") as td:
        path = Path(td) / "scenario.toml"
        path.write_text(text, encoding="utf-8")
        proc = run_cmd([binary, "check", str(path), "--json"], cwd=Path(td))
    status = json.loads(proc.stdout)["status"]
    if status == "serial_bug":
        return status, {}
    if status in ("error", "unverified"):
        raise AssertionError(f"{proc.stdout}\n{text}")
    explored = json.loads(proc.stdout)["exploration"]
    stock = enumerate_stock(tomllib.loads(text))
    engine = {
        "total": explored["schedules_explored"],
        "completed": explored["completed_schedules"],
        "failing": explored["failing_schedules"],
        "lock_waits": explored["lock_waits"],
        "tx_failed": explored["tx_failures"],
        "stale_snapshots": explored["stale_snapshots"],
    }
    if engine != stock:
        raise AssertionError(f"engine {engine}\nstock  {stock}\n{text}")
    return status, stock


def compare_seed(binary: str, seed: int) -> tuple[int, str, dict, str | None]:
    try:
        return seed, *compare(binary, to_toml(random_scenario(seed))), None
    except Exception as e:  # report the seed instead of losing it in the pool
        return seed, "different", {}, f"{type(e).__name__}: {e}"


SELECT = "SELECT v FROM p WHERE id = 1"
UPDATE = "UPDATE p SET v = v + 1 WHERE id = 1"
READ_FORMS = [
    "WITH w AS (SELECT v FROM p) SELECT * FROM w",
    "SELECT EXISTS (SELECT 1 FROM p)",
    "SELECT count(*) FROM sqlite_schema",
    "SELECT * FROM log",
    "SELECT v FROM p WHERE 0",
    "SELECT v FROM p LIMIT 0",
    "SELECT changes()",
    "VALUES (1)",
]
WRITE_FORMS = [
    "INSERT INTO log DEFAULT VALUES RETURNING rowid",
    "UPDATE p SET v = v + 1 RETURNING v",
    "UPDATE p SET v = v",
    "UPDATE p SET v = 0 WHERE id = 99",
    "REPLACE INTO p VALUES (1, 5)",
    "DELETE FROM c",
    "INSERT OR IGNORE INTO p VALUES (1, 9)",
    "INSERT INTO p VALUES (1, 1) ON CONFLICT(id) DO UPDATE SET v = v + 1",
    "CREATE TABLE IF NOT EXISTS z(a)",
    "CREATE INDEX IF NOT EXISTS zi ON p(v)",
]
FORMS = [
    *(["BEGIN", read, UPDATE, "COMMIT"] for read in READ_FORMS),
    *(["BEGIN", SELECT, write, "COMMIT"] for write in WRITE_FORMS),
    *(["BEGIN", write, SELECT, "COMMIT"] for write in WRITE_FORMS),
    *([SELECT, write] for write in WRITE_FORMS),
    ["BEGIN TRANSACTION", SELECT, UPDATE, "END TRANSACTION"],
    ["BEGIN EXCLUSIVE", SELECT, "COMMIT"],
    ["BEGIN", SELECT, UPDATE, "ROLLBACK TRANSACTION"],
    ["/* a */ BEGIN -- b", SELECT, "-- c\n" + UPDATE, "COMMIT;"],
    ["PRAGMA user_version", "BEGIN", SELECT, UPDATE, "COMMIT"],
]
PAIR_FORMS = [
    (
        [step("BEGIN DEFERRED"), step(SELECT), step(UPDATE), step("COMMIT")],
        [step("BEGIN IMMEDIATE"), step("COMMIT")],
    ),
    (
        [step("BEGIN"), step("INSERT INTO log VALUES (1) RETURNING rowid", save="rid"), step("UPDATE log SET x = ? WHERE rowid = ?", params=[{"var": "rid"}, {"var": "rid"}]), step("COMMIT")],
        [step("BEGIN"), step("INSERT INTO log VALUES (2)"), step("COMMIT")],
    ),
]


def pair_scenario(t0_steps: list[dict], t1_steps: list[dict]) -> dict:
    return {
        "version": 1,
        "name": "pair_form",
        "schema": SCHEMA,
        "data": DATA,
        "templates": [
            {"name": "t0", "steps": t0_steps},
            {"name": "t1", "steps": t1_steps},
        ],
        "instances": [{"name": "T0", "template": "t0"}, {"name": "T1", "template": "t1"}],
        "invariants": [{"id": "none", "sql": "SELECT 0", "expected": 0}],
    }


def form_scenario(steps: list[str]) -> dict:
    return {
        "version": 1,
        "name": "form",
        "schema": SCHEMA,
        "data": DATA,
        "templates": [{"name": "t", "steps": [step(sql) for sql in steps]}],
        "instances": [{"name": name, "template": "t"} for name in ("T0", "T1")],
        "invariants": [{"id": "none", "sql": "SELECT 0", "expected": 0}],
    }


class DifferentialTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.binary = find_binary()

    def test_bundled_examples_match_stock_sqlite(self):
        for path in sorted((ROOT / "examples").glob("*.toml")):
            with self.subTest(scenario=path.name):
                compare(str(self.binary), path.read_text(encoding="utf-8"))

    def test_statement_forms_match_stock_sqlite(self):
        for steps in FORMS:
            with self.subTest(steps=steps):
                status, _ = compare(str(self.binary), to_toml(form_scenario(steps)))
                self.assertIn(status, ("clean", "stale_aborts"))
        for t0_steps, t1_steps in PAIR_FORMS:
            with self.subTest(pair=(t0_steps, t1_steps)):
                status, _ = compare(str(self.binary), to_toml(pair_scenario(t0_steps, t1_steps)))
                self.assertIn(status, ("clean", "stale_aborts"))

    def test_random_scenarios_match_stock_sqlite(self):
        seen: Counter[str] = Counter()
        binaries = [str(self.binary)] * SCENARIOS
        with ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
            for seed, status, stock, error in pool.map(compare_seed, binaries, range(SCENARIOS), chunksize=8):
                with self.subTest(seed=seed):
                    self.assertIsNone(error, msg=error)
                seen[status] += 1
                seen.update(name for name, count in stock.items() if count)
        # Guard against a generator change that stops exercising an outcome.
        for outcome in ("completed", "failing", "lock_waits", "stale_snapshots", "tx_failed", "finding"):
            self.assertGreater(seen[outcome], 0, msg=f"no scenario produced {outcome}: {seen}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
