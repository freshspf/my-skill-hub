"""Read-only adapters for local AI agent harnesses."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional

from models import SearchHit, SessionMeta, Turn


class BaseAdapter(ABC):
    """Contract for a read-only harness history adapter."""

    name: str = ""

    @abstractmethod
    def health(self) -> dict[str, Any]:
        """Return health status dict: {source, available, path, detail}."""

    @abstractmethod
    def list_sessions(
        self,
        workspace_normalized: str,
        include_subagents: bool = False,
        limit: int = 20,
    ) -> list[SessionMeta]:
        """List sessions belonging to workspace_normalized, newest first."""

    @abstractmethod
    def read_turns(
        self,
        session_id: str,
        since_cursor: int = 0,
        until_cursor: Optional[int] = None,
        tail: Optional[int] = None,
    ) -> list[Turn]:
        """Read clean user/assistant turns for a session."""

    @abstractmethod
    def search(
        self,
        workspace_normalized: str,
        query: str,
        limit: int = 10,
    ) -> list[SearchHit]:
        """Search sessions in workspace_normalized for query."""
