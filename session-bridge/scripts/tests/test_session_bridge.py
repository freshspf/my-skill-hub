"""Unit tests for session-bridge (isolated temp fixtures, zero real DB writes)."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bridge
import db_utils
import models
from adapters.antigravity import AntigravityAdapter
from adapters.claude import ClaudeAdapter
from adapters.codex import CodexAdapter
from adapters.opencode import OpenCodeAdapter
from adapters.t3 import T3Adapter


def _build_antigravity_fixture(root: Path, ws_a: str, ws_b: str, now_ts: float) -> None:
    db = root / "conversation_summaries.db"
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT,
            title TEXT NOT NULL DEFAULT '',
            preview TEXT NOT NULL DEFAULT '',
            step_count INTEGER NOT NULL DEFAULT 0,
            last_modified_time TEXT NOT NULL,
            workspace_uris TEXT NOT NULL DEFAULT '[]',
            parent_conversation_id TEXT DEFAULT '',
            nesting_depth INTEGER DEFAULT 0,
            killed INTEGER DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE conversations_fts USING fts5(
            conversation_id UNINDEXED,
            chunk_index UNINDEXED,
            chunk_first_step UNINDEXED,
            chunk_last_step UNINDEXED,
            last_modified_time UNINDEXED,
            step_count UNINDEXED,
            user_body,
            agent_body
        )
        """
    )
    iso_now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts))
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
        ("agy-main-1", "main", "", 20, iso_now, json.dumps([f"file://{ws_a}"]), "", 0, 0),
    )
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
        ("agy-child-1", "subagent", "", 10, iso_now, json.dumps([f"file://{ws_a}"]), "agy-main-1", 1, 0),
    )
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
        ("agy-other-proj", "other", "", 15, iso_now, json.dumps([f"file://{ws_b}"]), "", 0, 0),
    )
    conn.execute(
        "INSERT INTO conversations_fts VALUES (?,?,?,?,?,?,?,?)",
        ("agy-main-1", 0, 10, 20, iso_now, 20, "refactor paper-clean-v5", "deployed release-v5"),
    )
    conn.commit()
    conn.close()

    tdir = root / "brain" / "agy-main-1" / ".system_generated" / "logs"
    tdir.mkdir(parents=True, exist_ok=True)
    lines = [
        {
            "step_index": 10,
            "type": "USER_INPUT",
            "created_at": iso_now,
            "content": "<USER_REQUEST>Please deploy paper-clean-v5 with key sk-1234567890abcdef1234</USER_REQUEST><ADDITIONAL_METADATA>meta</ADDITIONAL_METADATA>",
        },
        {
            "step_index": 12,
            "type": "GENERIC",
            "created_at": iso_now,
            "content": "noisy tool output",
        },
        {
            "step_index": 20,
            "type": "PLANNER_RESPONSE",
            "created_at": iso_now,
            "content": "Deployed paper-clean-v5 successfully and started clean jobs.",
        },
    ]
    (tdir / "transcript.jsonl").write_text(
        "\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8"
    )


def _build_opencode_fixture(db: Path, ws_a: str, ws_b: str, now_ts: float) -> None:
    conn = sqlite3.connect(str(db))
    conn.execute(
        """
        CREATE TABLE session_v2 (
            id TEXT PRIMARY KEY, directory TEXT, title TEXT, parent_id TEXT,
            time_updated INTEGER, time_archived INTEGER
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE session_message (
            id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER,
            time_created INTEGER, data TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE session_part (
            message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT, data TEXT
        )
        """
    )
    ms = int(now_ts * 1000)
    conn.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?)", ("oc-1", ws_a, "OC Main", None, ms, None))
    conn.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?)", ("oc-sub", ws_a, "OC Sub", "oc-1", ms, None))
    conn.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?)", ("oc-b", ws_b, "OC ProjB", None, ms, None))
    conn.execute(
        "INSERT INTO session_message VALUES (?,?,?,?,?,?)",
        ("m1", "oc-1", "user", 1, ms, json.dumps({"text": "Check OpenCode delta sync"})),
    )
    conn.execute(
        "INSERT INTO session_message VALUES (?,?,?,?,?,?)",
        ("m2", "oc-1", "assistant", 2, ms, json.dumps({"content": []})),
    )
    conn.execute(
        "INSERT INTO session_part VALUES (?,?,?,?,?)",
        ("m2", "oc-1", 0, "reasoning", json.dumps({"type": "reasoning", "text": "hidden thinking"})),
    )
    conn.execute(
        "INSERT INTO session_part VALUES (?,?,?,?,?)",
        ("m2", "oc-1", 1, "text", json.dumps({"type": "text", "text": "OpenCode finished step 2 cleanly."})),
    )
    conn.execute(
        "INSERT INTO session_message VALUES (?,?,?,?,?,?)",
        ("m3", "oc-b", "user", 1, ms, json.dumps({"text": "Project B isolated work"})),
    )
    conn.commit()
    conn.close()


def _build_codex_fixture(codex_dir: Path, ws_a: str, now_ts: float) -> None:
    codex_dir.mkdir(parents=True, exist_ok=True)
    sdb = codex_dir / "state_5.sqlite"
    sconn = sqlite3.connect(str(sdb))
    sconn.execute(
        "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, cwd TEXT, title TEXT, updated_at INTEGER)"
    )
    sconn.execute(
        "CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT PRIMARY KEY, status TEXT)"
    )
    sconn.execute("INSERT INTO threads VALUES (?,?,?,?,?)", ("cx-1", "", ws_a, "Codex Refactor", int(now_ts)))
    sconn.execute("INSERT INTO threads VALUES (?,?,?,?,?)", ("cx-child", "", ws_a, "Codex Child", int(now_ts)))
    sconn.execute("INSERT INTO thread_spawn_edges VALUES (?,?,?)", ("cx-1", "cx-child", "done"))
    sconn.commit()
    sconn.close()

    hdb = codex_dir / "thread_history_1.sqlite"
    hconn = sqlite3.connect(str(hdb))
    hconn.execute(
        "CREATE TABLE thread_items (thread_id TEXT, turn_id TEXT, item_id TEXT, rollout_ordinal INTEGER, created_at_ms INTEGER, item_json TEXT)"
    )
    ms = int(now_ts * 1000)
    hconn.execute(
        "INSERT INTO thread_items VALUES (?,?,?,?,?,?)",
        ("cx-1", "t1", "i1", 1, ms, json.dumps({"type": "userMessage", "content": [{"type": "text", "text": "Migrate Codex hooks"}]})),
    )
    hconn.execute(
        "INSERT INTO thread_items VALUES (?,?,?,?,?,?)",
        ("cx-1", "t1", "i2", 2, ms, json.dumps({"type": "reasoning", "text": "internal"})),
    )
    hconn.execute(
        "INSERT INTO thread_items VALUES (?,?,?,?,?,?)",
        ("cx-1", "t1", "i3", 3, ms, json.dumps({"type": "agentMessage", "text": "Codex hooks migrated and verified."})),
    )
    hconn.commit()
    hconn.close()


def _build_claude_fixture(projects_dir: Path, ws_a: str, now_ts: float) -> None:
    encoded = db_utils.re.sub(r"[^A-Za-z0-9]", "-", ws_a)
    pdir = projects_dir / encoded
    pdir.mkdir(parents=True, exist_ok=True)
    iso_now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts))
    lines = [
        {"type": "custom-title", "customTitle": "Claude Review"},
        {"type": "user", "cwd": ws_a, "timestamp": iso_now, "message": {"role": "user", "content": "Review pipeline tests"}},
        {
            "type": "assistant",
            "cwd": ws_a,
            "timestamp": iso_now,
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "skip"},
                    {"type": "text", "text": "All 79 pipeline tests pass under Claude review."},
                ],
            },
        },
    ]
    (pdir / "cc-sess-1.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")


def _build_t3_fixture(db: Path, ws_a: str, now_ts: float) -> None:
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE projection_projects (project_id TEXT, title TEXT, workspace_root TEXT, deleted_at TEXT)")
    conn.execute(
        "CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT, project_id TEXT, title TEXT, default_provider TEXT, updated_at TEXT, archived_at TEXT, deleted_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE orchestration_v2_projection_provider_threads (provider_thread_id TEXT, thread_id TEXT)"
    )
    conn.execute(
        "CREATE TABLE orchestration_v2_projection_messages (message_id TEXT, thread_id TEXT, role TEXT, created_at TEXT, payload_json TEXT, search_text TEXT)"
    )
    iso_now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts))
    conn.execute("INSERT INTO projection_projects VALUES (?,?,?,?)", ("proj-a", "ProjA", ws_a, None))
    conn.execute(
        "INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?,?,?,?)",
        ("t3-thread-1", "proj-a", "T3 Thread", "opencode", iso_now, None, None),
    )
    conn.execute(
        "INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?)",
        ("provider-thread:opencode:oc-1", "t3-thread-1"),
    )
    conn.execute(
        "INSERT INTO orchestration_v2_projection_messages VALUES (?,?,?,?,?,?)",
        ("tm1", "t3-thread-1", "user", iso_now, json.dumps({"text": "T3 unified thread check"}), None),
    )
    conn.commit()
    conn.close()


class TestSessionBridge(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="sb-test-")
        self.tmp = Path(self._tmp.name)
        self.ws_a = str((self.tmp / "repo-a").resolve())
        self.ws_b = str((self.tmp / "repo-b").resolve())
        Path(self.ws_a).mkdir(parents=True, exist_ok=True)
        Path(self.ws_b).mkdir(parents=True, exist_ok=True)

        self.orig_state = models.STATE_ROOT
        self.orig_cfg = models.CONFIG_PATH
        models.STATE_ROOT = self.tmp / "state"
        models.CONFIG_PATH = self.tmp / "config" / "config.json"

        self.now = time.time()
        self.agy_root = self.tmp / "agy"
        self.agy_root.mkdir()
        _build_antigravity_fixture(self.agy_root, self.ws_a, self.ws_b, self.now)

        self.oc_db = self.tmp / "opencode.db"
        _build_opencode_fixture(self.oc_db, self.ws_a, self.ws_b, self.now)

        self.cx_dir = self.tmp / "codex"
        _build_codex_fixture(self.cx_dir, self.ws_a, self.now)

        self.cc_dir = self.tmp / "claude_projects"
        _build_claude_fixture(self.cc_dir, self.ws_a, self.now)

        self.t3_db = self.tmp / "t3.sqlite"
        _build_t3_fixture(self.t3_db, self.ws_a, self.now)

        self.adapters = {
            "antigravity": AntigravityAdapter(name="antigravity", root_dirs=[self.agy_root]),
            "opencode": OpenCodeAdapter(db_path=self.oc_db),
            "codex": CodexAdapter(codex_dir=self.cx_dir),
            "claude": ClaudeAdapter(projects_dir=self.cc_dir),
            "t3": T3Adapter(db_path=self.t3_db),
        }
        self.engine = bridge.BridgeEngine(adapters=self.adapters, config=dict(models.DEFAULT_CONFIG))

    def tearDown(self) -> None:
        models.STATE_ROOT = self.orig_state
        models.CONFIG_PATH = self.orig_cfg
        self._tmp.cleanup()

    def test_all_five_adapters_and_workspace_isolation(self) -> None:
        sessions_a = self.engine.list_sessions(self.ws_a, limit=20)
        sources_a = {s.source for s in sessions_a}
        self.assertEqual(sources_a, {"antigravity", "opencode", "codex", "claude", "t3"})
        # Subagents filtered out
        ids_a = {s.session_id for s in sessions_a}
        self.assertNotIn("agy-child-1", ids_a)
        self.assertNotIn("oc-sub", ids_a)
        self.assertNotIn("cx-child", ids_a)

        # Project B is completely isolated from Project A
        sessions_b = self.engine.list_sessions(self.ws_b, limit=20)
        ids_b = {s.session_id for s in sessions_b}
        self.assertEqual(ids_b, {"agy-other-proj", "oc-b"})

    def test_redaction_and_clean_turns(self) -> None:
        turns = self.engine.read_turns("antigravity", "agy-main-1")
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0].role, "user")
        self.assertIn("paper-clean-v5", turns[0].text)
        # Redaction happens on brief/truncate
        redacted = db_utils.redact_text(turns[0].text)
        self.assertNotIn("sk-1234567890abcdef1234", redacted)
        self.assertIn("sk-***REDACTED***", redacted)

        oc_turns = self.engine.read_turns("opencode", "oc-1")
        self.assertEqual([t.role for t in oc_turns], ["user", "assistant"])
        self.assertNotIn("hidden thinking", oc_turns[1].text)
        self.assertIn("OpenCode finished step 2", oc_turns[1].text)

        cx_turns = self.engine.read_turns("codex", "cx-1")
        self.assertEqual([t.role for t in cx_turns], ["user", "assistant"])
        self.assertIn("Codex hooks migrated", cx_turns[1].text)

        cc_turns = self.engine.read_turns("claude", "cc-sess-1")
        self.assertEqual([t.role for t in cc_turns], ["user", "assistant"])
        self.assertIn("79 pipeline tests", cc_turns[1].text)

    def test_cross_harness_search(self) -> None:
        hits = self.engine.search(self.ws_a, "paper-clean-v5")
        self.assertTrue(any(h.source == "antigravity" and h.session_id == "agy-main-1" for h in hits))

        hits_cc = self.engine.search(self.ws_a, "79 pipeline tests")
        self.assertTrue(any(h.source == "claude" and h.session_id == "cc-sess-1" for h in hits_cc))

    def test_antigravity_hook_debounce_and_watermark(self) -> None:
        # 1. invocationNum != 0 must debounce immediately
        out_debounced = bridge.handle_hook(
            self.engine,
            "antigravity",
            "PreInvocation",
            {"conversationId": "agy-main-1", "cwd": self.ws_a, "invocationNum": 1},
        )
        self.assertEqual(out_debounced, {})

        # 2. First turn (invocationNum == 0) injects compact brief in strict protojson format
        out1 = bridge.handle_hook(
            self.engine,
            "antigravity",
            "PreInvocation",
            {"conversationId": "agy-main-1", "cwd": self.ws_a, "invocationNum": 0},
        )
        self.assertEqual(list(out1.keys()), ["injectSteps"])
        msg = out1["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("[session-bridge]", msg)
        self.assertNotIn("agy-main-1", msg)  # self excluded

        # 3. Immediate second turn with no external changes produces empty {}
        out2 = bridge.handle_hook(
            self.engine,
            "antigravity",
            "PreInvocation",
            {"conversationId": "agy-main-1", "cwd": self.ws_a, "invocationNum": 0},
        )
        self.assertEqual(out2, {})

    def test_t3_self_exclusion_for_opencode_session(self) -> None:
        # oc-1 is mapped to t3-thread-1 in T3 fixture, so oc-1 should not see t3-thread-1 echoed back
        out = bridge.handle_hook(
            self.engine,
            "opencode",
            "context",
            {"sessionID": "oc-1", "cwd": self.ws_a},
        )
        self.assertIn("injectText", out)
        self.assertNotIn("t3-thread-1", out["injectText"])
        self.assertIn("agy-main-1", out["injectText"])

    def test_optional_gate_writes_mode(self) -> None:
        cfg = dict(models.DEFAULT_CONFIG)
        cfg["gate_mode"] = "gate_writes"
        gated = bridge.BridgeEngine(adapters=self.adapters, config=cfg)

        # Mutating tool denied before ack
        deny = bridge.handle_hook(
            gated,
            "antigravity",
            "PreToolUse",
            {
                "conversationId": "agy-new-1",
                "cwd": self.ws_a,
                "toolCall": {"name": "write_file", "args": {"Path": "/tmp/x"}},
            },
        )
        self.assertEqual(deny["decision"], "deny")

        # session-bridge command itself is always allowed
        allow_sb = bridge.handle_hook(
            gated,
            "antigravity",
            "PreToolUse",
            {
                "conversationId": "agy-new-1",
                "cwd": self.ws_a,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "session-bridge diff --ack"}},
            },
        )
        self.assertEqual(allow_sb["decision"], "allow")

        # After ack, write_file is allowed
        gated.compute_delta(
            workspace=self.ws_a,
            consumer_harness="antigravity",
            consumer_session_id="agy-new-1",
            ack=True,
        )
        allow_after = bridge.handle_hook(
            gated,
            "antigravity",
            "PreToolUse",
            {
                "conversationId": "agy-new-1",
                "cwd": self.ws_a,
                "toolCall": {"name": "write_file", "args": {"Path": "/tmp/x"}},
            },
        )
        self.assertEqual(allow_after["decision"], "allow")


if __name__ == "__main__":
    unittest.main()
