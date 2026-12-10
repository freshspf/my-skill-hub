"""Read-only adapter for OpenAI Codex (~/.codex/state_5.sqlite & thread_history_1.sqlite)."""

from __future__ import annotations

import glob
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


def _latest_matching_db(codex_dir: Path, pattern: str) -> Optional[Path]:
    matches = sorted(glob.glob(str(codex_dir / pattern)))
    if not matches:
        return None
    # Prefer highest schema version number (e.g. state_5.sqlite over state_4.sqlite)
    return Path(matches[-1])


def _extract_codex_item_turn(seq: int, created_ms: Any, item_json: str) -> Optional[Turn]:
    try:
        obj = json.loads(item_json)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    itype = obj.get("type")
    if itype == "userMessage":
        parts: list[str] = []
        for c in obj.get("content") or []:
            if isinstance(c, dict) and c.get("type") in ("text", "input_text") and c.get("text"):
                parts.append(str(c["text"]))
            elif isinstance(c, str):
                parts.append(c)
        text = clean_whitespace("\n".join(parts))
        if text:
            return Turn(seq=seq, role="user", text=text, timestamp=parse_timestamp(created_ms))
    elif itype == "agentMessage":
        text = clean_whitespace(str(obj.get("text") or ""))
        if text:
            return Turn(seq=seq, role="assistant", text=text, timestamp=parse_timestamp(created_ms))
    return None


class CodexAdapter(BaseAdapter):
    """Read-only adapter for Codex local state & thread history databases."""

    name = "codex"

    def __init__(self, codex_dir: Optional[Path] = None) -> None:
        self._dir = Path(codex_dir) if codex_dir else Path(os.path.expanduser("~/.codex"))

    def _state_db(self) -> Optional[Path]:
        return _latest_matching_db(self._dir, "state_*.sqlite")

    def _history_db(self) -> Optional[Path]:
        return _latest_matching_db(self._dir, "thread_history_*.sqlite")

    def health(self) -> dict[str, Any]:
        sdb = self._state_db()
        hdb = self._history_db()
        if not sdb:
            return {
                "source": self.name,
                "available": False,
                "path": str(self._dir),
                "detail": "state_*.sqlite not found",
            }
        try:
            with open_sqlite_ro(sdb) as conn:
                cnt = int(conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0])
            h_detail = hdb.name if hdb else "no thread_history DB"
            return {
                "source": self.name,
                "available": True,
                "path": f"{sdb} ({h_detail})",
                "detail": f"{cnt} threads indexed",
            }
        except Exception as exc:
            return {
                "source": self.name,
                "available": False,
                "path": str(sdb),
                "detail": str(exc),
            }

    def list_sessions(
        self,
        workspace_normalized: str,
        include_subagents: bool = False,
        limit: int = 20,
    ) -> list[SessionMeta]:
        sdb = self._state_db()
        if not sdb:
            return []

        child_ids: set[str] = set()
        rows: list[Any] = []
        try:
            with open_sqlite_ro(sdb) as conn:
                try:
                    child_ids = {
                        r[0]
                        for r in conn.execute("SELECT child_thread_id FROM thread_spawn_edges").fetchall()
                    }
                except Exception:
                    child_ids = set()
                rows = conn.execute(
                    """
                    SELECT id, rollout_path, cwd, title, updated_at
                    FROM threads
                    ORDER BY updated_at DESC
                    """
                ).fetchall()
        except Exception:
            return []

        max_ordinals: dict[str, tuple[int, int]] = {}
        hdb = self._history_db()
        if hdb:
            try:
                with open_sqlite_ro(hdb) as hconn:
                    for tid, max_ord, cnt in hconn.execute(
                        """
                        SELECT thread_id, MAX(rollout_ordinal), COUNT(*)
                        FROM thread_items
                        GROUP BY thread_id
                        """
                    ).fetchall():
                        max_ordinals[tid] = (int(max_ord or 0), int(cnt or 0))
            except Exception:
                pass

        results: list[SessionMeta] = []
        for tid, rollout_path, cwd, title, updated_at in rows:
            is_sub = tid in child_ids
            if is_sub and not include_subagents:
                continue
            if not workspaces_match(str(cwd or ""), workspace_normalized):
                continue
            cursor, msg_cnt = max_ordinals.get(tid, (0, 0))
            results.append(
                SessionMeta(
                    source=self.name,
                    session_id=tid,
                    title=(title or "(untitled)").strip(),
                    workspace=workspace_normalized,
                    updated_at=parse_timestamp(updated_at),
                    cursor=cursor,
                    msg_count=msg_cnt,
                    is_subagent=is_sub,
                    extra={"rollout_path": rollout_path or ""},
                )
            )
            if len(results) >= limit:
                break
        return results

    def read_turns(
        self,
        session_id: str,
        since_cursor: int = 0,
        until_cursor: Optional[int] = None,
        tail: Optional[int] = None,
    ) -> list[Turn]:
        turns: list[Turn] = []
        hdb = self._history_db()
        if hdb:
            try:
                with open_sqlite_ro(hdb) as conn:
                    rows = conn.execute(
                        """
                        SELECT rollout_ordinal, created_at_ms, item_json
                        FROM thread_items
                        WHERE thread_id = ? AND rollout_ordinal > ?
                        ORDER BY rollout_ordinal ASC
                        """,
                        (session_id, since_cursor),
                    ).fetchall()
                for ordinal, created_ms, item_json in rows:
                    seq = int(ordinal or 0)
                    if until_cursor is not None and seq > until_cursor:
                        continue
                    turn = _extract_codex_item_turn(seq, created_ms, item_json)
                    if turn:
                        turns.append(turn)
            except Exception:
                turns = []

        # Fallback: uncompressed rollout .jsonl if thread_history had no rows
        if not turns:
            sdb = self._state_db()
            rollout_path = ""
            if sdb:
                try:
                    with open_sqlite_ro(sdb) as conn:
                        row = conn.execute(
                            "SELECT rollout_path FROM threads WHERE id = ?", (session_id,)
                        ).fetchone()
                        if row and row[0]:
                            rollout_path = str(row[0])
                except Exception:
                    pass
            if rollout_path and rollout_path.endswith(".jsonl") and os.path.isfile(rollout_path):
                try:
                    with open(rollout_path, "r", encoding="utf-8", errors="replace") as fh:
                        for idx, line in enumerate(fh, start=1):
                            if idx <= since_cursor:
                                continue
                            if until_cursor is not None and idx > until_cursor:
                                continue
                            try:
                                obj = json.loads(line)
                            except Exception:
                                continue
                            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
                            role = payload.get("role")
                            if role not in ("user", "assistant"):
                                continue
                            content = payload.get("content")
                            text = ""
                            if isinstance(content, str):
                                text = content
                            elif isinstance(content, list):
                                text = "\n".join(
                                    str(c.get("text") or "")
                                    for c in content
                                    if isinstance(c, dict) and c.get("type") in ("text", "input_text", "output_text")
                                )
                            text = clean_whitespace(text)
                            if text:
                                turns.append(
                                    Turn(
                                        seq=idx,
                                        role=role,
                                        text=text,
                                        timestamp=parse_timestamp(obj.get("timestamp")),
                                    )
                                )
                except OSError:
                    pass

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
