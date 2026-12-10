"""Read-only adapter for OpenCode (v2 session_v2/session_message/session_part + v1 fallback)."""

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


def _table_exists(conn: Any, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


class OpenCodeAdapter(BaseAdapter):
    """Read-only adapter for ~/.local/share/opencode/opencode.db."""

    name = "opencode"

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._db_path = Path(db_path) if db_path else Path(os.path.expanduser("~/.local/share/opencode/opencode.db"))

    def health(self) -> dict[str, Any]:
        if not self._db_path.is_file():
            return {
                "source": self.name,
                "available": False,
                "path": str(self._db_path),
                "detail": "opencode.db not found",
            }
        try:
            with open_sqlite_ro(self._db_path) as conn:
                v2_cnt = 0
                v1_cnt = 0
                if _table_exists(conn, "session_v2"):
                    v2_cnt = int(conn.execute("SELECT COUNT(*) FROM session_v2").fetchone()[0])
                if _table_exists(conn, "session"):
                    v1_cnt = int(conn.execute("SELECT COUNT(*) FROM session").fetchone()[0])
            return {
                "source": self.name,
                "available": True,
                "path": str(self._db_path),
                "detail": f"v2={v2_cnt}, v1={v1_cnt} sessions",
            }
        except Exception as exc:
            return {
                "source": self.name,
                "available": False,
                "path": str(self._db_path),
                "detail": str(exc),
            }

    def list_sessions(
        self,
        workspace_normalized: str,
        include_subagents: bool = False,
        limit: int = 20,
    ) -> list[SessionMeta]:
        if not self._db_path.is_file():
            return []

        results: list[SessionMeta] = []
        seen_ids: set[str] = set()

        try:
            with open_sqlite_ro(self._db_path) as conn:
                if _table_exists(conn, "session_v2"):
                    rows = conn.execute(
                        """
                        SELECT s.id, s.directory, s.title, s.parent_id, s.time_updated, s.time_archived,
                               COALESCE((SELECT MAX(m.seq) FROM session_message m WHERE m.session_id = s.id), 0) AS max_seq,
                               COALESCE((SELECT COUNT(*) FROM session_message m WHERE m.session_id = s.id AND m.type IN ('user','assistant')), 0) AS msg_cnt
                        FROM session_v2 s
                        ORDER BY s.time_updated DESC
                        """
                    ).fetchall()
                    for sid, directory, title, parent_id, t_upd, t_arch, max_seq, msg_cnt in rows:
                        if t_arch is not None:
                            continue
                        is_sub = bool(parent_id)
                        if is_sub and not include_subagents:
                            continue
                        if not workspaces_match(str(directory or ""), workspace_normalized):
                            continue
                        if not msg_cnt:
                            continue
                        seen_ids.add(sid)
                        results.append(
                            SessionMeta(
                                source=self.name,
                                session_id=sid,
                                title=(title or "(untitled)").strip(),
                                workspace=workspace_normalized,
                                updated_at=parse_timestamp(t_upd),
                                cursor=int(max_seq or 0),
                                msg_count=int(msg_cnt or 0),
                                is_subagent=is_sub,
                                extra={"schema": "v2"},
                            )
                        )

                if _table_exists(conn, "session"):
                    rows = conn.execute(
                        """
                        SELECT s.id, s.directory, s.title, s.parent_id, s.time_updated, s.time_archived,
                               COALESCE((SELECT COUNT(*) FROM message m WHERE m.session_id = s.id), 0) AS msg_cnt
                        FROM session s
                        ORDER BY s.time_updated DESC
                        """
                    ).fetchall()
                    for sid, directory, title, parent_id, t_upd, t_arch, msg_cnt in rows:
                        if sid in seen_ids or t_arch is not None:
                            continue
                        is_sub = bool(parent_id)
                        if is_sub and not include_subagents:
                            continue
                        if not workspaces_match(str(directory or ""), workspace_normalized):
                            continue
                        if not msg_cnt:
                            continue
                        seen_ids.add(sid)
                        results.append(
                            SessionMeta(
                                source=self.name,
                                session_id=sid,
                                title=(title or "(untitled)").strip(),
                                workspace=workspace_normalized,
                                updated_at=parse_timestamp(t_upd),
                                cursor=int(msg_cnt or 0),
                                msg_count=int(msg_cnt or 0),
                                is_subagent=is_sub,
                                extra={"schema": "v1"},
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
                if _table_exists(conn, "session_message"):
                    msg_rows = conn.execute(
                        """
                        SELECT id, type, seq, time_created, data
                        FROM session_message
                        WHERE session_id = ? AND type IN ('user', 'assistant') AND seq > ?
                        ORDER BY seq ASC
                        """,
                        (session_id, since_cursor),
                    ).fetchall()
                    if msg_rows:
                        part_map: dict[str, list[str]] = {}
                        if _table_exists(conn, "session_part"):
                            p_rows = conn.execute(
                                """
                                SELECT message_id, data
                                FROM session_part
                                WHERE session_id = ? AND type = 'text'
                                ORDER BY message_id, ordinal ASC
                                """,
                                (session_id,),
                            ).fetchall()
                            for mid, pdata in p_rows:
                                try:
                                    pobj = json.loads(pdata)
                                    txt = pobj.get("text") if isinstance(pobj, dict) else ""
                                except Exception:
                                    txt = ""
                                if txt:
                                    part_map.setdefault(mid, []).append(str(txt))

                        for mid, mtype, seq, t_created, raw_data in msg_rows:
                            seq_int = int(seq or 0)
                            if until_cursor is not None and seq_int > until_cursor:
                                continue
                            text = ""
                            try:
                                dobj = json.loads(raw_data) if raw_data else {}
                            except Exception:
                                dobj = {}
                            if mtype == "user":
                                text = str(dobj.get("text") or "")
                                if not text and mid in part_map:
                                    text = "\n".join(part_map[mid])
                            else:
                                if mid in part_map:
                                    text = "\n".join(part_map[mid])
                                elif isinstance(dobj.get("content"), list):
                                    chunks = [
                                        str(c.get("text") or "")
                                        for c in dobj["content"]
                                        if isinstance(c, dict) and c.get("type") == "text"
                                    ]
                                    text = "\n".join(ch for ch in chunks if ch)
                                elif isinstance(dobj.get("text"), str):
                                    text = dobj["text"]
                            text = clean_whitespace(text)
                            if text:
                                turns.append(
                                    Turn(
                                        seq=seq_int,
                                        role="user" if mtype == "user" else "assistant",
                                        text=text,
                                        timestamp=parse_timestamp(t_created),
                                    )
                                )
                        if tail is not None and tail > 0 and len(turns) > tail:
                            return turns[-tail:]
                        return turns

                # Legacy v1 fallback: message + part
                if _table_exists(conn, "message") and _table_exists(conn, "part"):
                    msg_rows = conn.execute(
                        """
                        SELECT id, time_created, data
                        FROM message
                        WHERE session_id = ?
                        ORDER BY time_created ASC
                        """,
                        (session_id,),
                    ).fetchall()
                    p_rows = conn.execute(
                        """
                        SELECT message_id, data
                        FROM part
                        WHERE session_id = ?
                        ORDER BY time_created ASC
                        """,
                        (session_id,),
                    ).fetchall()
                    part_map_v1: dict[str, list[str]] = {}
                    for mid, pdata in p_rows:
                        try:
                            pobj = json.loads(pdata)
                            if isinstance(pobj, dict) and pobj.get("type") == "text" and pobj.get("text"):
                                part_map_v1.setdefault(mid, []).append(str(pobj["text"]))
                        except Exception:
                            continue
                    for idx, (mid, t_created, raw_data) in enumerate(msg_rows, start=1):
                        if idx <= since_cursor:
                            continue
                        if until_cursor is not None and idx > until_cursor:
                            continue
                        try:
                            dobj = json.loads(raw_data) if raw_data else {}
                        except Exception:
                            dobj = {}
                        role = str(dobj.get("role") or "")
                        if role not in ("user", "assistant"):
                            continue
                        text = clean_whitespace("\n".join(part_map_v1.get(mid, [])))
                        if text:
                            turns.append(
                                Turn(
                                    seq=idx,
                                    role=role,
                                    text=text,
                                    timestamp=parse_timestamp(t_created),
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
