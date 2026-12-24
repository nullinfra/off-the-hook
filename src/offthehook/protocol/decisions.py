from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class DecisionAction(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"
    FORCE_ASK = "force_ask"
    REWRITE_ARGS = "rewrite_args"
    OVERWRITE_RESULT = "overwrite_result"
    INJECT_CONTEXT = "inject_context"
    FORCE_CONTINUE = "force_continue"
    TERMINATE = "terminate"


class PolicyViolation(BaseModel):
    policy: str
    severity: str = "error"  # "info" | "warning" | "error"
    code: str
    message: str
    stage_id: str | None = None
    target_path: str | None = None


class ControlDecision(BaseModel):
    action: DecisionAction = DecisionAction.ALLOW
    reason: str | None = None
    rewritten_args: dict[str, Any] | None = None
    overwritten_result: str | None = None
    injected_text: str | None = None
    ui_only_markdown: str | None = None
    permission_overrides: list[str] = Field(default_factory=list)
    violations: list[PolicyViolation] = Field(default_factory=list)

    @classmethod
    def allow(cls, violations: list[PolicyViolation] | None = None) -> ControlDecision:
        return cls(action=DecisionAction.ALLOW, violations=violations or [])

    @classmethod
    def deny(cls, reason: str, violations: list[PolicyViolation] | None = None) -> ControlDecision:
        return cls(action=DecisionAction.DENY, reason=reason, violations=violations or [])


class HarnessWireResponse(BaseModel):
    """Exact stdout/stderr/exit_code contract returned by a hook shim."""

    exit_code: int = 0
    stdout_json: dict[str, Any] = Field(default_factory=dict)
    stderr_text: str = ""
