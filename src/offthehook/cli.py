from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Optional

import typer
import uvicorn

from offthehook.adapters.codex import generate_starlark_execpolicy
from offthehook.adapters.installer import install_hooks, installed_harnesses, repair_hooks, uninstall_hooks
from offthehook.engine.session import EnforcementMode
from offthehook.protocol.events import HarnessName
from offthehook.recorder.replay import ReplayEngine
from offthehook.recorder.store import RunRecorder
from offthehook.server.app import create_app
from offthehook.tracer.launcher import launch
from offthehook.viz.exporters import to_dot, to_mermaid
from offthehook.workspace.parser import parse_workspace
from offthehook.workspace.validators import run_walk_test

app = typer.Typer(help="OffTheHook — ICM Debugger, Visualizer & Multi-Harness Control Toolbox")


@app.command()
def walk(
    workspace: Path = typer.Argument(Path("."), help="Path to the ICM workspace"),
    budget: int = typer.Option(8000, help="Per-stage token budget"),
    json_out: bool = typer.Option(False, "--json", help="Emit JSON report"),
) -> None:
    """Run the ICM Walk Test on a workspace."""
    report = run_walk_test(workspace, token_budget=budget)
    if json_out:
        typer.echo(report.model_dump_json(indent=2))
    else:
        status = "PASS" if report.passed else "FAIL"
        typer.echo(f"[{status}] ICM Walk Test — {report.workspace_root} (form: {report.detected_form})")
        for sid, tok in report.stage_tokens.items():
            typer.echo(f"  stage {sid}: ~{tok} tokens")
        for issue in report.issues:
            typer.echo(f"  [{issue.severity.upper()}] {issue.code} ({issue.path}): {issue.message}")
    raise typer.Exit(code=0 if report.passed else 1)


@app.command()
def export(
    workspace: Path = typer.Argument(Path("."), help="Path to the ICM workspace"),
    fmt: str = typer.Option("mermaid", "--format", "-f", help="mermaid | dot | json | starlark"),
) -> None:
    """Export the ICM workspace graph or Codex Starlark execpolicy."""
    graph = parse_workspace(workspace)
    if fmt == "mermaid":
        typer.echo(to_mermaid(graph))
    elif fmt == "dot":
        typer.echo(to_dot(graph))
    elif fmt == "json":
        typer.echo(graph.model_dump_json(indent=2))
    elif fmt == "starlark":
        typer.echo(generate_starlark_execpolicy(graph))
    else:
        raise typer.BadParameter(f"Unknown format: {fmt}")


@app.command()
def install(
    workspace: Path = typer.Argument(Path("."), help="Path to the ICM workspace"),
    harness: list[HarnessName] = typer.Option(
        [HarnessName.ANTIGRAVITY, HarnessName.CLAUDE, HarnessName.CODEX],
        "--harness",
        "-h",
        help="Target harness(es)",
    ),
    url: str = typer.Option("http://127.0.0.1:8765", help="OffTheHook daemon URL"),
    claude_http: bool = typer.Option(False, help="Use native HTTP webhooks for Claude Code"),
) -> None:
    """Install OffTheHook lifecycle hooks into a workspace."""
    written = install_hooks(workspace, harnesses=harness, daemon_url=url, claude_use_http=claude_http)
    for name, path in written.items():
        typer.echo(f"Installed {name} hooks -> {path}")
    if HarnessName.CODEX in harness:
        typer.echo("Note: In Codex CLI, run /hooks inside the workspace to review and trust the new hooks.")


@app.command()
def uninstall(
    workspace: Path = typer.Argument(Path("."), help="Path to the ICM workspace"),
    harness: list[HarnessName] = typer.Option(
        [HarnessName.ANTIGRAVITY, HarnessName.CLAUDE, HarnessName.CODEX],
        "--harness",
        "-h",
    ),
) -> None:
    """Remove OffTheHook lifecycle hooks from a workspace."""
    modified = uninstall_hooks(workspace, harnesses=harness)
    for path in modified:
        typer.echo(f"Removed OffTheHook hooks from {path}")


@app.command()
def serve(
    workspace: Path = typer.Argument(Path("."), help="Path to the ICM workspace"),
    host: str = typer.Option("127.0.0.1", help="Bind host"),
    port: int = typer.Option(8765, help="Bind port"),
    mode: EnforcementMode = typer.Option(EnforcementMode.OBSERVE, help="Workspace policy enforcement mode"),
    budget: int = typer.Option(8000, help="Per-stage token budget"),
) -> None:
    """Start the local OffTheHook FastAPI + WebSocket debugger daemon."""
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1" if host == "0.0.0.0" else host, port)) == 0:
            typer.echo(f"Another program is using port {port}. Choose a different one, for example --port {port + 1}.")
            raise typer.Exit(code=1)
    address = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}"
    for name in repair_hooks(workspace, address):
        typer.echo(f"Updated the {name} hooks for this folder, Python and address.")
    if not (installed := installed_harnesses(workspace)):
        typer.echo("OffTheHook is not installed in this workspace. Use `oth install` to add its hooks.")
    else:
        typer.echo(f"Installed here for: {', '.join(harness.value for harness in installed)}")
    fastapi_app = create_app(workspace_root=workspace, mode=mode, token_budget=budget)
    typer.echo(f"OffTheHook daemon listening on http://{host}:{port} (mode={mode.value}, ws={workspace.resolve()})")
    uvicorn.run(fastapi_app, host=host, port=port)


@app.command(context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False})
def run(
    command: list[str] = typer.Argument(help="The harness and its arguments, for example: claude"),
    url: str = typer.Option("http://127.0.0.1:8765", help="OffTheHook daemon URL"),
    harness: str = typer.Option("auto", help="auto | antigravity | claude | codex | none"),
) -> None:
    """Run a harness, or any other program, with breakpoints on what it really does to files."""
    raise typer.Exit(code=launch(command, url=url, harness=harness))


@app.command()
def replay(
    workspace: Path = typer.Argument(Path("."), help="Path to the ICM workspace"),
    run_id: Optional[str] = typer.Option(None, help="Run ID to inspect (defaults to latest)"),
    seq: int = typer.Option(999999, help="Step sequence number to reconstruct"),
) -> None:
    """Inspect a recorded ICM run at a specific step."""
    runs = RunRecorder.list_runs(workspace)
    if not runs:
        typer.echo("No recorded runs found.")
        raise typer.Exit(code=1)
    target_run = run_id or runs[-1]
    snap = ReplayEngine(workspace, target_run).state_at(seq)
    typer.echo(json.dumps(snap.model_dump(mode="json"), indent=2))
