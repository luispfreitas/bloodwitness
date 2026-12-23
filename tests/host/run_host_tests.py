#!/usr/bin/env python3
"""Run the host-side test modules.

Usage:
  python3 tests/host/run_host_tests.py            # all test_*.py in tests/host
  python3 tests/host/run_host_tests.py test_examples test_stock_repro

`test_stock_repro.py` needs only Python's standard library. `test_examples.py`
(and any verifier tests) also need the built bloodwitness binary; see
tests/host/test_examples.py for how BLOODWITNESS_BIN is resolved.
"""

from __future__ import annotations

import importlib
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def discover_modules(argv: list[str]) -> list[str]:
    if argv:
        mods = []
        for name in argv:
            if name.endswith(".py"):
                name = name[:-3]
            mods.append(name)
        return mods
    return sorted(p.stem for p in HERE.glob("test_*.py"))


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(HERE))
    modules = discover_modules(argv)
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    standalone: list[tuple[str, object]] = []
    for name in modules:
        module = importlib.import_module(name)
        tests = loader.loadTestsFromModule(module)
        if tests.countTestCases() > 0:
            suite.addTests(tests)
        elif name == "test_verify_bloodwitness" and callable(getattr(module, "main", None)):
            # The independent verifier is a plain check runner (no TestCase classes);
            # run its main() after the unittest modules and propagate its exit status.
            standalone.append((name, module.main))
    ok = True
    if suite.countTestCases() > 0:
        runner = unittest.TextTestRunner(verbosity=2)
        result = runner.run(suite)
        ok = result.wasSuccessful()
    for name, entry in standalone:
        print(f"\n== standalone verifier: {name} ==", flush=True)
        rc = entry()
        if rc != 0:
            print(f"standalone verifier {name} failed with exit {rc}", file=sys.stderr)
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
