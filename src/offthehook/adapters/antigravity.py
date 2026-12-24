from __future__ import annotations

from pathlib import Path
from typing import Any

from offthehook.adapters.base import BaseHarnessAdapter, normalize_workspace_path
from offthehook.protocol.decisions import ControlDecision, DecisionAction, HarnessWireResponse
from offthehook.protocol.events import CanonicalEvent, CanonicalTool, EventType, HarnessName, ToolVerb

_EVENT_MAP: dict[str, EventType] = {
    "SessionStart": EventType.SESSION_START,
    "PreToolUse": EventType.PRE_TOOL,
    "PostToolUse": EventType.POST_TOOL,
    "PreInvocation": EventType.PRE_TURN,
    "PostInvocation": EventType.POST_TURN,
    "Stop": EventType.STOP,
}

_TOOL_VERB_MAP: dict[str, ToolVerb] = {
    "read_file": ToolVerb.READ_FILE,
    "view_file": ToolVerb.READ_FILE,
    "view_file_outline": ToolVerb.READ_FILE,
    "view_code_item": ToolVerb.READ_FILE,
    "write_file": ToolVerb.WRITE_FILE,
    "write_to_file": ToolVerb.WRITE_FILE,
    "edit_file": ToolVerb.EDIT_FILE,
    "replace_file_content": ToolVerb.EDIT_FILE,
    "multi_replace_file_content": ToolVerb.EDIT_FILE,
    "run_command": ToolVerb.RUN_CMD,
    "grep_search": ToolVerb.SEARCH,
    "find_by_name": ToolVerb.SEARCH,
    "list_dir": ToolVerb.SEARCH,
}


def _extract_path_arg(args: dict[str, Any]) -> str | None:
    for key in ("Path", "path", "TargetFile", "AbsolutePath", "FilePath", "DirectoryPath", "SearchPath", "SearchDirectory", "File"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


class AntigravityAdapter(BaseHarnessAdapter):
    """Adapter for Google Antigravity (.agents/hooks.json, camelCase protojson, fail-open)."""

    name = HarnessName.ANTIGRAVITY

    def parse_event(
        self,
        raw_event_name: str,
        payload: dict[str, Any],
        workspace_root: Path | None = None,
    ) -> CanonicalEvent:
        ev_name = payload.get("hookEventName") or raw_event_name
        ev_type = _EVENT_MAP.get(ev_name, EventType.PRE_TOOL)
        cwd = payload.get("cwd")

        ws = workspace_root
        if ws is None:
            ws_paths = payload.get("workspacePaths")
            if isinstance(ws_paths, list) and ws_paths:
                ws = Path(ws_paths[0])

        tool: CanonicalTool | None = None
        raw_tc = payload.get("toolCall")
        if isinstance(raw_tc, dict):
            raw_name = str(raw_tc.get("name", ""))
            raw_args = raw_tc.get("args") if isinstance(raw_tc.get("args"), dict) else {}
            verb = _TOOL_VERB_MAP.get(raw_name.lower(), ToolVerb.OTHER)
            raw_path = _extract_path_arg(raw_args)
            cmd = raw_args.get("CommandLine") or raw_args.get("command")
            tool = CanonicalTool(
                verb=verb,
                raw_name=raw_name,
                tool_call_id=raw_tc.get("id"),
                target_path=normalize_workspace_path(raw_path, ws, cwd),
                command=str(cmd) if cmd is not None else None,
                reach="names" if raw_name.lower() in {"find_by_name", "list_dir"} else None,
                raw_args=raw_args,
                error=payload.get("error") or None,
            )

        return CanonicalEvent(
            harness=HarnessName.ANTIGRAVITY,
            event_type=ev_type,
            raw_event_name=ev_name,
            session_id=str(payload.get("conversationId", "default")),
            step_idx=payload.get("stepIdx"),
            cwd=cwd,
            transcript_path=payload.get("transcriptPath"),
            model_name=payload.get("modelName"),
            prompt=payload.get("lastUserInput"),
            tool=tool,
            termination_reason=payload.get("terminationReason"),
            continuation_active=bool(payload.get("continuationActive", False)),
            raw_payload=payload,
        )

    def format_decision(
        self,
        event: CanonicalEvent,
        decision: ControlDecision,
    ) -> HarnessWireResponse:
        # Antigravity user/workspace hooks MUST exit 0 (non-zero fails open).
        if event.event_type == EventType.PRE_TOOL:
            out: dict[str, Any] = {}
            if decision.action == DecisionAction.DENY:
                out["decision"] = "deny"
            elif decision.action == DecisionAction.ASK:
                out["decision"] = "ask"
            elif decision.action == DecisionAction.FORCE_ASK:
                out["decision"] = "force_ask"
            elif decision.action == DecisionAction.REWRITE_ARGS:
                out["decision"] = "allow"
                if decision.rewritten_args:
                    out["overwrite"] = decision.rewritten_args
            else:
                out["decision"] = "allow"

            if decision.reason:
                out["reason"] = decision.reason
            if decision.permission_overrides:
                out["permissionOverrides"] = decision.permission_overrides
            return HarnessWireResponse(exit_code=0, stdout_json=out)

        if event.event_type == EventType.POST_TOOL:
            if decision.action == DecisionAction.OVERWRITE_RESULT and decision.overwritten_result is not None:
                return HarnessWireResponse(exit_code=0, stdout_json={"overwriteResult": decision.overwritten_result})
            return HarnessWireResponse(exit_code=0, stdout_json={})

        if event.event_type in {EventType.SESSION_START, EventType.PRE_TURN, EventType.POST_TURN}:
            inject_steps: list[dict[str, Any]] = []
            if decision.injected_text or decision.ui_only_markdown:
                sys_msg: dict[str, Any] = {"systemMessage": decision.injected_text or ""}
                if decision.ui_only_markdown:
                    sys_msg["metadata"] = {"user_markdown": decision.ui_only_markdown}
                inject_steps.append({"systemMessage": sys_msg})

            term = ""
            if decision.action == DecisionAction.TERMINATE:
                term = "terminate"
                if decision.reason:
                    inject_steps.append({"errorMessage": {"userMessage": decision.reason}})
            elif decision.action == DecisionAction.FORCE_CONTINUE and event.event_type == EventType.POST_TURN:
                term = "force_continue"

            out = {}
            if inject_steps:
                out["injectSteps"] = inject_steps
            if event.event_type != EventType.SESSION_START and term:
                out["terminationBehavior"] = term
            return HarnessWireResponse(exit_code=0, stdout_json=out)

        if event.event_type == EventType.STOP:
            if decision.action == DecisionAction.FORCE_CONTINUE and not event.continuation_active:
                out = {"decision": "continue"}
                if decision.reason:
                    out["reason"] = decision.reason
                return HarnessWireResponse(exit_code=0, stdout_json=out)
            return HarnessWireResponse(exit_code=0, stdout_json={"decision": "stop"})

        return HarnessWireResponse(exit_code=0, stdout_json={})
