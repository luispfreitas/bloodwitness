#!/usr/bin/env bash
# Measure binary size, startup time, check runtimes and schedules/sec.
# Emits plain key=value numeric lines. Requires the built bloodwitness binary.
set -eu

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ -n "${BLOODWITNESS_BIN:-}" ]; then
  BIN="$BLOODWITNESS_BIN"
else
  BIN="$ROOT/bloodwitness"
fi

if [ ! -x "$BIN" ]; then
  echo "error: bloodwitness binary not found or not executable: $BIN (build it or set BLOODWITNESS_BIN)" >&2
  exit 2
fi

python3 - "$BIN" <<'PY'
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time

bin_path = sys.argv[1]


def timed(args, runs=1):
    times = []
    proc = None
    for _ in range(runs):
        start = time.perf_counter()
        proc = subprocess.run(args, capture_output=True, text=True)
        end = time.perf_counter()
        times.append(end - start)
    return statistics.median(times), proc


def ms(seconds):
    return seconds * 1000.0


def emit(key, value):
    print(f"{key}={value:.3f}" if isinstance(value, float) else f"{key}={value}")


size_bytes = os.path.getsize(bin_path)
emit("binary_size_bytes", size_bytes)

version_sec, version_proc = timed([bin_path, "--version"], runs=5)
if version_proc.returncode != 0:
    print(
        f"error: --version exited {version_proc.returncode}: "
        f"{version_proc.stdout!r} {version_proc.stderr!r}",
        file=sys.stderr,
    )
    raise SystemExit(2)
emit("version_startup_ms", ms(version_sec))

with tempfile.TemporaryDirectory(prefix="bw-measure-") as td:
    booking_repro = os.path.join(td, "booking_repro.py")
    booking_sec, booking_proc = timed(
        [
            bin_path,
            "check",
            "examples/booking.toml",
            "--json",
            "--repro",
            booking_repro,
        ]
    )
    if booking_proc.returncode != 1:
        print(
            f"error: booking check exited {booking_proc.returncode}, expected 1: "
            f"{booking_proc.stdout!r} {booking_proc.stderr!r}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    booking_data = json.loads(booking_proc.stdout)
    booking_explored = booking_data["exploration"]["schedules_explored"]
    booking_timing = booking_data["timing"]

    fixed_repro = os.path.join(td, "fixed_repro.py")
    fixed_sec, fixed_proc = timed(
        [
            bin_path,
            "check",
            "examples/booking_fixed.toml",
            "--json",
            "--repro",
            fixed_repro,
        ]
    )
    if fixed_proc.returncode != 0:
        print(
            f"error: booking_fixed check exited {fixed_proc.returncode}, expected 0: "
            f"{fixed_proc.stdout!r} {fixed_proc.stderr!r}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    fixed_data = json.loads(fixed_proc.stdout)
    fixed_explored = fixed_data["exploration"]["schedules_explored"]
    fixed_timing = fixed_data["timing"]

emit("check_booking_wall_ms", ms(booking_sec))
emit("check_booking_schedules_explored", booking_explored)
emit(
    "check_booking_wall_schedules_per_sec",
    booking_explored / booking_sec if booking_sec > 0 else 0.0,
)
emit("check_booking_reported_elapsed_ms", float(booking_timing["elapsed_ms"]))
emit(
    "check_booking_reported_schedules_per_sec",
    float(booking_timing["schedules_per_sec"]),
)

emit("check_fixed_wall_ms", ms(fixed_sec))
emit("check_fixed_schedules_explored", fixed_explored)
emit(
    "check_fixed_wall_schedules_per_sec",
    fixed_explored / fixed_sec if fixed_sec > 0 else 0.0,
)
emit("check_fixed_reported_elapsed_ms", float(fixed_timing["elapsed_ms"]))
emit(
    "check_fixed_reported_schedules_per_sec",
    float(fixed_timing["schedules_per_sec"]),
)
PY
