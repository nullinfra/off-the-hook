from __future__ import annotations

from pathlib import Path
from typing import Any

from offthehook.adapters.base import BaseHarnessAdapter, normalize_workspace_path
from offthehook.protocol.decisions import ControlDecision, DecisionAction, HarnessWireResponse
from offthehook.protocol.events import CanonicalEvent, CanonicalTool, EventType, HarnessName, ToolVerb, text_length, tool_output

_EVENT_MAP: dict[str, EventType] = {
    "SessionStart": EventType.SESSION_START,
    "SessionEnd": EventType.SESSION_END,
    "UserPromptSubmit": EventType.PRE_TURN,
    "PreToolUse": EventType.PRE_TOOL,
    "PermissionRequest": EventType.PERMISSION_REQUEST,
    "PostToolUse": EventType.POST_TOOL,
    "PostToolUseFailure": EventType.POST_TOOL,
    "SubagentStart": EventType.SUBAGENT_START,
    "SubagentStop": EventType.SUBAGENT_STOP,
    "Stop": EventType.STOP,
    "PreCompact": EventType.PRE_COMPACT,
}

_TOOL_VERB_MAP: dict[str, ToolVerb] = {
    "read": ToolVerb.READ_FILE,
    "write": ToolVerb.WRITE_FILE,
    "edit": ToolVerb.EDIT_FILE,
    "multiedit": ToolVerb.EDIT_FILE,
    "notebookedit": ToolVerb.EDIT_FILE,
    "bash": ToolVerb.RUN_CMD,
    "glob": ToolVerb.SEARCH,
    "grep": ToolVerb.SEARCH,
    "ls": ToolVerb.SEARCH,
}

# These tables can only rule effects out. A tool that is missing here is assumed to do anything.
_TOOL_REACH = {
    "glob": "names",
    "ls": "names",
    "agent": "none",  # The subagent's own tool calls arrive as separate hooks.
    "task": "none",
    "askuserquestion": "none",
    "todowrite": "none",
    "webfetch": "none",
    "websearch": "none",
}


class ClaudeCodeAdapter(BaseHarnessAdapter):
    """Adapter for Claude Code (.claude/settings.json command & HTTP hooks)."""

    name = HarnessName.CLAUDE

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
            verb = _TOOL_VERB_MAP.get(str(tool_name).lower(), ToolVerb.OTHER)
            raw_path = raw_args.get("file_path") or raw_args.get("path") or raw_args.get("notebook_path")
            cmd = raw_args.get("command")
            resp = tool_output(payload)
            preview = str(resp)[:2000] if resp is not None else None
            tool = CanonicalTool(
                verb=verb,
                raw_name=str(tool_name),
                tool_call_id=payload.get("tool_use_id"),
                target_path=normalize_workspace_path(raw_path, ws, cwd),
                command=str(cmd) if cmd is not None else None,
                reach=_TOOL_REACH.get(str(tool_name).lower()),
                raw_args=raw_args,
                output_preview=preview,
                output_chars=text_length(resp) if resp is not None else None,
                error=payload.get("error") or None,
            )

        return CanonicalEvent(
            harness=HarnessName.CLAUDE,
            event_type=ev_type,
            raw_event_name=ev_name,
            session_id=str(payload.get("session_id", "default")),
            cwd=cwd,
            transcript_path=payload.get("transcript_path"),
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
        if event.event_type == EventType.PRE_TOOL:
            if decision.action == DecisionAction.DENY:
                return HarnessWireResponse(
                    exit_code=2,
                    stderr_text=decision.reason or "Blocked by OffTheHook ICM policy.",
                    stdout_json={
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": "deny",
                            "permissionDecisionReason": decision.reason or "Blocked by ICM policy.",
                        }
                    },
                )
            if decision.action in {DecisionAction.ASK, DecisionAction.FORCE_ASK}:
                return HarnessWireResponse(
                    exit_code=0,
                    stdout_json={
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": "ask",
                            "permissionDecisionReason": decision.reason or "Requires confirmation.",
                        }
                    },
                )
            if decision.action == DecisionAction.REWRITE_ARGS and decision.rewritten_args:
                return HarnessWireResponse(
                    exit_code=0,
                    stdout_json={
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": "allow",
                            "updatedInput": decision.rewritten_args,
                        }
                    },
                )
            return HarnessWireResponse(exit_code=0, stdout_json={})

        if event.event_type == EventType.STOP:
            if decision.action == DecisionAction.FORCE_CONTINUE and not event.continuation_active:
                return HarnessWireResponse(
                    exit_code=0,
                    stdout_json={
                        "decision": "block",
                        "reason": decision.reason or "ICM stage check has not passed yet.",
                    },
                )
            return HarnessWireResponse(exit_code=0, stdout_json={})

        if event.event_type in {EventType.SESSION_START, EventType.PRE_TURN, EventType.POST_TOOL}:
            if decision.injected_text:
                return HarnessWireResponse(
                    exit_code=0,
                    stdout_json={
                        "hookSpecificOutput": {
                            "hookEventName": event.raw_event_name or "PostToolUse",
                            "additionalContext": decision.injected_text,
                        }
                    },
                )
            return HarnessWireResponse(exit_code=0, stdout_json={})

        return HarnessWireResponse(exit_code=0, stdout_json={})
