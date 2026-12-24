from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from offthehook.debugger import Breakpoint, BreakpointKind, HoldResolution
from offthehook.engine import EnforcementMode, ICMEngine
from offthehook.protocol import CanonicalEvent, CanonicalTool, DecisionAction, EventType, HarnessName, ToolVerb
from offthehook.recorder import ReplayEngine
from offthehook.server import create_app
from tests.test_workspace import make_sample_icm


async def test_engine_debug_enforcement_and_replay(tmp_path: Path) -> None:
    ws = make_sample_icm(tmp_path)
    engine = ICMEngine(ws, mode=EnforcementMode.DEBUG)

    # 1. Enter stage 02_script by reading its CONTEXT.md
    d1 = await engine.handle_event(
        CanonicalEvent(
            harness=HarnessName.ANTIGRAVITY,
            event_type=EventType.PRE_TOOL,
            tool=CanonicalTool(verb=ToolVerb.READ_FILE, raw_name="read_file", target_path="stages/02_script/CONTEXT.md"),
        )
    )
    assert d1.action == DecisionAction.ALLOW
    assert engine.state.active_stage == "stages/02_script"

    # 2. Read declared input -> allowed
    d2 = await engine.handle_event(
        CanonicalEvent(
            harness=HarnessName.ANTIGRAVITY,
            event_type=EventType.PRE_TOOL,
            tool=CanonicalTool(verb=ToolVerb.READ_FILE, raw_name="read_file", target_path="_shared/voice.md"),
        )
    )
    assert d2.action == DecisionAction.ALLOW

    # 3. Read Do NOT load file -> denied in Debug mode
    d3 = await engine.handle_event(
        CanonicalEvent(
            harness=HarnessName.ANTIGRAVITY,
            event_type=EventType.PRE_TOOL,
            tool=CanonicalTool(verb=ToolVerb.READ_FILE, raw_name="read_file", target_path="_shared/secret_notes.md"),
        )
    )
    assert d3.action == DecisionAction.DENY
    assert any(v.code == "DO_NOT_LOAD_VIOLATION" for v in d3.violations)

    # 4. Write to Factory _shared/ -> denied
    d4 = await engine.handle_event(
        CanonicalEvent(
            harness=HarnessName.CLAUDE,
            event_type=EventType.PRE_TOOL,
            tool=CanonicalTool(verb=ToolVerb.WRITE_FILE, raw_name="Write", target_path="_shared/voice.md"),
        )
    )
    assert d4.action == DecisionAction.DENY
    assert any(v.code == "FACTORY_MUTATION" for v in d4.violations)

    # 5. Time-travel replay reconstructs step 2 cleanly
    replay = ReplayEngine(ws, engine.state.run_id)
    snap2 = replay.state_at(2)
    assert snap2.active_stage == "stages/02_script"
    assert "_shared/voice.md" in snap2.loaded_files
    assert snap2.violations == []

    # A post-tool hook can arrive without a pre-tool hook. It counts as a visit only.
    await engine.handle_event(
        CanonicalEvent(
            event_type=EventType.POST_TOOL,
            tool=CanonicalTool(verb=ToolVerb.READ_FILE, target_path="AGENTS.md"),
        )
    )
    last = ReplayEngine(ws, engine.state.run_id).state_at(engine.state.step_count)
    assert last.loaded_files == engine.state.loaded_files
    assert last.node_visits == engine.state.node_visit_counts


async def test_engine_live_breakpoint_hold_and_rewrite(tmp_path: Path) -> None:
    ws = make_sample_icm(tmp_path)
    engine = ICMEngine(ws, mode=EnforcementMode.DEBUG, hold_timeout_seconds=5.0)
    engine.breakpoints.add(Breakpoint(kind=BreakpointKind.TOOL_VERB, value="WRITE_FILE"))

    ev = CanonicalEvent(
        harness=HarnessName.ANTIGRAVITY,
        event_type=EventType.PRE_TOOL,
        tool=CanonicalTool(
            verb=ToolVerb.WRITE_FILE,
            raw_name="write_file",
            target_path="stages/02_script/output/script.md",
            raw_args={"Path": "stages/02_script/output/script.md"},
        ),
    )

    task = asyncio.create_task(engine.handle_event(ev))
    # Wait until hold appears
    for _ in range(50):
        if engine.hold_queue.pending():
            break
        await asyncio.sleep(0.01)

    holds = engine.hold_queue.pending()
    assert len(holds) == 1
    ok = engine.hold_queue.resolve(
        holds[0].hold_id,
        HoldResolution(
            action="rewrite",
            rewritten_args={"Path": "stages/02_script/output/script_v2.md"},
            inject_hint="Keep it under 60 seconds.",
        ),
    )
    assert ok is True

    decision = await task
    assert decision.action == DecisionAction.REWRITE_ARGS
    assert decision.rewritten_args == {"Path": "stages/02_script/output/script_v2.md"}
    assert "Keep it under 60 seconds." in engine.state.pending_hints


async def test_pause_next_hook_and_step_hold_a_tool_free_turn(tmp_path: Path) -> None:
    engine = ICMEngine(make_sample_icm(tmp_path), mode=EnforcementMode.DEBUG, hold_timeout_seconds=2)
    pause = engine.breakpoints.add(Breakpoint(kind=BreakpointKind.NEXT_HOOK))
    hits = asyncio.Queue()

    def on_message(message):
        if message["type"] == "breakpoint_hit":
            hits.put_nowait(message["hold"])

    engine.subscribe(on_message)
    prompt = asyncio.create_task(engine.handle_event(CanonicalEvent(harness=HarnessName.CLAUDE, event_type=EventType.PRE_TURN)))
    hold = await asyncio.wait_for(hits.get(), timeout=1)
    assert hold["breakpoint_id"] == pause.id
    assert not prompt.done()
    assert engine.breakpoints.list() == []

    await engine.handle_event(CanonicalEvent(event_type=EventType.SESSION_START))
    assert hold["paused_state"]["step_count"] == 1
    assert engine.state.step_count == 2
    assert engine.hold_queue.resolve(hold["hold_id"], HoldResolution(action="step"))
    await prompt

    stop = asyncio.create_task(engine.handle_event(CanonicalEvent(harness=HarnessName.CLAUDE, event_type=EventType.STOP)))
    hold = await asyncio.wait_for(hits.get(), timeout=1)
    assert hold["event"]["event_type"] == "stop"
    assert not stop.done()
    assert engine.hold_queue.resolve(hold["hold_id"], HoldResolution(action="resume"))
    await stop


def test_fastapi_server_hooks_and_websocket(tmp_path: Path) -> None:
    ws = make_sample_icm(tmp_path, fail_check=True)
    app = create_app(ws, mode=EnforcementMode.DEBUG, enable_watcher=False)

    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert health["status"] == "ok"
        entries_url = f"/api/runs/{health['run_id']}/entries"
        assert client.get(entries_url).json() == []
        assert client.get("/api/walk").json()["passed"] is True

        # Antigravity tries to enter stage 02 while stage 01 check.md failed -> blocked with exit_code 0
        resp = client.post(
            "/hook/antigravity/PreToolUse",
            json={
                "conversationId": "c-live",
                "workspacePaths": [str(ws)],
                "hookEventName": "PreToolUse",
                "toolCall": {
                    "id": "t1",
                    "name": "read_file",
                    "args": {"Path": str(ws / "stages" / "02_script" / "CONTEXT.md")},
                },
            },
        )
        assert resp.status_code == 200
        wire = resp.json()
        assert wire["exit_code"] == 0
        assert wire["stdout_json"]["decision"] == "deny"

        # Graph projection reflects the visit and violation
        proj = client.get("/api/graph").json()
        assert proj["detected_form"] == "pipeline"
        assert proj["step_count"] == 1

        entries = client.get(entries_url).json()
        assert len(entries) == 1
        assert entries[0]["seq"] == 1
        assert entries[0]["decision"]["action"] == "deny"
        assert client.get("/api/runs/missing/entries").status_code == 404

        # WebSocket receives init snapshot immediately
        with client.websocket_connect("/ws/events") as sock:
            init_msg = sock.receive_json()
            assert init_msg["type"] == "init"
            assert "graph" in init_msg
            assert "state" in init_msg


def test_path_breakpoint_matches_both_path_and_verb_before_tool(tmp_path: Path) -> None:
    ws = make_sample_icm(tmp_path)
    app = create_app(ws, enable_watcher=False)
    app.state.engine.hold_queue.default_timeout_seconds = 2

    with TestClient(app) as client, ThreadPoolExecutor() as pool:
        value = "stages/02_script/*"
        request = {"kind": "path_tool_verb", "value": value}
        assert client.post("/api/breakpoints", json=request).status_code == 422
        breakpoint = client.post("/api/breakpoints", json={**request, "tool_verb": "WRITE_FILE"}).json()
        assert breakpoint["tool_verb"] == "WRITE_FILE"

        def hook(name: str, path: str, phase: str = "PreToolUse"):
            return client.post(f"/hook/claude/{phase}", json={
                "cwd": str(ws), "tool_name": name, "tool_input": {"file_path": str(ws / path)},
            }).json()

        target = "stages/02_script/output/script.md"
        for name, path, phase in [
            ("Read", target, "PreToolUse"),
            ("Write", "stages/01_research/output/research.md", "PreToolUse"),
            ("Write", target, "PostToolUse"),
        ]:
            assert hook(name, path, phase)["stdout_json"] == {}

        result = pool.submit(hook, "Write", target)
        for _ in range(50):
            holds = client.get("/api/holds").json()
            if holds:
                break
            time.sleep(0.01)
        assert len(holds) == 1
        assert holds[0]["breakpoint_id"] == breakpoint["id"]
        assert holds[0]["matched_path"] == target
        assert not result.done()
        assert client.post(f"/api/holds/{holds[0]['hold_id']}/resolve", json={"action": "resume"}).json()["resolved"]
        assert result.result(timeout=2)["stdout_json"] == {}
