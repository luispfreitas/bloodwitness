#!/usr/bin/env python3
"""Host-side integration tests for the bloodwitness CLI and bundled examples.

These tests require the built `bloodwitness` binary. By default they look for
`./bloodwitness` at the repository root; set BLOODWITNESS_BIN to override.
They fail clearly when the binary is missing.

Run directly:  python3 tests/host/test_examples.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
FIXTURES = ROOT / "scripts" / "fixtures"

# The documented set in README.md; keep in sync when adding or removing an example.
EXPECTED_EXAMPLES = {
    "booking.toml",
    "booking_fixed.toml",
    "job_queue.toml",
    "job_queue_fixed.toml",
    "ledger.toml",
    "ledger_fixed.toml",
    "lost_update.toml",
    "lost_update_fixed.toml",
    "oversell.toml",
    "oversell_fixed.toml",
    "stale_snapshot.toml",
}


def find_binary() -> Path:
    override = os.environ.get("BLOODWITNESS_BIN")
    if override:
        p = Path(override).expanduser()
        if not p.is_absolute():
            p = ROOT / p
    else:
        p = ROOT / "bloodwitness"
    if not p.exists():
        raise RuntimeError(
            f"bloodwitness binary not found at {p}. Build it first "
            f"(e.g. `blood build bloodwitness.main -o ./bloodwitness`) or set "
            f"BLOODWITNESS_BIN=/path/to/bloodwitness."
        )
    if not p.is_file() or not os.access(p, os.X_OK):
        raise RuntimeError(
            f"bloodwitness binary at {p} is not an executable file; rebuild it "
            f"or set BLOODWITNESS_BIN."
        )
    return p


def run_cmd(args: list[str], cwd: Path = ROOT, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=str(cwd),
        text=True,
        capture_output=True,
        timeout=timeout,
    )


def parse_json_stdout(test: unittest.TestCase, proc: subprocess.CompletedProcess) -> dict:
    out = proc.stdout.strip()
    test.assertTrue(out, msg=f"expected JSON on stdout; stderr={proc.stderr!r}")
    try:
        data = json.loads(out)
    except json.JSONDecodeError as exc:
        test.fail(f"stdout is not valid JSON ({exc}): {proc.stdout!r}")
    test.assertIsInstance(data, dict)
    return data


def get_finding(data: dict) -> dict:
    finding = data.get("finding")
    if not isinstance(finding, dict):
        raise AssertionError(f"expected finding object, got {finding!r}")
    return finding


def get_repro_obj(data: dict) -> dict | None:
    finding = data.get("finding")
    for candidate in (
        data.get("repro"),
        finding.get("repro") if isinstance(finding, dict) else None,
    ):
        if isinstance(candidate, dict):
            return candidate
    return None


def assert_stock_verified(test: unittest.TestCase, data: dict):
    """Accept the documented repro.stock_verified placement and common siblings."""
    repro = get_repro_obj(data)
    if repro is not None and repro.get("stock_verified") is True:
        return
    finding = data.get("finding")
    if isinstance(finding, dict) and finding.get("stock_verified") is True:
        return
    if data.get("stock_verified") is True:
        return
    for key in ("stock", "verification"):
        obj = data.get(key)
        if isinstance(obj, dict) and (
            obj.get("stock_verified") is True or obj.get("verified") is True
        ):
            return
    test.fail(f"stock_verified true not found in report: {data!r}")


def get_replay_token(data: dict) -> str | None:
    token = data.get("replay_token")
    if token is None and isinstance(data.get("finding"), dict):
        token = data["finding"].get("replay_token")
    return token


def run_repro_python(test: unittest.TestCase, repro_path: Path, invariant_id: str):
    test.assertTrue(repro_path.exists(), msg=f"emitted repro missing at {repro_path}")
    proc = run_cmd(["python3", str(repro_path)], cwd=repro_path.parent)
    test.assertEqual(
        proc.returncode,
        1,
        msg=f"repro should exit 1; stdout={proc.stdout!r} stderr={proc.stderr!r}",
    )
    expected = f"BLOODWITNESS_REPRO: invariant {invariant_id} violated"
    test.assertIn(
        expected,
        proc.stdout,
        msg=f"missing repro marker {expected!r}; stdout={proc.stdout!r} stderr={proc.stderr!r}",
    )


class ExamplesHostTest(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.binary = find_binary()

    def test_examples_directory_matches_documented_set(self):
        actual = {p.name for p in EXAMPLES.glob("*.toml")}
        self.assertEqual(actual, EXPECTED_EXAMPLES)

    def check_json(
        self,
        scenario: str,
        *,
        repro: Path | None = None,
        cwd: Path = ROOT,
        extra: list[str] | None = None,
    ) -> subprocess.CompletedProcess:
        args = [str(self.binary), "check", scenario, "--json"]
        if repro is not None:
            args += ["--repro", str(repro)]
        if extra:
            args += extra
        return run_cmd(args, cwd=cwd)

    def assert_clean_scenario(
        self,
        scenario: str,
        *,
        total: int,
        depth: int,
        lock_waits: int | None,
        extra_assert=None,
        status: str = "clean",
    ):
        with tempfile.TemporaryDirectory(prefix="bw-clean-") as td:
            repro = Path(td) / "should_not_exist.py"
            proc = self.check_json(scenario, repro=repro)
            data = parse_json_stdout(self, proc)
            self.assertEqual(
                proc.returncode,
                0,
                msg=f"{scenario}: stdout={proc.stdout!r} stderr={proc.stderr!r}",
            )
            self.assertEqual(data.get("status"), status, msg=data)
            self.assertIsNone(data.get("finding"), msg=data)
            repro_obj = get_repro_obj(data)
            self.assertIsNone(repro_obj, msg=f"clean report should have null repro: {data!r}")
            self.assertFalse(repro.exists(), msg="clean check must not write a repro file")
            self.assertIsNone(get_replay_token(data), msg=data)
            expl = data.get("exploration")
            self.assertIsInstance(expl, dict, msg=data)
            self.assertEqual(expl.get("schedules_explored"), total, msg=expl)
            self.assertEqual(expl.get("schedules_total"), total, msg=expl)
            self.assertEqual(expl.get("depth"), depth, msg=expl)
            self.assertFalse(expl.get("bounded"), msg=expl)
            if lock_waits is not None:
                self.assertEqual(expl.get("lock_waits"), lock_waits, msg=expl)
            self.assertEqual(expl.get("failing_schedules"), 0, msg=expl)
            self.assertEqual(expl.get("serial_failures"), [], msg=expl)
            if extra_assert is not None:
                extra_assert(data)

    # --- canonical booking pair -------------------------------------------

    def test_booking_finding_and_stock_repro(self):
        with tempfile.TemporaryDirectory(prefix="bw-booking-") as td:
            repro = Path(td) / "booking_repro.py"
            proc = self.check_json("examples/booking.toml", repro=repro)
            self.assertEqual(
                proc.returncode,
                1,
                msg=f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
            )
            data = parse_json_stdout(self, proc)
            self.assertEqual(data.get("tool"), "bloodwitness")
            self.assertEqual(data.get("version"), "0.1.0")
            self.assertEqual(data.get("status"), "finding")
            model = data.get("model")
            self.assertIsInstance(model, dict)
            self.assertEqual(model.get("journal_mode"), "wal")
            self.assertEqual(model.get("instances"), 2)
            self.assertEqual(model.get("busy_timeout_ms"), 0)

            expl = data.get("exploration")
            self.assertIsInstance(expl, dict)
            self.assertEqual(expl.get("schedules_explored"), 6)
            self.assertEqual(expl.get("schedules_total"), 6)
            self.assertEqual(expl.get("depth"), 4)
            self.assertFalse(expl.get("bounded"))
            self.assertEqual(expl.get("lock_waits"), 0)
            self.assertEqual(expl.get("stale_snapshots"), 0)
            self.assertEqual(expl.get("tx_failures"), 0)
            self.assertEqual(expl.get("failing_schedules"), 4)
            self.assertEqual(expl.get("single_instance_tested"), 2)
            self.assertEqual(expl.get("serial_orders_tested"), 2)
            self.assertEqual(expl.get("serial_failures"), [])

            finding = get_finding(data)
            self.assertEqual(finding.get("invariant_id"), "no_double_booking")
            violations = finding.get("violations")
            self.assertIsInstance(violations, list)
            self.assertTrue(any(v.get("id") == "no_double_booking" for v in violations))
            shrink = finding.get("shrink")
            self.assertIsInstance(shrink, dict)
            self.assertIn("initial_actions", shrink)
            self.assertIn("final_actions", shrink)
            self.assertIn("replays", shrink)
            minimal = finding.get("minimal_schedule")
            self.assertIsInstance(minimal, list)
            self.assertEqual(len(minimal), shrink["final_actions"])

            token = get_replay_token(data)
            self.assertIsInstance(token, str)
            self.assertRegex(token, r"^bw1:\d+:")
            assert_stock_verified(self, data)
            repro_obj = get_repro_obj(data)
            self.assertEqual(repro_obj.get("stock_verified"), True, msg=repro_obj)
            self.assertIn("sqlite_version", json.dumps(repro_obj).lower())
            run_repro_python(self, repro, "no_double_booking")

    def test_booking_fixed_clean(self):
        self.assert_clean_scenario(
            "examples/booking_fixed.toml", total=70, depth=8, lock_waits=68
        )

    def test_bounded_check_sets_bounded_flag(self):
        with tempfile.TemporaryDirectory(prefix="bw-bounded-") as td:
            repro = Path(td) / "repro.py"
            proc = self.check_json(
                "examples/booking_fixed.toml",
                repro=repro,
                extra=["--max-schedules", "2"],
            )
            self.assertEqual(
                proc.returncode,
                0,
                msg=f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
            )
            data = parse_json_stdout(self, proc)
            self.assertEqual(data.get("status"), "bounded_clean")
            self.assertIsNone(data.get("finding"))
            expl = data.get("exploration")
            self.assertEqual(expl.get("schedules_explored"), 2)
            self.assertEqual(expl.get("schedules_total"), 70)
            self.assertEqual(expl.get("max_schedules"), 2)
            self.assertTrue(expl.get("bounded"))
            self.assertFalse(repro.exists())

    # --- regression: skipped guarded action --------------------------------

    def test_skipped_guarded_action_repro_and_replay(self):
        scenario_text = '''\
version = 1
name = "guarded_skip"

schema = """
CREATE TABLE items (who TEXT NOT NULL);
"""

[[templates]]
name = "t1"
steps = [
  { id = "read", sql = "SELECT count(*) FROM items", save = "n" },
  { id = "insert", sql = "INSERT INTO items(who) VALUES ('T1')" },
  { id = "cleanup", sql = "DELETE FROM items WHERE who = 'T1'", when = { var = "n", op = "ne", value = 0 } },
]

[[templates]]
name = "t2"
steps = [
  { id = "read", sql = "SELECT count(*) FROM items", save = "n" },
  { id = "insert", sql = "INSERT INTO items(who) VALUES ('T2')", when = { var = "n", op = "eq", value = 0 } },
]

[[instances]]
name = "T1"
template = "t1"

[[instances]]
name = "T2"
template = "t2"

[[invariants]]
id = "count_is_one"
sql = "SELECT count(*) FROM items"
expected = 1

[limits]
max_schedules = 1000
max_depth = 16
'''
        with tempfile.TemporaryDirectory(prefix="bw-guarded-") as td:
            scenario = Path(td) / "scenario.toml"
            scenario.write_text(scenario_text, encoding="utf-8")
            repro = Path(td) / "repro.py"
            proc = self.check_json(str(scenario), repro=repro)
            self.assertEqual(
                proc.returncode,
                1,
                msg=f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
            )
            data = parse_json_stdout(self, proc)
            self.assertEqual(data.get("status"), "finding", msg=data)
            self.assertEqual(get_finding(data).get("invariant_id"), "count_is_one")
            repro_obj = get_repro_obj(data)
            self.assertIsInstance(repro_obj, dict, msg=data)
            self.assertIs(
                repro_obj.get("stock_verified"),
                True,
                msg=f"expected repro.stock_verified true, got {data!r}",
            )
            token = get_replay_token(data)
            self.assertIsInstance(token, str, msg=data)
            replay = run_cmd(
                [str(self.binary), "replay", str(scenario), token, "--json"],
                cwd=Path(td),
            )
            self.assertEqual(
                replay.returncode,
                1,
                msg=f"stdout={replay.stdout!r} stderr={replay.stderr!r}",
            )
            replay_data = parse_json_stdout(self, replay)
            self.assertIs(replay_data.get("reproduced"), True, msg=replay_data)

    # --- new buggy examples -----------------------------------------------

    BUGGY_EXAMPLES = [
        ("examples/oversell.toml", "stock_non_negative", 6, 20, 18),
        ("examples/ledger.toml", "no_negative_balance", 6, 20, 12),
        ("examples/job_queue.toml", "no_duplicate_claim", 6, 20, 12),
        ("examples/lost_update.toml", "balance_matches_deposits", 6, 20, 12),
    ]

    def test_new_buggy_examples_finding_and_repro(self):
        for scenario, invariant_id, depth, total, failing in self.BUGGY_EXAMPLES:
            with self.subTest(scenario=scenario):
                with tempfile.TemporaryDirectory(prefix="bw-buggy-") as td:
                    repro = Path(td) / "repro.py"
                    proc = self.check_json(scenario, repro=repro)
                    self.assertEqual(
                        proc.returncode,
                        1,
                        msg=f"{scenario}: stdout={proc.stdout!r} stderr={proc.stderr!r}",
                    )
                    data = parse_json_stdout(self, proc)
                    self.assertEqual(data.get("status"), "finding", msg=data)
                    expl = data.get("exploration")
                    self.assertIsInstance(expl, dict, msg=data)
                    self.assertEqual(expl.get("schedules_explored"), total, msg=expl)
                    self.assertEqual(expl.get("schedules_total"), total, msg=expl)
                    self.assertEqual(expl.get("depth"), depth, msg=expl)
                    self.assertFalse(expl.get("bounded"), msg=expl)
                    self.assertEqual(expl.get("lock_waits"), 0, msg=expl)
                    self.assertEqual(expl.get("stale_snapshots"), 0, msg=expl)
                    self.assertEqual(expl.get("tx_failures"), 0, msg=expl)
                    self.assertEqual(expl.get("failing_schedules"), failing, msg=expl)
                    self.assertEqual(expl.get("serial_failures"), [], msg=expl)

                    finding = get_finding(data)
                    self.assertEqual(finding.get("invariant_id"), invariant_id)
                    violations = finding.get("violations")
                    self.assertIsInstance(violations, list)
                    self.assertTrue(
                        any(v.get("id") == invariant_id for v in violations),
                        msg=violations,
                    )
                    token = get_replay_token(data)
                    self.assertIsInstance(token, str)
                    self.assertRegex(token, r"^bw1:\d+:")
                    assert_stock_verified(self, data)
                    run_repro_python(self, repro, invariant_id)

    # --- new fixed examples -----------------------------------------------

    FIXED_EXAMPLES = [
        ("examples/oversell_fixed.toml", 252, 10, 250),
        ("examples/ledger_fixed.toml", 252, 10, 250),
        ("examples/job_queue_fixed.toml", 252, 10, 250),
        ("examples/lost_update_fixed.toml", 252, 10, 250),
    ]

    def test_new_fixed_examples_clean(self):
        for scenario, total, depth, lock_waits in self.FIXED_EXAMPLES:
            with self.subTest(scenario=scenario):
                self.assert_clean_scenario(
                    scenario, total=total, depth=depth, lock_waits=lock_waits
                )

    def test_stale_snapshot_example_reports_aborts_without_a_finding(self):
        scenario = "examples/stale_snapshot.toml"

        def assert_stale(data: dict):
            expl = data["exploration"]
            self.assertEqual(expl.get("schedules_total"), 70)
            self.assertEqual(expl.get("depth"), 8)
            self.assertEqual(expl.get("stale_snapshots"), 60, msg=expl)
            self.assertEqual(expl.get("lock_waits"), 0, msg=expl)
            self.assertEqual(expl.get("completed_schedules"), 10, msg=expl)

        # The exact split between lock waits and stale aborts is compared with
        # stock SQLite in test_differential.py.
        self.assert_clean_scenario(
            scenario,
            total=70,
            depth=8,
            lock_waits=0,
            extra_assert=assert_stale,
            status="stale_aborts",
        )

    def test_read_upgrade_against_empty_begin_immediate_aborts_and_reproduces(self):
        scenario_text = '''\
version = 1
name = "read_upgrade_empty_writer"
schema = "CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER NOT NULL);"
data = "INSERT INTO t VALUES (1, 0);"

[connection]
on_stale_snapshot = "fail"

[[templates]]
name = "reader_writer"
steps = [
  { id = "begin", sql = "BEGIN DEFERRED" },
  { id = "read", sql = "SELECT v FROM t WHERE id = 1" },
  { id = "write", sql = "UPDATE t SET v = 1 WHERE id = 1" },
  { id = "commit", sql = "COMMIT" },
]

[[templates]]
name = "empty_immediate"
steps = [
  { id = "begin", sql = "BEGIN IMMEDIATE" },
  { id = "commit", sql = "COMMIT" },
]

[[instances]]
name = "R"
template = "reader_writer"

[[instances]]
name = "W"
template = "empty_immediate"

[[invariants]]
id = "ok"
sql = "SELECT 0"
expected = 0
'''
        with tempfile.TemporaryDirectory(prefix="bw-upgrade-") as td:
            scenario = Path(td) / "scenario.toml"
            scenario.write_text(scenario_text, encoding="utf-8")
            repro = Path(td) / "repro.py"
            proc = self.check_json(str(scenario), repro=repro)
            data = parse_json_stdout(self, proc)
            self.assertEqual((data["status"], proc.returncode), ("finding", 1), msg=data)
            self.assertEqual(data["finding"]["invariant_id"], "sqlite_busy_snapshot")
            self.assertGreaterEqual(data["exploration"]["stale_snapshots"], 1)
            # Only W's BEGIN IMMEDIATE while R already holds the write lock is a lock wait (2 orders).
            self.assertEqual(data["exploration"]["lock_waits"], 2)
            assert_stock_verified(self, data)
            run_repro_python(self, repro, "sqlite_busy_snapshot")

    def test_returning_save_repro_and_replay(self):
        scenario_text = '''\
version = 1
name = "returning_save"
schema = """
CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL);
CREATE TABLE log (job_id INTEGER NOT NULL, note TEXT NOT NULL);
"""

[[templates]]
name = "create_and_log"
steps = [
  { id = "ins", sql = "INSERT INTO jobs(owner) VALUES (?) RETURNING id", params = [{ param = 0 }], save = "jid" },
  { id = "check", sql = "SELECT count(*) FROM log", save = "n" },
  { id = "log", sql = "INSERT INTO log(job_id, note) VALUES (?, ?)", params = [{ var = "jid" }, { param = 0 }], when = { var = "n", op = "eq", value = 0 } },
]

[[instances]]
name = "T1"
template = "create_and_log"
params = ["alice"]

[[instances]]
name = "T2"
template = "create_and_log"
params = ["bob"]

[[invariants]]
id = "single_log"
sql = "SELECT count(*) FROM log"
expected = 1
'''
        with tempfile.TemporaryDirectory(prefix="bw-returning-") as td:
            scenario = Path(td) / "scenario.toml"
            scenario.write_text(scenario_text, encoding="utf-8")
            repro = Path(td) / "repro.py"
            proc = self.check_json(str(scenario), repro=repro)
            data = parse_json_stdout(self, proc)
            self.assertEqual((data["status"], proc.returncode), ("finding", 1), msg=data)
            self.assertEqual(data["finding"]["invariant_id"], "single_log")
            assert_stock_verified(self, data)
            run_repro_python(self, repro, "single_log")
            token = get_replay_token(data)
            replay = run_cmd(
                [str(self.binary), "replay", str(scenario), token, "--json", "--repro", str(Path(td) / "replayed.py")],
                cwd=Path(td),
            )
            self.assertEqual(replay.returncode, 1, msg=replay.stdout)
            self.assertTrue(json.loads(replay.stdout)["reproduced"])

    def test_stale_snapshot_policies(self):
        text = (ROOT / "examples/stale_snapshot.toml").read_text(encoding="utf-8")
        for policy, status, code in (("retry", "clean", 0), ("fail", "finding", 1)):
            with self.subTest(policy=policy), tempfile.TemporaryDirectory(prefix="bw-stale-") as td:
                scenario = Path(td) / "scenario.toml"
                scenario.write_text(
                    f'{text}\n[connection]\non_stale_snapshot = "{policy}"\n', encoding="utf-8"
                )
                repro = Path(td) / "repro.py"
                proc = self.check_json(str(scenario), repro=repro)
                data = parse_json_stdout(self, proc)
                self.assertEqual((data["status"], proc.returncode), (status, code), msg=data)
                self.assertGreaterEqual(data["exploration"]["stale_snapshots"], 1)
                if policy == "retry":
                    self.assertFalse(repro.exists())
                    continue
                self.assertEqual(data["finding"]["invariant_id"], "sqlite_busy_snapshot")
                assert_stock_verified(self, data)
                run_repro_python(self, repro, "sqlite_busy_snapshot")
                replay = run_cmd(
                    [str(self.binary), "replay", str(scenario), get_replay_token(data), "--json"],
                    cwd=Path(td),
                )
                self.assertEqual(replay.returncode, 1, msg=replay.stdout)
                self.assertTrue(json.loads(replay.stdout)["reproduced"])

    # --- replay -----------------------------------------------------------

    def test_replay_booking_token_and_invalid_tokens(self):
        with tempfile.TemporaryDirectory(prefix="bw-replay-") as td:
            repro = Path(td) / "check_repro.py"
            check = self.check_json("examples/booking.toml", repro=repro)
            self.assertEqual(check.returncode, 1, msg=check.stderr)
            token = get_replay_token(parse_json_stdout(self, check))
            self.assertIsInstance(token, str)

            replay_repro = Path(td) / "replayed.py"
            proc = run_cmd(
                [
                    str(self.binary),
                    "replay",
                    "examples/booking.toml",
                    token,
                    "--json",
                    "--repro",
                    str(replay_repro),
                ]
            )
            self.assertEqual(
                proc.returncode,
                1,
                msg=f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
            )
            data = parse_json_stdout(self, proc)
            self.assertIs(data.get("reproduced"), True, msg=data)
            if "token" in data:
                self.assertEqual(data.get("token"), token)
            assert_stock_verified(self, data)
            run_repro_python(self, replay_repro, "no_double_booking")

            # Invalid tokens are usage/scenario errors.
            for bad_token in ("not-a-token", "bw1:1:0.99", "bw1:0:", "bw1:4:0.0,1.0,0.1,1.1x"):
                with self.subTest(token=bad_token):
                    bad = run_cmd(
                        [str(self.binary), "replay", "examples/booking.toml", bad_token, "--json"]
                    )
                    self.assertEqual(
                        bad.returncode,
                        2,
                        msg=f"token={bad_token!r} stdout={bad.stdout!r} stderr={bad.stderr!r}",
                    )

    # --- init -------------------------------------------------------------

    def _assert_init_scenario(self, text: str):
        self.assertTrue(text.strip(), msg="init produced empty output")
        try:
            doc = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            self.fail(f"init output is not valid TOML ({exc}):\n{text}")
        self.assertEqual(doc.get("version"), 1)
        instances = doc.get("instances")
        self.assertIsInstance(instances, list, msg=doc)
        self.assertEqual(len(instances), 2, msg=doc)
        invariants = doc.get("invariants")
        self.assertIsInstance(invariants, list, msg=doc)
        placeholder = [inv for inv in invariants if inv.get("id") == "placeholder"]
        self.assertEqual(len(placeholder), 1, msg=invariants)
        self.assertEqual(placeholder[0].get("sql"), "SELECT 0")
        self.assertEqual(placeholder[0].get("expected"), 0)
        templates = doc.get("templates")
        self.assertIsInstance(templates, list, msg=doc)
        self.assertGreaterEqual(len(templates), 1)
        self.assertIn("limits", doc)
        return doc

    def test_init_text_and_json_traces(self):
        for fixture in (FIXTURES / "trace.txt", FIXTURES / "trace.json"):
            with self.subTest(fixture=fixture.name):
                proc = run_cmd([str(self.binary), "init", str(fixture)])
                self.assertEqual(
                    proc.returncode,
                    0,
                    msg=f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
                )
                self._assert_init_scenario(proc.stdout)

    def test_init_output_file_and_name_override(self):
        with tempfile.TemporaryDirectory(prefix="bw-init-") as td:
            out = Path(td) / "nested" / "scenario.toml"
            proc = run_cmd(
                [
                    str(self.binary),
                    "init",
                    str(FIXTURES / "trace.txt"),
                    "-o",
                    str(out),
                    "--name",
                    "demo_trace",
                ]
            )
            self.assertEqual(
                proc.returncode,
                0,
                msg=f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
            )
            self.assertTrue(out.exists(), msg="init -o did not write the file")
            doc = self._assert_init_scenario(out.read_text())
            self.assertEqual(doc.get("name"), "demo_trace")

    # --- CLI usage / cwd behaviour ----------------------------------------

    def test_help_and_version(self):
        help_proc = run_cmd([str(self.binary), "--help"])
        self.assertEqual(help_proc.returncode, 0, msg=help_proc.stderr)
        combined = help_proc.stdout + help_proc.stderr
        for word in ("check", "replay", "init"):
            self.assertIn(word, combined)

        ver_proc = run_cmd([str(self.binary), "--version"])
        self.assertEqual(ver_proc.returncode, 0, msg=ver_proc.stderr)
        combined = ver_proc.stdout + ver_proc.stderr
        self.assertRegex(combined, r"\b0\.1\.0\b")

    def test_usage_and_scenario_errors_exit_2(self):
        bad_invocations = [
            ["frobnicate"],
            ["check", "examples/booking.toml", "--bogus"],
            ["check", "examples/does_not_exist.toml"],
            ["check", "examples/booking.toml", "--max-schedules", "0"],
            ["replay", "examples/booking.toml"],
        ]
        for args in bad_invocations:
            with self.subTest(args=args):
                proc = run_cmd([str(self.binary), *args])
                self.assertEqual(
                    proc.returncode,
                    2,
                    msg=f"args={args!r} stdout={proc.stdout!r} stderr={proc.stderr!r}",
                )

    def test_malformed_scenario_exits_2_with_json_error(self):
        with tempfile.TemporaryDirectory(prefix="bw-malformed-") as td:
            broken = Path(td) / "broken.toml"
            broken.write_text("this is not valid toml = [\n")
            proc = run_cmd(
                [str(self.binary), "check", str(broken), "--json"]
            )
            self.assertEqual(
                proc.returncode,
                2,
                msg=f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
            )
            data = parse_json_stdout(self, proc)
            self.assertEqual(data.get("status"), "error", msg=data)
            self.assertIn("error", data)
            err = data.get("error")
            self.assertIsInstance(err, dict, msg=data)
            self.assertIn("message", err, msg=err)

            # Structurally invalid scenario (only one instance) also exits 2.
            invalid = Path(td) / "invalid.toml"
            invalid.write_text(
                'version = 1\nname = "bad"\nschema = "CREATE TABLE t (x INTEGER)"\n'
                '[[templates]]\nname = "t"\nsteps = [{ id = "s0", sql = "SELECT 1" }]\n'
                '[[instances]]\nname = "T1"\ntemplate = "t"\n'
                '[[invariants]]\nid = "i"\nsql = "SELECT 0"\nexpected = 0\n'
            )
            proc2 = run_cmd([str(self.binary), "check", str(invalid)])
            self.assertEqual(
                proc2.returncode,
                2,
                msg=f"stdout={proc2.stdout!r} stderr={proc2.stderr!r}",
            )

    def test_check_from_different_cwd_default_repro_and_no_scratch_files(self):
        with tempfile.TemporaryDirectory(prefix="bw-cwd-") as td:
            cwd = Path(td)
            scenario = EXAMPLES / "booking.toml"
            proc = run_cmd(
                [str(self.binary), "check", str(scenario), "--json"], cwd=cwd
            )
            self.assertEqual(
                proc.returncode,
                1,
                msg=f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
            )
            data = parse_json_stdout(self, proc)
            self.assertEqual(data.get("status"), "finding")
            self.assertEqual(get_finding(data).get("invariant_id"), "no_double_booking")
            # Default repro path is relative to CWD, not the scenario directory.
            default_repro = cwd / "repro.py"
            run_repro_python(self, default_repro, "no_double_booking")
            leftovers = [
                p.name
                for p in cwd.iterdir()
                if p.name.startswith("bw-run-") or p.name.startswith("bw-template")
            ]
            self.assertEqual(
                leftovers,
                [],
                msg=f"CLI left scratch DB files in CWD: {leftovers}",
            )


if __name__ == "__main__":
    try:
        binary = find_binary()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(2)
    unittest.main(verbosity=2)
