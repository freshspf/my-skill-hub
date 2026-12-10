"""Read-only adapter for Antigravity Desktop and T3 Antigravity ACP."""

from __future__ import annotations

import glob
import json
import os
import re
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

_USER_REQ_INNER_RE = re.compile(r"<user_request>(.*?)</user_request>", re.DOTALL | re.IGNORECASE)
_USER_REQ_OUTER_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL)
_T3_INST_RE = re.compile(r"<t3_code_instructions>.*?</t3_code_instructions>", re.DOTALL)
_ADD_META_RE = re.compile(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", re.DOTALL)
_CTX_HANDOFF_PREFIX = "Context handoff (full_thread_summary):"


def _extract_agy_user_text(raw: str) -> str:
    """Strip Antigravity / T3 XML wrappers from USER_INPUT content."""
    if not raw:
        return ""
    s = _ADD_META_RE.sub("", raw)
    m = _USER_REQ_OUTER_RE.search(s)
    if m:
        s = m.group(1)
    s = _T3_INST_RE.sub("", s)
    m2 = _USER_REQ_INNER_RE.search(s)
    if m2:
        s = m2.group(1)
    s = s.strip()
    if s.startswith(_CTX_HANDOFF_PREFIX):
        # Extract the trailing "User message:" section if this was a handoff wrapper
        marker = "\nUser message:\n"
        idx = s.rfind(marker)
        if idx != -1:
            s = s[idx + len(marker) :].strip()
    return clean_whitespace(s)


def _discover_t3_acp_roots() -> list[Path]:
    pattern = os.path.expanduser("~/.t3/userdata/providers/antigravity/*/antigravity-acp")
    return [Path(p) for p in sorted(glob.glob(pattern)) if Path(p).is_dir()]


class AntigravityAdapter(BaseAdapter):
    """Read-only adapter for Antigravity (Desktop or T3 ACP)."""

    def __init__(
        self,
        name: str = "antigravity",
        root_dirs: Optional[list[Path]] = None,
    ) -> None:
        self.name = name
        if root_dirs is not None:
            self._roots = [Path(r) for r in root_dirs]
        elif name == "antigravity-t3":
            self._roots = _discover_t3_acp_roots()
        else:
            self._roots = [Path(os.path.expanduser("~/.gemini/antigravity"))]

    def _db_pairs(self) -> list[tuple[Path, Path]]:
        pairs: list[tuple[Path, Path]] = []
        for root in self._roots:
            db = root / "conversation_summaries.db"
            if db.is_file():
                pairs.append((root, db))
        return pairs

    def health(self) -> dict[str, Any]:
        pairs = self._db_pairs()
        if not pairs:
            return {
                "source": self.name,
                "available": False,
                "path": str(self._roots[0]) if self._roots else "",
                "detail": "conversation_summaries.db not found",
            }
        total = 0
        errs: list[str] = []
        for _, db in pairs:
            try:
                with open_sqlite_ro(db) as conn:
                    row = conn.execute("SELECT COUNT(*) FROM conversation_summaries").fetchone()
                    total += int(row[0]) if row else 0
            except Exception as exc:
                errs.append(f"{db}: {exc}")
        return {
            "source": self.name,
            "available": len(errs) == 0,
            "path": ", ".join(str(db) for _, db in pairs),
            "detail": "; ".join(errs) if errs else f"{total} sessions indexed",
        }

    def list_sessions(
        self,
        workspace_normalized: str,
        include_subagents: bool = False,
        limit: int = 20,
    ) -> list[SessionMeta]:
        results: list[SessionMeta] = []
        for root, db in self._db_pairs():
            try:
                with open_sqlite_ro(db) as conn:
                    rows = conn.execute(
                        """
                        SELECT conversation_id, title, step_count, last_modified_time,
                               workspace_uris, parent_conversation_id, nesting_depth, killed
                        FROM conversation_summaries
                        ORDER BY last_modified_time DESC
                        """
                    ).fetchall()
            except Exception:
                continue

            for (
                conv_id,
                title,
                step_count,
                last_mod,
                ws_uris_raw,
                parent_id,
                nesting_depth,
                killed,
            ) in rows:
                is_sub = bool(parent_id) or (nesting_depth or 0) > 0
                if is_sub and not include_subagents:
                    continue
                if killed:
                    continue

                matched_ws = ""
                try:
                    uris = json.loads(ws_uris_raw) if ws_uris_raw else []
                except Exception:
                    uris = []
                for u in uris:
                    if workspaces_match(str(u), workspace_normalized):
                        matched_ws = workspace_normalized
                        break
                if not matched_ws:
                    continue

                transcript_path = root / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
                results.append(
                    SessionMeta(
                        source=self.name,
                        session_id=conv_id,
                        title=(title or "(untitled)").strip(),
                        workspace=matched_ws,
                        updated_at=parse_timestamp(last_mod),
                        cursor=int(step_count or 0),
                        msg_count=int(step_count or 0),
                        is_subagent=is_sub,
                        extra={"root": str(root), "has_transcript": transcript_path.is_file()},
                    )
                )

        results.sort(key=lambda s: s.updated_at, reverse=True)
        # Deduplicate by session_id keeping newest
        dedup: list[SessionMeta] = []
        seen: set[str] = set()
        for item in results:
            if item.session_id in seen:
                continue
            seen.add(item.session_id)
            dedup.append(item)
            if len(dedup) >= limit:
                break
        return dedup

    def _find_transcript(self, session_id: str) -> Optional[Path]:
        for root in self._roots:
            p = root / "brain" / session_id / ".system_generated" / "logs" / "transcript.jsonl"
            if p.is_file():
                return p
        return None

    def read_turns(
        self,
        session_id: str,
        since_cursor: int = 0,
        until_cursor: Optional[int] = None,
        tail: Optional[int] = None,
    ) -> list[Turn]:
        path = self._find_transcript(session_id)
        if not path:
            return []

        turns: list[Turn] = []
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    seq = int(obj.get("step_index", 0) or 0)
                    if seq <= since_cursor:
                        continue
                    if until_cursor is not None and seq > until_cursor:
                        continue
                    step_type = obj.get("type", "")
                    content = str(obj.get("content") or "")
                    if step_type == "USER_INPUT":
                        text = _extract_agy_user_text(content)
                        if text:
                            turns.append(
                                Turn(
                                    seq=seq,
                                    role="user",
                                    text=text,
                                    timestamp=parse_timestamp(obj.get("created_at")),
                                )
                            )
                    elif step_type == "PLANNER_RESPONSE":
                        text = clean_whitespace(content)
                        if text:
                            turns.append(
                                Turn(
                                    seq=seq,
                                    role="assistant",
                                    text=text,
                                    timestamp=parse_timestamp(obj.get("created_at")),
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
        sessions = self.list_sessions(workspace_normalized, include_subagents=False, limit=100)
        sess_map = {s.session_id: s for s in sessions}
        if not sess_map:
            return []

        hits: list[SearchHit] = []
        # Fast path: query FTS5 index first to narrow candidate sessions/steps
        fts_term = '"' + query.replace('"', '""') + '"'
        matched_ids: list[str] = []
        for _, db in self._db_pairs():
            try:
                with open_sqlite_ro(db) as conn:
                    fts_cols = {
                        r[1]: i
                        for i, r in enumerate(conn.execute("PRAGMA table_info(conversations_fts)").fetchall())
                    }
                    u_idx = fts_cols.get("user_body")
                    a_idx = fts_cols.get("agent_body")
                    if u_idx is None or a_idx is None:
                        continue
                    rows = conn.execute(
                        f"""
                        SELECT conversation_id, chunk_first_step, chunk_last_step,
                               snippet(conversations_fts, {u_idx}, '[', ']', '…', 24) AS u_snip,
                               snippet(conversations_fts, {a_idx}, '[', ']', '…', 24) AS a_snip
                        FROM conversations_fts
                        WHERE conversations_fts MATCH ?
                        ORDER BY last_modified_time DESC
                        LIMIT ?
                        """,
                        (fts_term, limit * 4),
                    ).fetchall()
            except Exception:
                rows = []
            for conv_id, first_step, _last_step, u_snip, a_snip in rows:
                if conv_id not in sess_map:
                    continue
                matched_ids.append(conv_id)
                meta = sess_map[conv_id]
                u_txt = str(u_snip or "").strip()
                a_txt = str(a_snip or "").strip()
                # Prefer whichever snippet actually contains a highlighted match `[`
                if "[" in a_txt:
                    snip = a_txt
                elif "[" in u_txt:
                    snip = u_txt
                else:
                    snip = a_txt or u_txt
                if snip:
                    hits.append(
                        SearchHit(
                            source=self.name,
                            session_id=conv_id,
                            title=meta.title,
                            seq=int(first_step or 0),
                            role="match",
                            snippet=truncate_text(snip, 260),
                            timestamp=meta.updated_at,
                        )
                    )
                    if len(hits) >= limit:
                        return hits

        # Fallback: scan transcripts directly for exact substring match (handles CJK tokenization edge cases)
        if not hits:
            q_low = query.lower()
            for meta in sessions[:15]:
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
