#!/usr/bin/env bash
# The 90-second demo as a typed terminal session. Every command is really run, with the
# release binary, in a temporary directory; only the typing and the pauses are staged.
# The final `init` line is shown as a hint only and is not executed.
# Record it with:
#   asciinema rec --cols 128 --rows 40 -c scripts/demo_session.sh trials/demo/demo.cast
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN="${BLOODWITNESS_BIN:-$ROOT/bloodwitness}"
[ -x "$BIN" ] || { echo "error: $BIN not found; run blood build --release" >&2; exit 2; }

DIR="$(mktemp -d "${TMPDIR:-/tmp}/bw-demo.XXXXXX")"
trap 'rm -rf "$DIR"' EXIT INT TERM
cp -r "$ROOT/examples" "$DIR/"
cp "$BIN" "$DIR/bloodwitness"
cd "$DIR"

type_out() { # type_out <text>
  local i
  for ((i = 0; i < ${#1}; i++)); do printf '%s' "${1:i:1}"; sleep 0.03; done
}
say() { # say <comment> <pause after>
  printf '\033[1;32m$\033[0m \033[2m'; type_out "# $1"; printf '\033[0m\n'; sleep "$2"
}
run() { # run <expected exit> <pause after> <command>
  local rc=0
  printf '\033[1;32m$\033[0m '; type_out "$3"; sleep 0.5; printf '\n'
  bash -c "$3" || rc=$?
  [ "$rc" -eq "$1" ] || { echo "demo: exit $rc, expected $1: $3" >&2; exit 1; }
  sleep "$2"
}

clear
say "Two requests book the same room. Each checks that it is free, then inserts." 1.5
run 0 7 "sed -n '/^steps/,/^]/p' examples/booking.toml"
say "Is there an order of these statements that books the room twice?" 1
run 1 22 "./bloodwitness check examples/booking.toml"
clear
say "It wrote a standalone script. No bloodwitness needed, only Python's own sqlite3:" 1
run 0 6 "python3 repro.py; echo \"exit \$?\""
say "A fix here: take the write lock before checking." 1
run 0 6 "sed -n '/^steps/,/^]/p' examples/booking_fixed.toml"
run 0 9 "./bloodwitness check examples/booking_fixed.toml | grep -E '^(bounded|coverage|activity|result)'"
say "Clean means: no violation in the explored schedules of this two-connection model. It is not a proof." 2
say "Your own schema: ./bloodwitness init --schema schema.sql -o scenario.toml" 4
