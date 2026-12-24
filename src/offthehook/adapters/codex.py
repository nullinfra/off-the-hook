from __future__ import annotations

from pathlib import Path
from typing import Any

from offthehook.adapters.base import BaseHarnessAdapter, normalize_workspace_path
from offthehook.protocol.decisions import ControlDecision, DecisionAction, HarnessWireResponse
from offthehook.protocol.events import CanonicalEvent, CanonicalTool, EventType, HarnessName, ToolVerb, text_length, tool_output
from offthehook.workspace.models import WorkspaceGraph

_EVENT_MAP: dict[str, EventType] = {
    "SessionStart": EventType.SESSION_START,
    "SessionEnd": EventType.SESSION_END,
    "UserPromptSubmit": EventType.PRE_TURN,
    "PreModelRequest": EventType.PRE_TURN,
    "PostModelRequest": EventType.POST_TURN,
    "PreToolUse": EventType.PRE_TOOL,
    "PermissionRequest": EventType.PERMISSION_REQUEST,
    "PostToolUse": EventType.POST_TOOL,
    "Stop": EventType.STOP,
}

_TOOL_VERB_MAP: dict[str, ToolVerb] = {
    "read_file": ToolVerb.READ_FILE,
    "view_file": ToolVerb.READ_FILE,
    "write_file": ToolVerb.WRITE_FILE,
    "apply_patch": ToolVerb.EDIT_FILE,
    "edit_file": ToolVerb.EDIT_FILE,
    "bash": ToolVerb.RUN_CMD,
    "exec_command": ToolVerb.RUN_CMD,
    "shell_command": ToolVerb.RUN_CMD,
    "shell": ToolVerb.RUN_CMD,
    "local_shell": ToolVerb.RUN_CMD,
    "exec": ToolVerb.RUN_CMD,
    "list_dir": ToolVerb.SEARCH,
    "grep": ToolVerb.SEARCH,
}

_PATCH_ACTIONS = {
    "*** Add File": ToolVerb.WRITE_FILE,
    "*** Update File": ToolVerb.EDIT_FILE,
    "*** Delete File": ToolVerb.EDIT_FILE,
    "*** Move to": ToolVerb.WRITE_FILE,
}


def _patch_files(patch: str, workspace: Path | None, cwd: str | None) -> dict[ToolVerb, list[str]]:
    lines = patch.strip().splitlines()
    if not lines or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
        return {}
    changes: dict[ToolVerb, list[str]] = {}
    for line in lines[1:-1]:
        header, _, operand = line.partition(": ")
        action = _PATCH_ACTIONS.get(header)
        if action is None and header.startswith("*** ") and header != "*** End of File":
            return {}  # A header this version does not know. Claim nothing rather than leave a file out.
        if action and (path := normalize_workspace_path(operand, workspace, cwd)):
            paths = changes.setdefault(action, [])
            if path not in paths:
                paths.append(path)
    return changes


class CodexAdapter(BaseHarnessAdapter):
    """Adapter for OpenAI Codex CLI (.codex/hooks.json & Starlark execpolicy helper)."""

    name = HarnessName.CODEX

    def parse_event(
        self,
        raw_event_name: str,
        payload: dict[str, Any],
        workspace_root: Path | None = None,
    ) -> CanonicalEvent:
        ev_name = payload.get("hook_event_name") or raw_event_name
        ev_type = _EVENT_MAP.get(ev_name, EventType.PRE_TOOL)
        cwd = payload.get("cwd")
        ws = workspace_root or (Path(cwd) if cwd else None)

        tool: CanonicalTool | None = None
        tool_name = payload.get("tool_name")
        if tool_name:
            raw_args = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
            name = str(tool_name).lower()
            verb = _TOOL_VERB_MAP.get(name, ToolVerb.OTHER)
            raw_path = raw_args.get("path") or raw_args.get("file_path")
            cmd = raw_args.get("command") or raw_args.get("cmd")
            if isinstance(cmd, list) and len(cmd) == 3 and Path(str(cmd[0])).name in {"bash", "sh", "zsh"} and cmd[1] in {"-c", "-lc"}:
                cmd = str(cmd[2])
            if isinstance(cmd, list):
                cmd = " ".join(str(x) for x in cmd)
            patch = (cmd or raw_args.get("input") or raw_args.get("patch")) if name == "apply_patch" else None
            out_val = tool_output(payload)
            tool = CanonicalTool(
                verb=verb,
                raw_name=str(tool_name),
                tool_call_id=payload.get("tool_use_id") or payload.get("call_id") or payload.get("tool_call_id"),
                target_path=normalize_workspace_path(raw_path, ws, cwd),
                command=str(cmd) if cmd is not None else None,
                reach="names" if name == "list_dir" else None,
                file_changes=_patch_files(patch, ws, cwd) if isinstance(patch, str) else {},
                raw_args=raw_args,
                output_preview=str(out_val)[:2000] if out_val is not None else None,
                output_chars=text_length(out_val) if out_val is not None else None,
                error=payload.get("error") or None,
            )

        return CanonicalEvent(
            harness=HarnessName.CODEX,
            event_type=ev_type,
            raw_event_name=ev_name,
            session_id=str(payload.get("session_id") or payload.get("thread_id") or "default"),
            cwd=cwd,
            transcript_path=payload.get("transcript_path"),
            model_name=payload.get("model"),
            prompt=payload.get("prompt"),
            tool=tool,
            continuation_active=bool(payload.get("stop_hook_active", False)),
            raw_payload=payload,
        )

    def format_decision(
        self,
        event: CanonicalEvent,
        decision: ControlDecision,
    ) -> HarnessWireResponse:
        if event.event_type in {EventType.PRE_TOOL, EventType.PERMISSION_REQUEST}:
            if decision.action == DecisionAction.DENY:
                return HarnessWireResponse(
                    exit_code=2,
                    stderr_text=decision.reason or "Blocked by OffTheHook ICM policy.",
                    stdout_json={"decision": "deny", "reason": decision.reason or "Blocked by ICM policy."},
                )
            if decision.action in {DecisionAction.ASK, DecisionAction.FORCE_ASK}:
                return HarnessWireResponse(
                    exit_code=0,
                    stdout_json={"decision": "prompt", "reason": decision.reason or "Requires confirmation."},
                )
            if decision.action == DecisionAction.REWRITE_ARGS and decision.rewritten_args:
                return HarnessWireResponse(
                    exit_code=0,
                    stdout_json={"decision": "allow", "updatedInput": decision.rewritten_args},
                )
            return HarnessWireResponse(exit_code=0, stdout_json={"decision": "allow"})

        if event.event_type == EventType.STOP:
            if decision.action == DecisionAction.FORCE_CONTINUE and not event.continuation_active:
                return HarnessWireResponse(
                    exit_code=0,
                    stdout_json={"decision": "continue", "reason": decision.reason or "ICM check incomplete."},
                )
            return HarnessWireResponse(exit_code=0, stdout_json={"decision": "stop"})

        if decision.injected_text:
            return HarnessWireResponse(exit_code=0, stdout_json={"additionalContext": decision.injected_text})

        return HarnessWireResponse(exit_code=0, stdout_json={})


def generate_starlark_execpolicy(graph: WorkspaceGraph) -> str:
    """Generate a Codex Starlark execpolicy file that guards ICM Factory folders."""
    protected = sorted({p.split("/")[0] for p in graph.nodes if p.startswith(("_shared/", "_templates/", "_meta/"))})
    if not protected:
        protected = ["_shared", "_templates"]
    dirs_literal = ", ".join(f'"{d}"' for d in protected)
    return (
        "# Generated by OffTheHook — ICM Factory Protection for Codex CLI\n"
        f"PROTECTED_FACTORY_DIRS = [{dirs_literal}]\n\n"
        "def _touches_factory(cmd):\n"
        '    joined = " ".join(cmd)\n'
        "    for d in PROTECTED_FACTORY_DIRS:\n"
        "        if d in joined:\n"
        "            return True\n"
        "    return False\n\n"
        "general_rule(\n"
        "    predicate=lambda cmd: cmd[0] in [\"rm\", \"mv\", \"sed\", \"tee\"] and _touches_factory(cmd),\n"
        '    decision="prompt",\n'
        '    justification="Modifying ICM Factory directories requires explicit human approval.",\n'
        ")\n"
    )
