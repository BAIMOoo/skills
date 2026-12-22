"""Shared data models for session-share."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AssetRef:
    """An image or media file referenced by the session."""

    asset_id: str
    source_path: str
    rel_path: str
    alt: str = ""
    media_type: str = "image/png"
    byte_size: int = 0
    exists: bool = True
    data: bytes | None = field(default=None, repr=False)


@dataclass
class VisualRef:
    """An inline ::orca-visual HTML artifact referenced by an assistant turn."""

    visual_id: str
    source_path: str
    rel_path: str
    original_file: str
    title: str = ""
    byte_size: int = 0
    exists: bool = True


@dataclass
class ChatItem:
    """Normalized timeline entry extracted from an Orca session."""

    item_id: str
    kind: str  # message | tool-call | diff | question | bot-item-note | agent-handoff | context-clear
    role: str = ""  # user | assistant | reasoning | system
    text: str = ""
    observed_at: int = 0
    sequence: int = 0
    turn_id: str = ""
    turn_item_id: str = ""
    is_completed_turn: bool = True
    images: list[AssetRef] = field(default_factory=list)
    visuals: list[VisualRef] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class SessionSummary:
    """Lightweight session metadata for listing and discovery."""

    session_id: str
    provider: str
    title: str
    source: str  # "domain-db" | "session-search" | "t3-statev2"
    created_at: int = 0
    updated_at: int = 0
    message_count: int = 0
    workspace_id: str = ""
    branch: str = ""
    host: str = "orca"  # "orca" | "t3" | "codex"


@dataclass
class SessionDocument:
    """Normalized session ready for sanitization and rendering."""

    session_id: str
    provider: str
    title: str
    source: str
    created_at: int = 0
    updated_at: int = 0
    workspace_id: str = ""
    branch: str = ""
    host: str = "orca"  # "orca" | "t3" | "codex"
    app: str = "Orca"  # app name shown on the page ("Orca" | "T3 Code")
    items: list[ChatItem] = field(default_factory=list)
    assets: list[AssetRef] = field(default_factory=list)
    visuals: list[VisualRef] = field(default_factory=list)


@dataclass
class RedactionReport:
    """Summary of secrets and local paths scrubbed prior to export."""

    enabled: bool = True
    counts: dict[str, int] = field(default_factory=dict)
    stripped_system_wrappers: int = 0
    stripped_trailing_turns: int = 0

    @property
    def total_redactions(self) -> int:
        return sum(self.counts.values())

    def add(self, category: str, n: int = 1) -> None:
        if n > 0:
            self.counts[category] = self.counts.get(category, 0) + n

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "totalRedactions": self.total_redactions,
            "counts": dict(self.counts),
            "strippedSystemWrappers": self.stripped_system_wrappers,
            "strippedTrailingTurns": self.stripped_trailing_turns,
        }
