from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from offthehook.protocol.decisions import ControlDecision, DecisionAction
from offthehook.protocol.events import CanonicalEvent


class HoldItem(BaseModel):
    hold_id: str = Field(default_factory=lambda: f"hold_{uuid4().hex[:8]}")
    breakpoint_id: str
    event: CanonicalEvent
    matched_path: str | None = None
    # False if the call was paused because its effects cannot be observed, not because it hit the path.
    certain: bool = True
    paused_state: dict[str, Any] | None = None
    proposed_decision: ControlDecision
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class HoldResolution(BaseModel):
    action: Literal["resume", "step", "deny", "rewrite"] = "resume"
    reason: str | None = None
    rewritten_args: dict[str, Any] | None = None
    inject_hint: str | None = None


class HoldQueue:
    """Async hold queue that pauses synchronous hook calls until resolved by a UI/CLI."""

    def __init__(self, default_timeout_seconds: float = 240.0) -> None:
        self.default_timeout_seconds = default_timeout_seconds
        self._items: dict[str, HoldItem] = {}
        self._events: dict[str, asyncio.Event] = {}
        self._resolutions: dict[str, HoldResolution] = {}

    def pending(self) -> list[HoldItem]:
        return list(self._items.values())

    def resolve(self, hold_id: str, resolution: HoldResolution) -> bool:
        ev = self._events.get(hold_id)
        if ev is None:
            return False
        self._resolutions[hold_id] = resolution
        ev.set()
        return True

    async def hold(
        self,
        breakpoint_id: str,
        event: CanonicalEvent,
        proposed_decision: ControlDecision,
        on_created: Any = None,
        timeout_seconds: float | None = None,
        matched_path: str | None = None,
        paused_state: dict[str, Any] | None = None,
        certain: bool = True,
    ) -> tuple[ControlDecision, HoldResolution | None]:
        item = HoldItem(
            breakpoint_id=breakpoint_id,
            event=event,
            matched_path=matched_path,
            certain=certain,
            paused_state=paused_state,
            proposed_decision=proposed_decision,
        )
        waiter = asyncio.Event()
        self._items[item.hold_id] = item
        self._events[item.hold_id] = waiter

        if on_created is not None:
            res = on_created(item)
            if asyncio.iscoroutine(res):
                await res

        timeout = timeout_seconds if timeout_seconds is not None else self.default_timeout_seconds
        try:
            await asyncio.wait_for(waiter.wait(), timeout=None if timeout == math.inf else timeout)
            resolution = self._resolutions.pop(item.hold_id, HoldResolution(action="resume"))
        except asyncio.TimeoutError:
            # Degrade safely to native interactive confirmation before the harness kills the hook
            return (
                ControlDecision(
                    action=DecisionAction.FORCE_ASK,
                    reason=f"OffTheHook breakpoint '{breakpoint_id}' timed out; requesting native confirmation.",
                    violations=proposed_decision.violations,
                ),
                None,
            )
        finally:
            self._items.pop(item.hold_id, None)
            self._events.pop(item.hold_id, None)

        if resolution.action == "deny":
            return (
                ControlDecision(
                    action=DecisionAction.DENY,
                    reason=resolution.reason or "Denied at OffTheHook breakpoint.",
                    violations=proposed_decision.violations,
                ),
                resolution,
            )
        if resolution.action == "rewrite" and resolution.rewritten_args is not None:
            return (
                ControlDecision(
                    action=DecisionAction.REWRITE_ARGS,
                    reason=resolution.reason or "Rewritten at OffTheHook breakpoint.",
                    rewritten_args=resolution.rewritten_args,
                    violations=proposed_decision.violations,
                ),
                resolution,
            )
        return proposed_decision, resolution
