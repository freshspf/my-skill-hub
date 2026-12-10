"""Read-only adapter for Claude Code (~/.claude/projects/<encoded-cwd>/*.jsonl)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from adapters import BaseAdapter
from db_utils import (
    clean_whitespace,
    parse_timestamp,
    truncate_text,
    workspaces_match,
)
from models import SearchHit, SessionMeta, Turn


def _encode_claude_dir(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def _extract_claude_message_text(msg: Any) -> str:
    if not isinstance(msg, dict):
        return ""
    content = msg.get("content")
    if isinstance(content, str):
        return clean_whitespace(content)
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                txt = block.get("text")
                if txt:
                    parts.append(str(txt))
        return clean_whitespace("\n".join(parts))
    return ""


class ClaudeAdapter(BaseAdapter):
    """Read-only adapter for Claude Code per-project JSONL transcripts."""

    name = "claude"

    def __init__(self, projects_dir: Optional[Path] = None) -> None:
        self._projects_dir = (
            Path(projects_dir) if projects_dir else Path(os.path.expanduser("~/.claude/projects"))
        )

    def health(self) -> dict[str, Any]:
        if not self._projects_dir.is_dir():
            return {
                "source": self.name,
                "available": False,
                "path": str(self._projects_dir),
                "detail": "~/.claude/projects not found",
            }
        proj_cnt = sum(1 for p in self._projects_dir.iterdir() if p.is_dir())
        return {
            "source": self.name,
            "available": True,
            "path": str(self._projects_dir),
            "detail": f"{proj_cnt} project dirs",
        }

    def _matching_project_dirs(self, workspace_normalized: str) -> list[Path]:
        if not self._projects_dir.is_dir():
            return []
        exact_name = _encode_claude_dir(workspace_normalized)
        matched: list[Path] = []
        exact_path = self._projects_dir / exact_name
        if exact_path.is_dir():
            matched.append(exact_path)

        # Also check subdirectories matching by embedded `cwd` (handles non-ASCII/special-char paths)
        basename_slug = _encode_claude_dir(Path(workspace_normalized).name)
        for p in self._projects_dir.iterdir():
            if not p.is_dir() or p in matched:
                continue
            if basename_slug and basename_slug not in p.name:
                continue
            # Peek first jsonl file with a cwd field
            jsonls = sorted(p.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
            for jf in jsonls[:2]:
                cwd_found = self._peek_cwd(jf)
                if cwd_found and workspaces_match(cwd_found, workspace_normalized):
                    matched.append(p)
                    break
        return matched

    @staticmethod
    def _peek_cwd(jsonl_path: Path) -> str:
        try:
            with jsonl_path.open("r", encoding="utf-8", errors="replace") as fh:
                for _ in range(40):
                    line = fh.readline()
                    if not line:
                        break
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    cwd = obj.get("cwd")
                    if cwd:
                        return str(cwd)
        except OSError:
            pass
        return ""

    def _find_session_file(self, session_id: str) -> Optional[Path]:
        if not self._projects_dir.is_dir():
            return None
        for p in self._projects_dir.iterdir():
            if not p.is_dir():
                continue
            cand = p / f"{session_id}.jsonl"
            if cand.is_file():
                return cand
        return None

    def list_sessions(
        self,
        workspace_normalized: str,
        include_subagents: bool = False,
        limit: int = 20,
    ) -> list[SessionMeta]:
        dirs = self._matching_project_dirs(workspace_normalized)
        if not dirs:
            return []

        files: list[Path] = []
        for d in dirs:
            files.extend(d.glob("*.jsonl"))
        files.sort(key=lambda f: f.stat().st_mtime, reverse=True)

        results: list[SessionMeta] = []
        for jf in files[: max(limit * 2, 30)]:
            sid = jf.stem
            title = ""
            first_user = ""
            line_cnt = 0
            msg_cnt = 0
            last_ts = jf.stat().st_mtime
            try:
                with jf.open("r", encoding="utf-8", errors="replace") as fh:
                    for line_no, line in enumerate(fh, start=1):
                        line_cnt = line_no
                        if not line.strip():
                            continue
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        if obj.get("isSidechain") and not include_subagents:
                            continue
                        ltype = obj.get("type")
                        if ltype == "custom-title" and obj.get("customTitle"):
                            title = str(obj["customTitle"]).strip()
                        elif ltype in ("user", "assistant"):
                            txt = _extract_claude_message_text(obj.get("message"))
                            if txt:
                                msg_cnt += 1
                                if ltype == "user" and not first_user:
                                    first_user = truncate_text(txt, 60)
                                ts = parse_timestamp(obj.get("timestamp"))
                                if ts > 0:
                                    last_ts = max(last_ts, ts)
            except OSError:
                continue

            if msg_cnt == 0:
                continue
            results.append(
                SessionMeta(
                    source=self.name,
                    session_id=sid,
                    title=title or first_user or "(untitled)",
                    workspace=workspace_normalized,
                    updated_at=last_ts,
                    cursor=line_cnt,
                    msg_count=msg_cnt,
                    is_subagent=False,
                    extra={"path": str(jf)},
                )
            )
            if len(results) >= limit:
                break

        results.sort(key=lambda s: s.updated_at, reverse=True)
        return results[:limit]

    def read_turns(
        self,
        session_id: str,
        since_cursor: int = 0,
        until_cursor: Optional[int] = None,
        tail: Optional[int] = None,
    ) -> list[Turn]:
        jf = self._find_session_file(session_id)
        if not jf:
            return []

        turns: list[Turn] = []
        try:
            with jf.open("r", encoding="utf-8", errors="replace") as fh:
                for line_no, line in enumerate(fh, start=1):
                    if line_no <= since_cursor:
                        continue
                    if until_cursor is not None and line_no > until_cursor:
                        continue
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if obj.get("isSidechain"):
                        continue
                    ltype = obj.get("type")
                    if ltype not in ("user", "assistant"):
                        continue
                    txt = _extract_claude_message_text(obj.get("message"))
                    if not txt:
                        continue
                    turns.append(
                        Turn(
                            seq=line_no,
                            role=ltype,
                            text=txt,
                            timestamp=parse_timestamp(obj.get("timestamp")),
                        )
                    )
        except OSError:
            return []

        if tail is not None and tail > 0 and len(turns) > tail:
            return turns[-tail:]
        return turns

    def search(
        self,
        workspace_normalized: str,
        query: str,
        limit: int = 10,
    ) -> list[SearchHit]:
        if not query.strip():
            return []
        sessions = self.list_sessions(workspace_normalized, include_subagents=False, limit=30)
        q_low = query.lower()
        hits: list[SearchHit] = []
        for meta in sessions:
            for t in reversed(self.read_turns(meta.session_id)):
                if q_low in t.text.lower():
                    idx = t.text.lower().find(q_low)
                    start = max(0, idx - 80)
                    end = min(len(t.text), idx + len(query) + 140)
                    hits.append(
                        SearchHit(
                            source=self.name,
                            session_id=meta.session_id,
                            title=meta.title,
                            seq=t.seq,
                            role=t.role,
                            snippet=truncate_text(t.text[start:end], 260),
                            timestamp=t.timestamp or meta.updated_at,
                        )
                    )
                    if len(hits) >= limit:
                        return hits
        return hits
