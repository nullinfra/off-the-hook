from __future__ import annotations

import asyncio
import math
import time
from enum import Enum
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

from pydantic import BaseModel, Field

from offthehook.debugger.access import EDIT, READ, SEARCH, WRITE, Access, Evidence, declared_evidence
from offthehook.debugger.breakpoints import BreakpointKind, BreakpointManager, Hit
from offthehook.debugger.hold_queue import HoldItem, HoldQueue, HoldResolution
from offthehook.engine.calls import HARNESS, HOOK, Call, CallLedger, Observation, ticks_since_boot
from offthehook.engine.policies import BasePolicy, FunctionPolicy, TokenBudgetPolicy, default_policies
from offthehook.protocol.decisions import ControlDecision, DecisionAction, PolicyViolation
from offthehook.protocol.events import CanonicalEvent, CanonicalTool, EventType, HarnessName, ToolVerb
from offthehook.recorder.store import RunRecorder
from offthehook.workspace.models import WorkspaceGraph
from offthehook.workspace.parser import estimate_tokens, parse_workspace


class EnforcementMode(str, Enum):
    OBSERVE = "observe"
    DEBUG = "debug"


class RunState(BaseModel):
    run_id: str
    workspace_root: str
    mode: EnforcementMode = EnforcementMode.OBSERVE
    active_stage: str | None = None
    step_count: int = 0
    token_budget: int = 8000
    loaded_files: list[str] = Field(default_factory=list)
    stage_tokens_loaded: int = 0
    node_visit_counts: dict[str, int] = Field(default_factory=dict)
    edge_traversal_counts: dict[str, int] = Field(default_factory=dict)
    violations: list[PolicyViolation] = Field(default_factory=list)
    pending_hints: list[str] = Field(default_factory=list)
    transcript_paths: list[str] = Field(default_factory=list)
    supervised: int = 0  # Harnesses whose file accesses are observed by a supervisor.


_BATCH_SECONDS = 0.05

_ACTION_PRIORITY: dict[DecisionAction, int] = {
    DecisionAction.ALLOW: 0,
    DecisionAction.INJECT_CONTEXT: 1,
    DecisionAction.OVERWRITE_RESULT: 2,
    DecisionAction.ASK: 3,
    DecisionAction.FORCE_ASK: 4,
    DecisionAction.REWRITE_ARGS: 5,
    DecisionAction.FORCE_CONTINUE: 6,
    DecisionAction.DENY: 7,
    DecisionAction.TERMINATE: 8,
}

Subscriber = Callable[[dict[str, Any]], Awaitable[None] | None]


class Tracer(Protocol):
    """A connected supervisor, as far as the engine is concerned."""

    id: str
    hooked: bool  # Whether a hook has arrived from the harness it supervises.
    prompted: bool  # Whether the harness has begun its first turn.

    async def sync(self, new_call: bool = False) -> None:
        """Send the current breakpoints and calls, and return once every later access is checked against
        them and every earlier one has been reported."""


class ICMEngine:
    """Live ICM traversal state machine, policy evaluator, debugger, and event broadcaster."""

    def __init__(
        self,
        workspace_root: str | Path,
        mode: EnforcementMode = EnforcementMode.OBSERVE,
        token_budget: int = 8000,
        policies: list[BasePolicy] | None = None,
        run_id: str | None = None,
        hold_timeout_seconds: float = 240.0,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.graph: WorkspaceGraph = parse_workspace(self.workspace_root)
        self.recorder = RunRecorder(self.workspace_root, run_id=run_id)
        self.state = RunState(
            run_id=self.recorder.run_id,
            workspace_root=str(self.workspace_root),
            mode=mode,
            token_budget=token_budget,
        )
        self.policies: list[BasePolicy] = policies if policies is not None else default_policies()
        self.breakpoints = BreakpointManager(self.workspace_root / ".offthehook" / "breakpoints.json")
        self.hold_queue = HoldQueue(default_timeout_seconds=hold_timeout_seconds)
        self.calls = CallLedger()
        self.tracers: dict[str, Tracer] = {}
        self._deciding: dict[tuple[str, ...], asyncio.Future[None]] = {}
        self._outside: dict[tuple[str, str], tuple[Call, Observation, list[Access]]] = {}
        self._outside_flush: asyncio.Task[None] | None = None
        self._outside_delay = _BATCH_SECONDS
        self._subscribers: list[Subscriber] = []

    @property
    def _stage_dirs(self) -> dict[str, str]:
        return {stage_id: stage.stage_dir for stage_id, stage in self.graph.stages.items()}

    async def sync_tracers(self) -> None:
        await asyncio.gather(*(tracer.sync() for tracer in list(self.tracers.values())))

    async def add_tracer(self, tracer: Tracer) -> None:
        self.tracers[tracer.id] = tracer
        self.state.supervised = len(self.tracers)
        await self._broadcast({"type": "state", "state": self.state.model_dump(mode="json")})

    async def remove_tracer(self, tracer_id: str) -> None:
        self.tracers.pop(tracer_id, None)
        self.calls.drop_tracer(tracer_id)
        self.state.supervised = len(self.tracers)
        await self._broadcast({"type": "state", "state": self.state.model_dump(mode="json")})

    def refresh_workspace(self) -> WorkspaceGraph:
        self.graph = parse_workspace(self.workspace_root)
        return self.graph

    def add_policy(self, policy: BasePolicy) -> None:
        self.policies.append(policy)

    def on(
        self,
        name: str,
    ) -> Callable[
        [Callable[[CanonicalEvent, RunState, WorkspaceGraph], ControlDecision | None]],
        Callable[[CanonicalEvent, RunState, WorkspaceGraph], ControlDecision | None],
    ]:
        """Decorator to register a custom Python policy function."""

        def _decorator(
            fn: Callable[[CanonicalEvent, RunState, WorkspaceGraph], ControlDecision | None],
        ) -> Callable[[CanonicalEvent, RunState, WorkspaceGraph], ControlDecision | None]:
            self.policies.append(FunctionPolicy(name=name, fn=fn))
            return fn

        return _decorator

    def queue_hint(self, hint: str) -> None:
        self.state.pending_hints.append(hint)

    def subscribe(self, cb: Subscriber) -> Callable[[], None]:
        self._subscribers.append(cb)

        def _unsub() -> None:
            if cb in self._subscribers:
                self._subscribers.remove(cb)

        return _unsub

    async def _broadcast(self, message: dict[str, Any]) -> None:
        for cb in list(self._subscribers):
            try:
                res = cb(message)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                continue

    def _estimate_file_tokens(self, rel_path: str) -> int:
        node = self.graph.nodes.get(rel_path)
        if node is not None:
            return node.estimated_tokens
        full = self.workspace_root / rel_path
        if full.is_file():
            try:
                return estimate_tokens(full.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                return 0
        return 0

    def _enter_stage(self, stage_id: str) -> None:
        self.state.active_stage = stage_id
        self.state.loaded_files = []
        self.state.stage_tokens_loaded = 0

    def _contract_stage(self, paths: list[str]) -> str | None:
        """The stage whose contract is among these files. Reading several contracts enters none of them."""
        stages = {stage for path in paths if path.endswith("/CONTEXT.md") and (stage := self.graph.get_stage_for_path(path))}
        return stages.pop() if len(stages) == 1 else None

    def _load(self, paths: list[str], limit: int | None = None) -> None:
        """Count files towards the stage's context, at most `limit` tokens for all of them."""
        loaded = set(self.state.loaded_files)
        new = [path for path in dict.fromkeys(paths) if path not in loaded]
        tokens = sum(self._estimate_file_tokens(path) for path in new)
        self.state.loaded_files += new
        self.state.stage_tokens_loaded += tokens if limit is None else min(tokens, limit)

    def _update_state(self, event: CanonicalEvent) -> None:
        self.state.step_count += 1

        if event.transcript_path and event.transcript_path not in self.state.transcript_paths:
            self.state.transcript_paths.append(event.transcript_path)

        tool = event.tool
        if tool is None:
            return
        reads: list[str] = []
        limit = None
        if event.event_type == EventType.FILE_ACCESS:
            reads = tool.read_paths
        elif event.event_type == EventType.POST_TOOL:
            # A command can read far more than it shows. Only its output reaches the model.
            reads = tool.read_paths
            limit = None if tool.output_chars is None else tool.output_chars // 4
        elif tool.verb == ToolVerb.READ_FILE and tool.target_path and event.event_type == EventType.PRE_TOOL:
            reads = [tool.target_path]
        stage_id = self._contract_stage(reads)
        if stage_id and stage_id != self.state.active_stage:
            self._enter_stage(stage_id)
        self._load(reads, limit)

        stage = self.graph.stages.get(self.state.active_stage or "")
        for target in event.visited_paths():
            self.state.node_visit_counts[target] = self.state.node_visit_counts.get(target, 0) + 1
            if stage:  # Edge traversals from the active stage's contract.
                edge_key = f"{stage.contract_path}->{target}"
                self.state.edge_traversal_counts[edge_key] = self.state.edge_traversal_counts.get(edge_key, 0) + 1

    def _evaluate_policies(self, event: CanonicalEvent) -> ControlDecision:
        combined_violations: list[PolicyViolation] = []
        best: ControlDecision = ControlDecision.allow()

        for policy in self.policies:
            res = policy.evaluate(event, self.state, self.graph)
            if res is None:
                continue
            combined_violations.extend(res.violations)
            if _ACTION_PRIORITY[res.action] > _ACTION_PRIORITY[best.action]:
                best = res

        best.violations = combined_violations

        # In OBSERVE mode, never block the agent — record violations for visualization only
        if self.state.mode == EnforcementMode.OBSERVE and best.action in {
            DecisionAction.DENY,
            DecisionAction.FORCE_CONTINUE,
            DecisionAction.TERMINATE,
        }:
            best = ControlDecision.allow(violations=combined_violations)

        # Inject any UI-queued steering hints on PRE_TURN
        if event.event_type == EventType.PRE_TURN and self.state.pending_hints and best.action == DecisionAction.ALLOW:
            hint_text = "\n".join(self.state.pending_hints)
            self.state.pending_hints.clear()
            best = ControlDecision(
                action=DecisionAction.INJECT_CONTEXT,
                injected_text=hint_text,
                violations=combined_violations,
            )

        return best

    def _judge(self, event: CanonicalEvent, call: Call, accesses: list[Access]) -> list[PolicyViolation]:
        """Policy violations by what a program did, as opposed to a file tool the policies judge directly.

        These are reported and not blocked. A script that opens a file has not put it into the model's
        context, so refusing it would break legitimate tools.
        """
        reads = [access.path for access in accesses if READ in access.verbs and access.kind == "file"]
        stage = self._contract_stage([*call.reads, *reads]) or self.state.active_stage
        state = self.state.model_copy(update={"active_stage": stage})
        found: list[PolicyViolation] = []
        for access in accesses:
            if access.is_internal or access.kind != "file":
                continue
            probes = [(EventType.PRE_TOOL, READ)] if READ in access.verbs and access.path not in call.created else []
            if access.verbs & {WRITE, EDIT}:
                probes += [(EventType.PRE_TOOL, EDIT), (EventType.POST_TOOL, EDIT)]
            for phase, verb in probes:
                tool = CanonicalTool(verb=verb, raw_name=event.tool.raw_name if event.tool else "", target_path=access.path)
                probe = event.model_copy(update={"event_type": phase, "tool": tool})
                for policy in self.policies:
                    if isinstance(policy, TokenBudgetPolicy):
                        continue  # Depends on the output, which is only known when the call finishes.
                    result = policy.evaluate(probe, state, self.graph)
                    for violation in result.violations if result else []:
                        if (violation.code, violation.target_path) not in call.flagged:
                            found.append(violation.model_copy(update={"message": f"Observed, not blocked: {violation.message}"}))
        return list({(v.code, v.target_path): v for v in found}.values())

    def _flag(self, call: Call, violations: list[PolicyViolation]) -> None:
        call.flagged.update((violation.code, violation.target_path) for violation in violations)
        self.state.violations.extend(violations)

    async def _hold(
        self,
        hit: Hit,
        event: CanonicalEvent,
        decision: ControlDecision,
        call: Call | None = None,
        timeout_seconds: float | None = None,
    ) -> tuple[ControlDecision, HoldResolution | None]:
        """Pause until someone answers in a UI."""
        paused = self.state.model_copy(deep=True)
        if call:
            paused.loaded_files = list(dict.fromkeys([*paused.loaded_files, *call.reads]))
        hold_id = ""

        async def _notify_hit(item: HoldItem) -> None:
            nonlocal hold_id
            hold_id = item.hold_id
            state = self.state.model_dump(mode="json")
            await self._broadcast({"type": "breakpoint_hit", "hold": item.model_dump(mode="json"), "state": state})

        try:
            decision, resolution = await self.hold_queue.hold(
                breakpoint_id=hit.breakpoint.id,
                event=event,
                proposed_decision=decision,
                on_created=_notify_hit,
                timeout_seconds=timeout_seconds,
                matched_path=hit.path,
                paused_state=paused.model_dump(mode="json"),
                certain=hit.certain,
            )
        except asyncio.CancelledError:  # The paused process was killed.
            await asyncio.shield(self._broadcast({"type": "hold_closed", "hold_id": hold_id}))
            raise
        if resolution is not None:
            if resolution.action == "step":
                self.breakpoints.arm_step_next()
            if resolution.inject_hint:
                self.queue_hint(resolution.inject_hint)
            await self._broadcast(
                {
                    "type": "breakpoint_resolved",
                    "breakpoint_id": hit.breakpoint.id,
                    "resolution": resolution.model_dump(mode="json"),
                }
            )
        return decision, resolution

    async def _record(self, event: CanonicalEvent, decision: ControlDecision, snapshot: str | None = None) -> None:
        entry = self.recorder.record(
            event=event,
            decision=decision,
            active_stage=self.state.active_stage,
            stage_tokens_loaded=self.state.stage_tokens_loaded,
            loaded_files=list(self.state.loaded_files),
            snapshot_rel_path=snapshot,
        )
        await self._broadcast(
            {"type": "event", "entry": entry.model_dump(mode="json"), "state": self.state.model_dump(mode="json")}
        )

    def _attach_observations(self, event: CanonicalEvent, call: Call) -> list[Access]:
        """Put what a call was seen doing on its event, and return the same as accesses."""
        assert event.tool is not None
        # What a call reads back from a file it made itself is not input. This also leaves out files that
        # came and went, such as the temporary copy behind a safe save.
        reads = [Access(path, frozenset({READ})) for path in call.reads if path not in call.created]
        changes = [
            Access(path, frozenset({WRITE} if path in call.created else verbs))
            for path, verbs in call.changes.items()
            if path not in call.created or (self.workspace_root / path).exists()
        ]
        event.tool.read_paths = [access.path for access in reads]
        listed = {path for paths in event.tool.file_changes.values() for path in paths}
        for access in changes:
            if access.path not in listed:
                event.tool.file_changes.setdefault(_main_verb(access.verbs), []).append(access.path)
        return reads + changes

    async def handle_event(self, event: CanonicalEvent, tracer_id: str | None = None) -> ControlDecision:
        """Judge one hook. `tracer_id` names the supervisor of the harness that sent it, if there is one."""
        tracer = self.tracers.get(tracer_id) if tracer_id else None
        if tracer:
            tracer.hooked = True
            tracer.prompted = tracer.prompted or event.event_type != EventType.SESSION_START
            await self._flush_outside()

        finished: Call | None = None
        observed: list[Access] = []
        snapshot: str | None = None
        if event.event_type == EventType.POST_TOOL and event.tool:
            if tracer:
                await tracer.sync()  # The last accesses may still be on their way.
            finished = self.calls.close(event)
            if finished:
                observed = self._attach_observations(event, finished)
            changed = [path for paths in event.tool.file_changes.values() for path in paths]
            if event.tool.verb in {WRITE, EDIT} and event.tool.target_path:
                changed.insert(0, event.tool.target_path)
            if changed:  # Keeps statuses, checks and links current.
                snapshot = changed[0]
                self.refresh_workspace()
        elif event.event_type in {EventType.STOP, EventType.SESSION_END}:
            self.calls.end_turn(event)

        self._update_state(event)
        decision = self._evaluate_policies(event)
        self.state.violations.extend(decision.violations)
        if finished:
            violations = self._judge(event, finished, observed)
            self._flag(finished, violations)
            if finished.reads:
                violations += self._budget_violation(event)
            decision.violations += violations
            if finished.denials and decision.injected_text is None:
                decision.injected_text = "\n".join(finished.denials)

        before_tool = event.event_type == EventType.PRE_TOOL and event.tool is not None
        evidence = declared_evidence(event, self.workspace_root, tracer is not None) if before_tool else Evidence()
        call = Call(event.tool.tool_call_id or event.event_id, event, tracer_id, evidence) if before_tool else None
        hits = self.breakpoints.hits(
            event, evidence, decision, self.workspace_root, self._stage_dirs, call.id if call else None
        )
        if hits:
            self.breakpoints.spend(hits)
            decision, _ = await self._hold(hits[0], event, decision)
            if call:
                call.decided = {(hit.breakpoint.id, HOOK): True for hit in hits}

        if call and decision.action not in {DecisionAction.DENY, DecisionAction.TERMINATE}:
            self.breakpoints.enter_stages(evidence.accesses, self._stage_dirs, call.id)
            if tracer and tracer.id in self.tracers:
                call.opened = ticks_since_boot()  # Time spent paused does not count.
                self.calls.open(call)
        if tracer:
            await tracer.sync(new_call=before_tool)

        await self._record(event, decision, snapshot)
        return decision

    def _budget_violation(self, event: CanonicalEvent) -> list[PolicyViolation]:
        probe = event.model_copy(update={"event_type": EventType.PRE_TOOL, "tool": CanonicalTool(verb=READ)})
        results = [p.evaluate(probe, self.state, self.graph) for p in self.policies if isinstance(p, TokenBudgetPolicy)]
        found = [violation for result in results if result for violation in result.violations]
        self.state.violations.extend(found)
        return found

    # --- Accesses reported by a supervisor ---

    def _access_event(self, call: Call, seen: Observation, accesses: list[Access]) -> CanonicalEvent:
        origin = call.event
        verbs = accesses[0].verbs if accesses else frozenset({ToolVerb.RUN_CMD})
        return CanonicalEvent(
            harness=origin.harness if origin else HarnessName.GENERIC,
            event_type=EventType.FILE_ACCESS,
            raw_event_name="file access",
            session_id=origin.session_id if origin else "default",
            cwd=origin.cwd if origin else None,
            tool=CanonicalTool(
                verb=_main_verb(verbs),
                raw_name=origin.tool.raw_name if origin and origin.tool else seen.program,
                tool_call_id=origin.tool.tool_call_id if origin and origin.tool else None,
                target_path=accesses[0].path if accesses else None,
                command=origin.tool.command if origin and origin.tool else None,
                raw_args=origin.tool.raw_args if origin and origin.tool else {},
            ),
            raw_payload={"program": seen.program},
        )

    def _note_outside(self, tracer_id: str, call: Call, seen: Observation, accesses: list[Access]) -> None:
        """Collect accesses that belong to no tool call, since no finished call will list them.

        They reach the trace in batches, because a program can easily touch thousands of files.
        """
        self._outside.setdefault((tracer_id, call.id), (call, seen, []))[2].extend(accesses)
        if self._outside_flush is None or self._outside_flush.done():
            self._outside_flush = asyncio.create_task(self._flush_outside(wait=True))

    async def _flush_outside(self, wait: bool = False) -> None:
        while self._outside:
            if wait:
                await asyncio.sleep(self._outside_delay)
            if not self._outside:
                return  # A hook that arrived in the meantime has done it.
            started = time.monotonic()
            call, seen, accesses = self._outside.pop(next(iter(self._outside)))
            batch = Call(call.id, created=call.created)
            for access in accesses:
                batch.observe(access)
            if not batch.reads and not batch.changes:
                continue
            event = self._access_event(call, seen, accesses)
            judged = self._attach_observations(event, batch)
            if batch.changes:
                self.refresh_workspace()
            self._update_state(event)
            violations = self._judge(event, call, judged)
            self._flag(call, violations)
            await self._record(event, ControlDecision.allow(violations=violations))
            # Reading a large workspace again takes time. Leave most of it for answering programs.
            self._outside_delay = max(_BATCH_SECONDS, min(5.0, 5 * (time.monotonic() - started)))

    async def handle_observations(self, tracer_id: str, items: list[Observation]) -> None:
        """Take note of accesses that no breakpoint is concerned with."""
        tracer = self.tracers.get(tracer_id)
        if tracer is None:
            return
        for seen in items:
            accesses = seen.accesses or []
            call = self.calls.causes(tracer.id, seen)[-1]
            self.breakpoints.enter_stages(accesses, self._stage_dirs, call.id)
            if call.event is None:
                self._note_outside(tracer.id, call, seen, accesses)
            for access in accesses:
                call.observe(access)

    async def handle_access(self, tracer_id: str, seen: Observation) -> bool:
        """Decide whether a suspended access may go ahead, pausing it for as long as that takes."""
        root = seen.root or HARNESS
        held = False
        while (tracer := self.tracers.get(tracer_id)) is not None:
            causes = self.calls.causes(tracer.id, seen)
            call = causes[-1]
            accesses = [
                # The hook has judged what a file tool does to its own path, including how it does it.
                (call.declares(access.path) or access) if seen.root is None else access
                for access in seen.accesses or []
            ]
            # The harness reports its command tools itself. Only an unfamiliar tool can hide a command.
            if tracer.prompted and not any(c.event and c.event.tool and c.event.tool.verb == ToolVerb.OTHER for c in causes):
                accesses = [Access(a.path, a.verbs - {ToolVerb.RUN_CMD}, a.kind, a.recursive) for a in accesses]
                accesses = [access for access in accesses if access.verbs]
            event = self._access_event(call, seen, accesses)
            decision = ControlDecision.allow(violations=self._judge(event, call, accesses))
            evidence = Evidence(accesses, complete=seen.accesses is not None)
            hits = [] if held and call.id == "program" else self.breakpoints.hits(
                event, evidence, decision, self.workspace_root, self._stage_dirs, call.id
            )
            if seen.starting:
                hits = [hit for hit in hits if hit.breakpoint.kind != BreakpointKind.TOOL_VERB]
            answers = [[cause.decision(hit.breakpoint.id, root) for cause in causes] for hit in hits]
            if any(False in answer for answer in answers):
                return False
            undecided = [hit for hit, answer in zip(hits, answers) if None in answer]
            if not undecided:
                self.breakpoints.enter_stages(accesses, self._stage_dirs, call.id)
                if call.event is None and not seen.starting:
                    self._note_outside(tracer.id, call, seen, accesses)
                for access in accesses:
                    call.observe(access)
                return True

            # Threads of one program often arrive together. They wait for the same answer.
            key = (tracer_id, root, undecided[0].breakpoint.id, *(cause.id for cause in causes))
            if key in self._deciding:
                await asyncio.wait([self._deciding[key]])
                continue
            self._deciding[key] = asyncio.get_running_loop().create_future()
            try:
                self.breakpoints.spend(undecided)
                decision, _ = await self._hold(undecided[0], event, decision, call, timeout_seconds=math.inf)
                allowed = decision.action != DecisionAction.DENY
                for cause in causes:
                    cause.decided.update({(hit.breakpoint.id, root): allowed for hit in undecided})
                held = True
                self._flag(call, decision.violations)
                self._update_state(event)
                await self._record(event, decision)
                if not allowed:
                    where = undecided[0].path or "a file"
                    call.denials.append(f"The user denied access to {where} at a breakpoint. {decision.reason or ''}".strip())
                    return False
            finally:
                self._deciding.pop(key).set_result(None)
        return True  # The supervisor is gone, and its processes were released.


def _main_verb(verbs: frozenset[ToolVerb]) -> ToolVerb:
    """The verb to show for an access that has several effects."""
    return next((verb for verb in (EDIT, WRITE, READ, SEARCH) if verb in verbs), ToolVerb.RUN_CMD)
