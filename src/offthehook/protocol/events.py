from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


class HarnessName(str, Enum):
    ANTIGRAVITY = "antigravity"
    CLAUDE = "claude"
    CODEX = "codex"
    GENERIC = "generic"


class EventType(str, Enum):
    SESSION_START = "session_start"
    SESSION_END = "session_end"
    PRE_TURN = "pre_turn"
    POST_TURN = "post_turn"
    PRE_TOOL = "pre_tool"
    POST_TOOL = "post_tool"
    PERMISSION_REQUEST = "permission_request"
    STOP = "stop"
    SUBAGENT_START = "subagent_start"
    SUBAGENT_STOP = "subagent_stop"
    PRE_COMPACT = "pre_compact"
    FILE_ACCESS = "file_access"
    TRANSCRIPT_ENTRY = "transcript_entry"
    FS_CHANGE = "fs_change"
    BREAKPOINT_HIT = "breakpoint_hit"
    BREAKPOINT_RESOLVED = "breakpoint_resolved"


class ToolVerb(str, Enum):
    READ_FILE = "READ_FILE"
    WRITE_FILE = "WRITE_FILE"
    EDIT_FILE = "EDIT_FILE"
    RUN_CMD = "RUN_CMD"
    SEARCH = "SEARCH"
    OTHER = "OTHER"


class CanonicalTool(BaseModel):
    verb: ToolVerb = ToolVerb.OTHER
    raw_name: str = ""
    tool_call_id: str | None = None
    target_path: str | None = None
    command: str | None = None
    # Limits the harness documents for this tool: it only lists names, or it touches no files at all.
    # None makes no promise, so the call is treated as able to do anything its verb does not rule out.
    reach: Literal["names", "none"] | None = None
    # On a finished call these are the accesses that were observed. Before it, only a patch fills them.
    read_paths: list[str] = Field(default_factory=list)
    file_changes: dict[ToolVerb, list[str]] = Field(default_factory=dict)
    raw_args: dict[str, Any] = Field(default_factory=dict)
    output_preview: str | None = None
    output_chars: int | None = None
    error: str | None = None


class CanonicalEvent(BaseModel):
    event_id: str = Field(default_factory=lambda: uuid4().hex[:12])
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    harness: HarnessName = HarnessName.GENERIC
    event_type: EventType
    raw_event_name: str = ""
    session_id: str = "default"
    step_idx: int | None = None
    cwd: str | None = None
    transcript_path: str | None = None
    model_name: str | None = None
    prompt: str | None = None
    tool: CanonicalTool | None = None
    termination_reason: str | None = None
    continuation_active: bool = False
    raw_payload: dict[str, Any] = Field(default_factory=dict)

    def visited_paths(self) -> list[str]:
        """The files this event adds a visit to."""
        if self.tool is None:
            return []
        if self.event_type == EventType.FILE_ACCESS:
            paths = []  # A paused access counts when its call finishes, along with the call's others.
        else:
            paths = [self.tool.target_path] if self.tool.target_path else []
        if self.event_type in {EventType.POST_TOOL, EventType.FILE_ACCESS}:
            paths += self.tool.read_paths + [path for changed in self.tool.file_changes.values() for path in changed]
        return list(dict.fromkeys(paths))


def text_length(value: Any) -> int:
    """Characters of text in a tool's response, whatever structure the harness wraps it in."""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return sum(map(text_length, value.values()))
    if isinstance(value, (list, tuple)):
        return sum(map(text_length, value))
    return 0


def tool_output(payload: dict[str, Any]) -> Any:
    """What a finished call returned. An empty output is still an output; a failed call returns its error."""
    return next((payload[key] for key in ("tool_response", "tool_output", "error") if payload.get(key) is not None), None)
