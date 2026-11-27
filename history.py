"""
Change history for mcp-coder (a hidden "shadow" git repo).

- Snapshots the whole project BEFORE every change the agent makes.
- The history lives OUTSIDE your project (~/.mcp-coder/history/<id>), so it
  never shows up in your own git, and the agent can't delete it.
- Your real .git is never touched.
- No MCP code in here, so undo.py can reuse it from the terminal.
"""
import hashlib
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

# Things we never snapshot (big, generated, or secret).
EXCLUDES = [
    ".git/", "node_modules/", "venv/", ".venv/", "env/", "__pycache__/", "*.pyc",
    ".mypy_cache/", ".pytest_cache/", ".ruff_cache/", "dist/", ".next/",
    ".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "*.keystore",
    "id_rsa", "id_ed25519", "credentials.json", "token.json", "secrets.json",
    ".ssh/", ".aws/", ".gnupg/", "pickle"
]

MAX_DIFF_CHARS = 20_000


class HistoryError(Exception):
    pass


def git_available() -> bool:
    return shutil.which("git") is not None


class History:
    def __init__(self, root):
        self.root = Path(root).resolve()
        base = Path(os.getenv("MCP_CODER_HOME",
                    Path.home() / ".mcp-coder")) / "history"
        key = hashlib.sha1(os.path.normcase(
            str(self.root)).encode()).hexdigest()[:12]
        self.git_dir = base / key

    # ---------- low level ----------
    def _git(self, *args, check=True):
        cmd = [
            "git", "--git-dir", str(self.git_dir), "--work-tree", str(self.root),
            "-c", "user.name=mcp-coder", "-c", "user.email=mcp-coder@local",
            "-c", "core.autocrlf=false", "-c", "core.safecrlf=false",
            "-c", "core.quotepath=false", "-c", "commit.gpgsign=false",
            *args,
        ]
        try:
            r = subprocess.run(
                cmd, cwd=self.root, capture_output=True, text=True,
                encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            raise HistoryError("git is not installed or not on PATH.")
        if check and r.returncode != 0:
            raise HistoryError(
                (r.stderr or r.stdout or "git failed").strip()[:500])
        return r

    def _ensure(self):
        if (self.git_dir / "HEAD").exists():
            return
        self.git_dir.mkdir(parents=True, exist_ok=True)
        self._git("init", "--quiet")
        info = self.git_dir / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").write_text("\n".join(EXCLUDES) + "\n", encoding="utf-8")

    def _has_head(self) -> bool:
        return self._git("rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0

    def _current_tree(self) -> str:
        self._git("add", "-A")
        return self._git("write-tree").stdout.strip()

    # ---------- public API ----------
    def snapshot(self, label: str, kind: str = "agent"):
        """Save the current project state. Returns the short id, or None if nothing changed."""
        self._ensure()
        tree = self._current_tree()
        if self._has_head():
            head_tree = self._git("rev-parse", "HEAD^{tree}").stdout.strip()
            if tree == head_tree:
                return None  # nothing changed since the last snapshot
            self._git("commit", "-q", "-m", f"[{kind}] {label}")
        else:
            self._git("commit", "-q", "--allow-empty",
                      "-m", f"[{kind}] {label}")
        return self._git("rev-parse", "--short", "HEAD").stdout.strip()

    def entries(self, limit=None, all_refs=False):
        """Newest first: list of dicts {id, full, tree, time, kind, label}.
        all_refs=True also includes snapshots that were undone (so an undo can be reversed)."""
        if not (self.git_dir / "HEAD").exists() or not self._has_head():
            return []
        args = ["log", "--format=%H%x09%h%x09%T%x09%ct%x09%s"]
        if all_refs:
            args.append("--all")
        if limit:
            args += ["-n", str(limit)]
        out = self._git(*args).stdout.splitlines()
        result = []
        for line in out:
            parts = line.split("\t", 4)
            if len(parts) < 5:
                continue
            full, short, tree, ct, subject = parts
            kind, label = "other", subject
            if subject.startswith("[") and "] " in subject:
                kind, label = subject[1:subject.index(
                    "]")], subject[subject.index("] ") + 2:]
            result.append({
                "id": short, "full": full, "tree": tree, "kind": kind, "label": label,
                "time": datetime.fromtimestamp(int(ct)).strftime("%Y-%m-%d %H:%M:%S"),
            })
        return result

    def _default_target(self):
        """The newest agent checkpoint whose state differs from the project right now."""
        entries = self.entries()
        if not entries:
            return None
        cur = self._current_tree()
        for e in entries:
            if e["kind"] == "agent" and e["tree"] != cur:
                return e
        return None

    def _resolve(self, ref):
        if not ref:
            return self._default_target()
        for e in self.entries(all_refs=True):
            if e["full"].startswith(ref) or e["id"] == ref:
                return e
        raise HistoryError(
            f"No checkpoint with id '{ref}'. Use the list to see valid ids.")

    def diff(self, ref=None) -> str:
        """What changed between a checkpoint and the project now (default: what undo would revert)."""
        target = self._resolve(ref)
        if target is None:
            return "Nothing to compare: no earlier checkpoint differs from the current files."
        self._git("add", "-A")
        out = self._git("diff", "--cached", "--no-color",
                        "--stat", "--patch", target["full"]).stdout
        header = f"Changes since checkpoint {target['id']} ({target['time']}, {target['label']}):\n"
        if not out.strip():
            return header + "(no differences)"
        if len(out) > MAX_DIFF_CHARS:
            out = out[:MAX_DIFF_CHARS] + "\n... (diff truncated)"
        return header + out

    def restore(self, ref=None):
        """Put the project back to a checkpoint. Reversible: the current state is saved first."""
        target = self._resolve(ref)
        if target is None:
            raise HistoryError(
                "Nothing to undo: no earlier checkpoint differs from the current files.")
        saved = self.snapshot(f"before undo to {target['id']}", kind="undo")
        # keep the current state reachable, so this undo can itself be reversed
        old_head = self._git("rev-parse", "HEAD").stdout.strip()
        self._git("update-ref", f"refs/undo/{old_head[:12]}", old_head)
        self._git("reset", "-q", "--hard", target["full"])
        self._git("clean", "-q", "-fd")
        return target, saved
