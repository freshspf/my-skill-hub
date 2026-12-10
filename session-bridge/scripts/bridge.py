#!/usr/bin/env python3
"""session-bridge: Read-only cross-harness session context bridge CLI & Hook runner."""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Optional

# Ensure sibling imports work even when invoked via symlink (~/.local/bin/session-bridge)
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from adapters import BaseAdapter
from adapters.antigravity import AntigravityAdapter
from adapters.claude import ClaudeAdapter
from adapters.codex import CodexAdapter
from adapters.opencode import OpenCodeAdapter
from adapters.t3 import T3Adapter
from db_utils import (
    format_local_time,
    get_git_head,
    normalize_workspace,
    truncate_text,
)
from models import (
    CONFIG_PATH,
    STATE_ROOT,
    SearchHit,
    SessionMeta,
    Turn,
    load_config,
    load_cursor_state,
    save_config,
    save_cursor_state,
)

MUTATING_TOOL_KEYWORDS = (
    "write_file",
    "edit_file",
    "replace_file",
    "multi_replace",
    "apply_patch",
    "write",
    "edit",
    "run_command",
    "bash",
    "shell",
    "exec_command",
)


def default_adapters() -> dict[str, BaseAdapter]:
    return {
        "antigravity": AntigravityAdapter(name="antigravity"),
        "antigravity-t3": AntigravityAdapter(name="antigravity-t3"),
        "opencode": OpenCodeAdapter(),
        "codex": CodexAdapter(),
        "claude": ClaudeAdapter(),
        "t3": T3Adapter(),
    }


class BridgeEngine:
    """Core read-only multi-harness aggregation, diffing, and search engine."""

    def __init__(
        self,
        adapters: Optional[dict[str, BaseAdapter]] = None,
        config: Optional[dict[str, Any]] = None,
    ) -> None:
        self.adapters = adapters if adapters is not None else default_adapters()
        self.config = config if config is not None else load_config()

    def _active_adapters(self, source_filter: Optional[str] = None) -> list[BaseAdapter]:
        ignored = set(self.config.get("ignore_sources") or [])
        out: list[BaseAdapter] = []
        for name, adapter in self.adapters.items():
            if source_filter and name != source_filter:
                continue
            if not source_filter and name in ignored:
                continue
            out.append(adapter)
        return out

    def list_sessions(
        self,
        workspace: str,
        source_filter: Optional[str] = None,
        include_subagents: bool = False,
        limit: int = 20,
    ) -> list[SessionMeta]:
        ws_norm = normalize_workspace(workspace)
        if not ws_norm:
            return []

        raw: list[SessionMeta] = []
        for adapter in self._active_adapters(source_filter):
            try:
                raw.extend(adapter.list_sessions(ws_norm, include_subagents=include_subagents, limit=limit))
            except Exception:
                continue

        # Deduplicate Antigravity Desktop vs T3-ACP copies sharing the same conversation UUID,
        # keeping whichever has the higher cursor / newer timestamp.
        by_id: dict[str, SessionMeta] = {}
        final: list[SessionMeta] = []
        for s in raw:
            if s.source in ("antigravity", "antigravity-t3"):
                prev = by_id.get(s.session_id)
                if prev is None or (s.cursor, s.updated_at) > (prev.cursor, prev.updated_at):
                    by_id[s.session_id] = s
            else:
                final.append(s)
        final.extend(by_id.values())

        pins = self._pinned_keys(ws_norm)
        final.sort(key=lambda s: (1 if s.key in pins else 0, s.updated_at), reverse=True)
        return final[:limit]

    def _pinned_keys(self, workspace_normalized: str) -> set[str]:
        pins_map = self.config.get("pins") or {}
        entries = pins_map.get(workspace_normalized) or []
        return {f"{e.get('source')}:{e.get('session_id')}" for e in entries if isinstance(e, dict)}

    def _resolve_excluded_ids(
        self,
        consumer_harness: str,
        consumer_session_id: str,
    ) -> set[str]:
        excluded: set[str] = set()
        if consumer_session_id:
            excluded.add(consumer_session_id)
            t3_adapter = self.adapters.get("t3")
            if isinstance(t3_adapter, T3Adapter):
                t3_tid = t3_adapter.find_thread_by_provider_session(consumer_session_id)
                if t3_tid:
                    excluded.add(t3_tid)
                    # Also exclude sibling provider sessions belonging to the same T3 thread
                    # (e.g. when a T3 thread switched from OpenCode to Antigravity).
                    for ptid in t3_adapter.find_sibling_provider_ids(t3_tid):
                        excluded.add(ptid)
        return excluded

    @staticmethod
    def _matches_excluded(session_id: str, excluded: set[str]) -> bool:
        if session_id in excluded:
            return True
        return any(session_id in ex for ex in excluded if len(session_id) >= 8)

    def compute_delta(
        self,
        workspace: str,
        consumer_harness: str = "cli",
        consumer_session_id: str = "default",
        source_filter: Optional[str] = None,
        session_filter: Optional[str] = None,
        ack: bool = False,
        only_other_harnesses: bool = True,
    ) -> dict[str, Any]:
        """Compute unseen incremental updates for workspace relative to consumer's cursor cache."""
        ws_norm = normalize_workspace(workspace)
        if not ws_norm:
            return {"workspace": "", "items": [], "brief": ""}

        cursor_state = load_cursor_state(ws_norm, consumer_harness, consumer_session_id)
        seen_map: dict[str, int] = dict(cursor_state.get("seen") or {})
        excluded_ids = self._resolve_excluded_ids(consumer_harness, consumer_session_id)
        pins = self._pinned_keys(ws_norm)

        now = time.time()
        max_age_sec = float(self.config.get("max_age_hours", 168)) * 3600.0
        max_sessions = int(self.config.get("max_sessions_in_brief", 3))
        max_turns = int(self.config.get("max_turns_per_session", 3))

        sessions = self.list_sessions(ws_norm, source_filter=source_filter, limit=30)
        # Skip a T3 wrapper thread in the delta brief when its native provider session
        # is already present in the same session list (avoids duplicate summaries).
        native_ids = {s.session_id for s in sessions if s.source != "t3"}
        delta_items: list[dict[str, Any]] = []
        omitted_count = 0
        new_seen = dict(seen_map)

        for meta in sessions:
            if session_filter and meta.session_id != session_filter:
                continue
            if self._matches_excluded(meta.session_id, excluded_ids):
                continue
            if meta.source == "t3" and not session_filter and meta.key not in pins:
                pthreads = meta.extra.get("provider_threads") or []
                if any(any(nid in pt for nid in native_ids if len(nid) >= 8) for pt in pthreads):
                    continue
            if only_other_harnesses and not session_filter:
                # Avoid echoing sessions from the exact same consumer harness unless pinned
                if meta.source == consumer_harness and meta.key not in pins:
                    continue
                if consumer_harness == "antigravity" and meta.source == "antigravity-t3" and meta.key not in pins:
                    continue

            is_pinned = meta.key in pins
            if not is_pinned and not session_filter and max_age_sec > 0:
                if meta.updated_at > 0 and (now - meta.updated_at) > max_age_sec:
                    continue

            prev_cursor = int(seen_map.get(meta.key, 0) or 0)
            if meta.cursor <= prev_cursor:
                continue

            # Always advance watermark for every eligible session we observed so older
            # unshown sessions don't keep re-triggering on subsequent turns.
            new_seen[meta.key] = meta.cursor

            if len(delta_items) >= max_sessions:
                omitted_count += 1
                continue

            adapter = self.adapters.get(meta.source)
            if not adapter:
                continue
            turns = adapter.read_turns(meta.session_id, since_cursor=prev_cursor, tail=max_turns)
            if not turns:
                continue

            delta_items.append(
                {
                    "meta": meta,
                    "prev_cursor": prev_cursor,
                    "turns": turns,
                    "pinned": is_pinned,
                }
            )

        brief = self.format_brief(ws_norm, delta_items, omitted_count=omitted_count) if delta_items else ""

        if ack and (delta_items or new_seen != seen_map):
            cursor_state["seen"] = new_seen
            save_cursor_state(ws_norm, consumer_harness, consumer_session_id, cursor_state)

        return {
            "workspace": ws_norm,
            "items": delta_items,
            "brief": brief,
            "cursor_state": cursor_state,
        }

    def format_brief(
        self,
        workspace_normalized: str,
        delta_items: list[dict[str, Any]],
        omitted_count: int = 0,
    ) -> str:
        """Render a compact, cache-friendly incremental summary for Hook injection or CLI diff."""
        if not delta_items:
            return ""
        max_chars = int(self.config.get("max_inject_chars", 2600))
        git_head = get_git_head(workspace_normalized)
        lines: list[str] = [
            "[session-bridge] 检测到当前项目在其他 AI Harness 有未读进展（纯只读增量，无新动态时不会出现）：",
            f"- 工作区: {workspace_normalized}" + (f" | Git HEAD: {git_head}" if git_head else ""),
        ]

        for item in delta_items:
            meta: SessionMeta = item["meta"]
            prev_c: int = item["prev_cursor"]
            turns: list[Turn] = item["turns"]
            pin_tag = " [PIN]" if item.get("pinned") else ""
            short_id = meta.session_id[:12]
            cursor_span = f"{prev_c}→{meta.cursor}" if prev_c > 0 else f"最新 {meta.cursor}"
            lines.append(
                f"- [{meta.source}]{pin_tag} {meta.title} (`{short_id}…`, {format_local_time(meta.updated_at)}, cursor {cursor_span}):"
            )
            for t in turns:
                role_tag = "U" if t.role == "user" else "A"
                lines.append(f"  • {role_tag}(#{t.seq}): {truncate_text(t.text, 220)}")
            lines.append(
                f"  → 按需精读: `session-bridge read --source {meta.source} --session {meta.session_id} --tail 10`"
            )

        if omitted_count > 0:
            lines.append(f"- 另有 {omitted_count} 个更早更新的外部会话已折叠，可用 `session-bridge list` 查看。")

        lines.append(
            "按需深查: `session-bridge list` | `session-bridge search \"<关键词>\"` | `session-bridge diff`"
        )
        out = "\n".join(lines)
        if len(out) > max_chars:
            out = out[: max_chars - 24].rstrip() + "\n…(已截断，可用 `session-bridge read` 查看完整内容)"
        return out

    def search(
        self,
        workspace: str,
        query: str,
        source_filter: Optional[str] = None,
        limit: int = 10,
    ) -> list[SearchHit]:
        ws_norm = normalize_workspace(workspace)
        if not ws_norm or not query.strip():
            return []
        hits: list[SearchHit] = []
        for adapter in self._active_adapters(source_filter):
            try:
                hits.extend(adapter.search(ws_norm, query, limit=limit))
            except Exception:
                continue
        # Deduplicate antigravity vs antigravity-t3 duplicate hits on same session_id+seq
        dedup: list[SearchHit] = []
        seen: set[tuple[str, int, str]] = set()
        hits.sort(key=lambda h: h.timestamp, reverse=True)
        for h in hits:
            k = (h.session_id, h.seq, h.snippet[:40])
            if k in seen:
                continue
            seen.add(k)
            dedup.append(h)
            if len(dedup) >= limit:
                break
        return dedup

    def read_turns(
        self,
        source: str,
        session_id: str,
        since_cursor: int = 0,
        until_cursor: Optional[int] = None,
        tail: Optional[int] = None,
    ) -> list[Turn]:
        adapter = self.adapters.get(source)
        if not adapter:
            return []
        return adapter.read_turns(
            session_id,
            since_cursor=since_cursor,
            until_cursor=until_cursor,
            tail=tail,
        )


def _is_mutating_tool(tool_name: str, tool_args: Any) -> bool:
    name_low = (tool_name or "").lower()
    if not any(k in name_low for k in MUTATING_TOOL_KEYWORDS):
        return False
    # Always allow session-bridge commands themselves so the agent can sync and unblock!
    if "command" in name_low or "bash" in name_low or "shell" in name_low:
        cmd_str = ""
        if isinstance(tool_args, dict):
            cmd_str = str(
                tool_args.get("CommandLine")
                or tool_args.get("command")
                or tool_args.get("cmd")
                or ""
            )
        elif isinstance(tool_args, str):
            cmd_str = tool_args
        if "session-bridge" in cmd_str or "bridge.py" in cmd_str:
            return False
    return True


def _extract_workspace_from_payload(payload: dict[str, Any]) -> str:
    cwd = payload.get("cwd") or payload.get("directory") or ""
    if cwd:
        return str(cwd)
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list) and ws_paths:
        return str(ws_paths[0])
    return os.getcwd()


def handle_hook(engine: BridgeEngine, harness: str, event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Handle lifecycle hook payload for antigravity / opencode / claude / codex."""
    gate_mode = str(engine.config.get("gate_mode", "inject_only"))
    workspace = _extract_workspace_from_payload(payload)
    session_id = str(
        payload.get("conversationId")
        or payload.get("session_id")
        or payload.get("sessionID")
        or "default"
    )

    # Antigravity strict protocol
    if harness == "antigravity":
        if event == "PreInvocation":
            if int(payload.get("invocationNum", 0) or 0) != 0:
                return {}
        if event in ("SessionStart", "PreInvocation"):
            res = engine.compute_delta(
                workspace=workspace,
                consumer_harness="antigravity",
                consumer_session_id=session_id,
                ack=(gate_mode != "gate_writes"),
            )
            if not res["brief"]:
                return {}
            return {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": res["brief"],
                        }
                    }
                ]
            }
        if event == "PreToolUse":
            if gate_mode != "gate_writes":
                return {"decision": "allow"}
            tc = payload.get("toolCall") or {}
            if not _is_mutating_tool(str(tc.get("name") or ""), tc.get("args")):
                return {"decision": "allow"}
            res = engine.compute_delta(
                workspace=workspace,
                consumer_harness="antigravity",
                consumer_session_id=session_id,
                ack=False,
            )
            if not res["items"]:
                return {"decision": "allow"}
            return {
                "decision": "deny",
                "reason": (
                    "[session-bridge] 检测到其他 AI Harness 在当前项目有未读新进展。"
                    f"请先执行 `session-bridge diff --ack --consumer-harness antigravity --consumer-session {session_id}` "
                    "同步最新现场后再进行写操作。"
                ),
            }
        return {}

    # OpenCode thin plugin JSON protocol
    if harness == "opencode":
        if event in ("context", "SessionStart"):
            res = engine.compute_delta(
                workspace=workspace,
                consumer_harness="opencode",
                consumer_session_id=session_id,
                ack=(gate_mode != "gate_writes"),
            )
            return {"injectText": res["brief"]}
        if event == "PreToolUse":
            if gate_mode != "gate_writes":
                return {"allow": True}
            if not _is_mutating_tool(str(payload.get("tool") or ""), payload.get("args")):
                return {"allow": True}
            res = engine.compute_delta(
                workspace=workspace,
                consumer_harness="opencode",
                consumer_session_id=session_id,
                ack=False,
            )
            if not res["items"]:
                return {"allow": True}
            return {
                "allow": False,
                "reason": (
                    "[session-bridge] 检测到其他 AI Harness 在当前项目有未读新进展，"
                    f"请先运行 `session-bridge diff --ack --consumer-harness opencode --consumer-session {session_id}` 同步后再修改。"
                ),
            }
        return {}

    # Claude Code & Codex shared hook JSON protocol
    if harness in ("claude", "codex"):
        if event in ("SessionStart", "UserPromptSubmit"):
            res = engine.compute_delta(
                workspace=workspace,
                consumer_harness=harness,
                consumer_session_id=session_id,
                ack=(gate_mode != "gate_writes"),
            )
            if not res["brief"]:
                return {}
            return {
                "hookSpecificOutput": {
                    "hookEventName": event,
                    "additionalContext": res["brief"],
                }
            }
        if event == "PreToolUse":
            if gate_mode != "gate_writes":
                return {}
            if not _is_mutating_tool(str(payload.get("tool_name") or ""), payload.get("tool_input")):
                return {}
            res = engine.compute_delta(
                workspace=workspace,
                consumer_harness=harness,
                consumer_session_id=session_id,
                ack=False,
            )
            if not res["items"]:
                return {}
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        "[session-bridge] 检测到其他 AI Harness 在当前项目有未读新进展，"
                        f"请先运行 `session-bridge diff --ack --consumer-harness {harness} --consumer-session {session_id}` 同步后再修改。"
                    ),
                }
            }
        return {}

    return {}


def run_doctor(engine: BridgeEngine) -> int:
    """Print complete diagnostics for adapters, symlinks, hooks, and config."""
    print("=== session-bridge doctor ===")
    print(f"Script realpath : {Path(__file__).resolve()}")
    print(f"Config path     : {CONFIG_PATH} ({'exists' if CONFIG_PATH.is_file() else 'using defaults'})")
    print(f"Gate mode       : {engine.config.get('gate_mode')}")
    print(f"Cursor cache    : {STATE_ROOT / 'cursors'}")
    print()

    print("[1] 只读数据源 (Adapters)")
    for name, adapter in engine.adapters.items():
        h = adapter.health()
        mark = "OK  " if h["available"] else "MISS"
        print(f"  [{mark}] {name:<15} {h['detail']} ({h['path']})")
    print()

    print("[2] 全局入口与 4 家 Hook/Plugin 注册状态")
    cli_bin = Path(os.path.expanduser("~/.local/bin/session-bridge"))
    print(f"  [{'OK  ' if cli_bin.exists() else 'MISS'}] CLI symlink     {cli_bin} -> {os.path.realpath(cli_bin) if cli_bin.exists() else 'not installed'}")

    agy_plugin = Path(os.path.expanduser("~/.gemini/config/plugins/session-bridge/hooks.json"))
    print(f"  [{'OK  ' if agy_plugin.is_file() else 'MISS'}] Antigravity     {agy_plugin}")

    t3_cfg_dirs = sorted(glob.glob(os.path.expanduser("~/.t3/userdata/providers/antigravity/*/config")))
    if t3_cfg_dirs:
        for d in t3_cfg_dirs:
            pl = Path(d) / "plugins"
            ok = pl.exists() and (pl / "session-bridge" / "hooks.json").is_file()
            print(f"  [{'OK  ' if ok else 'MISS'}] T3 Antigravity  {pl} -> {os.path.realpath(pl) if pl.exists() else 'missing symlink'}")
    else:
        print("  [SKIP] T3 Antigravity  no provider config dir found")

    oc_plugin = Path(os.path.expanduser("~/.config/opencode/plugins/session-bridge.js"))
    print(f"  [{'OK  ' if oc_plugin.is_file() else 'MISS'}] OpenCode        {oc_plugin}")

    cc_settings = Path(os.path.expanduser("~/.claude/settings.json"))
    cc_ok = cc_settings.is_file() and "session-bridge" in cc_settings.read_text(encoding="utf-8", errors="replace")
    print(f"  [{'OK  ' if cc_ok else 'MISS'}] Claude Code     {cc_settings}")

    cx_hooks = Path(os.path.expanduser("~/.codex/hooks.json"))
    cx_ok = cx_hooks.is_file() and "session-bridge" in cx_hooks.read_text(encoding="utf-8", errors="replace")
    print(f"  [{'OK  ' if cx_ok else 'MISS'}] Codex           {cx_hooks}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="session-bridge",
        description="Read-only cross-harness session context bridge (Antigravity / OpenCode / Codex / Claude / T3).",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List recent sessions for a workspace across all harnesses")
    p_list.add_argument("--cwd", default=os.getcwd())
    p_list.add_argument("--source", default=None)
    p_list.add_argument("--all", action="store_true", help="Include subagent/child sessions")
    p_list.add_argument("--limit", type=int, default=20)
    p_list.add_argument("--json", action="store_true")

    p_diff = sub.add_parser("diff", help="Show unseen incremental turns from other harnesses")
    p_diff.add_argument("--cwd", default=os.getcwd())
    p_diff.add_argument("--source", default=None)
    p_diff.add_argument("--session", default=None)
    p_diff.add_argument("--consumer-harness", default="cli")
    p_diff.add_argument("--consumer-session", default="default")
    p_diff.add_argument("--ack", action="store_true", help="Advance cursor watermark after showing diff")
    p_diff.add_argument("--include-same-harness", action="store_true")

    p_search = sub.add_parser("search", help="Search workspace history across all harnesses")
    p_search.add_argument("query")
    p_search.add_argument("--cwd", default=os.getcwd())
    p_search.add_argument("--source", default=None)
    p_search.add_argument("--limit", type=int, default=10)

    p_read = sub.add_parser("read", help="Read clean user/assistant turns of a specific session")
    p_read.add_argument("--source", required=True)
    p_read.add_argument("--session", required=True)
    p_read.add_argument("--from", dest="from_seq", type=int, default=0)
    p_read.add_argument("--to", dest="to_seq", type=int, default=None)
    p_read.add_argument("--tail", type=int, default=12)
    p_read.add_argument("--max-chars", type=int, default=800)

    p_pin = sub.add_parser("pin", help="Pin a primary session for the current workspace")
    p_pin.add_argument("--source", required=True)
    p_pin.add_argument("--session", required=True)
    p_pin.add_argument("--cwd", default=os.getcwd())

    p_unpin = sub.add_parser("unpin", help="Unpin a session for the current workspace")
    p_unpin.add_argument("--source", required=True)
    p_unpin.add_argument("--session", required=True)
    p_unpin.add_argument("--cwd", default=os.getcwd())

    sub.add_parser("doctor", help="Check adapter health and global hook installation")

    p_hook = sub.add_parser("hook", help="Internal lifecycle hook entrypoint (reads JSON from stdin)")
    p_hook.add_argument("harness", choices=["antigravity", "opencode", "claude", "codex"])
    p_hook.add_argument("event")

    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    engine = BridgeEngine()

    if args.cmd == "hook":
        # Strictly fail-open so a broken hook never blocks any agent loop.
        try:
            raw_in = sys.stdin.read().strip()
            payload = json.loads(raw_in) if raw_in else {}
            if not isinstance(payload, dict):
                payload = {}
            out = handle_hook(engine, args.harness, args.event, payload)
            print(json.dumps(out, ensure_ascii=False))
        except Exception:
            print("{}")
        return 0

    if args.cmd == "doctor":
        return run_doctor(engine)

    if args.cmd == "list":
        ws_norm = normalize_workspace(args.cwd)
        sessions = engine.list_sessions(
            ws_norm,
            source_filter=args.source,
            include_subagents=args.all,
            limit=args.limit,
        )
        if args.json:
            print(
                json.dumps(
                    [
                        {
                            "source": s.source,
                            "session_id": s.session_id,
                            "title": s.title,
                            "updated_at": s.updated_at,
                            "updated_local": format_local_time(s.updated_at),
                            "cursor": s.cursor,
                            "msg_count": s.msg_count,
                        }
                        for s in sessions
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        print(f"Workspace: {ws_norm} ({len(sessions)} sessions)")
        if not sessions:
            print("  (no sessions found)")
            return 0
        pins = engine._pinned_keys(ws_norm)
        for s in sessions:
            pin_tag = " [PIN]" if s.key in pins else ""
            print(
                f"  [{s.source:<14}] {format_local_time(s.updated_at)} | cursor={s.cursor:<5} | {s.session_id} | {s.title}{pin_tag}"
            )
        return 0

    if args.cmd == "diff":
        res = engine.compute_delta(
            workspace=args.cwd,
            consumer_harness=args.consumer_harness,
            consumer_session_id=args.consumer_session,
            source_filter=args.source,
            session_filter=args.session,
            ack=args.ack,
            only_other_harnesses=not args.include_same_harness,
        )
        if res["brief"]:
            print(res["brief"])
        else:
            print(f"[session-bridge] 当前项目 ({res['workspace']}) 暂无未读跨工具更新。")
        return 0

    if args.cmd == "search":
        hits = engine.search(args.cwd, args.query, source_filter=args.source, limit=args.limit)
        if not hits:
            print(f"[session-bridge] 未找到匹配 `{args.query}` 的历史记录。")
            return 0
        for h in hits:
            print(
                f"[{h.source}] {format_local_time(h.timestamp)} | {h.title} (`{h.session_id}` #{h.seq}, {h.role})"
            )
            print(f"  {h.snippet}")
            print(f"  → session-bridge read --source {h.source} --session {h.session_id} --from {max(0, h.seq - 5)} --to {h.seq + 10}")
        return 0

    if args.cmd == "read":
        turns = engine.read_turns(
            args.source,
            args.session,
            since_cursor=args.from_seq,
            until_cursor=args.to_seq,
            tail=args.tail if args.from_seq == 0 and args.to_seq is None else None,
        )
        if not turns:
            print(f"[session-bridge] 未找到可读取内容: {args.source}:{args.session}")
            return 0
        for t in turns:
            role_label = "USER" if t.role == "user" else "ASSISTANT"
            ts_str = format_local_time(t.timestamp) if t.timestamp else ""
            print(f"--- #{t.seq} {role_label} ({ts_str}) ---")
            print(truncate_text(t.text, args.max_chars))
            print()
        return 0

    if args.cmd in ("pin", "unpin"):
        ws_norm = normalize_workspace(args.cwd)
        cfg = load_config()
        pins_map = cfg.setdefault("pins", {})
        cur = [
            e
            for e in (pins_map.get(ws_norm) or [])
            if not (e.get("source") == args.source and e.get("session_id") == args.session)
        ]
        if args.cmd == "pin":
            cur.insert(0, {"source": args.source, "session_id": args.session})
            pins_map[ws_norm] = cur
            save_config(cfg)
            print(f"Pinned {args.source}:{args.session} for {ws_norm}")
        else:
            if cur:
                pins_map[ws_norm] = cur
            else:
                pins_map.pop(ws_norm, None)
            save_config(cfg)
            print(f"Unpinned {args.source}:{args.session} for {ws_norm}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
