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
    for name in modules:
        module = importlib.import_module(name)
        suite.addTests(loader.loadTestsFromModule(module))
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
