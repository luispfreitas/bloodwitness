#!/usr/bin/env python3
"""`init --schema`, its output, and the invariant templates, through the built binary."""

import re
import sqlite3
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

from test_examples import ROOT, find_binary

SCHEMA = """-- shop
CREATE TABLE coupons (
    code     TEXT PRIMARY KEY,
    max_uses INTEGER NOT NULL,
    used     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE redemptions (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL REFERENCES coupons(code)
);
"""
DATA = "INSERT INTO coupons (code, max_uses) VALUES ('ONCE', 1);\n"

# What a user writes into the generated file: the app's three statements and a real invariant.
STEPS = """steps = [
  { id = "read", sql = "SELECT used FROM coupons WHERE code = ?", save = "used", params = ["ONCE"] },
  { id = "insert", sql = "INSERT INTO redemptions (code) VALUES ('ONCE')", when = { var = "used", op = "lt", value = 1 } },
  { id = "write", sql = "UPDATE coupons SET used = ? + 1 WHERE code = 'ONCE'", params = [{ var = "used" }], when = { var = "used", op = "lt", value = 1 } },
]"""

# For each template: placeholder values, a schema with data that holds the invariant, and one
# more statement that breaks it.
TEMPLATES = {
    "no_overlap": (
        {"table": "bookings", "group_cols": "room, day"},
        "CREATE TABLE bookings (room INTEGER, day INTEGER); INSERT INTO bookings VALUES (1, 5), (1, 6);",
        "INSERT INTO bookings VALUES (1, 5);",
    ),
    "non_negative": (
        {"table": "items", "value_column": "qty"},
        "CREATE TABLE items (id INTEGER PRIMARY KEY, qty INTEGER); INSERT INTO items VALUES (1, 0);",
        "INSERT INTO items VALUES (2, -1);",
    ),
    "row_count_preserved": (
        {"table": "items", "expected_count": "2"},
        "CREATE TABLE items (id INTEGER PRIMARY KEY); INSERT INTO items VALUES (1), (2);",
        "INSERT INTO items VALUES (3);",
    ),
    "unique_claim": (
        {"claims_table": "claims", "job_column": "job_id"},
        "CREATE TABLE claims (job_id INTEGER, worker TEXT); INSERT INTO claims VALUES (1, 'a'), (2, 'b');",
        "INSERT INTO claims VALUES (1, 'b');",
    ),
    "total_matches_rows": (
        {"parents": "accounts", "total": "balance", "rows": "entries", "parent_id": "account_id", "amount": "amount"},
        "CREATE TABLE accounts (id INTEGER PRIMARY KEY, balance INTEGER); CREATE TABLE entries (account_id INTEGER, amount INTEGER);"
        " INSERT INTO accounts VALUES (1, 30), (2, 0); INSERT INTO entries VALUES (1, 10), (1, 20);",
        "INSERT INTO entries VALUES (2, 5);",
    ),
    "limit_respected": (
        {"parents": "events", "limit": "seats", "rows": "tickets", "parent_id": "event_id"},
        "CREATE TABLE events (id INTEGER PRIMARY KEY, seats INTEGER); CREATE TABLE tickets (event_id INTEGER);"
        " INSERT INTO events VALUES (1, 2), (2, 0); INSERT INTO tickets VALUES (1), (1);",
        "INSERT INTO tickets VALUES (1);",
    ),
}


class InitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = find_binary()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="bw-init-")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name: str, text: str) -> str:
        (self.dir / name).write_text(text, encoding="utf-8")
        return name

    def run_bw(self, *args: str, code: int = 0) -> subprocess.CompletedProcess:
        proc = subprocess.run([str(self.binary), *args], cwd=self.dir, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, code, msg=f"{args}\nstdout={proc.stdout}\nstderr={proc.stderr}")
        return proc

    def test_schema_to_verified_finding(self):
        """The path in the README: init from files, fill in steps and an invariant, check."""
        self.write("schema.sql", SCHEMA)
        self.write("seed.sql", DATA)
        proc = self.run_bw("init", "--schema", "schema.sql", "--data", "seed.sql", "--name", "redeem", "-o", "redeem.toml")
        self.assertEqual((proc.stdout, proc.stderr), ("", ""))
        text = (self.dir / "redeem.toml").read_text(encoding="utf-8")
        doc = tomllib.loads(text)
        self.assertEqual(doc["name"], "redeem")
        self.assertEqual(doc["schema"].strip(), SCHEMA.strip())
        self.assertEqual(doc["data"].strip(), DATA.strip())
        self.assertEqual(doc["connection"], {"foreign_keys": False, "on_stale_snapshot": "report"})
        self.assertIn("# Tables found in schema:", text)
        self.assertIn("#   - coupons (code, max_uses, used)", text)
        self.assertIn("#   - redemptions (id, code)", text)

        # Without --data, starter INSERT comments mention the parsed tables.
        alone = self.run_bw("init", "--schema", "schema.sql").stdout
        self.assertIn("-- INSERT INTO coupons (code, max_uses, used) VALUES (...);", alone)
        self.assertIn("-- INSERT INTO redemptions (id, code) VALUES (...);", alone)

        # Unedited, it runs, but says that it checked nothing. Stdout stays pure JSON.
        proc = self.run_bw("check", "redeem.toml", "--json")
        self.assertIn('"status":"clean"', proc.stdout)
        self.assertIn('warning: this scenario still has the invariant "placeholder"', proc.stderr)

        text, steps = re.subn(r"(?ms)^steps = \[.*?^\]", lambda _: STEPS, text)
        text, invariants = re.subn(
            r'(?m)^sql = "SELECT 0"\nexpected = 0$',
            'sql = "SELECT c.code FROM coupons c JOIN redemptions r ON r.code = c.code GROUP BY c.code HAVING count(*) > c.max_uses"\n'
            'kind = "empty"',
            text,
        )
        self.assertEqual((steps, invariants), (1, 1))
        self.write("redeem.toml", text)
        proc = self.run_bw("check", "redeem.toml", code=1)
        self.assertEqual(proc.stderr, "")
        self.assertIn("FINDING (verified on stock SQLite)", proc.stdout)

    def test_output_long_alias_matches_short(self):
        self.write("schema.sql", SCHEMA)
        short = self.run_bw("init", "--schema", "schema.sql", "-o", "short.toml")
        long = self.run_bw("init", "--schema", "schema.sql", "--output", "long.toml")
        self.assertEqual((short.stdout, short.stderr), ("", ""))
        self.assertEqual((long.stdout, long.stderr), ("", ""))
        self.assertEqual(
            (self.dir / "long.toml").read_text(encoding="utf-8"),
            (self.dir / "short.toml").read_text(encoding="utf-8"),
        )

    def test_name_defaults_to_the_trace_then_the_schema(self):
        self.write("App-Schema.sql", SCHEMA)
        self.write("my_trace.txt", "T1: SELECT 1\n")
        alone = self.run_bw("init", "--schema", "App-Schema.sql").stdout
        both = self.run_bw("init", "my_trace.txt", "--schema", "App-Schema.sql").stdout
        self.assertEqual(tomllib.loads(alone)["name"], "app_schema")
        self.assertEqual(tomllib.loads(both)["name"], "my_trace")
        self.assertEqual(tomllib.loads(both)["schema"].strip(), SCHEMA.strip())

    def test_schema_dumped_from_a_database(self):
        """`.dump` and `.schema` wrap the DDL in statements that must not get in the way."""
        db = sqlite3.connect(":memory:")
        db.executescript(SCHEMA + DATA)
        dump = "PRAGMA foreign_keys=OFF;\n" + "\n".join(db.iterdump())
        # sqlite_sequence is internal; stock SQLite refuses to create it as well.
        dump = "\n".join(line for line in dump.splitlines() if "sqlite_sequence" not in line)
        self.write("dump.sql", dump)
        proc = self.run_bw("init", "--schema", "dump.sql", "-o", "s.toml")
        self.assertEqual(proc.stderr, "")
        self.run_bw("check", "s.toml")

    def test_schema_that_does_not_load_is_written_with_a_warning(self):
        self.write("schema.sql", SCHEMA + "CREATE TABLE late (id INTEGER PRIMARY KEY, at TEXT DEFAULT (datetime('now')));\n")
        proc = self.run_bw("init", "--schema", "schema.sql", "-o", "s.toml")
        self.assertIn("warning: check cannot load this schema yet", proc.stderr)
        self.assertIn("[SQL: CREATE TABLE late (", proc.stderr)
        self.assertIn("DEFAULT (datetime('now'))", (self.dir / "s.toml").read_text(encoding="utf-8"))
        proc = self.run_bw("check", "s.toml", code=2)
        self.assertIn("[SQL: CREATE TABLE late (", proc.stderr)

        # A seed row that breaks a foreign key is named too.
        self.write("schema.sql", "PRAGMA foreign_keys = ON;\n" + SCHEMA)
        self.write("seed.sql", DATA + "INSERT INTO redemptions (code) VALUES ('NONE');\n")
        proc = self.run_bw("init", "--schema", "schema.sql", "--data", "seed.sql", "-o", "s.toml")
        self.assertIn("[SQL: INSERT INTO redemptions (code) VALUES ('NONE')]", proc.stderr)

    def test_errors_exit_2_and_write_nothing(self):
        self.write("schema.sql", SCHEMA)
        self.write("empty.sql", "\n")
        self.write("named.txt", "T1: SELECT * FROM coupons WHERE code = :code\n")
        for args, message in (
            ((), "missing <trace.txt|trace.json>"),
            (("--data", "schema.sql"), "missing <trace.txt|trace.json>"),
            (("--schema", "missing.sql"), "cannot read missing.sql"),
            (("--schema", "empty.sql"), "the schema file is empty"),
            (("--schema", "schema.sql", "--data", "empty.sql"), "the data file is empty"),
            (("named.txt",), "named placeholders are not supported"),
        ):
            with self.subTest(args=args):
                proc = self.run_bw("init", *args, "-o", "out.toml", code=2)
                self.assertIn(message, proc.stderr)
                self.assertFalse((self.dir / "out.toml").exists())

    def test_invariant_templates_hold_and_catch(self):
        folder = ROOT / "templates" / "invariants"
        self.assertEqual({p.stem for p in folder.glob("*.toml")}, set(TEMPLATES))
        for name, (values, good, breaking) in TEMPLATES.items():
            snippet = "\n".join(
                line for line in (folder / f"{name}.toml").read_text(encoding="utf-8").splitlines() if not line.startswith("#")
            )
            for key, value in values.items():
                snippet = snippet.replace(f"<{key}>", value)
            self.assertNotRegex(snippet, r"<\w+>", msg=f"{name}: unlisted placeholder")
            head = f'version = 1\nname = "{name}"\nschema = """{good}"""\ndata = """%s"""\n'
            rest = '[[templates]]\nname = "tx"\nsteps = [{ sql = "SELECT 1" }]\n'
            rest += "".join(f'[[instances]]\nname = "T{i}"\ntemplate = "tx"\n' for i in (1, 2))
            with self.subTest(template=name):
                self.write("holds.toml", head % "" + rest + snippet)
                self.assertIn('"status":"clean"', self.run_bw("check", "holds.toml", "--json").stdout)
                # Broken by the seed data alone, so the serial oracle must see it.
                self.write("broken.toml", head % breaking + rest + snippet)
                proc = self.run_bw("check", "broken.toml", "--json", code=2)
                self.assertIn('"status":"serial_bug"', proc.stdout)


if __name__ == "__main__":
    unittest.main()
