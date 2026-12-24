"""Links observed file accesses to the tool calls that caused them."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

from offthehook.debugger.access import EDIT, READ, WRITE, Access, Evidence
from offthehook.protocol.events import CanonicalEvent, ToolVerb

HARNESS = "harness"  # In place of a process, for accesses by the harness itself.
HOOK = "hook"  # In place of a process, for a decision made before the call started.


def ticks_since_boot() -> int:
    """The current time on the clock that process start times use."""
    if not hasattr(time, "CLOCK_BOOTTIME"):
        return 0
    return int(time.clock_gettime(time.CLOCK_BOOTTIME) * os.sysconf("SC_CLK_TCK"))


@dataclass
class Call:
    """A tool call that is running, or a stand-in for activity outside of any call."""

    id: str
    event: CanonicalEvent | None = None
    tracer_id: str | None = None
    declared: Evidence = field(default_factory=Evidence)
    # Decisions made at a breakpoint during this call, by process. A call stops at each one once.
    decided: dict[tuple[str, str], bool] = field(default_factory=dict)
    reads: dict[str, None] = field(default_factory=dict)  # Ordered, without duplicates.
    changes: dict[str, set[ToolVerb]] = field(default_factory=dict)
    created: set[str] = field(default_factory=set)
    flagged: set[tuple[str, str | None]] = field(default_factory=set)
    denials: list[str] = field(default_factory=list)
    opened: int = field(default_factory=ticks_since_boot)

    def declares(self, path: str) -> Access | None:
        return next((access for access in self.declared.accesses if access.path == path and access.kind == "file"), None)

    def decision(self, breakpoint_id: str, root: str) -> bool | None:
        """What was decided at a breakpoint for this process, or None if it has not stopped there yet."""
        # Someone who let this call through has not agreed to what older processes do meanwhile.
        if root == HARNESS or int(root.rpartition(":")[2]) >= self.opened:
            if (answer := self.decided.get((breakpoint_id, HOOK))) is not None:
                return answer
        return self.decided.get((breakpoint_id, root))

    def observe(self, access: Access) -> None:
        if access.is_internal or access.kind != "file" or self.declares(access.path):
            return
        if READ in access.verbs:
            self.reads[access.path] = None
        if changes := access.verbs & {WRITE, EDIT}:
            if access.path not in self.changes and EDIT not in changes:
                self.created.add(access.path)
            self.changes.setdefault(access.path, set()).update(changes)


@dataclass(frozen=True)
class Observation:
    """What the supervisor reports about one suspended system call."""

    accesses: list[Access] | None  # None if the process does not let anyone see what it asked for.
    root: str | None  # The top process below the harness, or None for the harness itself.
    program: str = ""
    starting: bool = False  # The harness has hooks but its first turn has not begun.


class CallLedger:
    def __init__(self) -> None:
        self._open: dict[tuple[str, str], Call] = {}
        self._outside: dict[tuple[str, str], Call] = {}

    @staticmethod
    def _key(event: CanonicalEvent) -> tuple[str, str]:
        tool_id = event.tool.tool_call_id if event.tool else None
        return event.session_id, tool_id or event.event_id

    def open(self, call: Call) -> None:
        assert call.event is not None
        self._open[self._key(call.event)] = call

    def close(self, event: CanonicalEvent) -> Call | None:
        """End the call that a finished-tool event belongs to."""
        if event.tool is None:
            return None
        if event.tool.tool_call_id:
            return self._open.pop(self._key(event), None)
        # A harness that does not number its calls finishes them in the order in which it started them.
        for key, call in self._open.items():
            if key[0] == event.session_id and call.event and call.event.tool and call.event.tool.raw_name == event.tool.raw_name:
                return self._open.pop(key)
        return None

    def end_turn(self, event: CanonicalEvent) -> None:
        """Forget calls that were interrupted, which harnesses do not report as finished.

        Calls of subagents stay open, because those may outlive the turn of the main agent.
        """
        for key, call in list(self._open.items()):
            if key[0] == event.session_id and call.event and not call.event.raw_payload.get("agent_id"):
                del self._open[key]

    def drop_tracer(self, tracer_id: str) -> None:
        for calls in (self._open, self._outside):
            for key, call in list(calls.items()):
                if call.tracer_id == tracer_id:
                    del calls[key]

    def running(self, tracer_id: str) -> list[Call]:
        return [call for call in self._open.values() if call.tracer_id == tracer_id]

    def causes(self, tracer_id: str, seen: Observation) -> list[Call]:
        """Every call that may have caused an access.

        With parallel calls this can be more than one. An access is only let past a breakpoint that
        was already dealt with if that holds for all of them.
        """
        running = self.running(tracer_id)
        if running:
            if seen.root is None:  # The harness carries out its own file tools, and says on which path.
                for call in running:
                    if any(call.declares(access.path) for access in seen.accesses or []):
                        return [call]
            return running
        # Outside of calls, a process is the unit that stops once: a job left in the background, or a
        # program without hooks. For the latter's own process there is no unit, so each access stops.
        name = "startup" if seen.starting else seen.root
        if name is None:
            return [Call("program", tracer_id=tracer_id)]
        return [self._outside.setdefault((tracer_id, name), Call(name, tracer_id=tracer_id))]
