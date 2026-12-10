"""Read-only SQLite, workspace normalization, timestamp, and redaction utilities."""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import urllib.parse
from pathlib import Path
from typing import Iterator, Optional

_GIT_ROOT_CACHE: dict[str, str] = {}

# Patterns for conservative secret redaction in extracted snippets.
_REDACT_PATTERNS = [
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{12,})\b"), "sk-***REDACTED***"),
    (re.compile(r"\b(ghp_[A-Za-z0-9]{20,})\b"), "ghp_***REDACTED***"),
    (re.compile(r"\b(gho_[A-Za-z0-9]{20,})\b"), "gho_***REDACTED***"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._-]{16,}"), r"\1***REDACTED***"),
    (
        re.compile(r'(?i)(api[_-]?key|token|secret|password)(\s*[:=]\s*["\']?)([^\s"\',;}{]{8,})'),
        r"\1\2***REDACTED***",
    ),
]


def redact_text(text: str) -> str:
    """Mask obvious credential-like tokens before injecting into another agent context."""
    if not text:
        return ""
    out = text
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def clean_whitespace(text: str) -> str:
    """Collapse excessive blank lines while keeping readable structure."""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def truncate_text(text: str, max_chars: int = 360) -> str:
    """Trim and truncate text cleanly."""
    cleaned = clean_whitespace(redact_text(text))
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 1].rstrip() + "…"


def strip_file_uri(raw: str) -> str:
    """Convert file:///path/to/dir to /path/to/dir."""
    if not raw:
        return ""
    s = raw.strip()
    if s.startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        s = urllib.parse.unquote(parsed.path)
    return s


def resolve_git_root(path: str) -> str:
    """Resolve a path to its realpath, and if inside a git repo, to the repo toplevel."""
    raw = strip_file_uri(path)
    if not raw:
        return ""
    try:
        expanded = os.path.expanduser(raw)
        real = os.path.realpath(expanded)
    except OSError:
        real = raw

    if real in _GIT_ROOT_CACHE:
        return _GIT_ROOT_CACHE[real]

    probe = real if os.path.isdir(real) else os.path.dirname(real)
    result = real
    if probe and os.path.isdir(probe):
        try:
            proc = subprocess.run(
                ["git", "-C", probe, "rev-parse", "--show-toplevel"],
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                result = os.path.realpath(proc.stdout.strip())
        except Exception:
            pass

    _GIT_ROOT_CACHE[real] = result
    return result


def normalize_workspace(path: str) -> str:
    """Normalize a workspace path for cross-harness matching."""
    return resolve_git_root(path).rstrip("/")


def workspaces_match(candidate: str, target_normalized: str) -> bool:
    """Return True if candidate path matches target_normalized (exact or same git root)."""
    if not candidate or not target_normalized:
        return False
    cand_norm = normalize_workspace(candidate)
    if not cand_norm:
        return False
    if cand_norm == target_normalized:
        return True
    # Also handle non-git subdirectory match if target is parent of candidate when candidate doesn't exist anymore
    cand_raw = strip_file_uri(candidate).rstrip("/")
    return cand_raw == target_normalized


def project_key(workspace_normalized: str) -> str:
    """Stable, filesystem-safe key for a normalized workspace."""
    base = Path(workspace_normalized).name or "root"
    safe_base = re.sub(r"[^A-Za-z0-9._-]+", "_", base)[:40]
    digest = hashlib.sha256(workspace_normalized.encode("utf-8")).hexdigest()[:12]
    return f"{safe_base}-{digest}"


def parse_timestamp(val: object) -> float:
    """Parse epoch seconds, epoch milliseconds, or ISO-8601 string into UTC epoch seconds."""
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        num = float(val)
        if num > 1e12:
            return num / 1000.0
        return num
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return 0.0
        try:
            num = float(s)
            return num / 1000.0 if num > 1e12 else num
        except ValueError:
            pass
        # Handle ISO formats with Z or +00:00 or space separator
        iso = s.replace("Z", "+00:00")
        try:
            dt = datetime.datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.timestamp()
        except ValueError:
            return 0.0
    return 0.0


def format_local_time(ts: float) -> str:
    """Format UTC epoch seconds into compact local time string."""
    if not ts or ts <= 0:
        return "unknown"
    try:
        dt = datetime.datetime.fromtimestamp(ts).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "unknown"


def get_git_head(workspace: str) -> str:
    """Return short HEAD SHA + subject for a workspace, or empty string if not a git repo."""
    if not workspace or not os.path.isdir(workspace):
        return ""
    try:
        proc = subprocess.run(
            ["git", "-C", workspace, "log", "-1", "--pretty=format:%h %s"],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:
        pass
    return ""


@contextlib.contextmanager
def open_sqlite_ro(db_path: str | Path, timeout: float = 1.5) -> Iterator[sqlite3.Connection]:
    """Safely open a SQLite DB strictly read-only, handling active & closed WAL states.

    Strategy:
    1. Try `file:<path>?mode=ro` (works whenever DB is readable and either non-WAL or has live -shm).
    2. If opening fails (common for closed WAL DBs without -shm):
       - If no non-empty `-wal` sibling exists, open with `mode=ro&immutable=1`.
       - If a non-empty `-wal` exists, copy db (+wal/+shm) to a temp dir and open with `PRAGMA query_only=ON`,
         guaranteeing fresh WAL visibility with zero writes to the original DB.
    """
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(str(path))

    uri_ro = f"file:{urllib.parse.quote(str(path))}?mode=ro"
    try:
        conn = sqlite3.connect(uri_ro, uri=True, timeout=timeout)
        conn.execute("PRAGMA query_only = ON")
        try:
            # Verify schema readability immediately (WAL errors often appear on first query)
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            yield conn
            return
        finally:
            conn.close()
    except sqlite3.OperationalError:
        pass

    wal_path = Path(f"{path}-wal")
    shm_path = Path(f"{path}-shm")
    has_nonempty_wal = wal_path.is_file() and wal_path.stat().st_size > 0

    if not has_nonempty_wal:
        uri_imm = f"file:{urllib.parse.quote(str(path))}?mode=ro&immutable=1"
        conn = sqlite3.connect(uri_imm, uri=True, timeout=timeout)
        try:
            yield conn
            return
        finally:
            conn.close()

    with tempfile.TemporaryDirectory(prefix="session-bridge-ro-") as tmpdir:
        tmp_db = Path(tmpdir) / path.name
        shutil.copy2(path, tmp_db)
        if wal_path.is_file():
            shutil.copy2(wal_path, Path(f"{tmp_db}-wal"))
        if shm_path.is_file():
            shutil.copy2(shm_path, Path(f"{tmp_db}-shm"))
        conn = sqlite3.connect(str(tmp_db), timeout=timeout)
        conn.execute("PRAGMA query_only = ON")
        try:
            yield conn
        finally:
            conn.close()
