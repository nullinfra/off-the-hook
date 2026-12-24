"""Breakpoints when nobody can watch a call run: another system, or a harness started on its own.

The rule under test is that a call is let through only if the harness itself rules out the breakpoint.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from offthehook.adapters.antigravity import AntigravityAdapter
from offthehook.adapters.claude import ClaudeCodeAdapter
from offthehook.adapters.codex import CodexAdapter
from offthehook.debugger import Breakpoint, BreakpointKind, BreakpointManager, Hit, HoldResolution, declared_evidence
from offthehook.engine import EnforcementMode, ICMEngine
from offthehook.protocol import CanonicalEvent, ToolVerb
from tests.test_workspace import make_sample_icm

READ, WRITE, EDIT, SEARCH = ToolVerb.READ_FILE, ToolVerb.WRITE_FILE, ToolVerb.EDIT_FILE, ToolVerb.SEARCH
BRIEF = "01_input/brief.md"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    for name in (BRIEF, "01_input/CONTEXT.md", "02_map/CONTEXT.md", "notes.md"):
        file = tmp_path / name
        file.parent.mkdir(exist_ok=True)
        file.write_text("x\n", encoding="utf-8")
    return tmp_path


def claude(ws: Path, tool: str, **tool_input: object) -> CanonicalEvent:
    return ClaudeCodeAdapter().parse_event(
        "PreToolUse", {"cwd": str(ws), "tool_name": tool, "tool_input": tool_input}, workspace_root=ws
    )


def hits(ws: Path, event: CanonicalEvent, verb: ToolVerb, value: str = BRIEF, supervised: bool = False) -> list[Hit]:
    manager = BreakpointManager()
    manager.add(Breakpoint(kind=BreakpointKind.PATH_TOOL_VERB, value=value, tool_verb=verb))
    return manager.hits(event, declared_evidence(event, ws, supervised), workspace=ws)


@pytest.mark.parametrize("command", ["cat 01_input/brief.md", "zorblax --peek", "echo harmless"])
@pytest.mark.parametrize("verb", [READ, WRITE, EDIT, SEARCH])
def test_a_command_can_do_anything(ws: Path, command: str, verb: ToolVerb) -> None:
    (hit,) = hits(ws, claude(ws, "Bash", command=command), verb)
    assert not hit.certain and hit.path is None
    assert not hits(ws, claude(ws, "Bash", command=command), verb, supervised=True)  # Stopped when it happens.


def test_other_harnesses_and_unknown_tools(ws: Path) -> None:
    antigravity = AntigravityAdapter().parse_event("PreToolUse", {
        "cwd": str(ws), "toolCall": {"name": "run_command", "args": {"CommandLine": "true"}},
    }, workspace_root=ws)
    codex = CodexAdapter().parse_event("PreToolUse", {
        "cwd": str(ws), "tool_name": "shell", "tool_input": {"command": ["true"]},
    }, workspace_root=ws)
    for event in (antigravity, codex, claude(ws, "QuantumPeek", target="notes.md"), claude(ws, "mcp__fs__read", file="a")):
        assert hits(ws, event, READ)
    # A file tool that no longer names its file the way this version expects.
    assert hits(ws, claude(ws, "Read", location=str(ws / "notes.md")), READ)
    unknown = BreakpointManager()
    unknown.add(Breakpoint(kind=BreakpointKind.TOOL_VERB, value="RUN_CMD"))
    event = claude(ws, "QuantumShell", script="true")
    assert unknown.hits(event, declared_evidence(event, ws, False))


def test_file_tools_are_taken_at_their_word(ws: Path) -> None:
    brief, notes = str(ws / BRIEF), str(ws / "notes.md")
    assert hits(ws, claude(ws, "Read", file_path=brief), READ)[0][1:] == (BRIEF, True)
    assert not hits(ws, claude(ws, "Read", file_path=notes), READ)
    assert not hits(ws, claude(ws, "Read", file_path=brief), EDIT)
    assert hits(ws, claude(ws, "Read", file_path=brief), READ, "01_input/*")
    assert hits(ws, claude(ws, "Write", file_path=brief), EDIT)
    assert hits(ws, claude(ws, "Edit", file_path=brief), WRITE)
    assert not hits(ws, claude(ws, "Write", file_path=str(ws / "01_input/new.md")), EDIT, "01_input/*")
    assert not hits(ws, claude(ws, "TodoWrite", todos=[]), READ)


def test_file_tool_pointed_at_a_folder(ws: Path) -> None:
    event = claude(ws, "Read", file_path=str(ws / "01_input"))
    assert hits(ws, event, SEARCH) and hits(ws, event, READ) and hits(ws, event, SEARCH, supervised=True)
    assert not hits(ws, event, READ, "02_map/*")


def test_other_names_for_the_same_file(ws: Path) -> None:
    (ws / "hard.md").hardlink_to(ws / BRIEF)
    (ws / "folder").symlink_to(ws / "01_input")
    assert hits(ws, claude(ws, "Read", file_path=str(ws / "hard.md")), READ)
    assert hits(ws, claude(ws, "Read", file_path=str(ws / "folder/brief.md")), READ)


def test_search_tools(ws: Path) -> None:
    assert hits(ws, claude(ws, "Grep", pattern="x"), READ)
    assert hits(ws, claude(ws, "Grep", pattern="x", path=str(ws / "01_input")), READ)
    assert not hits(ws, claude(ws, "Grep", pattern="x", path=str(ws / "02_map")), READ)
    assert hits(ws, claude(ws, "Glob", pattern="**/*.md"), SEARCH)
    assert not hits(ws, claude(ws, "Glob", pattern="**/*.md"), READ)
    assert hits(ws, claude(ws, "Glob", pattern=str(ws / "01_input/*")), SEARCH)


def test_stage_entry(ws: Path) -> None:
    manager = BreakpointManager()
    manager.add(Breakpoint(kind=BreakpointKind.STAGE_ENTER, value="01_input", exact_stage=True))
    stages = {"01_input": "01_input", "02_map": "02_map"}

    def enters(path: str) -> bool:
        event = claude(ws, "Read", file_path=str(ws / path))
        evidence = declared_evidence(event, ws, False)
        found = manager.hits(event, evidence, workspace=ws, stage_dirs=stages)
        manager.enter_stages(evidence.accesses, stages, event.event_id)
        return bool(found)

    assert [enters(path) for path in (BRIEF, "01_input/CONTEXT.md", "notes.md", BRIEF)] == [True, False, False, False]
    assert [enters(path) for path in ("02_map/CONTEXT.md", BRIEF)] == [False, True]


def test_breakpoints_survive_a_restart(tmp_path: Path) -> None:
    store = tmp_path / "breakpoints.json"
    first = BreakpointManager(store)
    kept = first.add(Breakpoint(kind=BreakpointKind.PATH_TOOL_VERB, value=BRIEF, tool_verb=READ))
    first.add(Breakpoint(kind=BreakpointKind.NEXT_HOOK))
    assert BreakpointManager(store).list() == [kept]
    first.remove(kept.id)
    assert BreakpointManager(store).list() == []


async def test_hold_says_that_it_is_a_precaution(tmp_path: Path) -> None:
    workspace = make_sample_icm(tmp_path)
    engine = ICMEngine(workspace, mode=EnforcementMode.DEBUG, hold_timeout_seconds=5)
    engine.breakpoints.add(Breakpoint(kind=BreakpointKind.VIOLATION))
    call = asyncio.create_task(engine.handle_event(claude(workspace, "Bash", command="zorblax")))
    while not engine.hold_queue.pending():
        await asyncio.sleep(0.01)
    (hold,) = engine.hold_queue.pending()
    assert hold.certain is False
    engine.hold_queue.resolve(hold.hold_id, HoldResolution(action="resume"))
    assert (await call).action.value == "allow"


@pytest.mark.parametrize("system", ["darwin", "win32"])
def test_other_systems_fall_back_to_hooks(system: str) -> None:
    script = f"""
import sys, types
if {system!r} == "win32":
    sys.modules["fcntl"] = None
import offthehook.cli
from offthehook.tracer import launcher, seccomp
seccomp.sys = types.SimpleNamespace(platform={system!r}, maxsize=sys.maxsize)
assert "Linux" in seccomp.unsupported_reason()
raise SystemExit(launcher.launch([sys.executable, "-c", "raise SystemExit(5)"], url="http://127.0.0.1:9"))
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert result.returncode == 5, result.stderr
    assert "cannot be observed" in result.stderr
