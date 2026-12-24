"""Exports load on first use so the hook shim does not import the server stack."""

from importlib import import_module
from typing import Any

_EXPORTS = {
    "AntigravityAdapter": "offthehook.adapters",
    "AutoLinkCheckPolicy": "offthehook.engine",
    "BaseHarnessAdapter": "offthehook.adapters",
    "BasePolicy": "offthehook.engine",
    "Breakpoint": "offthehook.debugger",
    "BreakpointKind": "offthehook.debugger",
    "BreakpointManager": "offthehook.debugger",
    "CanonicalEvent": "offthehook.protocol",
    "CanonicalTool": "offthehook.protocol",
    "CheckGatePolicy": "offthehook.engine",
    "CheckVerdict": "offthehook.workspace",
    "ClaudeCodeAdapter": "offthehook.adapters",
    "CodexAdapter": "offthehook.adapters",
    "ContractScopePolicy": "offthehook.engine",
    "ControlDecision": "offthehook.protocol",
    "DecisionAction": "offthehook.protocol",
    "EdgeKind": "offthehook.workspace",
    "EnforcementMode": "offthehook.engine",
    "EventType": "offthehook.protocol",
    "FactoryGuardPolicy": "offthehook.engine",
    "FunctionPolicy": "offthehook.engine",
    "GraphProjection": "offthehook.viz",
    "HarnessName": "offthehook.protocol",
    "HarnessWireResponse": "offthehook.protocol",
    "HoldItem": "offthehook.debugger",
    "HoldQueue": "offthehook.debugger",
    "HoldResolution": "offthehook.debugger",
    "ICMEngine": "offthehook.engine",
    "ICMForm": "offthehook.workspace",
    "ICMLayer": "offthehook.workspace",
    "NodeKind": "offthehook.workspace",
    "PolicyViolation": "offthehook.protocol",
    "RecordedEntry": "offthehook.recorder",
    "ReplayEngine": "offthehook.recorder",
    "ReplaySnapshot": "offthehook.recorder",
    "RunComparison": "offthehook.recorder",
    "RunRecorder": "offthehook.recorder",
    "RunState": "offthehook.engine",
    "StageContract": "offthehook.workspace",
    "StageStatus": "offthehook.workspace",
    "TokenBudgetPolicy": "offthehook.engine",
    "TokenGauge": "offthehook.viz",
    "ToolVerb": "offthehook.protocol",
    "ValidationIssue": "offthehook.workspace",
    "VizEdge": "offthehook.viz",
    "VizNode": "offthehook.viz",
    "WalkTestReport": "offthehook.workspace",
    "WorkspaceEdge": "offthehook.workspace",
    "WorkspaceGraph": "offthehook.workspace",
    "WorkspaceNode": "offthehook.workspace",
    "build_projection": "offthehook.viz",
    "check_links": "offthehook.workspace",
    "check_quotes": "offthehook.workspace",
    "compare_runs": "offthehook.recorder",
    "create_app": "offthehook.server",
    "default_policies": "offthehook.engine",
    "generate_starlark_execpolicy": "offthehook.adapters",
    "get_adapter": "offthehook.adapters",
    "install_hooks": "offthehook.adapters",
    "parse_workspace": "offthehook.workspace",
    "run_walk_test": "offthehook.workspace",
    "to_dot": "offthehook.viz",
    "to_mermaid": "offthehook.viz",
    "uninstall_hooks": "offthehook.adapters",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(_EXPORTS[name]), name)
    globals()[name] = value
    return value
