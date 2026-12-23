#!/usr/bin/env bash
# Deterministic demo for bloodwitness (well under two minutes on a laptop).
#  1. check examples/booking.toml -> verified finding, exit 1
#  2. run the emitted stock-SQLite repro -> exit 1 with violation marker
#  3. check examples/booking_fixed.toml -> clean, exit 0, no repro written
set -eu

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ -n "${BLOODWITNESS_BIN:-}" ]; then
  BIN="$BLOODWITNESS_BIN"
else
  BIN="$ROOT/bloodwitness"
  if [ ! -x "$BIN" ]; then
    if command -v blood >/dev/null 2>&1; then
      echo "Building bloodwitness (blood build bloodwitness.main -o ./bloodwitness)..."
      blood pkg fetch # a fresh clone does not build without it
      blood build bloodwitness.main -o "$BIN"
    else
      echo "error: $BIN not found and blood is not on PATH; build the binary or set BLOODWITNESS_BIN" >&2
      exit 2
    fi
  fi
fi

if [ ! -x "$BIN" ]; then
  echo "error: bloodwitness binary is not executable: $BIN" >&2
  exit 2
fi

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/bw-demo.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT INT TERM

REPRO="$TMP_DIR/repro.py"
FIXED_REPRO="$TMP_DIR/fixed-repro.py"

run_expect() {
  expected="$1"
  shift
  echo
  echo "\$ $*"
  set +e
  "$@"
  rc=$?
  set -e
  if [ "$rc" -ne "$expected" ]; then
    echo "demo: FAILED: expected exit $expected, got $rc from: $*" >&2
    exit 1
  fi
}

echo "== bloodwitness demo =="
echo "binary: $BIN"
"$BIN" --version

run_expect 1 "$BIN" check examples/booking.toml --repro "$REPRO"

if [ ! -f "$REPRO" ]; then
  echo "demo: FAILED: repro was not written to $REPRO" >&2
  exit 1
fi

echo
echo "\$ python3 $REPRO"
set +e
REPRO_OUT="$(python3 "$REPRO" 2>&1)"
REPRO_RC=$?
set -e
printf '%s\n' "$REPRO_OUT"
if [ "$REPRO_RC" -ne 1 ]; then
  echo "demo: FAILED: repro exited $REPRO_RC, expected 1" >&2
  exit 1
fi
case "$REPRO_OUT" in
  *"BLOODWITNESS_REPRO: invariant no_double_booking violated"*) ;;
  *)
    echo "demo: FAILED: repro output did not contain the expected violation marker" >&2
    exit 1
    ;;
esac

run_expect 0 "$BIN" check examples/booking_fixed.toml --repro "$FIXED_REPRO"

if [ -e "$FIXED_REPRO" ]; then
  echo "demo: FAILED: clean fixed scenario unexpectedly wrote $FIXED_REPRO" >&2
  exit 1
fi

echo
echo "== demo complete: bug reproduced on stock SQLite; fixed scenario is clean =="
