#!/usr/bin/env python3
"""Independent, zero-dependency verification harness for bloodwitness v0.1.

This script is written by the independent verifier from docs/DESIGN.md and the
v0.1 spec.  It is intended to be run by the orchestrator AFTER the modules are
integrated and a binary exists:

    python3 tests/host/test_verify_bloodwitness.py

Environment variables:
    BLOODWITNESS_BIN       path to the built binary (default: <repo>/bloodwitness)
    BLOODWITNESS_RUN_SLOW  if set to 1, run the optional ~10s timeout check
    BLOODWITNESS_TEST_PYTHON  interpreter used for direct repro runs (default:
                           python3 from PATH, else sys.executable)

Only the Python standard library is used.  Every command is run with a timeout
in a temporary directory; the repository is never modified by the harness.
Exit status: 0 = all executed checks passed (skips do not fail), 1 = at least
one check failed, 2 = harness could not run (binary missing/not executable).
"""

from __future__ import annotations

import ast
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = REPO_ROOT / "examples"
SRC = REPO_ROOT / "src"
PACKAGE_BLOOD = REPO_ROOT / "package.blood"
README = REPO_ROOT / "README.md"
BOOKING = EXAMPLES / "booking.toml"
BOOKING_FIXED = EXAMPLES / "booking_fixed.toml"

BIN_ENV = os.environ.get("BLOODWITNESS_BIN")
BIN = Path(BIN_ENV).expanduser() if BIN_ENV else (REPO_ROOT / "bloodwitness")
if not BIN.is_absolute():
    BIN = (Path.cwd() / BIN).resolve()

HOST_PYTHON = os.environ.get("BLOODWITNESS_TEST_PYTHON") or shutil.which("python3") or sys.executable
DEFAULT_TIMEOUT = 30
CHECK_TIMEOUT = 45

BASE_TMP = None  # set in main()
HOST_SQLITE_VERSION = ""
CHECKS = []
OMIT = object()
MISSING = object()


class Failure(Exception):
    """A verification check failed."""


class SkipCheck(Exception):
    """A verification check was skipped with a clear reason."""


def check(fn):
    CHECKS.append((fn.__name__, fn))
    return fn


def fail(msg, proc=None):
    if proc is not None:
        msg += (
            f"\n    exit={proc.returncode}"
            f"\n    stdout={proc.stdout[:2500]!r}"
            f"\n    stderr={proc.stderr[:2500]!r}"
        )
    raise Failure(msg)


def require(cond, msg, proc=None):
    if not cond:
        fail(msg, proc)


def mkwork(prefix):
    safe = re.sub(r"[^a-zA-Z0-9_.-]+", "_", prefix)[:50]
    return Path(tempfile.mkdtemp(prefix=f"{safe}-", dir=BASE_TMP))


def write_file(directory, name, text):
    path = Path(directory) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


def run_external(cmd, cwd, timeout=DEFAULT_TIMEOUT, env_extra=None):
    env = dict(os.environ)
    env.pop("BLOODWITNESS_PYTHON", None)
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    try:
        return subprocess.run(
            [str(x) for x in cmd],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        raise Failure(f"command timed out after {timeout}s: {cmd!r} ({exc})")
    except OSError as exc:
        raise Failure(f"could not execute command {cmd!r}: {exc}")


def run_bin(args, cwd, timeout=DEFAULT_TIMEOUT, env_extra=None):
    return run_external([str(BIN), *[str(a) for a in args]], cwd=cwd, timeout=timeout, env_extra=env_extra)


def run_python_repro(path, cwd, timeout=20, env_extra=None):
    return run_external([HOST_PYTHON, "-I", "-B", str(path)], cwd=cwd, timeout=timeout, env_extra=env_extra)


def parse_json_strict(stdout, proc, context):
    stripped = stdout.strip()
    require(
        stripped.startswith("{") and stripped.endswith("}"),
        f"{context}: --json stdout must be one JSON object and nothing else",
        proc,
    )

    def reject_constant(token):
        raise ValueError(f"non-JSON constant {token}")

    try:
        obj = json.loads(stdout, parse_constant=reject_constant)
    except Exception as exc:
        fail(f"{context}: stdout is not strict valid JSON: {exc}", proc)
    require(isinstance(obj, dict), f"{context}: --json stdout must be a JSON object", proc)
    return obj


def require_keys(obj, keys, context):
    require(isinstance(obj, dict), f"{context}: expected object, got {type(obj).__name__}")
    missing = [k for k in keys if k not in obj]
    if missing:
        fail(f"{context}: missing required key(s): {missing}; keys present: {sorted(obj.keys())}")


def expect_error_envelope(obj, proc, context, substrings=()):
    require_keys(obj, ["tool", "version", "status", "error"], f"{context} error JSON")
    require(obj.get("tool") == "bloodwitness", f"{context}: error JSON tool must be 'bloodwitness'", proc)
    require(obj.get("version") == "0.1.0", f"{context}: error JSON version must be '0.1.0'", proc)
    require(obj.get("status") == "error", f"{context}: error JSON status must be 'error'", proc)
    err = obj.get("error")
    require(isinstance(err, dict), f"{context}: error must be object with kind/message", proc)
    require(isinstance(err.get("kind"), str) and err["kind"].strip(), f"{context}: error.kind missing/empty", proc)
    require(isinstance(err.get("message"), str) and err["message"].strip(), f"{context}: error.message missing/empty", proc)
    msg = err["message"].lower()
    for sub in substrings:
        require(sub.lower() in msg, f"{context}: error.message missing {sub!r}: {err['message']!r}", proc)


def aux_field(obj, key):
    if isinstance(obj, dict) and key in obj:
        return obj[key]
    finding = obj.get("finding") if isinstance(obj, dict) else None
    if isinstance(finding, dict) and key in finding:
        return finding[key]
    return MISSING


def find_stock_fields(obj):
    candidates = [obj]
    for key in ("stock", "repro"):
        val = obj.get(key) if isinstance(obj, dict) else None
        if isinstance(val, dict):
            candidates.append(val)
    for key in ("finding",):
        val = obj.get(key) if isinstance(obj, dict) else None
        if isinstance(val, dict):
            candidates.append(val)
    def get(keys):
        for cand in candidates:
            for key in keys:
                if key in cand:
                    return cand[key]
        return MISSING
    return (
        get(["stock_verified", "verified"]),
        get(["stock_sqlite_version", "sqlite_version"]),
        get(["marker"]),
    )


def query_stock_sqlite_version():
    proc = run_external(
        [HOST_PYTHON, "-I", "-B", "-c", "import sqlite3; print(sqlite3.sqlite_version)"],
        cwd=REPO_ROOT,
        timeout=10,
    )
    require(proc.returncode == 0, "could not query host python sqlite3 version", proc)
    return proc.stdout.strip()


# ---------------------------------------------------------------------------
# TOML/scenario construction helpers
# ---------------------------------------------------------------------------

def toml_str(s):
    out = ['"']
    for ch in s:
        cp = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif cp < 0x20 or cp == 0x7F:
            out.append(f"\\u{cp:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def build_scenario(
    *,
    version="1",
    name=None,
    description=None,
    schema=None,
    data=None,
    templates=None,
    instances=None,
    invariants=None,
    limits=None,
    extra_top="",
):
    parts = []
    if version is not None:
        parts.append(f"version = {version}")
    if name is not None:
        parts.append(f"name = {name}")
    if description is not None:
        parts.append(f"description = {description}")
    if schema is not None:
        parts.append(f"schema = {schema}")
    if data is not None:
        parts.append(f"data = {data}")
    if extra_top:
        parts.append(extra_top)
    if templates is not None:
        parts.append(templates)
    if instances is not None:
        parts.append(instances)
    if invariants is not None:
        parts.append(invariants)
    if limits is not None:
        parts.append(limits)
    return "\n".join(parts) + "\n"


DEFAULT_TEMPLATES = (
    '[[templates]]\n'
    'name = "one"\n'
    'steps = [\n'
    '  { id = "s", sql = "INSERT INTO t(x) VALUES (1)" },\n'
    ']'
)
DEFAULT_INSTANCES = (
    '[[instances]]\nname = "T1"\ntemplate = "one"\n\n'
    '[[instances]]\nname = "T2"\ntemplate = "one"'
)
DEFAULT_INVARIANTS = (
    '[[invariants]]\n'
    'id = "always"\n'
    'sql = "SELECT 0"\n'
    'expected = 0'
)


def default_scenario(**overrides):
    params = dict(
        version="1",
        name=toml_str("valid"),
        description=None,
        schema=toml_str("CREATE TABLE t(x INTEGER);"),
        data=None,
        templates=DEFAULT_TEMPLATES,
        instances=DEFAULT_INSTANCES,
        invariants=DEFAULT_INVARIANTS,
        limits=None,
        extra_top="",
    )
    params.update(overrides)
    return build_scenario(**params)


def make_step(id, sql, when=None, save=None):
    parts = [f"id = {toml_str(id)}", f"sql = {toml_str(sql)}"]
    if when is not None:
        parts.append("when = " + when)
    if save is not None:
        parts.append("save = " + toml_str(save))
    return "{ " + ", ".join(parts) + " }"


def make_when(var, op=None, value=0, omit_var=False, omit_value=False):
    parts = []
    if not omit_var:
        parts.append(f"var = {toml_str(var)}")
    if op is not None:
        parts.append(f"op = {toml_str(op)}")
    if not omit_value:
        parts.append(f"value = {value}")
    return "{ " + ", ".join(parts) + " }"


def make_template(name, steps, extra_lines="", steps_raw=None):
    body = ",\n  ".join(steps) if steps_raw is None else steps_raw
    text = f"[[templates]]\nname = {toml_str(name)}\nsteps = [\n  {body},\n]"
    if extra_lines:
        text += "\n" + extra_lines
    return text


def make_instance(name, template_name, params=None, extra_lines="", params_raw=None):
    lines = ["[[instances]]", f"name = {toml_str(name)}", f"template = {toml_str(template_name)}"]
    if params_raw is not None:
        lines.append(f"params = {params_raw}")
    elif params is not None:
        vals = []
        for p in params:
            if isinstance(p, bool):
                vals.append("true" if p else "false")
            elif isinstance(p, str):
                vals.append(toml_str(p))
            elif isinstance(p, int):
                vals.append(str(p))
            elif p is None:
                vals.append("null")  # no TOML null literal; intentional invalid test
            else:
                vals.append(str(p))
        lines.append("params = [" + ", ".join(vals) + "]")
    if extra_lines:
        lines.append(extra_lines)
    return "\n".join(lines)


def make_invariant(id, sql, expected=OMIT, kind=None, description=None, extra_lines=""):
    lines = ["[[invariants]]", f"id = {toml_str(id)}", f"sql = {toml_str(sql)}"]
    if description is not None:
        lines.append(f"description = {toml_str(description)}")
    if kind is not None:
        lines.append(f"kind = {toml_str(kind)}")
    if expected is not OMIT:
        if isinstance(expected, bool):
            lines.append("expected = " + ("true" if expected else "false"))
        elif isinstance(expected, str):
            lines.append("expected = " + toml_str(expected))
        else:
            lines.append(f"expected = {expected}")
    if extra_lines:
        lines.append(extra_lines)
    return "\n".join(lines)


def write_scenario(directory, text, filename="scenario.toml"):
    return write_file(directory, filename, text)


def scenario_path_in(directory, text, filename="scenario.toml"):
    path = write_scenario(directory, text, filename)
    assert path.is_absolute()
    return path


# ---------------------------------------------------------------------------
# Generic assertions / helpers
# ---------------------------------------------------------------------------

def _is_explicit_non_goal_line(text, start):
    """True iff the line containing offset `start` is a bullet under an explicit
    non-goals / 'Not in v0.1' / out-of-scope markdown heading.

    This keeps the honesty audit strict for claims/reports while allowing honest
    non-goal lists such as README's "Not in v0.1" section bullet that names
    '"Jepsen" branding, and unqualified "exhaustive" or "SQLite-faithful" claims.'
    """
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", start)
    line = text[line_start:] if line_end == -1 else text[line_start:line_end]
    stripped = line.lstrip()
    bullet = bool(re.match(r"(?:[-*+]\s+|\d+[.)]\s+)", stripped))
    if not bullet:
        return False
    heading = ""
    for raw in text[:line_start].splitlines():
        st = raw.strip()
        if st.startswith("#"):
            heading = st.lstrip("#").strip().lower()
    return any(
        phrase in heading
        for phrase in ("not in v0.1", "not in v1", "non-goal", "non-goals", "out of scope", "explicit non-goals")
    )


def assert_no_banned_overclaims(text, context):
    patterns = [
        (r"\bproofs?\b", False, "proof"),
        (r"\bproves?\b", False, "proves"),
        (r"\bguarantee[sd]?\b", False, "guaranteed"),
        (r"\bJepsen\b", False, "Jepsen"),
        (r"\bSQLite-faithful\b", False, "SQLite-faithful"),
        (r"\ball schedules\b", False, "all schedules"),
        (r"\ball interleavings\b", False, "all interleavings"),
        (r"\bcorrect(?:ness)?\b", False, "correct"),
        (r"\bexhaustive\b", True, "exhaustive"),
    ]
    for pattern, qualified_ok, label in patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            if _is_explicit_non_goal_line(text, match.start()):
                continue
            before = text[max(0, match.start() - 70):match.start()].lower()
            after = text[match.end():match.end() + 70].lower()
            window = before + " " + after
            negated = re.search(
                r"\b(not|no|never|without|cannot|can't|doesn't|does not|isn't|is not|nor|unlike)\b",
                window,
            )
            if negated:
                continue
            if re.search(r"\b(non-goal|non-goals|not in v0\.1|branding)\b", window):
                continue
            if qualified_ok and re.search(r"\b(within|model|bounded|scope|two-instance|two instance)\b", window):
                continue
            snippet = text[max(0, match.start() - 45):match.end() + 45].replace("\n", "\\n")
            fail(
                f"{context}: banned/overclaiming term {label!r} used without qualification/negation: ...{snippet}..."
            )


def no_scratch_files(root):
    bad = []
    for p in Path(root).rglob("*"):
        n = p.name
        if n.startswith("bw-run-") or n == "bw-template.db" or n.startswith("bw-template.db"):
            bad.append(str(p))
    return bad


def normalize_plan_pairs(plan, context):
    require(isinstance(plan, list), f"{context}: plan must be a list, got {type(plan).__name__}")
    out = []
    for idx, item in enumerate(plan):
        if isinstance(item, dict):
            conn = item.get("conn", item.get("conn_index"))
            step = item.get("step", item.get("step_index"))
            require(
                isinstance(conn, int) and not isinstance(conn, bool)
                and isinstance(step, int) and not isinstance(step, bool),
                f"{context}: plan[{idx}] dict must have integer conn and step; got {item!r}",
            )
            out.append((conn, step))
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            conn, step = item
            require(
                isinstance(conn, int) and not isinstance(conn, bool)
                and isinstance(step, int) and not isinstance(step, bool),
                f"{context}: plan[{idx}] list must be [conn, step] ints; got {item!r}",
            )
            out.append((conn, step))
        elif isinstance(item, str) and re.fullmatch(r"\d+\.\d+", item):
            a, b = item.split(".")
            out.append((int(a), int(b)))
        else:
            fail(f"{context}: unsupported plan item shape at {idx}: {item!r}")
    return out


def parse_token(token):
    require(isinstance(token, str), f"token must be a string, got {token!r}")
    match = re.fullmatch(r"bw1:(\d+):(.*)", token)
    require(match is not None, f"invalid token format: {token!r}")
    count = int(match.group(1))
    body = match.group(2)
    if count == 0:
        require(body == "", f"token with count 0 must have empty body: {token!r}")
        return []
    require(body != "", f"token count {count} but empty body: {token!r}")
    parts = body.split(",")
    require(len(parts) == count, f"token count {count} disagrees with {len(parts)} pairs: {token!r}")
    pairs = []
    for part in parts:
        m = re.fullmatch(r"(\d+)\.(\d+)", part)
        require(m is not None, f"bad action pair {part!r} in token {token!r}")
        pairs.append((int(m.group(1)), int(m.group(2))))
    return pairs


def assert_marker_line(text, invariant_id, context):
    pat = re.compile(
        r"^BLOODWITNESS_REPRO: invariant " + re.escape(invariant_id) + r" violated sqlite=(\S+) got=(.*?) expected=(.*)$",
        re.MULTILINE,
    )
    match = pat.search(text)
    require(match is not None, f"{context}: missing/invalid stock marker line for invariant {invariant_id}: {text!r}")
    return match


def direct_run_booking_repro(repro_path, cwd, invariant_id="no_double_booking", expected_got=None, expected_expected="0"):
    proc = run_python_repro(repro_path, cwd=cwd, timeout=20)
    require(proc.returncode == 1, f"stock repro {repro_path} must exit 1, got {proc.returncode}", proc)
    combined = proc.stdout + proc.stderr
    require("Traceback" not in combined, f"stock repro produced a Python traceback:\n{combined[:2000]}")
    require("BLOODWITNESS_REPRO_ERROR" not in combined, f"stock repro reported REPRO_ERROR:\n{combined[:2000]}")
    match = assert_marker_line(proc.stdout, invariant_id, "stock repro stdout")
    version = match.group(1)
    require(
        version == HOST_SQLITE_VERSION,
        f"stock repro sqlite version {version!r} != host sqlite3 {HOST_SQLITE_VERSION!r}",
        proc,
    )
    if expected_got is not None:
        require(match.group(2).strip() == str(expected_got), f"stock repro got={match.group(2)!r}, expected {expected_got!r}", proc)
    if expected_expected is not None:
        require(
            match.group(3).strip() == str(expected_expected),
            f"stock repro expected={match.group(3)!r}, expected {expected_expected!r}",
            proc,
        )
    return proc, match


def inspect_repro_source(source, scenario_name, invariant_id="no_double_booking"):
    require(isinstance(source, str) and source.strip(), "repro source is empty")
    lines = source.splitlines()
    require(lines and lines[0].strip() == "#!/usr/bin/env python3", "repro first line must be #!/usr/bin/env python3")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        fail(f"emitted repro is not valid Python: {exc}")
    doc = ast.get_docstring(tree) or ""
    low_doc = doc.lower()
    require(doc.strip(), "repro must have a docstring")
    require("bloodwitness" in low_doc, "repro docstring must mention bloodwitness")
    require(scenario_name.lower() in low_doc, f"repro docstring must mention scenario name {scenario_name!r}")
    require("sqlite3" in low_doc, "repro docstring must mention stock sqlite3")
    require(
        "standard library" in low_doc or "stdlib" in low_doc or "standard-library" in low_doc,
        "repro docstring must note standard-library-only use",
    )
    banned_modules = {
        "socket", "ssl", "http", "urllib", "urllib2", "requests", "httpx", "ftplib", "smtplib",
        "poplib", "imaplib", "telnetlib", "xmlrpc", "ctypes", "cffi", "subprocess", "multiprocessing",
        "asyncio", "pty", "webbrowser", "tkinter",
    }
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                imported.add(top)
                require(top in sys.stdlib_module_names, f"repro imports non-stdlib module {top!r}")
                require(top not in banned_modules, f"repro imports banned module {top!r}")
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                top = node.module.split(".")[0]
                imported.add(top)
                require(top in sys.stdlib_module_names, f"repro imports non-stdlib module {top!r}")
                require(top not in banned_modules, f"repro imports banned module {top!r}")
    require("sqlite3" in imported, f"repro must import sqlite3; imports={sorted(imported)}")
    # Reject obvious shell/network/FFI usage in code (not docstring).
    bad_names = banned_modules | {"system", "popen", "spawn", "fork", "execv", "eval", "exec"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in bad_names:
            fail(f"repro uses banned identifier {node.id!r}")
        if isinstance(node, ast.Attribute) and node.attr in {"system", "popen", "spawn", "fork", "execv"}:
            fail(f"repro uses banned attribute .{node.attr}")
    lower = source.lower()
    for needle, label in [
        ("import sqlite3", "sqlite3 import"),
        ("temporarydirectory", "tempfile.TemporaryDirectory"),
        ("sqlite3.connect", "sqlite3.connect"),
        ("isolation_level", "isolation_level"),
        ("timeout", "timeout=0"),
        ("busy_timeout", "PRAGMA busy_timeout"),
        ("journal_mode", "PRAGMA journal_mode"),
        ("executescript", "executescript"),
        ("bloodwitness_repro_error:", "BLOODWITNESS_REPRO_ERROR marker"),
        ("bloodwitness_repro: invariant", "BLOODWITNESS_REPRO invariant marker"),
        ("sys.exit", "sys.exit"),
    ]:
        require(needle in lower, f"repro source missing required element: {label}")
    require(re.search(r"isolation_level\s*=\s*None", source), "repro must use isolation_level=None")
    require(re.search(r"timeout\s*=\s*0(?:\.0)?", source), "repro must use timeout=0.0 (or 0)")
    require(re.search(r"journal_mode\s*=\s*WAL|PRAGMA\s+journal_mode\s*=\s*WAL", source, re.IGNORECASE), "repro must set journal_mode=WAL")
    require(re.search(r"busy_timeout\s*=\s*0", source, re.IGNORECASE), "repro must set busy_timeout=0")
    require("sys.exit" in source, "repro must terminate via sys.exit(...)")
    require(
        re.search(r"\bsys\.exit\(\s*1\s*\)|\breturn\s+1\b", source) is not None,
        "repro must exit/return 1 on violation",
    )
    require(
        re.search(r"\bsys\.exit\(\s*2\s*\)|\breturn\s+2\b", source) is not None,
        "repro must exit/return 2 on sqlite3 error",
    )
    require(
        re.search(r"\bsys\.exit\(\s*0\s*\)|\breturn\s+0\b", source) is not None,
        "repro must have clean exit/return 0 path",
    )
    require(invariant_id in source, f"repro source missing invariant id {invariant_id!r}")
    assert_no_banned_overclaims(" ".join(lines), "emitted repro source")


# ---------------------------------------------------------------------------
# Check functions
# ---------------------------------------------------------------------------

@check
def help_and_version():
    wd = mkwork("help")
    for flag in ("--help", "-h"):
        proc = run_bin([flag], cwd=wd)
        require(proc.returncode == 0, f"{flag} must exit 0", proc)
        out = proc.stdout.lower()
        require("bloodwitness" in out, f"{flag} output must name tool", proc)
        for word in ("check", "replay", "init"):
            require(word in out, f"{flag} output must document subcommand {word}", proc)
    for flag in ("--version", "-V"):
        proc = run_bin([flag], cwd=wd)
        require(proc.returncode == 0, f"{flag} must exit 0", proc)
        out = proc.stdout.lower()
        require("bloodwitness" in out and "0.1.0" in out, f"{flag} must report bloodwitness 0.1.0", proc)
    proc = run_bin([], cwd=wd)
    require(proc.returncode == 2, "no-args invocation must exit 2", proc)
    require(proc.stderr.strip(), "no-args invocation must write usage diagnostic to stderr", proc)


@check
def usage_and_flag_errors():
    wd = mkwork("usage")
    require(BOOKING_FIXED.exists(), f"missing canonical example {BOOKING_FIXED}")
    cases = [
        (["frobnicate"], "unknown command"),
        (["check"], "missing scenario"),
        (["check", str(BOOKING_FIXED), "--bogus"], "unknown flag"),
        (["check", str(BOOKING_FIXED), "--max-schedules"], "missing max-schedules value"),
        (["check", str(BOOKING_FIXED), "--max-schedules", "0"], "zero max-schedules"),
        (["check", str(BOOKING_FIXED), "--max-schedules", "-1"], "negative max-schedules"),
        (["check", str(BOOKING_FIXED), "--max-schedules", "abc"], "non-int max-schedules"),
        (["check", str(BOOKING_FIXED), "--repro"], "missing repro value"),
        (["check", str(BOOKING_FIXED), "--python"], "missing python value"),
        (["replay", str(BOOKING_FIXED)], "missing token"),
        (["init"], "missing trace"),
        (["init", str(BOOKING_FIXED), "--bogus"], "init unknown flag"),
    ]
    failures = []
    for args, label in cases:
        try:
            proc = run_bin(args, cwd=wd, timeout=20)
            require(proc.returncode == 2, f"{label}: expected exit 2, got {proc.returncode}", proc)
            require(proc.stderr.strip() != "", f"{label}: expected diagnostic on stderr", proc)
        except Failure as exc:
            failures.append(f"{label}: {exc}")
    if failures:
        raise Failure(f"{len(failures)} usage subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))

    # Flags parse anywhere after subcommand, and -- ends flags.
    proc = run_bin(["check", "--json", str(BOOKING_FIXED)], cwd=wd, timeout=CHECK_TIMEOUT)
    require(proc.returncode == 0, "flags-before-positional check must succeed", proc)
    obj = parse_json_strict(proc.stdout, proc, "flags-before-positional")
    require(obj.get("status") == "clean", "booking_fixed flags-before-positional must be clean", proc)

    dash_dir = mkwork("dashfile")
    shutil.copyfile(BOOKING_FIXED, dash_dir / "-dash.toml")
    proc = run_bin(["check", "--", "-dash.toml"], cwd=dash_dir, timeout=CHECK_TIMEOUT)
    require(proc.returncode == 0, "check -- -dash.toml must treat -dash.toml as path", proc)


@check
def booking_check_finding_json():
    wd = mkwork("booking_finding")
    require(BOOKING.exists(), f"missing canonical example {BOOKING}")
    proc = run_bin(
        ["check", str(BOOKING), "--json", "--repro", "nested/deep/out.py"],
        cwd=wd,
        timeout=CHECK_TIMEOUT,
    )
    require(proc.returncode == 1, "booking check must exit 1 on verified finding", proc)
    obj = parse_json_strict(proc.stdout, proc, "booking check")
    require_keys(
        obj,
        ["tool", "version", "scenario", "status", "model", "exploration", "finding", "timing"],
        "booking check JSON",
    )
    require(obj["tool"] == "bloodwitness", "tool must be bloodwitness", proc)
    require(obj["version"] == "0.1.0", "version must be 0.1.0", proc)
    require(obj["status"] == "finding", "booking check status must be finding", proc)
    scenario = obj["scenario"]
    require_keys(scenario, ["name", "path", "description"], "scenario JSON")
    require(scenario["name"] == "booking", "scenario.name must be booking", proc)
    require(isinstance(scenario["path"], str) and scenario["path"], "scenario.path must be non-empty", proc)
    require(isinstance(scenario["description"], str) and "Double-booking" in scenario["description"], "scenario.description mismatch", proc)

    model = obj["model"]
    require_keys(
        model,
        ["engine", "journal_mode", "instances", "busy_timeout_ms", "lock_wait_policy"],
        "model JSON",
    )
    require(isinstance(model["engine"], str) and model["engine"].strip(), "model.engine must be non-empty", proc)
    require(model["journal_mode"] == "wal", "model.journal_mode must be 'wal'", proc)
    require(model["instances"] == 2, "model.instances must be 2", proc)
    require(model["busy_timeout_ms"] == 0, "model.busy_timeout_ms must be 0", proc)
    require(
        model["lock_wait_policy"] == "folded_to_post_commit_order",
        "model.lock_wait_policy mismatch",
        proc,
    )

    exp = obj["exploration"]
    require_keys(
        exp,
        [
            "schedules_explored", "schedules_total", "max_schedules", "depth", "max_depth",
            "bounded", "lock_waits", "stale_snapshots", "tx_failures", "failing_schedules",
            "single_instance_tested", "serial_orders_tested", "serial_failures",
        ],
        "exploration JSON",
    )
    expected_exp = {
        "schedules_explored": 6,
        "schedules_total": 6,
        "max_schedules": 1000,
        "depth": 4,
        "max_depth": 16,
        "bounded": False,
        "lock_waits": 0,
        "stale_snapshots": 0,
        "tx_failures": 0,
        "failing_schedules": 4,
        "single_instance_tested": 2,
        "serial_orders_tested": 2,
    }
    for key, val in expected_exp.items():
        require(exp[key] == val, f"booking exploration.{key}: expected {val!r}, got {exp[key]!r}", proc)
    require(isinstance(exp["serial_failures"], list) and exp["serial_failures"] == [], "booking serial_failures must be []", proc)

    finding = obj["finding"]
    require(isinstance(finding, dict), "booking finding must be object", proc)
    require_keys(
        finding,
        ["invariant_id", "description", "actions", "minimal_schedule", "violations", "shrink"],
        "finding JSON",
    )
    require(finding["invariant_id"] == "no_double_booking", "finding.invariant_id mismatch", proc)
    require(isinstance(finding["description"], str) and finding["description"].strip(), "finding.description missing", proc)

    schedule = finding["minimal_schedule"]
    require(isinstance(schedule, list) and len(schedule) == 4, "booking minimal_schedule must have 4 actions", proc)
    schedule_pairs = []
    for idx, entry in enumerate(schedule):
        require(isinstance(entry, dict), f"minimal_schedule[{idx}] must be object", proc)
        require_keys(
            entry,
            ["conn", "instance", "step", "step_id", "sql", "status", "value"],
            f"minimal_schedule[{idx}]",
        )
        require(entry["conn"] in (0, 1), f"minimal_schedule[{idx}].conn invalid", proc)
        require(isinstance(entry["step"], int) and entry["step"] in (0, 1), f"minimal_schedule[{idx}].step invalid", proc)
        expected_instance = "T1" if entry["conn"] == 0 else "T2"
        require(entry["instance"] == expected_instance, f"minimal_schedule[{idx}].instance mismatch", proc)
        if entry["step"] == 0:
            require(entry["step_id"] == "check", f"minimal_schedule[{idx}] step 0 id must be check", proc)
            require("SELECT count(*)" in entry["sql"], f"minimal_schedule[{idx}] SQL mismatch", proc)
        else:
            require(entry["step_id"] == "insert", f"minimal_schedule[{idx}] step 1 id must be insert", proc)
            require("INSERT INTO bookings" in entry["sql"], f"minimal_schedule[{idx}] SQL mismatch", proc)
        require(entry["status"] == "ok", f"minimal_schedule[{idx}].status must be ok", proc)
        require(isinstance(entry["value"], str) and entry["value"], f"minimal_schedule[{idx}].value must be non-empty string", proc)
        schedule_pairs.append((entry["conn"], entry["step"]))
    require(
        set(schedule_pairs) == {(0, 0), (0, 1), (1, 0), (1, 1)},
        f"minimal schedule actions mismatch: {schedule_pairs}",
        proc,
    )
    # Per-connection order and both checks before either insert.
    require(schedule_pairs.index((0, 0)) < schedule_pairs.index((0, 1)), "conn 0 step order broken", proc)
    require(schedule_pairs.index((1, 0)) < schedule_pairs.index((1, 1)), "conn 1 step order broken", proc)
    check_positions = [schedule_pairs.index((0, 0)), schedule_pairs.index((1, 0))]
    insert_positions = [schedule_pairs.index((0, 1)), schedule_pairs.index((1, 1))]
    require(max(check_positions) < min(insert_positions), "minimal schedule must run both checks before either insert", proc)

    if isinstance(finding["actions"], list):
        require(normalize_plan_pairs(finding["actions"], "finding.actions") == schedule_pairs, "finding.actions disagrees with minimal_schedule", proc)
    elif isinstance(finding["actions"], int):
        require(finding["actions"] == 4, "finding.actions count must be 4", proc)
    else:
        fail(f"finding.actions must be list or int, got {finding['actions']!r}", proc)

    shrink = finding["shrink"]
    require_keys(shrink, ["initial_actions", "final_actions", "replays"], "finding.shrink JSON")
    require(shrink["initial_actions"] == 4, "shrink.initial_actions must be 4", proc)
    require(shrink["final_actions"] == 4, "shrink.final_actions must be 4", proc)
    require(isinstance(shrink["replays"], int) and shrink["replays"] >= 4, "shrink.replays must be int >= 4 for minimal 4-action plan", proc)

    violations = finding["violations"]
    require(isinstance(violations, list) and len(violations) >= 1, "finding.violations must be non-empty", proc)
    first_v = violations[0]
    require_keys(first_v, ["id", "description", "got", "expected"], "violation JSON")
    require(first_v["id"] == "no_double_booking", "first violation id mismatch", proc)
    require(str(first_v["got"]).strip() == "1", f"violation got must be 1, got {first_v['got']!r}", proc)
    require(str(first_v["expected"]).strip() == "0", f"violation expected must be 0, got {first_v['expected']!r}", proc)
    require(isinstance(first_v["description"], str), "violation description must be string", proc)

    repro = aux_field(obj, "repro")
    require(isinstance(repro, dict), f"check finding JSON must include repro object (top-level or finding): got {repro!r}", proc)
    require_keys(repro, ["path", "stock_verified", "stock_sqlite_version", "marker"], "repro JSON")
    require(repro["stock_verified"] is True, "repro.stock_verified must be true", proc)
    require(isinstance(repro["stock_sqlite_version"], str) and repro["stock_sqlite_version"].strip(), "repro.stock_sqlite_version must be non-empty", proc)
    require(isinstance(repro["marker"], str), "repro.marker must be string", proc)
    require(
        "BLOODWITNESS_REPRO: invariant no_double_booking violated" in repro["marker"],
        f"repro.marker malformed: {repro['marker']!r}",
        proc,
    )
    repro_path = Path(repro["path"])
    if not repro_path.is_absolute():
        repro_path = wd / repro_path
    require(repro_path.exists(), f"reported repro path does not exist: {repro_path}", proc)
    require(repro_path.read_text(encoding="utf-8").strip() != "", "repro file is empty")
    probe = wd / ".blood" / "verify.py"
    require(probe.exists(), "probe path .blood/verify.py must exist after finding check")
    require(probe.read_text(encoding="utf-8") == repro_path.read_text(encoding="utf-8"), "probe content differs from final repro content")

    token = aux_field(obj, "replay_token")
    require(isinstance(token, str), f"replay_token must be string on finding, got {token!r}", proc)
    pairs = parse_token(token)
    require(len(pairs) == 4, f"booking replay token must have 4 actions: {token}", proc)
    require(set(pairs) == {(0, 0), (0, 1), (1, 0), (1, 1)}, f"booking token actions mismatch: {token}", proc)
    require(pairs == schedule_pairs, f"token plan {pairs} disagrees with minimal schedule {schedule_pairs}", proc)

    timing = obj["timing"]
    require_keys(timing, ["elapsed_ms", "schedules_per_sec"], "timing JSON")
    require(isinstance(timing["elapsed_ms"], (int, float)) and timing["elapsed_ms"] >= 0, "timing.elapsed_ms invalid", proc)
    require(
        isinstance(timing["schedules_per_sec"], (int, float)) and timing["schedules_per_sec"] >= 0,
        "timing.schedules_per_sec invalid",
        proc,
    )
    assert_no_banned_overclaims(proc.stdout, "booking check JSON stdout")
    require(not no_scratch_files(wd), f"scratch DB files leaked: {no_scratch_files(wd)}")


@check
def booking_text_report():
    wd = mkwork("booking_text")
    require(BOOKING.exists(), f"missing canonical example {BOOKING}")
    proc = run_bin(["check", str(BOOKING), "--repro", "out.py"], cwd=wd, timeout=CHECK_TIMEOUT)
    require(proc.returncode == 1, "booking text check must exit 1", proc)
    out = proc.stdout
    lower = out.lower()
    require("bloodwitness" in lower and "0.1.0" in out, "text report must include tool/version line", proc)
    require("booking" in lower, "text report must include scenario name", proc)
    require("double-booking" in lower or "room" in lower, "text report must include scenario description", proc)
    require(re.search(r"explored\s+6\s+of\s+6", lower), "text report must say explored 6 of 6", proc)
    require("no_double_booking" in out, "text report must name violated invariant", proc)
    require("T1" in out and "T2" in out, "text report must name instances T1/T2", proc)
    require("check" in out and "insert" in out, "text report minimal plan should name step ids", proc)
    require("SELECT count(*)" in out and "INSERT INTO" in out, "text report minimal plan should show SQL", proc)
    require("sqlite" in lower, "text report must mention stock SQLite verification", proc)
    require("out.py" in out, "text report must mention repro path", proc)
    m = re.search(r"bw1:\d+:[0-9.,]*", out)
    require(m is not None, "text report must include replay token", proc)
    pairs = parse_token(m.group(0))
    require(len(pairs) == 4 and set(pairs) == {(0, 0), (0, 1), (1, 0), (1, 1)}, f"text token invalid: {m.group(0)}", proc)
    require("replay" in lower, "text report must include exact replay command", proc)
    require("serial" in lower, "text report must include serial oracle summary", proc)
    require("lock" in lower and "fold" in lower, "text report must mention folded lock waits", proc)
    require("shrink" in lower or "minimal" in lower, "text report must include shrink summary", proc)
    require("stock" in lower or "verif" in lower, "text report must mention stock verification", proc)
    require((wd / "out.py").exists(), "text check must write repro to --repro path")
    assert_no_banned_overclaims(out, "booking text report stdout")
    require(not no_scratch_files(wd), f"scratch DB files leaked: {no_scratch_files(wd)}")


@check
def booking_repro_source_and_direct_stock_run():
    wd = mkwork("booking_repro")
    proc = run_bin(["check", str(BOOKING), "--json", "--repro", "repro_out.py"], cwd=wd, timeout=CHECK_TIMEOUT)
    require(proc.returncode == 1, "booking check for repro should exit 1", proc)
    obj = parse_json_strict(proc.stdout, proc, "booking repro check")
    repro_path = wd / "repro_out.py"
    require(repro_path.exists(), "repro_out.py was not written")
    source = repro_path.read_text(encoding="utf-8")
    inspect_repro_source(source, "booking", "no_double_booking")
    require("alice" in source and "bob" in source, "repro source must embed bound params for executed insert actions")
    require("CREATE TABLE bookings" in source, "repro source must embed schema")
    require("INSERT INTO bookings(room, day, who) VALUES (1, 4, 'seed')" in source, "repro source must embed data")
    # Direct stock execution in a fresh cwd.
    rundir = mkwork("booking_repro_run")
    p1, match = direct_run_booking_repro(repro_path, rundir, expected_got="1", expected_expected="0")
    require(p1.stderr.strip() == "", f"stock repro should not write stderr on success path: {p1.stderr!r}", p1)
    require(len(p1.stdout.strip().splitlines()) == 1, f"booking repro should print exactly one marker line: {p1.stdout!r}", p1)
    require("BLOODWITNESS_REPRO: invariant no_double_booking violated" in p1.stdout, "marker missing", p1)
    # Deterministic output across hash seeds / invocations.
    p2 = run_python_repro(repro_path, cwd=rundir, env_extra={"PYTHONHASHSEED": "123"})
    p3 = run_python_repro(repro_path, cwd=rundir, env_extra={"PYTHONHASHSEED": "999"})
    require(p2.returncode == 1 and p3.returncode == 1, "repro reruns must exit 1")
    require(p2.stdout == p1.stdout == p3.stdout, f"repro stdout not deterministic: {p1.stdout!r} vs {p2.stdout!r} vs {p3.stdout!r}")
    # Direct run must not leave files in cwd.
    leftover = [p.name for p in rundir.iterdir()]
    require(not leftover, f"stock repro left files in cwd: {leftover}")


@check
def booking_determinism():
    wd1 = mkwork("det1")
    wd2 = mkwork("det2")
    p1 = run_bin(["check", str(BOOKING), "--json", "--repro", "r1.py"], cwd=wd1, timeout=CHECK_TIMEOUT)
    p2 = run_bin(["check", str(BOOKING), "--json", "--repro", "r2.py"], cwd=wd2, timeout=CHECK_TIMEOUT)
    require(p1.returncode == 1 and p2.returncode == 1, "determinism booking checks must both exit 1", p1)
    o1 = parse_json_strict(p1.stdout, p1, "determinism run 1")
    o2 = parse_json_strict(p2.stdout, p2, "determinism run 2")
    for key in ("status", "tool", "version"):
        require(o1[key] == o2[key], f"non-deterministic {key}: {o1[key]!r} vs {o2[key]!r}")
    require(o1["exploration"] == o2["exploration"], f"non-deterministic exploration: {o1['exploration']} vs {o2['exploration']}")
    f1, f2 = o1["finding"], o2["finding"]
    require(f1 is not None and f2 is not None, "both runs must find the bug")
    for key in ("invariant_id", "description", "minimal_schedule", "violations", "shrink"):
        require(f1.get(key) == f2.get(key), f"non-deterministic finding.{key}: {f1.get(key)!r} vs {f2.get(key)!r}")
    t1 = aux_field(o1, "replay_token")
    t2 = aux_field(o2, "replay_token")
    require(t1 == t2, f"non-deterministic replay token: {t1!r} vs {t2!r}")
    if isinstance(f1.get("actions"), list) and isinstance(f2.get("actions"), list):
        require(f1["actions"] == f2["actions"], "non-deterministic finding.actions")
    src1 = (wd1 / "r1.py").read_text(encoding="utf-8")
    src2 = (wd2 / "r2.py").read_text(encoding="utf-8")
    require(src1 == src2, "emitted repro source is not deterministic between identical runs")
    # Text reports should agree on structural lines when timing digits are ignored-ish:
    # we only require both runs produce same token/plan via JSON above.


@check
def booking_fixed_clean():
    require(BOOKING_FIXED.exists(), f"missing canonical example {BOOKING_FIXED}")
    wd = mkwork("fixed_clean")
    sentinel = write_file(wd, "repro.py", "SENTINEL-CLEAN\n")
    proc = run_bin(["check", str(BOOKING_FIXED), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
    require(proc.returncode == 0, "booking_fixed check must exit 0 clean", proc)
    obj = parse_json_strict(proc.stdout, proc, "booking_fixed clean")
    require(obj.get("status") == "clean", "booking_fixed status must be clean", proc)
    exp = obj["exploration"]
    expected = {
        "schedules_explored": 70,
        "schedules_total": 70,
        "max_schedules": 1000,
        "depth": 8,
        "max_depth": 16,
        "bounded": False,
        "lock_waits": 68,
        "stale_snapshots": 0,
        "tx_failures": 0,
        "failing_schedules": 0,
        "single_instance_tested": 2,
        "serial_orders_tested": 2,
    }
    for key, val in expected.items():
        require(exp.get(key) == val, f"booking_fixed exploration.{key}: expected {val!r}, got {exp.get(key)!r}", proc)
    require(exp.get("serial_failures") == [], "booking_fixed serial_failures must be []", proc)
    require(obj.get("finding") is None, "booking_fixed finding must be null", proc)
    require(aux_field(obj, "repro") is None, f"clean check repro must be null, got {aux_field(obj, 'repro')!r}", proc)
    require(aux_field(obj, "replay_token") is None, f"clean check replay_token must be null, got {aux_field(obj, 'replay_token')!r}", proc)
    require(sentinel.read_text(encoding="utf-8") == "SENTINEL-CLEAN\n", "clean check overwrote existing repro.py")
    require(not no_scratch_files(wd), f"scratch DB files leaked: {no_scratch_files(wd)}")
    assert_no_banned_overclaims(proc.stdout, "booking_fixed clean JSON")

    # Text mode, fresh cwd, sentinel absent: no repro created.
    wd2 = mkwork("fixed_text")
    proc2 = run_bin(["check", str(BOOKING_FIXED)], cwd=wd2, timeout=CHECK_TIMEOUT)
    require(proc2.returncode == 0, "booking_fixed text check must exit 0", proc2)
    low = proc2.stdout.lower()
    require(re.search(r"explored\s+70\s+of\s+70", low), "booking_fixed text must say explored 70 of 70", proc2)
    require("clean" in low, "booking_fixed text must say clean", proc2)
    require("lock" in low and "fold" in low, "booking_fixed text must mention folded lock waits", proc2)
    require("serial" in low, "booking_fixed text must mention serial oracle summary", proc2)
    require("booking_fixed" in low, "booking_fixed text must name scenario", proc2)
    require("bloodwitness" in low and "0.1.0" in proc2.stdout, "booking_fixed text must have tool/version line", proc2)
    require(not (wd2 / "repro.py").exists(), "clean text check must not create repro.py")
    assert_no_banned_overclaims(proc2.stdout, "booking_fixed clean text")
    require(not no_scratch_files(wd2), f"scratch DB files leaked: {no_scratch_files(wd2)}")


@check
def bounded_truncation():
    require(BOOKING_FIXED.exists() and BOOKING.exists(), "canonical examples missing")
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def bounded_fixed(max_n, expected_explored):
        wd = mkwork(f"bounded_fixed_{max_n}")
        proc = run_bin(["check", str(BOOKING_FIXED), "--json", "--max-schedules", str(max_n)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, f"booking_fixed max={max_n} must exit 0 clean/bounded", proc)
        obj = parse_json_strict(proc.stdout, proc, f"bounded fixed max={max_n}")
        require(obj.get("status") == "bounded_clean", f"expected bounded_clean, got {obj.get('status')!r}", proc)
        exp = obj["exploration"]
        require(exp["bounded"] is True, "bounded must be true when cap hit", proc)
        require(exp["max_schedules"] == max_n, f"max_schedules must be {max_n}", proc)
        require(exp["schedules_explored"] == expected_explored, f"expected {expected_explored} explored", proc)
        require(exp["schedules_total"] == 70, "total must remain 70", proc)
        require(obj.get("finding") is None, "bounded fixed scenario should have no finding", proc)

    def bounded_fixed_text():
        wd = mkwork("bounded_fixed_text")
        proc = run_bin(["check", str(BOOKING_FIXED), "--max-schedules", "1"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "bounded_fixed text must exit 0", proc)
        low = proc.stdout.lower()
        require("bounded" in low, f"bounded text report must clearly say bounded: {proc.stdout[:1000]!r}", proc)
        require("clean" in low, "bounded text report must say clean", proc)
        assert_no_banned_overclaims(proc.stdout, "bounded text report")

    def bounded_booking_one():
        wd = mkwork("bounded_booking_1")
        proc = run_bin(["check", str(BOOKING), "--json", "--max-schedules", "1"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "booking --max-schedules 1 should be bounded clean exit 0", proc)
        obj = parse_json_strict(proc.stdout, proc, "bounded booking 1")
        require(obj.get("status") == "bounded_clean", f"expected bounded_clean, got {obj.get('status')!r}", proc)
        exp = obj["exploration"]
        require(exp["bounded"] is True and exp["max_schedules"] == 1 and exp["schedules_explored"] == 1, "booking bounded counters mismatch", proc)
        require(exp["schedules_total"] == 6, "booking total must be 6", proc)
        require(obj.get("finding") is None, "first canonical schedule is serialized and clean", proc)

    def bounded_booking_two():
        # CONTRACT NOTE: with the DESIGN mask-order enumeration, schedule #2 is
        # the alternating order (both checks before inserts), which triggers the
        # bug.  The contract mandates bounded=true; clean is not guaranteed for
        # --max-schedules 2 on booking.toml.  Accept either clean exit 0 or a
        # fully verified finding exit 1; never accept unverified/error/exit2.
        wd = mkwork("bounded_booking_2")
        proc = run_bin(["check", str(BOOKING), "--json", "--max-schedules", "2"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode in (0, 1), f"booking --max-schedules 2 must exit 0 or 1, got {proc.returncode}", proc)
        obj = parse_json_strict(proc.stdout, proc, "bounded booking 2")
        exp = obj["exploration"]
        require(exp["bounded"] is True, "bounded must be true", proc)
        require(exp["max_schedules"] == 2, "max_schedules must be 2", proc)
        require(exp["schedules_explored"] <= 2, "explored must be <= 2", proc)
        require(exp["schedules_total"] == 6, "total must be 6", proc)
        if proc.returncode == 0:
            require(obj.get("status") == "bounded_clean", "exit0 run must be bounded_clean", proc)
            require(obj.get("finding") is None, "exit0 run must have no finding", proc)
        else:
            require(obj.get("status") == "finding", "exit1 run must have status finding", proc)
            require(isinstance(obj.get("finding"), dict), "exit1 run must have finding object", proc)
            repro = aux_field(obj, "repro")
            require(isinstance(repro, dict) and repro.get("stock_verified") is True, "exit1 bounded finding must be stock-verified", proc)
            token = aux_field(obj, "replay_token")
            require(isinstance(token, str) and parse_token(token), "exit1 bounded finding must include replay token", proc)

    def cap_override():
        wd = mkwork("cap_override")
        proc = run_bin(["check", str(BOOKING_FIXED), "--json", "--max-schedules", "999999"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "huge max-schedules override should cap and succeed", proc)
        obj = parse_json_strict(proc.stdout, proc, "cap override")
        require(obj["exploration"]["max_schedules"] == 100000, f"max_schedules must cap at 100000, got {obj['exploration']['max_schedules']!r}", proc)
        require(obj["exploration"]["bounded"] is False, "70 schedules under cap should not be bounded", proc)

    def cap_scenario_limits():
        wd = mkwork("cap_scenario")
        text = BOOKING_FIXED.read_text(encoding="utf-8").replace("max_schedules = 1000", "max_schedules = 999999")
        scn = scenario_path_in(wd, text)
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "scenario max_schedules huge should be capped and succeed", proc)
        obj = parse_json_strict(proc.stdout, proc, "cap scenario")
        require(obj["exploration"]["max_schedules"] == 100000, "scenario max_schedules must cap at 100000", proc)

    sub("fixed max=1", lambda: bounded_fixed(1, 1))
    sub("fixed max=2", lambda: bounded_fixed(2, 2))
    sub("fixed bounded text", bounded_fixed_text)
    sub("booking max=1", bounded_booking_one)
    sub("booking max=2", bounded_booking_two)
    sub("cli cap 100000", cap_override)
    sub("scenario cap 100000", cap_scenario_limits)
    if failures:
        raise Failure(f"{len(failures)} bounded subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def serial_oracle_fixtures():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def single_violation():
        wd = mkwork("serial_single")
        schema = "CREATE TABLE t(x INTEGER);"
        tmpl = make_template("one", [make_step("ins", "INSERT INTO t(x) VALUES (1)")])
        inv = make_invariant("never_any", "SELECT count(*) FROM t", expected=0)
        scn = scenario_path_in(wd, default_scenario(name=toml_str("serial_single"), schema=toml_str(schema), templates=tmpl, invariants=inv))
        sentinel = write_file(wd, "sentinel.py", "KEEP")
        proc = run_bin(["check", str(scn), "--json", "--repro", "sentinel.py"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "serial single-violation check must exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "serial single")
        require(obj.get("status") == "serial_bug", f"status must be serial_bug, got {obj.get('status')!r}", proc)
        require(obj.get("finding") is None, "serial_bug must not have finding", proc)
        require(aux_field(obj, "repro") is None, "serial_bug JSON repro must be null", proc)
        require(aux_field(obj, "replay_token") is None, "serial_bug JSON replay_token must be null", proc)
        exp = obj["exploration"]
        require(exp.get("schedules_explored") == 0, "serial failure must explore zero schedules", proc)
        sfs = exp.get("serial_failures")
        require(isinstance(sfs, list) and len(sfs) >= 1, "serial_failures must be populated", proc)
        for sf in sfs:
            require_keys(sf, ["order", "violations"], "serial_failure")
            require(isinstance(sf["order"], str) and sf["order"], "serial_failure order missing")
            require(isinstance(sf["violations"], list) and len(sf["violations"]) >= 1, "serial_failure violations missing")
            for v in sf["violations"]:
                require_keys(v, ["id", "got", "expected"], "serial_failure violation")
        orders = [sf["order"] for sf in sfs]
        require(any(o.startswith("single:") for o in orders), f"expected a single:<instance> serial failure; got {orders}", proc)
        require(sentinel.read_text(encoding="utf-8") == "KEEP", "serial_bug overwrote sentinel repro")
        require(not (wd / ".blood" / "verify.py").exists(), "serial_bug should not run stock probe")
        text = run_bin(["check", str(scn)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(text.returncode == 2, "serial_bug text mode must exit 2", text)
        require("serial" in text.stdout.lower(), "serial_bug text report should mention serial", text)
        require(not (wd / "repro.py").exists(), "serial_bug must not write repro.py")

    def order_bug():
        wd = mkwork("serial_order")
        schema = "CREATE TABLE t(x INTEGER);"
        tmpl = make_template("one", [make_step("ins", "INSERT INTO t(x) VALUES (1)")])
        inv = make_invariant("exactly_one", "SELECT count(*) FROM t", expected=1)
        scn = scenario_path_in(wd, default_scenario(name=toml_str("serial_order"), schema=toml_str(schema), templates=tmpl, invariants=inv))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "serial order-only bug must exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "serial order")
        require(obj.get("status") == "serial_bug", "order bug status must be serial_bug", proc)
        require(obj.get("finding") is None, "order bug must have no finding", proc)
        exp = obj["exploration"]
        require(exp.get("schedules_explored") == 0, "order bug must explore zero schedules", proc)
        sfs = exp.get("serial_failures")
        require(isinstance(sfs, list) and len(sfs) >= 2, "order bug must record serial failures for both orders", proc)
        orders = [sf.get("order", "") for sf in sfs]
        require(any("T1->T2" in o for o in orders), f"missing serial T1->T2 failure; got {orders}", proc)
        require(any("T2->T1" in o for o in orders), f"missing serial T2->T1 failure; got {orders}", proc)
        require(not any(o.startswith("single:") for o in orders), f"single orders should pass; got {orders}", proc)

    def uncommitted_serial():
        wd = mkwork("serial_uncommitted")
        tmpl = make_template("one", [make_step("begin", "BEGIN")])
        scn = scenario_path_in(wd, default_scenario(name=toml_str("serial_uncommitted"), templates=tmpl))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "open transaction scenario must exit 2 serial_bug", proc)
        obj = parse_json_strict(proc.stdout, proc, "serial uncommitted")
        require(obj.get("status") == "serial_bug", "open tx status must be serial_bug", proc)
        require(obj.get("finding") is None, "open tx must not have finding", proc)
        sfs = obj["exploration"].get("serial_failures")
        require(isinstance(sfs, list) and len(sfs) >= 1, "open tx must record serial failure", proc)
        require(any(sf.get("order", "").startswith("single:") for sf in sfs), "open tx single-instance failure expected", proc)

    sub("single violation", single_violation)
    sub("order bug", order_bug)
    sub("uncommitted serial", uncommitted_serial)
    if failures:
        raise Failure(f"{len(failures)} serial subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def constraint_and_stale_are_not_findings():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def constraint_case():
        wd = mkwork("constraint")
        schema = "CREATE TABLE t(k TEXT UNIQUE);"
        steps = [
            make_step("check", "SELECT count(*) FROM t WHERE k = 'x'", save="existing"),
            make_step("insert", "INSERT INTO t(k) VALUES ('x')", when=make_when("existing", "eq", 0)),
        ]
        tmpl = make_template("one", steps)
        inv = make_invariant("exactly_one", "SELECT count(*) FROM t", expected=1)
        scn = scenario_path_in(wd, default_scenario(name=toml_str("constraint_race"), schema=toml_str(schema), templates=tmpl, invariants=inv))
        sentinel = write_file(wd, "repro.py", "KEEP")
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "constraint race scenario should be clean exit 0 (not a finding)", proc)
        obj = parse_json_strict(proc.stdout, proc, "constraint race")
        require(obj.get("status") == "clean", f"constraint race status must be clean, got {obj.get('status')!r}", proc)
        exp = obj["exploration"]
        require(exp["tx_failures"] >= 1, f"constraint schedule must increment tx_failures, got {exp['tx_failures']}", proc)
        require(exp["failing_schedules"] == 0, "constraint failure must not count as failing schedule", proc)
        require(obj.get("finding") is None, "constraint failure must not be a finding", proc)
        require(exp.get("serial_failures") == [], "constraint race should be clean serially", proc)
        require(sentinel.read_text(encoding="utf-8") == "KEEP", "constraint clean run overwrote sentinel repro.py")

    def stale_case():
        wd = mkwork("stale")
        schema = "CREATE TABLE t(v INTEGER);"
        steps = [
            make_step("begin", "BEGIN"),
            make_step("read", "SELECT count(*) FROM t"),
            make_step("write", "INSERT INTO t(v) VALUES (1)"),
            make_step("commit", "COMMIT"),
        ]
        tmpl = make_template("one", steps)
        inv = make_invariant("always", "SELECT 0", expected=0)
        scn = scenario_path_in(wd, default_scenario(name=toml_str("stale_race"), schema=toml_str(schema), templates=tmpl, invariants=inv))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "stale snapshot scenario should be clean exit 0", proc)
        obj = parse_json_strict(proc.stdout, proc, "stale race")
        require(obj.get("status") == "stale_aborts", f"stale race status must be stale_aborts, got {obj.get('status')!r}", proc)
        exp = obj["exploration"]
        require(exp["stale_snapshots"] >= 1, f"expected at least one stale snapshot, got {exp['stale_snapshots']}", proc)
        require(exp["failing_schedules"] == 0, "stale snapshot must not count as failing schedule", proc)
        require(obj.get("finding") is None, "stale snapshot must not be a finding", proc)

    sub("constraint failure not finding", constraint_case)
    sub("stale snapshot not finding", stale_case)
    if failures:
        raise Failure(f"{len(failures)} non-finding subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def transaction_edge_cases():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def empty_tx():
        wd = mkwork("empty_tx")
        tmpl = make_template("one", [make_step("begin", "BEGIN"), make_step("commit", "COMMIT")])
        scn = scenario_path_in(wd, default_scenario(name=toml_str("empty_tx"), templates=tmpl))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "empty BEGIN/COMMIT transaction scenario must be clean exit 0", proc)
        obj = parse_json_strict(proc.stdout, proc, "empty tx")
        require(obj.get("status") == "clean", "empty tx status must be clean", proc)
        require(obj.get("finding") is None, "empty tx must have no finding", proc)
        require(obj["exploration"].get("serial_failures") == [], "empty tx must have no serial failure", proc)

    def stacked_begin():
        wd = mkwork("stacked_begin")
        tmpl = make_template("one", [make_step("begin1", "BEGIN"), make_step("begin2", "BEGIN")])
        scn = scenario_path_in(wd, default_scenario(name=toml_str("stacked_begin"), templates=tmpl))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "stacked BEGIN must be diagnosed exit 2, not silently accepted", proc)
        obj = parse_json_strict(proc.stdout, proc, "stacked begin")
        expect_error_envelope(obj, proc, "stacked begin")
        require(not (wd / "repro.py").exists(), "error path must not write repro.py")

    def commit_without_begin():
        wd = mkwork("commit_without_begin")
        tmpl = make_template("one", [make_step("commit", "COMMIT")])
        scn = scenario_path_in(wd, default_scenario(name=toml_str("commit_without_begin"), templates=tmpl))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "COMMIT without BEGIN must be diagnosed exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "commit without begin")
        expect_error_envelope(obj, proc, "commit without begin")

    sub("empty transaction", empty_tx)
    sub("stacked BEGIN", stacked_begin)
    sub("COMMIT without BEGIN", commit_without_begin)
    if failures:
        raise Failure(f"{len(failures)} transaction subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def guard_operators_and_undefined_vars():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def skip_false_guards():
        wd = mkwork("guard_false")
        schema = "CREATE TABLE t(x INTEGER);"
        invalid = "SELECT * FROM no_such_guard_table"
        # Split the 8 false-guard checks across two templates (read prelude counted
        # per template): 2 templates x 5 steps = 10 total steps <= default max_depth 16,
        # C(10,5)=252 <= default max_schedules 1000, so the run is fully explored clean.
        steps_a = [make_step("read", "SELECT 0", save="v")]
        steps_b = [make_step("read", "SELECT 0", save="v")]
        false_guards_a = [
            ("eq_false", make_when("v", "eq", 5)),
            ("ne_false", make_when("v", "ne", 0)),
            ("lt_false", make_when("v", "lt", 0)),
            ("le_false", make_when("v", "le", -1)),
        ]
        false_guards_b = [
            ("gt_false", make_when("v", "gt", 0)),
            ("ge_false", make_when("v", "ge", 1)),
            ("default_eq_false", make_when("v", None, 5)),
            ("undefined_var_false", make_when("missing_var", "eq", 0)),
        ]
        for label, when in false_guards_a:
            steps_a.append(make_step(label, invalid, when=when))
        for label, when in false_guards_b:
            steps_b.append(make_step(label, invalid, when=when))
        tmpl = make_template("one", steps_a) + "\n\n" + make_template("two", steps_b)
        insts = make_instance("T1", "one") + "\n\n" + make_instance("T2", "two")
        scn = scenario_path_in(
            wd,
            default_scenario(
                name=toml_str("guard_false"),
                schema=toml_str(schema),
                templates=tmpl,
                instances=insts,
            ),
        )
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "false guards (including undefined var) must skip and stay clean", proc)
        obj = parse_json_strict(proc.stdout, proc, "guard false")
        require(obj.get("status") == "clean", "guard false status must be clean", proc)
        require(obj.get("finding") is None, "guard false no finding", proc)
        exp = obj["exploration"]
        require(exp.get("bounded") is False, "false-guard fixture should be fully explored, not capped", proc)
        require(exp.get("depth") == 10 and exp.get("schedules_total") == 252, f"false-guard fixture size changed: {exp}", proc)

    def true_guard(label, when):
        wd = mkwork(f"guard_true_{label}")
        schema = "CREATE TABLE t(x INTEGER);"
        steps = [
            make_step("read", "SELECT 0", save="v"),
            make_step("boom", "SELECT * FROM no_such_guard_table", when=when),
        ]
        tmpl = make_template("one", steps)
        scn = scenario_path_in(wd, default_scenario(name=toml_str(f"guard_true_{label}"), schema=toml_str(schema), templates=tmpl))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, f"true guard {label} must execute guarded invalid SQL and fail exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, f"guard true {label}")
        expect_error_envelope(obj, proc, f"guard true {label}", ["no_such_guard_table"])
        msg = obj["error"]["message"].lower()
        require("boom" in msg, f"guard true {label}: diagnostic must include step id/context 'boom': {obj['error']['message']!r}", proc)

    def invalid_op():
        wd = mkwork("guard_invalid_op")
        schema = "CREATE TABLE t(x INTEGER);"
        steps = [
            make_step("read", "SELECT 0", save="v"),
            make_step("bad", "SELECT 1", when=make_when("v", "wat", 0)),
        ]
        tmpl = make_template("one", steps)
        scn = scenario_path_in(wd, default_scenario(name=toml_str("guard_invalid_op"), schema=toml_str(schema), templates=tmpl))
        proc = run_bin(["check", str(scn)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "invalid guard op must be validation error exit 2", proc)
        low = proc.stderr.lower()
        require("wat" in low or "op" in low, f"invalid guard op diagnostic should mention op/operator: {proc.stderr!r}", proc)

    sub("all false guards skip", skip_false_guards)
    true_cases = [
        ("eq", make_when("v", "eq", 0)),
        ("ne", make_when("v", "ne", 1)),
        ("lt", make_when("v", "lt", 1)),
        ("le", make_when("v", "le", 0)),
        ("gt", make_when("v", "gt", -1)),
        ("ge", make_when("v", "ge", 0)),
        ("default_eq", make_when("v", None, 0)),
    ]
    for label, when in true_cases:
        sub(f"true guard {label}", lambda label=label, when=when: true_guard(label, when))
    sub("invalid guard op", invalid_op)
    if failures:
        raise Failure(f"{len(failures)} guard subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def sql_classification_forms_and_save_errors():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def clean_forms():
        wd = mkwork("sql_forms")
        schema = "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT);"
        # 6 steps/template => total 12 steps, C(12,6)=924 <= default max_schedules 1000,
        # so the clean run is complete/unbounded while covering: trailing semicolon,
        # leading -- comment, multi-line string literal with internal ';' and '?',
        # WITH/VALUES saves feeding false guards, and literal '?' with zero placeholders.
        steps = [
            make_step("semi_comment_multiline", "-- leading comment\nSELECT 'line1\nline2;a;b?c' AS x;"),
            make_step("with_save", "WITH q AS (SELECT 1 AS x) SELECT x FROM q", save="w"),
            make_step("skip_with", "SELECT * FROM no_such_with_guard", when=make_when("w", "eq", 999)),
            make_step("values_save", "VALUES (7)", save="seven"),
            make_step("skip_values", "SELECT * FROM no_such_values_guard", when=make_when("seven", "ne", 7)),
            make_step("literal_q", "INSERT INTO t(v) VALUES ('?')"),
        ]
        tmpl = make_template("one", steps)
        scn = scenario_path_in(wd, default_scenario(name=toml_str("sql_forms"), schema=toml_str(schema), templates=tmpl))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "SQL forms scenario should be clean exit 0", proc)
        obj = parse_json_strict(proc.stdout, proc, "sql forms")
        require(obj.get("status") == "clean", "SQL forms status must be clean", proc)
        require(obj.get("finding") is None, "SQL forms no finding", proc)
        exp = obj["exploration"]
        require(exp.get("bounded") is False and exp.get("schedules_explored") == 924, f"SQL forms fixture should be fully explored (924 schedules): {exp}", proc)

    def pragma_exec():
        # Per current AGENTS.md contract: PRAGMA steps are executed with exec (rows discarded),
        # not captured as row-returning steps.  No save is used here.
        wd = mkwork("sql_pragma")
        schema = "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT);"
        steps = [make_step("pragma", "PRAGMA user_version")]
        tmpl = make_template("one", steps)
        scn = scenario_path_in(wd, default_scenario(name=toml_str("sql_pragma"), schema=toml_str(schema), templates=tmpl))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "PRAGMA step without save must execute with exec and stay clean", proc)
        obj = parse_json_strict(proc.stdout, proc, "pragma exec")
        require(obj.get("status") == "clean", "pragma scenario status must be clean", proc)

    def pragma_save_rejected():
        # AGENTS.md lists save as valid only on SELECT/WITH/VALUES steps (PRAGMA rows discarded).
        wd = mkwork("sql_pragma_save")
        schema = "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT);"
        steps = [make_step("pragma", "PRAGMA user_version", save="uv")]
        tmpl = make_template("one", steps)
        scn = scenario_path_in(wd, default_scenario(name=toml_str("sql_pragma_save"), schema=toml_str(schema), templates=tmpl))
        proc = run_bin(["check", str(scn)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "save on PRAGMA step must be rejected exit 2 (PRAGMA executes with exec)", proc)
        require(proc.stderr.strip() != "", "save on PRAGMA diagnostic must be on stderr", proc)

    def insert_returning():
        wd = mkwork("sql_returning")
        schema = "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT);"
        tmpl = make_template("one", [make_step("ret", "INSERT INTO t(v) VALUES ('r') RETURNING id")])
        scn = scenario_path_in(wd, default_scenario(name=toml_str("sql_returning"), schema=toml_str(schema), templates=tmpl))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "INSERT ... RETURNING without save must execute with exec and stay clean", proc)
        obj = parse_json_strict(proc.stdout, proc, "insert returning")
        require(obj.get("status") == "clean", "insert returning status must be clean", proc)

    def internal_semicolon():
        wd = mkwork("sql_internal_semi")
        schema = "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT);"
        tmpl = make_template("one", [make_step("multi", "SELECT 1; SELECT 2")])
        scn = scenario_path_in(wd, default_scenario(name=toml_str("sql_internal_semi"), schema=toml_str(schema), templates=tmpl))
        proc = run_bin(["check", str(scn)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "internal semicolon outside literals must be rejected exit 2", proc)
        require(proc.stderr.strip() != "", "internal semicolon error must print diagnostic to stderr", proc)
        low = proc.stderr.lower()
        require("multi" in low or "step" in low or "template" in low, f"diagnostic lacks template/step context: {proc.stderr!r}", proc)
        require(";" in proc.stderr or "semicolon" in low or "statement" in low, f"diagnostic should mention semicolon/statement: {proc.stderr!r}", proc)

    def save_on_insert():
        wd = mkwork("sql_save_insert")
        schema = "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT);"
        tmpl = make_template("one", [make_step("badsave", "INSERT INTO t(v) VALUES ('x')", save="v")])
        scn = scenario_path_in(wd, default_scenario(name=toml_str("sql_save_insert"), schema=toml_str(schema), templates=tmpl))
        proc = run_bin(["check", str(scn)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "save on non-row-returning INSERT must be rejected exit 2", proc)
        low = proc.stderr.lower()
        require("save" in low or "row" in low or "badsave" in low, f"save validation diagnostic unclear: {proc.stderr!r}", proc)

    def save_bad_runtime(label, sql):
        wd = mkwork(f"sql_save_{label}")
        schema = "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT);"
        tmpl = make_template("one", [make_step("badsave", sql, save="v")])
        scn = scenario_path_in(wd, default_scenario(name=toml_str(f"sql_save_{label}"), schema=toml_str(schema), templates=tmpl))
        proc = run_bin(["check", str(scn)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, f"save {label} must be runtime scenario error exit 2", proc)
        low = proc.stderr.lower()
        require(
            any(w in low for w in ("badsave", "save", "integer", "null", "row", "variable")),
            f"save {label} diagnostic unclear: {proc.stderr!r}",
            proc,
        )
        require(not (wd / "repro.py").exists(), "save runtime error wrote repro.py")

    def save_no_row_is_null():
        # Get-or-create: a lookup that finds nothing saves NULL, and is_null guards on it.
        wd = mkwork("sql_save_norow")
        schema = "CREATE TABLE u(id INTEGER PRIMARY KEY, email TEXT);"
        steps = [
            make_step("find", "SELECT id FROM u WHERE email = 'x'", save="id"),
            make_step("create", "INSERT INTO u(email) VALUES ('x')", when='{ var = "id", op = "is_null" }'),
        ]
        inv = make_invariant("one_user", "SELECT count(*) FROM u", expected=1)
        scn = scenario_path_in(wd, default_scenario(name=toml_str("sql_save_norow"), schema=toml_str(schema), templates=make_template("one", steps), invariants=inv))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 1, "get-or-create race must be a verified finding", proc)
        obj = parse_json_strict(proc.stdout, proc, "save no row")
        require(obj["finding"]["invariant_id"] == "one_user", "get-or-create must violate one_user", proc)

    def params_binding():
        wd = mkwork("sql_params")
        schema = "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT, n INTEGER);"
        steps = [
            make_step("ins", "INSERT INTO t(v,n) VALUES (?, ?)"),
            make_step("literal", "UPDATE t SET n = n WHERE v = '?'"),
        ]
        tmpl = make_template("one", steps)
        insts = (
            make_instance("T1", "one", params=["alice", 5, "extra"])
            + "\n\n"
            + make_instance("T2", "one", params=["alice", 5, "extra"])
        )
        inv = make_invariant(
            "only_alice",
            "SELECT 1 FROM t WHERE v IS NULL OR n IS NULL OR v != 'alice' OR n != 5",
            kind="empty",
        )
        scn = scenario_path_in(
            wd,
            default_scenario(name=toml_str("sql_params"), schema=toml_str(schema), templates=tmpl, instances=insts, invariants=inv),
        )
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "parameter binding scenario should be clean exit 0", proc)
        obj = parse_json_strict(proc.stdout, proc, "params binding")
        require(obj.get("status") == "clean", "params binding status must be clean", proc)

    sub("SQL forms clean", clean_forms)
    sub("PRAGMA exec clean", pragma_exec)
    sub("save on PRAGMA rejected", pragma_save_rejected)
    sub("INSERT RETURNING", insert_returning)
    sub("internal semicolon rejected", internal_semicolon)
    sub("save on INSERT rejected", save_on_insert)
    sub("save REAL", lambda: save_bad_runtime("real", "SELECT 1.5"))
    sub("save BLOB", lambda: save_bad_runtime("blob", "SELECT x'00'"))
    sub("save no row", save_no_row_is_null)
    sub("params binding", params_binding)
    if failures:
        raise Failure(f"{len(failures)} SQL/param subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def unsupported_sql_diagnostics():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def schema_error():
        wd = mkwork("sql_schema_err")
        scn = scenario_path_in(wd, default_scenario(name=toml_str("schema_err"), schema=toml_str("CREATE TABL broken")))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "schema SQL error must exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "schema error")
        expect_error_envelope(obj, proc, "schema error")
        require("schema" in obj["error"]["message"].lower(), f"schema error message must name schema stage: {obj['error']['message']!r}", proc)

    def data_error():
        wd = mkwork("sql_data_err")
        scn = scenario_path_in(
            wd,
            default_scenario(
                name=toml_str("data_err"),
                schema=toml_str("CREATE TABLE t(x INTEGER);"),
                data=toml_str("INSERT INTO missing_data_table(x) VALUES (1);"),
            ),
        )
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "data SQL error must exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "data error")
        expect_error_envelope(obj, proc, "data error")
        msg = obj["error"]["message"].lower()
        require("data" in msg, f"data error message must name data stage: {obj['error']['message']!r}", proc)
        require("missing_data_table" in msg or "no such table" in msg, f"data error must include sqlite error text: {obj['error']['message']!r}", proc)

    def step_error():
        wd = mkwork("sql_step_err")
        schema = "CREATE TABLE t(x INTEGER);"
        tmpl = make_template("one", [make_step("badstep", "SELECT * FROM missing_step_table")])
        scn = scenario_path_in(wd, default_scenario(name=toml_str("step_err"), schema=toml_str(schema), templates=tmpl))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "step SQL error must exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "step error")
        expect_error_envelope(obj, proc, "step error")
        msg = obj["error"]["message"]
        low = msg.lower()
        require("T1" in msg or "T2" in msg, f"step error must name instance: {msg!r}", proc)
        require("badstep" in msg, f"step error must name step id: {msg!r}", proc)
        require("missing_step_table" in low or "no such table" in low, f"step error must include bsqlite error text: {msg!r}", proc)

    sub("schema error", schema_error)
    sub("data error", data_error)
    sub("step error", step_error)
    if failures:
        raise Failure(f"{len(failures)} unsupported SQL subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def invariant_forms_and_errors():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def run_scenario(label, text, *extra_args):
        wd = mkwork(label)
        scn = scenario_path_in(wd, text)
        proc = run_bin(["check", str(scn), *extra_args], cwd=wd, timeout=CHECK_TIMEOUT)
        return wd, scn, proc

    def string_clean():
        tmpl = make_template("one", [make_step("nop", "SELECT 1")])
        inv = make_invariant("txt", "SELECT v FROM t LIMIT 1", expected="ok")
        text = default_scenario(
            name=toml_str("inv_string_ok"),
            schema=toml_str("CREATE TABLE t(v TEXT);"),
            data=toml_str("INSERT INTO t(v) VALUES ('ok');"),
            templates=tmpl,
            invariants=inv,
        )
        wd, _, proc = run_scenario("inv_string_ok", text, "--json")
        require(proc.returncode == 0, "correct string invariant must be clean exit 0", proc)
        obj = parse_json_strict(proc.stdout, proc, "string invariant clean")
        require(obj.get("status") == "clean", "string invariant status must be clean", proc)

    def string_wrong():
        tmpl = make_template("one", [make_step("nop", "SELECT 1")])
        inv = make_invariant("txt", "SELECT v FROM t LIMIT 1", expected="bad")
        text = default_scenario(
            name=toml_str("inv_string_bad"),
            schema=toml_str("CREATE TABLE t(v TEXT);"),
            data=toml_str("INSERT INTO t(v) VALUES ('ok');"),
            templates=tmpl,
            invariants=inv,
        )
        wd, _, proc = run_scenario("inv_string_bad", text, "--json")
        require(proc.returncode == 2, "wrong string invariant must be serial_bug exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "string invariant bad")
        require(obj.get("status") == "serial_bug", "wrong string invariant status serial_bug", proc)
        sfs = obj["exploration"].get("serial_failures") or []
        require(len(sfs) >= 1, "wrong string invariant must record serial failure", proc)
        v = sfs[0]["violations"][0]
        require(v.get("id") == "txt", f"violation id should be txt: {v!r}", proc)
        require("ok" in str(v.get("got", "")).lower(), f"violation got should mention 'ok': {v!r}", proc)
        require("bad" in str(v.get("expected", "")).lower(), f"violation expected should mention 'bad': {v!r}", proc)

    def empty_clean():
        tmpl = make_template("one", [make_step("nop", "SELECT 1")])
        inv = make_invariant("no_rows", "SELECT 1 WHERE 0", kind="empty")
        text = default_scenario(name=toml_str("inv_empty_ok"), templates=tmpl, invariants=inv)
        wd, _, proc = run_scenario("inv_empty_ok", text, "--json")
        require(proc.returncode == 0, "kind=empty with zero rows must be clean exit 0", proc)
        obj = parse_json_strict(proc.stdout, proc, "empty invariant clean")
        require(obj.get("status") == "clean", "empty invariant status clean", proc)

    def empty_violating():
        tmpl = make_template("one", [make_step("nop", "SELECT 1")])
        inv = make_invariant("has_rows", "SELECT 1", kind="empty")
        text = default_scenario(name=toml_str("inv_empty_bad"), templates=tmpl, invariants=inv)
        wd, _, proc = run_scenario("inv_empty_bad", text, "--json")
        require(proc.returncode == 2, "kind=empty with rows must be serial_bug exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "empty invariant bad")
        require(obj.get("status") == "serial_bug", "empty violating status serial_bug", proc)
        sfs = obj["exploration"].get("serial_failures") or []
        require(len(sfs) >= 1, "empty violating invariant must record serial failure", proc)
        v = sfs[0]["violations"][0]
        require(v.get("id") == "has_rows", "empty violation id mismatch", proc)
        require("row" in str(v.get("got", "")).lower(), f"empty got should mention rows: {v!r}", proc)
        require("0 rows" in str(v.get("expected", "")).lower(), f"empty expected should be 0 rows: {v!r}", proc)

    def scalar_no_row():
        tmpl = make_template("one", [make_step("nop", "SELECT 1")])
        inv = make_invariant("no_row_scalar", "SELECT 1 WHERE 0", expected=0)
        text = default_scenario(name=toml_str("inv_norow"), templates=tmpl, invariants=inv)
        wd, _, proc = run_scenario("inv_norow", text, "--json")
        require(proc.returncode == 2, "scalar invariant with no row is a mismatch -> serial_bug exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "scalar no row")
        require(obj.get("status") == "serial_bug", "scalar no row status must be serial_bug", proc)

    def scalar_multirow():
        tmpl = make_template("one", [make_step("nop", "SELECT 1")])
        inv = make_invariant("first_cell", "SELECT 0 UNION ALL SELECT 1", expected=0)
        text = default_scenario(name=toml_str("inv_multirow"), templates=tmpl, invariants=inv)
        wd, _, proc = run_scenario("inv_multirow", text, "--json")
        require(proc.returncode == 0, "scalar invariant compares only first cell of first row", proc)
        obj = parse_json_strict(proc.stdout, proc, "scalar multirow")
        require(obj.get("status") == "clean", "scalar multirow status clean", proc)

    def invariant_query_error():
        tmpl = make_template("one", [make_step("nop", "SELECT 1")])
        inv = make_invariant("badinv", "SELECT * FROM missing_inv_table", expected=0)
        text = default_scenario(name=toml_str("inv_error"), templates=tmpl, invariants=inv)
        wd, _, proc = run_scenario("inv_error", text, "--json")
        require(proc.returncode == 2, "invariant query error must exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "invariant error")
        expect_error_envelope(obj, proc, "invariant error")
        msg = obj["error"]["message"].lower()
        require("badinv" in msg or "invariant" in msg, f"invariant error must name invariant: {obj['error']['message']!r}", proc)

    sub("string expected clean", string_clean)
    sub("string expected wrong", string_wrong)
    sub("empty kind clean", empty_clean)
    sub("empty kind violating", empty_violating)
    sub("scalar no row", scalar_no_row)
    sub("scalar multirow first cell", scalar_multirow)
    sub("invariant query error", invariant_query_error)
    if failures:
        raise Failure(f"{len(failures)} invariant subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def scenario_defaults_and_validation_matrix():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def defaults_ok():
        wd = mkwork("defaults")
        scn = scenario_path_in(wd, default_scenario(schema=toml_str(""), templates=make_template("one", [make_step("s", "SELECT 1;")])))
        proc = run_bin(["check", str(scn), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "minimal scenario with omitted description/data/limits should be clean", proc)
        obj = parse_json_strict(proc.stdout, proc, "defaults")
        require(obj.get("status") == "clean", "defaults status clean", proc)
        require(obj["scenario"]["description"] == "", f"description default must be empty string, got {obj['scenario'].get('description')!r}", proc)
        exp = obj["exploration"]
        require(exp["max_schedules"] == 1000, f"default max_schedules must be 1000, got {exp['max_schedules']!r}", proc)
        require(exp["max_depth"] == 16, f"default max_depth must be 16, got {exp['max_depth']!r}", proc)
        require(exp["depth"] == 2, f"depth should be total steps 2, got {exp['depth']!r}", proc)
        require(exp["schedules_total"] == 2, f"C(2,1) should be 2, got {exp['schedules_total']!r}", proc)
        require(exp["bounded"] is False, "defaults scenario should not be bounded", proc)

    def expect_fail(label, text, substrings=(), use_json=False):
        wd = mkwork(f"invalid_{label}")
        scn = scenario_path_in(wd, text)
        args = ["check", str(scn)]
        if use_json:
            args.append("--json")
        proc = run_bin(args, cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, f"{label}: expected exit 2, got {proc.returncode}", proc)
        if use_json:
            obj = parse_json_strict(proc.stdout, proc, f"validation {label}")
            expect_error_envelope(obj, proc, f"validation {label}", substrings)
        else:
            require(proc.stdout.strip() == "", f"{label}: parse/validation diagnostic must go to stderr only, stdout had {proc.stdout[:300]!r}", proc)
            require(proc.stderr.strip() != "", f"{label}: expected diagnostic on stderr", proc)
            low = proc.stderr.lower()
            for sub_s in substrings:
                require(sub_s.lower() in low, f"{label}: stderr missing {sub_s!r}: {proc.stderr[:800]!r}", proc)
        require(not (wd / "repro.py").exists(), f"{label}: invalid scenario must not write repro.py")

    base_schema = "CREATE TABLE t(x INTEGER);"
    default_tmpl = lambda steps=None, **kw: make_template("one", steps or [make_step("s", "INSERT INTO t(x) VALUES (1)")], **kw)
    default_inst = lambda **kw: make_instance("T1", "one", **kw) + "\n\n" + make_instance("T2", "one")

    cases = []
    def add(label, text, substrings=(), use_json=False):
        cases.append((label, text, tuple(substrings), use_json))

    add("malformed_toml", "version = [\n")
    add("version_2", default_scenario(version="2"), ["version"])
    add("version_missing", default_scenario(version=None), ["version"])
    add("version_string", default_scenario(version='"1"'), ["version"])
    add("name_empty", default_scenario(name='""'), ["name"])
    add("name_missing", default_scenario(name=None), ["name"])
    add("name_not_string", default_scenario(name="123"), ["name"])
    add("description_not_string", default_scenario(description="123"), ["description"])
    add("schema_missing", default_scenario(schema=None), ["schema"])
    add("schema_not_string", default_scenario(schema="123"), ["schema"])
    add("data_not_string", default_scenario(data="123"), ["data"])
    add("unknown_top_key", default_scenario(extra_top="bogus = 1"), ["bogus"])
    add("unknown_template_key", default_scenario(templates=default_tmpl(extra_lines="wat = 1")), ["wat"])
    add("unknown_step_key", default_scenario(templates=make_template("one", ["{ id = \"s\", sql = \"INSERT INTO t(x) VALUES (1)\", wat = 1 }"])), ["wat"])
    add("unknown_instance_key", default_scenario(instances=make_instance("T1", "one", extra_lines="wat = 1") + "\n\n" + make_instance("T2", "one")), ["wat"])
    add("unknown_invariant_key", default_scenario(invariants=make_invariant("always", "SELECT 0", expected=0, extra_lines="wat = 1")), ["wat"])
    add("unknown_limits_key", default_scenario(limits="[limits]\nmax_schedules = 1000\nmax_depth = 16\nwat = 1"), ["wat"])
    add("template_missing_name", default_scenario(templates='[[templates]]\nsteps = [\n  { id = "s", sql = "INSERT INTO t(x) VALUES (1)" },\n]'), ["name"])
    add("template_empty_name", default_scenario(templates='[[templates]]\nname = ""\nsteps = [\n  { id = "s", sql = "INSERT INTO t(x) VALUES (1)" },\n]'), ["name"])
    add("template_steps_empty", default_scenario(templates='[[templates]]\nname = "one"\nsteps = []'), ["step"])
    add("template_17_steps", default_scenario(templates=make_template("one", [make_step(f"s{i}", "SELECT 1") for i in range(17)])), ["step"])
    add("duplicate_template_names", default_scenario(templates=default_tmpl() + "\n\n" + default_tmpl()))
    add("templates_missing", default_scenario(templates=None), ["template"])
    add("instances_one", default_scenario(instances=make_instance("T1", "one")), ["exactly 2"])
    add("instances_three", default_scenario(instances=make_instance("T1", "one") + "\n\n" + make_instance("T2", "one") + "\n\n" + make_instance("T3", "one")), ["exactly 2"])
    add("instances_missing", default_scenario(instances=None), ["instance"])
    add("instance_missing_template_ref", default_scenario(instances=make_instance("T1", "nope") + "\n\n" + make_instance("T2", "one")), ["template"])
    add("instance_duplicate_names", default_scenario(instances=make_instance("T1", "one") + "\n\n" + make_instance("T1", "one")))
    add("instance_missing_name", default_scenario(instances='[[instances]]\ntemplate = "one"\n\n' + make_instance("T2", "one")), ["name"])
    add("instance_empty_name", default_scenario(instances=make_instance("", "one") + "\n\n" + make_instance("T2", "one")), ["name"])
    add("params_float", default_scenario(instances=make_instance("T1", "one", params_raw="[1.5]") + "\n\n" + make_instance("T2", "one")), ["param"])
    add("params_bool", default_scenario(instances=make_instance("T1", "one", params_raw="[true]") + "\n\n" + make_instance("T2", "one")), ["param"])
    add("params_array", default_scenario(instances=make_instance("T1", "one", params_raw="[[]]") + "\n\n" + make_instance("T2", "one")), ["param"])
    add("params_not_array", default_scenario(instances=make_instance("T1", "one", params_raw='"alice"') + "\n\n" + make_instance("T2", "one")), ["param"])
    add(
        "fewer_params_than_placeholders",
        default_scenario(
            schema=toml_str("CREATE TABLE t(v TEXT, n INTEGER);"),
            templates=make_template("one", [make_step("ins", "INSERT INTO t(v,n) VALUES (?, ?)")]),
            instances=make_instance("T1", "one", params=["only"]) + "\n\n" + make_instance("T2", "one", params=["only"]),
        ),
        ["param"],
    )
    add("invariants_missing", default_scenario(invariants=None), ["invariant"])
    add("invariants_empty", default_scenario(invariants=""), ["invariant"])
    add("invariant_missing_id", default_scenario(invariants='[[invariants]]\nsql = "SELECT 0"\nexpected = 0'), ["id"])
    add("invariant_empty_id", default_scenario(invariants='[[invariants]]\nid = ""\nsql = "SELECT 0"\nexpected = 0'), ["id"])
    add("invariant_missing_sql", default_scenario(invariants='[[invariants]]\nid = "always"\nexpected = 0'), ["sql"])
    add("invariant_empty_sql", default_scenario(invariants='[[invariants]]\nid = "always"\nsql = ""\nexpected = 0'), ["sql"])
    add("invariant_unknown_kind", default_scenario(invariants=make_invariant("always", "SELECT 0", expected=0, kind="rows")), ["kind"])
    add("invariant_empty_with_expected", default_scenario(invariants=make_invariant("always", "SELECT 1", expected=0, kind="empty")), ["expected"])
    add("invariant_scalar_missing_expected", default_scenario(invariants=make_invariant("always", "SELECT 0", expected=OMIT)), ["expected"])
    add("invariant_expected_bool", default_scenario(invariants=make_invariant("always", "SELECT 0", expected=True)), ["expected"])
    add("invariant_expected_float", default_scenario(invariants=make_invariant("always", "SELECT 0", expected=1.5)), ["expected"])
    add("invariant_duplicate_ids", default_scenario(invariants=make_invariant("always", "SELECT 0", expected=0) + "\n\n" + make_invariant("always", "SELECT 0", expected=0)))
    add("limits_max_schedules_zero", default_scenario(limits="[limits]\nmax_schedules = 0\nmax_depth = 16"), ["max_schedules"])
    add("limits_max_schedules_negative", default_scenario(limits="[limits]\nmax_schedules = -1\nmax_depth = 16"), ["max_schedules"])
    add("limits_max_depth_one", default_scenario(limits="[limits]\nmax_schedules = 1000\nmax_depth = 1"), ["max_depth"])
    add("limits_max_depth_25", default_scenario(limits="[limits]\nmax_schedules = 1000\nmax_depth = 25"), ["max_depth"])
    add("limits_wrong_type", default_scenario(limits='limits = "no"'), ["limit"])
    add(
        "total_steps_exceed_max_depth",
        default_scenario(
            schema=toml_str(base_schema),
            templates=make_template("one", [make_step(f"s{i}", "SELECT 1") for i in range(3)]),
            limits="[limits]\nmax_schedules = 1000\nmax_depth = 4",
        ),
        ["6", "4"],
    )
    add("step_missing_sql", default_scenario(schema=toml_str(base_schema), templates=make_template("one", ['{ id = "s" }'])), ["sql"])
    add("step_empty_sql", default_scenario(schema=toml_str(base_schema), templates=make_template("one", [make_step("s", "")])), ["sql"])
    add("step_internal_semicolon", default_scenario(schema=toml_str(base_schema), templates=make_template("one", [make_step("s", "SELECT 1; SELECT 2")])), [";"])
    add(
        "step_invalid_guard_op",
        default_scenario(schema=toml_str(base_schema), templates=make_template("one", [make_step("s", "SELECT 1", when=make_when("v", "wat", 0))])),
    )
    add(
        "step_guard_missing_var",
        default_scenario(schema=toml_str(base_schema), templates=make_template("one", [make_step("s", "SELECT 1", when=make_when("v", "eq", 0, omit_var=True))])),
        ["var"],
    )
    add(
        "step_guard_missing_value",
        default_scenario(schema=toml_str(base_schema), templates=make_template("one", [make_step("s", "SELECT 1", when=make_when("v", "eq", omit_value=True))])),
        ["value"],
    )
    add(
        "step_guard_value_float",
        default_scenario(schema=toml_str(base_schema), templates=make_template("one", [make_step("s", "SELECT 1", when='{ var = "v", op = "eq", value = 1.5 }')])),
        ["value"],
    )
    add("step_guard_wrong_type", default_scenario(schema=toml_str(base_schema), templates=make_template("one", [make_step("s", "SELECT 1", when='"nope"')])), ["when"])

    for label, text, subs, use_json in cases:
        sub(label, lambda label=label, text=text, subs=subs, use_json=use_json: expect_fail(label, text, subs, use_json))

    # A few JSON-envelope checks for validation errors (contract error JSON shape).
    for label, text, subs in [
        ("version_2", default_scenario(version="2"), ["version"]),
        ("instances_one", default_scenario(instances=make_instance("T1", "one")), ["exactly 2"]),
        ("unknown_top_key", default_scenario(extra_top="bogus = 1"), ["bogus"]),
    ]:
        sub(f"{label}_json", lambda label=label, text=text, subs=subs: expect_fail(f"{label}_json", text, subs, True))

    sub("defaults", defaults_ok)
    if failures:
        raise Failure(f"{len(failures)} validation subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def special_chars_toml_python_json_escaping():
    wd = mkwork("special_chars")
    weird_name = 'weird "name" \\ \n café'
    weird_desc = 'line1\nline2 "quoted" \\ backslash\t café'
    schema = "CREATE TABLE t(k TEXT);"
    data = "INSERT INTO t(k) VALUES ('base \"q\" \\ café');"
    # Seed 1 row.  Check counts ALL rows (with a weird literal predicate that is
    # always true) and saves existing.  Guard existing eq 1:
    #   single:  1 -> insert -> 2 (invariant expected 2 passes)
    #   serial:  1 -> insert -> 2; second sees 2 -> skips -> 2 (passes)
    #   concurrent: both checks see 1 -> both insert -> 3 (violates expected 2)
    check_sql = (
        "-- leading comment\n"
        "SELECT count(*) FROM t\n"
        "WHERE k IS NOT NULL AND 'base \"q\" \\ café; ? semi\nline2' IS NOT NULL"
    )
    steps = [
        make_step("check", check_sql, save="existing"),
        make_step("insert", "INSERT INTO t(k)\nVALUES (?)", when=make_when("existing", "eq", 1)),
    ]
    tmpl = make_template("one", steps)
    insts = (
        make_instance("T1", "one", params=['alice "x" \\ café\nline2'])
        + "\n\n"
        + make_instance("T2", "one", params=['bob "y" \\ café\nline3'])
    )
    inv = make_invariant("no_dup", "SELECT count(*) FROM t", expected=2, description=weird_desc)
    text = build_scenario(
        name=toml_str(weird_name),
        description=toml_str(weird_desc),
        schema=toml_str(schema),
        data=toml_str(data),
        templates=tmpl,
        instances=insts,
        invariants=inv,
    )
    scn = scenario_path_in(wd, text)
    proc = run_bin(["check", str(scn), "--json", "--repro", "nested/weird out.py"], cwd=wd, timeout=CHECK_TIMEOUT)
    require(proc.returncode == 1, "special-char finding scenario must exit 1", proc)
    obj = parse_json_strict(proc.stdout, proc, "special chars finding")
    require(obj["scenario"]["name"] == weird_name, f"JSON/TOML name escaping mismatch: {obj['scenario']['name']!r} vs {weird_name!r}", proc)
    require(obj["scenario"]["description"] == weird_desc, f"JSON/TOML description escaping mismatch: {obj['scenario']['description']!r} vs {weird_desc!r}", proc)
    require(obj.get("status") == "finding", "special-char scenario status finding", proc)
    finding = obj["finding"]
    require(finding is not None and finding.get("invariant_id") == "no_dup", "special-char finding invariant mismatch", proc)
    v = finding["violations"][0]
    require(str(v.get("got", "")).strip() == "3", f"special-char violation got must be 3, got {v!r}", proc)
    require(str(v.get("expected", "")).strip() == "2", f"special-char violation expected must be 2, got {v!r}", proc)
    token = aux_field(obj, "replay_token")
    require(isinstance(token, str) and len(parse_token(token)) == 4, f"special-char token invalid: {token!r}", proc)
    repro_path = wd / "nested" / "weird out.py"
    require(repro_path.exists(), f"special-char repro path with spaces not written: {repro_path}")
    source = repro_path.read_text(encoding="utf-8")
    require("alice" in source and "bob" in source, "special-char repro source missing bound params")
    # Directly execute emitted repro under stock Python with unicode/quotes/newlines.
    rundir = mkwork("special_chars_run")
    rproc, match = direct_run_booking_repro(repro_path, rundir, invariant_id="no_dup", expected_got="3", expected_expected="2")
    require("BLOODWITNESS_REPRO: invariant no_dup violated" in rproc.stdout, "special repro marker mismatch", rproc)
    # Error JSON escaping with quotes/backslash in path and malformed content.
    bad_dir = wd / 'dir "quoted" \\ back'
    bad_dir.mkdir(parents=True, exist_ok=True)
    bad_file = write_file(bad_dir, "bad.toml", "version = [\n")
    eproc = run_bin(["check", str(bad_file), "--json"], cwd=wd, timeout=20)
    require(eproc.returncode == 2, "malformed special-path scenario must exit 2", eproc)
    eobj = parse_json_strict(eproc.stdout, eproc, "special error JSON")
    expect_error_envelope(eobj, eproc, "special error JSON")


@check
def replay_pipeline_and_token_tampering():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    token_box = {}

    def obtain_token():
        wd = mkwork("replay_token_src")
        proc = run_bin(["check", str(BOOKING), "--json", "--repro", "out.py"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 1, "token source check must exit 1", proc)
        obj = parse_json_strict(proc.stdout, proc, "token source check")
        token = aux_field(obj, "replay_token")
        require(isinstance(token, str), "token source missing replay_token", proc)
        token_box["token"] = token
        token_box["pairs"] = parse_token(token)
        assert set(token_box["pairs"]) == {(0, 0), (0, 1), (1, 0), (1, 1)}, f"unexpected booking token {token!r}"

    def replay_success_json():
        token = token_box["token"]
        pairs = token_box["pairs"]
        wd = mkwork("replay_success")
        sentinel = write_file(wd, "sentinel.py", "REPLAY-SENTINEL")
        proc = run_bin(
            ["replay", "--json", "--repro", "nested/run/repro.py", str(BOOKING), token],
            cwd=wd,
            timeout=CHECK_TIMEOUT,
        )
        require(proc.returncode == 1, "replay of valid booking token must exit 1 after stock verification", proc)
        obj = parse_json_strict(proc.stdout, proc, "replay success JSON")
        require_keys(obj, ["token", "plan", "output", "reproduced"], "replay success JSON")
        require(obj["token"] == token, "replay JSON token mismatch", proc)
        plan_pairs = normalize_plan_pairs(obj["plan"], "replay plan")
        require(plan_pairs == pairs, f"replay plan {plan_pairs} disagrees with token {pairs}", proc)
        require(obj["reproduced"] is True, "replay reproduced must be true", proc)
        verified, version, marker = find_stock_fields(obj)
        require(verified is True, f"replay JSON stock_verified must be true, got {verified!r}", proc)
        require(isinstance(version, str) and version.strip(), f"replay JSON sqlite version missing: {version!r}", proc)
        if marker is not MISSING:
            require(isinstance(marker, str) and "BLOODWITNESS_REPRO: invariant no_double_booking violated" in marker, f"replay marker mismatch: {marker!r}", proc)
        require("BLOODWITNESS_REPRO: invariant no_double_booking violated" in json.dumps(obj), "replay JSON output should include marker line", proc)
        require(obj.get("status") != "error", "successful replay must not have error status", proc)
        out_file = wd / "nested" / "run" / "repro.py"
        require(out_file.exists(), "replay --repro nested path not written")
        require(sentinel.read_text(encoding="utf-8") == "REPLAY-SENTINEL", "replay overwrote unrelated sentinel")
        require((wd / ".blood" / "verify.py").exists(), "replay finding must create .blood/verify.py probe")
        direct_run_booking_repro(out_file, mkwork("replay_success_run"), expected_got="1", expected_expected="0")
        assert_no_banned_overclaims(proc.stdout, "replay success JSON")
        require(not no_scratch_files(wd), f"scratch DB files leaked: {no_scratch_files(wd)}")

    def replay_success_text_default_path():
        token = token_box["token"]
        wd = mkwork("replay_text")
        proc = run_bin(["replay", str(BOOKING), token], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 1, "replay text mode must exit 1 on reproduced token", proc)
        out = proc.stdout.lower()
        require("no_double_booking" in out or "reproduced" in out, "replay text report should mention invariant/reproduced", proc)
        require(token in proc.stdout, "replay text report should include token", proc)
        require("bloodwitness" in out and "0.1.0" in proc.stdout, "replay text report should include tool/version", proc)
        require((wd / "repro.py").exists(), "replay without --repro must write default repro.py in cwd")
        assert_no_banned_overclaims(proc.stdout, "replay text report")
        require(not no_scratch_files(wd), f"scratch DB files leaked: {no_scratch_files(wd)}")

    def replay_not_reproduced_text():
        wd = mkwork("replay_notrep_text")
        proc = run_bin(["replay", str(BOOKING), "bw1:2:0.0,0.1", "--repro", "should_not_exist.py"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "replay of non-reproducing token must exit 2", proc)
        combined = (proc.stdout + proc.stderr).lower()
        require(
            "did not reproduce" in combined or "not reproduce" in combined or "not reproducible" in combined,
            f"replay not_reproduced text should say token did not reproduce: stdout={proc.stdout!r} stderr={proc.stderr!r}",
            proc,
        )
        require(not (wd / "should_not_exist.py").exists(), "not_reproduced replay must not write repro")

    def replay_tokens_matrix():
        wd = mkwork("replay_tokens")
        sentinel = write_file(wd, "sentinel.py", "TOKEN-SENTINEL")
        invalid = [
            "bw2:4:0.0,1.0,0.1,1.1",
            "bw1:0:",
            "bw1:4:0.0,1.0,0.1",
            "bw1:4:0.0,1.0,0.1,1.1,",
            "bw1:4:0.0,1.0,0.1,1.1x",
            "bw1:4:0.0,1.0,0.1,-1.1",
            "bw1:3:0.0,1.0,0.1,1.1",
            "bw1:4:0.0,1.0,0.1,1.1 extra",
            "bw1:4:0.0,1.0,0.1,1",
            "bw1:4:0.0,1.0,0.1,1.1.0",
            "bw1: 4:0.0,1.0,0.1,1.1",
            "bw1:4:0.0,1.0,0.1,2.0",
            "bw1:4:0.0,1.0,0.1,1.2",
            "bw1:1:0.5",
            "",
        ]
        bad_results = []
        for tok in invalid:
            proc = run_bin(["replay", str(BOOKING), tok, "--json", "--repro", "sentinel.py"], cwd=wd, timeout=20)
            try:
                require(proc.returncode == 2, f"token {tok!r}: expected exit 2, got {proc.returncode}", proc)
                obj = parse_json_strict(proc.stdout, proc, f"token {tok!r}")
                expect_error_envelope(obj, proc, f"token {tok!r}")
                require(sentinel.read_text(encoding="utf-8") == "TOKEN-SENTINEL", f"token {tok!r} overwrote sentinel")
            except Failure as exc:
                bad_results.append(str(exc))
        valid_not_reproducing = [
            (BOOKING, "bw1:2:0.0,0.1"),
            (BOOKING_FIXED, "bw1:7:0.0,0.1,0.2,0.3,1.0,1.1,1.2"),
            (BOOKING_FIXED, "bw1:2:0.0,1.0"),
        ]
        for scenario, tok in valid_not_reproducing:
            proc = run_bin(["replay", str(scenario), tok, "--json", "--repro", "sentinel.py"], cwd=wd, timeout=CHECK_TIMEOUT)
            try:
                require(proc.returncode == 2, f"not-reproducing token {tok!r}: expected exit 2, got {proc.returncode}", proc)
                obj = parse_json_strict(proc.stdout, proc, f"not-reproducing {tok!r}")
                require(obj.get("status") == "not_reproduced", f"token {tok!r}: status must be not_reproduced, got {obj.get('status')!r}", proc)
                require(obj.get("reproduced") is False, f"token {tok!r}: reproduced must be false", proc)
                require(sentinel.read_text(encoding="utf-8") == "TOKEN-SENTINEL", f"token {tok!r} overwrote sentinel")
            except Failure as exc:
                bad_results.append(str(exc))
        if bad_results:
            raise Failure(f"{len(bad_results)} token subcase(s) failed:\n" + "\n".join(f" - {x}" for x in bad_results))

    sub("obtain token", obtain_token)
    if "token" in token_box:
        sub("replay success JSON", replay_success_json)
        sub("replay success text default path", replay_success_text_default_path)
        sub("replay not_reproduced text", replay_not_reproduced_text)
        sub("replay token matrix", replay_tokens_matrix)
    if failures:
        raise Failure(f"{len(failures)} replay subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def stock_verification_hard_rule():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def make_fake(name, body, exit_code):
        wd = mkwork(f"fake_{name}")
        path = wd / f"fake_python_{name}.sh"
        script = "#!/bin/sh\n" + body + f"\nexit {exit_code}\n"
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)
        return wd, path

    def falsy_python_json():
        wd = mkwork("stock_false")
        sentinel = write_file(wd, "sentinel.py", "FALSE-SENTINEL")
        proc = run_bin(
            ["check", str(BOOKING), "--json", "--python", "/bin/false", "--repro", "sentinel.py"],
            cwd=wd,
            timeout=CHECK_TIMEOUT,
        )
        require(proc.returncode == 2, "/bin/false stock verify must exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "unverified JSON")
        require(obj.get("status") == "unverified", f"status must be unverified, got {obj.get('status')!r}", proc)
        require(obj.get("finding") is None, f"unverified must not report finding, got {obj.get('finding')!r}", proc)
        require(aux_field(obj, "repro") is None, "unverified JSON repro must be null (no false repro reported)", proc)
        require(aux_field(obj, "replay_token") is None, "unverified JSON replay_token must be null", proc)
        require(sentinel.read_text(encoding="utf-8") == "FALSE-SENTINEL", "unverified check overwrote sentinel repro")
        probe = wd / ".blood" / "verify.py"
        require(probe.exists(), "unverified check should have created probe .blood/verify.py")
        probe_text = probe.read_text(encoding="utf-8")
        require("BLOODWITNESS_REPRO" in probe_text, "probe file does not contain emitted repro marker")
        assert_no_banned_overclaims(proc.stdout, "unverified JSON")

    def falsy_python_text():
        wd = mkwork("stock_false_text")
        sentinel = write_file(wd, "sentinel.py", "FALSE-TEXT-SENTINEL")
        proc = run_bin(
            ["check", str(BOOKING), "--python", "/bin/false", "--repro", "sentinel.py"],
            cwd=wd,
            timeout=CHECK_TIMEOUT,
        )
        require(proc.returncode == 2, "/bin/false text mode must exit 2", proc)
        require(sentinel.read_text(encoding="utf-8") == "FALSE-TEXT-SENTINEL", "unverified text check overwrote sentinel")
        combined = (proc.stdout + proc.stderr).lower()
        require(
            any(w in combined for w in ("unverified", "diverg", "stock", "did not verify", "not verified", "failed to verify")),
            f"unverified text mode needs clear divergence/unverified message: stdout={proc.stdout!r} stderr={proc.stderr!r}",
            proc,
        )
        require("unverified" in combined, "unverified text mode must label result UNVERIFIED", proc)
        require(
            "not reported as a finding" in combined or "not a finding" in combined,
            "unverified text mode must say candidate is not reported as a finding",
            proc,
        )
        require("candidate" in combined, "unverified text mode should frame rejected candidate explicitly", proc)
        require(not (wd / "new_repro.py").exists(), "unverified check should not create repro path")

    def missing_python():
        wd = mkwork("stock_missing")
        sentinel = write_file(wd, "sentinel.py", "MISSING-SENTINEL")
        missing = str(wd / "definitely-no-such-python")
        proc = run_bin(
            ["check", str(BOOKING), "--json", "--python", missing, "--repro", "sentinel.py"],
            cwd=wd,
            timeout=CHECK_TIMEOUT,
        )
        require(proc.returncode == 2, "missing python must exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "missing python JSON")
        expect_error_envelope(obj, proc, "missing python JSON")
        msg = obj["error"]["message"]
        require("cannot run python" in msg.lower(), f"missing python message must contain 'cannot run Python': {msg!r}", proc)
        require(("--python" in msg.lower()) or ("install python" in msg.lower()) or ("python 3" in msg.lower()), f"missing python message should guide install/--python: {msg!r}", proc)
        require(sentinel.read_text(encoding="utf-8") == "MISSING-SENTINEL", "missing python path overwrote sentinel")

    def env_override_and_precedence():
        wd = mkwork("stock_env")
        proc = run_bin(
            ["check", str(BOOKING), "--json", "--repro", "env_out.py"],
            cwd=wd,
            timeout=CHECK_TIMEOUT,
            env_extra={"BLOODWITNESS_PYTHON": "/bin/false"},
        )
        require(proc.returncode == 2, "BLOODWITNESS_PYTHON=/bin/false must exit 2", proc)
        obj = parse_json_strict(proc.stdout, proc, "env python JSON")
        require(obj.get("status") == "unverified", "env /bin/false status must be unverified", proc)
        require(not (wd / "env_out.py").exists(), "env /bin/false must not write repro")

        wd2 = mkwork("stock_fake_ok")
        log = wd2 / "args.log"
        fake = wd2 / "fake_ok.sh"
        fake.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$@\" >> {shlex.quote(str(log))}\n"
            "echo \"BLOODWITNESS_REPRO: invariant no_double_booking violated sqlite=3.54.1 got=1 expected=0\"\n"
            "exit 1\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        proc = run_bin(
            ["check", str(BOOKING), "--json", "--python", str(fake), "--repro", "fake_out.py"],
            cwd=wd2,
            timeout=CHECK_TIMEOUT,
            env_extra={"BLOODWITNESS_PYTHON": "/bin/false"},
        )
        require(proc.returncode == 1, "--python fake success must override env and report verified finding", proc)
        obj = parse_json_strict(proc.stdout, proc, "fake python success JSON")
        require(obj.get("status") == "finding", "fake python verified status must be finding", proc)
        require(obj.get("finding") is not None, "fake verified finding must have finding", proc)
        repro = aux_field(obj, "repro")
        require(isinstance(repro, dict), "fake verified finding must have repro object", proc)
        require(repro.get("stock_verified") is True, "fake verified repro.stock_verified must be true", proc)
        require(repro.get("stock_sqlite_version") == "3.54.1", f"fake sqlite version not propagated: {repro.get('stock_sqlite_version')!r}", proc)
        require((wd2 / "fake_out.py").exists(), "fake verified finding must write repro path")
        require(log.exists(), "fake python was not invoked/log args")
        lines = log.read_text(encoding="utf-8").splitlines()
        require("-I" in lines and "-B" in lines, f"stock_verify must pass -I and -B; args={lines}")
        require(any(line.endswith("verify.py") or line.endswith(".blood/verify.py") for line in lines), f"stock_verify should pass probe path .blood/verify.py; args={lines}")

    def fake_variants():
        variants = [
            ("wrong_id", 'echo "BLOODWITNESS_REPRO: invariant other_invariant violated sqlite=3.54.1 got=1 expected=0"', 1),
            ("no_marker", 'echo "hello"', 1),
            ("exit_0", 'echo "BLOODWITNESS_REPRO: invariant no_double_booking violated sqlite=3.54.1 got=1 expected=0"', 0),
            ("exit_2", 'echo "BLOODWITNESS_REPRO: invariant no_double_booking violated sqlite=3.54.1 got=1 expected=0"', 2),
            ("stderr_only", 'echo "BLOODWITNESS_REPRO: invariant no_double_booking violated sqlite=3.54.1 got=1 expected=0" >&2', 1),
            ("error_marker", 'echo "BLOODWITNESS_REPRO_ERROR: boom"', 2),
        ]
        errs = []
        for name, body, code in variants:
            wd, fake = make_fake(name, body, code)
            sentinel = write_file(wd, "sentinel.py", f"SENT-{name}")
            proc = run_bin(
                ["check", str(BOOKING), "--json", "--python", str(fake), "--repro", "sentinel.py"],
                cwd=wd,
                timeout=CHECK_TIMEOUT,
            )
            try:
                require(proc.returncode == 2, f"{name}: expected exit 2 unverified, got {proc.returncode}", proc)
                obj = parse_json_strict(proc.stdout, proc, f"fake {name}")
                require(obj.get("status") == "unverified", f"{name}: status must be unverified, got {obj.get('status')!r}", proc)
                require(obj.get("finding") is None, f"{name}: must not report finding", proc)
                require(sentinel.read_text(encoding="utf-8") == f"SENT-{name}", f"{name}: overwrote sentinel")
            except Failure as exc:
                errs.append(str(exc))
        if errs:
            raise Failure(f"{len(errs)} fake-verifier subcase(s) failed:\n" + "\n".join(f" - {e}" for e in errs))

    def marker_without_sqlite_version():
        wd, fake = make_fake(
            "unknown_version",
            'echo "BLOODWITNESS_REPRO: invariant no_double_booking violated"',
            1,
        )
        proc = run_bin(
            ["check", str(BOOKING), "--json", "--python", str(fake), "--repro", "unknown_out.py"],
            cwd=wd,
            timeout=CHECK_TIMEOUT,
        )
        require(proc.returncode == 1, "correct marker without sqlite= token should still verify with version unknown", proc)
        obj = parse_json_strict(proc.stdout, proc, "unknown version JSON")
        require(obj.get("status") == "finding", "unknown version verified status must be finding", proc)
        repro = aux_field(obj, "repro")
        require(isinstance(repro, dict) and repro.get("stock_verified") is True, "unknown version repro must be verified", proc)
        require(str(repro.get("stock_sqlite_version", "")).lower() == "unknown", f"unknown version must report 'unknown', got {repro.get('stock_sqlite_version')!r}", proc)
        require((wd / "unknown_out.py").exists(), "verified unknown version must write repro")

    def replay_unverified():
        wd = mkwork("replay_unverified")
        proc = run_bin(["check", str(BOOKING), "--json", "--repro", "x.py"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 1, "need booking token for replay unverified")
        obj = parse_json_strict(proc.stdout, proc, "replay unverified setup")
        token = aux_field(obj, "replay_token")
        require(isinstance(token, str), "missing token for replay unverified")
        sentinel = write_file(wd, "replay_sentinel.py", "REPLAY-UNVERIFIED")
        proc2 = run_bin(
            ["replay", str(BOOKING), token, "--json", "--python", "/bin/false", "--repro", "replay_sentinel.py"],
            cwd=wd,
            timeout=CHECK_TIMEOUT,
        )
        require(proc2.returncode == 2, "replay with /bin/false must exit 2 unverified", proc2)
        obj2 = parse_json_strict(proc2.stdout, proc2, "replay unverified JSON")
        require(obj2.get("reproduced") is False, f"replay unverified reproduced must be false, got {obj2.get('reproduced')!r}", proc2)
        require(sentinel.read_text(encoding="utf-8") == "REPLAY-UNVERIFIED", "replay unverified overwrote sentinel")
        require(obj2.get("status") in ("unverified", "error") or obj2.get("status") == "unverified", f"replay unverified status unexpected: {obj2.get('status')!r}", proc2)

    sub("/bin/false JSON unverified", falsy_python_json)
    sub("/bin/false text unverified", falsy_python_text)
    sub("missing python error", missing_python)
    sub("env override and --python precedence", env_override_and_precedence)
    sub("fake verifier variants", fake_variants)
    sub("marker without sqlite version", marker_without_sqlite_version)
    sub("replay unverified", replay_unverified)
    if failures:
        raise Failure(f"{len(failures)} stock verification subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def slow_stock_timeout():
    if os.environ.get("BLOODWITNESS_RUN_SLOW") != "1":
        raise SkipCheck("set BLOODWITNESS_RUN_SLOW=1 to run the ~10s stock timeout check")
    wd = mkwork("stock_timeout")
    fake = wd / "fake_slow.sh"
    fake.write_text(
        "#!/bin/sh\n"
        "sleep 20\n"
        "echo \"BLOODWITNESS_REPRO: invariant no_double_booking violated sqlite=3.54.1 got=1 expected=0\"\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    sentinel = write_file(wd, "sentinel.py", "SLOW-SENTINEL")
    start = time.monotonic()
    proc = run_bin(
        ["check", str(BOOKING), "--json", "--python", str(fake), "--repro", "sentinel.py"],
        cwd=wd,
        timeout=40,
    )
    elapsed = time.monotonic() - start
    require(proc.returncode == 2, "timed-out stock verify must exit 2", proc)
    require(elapsed < 25, f"stock verify timeout not bounded (~10s expected), took {elapsed:.1f}s")
    obj = parse_json_strict(proc.stdout, proc, "timeout JSON")
    require(obj.get("status") == "unverified", f"timeout status must be unverified, got {obj.get('status')!r}", proc)
    require(obj.get("finding") is None, "timeout must not report finding", proc)
    require(sentinel.read_text(encoding="utf-8") == "SLOW-SENTINEL", "timeout overwrote sentinel repro")


@check
def repro_paths_and_no_overwrite():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def clean_no_overwrite():
        wd = mkwork("repro_clean_keep")
        sentinel = write_file(wd, "custom.py", "KEEP-CLEAN")
        proc = run_bin(["check", str(BOOKING_FIXED), "--json", "--repro", "custom.py"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "booking_fixed clean must exit 0", proc)
        require(sentinel.read_text(encoding="utf-8") == "KEEP-CLEAN", "clean overwrote existing custom repro")
        require(not (wd / "nested").exists(), "clean run should not create repro parent dirs")

    def clean_absent_not_created():
        wd = mkwork("repro_clean_absent")
        proc = run_bin(["check", str(BOOKING_FIXED), "--repro", "nested/absent.py"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "booking_fixed clean must exit 0", proc)
        require(not (wd / "nested" / "absent.py").exists(), "clean run created repro file")
        require(not (wd / "nested").exists(), "clean run created repro parent dirs")

    def serial_no_overwrite():
        wd = mkwork("repro_serial_keep")
        sentinel = write_file(wd, "sentinel.py", "KEEP-SERIAL")
        schema = "CREATE TABLE t(x INTEGER);"
        tmpl = make_template("one", [make_step("ins", "INSERT INTO t(x) VALUES (1)")])
        inv = make_invariant("never_any", "SELECT count(*) FROM t", expected=0)
        scn = scenario_path_in(wd, default_scenario(schema=toml_str(schema), templates=tmpl, invariants=inv))
        proc = run_bin(["check", str(scn), "--json", "--repro", "sentinel.py"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "serial bug must exit 2", proc)
        require(sentinel.read_text(encoding="utf-8") == "KEEP-SERIAL", "serial bug overwrote sentinel repro")

    def error_no_overwrite():
        wd = mkwork("repro_error_keep")
        sentinel = write_file(wd, "sentinel.py", "KEEP-ERROR")
        bad = scenario_path_in(wd, "version = [\n")
        proc = run_bin(["check", str(bad), "--json", "--repro", "sentinel.py"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 2, "malformed scenario must exit 2", proc)
        require(sentinel.read_text(encoding="utf-8") == "KEEP-ERROR", "parse error overwrote sentinel repro")

    def verified_custom_parents():
        wd = mkwork("repro_verified_parents")
        proc = run_bin(
            ["check", str(BOOKING), "--json", "--repro", "a/b/c/out.py"],
            cwd=wd,
            timeout=CHECK_TIMEOUT,
        )
        require(proc.returncode == 1, "verified finding must exit 1", proc)
        obj = parse_json_strict(proc.stdout, proc, "verified parents")
        out = wd / "a" / "b" / "c" / "out.py"
        require(out.exists(), "verified check did not create nested parent dirs for --repro")
        repro = aux_field(obj, "repro")
        require(isinstance(repro, dict) and Path(repro.get("path", "")).name == "out.py", "reported repro path unexpected", proc)
        direct_run_booking_repro(out, mkwork("repro_verified_parents_run"), expected_got="1", expected_expected="0")
        require((wd / ".blood" / "verify.py").exists(), "probe file .blood/verify.py missing")
        require((wd / ".blood" / "verify.py").read_text(encoding="utf-8") == out.read_text(encoding="utf-8"), "probe and final repro differ")

    sub("clean keeps existing repro", clean_no_overwrite)
    sub("clean does not create repro", clean_absent_not_created)
    sub("serial_bug does not overwrite", serial_no_overwrite)
    sub("error does not overwrite", error_no_overwrite)
    sub("verified creates parent dirs", verified_custom_parents)
    if failures:
        raise Failure(f"{len(failures)} repro-path subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def cwd_independence_and_scratch_cleanliness():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def clean_from_other_cwd():
        wd = mkwork("cwd_clean")
        proc = run_bin(["check", str(BOOKING_FIXED), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "booking_fixed from other cwd must exit 0", proc)
        parse_json_strict(proc.stdout, proc, "cwd clean")
        bad = [
            p.name for p in wd.iterdir()
            if p.name.startswith("bw-") or p.name.endswith(".db") or p.name == "repro.py"
        ]
        require(not bad, f"clean run from empty cwd left scratch/repro files: {bad}")
        require(not no_scratch_files(wd), f"scratch DBs leaked: {no_scratch_files(wd)}")

    def finding_from_other_cwd():
        wd = mkwork("cwd_finding")
        scenario_dir = wd / "scenarios"
        scenario_dir.mkdir()
        scenario_copy = scenario_dir / "booking.toml"
        shutil.copyfile(BOOKING, scenario_copy)
        run_cwd = wd / "run_here"
        run_cwd.mkdir()
        proc = run_bin(["check", str(scenario_copy), "--json", "--repro", "out.py"], cwd=run_cwd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 1, "booking copy from other cwd must exit 1", proc)
        obj = parse_json_strict(proc.stdout, proc, "cwd finding")
        require(obj.get("status") == "finding", "cwd finding status", proc)
        out = run_cwd / "out.py"
        require(out.exists(), "relative --repro must resolve against cwd, not scenario dir")
        require(not (scenario_dir / "out.py").exists(), "--repro incorrectly resolved against scenario dir")
        require((run_cwd / ".blood" / "verify.py").exists(), ".blood/verify.py must be created in cwd")
        require(not no_scratch_files(wd), f"scratch DBs leaked into temp tree: {no_scratch_files(wd)}")
        # Ensure scenario dir itself has no new files.
        scen_files = sorted(p.name for p in scenario_dir.iterdir())
        require(scen_files == ["booking.toml"], f"scenario dir gained unexpected files: {scen_files}")
        # Check filesystem root is not polluted by host-Fs scratch DBs (tolerate permission errors).
        try:
            root_bad = [p.name for p in Path("/").glob("bw-*")]
            require(not root_bad, f"scratch files left at filesystem root: {root_bad}")
        except PermissionError:
            pass

    def default_repro_in_cwd():
        wd = mkwork("cwd_default_repro")
        proc = run_bin(["check", str(BOOKING)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 1, "text check from other cwd must exit 1", proc)
        require((wd / "repro.py").exists(), "default repro.py must be written in cwd")
        require("repro.py" in proc.stdout, "text report should mention default repro.py path", proc)
        require((wd / ".blood" / "verify.py").exists(), "probe .blood/verify.py must exist in cwd")
        direct_run_booking_repro(wd / "repro.py", mkwork("cwd_default_repro_run"), expected_got="1", expected_expected="0")

    sub("clean from empty cwd", clean_from_other_cwd)
    sub("finding from other cwd", finding_from_other_cwd)
    sub("default repro path in cwd", default_repro_in_cwd)
    if failures:
        raise Failure(f"{len(failures)} cwd/scratch subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def init_text_trace_and_roundtrip():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def text_trace_two_labels():
        wd = mkwork("init_text")
        trace = (
            "-- leading comment\n"
            "# hash comment\n"
            "\n"
            "SELECT 1\n"
            "\n"
            "T1: SELECT 2\n"
            "T2: SELECT 3\n"
        )
        trace_path = write_file(wd, "trace_my-sample.txt", trace)
        out_path = wd / "out" / "nested" / "scenario.toml"
        proc = run_bin(["init", str(trace_path), "-o", str(out_path)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "init text trace must exit 0", proc)
        require(out_path.exists(), "init -o did not create nested output path")
        content = out_path.read_text(encoding="utf-8")
        require(re.search(r"(?m)^version\s*=\s*1(?:\s*#.*)?\s*$", content), "init output missing version = 1")
        require(re.search(r'(?m)^name\s*=\s*["\']trace_my_sample["\'](?:\s*#.*)?\s*$', content), f"init default name sanitization mismatch:\n{content[:800]}")
        require(re.search(r'id\s*=\s*["\']placeholder["\']', content), "init output missing placeholder invariant id")
        require(re.search(r'sql\s*=\s*["\']SELECT 0["\']', content), "init output missing placeholder SELECT 0")
        require(re.search(r"expected\s*=\s*0", content), "init output missing expected = 0")
        low = content.lower()
        require("todo" in low, "init output schema/data placeholders should contain -- TODO comments")
        for word in ("duplicate", "negative", "balance"):
            require(word in low, f"init output should include commented invariant example mentioning {word!r}")
        require(re.search(r"(?m)^\[limits\](?:\s*#.*)?\s*$", content), "init output missing explicit [limits] section")
        require(re.search(r"max_schedules\s*=\s*1000", content), "init output missing max_schedules default 1000")
        require(re.search(r"max_depth\s*=\s*16", content), "init output missing max_depth default 16")
        require(re.search(r'name\s*=\s*["\']t1["\']', content), "init output missing sanitized template t1")
        require(re.search(r'name\s*=\s*["\']t2["\']', content), "init output missing sanitized template t2")
        require(content.count("s0") >= 2, "init output missing s0 step ids")
        # Round-trip: generated scenario must parse and run cleanly.
        proc2 = run_bin(["check", str(out_path), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc2.returncode == 0, "init output must parse and run cleanly", proc2)
        obj = parse_json_strict(proc2.stdout, proc2, "init generated check")
        require(obj.get("status") == "clean", "init generated scenario must be clean with placeholder invariant", proc2)

    def stdout_and_name_override():
        wd = mkwork("init_stdout")
        trace_path = write_file(wd, "MyTrace.txt", "SELECT 1\n")
        proc = run_bin(["init", str(trace_path), "--name", "custom_name"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "init to stdout must exit 0", proc)
        out = proc.stdout
        require(re.search(r'(?m)^name\s*=\s*["\']custom_name["\'](?:\s*#.*)?\s*$', out), "--name override not reflected in init output")
        require("version = 1" in out, "init stdout missing version")
        require(not (wd / "custom_name.toml").exists(), "init without -o should write stdout only")
        generated = write_file(wd, "generated.toml", out)
        proc2 = run_bin(["check", str(generated), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc2.returncode == 0, "init stdout content must parse/run cleanly", proc2)
        # default name from MyTrace.txt -> mytrace
        proc3 = run_bin(["init", str(trace_path)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc3.returncode == 0, "init default name run must exit 0", proc3)
        require(re.search(r'(?m)^name\s*=\s*["\']mytrace["\'](?:\s*#.*)?\s*$', proc3.stdout), "default init name should be lowercase stem 'mytrace'")
        # fallback when stem sanitizes empty
        odd_path = write_file(wd, "!!!.txt", "SELECT 1\n")
        proc4 = run_bin(["init", str(odd_path)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc4.returncode == 0, "init odd filename must exit 0", proc4)
        require(re.search(r'(?m)^name\s*=\s*["\']trace["\'](?:\s*#.*)?\s*$', proc4.stdout), "odd filename stem should fall back to name 'trace'")
        # flags anywhere after subcommand
        out_flagfirst = wd / "flagfirst.toml"
        proc5 = run_bin(["init", "--name", "flag_name", "-o", str(out_flagfirst), str(trace_path)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc5.returncode == 0, "init flags before positional should parse", proc5)
        require(out_flagfirst.exists(), "init flags-before-positional output missing")

    def single_label_merge():
        wd = mkwork("init_single_label")
        trace = "SELECT 1\nSELECT 2\n"
        trace_path = write_file(wd, "one.txt", trace)
        out_path = wd / "one.toml"
        proc = run_bin(["init", str(trace_path), "-o", str(out_path)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "init single-label trace must exit 0", proc)
        content = out_path.read_text(encoding="utf-8")
        require(re.search(r'(?m)^name\s*=\s*["\']tx["\'](?:\s*#.*)?\s*$', content), "single-label trace should emit one template named 'tx'")
        require(len(re.findall(r'template\s*=\s*["\']tx["\']', content)) == 2, "single-label trace should emit two instances bound to tx")
        proc2 = run_bin(["check", str(out_path), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc2.returncode == 0, "single-label init output must parse/run cleanly", proc2)
        # Two labels with identical ordered SQL: merging is nice-to-have; output must still be valid.
        wd2 = mkwork("init_same_labels")
        same = write_file(wd2, "same.txt", "T1: SELECT 1\nT2: SELECT 1\n")
        out_same = wd2 / "same.toml"
        proc3 = run_bin(["init", str(same), "-o", str(out_same)], cwd=wd2, timeout=CHECK_TIMEOUT)
        require(proc3.returncode == 0, "init identical-label trace must exit 0", proc3)
        proc4 = run_bin(["check", str(out_same), "--json"], cwd=wd2, timeout=CHECK_TIMEOUT)
        require(proc4.returncode == 0, "identical-label init output must parse/run cleanly", proc4)

    def text_quoting_roundtrip():
        wd = mkwork("init_quote_text")
        trace = "SELECT 'a\"b\\c' -- not a comment inside sql? actually trailing\nSELECT 1\n"
        # Keep the SQL simple/valid: line statement with double quote and backslash inside single-quoted literal.
        trace = "SELECT 'a\"b\\c'\nSELECT 1\n"
        trace_path = write_file(wd, "quotes.txt", trace)
        out_path = wd / "quotes.toml"
        proc = run_bin(["init", str(trace_path), "-o", str(out_path)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "init text quote/backslash trace must exit 0", proc)
        proc2 = run_bin(["check", str(out_path), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc2.returncode == 0, "init text quote/backslash output must parse/run cleanly", proc2)

    sub("text trace two labels", text_trace_two_labels)
    sub("stdout and name override", stdout_and_name_override)
    sub("single label merge", single_label_merge)
    sub("text quote roundtrip", text_quoting_roundtrip)
    if failures:
        raise Failure(f"{len(failures)} init text subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def init_json_traces_and_errors():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def json_array_aliases():
        wd = mkwork("init_json_array")
        entries = [
            {"tx": "T1", "sql": "SELECT 1"},
            {"conn": "T2", "stmt": "SELECT 2"},
            {"t": "T1", "statement": "SELECT 3"},
        ]
        trace_path = write_file(wd, "trace.json", "\n  " + json.dumps(entries, ensure_ascii=False) + "\n")
        out_path = wd / "scenario.toml"
        proc = run_bin(["init", str(trace_path), "-o", str(out_path)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "init JSON array with aliases must exit 0", proc)
        content = out_path.read_text(encoding="utf-8")
        for tname in ("t1", "t2"):
            require(re.search(rf'name\s*=\s*["\']{tname}["\']', content), f"init JSON output missing template {tname}")
        proc2 = run_bin(["check", str(out_path), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc2.returncode == 0, "init JSON array output must parse/run cleanly", proc2)

    def json_object_statements():
        wd = mkwork("init_json_object")
        entries = [{"tx": "T1", "sql": "SELECT 1"}, {"tx": "T2", "sql": "SELECT 2"}]
        trace_path = write_file(wd, "trace.json", json.dumps({"statements": entries}, ensure_ascii=False))
        out_path = wd / "scenario.toml"
        proc = run_bin(["init", str(trace_path), "-o", str(out_path)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "init JSON object statements must exit 0", proc)
        proc2 = run_bin(["check", str(out_path), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc2.returncode == 0, "init JSON object output must parse/run cleanly", proc2)

    def json_special_escaping():
        wd = mkwork("init_json_escape")
        entries = [
            {"tx": "T1", "sql": "SELECT 'héllo \"q\" \\ path'"},
            {"tx": "T1", "sql": "SELECT 'line1\nline2 café'"},
        ]
        trace_path = write_file(wd, "special.json", "\n\t" + json.dumps({"statements": entries}, ensure_ascii=False))
        out_path = wd / "scenario.toml"
        proc = run_bin(["init", str(trace_path), "-o", str(out_path)], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 0, "init JSON unicode/quotes/backslash/newline trace must exit 0", proc)
        content = out_path.read_text(encoding="utf-8")
        require("TODO" in content, "init JSON output missing TODO placeholders")
        proc2 = run_bin(["check", str(out_path), "--json"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc2.returncode == 0, "init JSON special-char output must parse/run cleanly (TOML quoting)", proc2)
        obj = parse_json_strict(proc2.stdout, proc2, "init special check")
        require(obj.get("status") == "clean", "init special-char output should be clean", proc2)

    def error_cases():
        wd = mkwork("init_errors")
        cases = [
            ("empty_text", "", "empty.txt"),
            ("comments_only", "-- comment\n# comment\n\n", "comments.txt"),
            ("malformed_json", "[{\"sql\":", "bad.json"),
            ("empty_array", "[]", "empty.json"),
            ("entry_not_object", "[1, 2]", "entries.json"),
            ("entry_missing_sql", "[{\"tx\":\"T1\"}]", "nosql.json"),
            ("entry_sql_not_string", "[{\"tx\":\"T1\",\"sql\":1}]", "badsql.json"),
            ("statements_not_array", "{\"statements\": \"nope\"}", "badstatements.json"),
            ("object_missing_statements", "{\"foo\": []}", "unknown.json"),
            ("empty_label_sql", "T1:\n", "emptylabel.txt"),
        ]
        errs = []
        for label, content, fname in cases:
            case_dir = wd / label
            case_dir.mkdir()
            trace_path = write_file(case_dir, fname, content)
            out_path = case_dir / "out.toml"
            proc = run_bin(["init", str(trace_path), "-o", str(out_path)], cwd=case_dir, timeout=20)
            try:
                require(proc.returncode == 2, f"{label}: expected exit 2, got {proc.returncode}", proc)
                require(proc.stderr.strip() != "", f"{label}: expected stderr diagnostic", proc)
                require(not out_path.exists(), f"{label}: error path must not create output file")
            except Failure as exc:
                errs.append(str(exc))
        # missing input file
        proc = run_bin(["init", str(wd / "no-such-trace.txt")], cwd=wd, timeout=20)
        try:
            require(proc.returncode == 2, "missing trace file: expected exit 2", proc)
            require(proc.stderr.strip() != "", "missing trace file: expected stderr diagnostic", proc)
        except Failure as exc:
            errs.append(str(exc))
        if errs:
            raise Failure(f"{len(errs)} init error subcase(s) failed:\n" + "\n".join(f" - {e}" for e in errs))

    sub("JSON array aliases", json_array_aliases)
    sub("JSON object statements", json_object_statements)
    sub("JSON special escaping", json_special_escaping)
    sub("init error cases", error_cases)
    if failures:
        raise Failure(f"{len(failures)} init JSON/error subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def source_security_and_dependency_audit():
    failures = []

    def sub(label, fn):
        try:
            fn()
        except Failure as exc:
            failures.append(f"{label}: {exc}")

    def grep_sources():
        require(SRC.is_dir(), f"missing src directory {SRC}")
        files = sorted(SRC.rglob("*.blood")) + ([PACKAGE_BLOOD] if PACKAGE_BLOOD.exists() else [])
        require(bool(files), "no source files found to audit")
        patterns = [
            (r"std\.(?:net|http|https|tls|ssl|crypto|ffi|jwt|socket|tcp|udp)\b", "forbidden std namespace"),
            (r"https?://", "network URL in source"),
            (r"\b(?:extern|foreign)\b", "FFI declaration keyword"),
        ]
        for path in files:
            text = path.read_text(encoding="utf-8")
            # Strip line and block comments so explanatory comments about non-goals do not trip the audit.
            code = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
            code = re.sub(r"//.*", "", code)
            for pattern, label in patterns:
                m = re.search(pattern, code, re.IGNORECASE)
                require(m is None, f"{path}: {label}: matched {m.group(0) if m else ''!r}")
        pkg_text = PACKAGE_BLOOD.read_text(encoding="utf-8")
        deps = re.findall(r'Dep\s*\{\s*name:\s*"([^"]+)"', pkg_text)
        require(set(deps) == {"toml", "bsqlite"}, f"package.blood dependencies must be exactly toml+bsqlite, found {deps}")
        require("0.0.19" in pkg_text, "package.blood must pin Blood toolchain 0.0.19")
        require('version: "0.1.0"' in pkg_text or '"0.1.0"' in pkg_text, "package.blood must declare version 0.1.0")
        # package.lock should match pinned toolchain deps (no extra packages).
        lock = REPO_ROOT / "package.lock"
        if lock.exists():
            lock_text = lock.read_text(encoding="utf-8")
            lock_deps = re.findall(r"name:\s*\"([^\"]+)\"", lock_text)
            require(set(lock_deps) == {"toml", "bsqlite"}, f"package.lock must lock only toml+bsqlite, found {lock_deps}")
            require("v0.0.19" in lock_text, "package.lock must pin v0.0.19")

    def no_banned_in_emitted_repro():
        wd = mkwork("security_repro")
        proc = run_bin(["check", str(BOOKING), "--json", "--repro", "r.py"], cwd=wd, timeout=CHECK_TIMEOUT)
        require(proc.returncode == 1, "need booking repro for source audit", proc)
        parse_json_strict(proc.stdout, proc, "security repro check")
        repro_path = wd / "r.py"
        require(repro_path.exists(), "booking check did not write r.py for source audit", proc)
        src = repro_path.read_text(encoding="utf-8")
        inspect_repro_source(src, "booking", "no_double_booking")
        # Check canonical outputs for clarity/honesty as well.
        assert_no_banned_overclaims(proc.stdout, "booking JSON security audit")

    def readme_audit():
        if not README.exists():
            print("    [notice] README.md absent; README honesty/caveat audit skipped (pending docs merge)")
            return
        text = README.read_text(encoding="utf-8")
        assert_no_banned_overclaims(text, "README.md")
        low = text.lower()
        missing = []
        if not re.search(r"bounded|max[_-]?schedules|max[_-]?depth|limit", low):
            missing.append("bounded exploration caveat")
        if not re.search(r"fold|lock[- ]?wait", low):
            missing.append("folded lock-wait policy caveat")
        if not re.search(r"stale|snapshot", low):
            missing.append("stale-snapshot caveat")
        if not re.search(r"stock|verif|python.*sqlite|sqlite3.*python", low):
            missing.append("stock-Python verification caveat")
        if not re.search(r"not a proof|not proof|no proof|does not prove|not exhaustive|not guaranteed|isn't a proof|is not a proof|not a jepsen", low):
            missing.append("explicit 'not a proof/not exhaustive' caveat")
        if not re.search(r"two connection|2 connection|two-connection|two instances|2 instances", low):
            missing.append("two-connection scope caveat")
        require(not missing, f"README.md missing honesty caveat(s): {missing}")

    sub("source/dependency audit", grep_sources)
    sub("emitted repro audit", no_banned_in_emitted_repro)
    sub("README honesty/caveats", readme_audit)
    if failures:
        raise Failure(f"{len(failures)} security/audit subcase(s) failed:\n" + "\n".join(f" - {f}" for f in failures))


@check
def optional_stale_snapshot_example():
    path = EXAMPLES / "stale_snapshot.toml"
    if not path.exists():
        raise SkipCheck("examples/stale_snapshot.toml absent (pending examples merge)")
    wd = mkwork("example_stale_snapshot")
    proc = run_bin(["check", str(path), "--json", "--repro", "out.py"], cwd=wd, timeout=CHECK_TIMEOUT)
    require(proc.returncode == 0, "stale_snapshot example must be clean (stale snapshot is not a finding)", proc)
    obj = parse_json_strict(proc.stdout, proc, "stale_snapshot example")
    require(obj.get("status") == "stale_aborts", f"stale_snapshot status must be stale_aborts, got {obj.get('status')!r}", proc)
    require(obj.get("finding") is None, "stale_snapshot example must not report a finding", proc)
    require(obj["exploration"]["stale_snapshots"] >= 1, "stale_snapshot example should exercise at least one stale snapshot", proc)
    require(not (wd / "out.py").exists(), "clean stale_snapshot example must not write repro")


@check
def realism_examples():
    if not EXAMPLES.is_dir():
        raise SkipCheck("examples directory missing")
    candidates = []
    for p in sorted(EXAMPLES.glob("*.toml")):
        low = p.name.lower()
        if "fixed" in low:
            continue
        if any(k in low for k in ("oversell", "ledger", "job_queue", "job-queue")):
            candidates.append(p)
    if not candidates:
        raise SkipCheck("no realism examples present (oversell/ledger/job_queue) in examples/ yet")
    failures = []
    for scenario in candidates:
        wd = mkwork(f"realism_{scenario.stem}")
        try:
            proc = run_bin(["check", str(scenario), "--json", "--repro", "out.py"], cwd=wd, timeout=CHECK_TIMEOUT)
            require(proc.returncode == 1, f"{scenario.name}: realism bug example must exit 1 (verified finding)", proc)
            obj = parse_json_strict(proc.stdout, proc, f"realism {scenario.name}")
            require(obj.get("status") == "finding", f"{scenario.name}: status must be finding", proc)
            finding = obj.get("finding")
            require(isinstance(finding, dict), f"{scenario.name}: finding object missing", proc)
            inv_id = finding.get("invariant_id")
            require(isinstance(inv_id, str) and inv_id.strip(), f"{scenario.name}: invariant_id missing", proc)
            schedule = finding.get("minimal_schedule")
            require(isinstance(schedule, list) and len(schedule) >= 2, f"{scenario.name}: minimal schedule should have >=2 actions", proc)
            repro = aux_field(obj, "repro")
            require(isinstance(repro, dict) and repro.get("stock_verified") is True, f"{scenario.name}: stock verification missing/false", proc)
            token = aux_field(obj, "replay_token")
            pairs = parse_token(token)
            require(len(pairs) == len(schedule), f"{scenario.name}: token length differs from minimal schedule", proc)
            out = wd / "out.py"
            require(out.exists(), f"{scenario.name}: repro file not written")
            rproc = run_python_repro(out, cwd=mkwork(f"realism_run_{scenario.stem}"), timeout=20)
            require(rproc.returncode == 1, f"{scenario.name}: repro must exit 1 under stock python", rproc)
            match = assert_marker_line(rproc.stdout, inv_id, f"{scenario.name} repro")
            require(match.group(1) == HOST_SQLITE_VERSION, f"{scenario.name}: repro sqlite version mismatch", rproc)
            # Replay token round-trip must also reproduce on stock SQLite.
            rwd = mkwork(f"realism_replay_{scenario.stem}")
            rplay = run_bin(["replay", str(scenario), token, "--json", "--repro", "replay.py"], cwd=rwd, timeout=CHECK_TIMEOUT)
            require(rplay.returncode == 1, f"{scenario.name}: replay of finding token must exit 1", rplay)
            robj = parse_json_strict(rplay.stdout, rplay, f"realism replay {scenario.name}")
            require(robj.get("reproduced") is True, f"{scenario.name}: replay reproduced must be true", rplay)
        except Failure as exc:
            failures.append(f"{scenario.name}: {exc}")
    if failures:
        raise Failure(f"{len(failures)} realism example failure(s):\n" + "\n".join(f" - {f}" for f in failures))


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def main():
    global BASE_TMP, HOST_SQLITE_VERSION
    if not BIN.exists():
        print(f"[HARNESS] binary not found: {BIN}", file=sys.stderr)
        print("[HARNESS] build the merged worktree first, or set BLOODWITNESS_BIN=/path/to/bloodwitness", file=sys.stderr)
        return 2
    if not os.access(str(BIN), os.X_OK):
        print(f"[HARNESS] binary is not executable: {BIN}", file=sys.stderr)
        return 2
    HOST_SQLITE_VERSION = query_stock_sqlite_version()
    print(f"bloodwitness verifier harness")
    print(f"  binary: {BIN}")
    print(f"  python: {HOST_PYTHON} (sqlite3 {HOST_SQLITE_VERSION})")
    print(f"  repo:   {REPO_ROOT}")
    print(f"  note:   independent verification checks from docs/VERIFICATION.md; execution against binary now beginning")
    passed = failed = skipped = 0
    failed_names = []
    with tempfile.TemporaryDirectory(prefix="bw-verify-") as tmp:
        BASE_TMP = Path(tmp)
        for name, fn in CHECKS:
            try:
                fn()
                print(f"[PASS] {name}")
                passed += 1
            except SkipCheck as exc:
                print(f"[SKIP] {name} -- {exc}")
                skipped += 1
            except Failure as exc:
                print(f"[FAIL] {name}")
                for line in str(exc).splitlines():
                    print(f"    {line}")
                failed += 1
                failed_names.append(name)
            except Exception as exc:  # harness bug or unexpected crash
                print(f"[FAIL] {name} -- unexpected {type(exc).__name__}: {exc}")
                traceback.print_exc()
                failed += 1
                failed_names.append(name)
    print("-" * 72)
    print(f"SUMMARY: {passed} passed, {failed} failed, {skipped} skipped ({passed + failed + skipped} checks)")
    if failed_names:
        print("FAILED CHECKS: " + ", ".join(failed_names))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
