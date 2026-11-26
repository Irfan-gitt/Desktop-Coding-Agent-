"""
Coding-agent MCP server (v1).
Claude Desktop = the brain + the loop. This server = the hands.

Tools:
  Look:     repo_map, list_files, search_code, read_file
  Change:   write_file, edit_file, edit_many, replace_lines
  Run:      run_command
  Safety:   checkpoint, list_checkpoints, undo

Everything is locked inside ONE project folder (the ROOT).

Run:  python server.py C:\\MCP-Test
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
import platform
from mcp.server.fastmcp import FastMCP

# ---------------------------------------------------------------- config
ROOT = Path(sys.argv[1] if len(sys.argv) >
            1 else os.getenv("MCP_ROOT", ".")).resolve()
if not ROOT.is_dir():
    sys.exit(
        f"ERROR: project folder does not exist: {ROOT}\nCreate it first or fix the path in your config.")

# checkpoints live here (hidden from Claude's tools)
AGENT_DIR = ROOT / ".agent"
CHECKPOINT_DIR = AGENT_DIR / "checkpoints"
MAX_CHECKPOINTS = 20
MAX_SNAPSHOT_FILE_BYTES = 5_000_000  # files bigger than this are not snapshotted

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".agent",
             "dist", "build", ".pytest_cache", ".mypy_cache"}
MAX_READ_CHARS = 100_000
MAX_OUTPUT_CHARS = 8_000             # run_command output cap
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 300

BLOCKED_NAMES = {".env", "id_rsa", "id_ed25519", "credentials", "credentials.json",
                 "token.json", "secrets.json", ".npmrc", ".pypirc"}
BLOCKED_SUFFIXES = {".pem", ".key", ".pfx", ".p12", ".keystore"}
BLOCKED_DIRS = {".ssh", ".aws", ".gnupg"}

INSTRUCTIONS = f"""\
ENVIRONMENT: {platform.system()} ({'cmd.exe shell: chain commands with && (not ;), use "type" not "cat", "dir" not "ls"' if os.name == 'nt' else 'bash-like shell'}). Python is run as `python`.
You are a coding agent working inside ONE project folder. Follow this loop:
1. ORIENT: call repo_map first on a new task. Use search_code to find things. Never guess file contents.
2. READ before you edit: read_file (use start/end line ranges for big files).
3. PLAN briefly: say what you will change and why, in 2-4 lines.
4. CHECKPOINT: call checkpoint("before <task>") before any multi-file or risky change.
5. EDIT in small steps: prefer edit_many / edit_file / replace_lines. Never rewrite a whole file for a small change.
6. RUN: after every meaningful change, run the code or tests with run_command and read the output.
7. FIX: if there is an error, read the traceback, find the cause, fix it, run again. Repeat until it passes.
8. If you break things badly, use undo. Do not keep piling fixes on a broken state.
9. FINISH with a short summary: what changed, what you ran, what the result was.
Rules: never touch secret files (.env, keys). Never try to bypass the command blocklist. If a command is blocked, tell the user what you needed and why.
Keep tool outputs small. Ask the user only when something is truly ambiguous.
"""

mcp = FastMCP("mcp-coder", instructions=INSTRUCTIONS)


@mcp.prompt()
def code_agent() -> str:
    """Start a coding-agent session with the built-in workflow."""
    return INSTRUCTIONS


# ---------------------------------------------------------------- safety helpers
def is_blocked(p: Path) -> bool:
    name = p.name.lower()
    if name in BLOCKED_NAMES or name.startswith(".env.") or p.suffix.lower() in BLOCKED_SUFFIXES:
        return True
    return any(part.lower() in BLOCKED_DIRS for part in p.parts)


def safe_path(rel: str) -> Path:
    """Turn a relative path into a real path, and refuse anything outside ROOT."""
    p = (ROOT / rel).resolve()
    if p != ROOT and ROOT not in p.parents:
        raise ValueError(f"Path '{rel}' is outside the project folder.")
    if AGENT_DIR == p or AGENT_DIR in p.parents:
        raise ValueError("The .agent folder is managed by the server.")
    if is_blocked(p):
        raise ValueError(
            f"Access to '{rel}' is blocked (secret/sensitive file).")
    return p


def rel(p: Path) -> str:
    return str(p.relative_to(ROOT)).replace("\\", "/")


def iter_project_files(base: Path = None):
    """Yield every normal project file (skips junk dirs, secrets, .agent)."""
    base = base or ROOT
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames
                             if d not in SKIP_DIRS and d.lower() not in BLOCKED_DIRS)
        for f in sorted(filenames):
            fp = Path(dirpath) / f
            if not is_blocked(fp):
                yield fp


# ---------------------------------------------------------------- checkpoints
def _make_checkpoint(label: str) -> str:
    safe_label = re.sub(r"[^a-zA-Z0-9_-]+", "-",
                        label).strip("-")[:40] or "snapshot"
    cp_id = f"{time.strftime('%Y%m%d-%H%M%S')}_{safe_label}"
    dest = CHECKPOINT_DIR / cp_id
    n = 0
    for fp in iter_project_files():
        try:
            if fp.stat().st_size > MAX_SNAPSHOT_FILE_BYTES:
                continue
        except OSError:
            continue
        target = dest / fp.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(fp, target)
        n += 1
    dest.mkdir(parents=True, exist_ok=True)
    (dest / ".meta.json").write_text(json.dumps(
        {"label": label, "files": n}), encoding="utf-8")
    # keep only the newest MAX_CHECKPOINTS
    all_cps = sorted(d for d in CHECKPOINT_DIR.iterdir() if d.is_dir())
    for old in all_cps[:-MAX_CHECKPOINTS]:
        shutil.rmtree(old, ignore_errors=True)
    return cp_id


@mcp.tool()
def checkpoint(label: str = "manual") -> str:
    """Save a snapshot of the whole project so you can undo later. Call before risky changes."""
    cp_id = _make_checkpoint(label)
    return f"Checkpoint saved: {cp_id}"


@mcp.tool()
def list_checkpoints() -> str:
    """List saved checkpoints, newest first."""
    if not CHECKPOINT_DIR.is_dir():
        return "(no checkpoints yet)"
    out = []
    for d in sorted((d for d in CHECKPOINT_DIR.iterdir() if d.is_dir()), reverse=True):
        meta = {}
        try:
            meta = json.loads((d / ".meta.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        out.append(f"{d.name}  ({meta.get('files', '?')} files)")
    return "\n".join(out) or "(no checkpoints yet)"


@mcp.tool()
def undo(checkpoint_id: str = "") -> str:
    """
    Restore the project to a checkpoint (default: the newest one).
    Files created after the checkpoint are removed. A 'before-undo' checkpoint is saved first,
    so even an undo can be undone.
    """
    if not CHECKPOINT_DIR.is_dir():
        return "Error: no checkpoints exist."
    cps = sorted(d for d in CHECKPOINT_DIR.iterdir() if d.is_dir())
    if not cps:
        return "Error: no checkpoints exist."
    if checkpoint_id:
        src = CHECKPOINT_DIR / checkpoint_id
        if not src.is_dir() or src.parent != CHECKPOINT_DIR:
            return f"Error: checkpoint '{checkpoint_id}' not found. Use list_checkpoints."
    else:
        src = cps[-1]

    _make_checkpoint("before-undo")

    snap_files = set()
    for fp in src.rglob("*"):
        if fp.is_file() and fp.name != ".meta.json":
            snap_files.add(fp.relative_to(src))

    removed = 0
    for fp in list(iter_project_files()):
        if fp.relative_to(ROOT) not in snap_files:
            try:
                fp.unlink()
                removed += 1
            except OSError:
                pass
    restored = 0
    for r in snap_files:
        target = ROOT / r
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / r, target)
        restored += 1
    return f"Restored {restored} files from {src.name}; removed {removed} newer files."


# ---------------------------------------------------------------- look around
@mcp.tool()
def list_files(path: str = ".") -> str:
    """List files inside the project (recursive, skips junk folders)."""
    base = safe_path(path)
    if not base.is_dir():
        return f"Error: '{path}' is not a folder."
    lines = []
    for fp in iter_project_files(base):
        lines.append(rel(fp))
        if len(lines) > 500:
            lines.append("... (too many files, list a subfolder instead)")
            break
    return "\n".join(lines) if lines else "(empty)"


_JS_PATTERN = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\*?\s+(\w+)|class\s+(\w+)|"
    r"(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>)"
)


def _py_symbols(text: str):
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ["  (syntax error, could not parse)"]
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(f"  def {node.name}()  L{node.lineno}")
        elif isinstance(node, ast.ClassDef):
            out.append(f"  class {node.name}  L{node.lineno}")
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append(f"    .{sub.name}()  L{sub.lineno}")
    return out


def _js_symbols(text: str):
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        m = _JS_PATTERN.match(line)
        if m:
            out.append(f"  {next(g for g in m.groups() if g)}  L{i}")
    return out


@mcp.tool()
def repo_map(path: str = ".") -> str:
    """One-call overview: every file, plus the functions/classes inside Python and JS/TS files."""
    base = safe_path(path)
    if not base.is_dir():
        return f"Error: '{path}' is not a folder."
    out, total = [], 0
    for fp in iter_project_files(base):
        out.append(rel(fp))
        ext = fp.suffix.lower()
        if ext in {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs"}:
            try:
                if fp.stat().st_size < 300_000:
                    text = fp.read_text(encoding="utf-8", errors="replace")
                    out.extend(
                        (_py_symbols if ext == ".py" else _js_symbols)(text)[:60])
            except OSError:
                pass
        total += 1
        if len("\n".join(out)) > 30_000 or total > 400:
            out.append("... (map truncated, call repo_map on a subfolder)")
            break
    return "\n".join(out) if out else "(empty)"


@mcp.tool()
def search_code(query: str, path: str = ".", regex: bool = False,
                file_glob: str = "", case_sensitive: bool = False) -> str:
    """
    Search text across project files. Returns 'file:line: text'.
    query: plain text (or a regex if regex=True). file_glob example: '*.py'.
    """
    base = safe_path(path)
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        pattern = re.compile(query if regex else re.escape(query), flags)
    except re.error as e:
        return f"Error: bad regex: {e}"
    hits = []
    for fp in iter_project_files(base):
        if file_glob and not fp.match(file_glob):
            continue
        try:
            if fp.stat().st_size > 1_000_000:
                continue
            with open(fp, "r", encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if pattern.search(line):
                        hits.append(f"{rel(fp)}:{i}: {line.strip()[:200]}")
                        if len(hits) >= 100:
                            hits.append(
                                "... (100+ matches, narrow your search)")
                            return "\n".join(hits)
        except (UnicodeDecodeError, OSError):
            continue  # binary or unreadable
    return "\n".join(hits) if hits else "No matches."


@mcp.tool()
def read_file(path: str, start: int = 1, end: int = 0) -> str:
    """Read a text file with line numbers. Use start/end (1-based, inclusive) for big files."""
    p = safe_path(path)
    if not p.is_file():
        return f"Error: '{path}' is not a file."
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    s = max(start, 1)
    e = total if end <= 0 else min(end, total)
    chunk = lines[s - 1:e]
    numbered = "\n".join(f"{i}: {line}" for i, line in enumerate(chunk, s))
    if len(numbered) > MAX_READ_CHARS:
        numbered = numbered[:MAX_READ_CHARS] + \
            "\n... (truncated, use start/end to read more)"
    return f"[{path}: lines {s}-{e} of {total}]\n{numbered}"


# ---------------------------------------------------------------- change files
@mcp.tool()
def write_file(path: str, content: str) -> str:
    """Create a NEW file. Refuses to overwrite an existing file (use edit_file / edit_many)."""
    p = safe_path(path)
    if p.exists():
        return f"Error: '{path}' already exists. Use edit_file to change it."
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    return f"Created {path} ({len(content)} chars)."


def _apply_edits(text: str, edits: list):
    """Apply edits in order on text. Returns (new_text, error_or_None). All-or-nothing."""
    for n, e in enumerate(edits, 1):
        old, new = e.get("old_text"), e.get("new_text")
        if old is None or new is None:
            return text, f"Edit {n}: each edit needs 'old_text' and 'new_text'."
        if old == "":
            return text, f"Edit {n}: old_text is empty."
        c = text.count(old)
        if c == 0:
            return text, f"Edit {n}: old_text not found. Read the file again and copy exactly."
        if c > 1:
            return text, f"Edit {n}: old_text appears {c} times. Add surrounding lines to make it unique."
        text = text.replace(old, new, 1)
    return text, None


@mcp.tool()
def edit_file(path: str, old_text: str, new_text: str) -> str:
    """Replace old_text with new_text. old_text must match EXACTLY and appear exactly once."""
    return edit_many(path, [{"old_text": old_text, "new_text": new_text}])


@mcp.tool()
def edit_many(path: str, edits: list[dict]) -> str:
    """
    Apply several edits to ONE file in a single call.
    edits = [{"old_text": "...", "new_text": "..."}, ...]  (applied in order).
    All-or-nothing: if any edit fails, the file is not changed.
    """
    p = safe_path(path)
    if not p.is_file():
        return f"Error: '{path}' is not a file."
    text = p.read_text(encoding="utf-8")
    new_text, err = _apply_edits(text, edits)
    if err:
        return f"Error (nothing changed): {err}"
    p.write_text(new_text, encoding="utf-8", newline="\n")
    return f"Edited {path} ({len(edits)} edit(s))."


@mcp.tool()
def replace_lines(path: str, start: int, end: int, new_text: str) -> str:
    """
    Replace lines start..end (1-based, inclusive) with new_text.
    Use end = start - 1 to INSERT before line 'start'. Empty new_text deletes the lines.
    Get line numbers from read_file.
    """
    p = safe_path(path)
    if not p.is_file():
        return f"Error: '{path}' is not a file."
    lines = p.read_text(encoding="utf-8").splitlines()
    if start < 1 or end < start - 1 or start > len(lines) + 1 or end > len(lines):
        return f"Error: bad range {start}-{end}; file has {len(lines)} lines."
    new_lines = new_text.splitlines() if new_text else []
    lines[start - 1:end] = new_lines
    p.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return f"Replaced lines {start}-{end} in {path} with {len(new_lines)} line(s)."


# ---------------------------------------------------------------- run commands
BLOCKED_COMMAND_PATTERNS = [
    r"\brm\s+(-\w*\s+)*-\w*[rf]",            # rm -rf, rm -r, rm -f
    r"\bdel\b.*\s/[sqf]\b",                  # del /s /q /f
    r"\b(rmdir|rd)\b.*\s/s\b",               # rmdir /s
    r"remove-item.*-recurse",                # PowerShell recursive delete
    r"\bformat\b",
    r"\b(mkfs|diskpart|shutdown|reboot|sudo|chmod|chown|takeown|icacls)\b",
    r"\b(curl|wget|scp|ssh|ftp|telnet|nc|ncat)\b",       # network tools
    r"invoke-(webrequest|restmethod)|\biwr\b|\birm\b|bitsadmin|certutil",
    r"git\s+(push|clean|remote)",
    r"\bgit\s+reset\s+--hard",
    r"\breg\s+(add|delete)\b|\bregedit\b|\bsetx\b",
    # walking out of the project folder
    r"(^|[\s;&|])(\.\.[/\\])|\.\.[/\\]",
    # absolute paths (C:\..., /etc/...)
    r"[a-zA-Z]:[/\\]|\s[/\\]\w",
    r"\bpowershell\b.*-enc",                 # encoded commands
]
_BLOCKED_RE = [re.compile(p, re.IGNORECASE) for p in BLOCKED_COMMAND_PATTERNS]


def check_command(cmd: str):
    """Return a reason string if the command is not allowed, else None."""
    for rx in _BLOCKED_RE:
        if rx.search(cmd):
            return f"matches blocked pattern: {rx.pattern}"
    for token in re.split(r"""[\s"'<>|&;=,()]+""", cmd):
        if token and is_blocked(Path(token)):
            return f"touches a blocked secret file: {token}"
    return None


def _clean_env():
    """Environment for child processes, with obvious secrets removed."""
    bad = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL")
    return {k: v for k, v in os.environ.items() if not any(b in k.upper() for b in bad)}


def _kill_tree(proc: subprocess.Popen):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        proc.kill()


@mcp.tool()
def run_command(command: str, timeout_seconds: int = DEFAULT_TIMEOUT) -> str:
    """
    Run a shell command inside the project folder and return its output + exit code.
    Use it to run the program, run tests, check syntax, run linters (python main.py, pytest, npm test).
    Has a timeout and an output limit. Dangerous commands (recursive delete, network downloads,
    git push, absolute paths, '..' paths, secret files) are blocked.
    A checkpoint is saved automatically before every command.
    """
    reason = check_command(command)
    if reason:
        return f"BLOCKED: {reason}\nTell the user what you were trying to do; do not try to work around it."

    timeout = max(1, min(int(timeout_seconds), MAX_TIMEOUT))
    try:
        cp = _make_checkpoint("auto-before-run")
    except Exception as e:  # never run without the safety net
        return f"Error: could not save safety checkpoint, command not run: {e}"

    start = time.time()
    kwargs = {}
    if os.name != "nt":
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        command, shell=True, cwd=ROOT, env=_clean_env(),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", **kwargs,
    )
    timed_out = False
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        out, _ = proc.communicate()
    secs = time.time() - start

    out = out or ""
    if len(out) > MAX_OUTPUT_CHARS:  # errors are usually at the END, so keep head + tail
        head, tail = out[:2000], out[-(MAX_OUTPUT_CHARS - 2000):]
        out = f"{head}\n... [{len(out) - MAX_OUTPUT_CHARS} chars cut] ...\n{tail}"

    status = f"TIMED OUT after {timeout}s (killed)" if timed_out else f"exit code {proc.returncode}"
    return f"$ {command}\n[{status}, {secs:.1f}s, safety checkpoint: {cp}]\n{out.strip() or '(no output)'}"


if __name__ == "__main__":
    mcp.run()  # stdio, which is what Claude Desktop uses
