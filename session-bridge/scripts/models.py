"""Shared data models, user config, and per-session read-cursor cache."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from db_utils import project_key

STATE_ROOT = Path(os.environ.get("SESSION_BRIDGE_STATE_DIR", "~/.local/state/session-bridge")).expanduser()
CONFIG_PATH = Path(os.environ.get("SESSION_BRIDGE_CONFIG", "~/.config/session-bridge/config.json")).expanduser()

DEFAULT_CONFIG: dict[str, Any] = {
    "gate_mode": "inject_only",  # "inject_only" | "gate_writes"
    "max_age_hours": 168,        # Ignore external sessions idle for > 7 days by default
    "max_sessions_in_brief": 3,
    "max_turns_per_session": 3,
    "max_inject_chars": 2600,
    "ignore_sources": [],
    "pins": {},                  # workspace_normalized -> [{"source": "...", "session_id": "..."}]
}


@dataclass
class SessionMeta:
    source: str
    session_id: str
    title: str
    workspace: str
    updated_at: float
    cursor: int
    msg_count: int = 0
    is_subagent: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.source}:{self.session_id}"


@dataclass
class Turn:
    seq: int
    role: str        # "user" | "assistant"
    text: str
    timestamp: float = 0.0


@dataclass
class SearchHit:
    source: str
    session_id: str
    title: str
    seq: int
    role: str
    snippet: str
    timestamp: float = 0.0


def load_config() -> dict[str, Any]:
    """Load optional user config merged with defaults."""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_PATH.is_file():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    """Persist user config cleanly."""
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(CONFIG_PATH)


def _safe_filename(val: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", val)[:120] or "default"


def cursor_file_path(workspace_normalized: str, consumer_harness: str, consumer_session_id: str) -> Path:
    """Path to the local read-cursor cache for a given consumer session."""
    pkey = project_key(workspace_normalized)
    fname = f"{_safe_filename(consumer_harness)}-{_safe_filename(consumer_session_id)}.json"
    return STATE_ROOT / "cursors" / pkey / fname


def load_cursor_state(workspace_normalized: str, consumer_harness: str, consumer_session_id: str) -> dict[str, Any]:
    """Load previously seen watermarks for a consumer session."""
    path = cursor_file_path(workspace_normalized, consumer_harness, consumer_session_id)
    if not path.is_file():
        return {"seen": {}, "updated_at": 0.0}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("seen"), dict):
            return data
    except Exception:
        pass
    return {"seen": {}, "updated_at": 0.0}


def save_cursor_state(
    workspace_normalized: str,
    consumer_harness: str,
    consumer_session_id: str,
    state: dict[str, Any],
) -> None:
    """Persist local read-cursor cache atomically."""
    path = cursor_file_path(workspace_normalized, consumer_harness, consumer_session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = time.time()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
