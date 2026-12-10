"""Read-only adapter for T3 Code (~/.t3/userdata/statev2.sqlite)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from adapters import BaseAdapter
from db_utils import (
    clean_whitespace,
    open_sqlite_ro,
    parse_timestamp,
    truncate_text,
    workspaces_match,
)
from models import SearchHit, SessionMeta, Turn


class T3Adapter(BaseAdapter):
    """Read-only adapter for T3 Code unified orchestration threads."""

    name = "t3"

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._db_path = (
            Path(db_path) if db_path else Path(os.path.expanduser("~/.t3/userdata/statev2.sqlite"))
        )

    def health(self) -> dict[str, Any]:
        if not self._db_path.is_file():
            return {
                "source": self.name,
                "available": False,
                "path": str(self._db_path),
                "detail": "statev2.sqlite not found",
            }
        try:
            with open_sqlite_ro(self._db_path) as conn:
                cnt = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM orchestration_v2_projection_threads WHERE deleted_at IS NULL"
                    ).fetchone()[0]
                )
            return {
                "source": self.name,
                "available": True,
                "path": str(self._db_path),
                "detail": f"{cnt} active threads",
            }
        except Exception as exc:
            return {
                "source": self.name,
                "available": False,
                "path": str(self._db_path),
                "detail": str(exc),
            }

    def find_thread_by_provider_session(self, provider_session_id: str) -> Optional[str]:
        """Map a native provider session ID (e.g. OpenCode or AGY ID) to its parent T3 thread_id."""
        if not provider_session_id or not self._db_path.is_file():
            return None
        try:
            with open_sqlite_ro(self._db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT thread_id, provider_thread_id
                    FROM orchestration_v2_projection_provider_threads
                    WHERE provider_thread_id LIKE ?
                    LIMIT 1
                    """,
                    (f"%{provider_session_id}%",),
                ).fetchall()
                if rows:
                    return str(rows[0][0])
                rows2 = conn.execute(
                    """
                    SELECT thread_id
                    FROM orchestration_v2_projection_messages
                    WHERE payload_json LIKE ?
                    LIMIT 1
                    """,
                    (f"%{provider_session_id}%",),
                ).fetchall()
                if rows2:
                    return str(rows2[0][0])
        except Exception:
            return None
        return None

    def find_sibling_provider_ids(self, thread_id: str) -> set[str]:
        """Return all native provider session IDs attached to a given T3 thread_id."""
        out: set[str] = set()
        if not thread_id or not self._db_path.is_file():
            return out
        try:
            with open_sqlite_ro(self._db_path) as conn:
                rows = conn.execute(
                    "SELECT provider_thread_id FROM orchestration_v2_projection_provider_threads WHERE thread_id = ?",
                    (thread_id,),
                ).fetchall()
                for (ptid,) in rows:
                    if ptid:
                        out.add(str(ptid))
        except Exception:
            return out
        return out

    def list_sessions(
        self,
        workspace_normalized: str,
        include_subagents: bool = False,
        limit: int = 20,
    ) -> list[SessionMeta]:
        if not self._db_path.is_file():
            return []

        results: list[SessionMeta] = []
        try:
            with open_sqlite_ro(self._db_path) as conn:
                proj_rows = conn.execute(
                    "SELECT project_id, workspace_root FROM projection_projects WHERE deleted_at IS NULL"
                ).fetchall()
                matched_pids = [
                    pid
                    for pid, ws in proj_rows
                    if workspaces_match(str(ws or ""), workspace_normalized)
                ]
                if not matched_pids:
                    return []

                placeholders = ",".join("?" for _ in matched_pids)
                rows = conn.execute(
                    f"""
                    SELECT t.thread_id, t.title, t.default_provider, t.updated_at,
                           COALESCE((SELECT MAX(m.rowid) FROM orchestration_v2_projection_messages m WHERE m.thread_id = t.thread_id), 0) AS max_rowid,
                           COALESCE((SELECT COUNT(*) FROM orchestration_v2_projection_messages m WHERE m.thread_id = t.thread_id), 0) AS msg_cnt
                    FROM orchestration_v2_projection_threads t
                    WHERE t.project_id IN ({placeholders})
                      AND t.deleted_at IS NULL
                      AND t.archived_at IS NULL
                    ORDER BY t.updated_at DESC
                    LIMIT ?
                    """,
                    (*matched_pids, limit),
                ).fetchall()
                pt_map: dict[str, list[str]] = {}
                try:
                    for tid_row, ptid in conn.execute(
                        "SELECT thread_id, provider_thread_id FROM orchestration_v2_projection_provider_threads"
                    ).fetchall():
                        if tid_row and ptid:
                            pt_map.setdefault(str(tid_row), []).append(str(ptid))
                except Exception:
                    pt_map = {}
                for tid, title, default_provider, updated_at, max_rowid, msg_cnt in rows:
                    if not msg_cnt:
                        continue
                    is_sub = str(tid).startswith("thread:delegated-task:")
                    if is_sub and not include_subagents:
                        continue
                    clean_title = " ".join(str(title or "(untitled)").split())[:80]
                    results.append(
                        SessionMeta(
                            source=self.name,
                            session_id=tid,
                            title=clean_title,
                            workspace=workspace_normalized,
                            updated_at=parse_timestamp(updated_at),
                            cursor=int(max_rowid or 0),
                            msg_count=int(msg_cnt or 0),
                            is_subagent=is_sub,
                            extra={
                                "provider": default_provider or "",
                                "provider_threads": pt_map.get(str(tid), []),
                            },
                        )
                    )
        except Exception:
            return []

        results.sort(key=lambda s: s.updated_at, reverse=True)
        return results[:limit]

    def read_turns(
        self,
        session_id: str,
        since_cursor: int = 0,
        until_cursor: Optional[int] = None,
        tail: Optional[int] = None,
    ) -> list[Turn]:
        if not self._db_path.is_file():
            return []

        turns: list[Turn] = []
        try:
            with open_sqlite_ro(self._db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT rowid, role, created_at, payload_json, search_text
                    FROM orchestration_v2_projection_messages
                    WHERE thread_id = ? AND rowid > ?
                    ORDER BY rowid ASC
                    """,
                    (session_id, since_cursor),
                ).fetchall()
            for rowid, role, created_at, payload_json, search_text in rows:
                seq = int(rowid)
                if until_cursor is not None and seq > until_cursor:
                    continue
                if role not in ("user", "assistant"):
                    continue
                text = ""
                if payload_json:
                    try:
                        obj = json.loads(payload_json)
                        text = str(obj.get("text") or "")
                    except Exception:
                        text = ""
                if not text and search_text:
                    text = str(search_text)
                text = clean_whitespace(text)
                if text:
                    turns.append(
                        Turn(
                            seq=seq,
                            role=role,
                            text=text,
                            timestamp=parse_timestamp(created_at),
                        )
                    )
        except Exception:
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
