from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Callable

from offthehook.protocol.decisions import ControlDecision, DecisionAction, PolicyViolation
from offthehook.protocol.events import CanonicalEvent, EventType, ToolVerb
from offthehook.workspace.models import WorkspaceGraph
from offthehook.workspace.validators import check_links

if TYPE_CHECKING:
    from offthehook.engine.session import RunState

ALWAYS_ALLOWED_READS = {"AGENTS.md", "IDENTITY.md", "CLAUDE.md", "GEMINI.md", "CONTEXT.md"}


class BasePolicy(ABC):
    name: str = "base"

    @abstractmethod
    def evaluate(
        self,
        event: CanonicalEvent,
        state: RunState,
        graph: WorkspaceGraph,
    ) -> ControlDecision | None:
        """Return a ControlDecision or None if this policy has no opinion."""


class FunctionPolicy(BasePolicy):
    def __init__(
        self,
        name: str,
        fn: Callable[[CanonicalEvent, RunState, WorkspaceGraph], ControlDecision | None],
    ) -> None:
        self.name = name
        self._fn = fn

    def evaluate(self, event: CanonicalEvent, state: RunState, graph: WorkspaceGraph) -> ControlDecision | None:
        return self._fn(event, state, graph)


class ContractScopePolicy(BasePolicy):
    """Enforces active stage's CONTEXT.md ## Inputs and Do NOT load boundaries."""

    name = "contract_scope"

    def evaluate(self, event: CanonicalEvent, state: RunState, graph: WorkspaceGraph) -> ControlDecision | None:
        if event.event_type != EventType.PRE_TOOL or not event.tool or event.tool.verb != ToolVerb.READ_FILE:
            return None
        target = event.tool.target_path
        if not target or not state.active_stage:
            return None
        contract = graph.stages.get(state.active_stage)
        if contract is None:
            return None

        # Always permit catalog entry files, the active contract itself, or switching to another stage's CONTEXT.md
        if target in ALWAYS_ALLOWED_READS or target == contract.contract_path or target.endswith("/CONTEXT.md"):
            return None

        # Check explicit Do NOT load list first
        for forbidden in contract.do_not_load:
            if forbidden and (target == forbidden or target.startswith(forbidden.rstrip("/") + "/")):
                viol = PolicyViolation(
                    policy=self.name,
                    severity="error",
                    code="DO_NOT_LOAD_VIOLATION",
                    message=f"'{target}' is explicitly listed under 'Do NOT load' for stage '{state.active_stage}'.",
                    stage_id=state.active_stage,
                    target_path=target,
                )
                return ControlDecision.deny(viol.message, violations=[viol])

        # If contract declares explicit inputs, check whether target is in declared inputs or stage output/
        if contract.declared_inputs:
            allowed_prefixes = [f"{contract.stage_dir}/output/", f"{contract.stage_dir}/examples/"]
            in_declared = any(
                target == inp or (inp.endswith("/") and target.startswith(inp))
                for inp in contract.declared_inputs
            )
            in_stage_local = any(target.startswith(p) for p in allowed_prefixes)
            if not in_declared and not in_stage_local:
                viol = PolicyViolation(
                    policy=self.name,
                    severity="warning",
                    code="OUT_OF_CONTRACT_READ",
                    message=(
                        f"Read of '{target}' is not declared in '{contract.contract_path}' ## Inputs "
                        f"(active stage: {state.active_stage})."
                    ),
                    stage_id=state.active_stage,
                    target_path=target,
                )
                return ControlDecision.deny(viol.message, violations=[viol])

        return None


class FactoryGuardPolicy(BasePolicy):
    """Prevents mutating L3 Factory files (_shared/, _templates/, _meta/) during a Product run."""

    name = "factory_guard"

    def __init__(self, protected_prefixes: tuple[str, ...] = ("_shared/", "_templates/", "_meta/")) -> None:
        self.protected_prefixes = protected_prefixes

    def evaluate(self, event: CanonicalEvent, state: RunState, graph: WorkspaceGraph) -> ControlDecision | None:
        if event.event_type != EventType.PRE_TOOL or not event.tool:
            return None
        if event.tool.verb not in {ToolVerb.WRITE_FILE, ToolVerb.EDIT_FILE}:
            return None
        target = event.tool.target_path
        if not target:
            return None
        if any(target.startswith(p) for p in self.protected_prefixes):
            viol = PolicyViolation(
                policy=self.name,
                severity="error",
                code="FACTORY_MUTATION",
                message=f"ICM Factory path '{target}' must not change during an active run.",
                stage_id=state.active_stage,
                target_path=target,
            )
            return ControlDecision.deny(viol.message, violations=[viol])
        return None


class CheckGatePolicy(BasePolicy):
    """Prevents advancing to stage N+1 if stage N's check.md failed/missing, and gates Stop on failing checks."""

    name = "check_gate"

    def evaluate(self, event: CanonicalEvent, state: RunState, graph: WorkspaceGraph) -> ControlDecision | None:
        ordered_stages = sorted(graph.stages.keys())
        if not ordered_stages:
            return None

        # Gate advancing to a later stage when an earlier non-human stage failed or is missing check.md
        if event.event_type == EventType.PRE_TOOL and event.tool and event.tool.target_path:
            target_stage = graph.get_stage_for_path(event.tool.target_path)
            if target_stage and target_stage in ordered_stages:
                idx = ordered_stages.index(target_stage)
                if idx > 0:
                    prev_stage = ordered_stages[idx - 1]
                    prev_status = graph.stage_statuses.get(prev_stage)
                    if prev_status and prev_status.check.status == "fail":
                        viol = PolicyViolation(
                            policy=self.name,
                            severity="error",
                            code="PREVIOUS_STAGE_CHECK_FAILED",
                            message=(
                                f"Cannot enter stage '{target_stage}': previous stage '{prev_stage}' "
                                f"check failed ({prev_status.check.reason})."
                            ),
                            stage_id=target_stage,
                            target_path=event.tool.target_path,
                        )
                        return ControlDecision.deny(viol.message, violations=[viol])

        # Gate Stop if the active stage has a failing check.md
        if event.event_type == EventType.STOP and state.active_stage and not event.continuation_active:
            st = graph.stage_statuses.get(state.active_stage)
            if st and st.check.status == "fail":
                viol = PolicyViolation(
                    policy=self.name,
                    severity="error",
                    code="STAGE_CHECK_FAILED_ON_STOP",
                    message=f"Stage '{state.active_stage}' check.md failed: {st.check.reason}",
                    stage_id=state.active_stage,
                )
                return ControlDecision(
                    action=DecisionAction.FORCE_CONTINUE,
                    reason=f"Cannot finish yet — {viol.message}",
                    violations=[viol],
                )
        return None


class TokenBudgetPolicy(BasePolicy):
    """Tracks ICM's 8,000-token per-stage context ceiling."""

    name = "token_budget"

    def evaluate(self, event: CanonicalEvent, state: RunState, graph: WorkspaceGraph) -> ControlDecision | None:
        if event.event_type != EventType.PRE_TOOL or not event.tool or event.tool.verb != ToolVerb.READ_FILE:
            return None
        if state.stage_tokens_loaded <= state.token_budget:
            return None
        viol = PolicyViolation(
            policy=self.name,
            severity="warning",
            code="STAGE_TOKEN_BUDGET_EXCEEDED",
            message=(
                f"Stage '{state.active_stage or 'root'}' loaded {state.stage_tokens_loaded} tokens "
                f"(ICM budget: {state.token_budget})."
            ),
            stage_id=state.active_stage,
            target_path=event.tool.target_path,
        )
        return ControlDecision.allow(violations=[viol])


class AutoLinkCheckPolicy(BasePolicy):
    """Runs ICM link validation after markdown writes."""

    name = "auto_link_check"

    def evaluate(self, event: CanonicalEvent, state: RunState, graph: WorkspaceGraph) -> ControlDecision | None:
        if event.event_type != EventType.POST_TOOL or not event.tool:
            return None
        if event.tool.verb not in {ToolVerb.WRITE_FILE, ToolVerb.EDIT_FILE}:
            return None
        target = event.tool.target_path
        if not target or not target.endswith(".md"):
            return None
        broken = check_links(graph, source=target)
        if not broken:
            return None
        violations = [
            PolicyViolation(
                policy=self.name,
                severity="warning",
                code=issue.code,
                message=issue.message,
                stage_id=state.active_stage,
                target_path=target,
            )
            for issue in broken
        ]
        return ControlDecision.allow(violations=violations)


def default_policies() -> list[BasePolicy]:
    return [
        ContractScopePolicy(),
        FactoryGuardPolicy(),
        CheckGatePolicy(),
        TokenBudgetPolicy(),
        AutoLinkCheckPolicy(),
    ]
