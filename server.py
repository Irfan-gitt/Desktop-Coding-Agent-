"""
mcp-coder: turn Claude Desktop into a coding agent.

Tools: repo_map, search_code, list_files, read_file, write_file, edit_file, edit_many,
       replace_lines, run_command, list_changes, show_diff, undo

Safety:
  * everything is locked inside ONE project folder (the ROOT)
  * secret files (.env, keys...) are invisible to the agent
  * a snapshot is saved BEFORE every change, and you can undo it
  * run_command only runs allowed programs (no shell), with a timeout

Run:  python server.py D:\\path\\to\\your\\project
"""
import ast
import difflib
import fnmatch
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from history import History, HistoryError, git_available

# ---------------------------------------------------------------- setup
ROOT = Path(sys.argv[1] if len(sys.argv) >
            1 else os.getenv("MCP_ROOT", ".")).resolve()

if not ROOT.is_dir():
    sys.exit(
        f"ERROR: project folder does not exist: {ROOT}\nCreate it first or fix the path in your config.")
if not git_available():
    sys.exit(
        "ERROR: git was not found on PATH. Install Git (it is used for undo history).")

HIST = History(ROOT)

INSTRUCTIONS = """\
You are working on the user's LOCAL project through these tools.
How to work:
1. Start with repo_map to understand the project. Use search_code to find things instead of opening many files.
2. read_file before you edit. Make small, exact edits with edit_file / edit_many / replace_lines (never rewrite a whole file for a small change).
3. After changing code, RUN it (run_command: tests, the script, a linter) and read the output. If it fails, fix it and run again.
4. Every change is snapshotted automatically. If you break something, use show_diff and undo.
5. Never try to read secrets (.env, keys). They are blocked on purpose.
6. Tell the user briefly what you changed and what you ran.
"""

mcp = FastMCP("mcp-coder", instructions=INSTRUCTIONS)

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "env",
             ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", ".next"}
MAX_READ_CHARS = 100_000
MAX_OUTPUT_CHARS = 20_000

# ---- secret files the agent must never read, list, or change ----
BLOCKED_NAMES = {".env", "id_rsa", "id_ed25519", "credentials", "credentials.json",
                 "token.json", "secrets.json", ".npmrc", ".pypirc"}
BLOCKED_SUFFIXES = {".pem", ".key", ".pfx", ".p12", ".keystore"}
BLOCKED_DIRS = {".ssh", ".aws", ".gnupg", ".git"}


def is_blocked(p: Path) -> bool:
    name = p.name.lower()
    if name in BLOCKED_NAMES or name.startswith(".env.") or p.suffix.lower() in BLOCKED_SUFFIXES:
        return True
    try:
        parts = p.relative_to(ROOT).parts  # only look inside the project
    except ValueError:
        parts = p.parts
    return any(part.lower() in BLOCKED_DIRS for part in parts)


def safe_path(rel: str) -> Path:
    """Relative path -> real path. Refuses anything outside ROOT or secret."""
    p = (ROOT / rel).resolve()
    if p != ROOT and ROOT not in p.parents:
        raise ValueError(f"Path '{rel}' is outside the project folder.")
    if is_blocked(p):
        raise ValueError(
            f"Access to '{rel}' is blocked (secret/sensitive file).")
    return p


def rel(p: Path) -> str:
    return str(p.relative_to(ROOT)).replace("\\", "/") or "."


def checkpoint(label: str):
    """Save a snapshot BEFORE changing anything. If it fails, we change nothing."""
    try:
        HIST.snapshot(label)
    except HistoryError as e:
        raise ValueError(
            f"Could not save a snapshot, so nothing was changed. ({e})")


def walk_files(base: Path):
    """Yield all non-skipped, non-blocked files under base, sorted."""
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(
            d for d in dirnames if d not in SKIP_DIRS and d.lower() not in BLOCKED_DIRS)
        for f in sorted(filenames):
            fp = Path(dirpath) / f
            if not is_blocked(fp):
                yield fp


def is_binary(fp: Path) -> bool:
    try:
        with open(fp, "rb") as fh:
            return b"\0" in fh.read(2048)
    except OSError:
        return True


# ---------------------------------------------------------------- reading tools
@mcp.tool()
def list_files(path: str = ".") -> str:
    """List all files in the project (recursive, skips junk and secret files)."""
    base = safe_path(path)
    if not base.is_dir():
        return f"Error: '{path}' is not a folder."
    lines = []
    for fp in walk_files(base):
        lines.append(rel(fp))
        if len(lines) > 500:
            lines.append(
                "... (too many files, list a subfolder or use repo_map)")
            break
    return "\n".join(lines) if lines else "(empty)"


@mcp.tool()
def read_file(path: str, start_line: int = 1, end_line: int = 0) -> str:
    """Read a text file with line numbers. Use start_line/end_line to read just a part of a big file."""
    p = safe_path(path)
    if not p.is_file():
        return f"Error: '{path}' is not a file."
    if is_binary(p):
        return "Error: binary file, cannot show as text."
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    start = max(start_line, 1)
    end = end_line if end_line and end_line >= start else total
    out, size = [], 0
    for i in range(start, min(end, total) + 1):
        row = f"{i}: {lines[i - 1]}"
        size += len(row) + 1
        if size > MAX_READ_CHARS:
            out.append(
                f"... (truncated; file has {total} lines, continue from line {i})")
            break
        out.append(row)
    return "\n".join(out) if out else f"(file has {total} lines)"


_JS_SYMBOL = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(?:function\*?\s+(\w+)|class\s+(\w+)|(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>)"
)


def file_symbols(fp: Path):
    """Top-level functions/classes with line numbers (Python via ast, JS/TS via regex)."""
    try:
        if fp.stat().st_size > 1_000_000 or is_binary(fp):
            return []
        text = fp.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    if fp.suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return ["(syntax error, cannot parse)"]
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append(f"def {node.name}() :{node.lineno}")
            elif isinstance(node, ast.ClassDef):
                methods = [n.name for n in node.body if isinstance(
                    n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                out.append(f"class {node.name} :{node.lineno}" +
                           (f"  [{', '.join(methods[:12])}]" if methods else ""))
    elif fp.suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs"}:
        for i, line in enumerate(text.splitlines(), 1):
            m = _JS_SYMBOL.match(line)
            if m:
                out.append(f"{m.group(1) or m.group(2) or m.group(3)} :{i}")
    return out[:40]


@mcp.tool()
def repo_map(path: str = ".", max_depth: int = 4) -> str:
    """
    Overview of the project in ONE call: folder tree plus the functions/classes in each
    source file (with line numbers). Call this first on any task.
    """
    base = safe_path(path)
    if not base.is_dir():
        return f"Error: '{path}' is not a folder."
    lines, size = [], 0
    for dirpath, dirnames, filenames in os.walk(base):
        depth = len(Path(dirpath).relative_to(base).parts)
        dirnames[:] = sorted(
            d for d in dirnames if d not in SKIP_DIRS and d.lower() not in BLOCKED_DIRS)
        if depth >= max_depth:
            dirnames[:] = []
        indent = "  " * depth
        if depth > 0:
            lines.append(f"{indent[:-2]}{Path(dirpath).name}/")
        for f in sorted(filenames):
            fp = Path(dirpath) / f
            if is_blocked(fp):
                continue
            lines.append(f"{indent}{f}")
            for sym in file_symbols(fp):
                lines.append(f"{indent}  - {sym}")
        size = sum(len(x) + 1 for x in lines)
        if size > MAX_OUTPUT_CHARS:
            lines.append("... (map truncated; call repo_map on a subfolder)")
            break
    return "\n".join(lines) if lines else "(empty project)"


@mcp.tool()
def search_code(query: str, path: str = ".", is_regex: bool = False,
                case_sensitive: bool = False, file_glob: str = "", max_results: int = 40) -> str:
    """
    Search text across the project. Returns 'file:line: text'.
    file_glob is optional, e.g. '*.py'. Prefer this over opening many files.
    """
    base = safe_path(path)
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        pattern = re.compile(query if is_regex else re.escape(query), flags)
    except re.error as e:
        return f"Error: bad regex: {e}"
    results = []
    for fp in walk_files(base if base.is_dir() else base.parent):
        if file_glob and not fnmatch.fnmatch(fp.name, file_glob):
            continue
        if is_binary(fp):
            continue
        try:
            with open(fp, encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh, 1):
                    if pattern.search(line):
                        results.append(f"{rel(fp)}:{i}: {line.strip()[:200]}")
                        if len(results) >= max_results:
                            return "\n".join(results) + f"\n... (stopped at {max_results} results)"
        except OSError:
            continue
    return "\n".join(results) if results else "No matches."


# ---------------------------------------------------------------- editing tools
@mcp.tool()
def write_file(path: str, content: str) -> str:
    """Create a NEW file. Refuses to overwrite an existing file (use edit_file for that)."""
    p = safe_path(path)
    if p.exists():
        return f"Error: '{path}' already exists. Use edit_file to change it."
    checkpoint(f"write_file {rel(p)}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    return f"Created {rel(p)} ({len(content.splitlines())} lines)."


def read_exact(p: Path):
    """Read a UTF-8 text file. Returns (text using \\n, file_uses_crlf)."""
    raw = p.read_bytes().decode("utf-8")
    crlf = raw.count("\r\n")
    lf_only = raw.count("\n") - crlf
    return raw.replace("\r\n", "\n"), crlf > lf_only


def write_exact(p: Path, text: str, crlf: bool):
    """Write text back using the file's ORIGINAL line endings (no surprise CRLF -> LF)."""
    if crlf:
        text = text.replace("\n", "\r\n")
    p.write_bytes(text.encode("utf-8"))


def _small_diff(path: str, before: str, after: str) -> str:
    d = "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                       f"a/{path}", f"b/{path}", lineterm="", n=1))
    return d[:3000] + ("\n... (diff cut)" if len(d) > 3000 else "")


def _edit(path: str, edits: list) -> str:
    p = safe_path(path)
    if not p.is_file():
        return f"Error: '{path}' is not a file."
    try:
        text, crlf = read_exact(p)
    except UnicodeDecodeError:
        return f"Error: '{path}' is not valid UTF-8 text."
    new = text
    for n, e in enumerate(edits, 1):
        if not isinstance(e, dict) or "old_text" not in e or "new_text" not in e:
            return f"Error (nothing changed): edit {n} needs 'old_text' and 'new_text'."
        old = str(e["old_text"]).replace("\r\n", "\n")
        rep = str(e["new_text"]).replace("\r\n", "\n")
        if not old:
            return f"Error (nothing changed): edit {n} has empty old_text."
        c = new.count(old)
        if c == 0:
            return f"Error (nothing changed): edit {n}: old_text not found. Read the file again and copy it exactly."
        if c > 1:
            return f"Error (nothing changed): edit {n}: old_text appears {c} times. Add surrounding lines to make it unique."
        new = new.replace(old, rep, 1)
    checkpoint(f"edit {rel(p)}")
    write_exact(p, new, crlf)
    return f"Edited {rel(p)} ({len(edits)} edit(s)).\n{_small_diff(rel(p), text, new)}"


@mcp.tool()
def edit_file(path: str, old_text: str, new_text: str) -> str:
    """
    Change a file by replacing old_text with new_text.
    old_text must match EXACTLY and appear exactly once, otherwise nothing changes.
    Returns a small diff of what changed.
    """
    return _edit(path, [{"old_text": old_text, "new_text": new_text}])


@mcp.tool()
def edit_many(path: str, edits: list[dict]) -> str:
    """
    Apply several edits to ONE file in a single call (fewer permission prompts).
    edits = [{"old_text": "...", "new_text": "..."}, ...], applied in order.
    All-or-nothing: if any edit fails, the file is not changed.
    """
    return _edit(path, edits)


@mcp.tool()
def replace_lines(path: str, start: int, end: int, new_text: str) -> str:
    """
    Replace lines start..end (1-based, inclusive) with new_text. Get line numbers from read_file.
    Use end = start - 1 to INSERT before line 'start'. Empty new_text deletes those lines.
    """
    p = safe_path(path)
    if not p.is_file():
        return f"Error: '{path}' is not a file."
    try:
        text, crlf = read_exact(p)
    except UnicodeDecodeError:
        return f"Error: '{path}' is not valid UTF-8 text."
    lines = text.split("\n")
    had_final_nl = text.endswith("\n")
    if had_final_nl:
        lines.pop()
    n = len(lines)
    if start < 1 or end < start - 1 or start > n + 1 or end > n:
        return f"Error: bad range {start}-{end}; the file has {n} lines."
    repl = new_text.replace("\r\n", "\n").split("\n") if new_text else []
    lines[start - 1:end] = repl
    new = "\n".join(lines) + ("\n" if had_final_nl or not text else "")
    checkpoint(f"replace_lines {rel(p)} {start}-{end}")
    write_exact(p, new, crlf)
    return f"Replaced lines {start}-{end} of {rel(p)} with {len(repl)} line(s).\n{_small_diff(rel(p), text, new)}"


# ---------------------------------------------------------------- running code
ALLOWED_PROGRAMS = {
    "python", "python3", "py", "pip", "pip3", "pytest", "ruff", "black", "mypy", "flake8",
    "node", "npm", "npx", "pnpm", "yarn", "tsc", "uv",
}


def _project_env():
    """Environment for commands: use the project's own virtualenv if it has one."""
    bad = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL")
    env = {k: v for k, v in os.environ.items() if not any(b in k.upper()
                                                          for b in bad)}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    sub = "Scripts" if os.name == "nt" else "bin"
    for venv in (".venv", "venv"):
        d = ROOT / venv / sub
        if d.is_dir():
            env["PATH"] = str(d) + os.pathsep + env.get("PATH", "")
            env["VIRTUAL_ENV"] = str(ROOT / venv)
            break
    return env


@mcp.tool()
def run_command(program: str, args: list[str] | None = None, timeout: int = 60, cwd: str = ".") -> str:
    """
    Run a program inside the project and return its output (stdout+stderr) and exit code.
    Use it to run the code, tests, or a linter after you edit.
    Examples: program='python', args=['main.py']  |  program='pytest', args=['-q']
              program='npm', args=['test']
    There is NO shell: pass the program name and its arguments separately.
    Allowed programs: python, python3, py, pip, pip3, pytest, ruff, black, mypy, flake8,
    node, npm, npx, pnpm, yarn, tsc, uv.
    """
    args = [str(a) for a in (args or [])]
    name = program.lower().removesuffix(".exe")
    if name not in ALLOWED_PROGRAMS:
        return f"Blocked: '{program}' is not allowed. Allowed: {', '.join(sorted(ALLOWED_PROGRAMS))}."
    workdir = safe_path(cwd)
    if not workdir.is_dir():
        return f"Error: cwd '{cwd}' is not a folder."
    timeout = max(1, min(int(timeout), 300))

    env = _project_env()
    exe = shutil.which(name, path=env["PATH"])
    if not exe:
        return f"Error: '{name}' was not found on this computer's PATH."

    checkpoint(f"run_command {name} {' '.join(args)[:60]}")

    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # no popup console window
    else:
        kwargs["start_new_session"] = True    # so we can kill the whole group
    try:
        proc = subprocess.Popen(
            [exe, *args], cwd=workdir, env=env, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL,  # IMPORTANT: never let the child touch our MCP input
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs,
        )
    except OSError as e:
        return f"Error: could not start '{name}': {e}"
    timed_out = False
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        out, _ = proc.communicate()
    out = out or ""
    status = f"TIMED OUT after {timeout}s (killed)" if timed_out else f"exit code {proc.returncode}"
    if len(out) > MAX_OUTPUT_CHARS:  # errors are usually at the END: keep the start and the tail
        cut = len(out) - MAX_OUTPUT_CHARS
        out = out[:2000] + f"\n... [{cut} chars cut] ...\n" + \
            out[-(MAX_OUTPUT_CHARS - 2000):]
    return f"{status}\n{out}".rstrip()


def _kill_tree(proc):
    """Kill the process AND everything it started (npm -> node, etc.)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID",
                           str(proc.pid)], capture_output=True, timeout=10)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        proc.kill()


# ---------------------------------------------------------------- history tools
@mcp.tool()
def list_changes(limit: int = 15) -> str:
    """List recent snapshots (newest first). Each one was saved right BEFORE the action shown."""
    try:
        entries = HIST.entries(limit, all_refs=True)
    except HistoryError as e:
        return f"Error: {e}"
    if not entries:
        return "No history yet (nothing has been changed)."
    return "\n".join(f"{e['id']}  {e['time']}  [{e['kind']}] {e['label']}" for e in entries)


@mcp.tool()
def show_diff(checkpoint_id: str = "") -> str:
    """
    Show what changed. With no id: what the next undo would revert (the latest change).
    With an id from list_changes: everything changed since that snapshot.
    """
    try:
        return HIST.diff(checkpoint_id or None)
    except HistoryError as e:
        return f"Error: {e}"


@mcp.tool()
def undo(checkpoint_id: str = "") -> str:
    """
    Undo the latest change (put files back to the snapshot taken before it).
    Calling it again steps further back. Pass an id from list_changes to go to a specific snapshot.
    The current state is saved first, so an undo can itself be reversed.
    """
    try:
        target, saved = HIST.restore(checkpoint_id or None)
    except HistoryError as e:
        return f"Error: {e}"
    extra = f" Your state before the undo was saved as {saved}." if saved else ""
    return f"Restored the project to snapshot {target['id']} (taken before: {target['label']}).{extra}"


if __name__ == "__main__":
    mcp.run()  # stdio, which is what Claude Desktop uses
