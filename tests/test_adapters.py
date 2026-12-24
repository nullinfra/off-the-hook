from __future__ import annotations

import json
from pathlib import Path

from offthehook.adapters import (
    AntigravityAdapter,
    ClaudeCodeAdapter,
    CodexAdapter,
    generate_starlark_execpolicy,
    install_hooks,
    uninstall_hooks,
)
from offthehook.adapters.installer import repair_hooks
from offthehook.debugger import Breakpoint, BreakpointKind, BreakpointManager, Hit, declared_evidence
from offthehook.protocol import ControlDecision, DecisionAction, EventType, ToolVerb
from offthehook.workspace import parse_workspace


def test_antigravity_adapter_roundtrip(tmp_path: Path) -> None:
    adapter = AntigravityAdapter()
    payload = {
        "conversationId": "conv-1",
        "workspacePaths": [str(tmp_path)],
        "transcriptPath": str(tmp_path / "transcript.jsonl"),
        "hookEventName": "PreToolUse",
        "cwd": str(tmp_path),
        "stepIdx": 4,
        "toolCall": {
            "id": "tc_1",
            "name": "read_file",
            "args": {"Path": str(tmp_path / "_shared" / "voice.md")},
        },
    }
    ev = adapter.parse_event("PreToolUse", payload, workspace_root=tmp_path)
    assert ev.event_type == EventType.PRE_TOOL
    assert ev.tool is not None
    assert ev.tool.verb == ToolVerb.READ_FILE
    assert ev.tool.target_path == "_shared/voice.md"

    # Deny must still exit 0 for Antigravity!
    wire_deny = adapter.format_decision(ev, ControlDecision.deny("Out of contract"))
    assert wire_deny.exit_code == 0
    assert wire_deny.stdout_json["decision"] == "deny"
    assert "Out of contract" in wire_deny.stdout_json["reason"]

    # Rewrite args uses shallow overwrite
    wire_rw = adapter.format_decision(
        ev,
        ControlDecision(action=DecisionAction.REWRITE_ARGS, rewritten_args={"Path": "stages/01/output/a.md"}),
    )
    assert wire_rw.stdout_json["decision"] == "allow"
    assert wire_rw.stdout_json["overwrite"] == {"Path": "stages/01/output/a.md"}

    # PreInvocation UI-only markdown
    ev_pre = adapter.parse_event("PreInvocation", {"hookEventName": "PreInvocation", "conversationId": "c1"})
    wire_inj = adapter.format_decision(
        ev_pre,
        ControlDecision(
            action=DecisionAction.INJECT_CONTEXT,
            injected_text="Stay in stage 02.",
            ui_only_markdown="**ICM Debugger:** Stage 02 active",
        ),
    )
    step = wire_inj.stdout_json["injectSteps"][0]["systemMessage"]
    assert step["systemMessage"] == "Stay in stage 02."
    assert step["metadata"]["user_markdown"] == "**ICM Debugger:** Stage 02 active"


def test_claude_adapter_roundtrip(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter()
    payload = {
        "session_id": "sess-1",
        "cwd": str(tmp_path),
        "hook_event_name": "PreToolUse",
        "tool_name": "Read",
        "tool_input": {"file_path": str(tmp_path / "_shared" / "secret.md")},
    }
    ev = adapter.parse_event("PreToolUse", payload, workspace_root=tmp_path)
    assert ev.tool is not None and ev.tool.verb == ToolVerb.READ_FILE
    assert ev.tool.target_path == "_shared/secret.md"

    wire_deny = adapter.format_decision(ev, ControlDecision.deny("Do NOT load"))
    assert wire_deny.exit_code == 2
    assert "Do NOT load" in wire_deny.stderr_text


def test_codex_adapter_and_starlark(tmp_path: Path) -> None:
    (tmp_path / "_shared").mkdir()
    (tmp_path / "_shared" / "voice.md").write_text("# Voice\n", encoding="utf-8")
    graph = parse_workspace(tmp_path)
    starlark = generate_starlark_execpolicy(graph)
    assert "_shared" in starlark
    assert "general_rule(" in starlark

    adapter = CodexAdapter()
    ev = adapter.parse_event(
        "PreToolUse",
        {
            "thread_id": "t1",
            "cwd": str(tmp_path),
            "tool_name": "write_file",
            "tool_input": {"path": "_shared/voice.md"},
        },
        workspace_root=tmp_path,
    )
    assert ev.tool is not None and ev.tool.verb == ToolVerb.WRITE_FILE
    wire = adapter.format_decision(ev, ControlDecision.deny("Factory locked"))
    assert wire.exit_code == 2
    assert wire.stdout_json["decision"] == "deny"


def test_codex_patches_declare_what_they_change(tmp_path: Path) -> None:
    adapter = CodexAdapter()

    def event(tool: str, command: str):
        return adapter.parse_event("PreToolUse", {
            "cwd": str(tmp_path), "tool_name": tool, "tool_input": {"command": command},
        }, workspace_root=tmp_path)

    patch = event("apply_patch", "\n".join([
        "*** Begin Patch", "*** Update File: AGENTS.md", "@@", "-old", "+new",
        "*** Add File: output/new.md", "+example", "*** End Patch",
    ]))
    evidence = declared_evidence(patch, tmp_path, supervised=False)
    assert evidence.complete

    for verb, path, should_pause in [
        (ToolVerb.EDIT_FILE, "AGENTS.md", True),
        (ToolVerb.WRITE_FILE, "AGENTS.md", True),
        (ToolVerb.READ_FILE, "AGENTS.md", False),
        (ToolVerb.WRITE_FILE, "output/new.md", True),
        (ToolVerb.EDIT_FILE, "output/new.md", False),
        (ToolVerb.WRITE_FILE, "other.md", False),
    ]:
        breakpoints = BreakpointManager()
        bp = breakpoints.add(Breakpoint(kind=BreakpointKind.PATH_TOOL_VERB, value=path, tool_verb=verb))
        assert breakpoints.hits(patch, evidence) == ([Hit(bp, path)] if should_pause else [])

    # A patch in a newer format may change files this version does not notice, so nothing is ruled out.
    newer = event("apply_patch", "*** Begin Patch\n*** Update File: a.md\n*** Copy File: b.md\n*** End Patch")
    assert not declared_evidence(newer, tmp_path, supervised=False).complete


def test_hooks_that_point_to_a_missing_python_are_repaired(tmp_path: Path) -> None:
    install_hooks(tmp_path, harnesses=["claude"], python_executable=str(tmp_path / "moved/.venv/bin/python"))
    install_hooks(tmp_path, harnesses=["codex"])
    assert repair_hooks(tmp_path, "http://127.0.0.1:1234") == ["claude", "codex"]  # Codex had another address.
    text = (tmp_path / ".claude/settings.json").read_text(encoding="utf-8")
    assert "moved" not in text and "http://127.0.0.1:1234" in text
    assert repair_hooks(tmp_path, "http://127.0.0.1:1234") == []


def test_install_and_uninstall_preserves_existing_hooks(tmp_path: Path) -> None:
    agents_dir = tmp_path / ".agents"
    agents_dir.mkdir()
    (agents_dir / "hooks.json").write_text(json.dumps({"my-custom-hook": {"enabled": True}}), encoding="utf-8")

    written = install_hooks(tmp_path)
    assert set(written.keys()) == {"antigravity", "claude", "codex"}

    agy_data = json.loads((agents_dir / "hooks.json").read_text(encoding="utf-8"))
    assert "my-custom-hook" in agy_data
    assert "offthehook" in agy_data

    uninstall_hooks(tmp_path)
    agy_after = json.loads((agents_dir / "hooks.json").read_text(encoding="utf-8"))
    assert "my-custom-hook" in agy_after
    assert "offthehook" not in agy_after
