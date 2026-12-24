from __future__ import annotations

import asyncio
import json
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from offthehook.adapters.installer import get_adapter, install_hooks
from offthehook.debugger.breakpoints import Breakpoint, BreakpointSpec
from offthehook.debugger.hold_queue import HoldResolution
from offthehook.engine.session import EnforcementMode, ICMEngine
from offthehook.engine.watcher import watch_workspace
from offthehook.protocol.events import EventType, HarnessName
from offthehook.recorder.replay import ReplayEngine, compare_runs
from offthehook.recorder.store import RunRecorder
from offthehook.server.tracing import serve_tracer
from offthehook.viz.exporters import to_dot, to_mermaid
from offthehook.viz.projection import build_projection
from offthehook.workspace.validators import run_walk_test


class ModeRequest(BaseModel):
    mode: EnforcementMode


class HintRequest(BaseModel):
    hint: str


class ChatRequest(BaseModel):
    prompt: str
    model: str = "haiku"
    effort: str = "low"
    permission_mode: str = "acceptEdits"
    resume_session_id: str | None = None
    auto_install_hooks: bool = True
    daemon_url: str = "http://127.0.0.1:8765"


def create_app(
    workspace_root: str | Path,
    mode: EnforcementMode = EnforcementMode.OBSERVE,
    token_budget: int = 8000,
    enable_watcher: bool = True,
) -> FastAPI:
    engine = ICMEngine(workspace_root=workspace_root, mode=mode, token_budget=token_budget)
    ws_clients: set[WebSocket] = set()
    stop_event = asyncio.Event()
    active_chat_proc: asyncio.subprocess.Process | None = None
    active_chat_task: asyncio.Task[None] | None = None

    async def _fanout(message: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(ws_clients):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            ws_clients.discard(ws)

    engine.subscribe(_fanout)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        watcher_task: asyncio.Task[None] | None = None
        if enable_watcher:

            async def _on_fs_change(changed_paths: list[str]) -> None:
                engine.refresh_workspace()
                proj = build_projection(engine.graph, engine.state)
                await _fanout(
                    {
                        "type": "fs_change",
                        "paths": changed_paths,
                        "graph": proj.model_dump(mode="json"),
                    }
                )

            watcher_task = asyncio.create_task(watch_workspace(engine.workspace_root, _on_fs_change, stop_event))
        try:
            yield
        finally:
            stop_event.set()
            if watcher_task is not None:
                watcher_task.cancel()
                try:
                    await watcher_task
                except asyncio.CancelledError:
                    pass

    app = FastAPI(
        title="OffTheHook ICM Debugger & Harness Control API",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.engine = engine

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "workspace_root": str(engine.workspace_root),
            "run_id": engine.state.run_id,
            "mode": engine.state.mode.value,
            "supervised": len(engine.tracers),
        }

    @app.get("/api/graph")
    async def get_graph() -> dict[str, Any]:
        return build_projection(engine.graph, engine.state).model_dump(mode="json")

    @app.get("/api/state")
    async def get_state() -> dict[str, Any]:
        return engine.state.model_dump(mode="json")

    @app.post("/api/mode")
    async def set_mode(req: ModeRequest) -> dict[str, Any]:
        engine.state.mode = req.mode
        await _fanout({"type": "mode_changed", "mode": req.mode.value})
        return {"mode": engine.state.mode.value}

    @app.post("/api/hints")
    async def add_hint(req: HintRequest) -> dict[str, Any]:
        engine.queue_hint(req.hint)
        return {"pending_hints": engine.state.pending_hints}

    @app.get("/api/walk")
    async def get_walk_test() -> dict[str, Any]:
        return run_walk_test(engine.workspace_root, token_budget=engine.state.token_budget).model_dump(mode="json")

    @app.get("/api/export/mermaid", response_class=PlainTextResponse)
    async def export_mermaid() -> str:
        return to_mermaid(engine.graph)

    @app.get("/api/export/dot", response_class=PlainTextResponse)
    async def export_dot() -> str:
        return to_dot(engine.graph)

    # --- Breakpoints & Live Hold Queue ---
    @app.get("/api/breakpoints")
    async def list_breakpoints() -> list[dict[str, Any]]:
        return [bp.model_dump(mode="json") for bp in engine.breakpoints.list()]

    @app.post("/api/breakpoints")
    async def create_breakpoint(req: BreakpointSpec) -> dict[str, Any]:
        bp = engine.breakpoints.add(Breakpoint(**req.model_dump()))
        await engine.sync_tracers()  # The answer means that it is in force, also for running processes.
        await _fanout({"type": "breakpoints_changed"})
        return bp.model_dump(mode="json")

    @app.delete("/api/breakpoints/{bp_id}")
    async def delete_breakpoint(bp_id: str) -> dict[str, bool]:
        removed = engine.breakpoints.remove(bp_id)
        if not removed:
            raise HTTPException(status_code=404, detail="Breakpoint not found")
        await engine.sync_tracers()
        await _fanout({"type": "breakpoints_changed"})
        return {"removed": True}

    @app.get("/api/holds")
    async def list_holds() -> list[dict[str, Any]]:
        return [h.model_dump(mode="json") for h in engine.hold_queue.pending()]

    @app.post("/api/holds/{hold_id}/resolve")
    async def resolve_hold(hold_id: str, resolution: HoldResolution) -> dict[str, bool]:
        item = next((item for item in engine.hold_queue.pending() if item.hold_id == hold_id), None)
        if item and item.event.event_type == EventType.FILE_ACCESS and resolution.action == "rewrite":
            raise HTTPException(status_code=400, detail="This program is already running. Resume it or deny the access.")
        ok = engine.hold_queue.resolve(hold_id, resolution)
        if not ok:
            raise HTTPException(status_code=404, detail="Hold not found")
        return {"resolved": True}

    # --- Recordings & Time-Travel Replay ---
    @app.get("/api/runs")
    async def list_runs() -> list[str]:
        return RunRecorder.list_runs(engine.workspace_root)

    @app.get("/api/runs/{run_id}/entries")
    async def get_run_entries(run_id: str) -> list[dict[str, Any]]:
        try:
            entries = RunRecorder.load_entries(engine.workspace_root, run_id)
        except FileNotFoundError as exc:
            if run_id == engine.state.run_id:
                return []
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return [entry.model_dump(mode="json") for entry in entries]

    # --- Live Claude Code Agent Chat ---
    def _find_claude_bin() -> str | None:
        return shutil.which("claude") or (
            str(Path.home() / ".local" / "bin" / "claude")
            if (Path.home() / ".local" / "bin" / "claude").exists()
            else None
        )

    @app.get("/api/chat/status")
    async def chat_status() -> dict[str, Any]:
        running = active_chat_proc is not None and active_chat_proc.returncode is None
        return {"running": running, "claude_available": _find_claude_bin() is not None}

    @app.post("/api/chat/stop")
    async def stop_chat() -> dict[str, bool]:
        nonlocal active_chat_proc
        if active_chat_proc is not None and active_chat_proc.returncode is None:
            active_chat_proc.terminate()
            return {"stopped": True}
        return {"stopped": False}

    @app.post("/api/chat")
    async def start_chat(req: ChatRequest) -> dict[str, Any]:
        nonlocal active_chat_proc, active_chat_task
        if active_chat_proc is not None and active_chat_proc.returncode is None:
            raise HTTPException(status_code=409, detail="A Claude agent run is already in progress.")

        claude_bin = _find_claude_bin()
        if not claude_bin:
            raise HTTPException(status_code=404, detail="Claude CLI ('claude') not found in PATH or ~/.local/bin.")

        if req.auto_install_hooks:
            install_hooks(
                engine.workspace_root,
                harnesses=[HarnessName.CLAUDE],
                daemon_url=req.daemon_url,
            )

        cmd = [
            *(sys.executable, "-P", "-m", "offthehook.tracer", "--url", req.daemon_url),
            *("--harness", "claude" if req.auto_install_hooks else "none", "--"),
            claude_bin,
            "-p",
            req.prompt,
            "--output-format",
            "stream-json",
            "--verbose",
            "--model",
            req.model,
            "--effort",
            req.effort,
            "--permission-mode",
            req.permission_mode,
        ]
        if req.resume_session_id:
            cmd.extend(["--resume", req.resume_session_id])

        active_chat_proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(engine.workspace_root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        async def _stream_claude() -> None:
            assert active_chat_proc is not None
            claude_session_id: str | None = None
            try:
                assert active_chat_proc.stdout is not None
                while True:
                    line_bytes = await active_chat_proc.stdout.readline()
                    if not line_bytes:
                        break
                    line = line_bytes.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        await _fanout({"type": "chat_chunk", "text": line, "raw": {"raw": line}})
                        continue

                    if isinstance(payload, dict) and payload.get("session_id"):
                        claude_session_id = str(payload["session_id"])

                    # Extract assistant text deltas/blocks for clean UI rendering
                    text_parts: list[str] = []
                    if payload.get("type") == "assistant" and isinstance(payload.get("message"), dict):
                        for block in payload["message"].get("content", []):
                            if isinstance(block, dict) and block.get("type") == "text":
                                text_parts.append(str(block.get("text", "")))
                    elif payload.get("type") == "result" and payload.get("result"):
                        text_parts.append(str(payload["result"]))

                    await _fanout(
                        {
                            "type": "chat_chunk",
                            "session_id": claude_session_id,
                            "text": "\n".join(p for p in text_parts if p),
                            "raw": payload,
                        }
                    )

                rc = await active_chat_proc.wait()
                stderr_out = ""
                if active_chat_proc.stderr is not None:
                    stderr_out = (await active_chat_proc.stderr.read()).decode("utf-8", errors="replace").strip()

                await _fanout(
                    {
                        "type": "chat_done",
                        "exit_code": rc,
                        "session_id": claude_session_id,
                        "stderr": stderr_out,
                    }
                )
            except Exception as exc:
                await _fanout({"type": "chat_error", "error": str(exc)})

        active_chat_task = asyncio.create_task(_stream_claude())
        return {
            "started": True,
            "model": req.model,
            "effort": req.effort,
            "permission_mode": req.permission_mode,
        }

    @app.get("/api/runs/{run_id}/replay/{seq}")
    async def replay_at(run_id: str, seq: int) -> dict[str, Any]:
        try:
            replay = ReplayEngine(engine.workspace_root, run_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return replay.state_at(seq).model_dump(mode="json")

    @app.get("/api/runs/compare/{run_a}/{run_b}")
    async def compare_two_runs(run_a: str, run_b: str) -> dict[str, Any]:
        try:
            return compare_runs(engine.workspace_root, run_a, run_b).model_dump(mode="json")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- Harness Hook Endpoint ---
    @app.post("/hook/{harness}/{event_name}")
    async def receive_hook(
        harness: str, event_name: str, payload: dict[str, Any], tracer: str | None = None
    ) -> dict[str, Any]:
        try:
            adapter = get_adapter(harness)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        event = adapter.parse_event(event_name, payload, workspace_root=engine.workspace_root)
        decision = await engine.handle_event(event, tracer_id=tracer)
        wire = adapter.format_decision(event, decision)
        return wire.model_dump(mode="json")

    @app.websocket("/ws/tracer")
    async def ws_tracer(ws: WebSocket, id: str) -> None:
        await serve_tracer(engine, ws, id)

    # --- Live WebSocket Stream for External UIs ---
    @app.websocket("/ws/events")
    async def ws_events(ws: WebSocket) -> None:
        await ws.accept()
        ws_clients.add(ws)
        try:
            await ws.send_json(
                {
                    "type": "init",
                    "graph": build_projection(engine.graph, engine.state).model_dump(mode="json"),
                    "state": engine.state.model_dump(mode="json"),
                    "holds": [h.model_dump(mode="json") for h in engine.hold_queue.pending()],
                }
            )
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            ws_clients.discard(ws)

    return app
