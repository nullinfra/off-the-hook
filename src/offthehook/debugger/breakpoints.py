from __future__ import annotations

import fnmatch
import json
import logging
from enum import Enum
from pathlib import Path
from typing import NamedTuple, Self
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from offthehook.debugger.access import CONTENT, Access, Evidence, escape
from offthehook.protocol.decisions import ControlDecision
from offthehook.protocol.events import CanonicalEvent, EventType, ToolVerb


logger = logging.getLogger(__name__)


class BreakpointKind(str, Enum):
    STAGE_ENTER = "stage_enter"
    VIOLATION = "violation"
    TOOL_VERB = "tool_verb"
    PATH_GLOB = "path_glob"
    PATH_TOOL_VERB = "path_tool_verb"
    STOP = "stop"
    STEP_NEXT = "step_next"
    NEXT_HOOK = "next_hook"


class BreakpointSpec(BaseModel):
    kind: BreakpointKind
    value: str = ""
    one_shot: bool = False
    exact_stage: bool = False
    tool_verb: ToolVerb | None = None

    @model_validator(mode="after")
    def validate_path_tool_verb(self) -> Self:
        if self.kind == BreakpointKind.PATH_TOOL_VERB and (not self.value or self.tool_verb is None):
            raise ValueError("A path and tool verb are required for a path tool breakpoint.")
        return self


class Breakpoint(BreakpointSpec):
    id: str = Field(default_factory=lambda: f"bp_{uuid4().hex[:8]}")
    enabled: bool = True

    def concerns(self, access: Access, workspace: Path | None = None) -> str | None:
        """The path at which this breakpoint stops an access, or None. For breakpoints on files and verbs."""
        if self.kind == BreakpointKind.TOOL_VERB:
            verbs = access.verbs & {ToolVerb.RUN_CMD} if access.is_internal else access.verbs
            return access.path if self.value.upper() in {verb.value for verb in verbs} else None
        if self.kind == BreakpointKind.PATH_GLOB:
            return access.match(self.value, root=workspace)
        if self.kind == BreakpointKind.PATH_TOOL_VERB:
            return access.match(self.value, self.tool_verb, root=workspace)
        return None

    def could_concern(self, verb: ToolVerb) -> bool:
        """Whether a call with unknown effects might run into this breakpoint."""
        if self.kind == BreakpointKind.TOOL_VERB:
            # The harness says what a command tool is, so only an unfamiliar tool may secretly be one.
            return self.value.upper() in {v.value for v in CONTENT | {ToolVerb.SEARCH}} or (
                self.value.upper() == ToolVerb.RUN_CMD.value and verb == ToolVerb.OTHER
            )
        return self.kind in {
            BreakpointKind.PATH_GLOB,
            BreakpointKind.PATH_TOOL_VERB,
            BreakpointKind.STAGE_ENTER,
            BreakpointKind.VIOLATION,
        }


class Hit(NamedTuple):
    breakpoint: Breakpoint
    path: str | None
    certain: bool = True  # False if the call only might reach the breakpoint and nobody could tell.


class BreakpointManager:
    def __init__(self, store: Path | None = None) -> None:
        self._breakpoints: dict[str, Breakpoint] = {}
        self._stage_call: str | None = None
        self._call_stages: set[str] = set()
        self._previous_stages: set[str] = set()
        self._store = store
        if store and store.is_file():
            try:
                for item in json.loads(store.read_text(encoding="utf-8")):
                    bp = Breakpoint.model_validate(item)
                    self._breakpoints[bp.id] = bp
            except (OSError, ValueError, TypeError):
                logger.warning("Could not load breakpoints from %s", store, exc_info=True)

    def _save(self) -> None:
        """Keep breakpoints across daemon restarts. One-shot pauses are not kept."""
        if self._store is None:
            return
        try:
            self._store.parent.mkdir(parents=True, exist_ok=True)
            items = [bp.model_dump(mode="json") for bp in self._breakpoints.values() if not bp.one_shot]
            self._store.write_text(json.dumps(items, indent=2), encoding="utf-8")
        except OSError:
            logger.warning("Could not save breakpoints to %s", self._store, exc_info=True)

    def add(self, bp: Breakpoint) -> Breakpoint:
        if bp.kind == BreakpointKind.NEXT_HOOK:
            armed = next((item for item in self._breakpoints.values() if item.kind == bp.kind and item.enabled), None)
            if armed:
                return armed
            bp.one_shot = True
        self._breakpoints[bp.id] = bp
        self._save()
        return bp

    def remove(self, bp_id: str) -> bool:
        removed = self._breakpoints.pop(bp_id, None) is not None
        if removed:
            self._save()
        return removed

    def list(self) -> list[Breakpoint]:
        return list(self._breakpoints.values())

    def has(self, kind: BreakpointKind) -> bool:
        return any(bp.enabled and bp.kind == kind for bp in self._breakpoints.values())

    def arm_step_next(self) -> Breakpoint:
        return self.add(Breakpoint(kind=BreakpointKind.STEP_NEXT, one_shot=True))

    def hits(
        self,
        event: CanonicalEvent,
        evidence: Evidence,
        decision: ControlDecision | None = None,
        workspace: Path | None = None,
        stage_dirs: dict[str, str] | None = None,
        call_id: str | None = None,
    ) -> list[Hit]:
        """Every breakpoint this event stops at, proven matches first.

        Used both for hooks and for single file accesses the supervisor reports.
        """
        tool = event.tool
        before_tool = tool is not None and event.event_type == EventType.PRE_TOOL
        acts = before_tool or event.event_type == EventType.FILE_ACCESS
        accesses = evidence.accesses if acts else []
        entered = self._entered(accesses, stage_dirs or {}, call_id or event.event_id)

        found: list[Hit] = []
        for bp in self._breakpoints.values():
            if not bp.enabled:
                continue
            certain = False
            path = tool.target_path if tool else None
            if bp.kind == BreakpointKind.STEP_NEXT:
                certain = event.event_type in {EventType.PRE_TOOL, EventType.STOP}
            elif bp.kind == BreakpointKind.NEXT_HOOK:
                certain = event.event_type in {EventType.PRE_TURN, EventType.PRE_TOOL, EventType.STOP}
            elif bp.kind == BreakpointKind.STOP:
                certain = event.event_type == EventType.STOP
            elif bp.kind == BreakpointKind.VIOLATION and decision and decision.violations:
                certain = True
                path = decision.violations[0].target_path or path
            elif bp.kind == BreakpointKind.TOOL_VERB and before_tool and tool.verb.value == bp.value.upper():
                certain = True
            elif bp.kind == BreakpointKind.STAGE_ENTER:
                path = next((path for stage, path in entered.items() if _matches_stage(bp, stage)), None)
                certain = path is not None
            else:
                path = next((p for access in accesses if (p := bp.concerns(access, workspace)) is not None), None)
                certain = path is not None

            if certain:
                found.append(Hit(bp, path))
            elif acts and not evidence.complete and bp.could_concern(tool.verb):
                found.append(Hit(bp, None, certain=False))
        # "Pause on next hook" is a fallback, so a breakpoint with a location is reported ahead of it.
        return sorted(found, key=lambda hit: (not hit.certain, hit.breakpoint.kind == BreakpointKind.NEXT_HOOK))

    def spend(self, hits: list[Hit]) -> None:
        """Remove the one-shot breakpoints among these hits."""
        for hit in hits:
            if hit.breakpoint.one_shot:
                self._breakpoints.pop(hit.breakpoint.id, None)

    @staticmethod
    def _stages(accesses: list[Access], stage_dirs: dict[str, str]) -> dict[str, str]:
        """The stages whose files are read or written, each with the first such path."""
        touched: dict[str, str] = {}
        for access in accesses:
            if access.is_internal or not access.verbs & CONTENT:
                continue  # Seeing that a file exists is not entering its stage.
            for stage_id, directory in stage_dirs.items():
                if stage_id not in touched and (path := access.match(f"{escape(directory)}/*")) is not None:
                    touched[stage_id] = path
        return touched

    def _entered(self, accesses: list[Access], stage_dirs: dict[str, str], call_id: str) -> dict[str, str]:
        """Stages that neither this call nor the last one to work in a stage was in."""
        inside = self._call_stages if call_id != self._stage_call else self._call_stages | self._previous_stages
        return {stage: path for stage, path in self._stages(accesses, stage_dirs).items() if stage not in inside}

    def enter_stages(self, accesses: list[Access], stage_dirs: dict[str, str], call_id: str) -> None:
        """Record accesses that went ahead. Kept apart from `hits`, so a denied entry can be tried again."""
        touched = self._stages(accesses, stage_dirs)
        if touched and call_id != self._stage_call:
            self._stage_call = call_id
            self._previous_stages, self._call_stages = self._call_stages, set()
        self._call_stages.update(touched)


def _matches_stage(breakpoint: Breakpoint, stage: str) -> bool:
    if breakpoint.exact_stage:
        return breakpoint.value == stage
    return not breakpoint.value or breakpoint.value in stage or fnmatch.fnmatch(stage, breakpoint.value)
