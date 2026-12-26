# OffTheHook (`offthehook`)

A pure-Python toolbox for **ICM (Interpretable Context Methodology)** workspace parsing, live traversal debugging, visualization data projections, and deterministic multi-harness control across **Google Antigravity**, **Claude Code**, and **OpenAI Codex CLI**.

Designed to be **completely UI-agnostic**: consume it directly as a Python library or connect any external UI (Web, TUI, IDE panel, Antigravity side-pane plugin) to its FastAPI REST + WebSocket daemon.

## Documentation

- [User guide](docs/OffTheHook-User-Guide.pdf): install it in a project, set breakpoints, fix common problems
- [How it works](docs/OffTheHook-How-It-Works.pdf): the mechanism and the reasoning behind it
- [Limits and test results](docs/OffTheHook-Limits-and-Tests.pdf): what it cannot do, and what was tested where

Their sources are in `docs/source`. Rebuild them with `docs/build.sh`.

## Features

- **`offthehook.workspace`**: Parses ICM workspaces into a typed L0–L4 `WorkspaceGraph` (`AGENTS.md`, `CONTEXT.md` contracts with Working/Reference inputs and `Do NOT load`, `_shared/` Factory vs. `output/` Product, `check.md` verdicts) plus programmatic Walk Test, link checks, and quote verification.
- **`offthehook.protocol`**: Harness-agnostic `CanonicalEvent`, `CanonicalTool` (`READ_FILE`, `WRITE_FILE`, `EDIT_FILE`, `RUN_CMD`, `SEARCH`, `OTHER`), and `ControlDecision` schemas (Pydantic v2 with JSON Schema export for external UIs).
- **`offthehook.adapters`**: Thin translation layers + safe hook installers for:
  - **Google Antigravity** (`.agents/hooks.json`, camelCase, fail-open aware, `overwrite`/`overwriteResult`/`injectSteps`)
  - **Claude Code** (`.claude/settings.json`, command & native HTTP webhook hooks, `updatedInput`, exit code `2`)
  - **OpenAI Codex CLI** (`.codex/hooks.json`, `/hooks` trust notice, Starlark `execpolicy` helper)
- **`offthehook.engine`**: Live traversal state machine tracking active ICM stage, loaded working set, rolling 8k-token budget, filesystem watcher, and composable policies (`ContractScopePolicy`, `FactoryGuardPolicy`, `CheckGatePolicy`, `TokenBudgetPolicy`, `AutoLinkCheckPolicy`).
- **`offthehook.tracer`**: Runs a harness under a supervisor so that the Linux kernel reports every file its programs open, create, change, move, or delete, before it happens. See [How breakpoints work](#how-breakpoints-work).
- **`offthehook.debugger`**: Real synchronous breakpoints (`stage_enter`, `violation`, `tool_verb`, `path_glob`, `path_tool_verb`, `stop`, `step_next`, `next_hook`) with async `HoldQueue` for live `resume`, `step`, `deny`, and `rewrite` from any UI, each with an optional hint for the agent's next turn.
- **`offthehook.recorder`**: Append-only event log per run (`.offthehook/runs/<run_id>.jsonl`) + file snapshots + `ReplayEngine` for time-travel scrubbing.
- **`offthehook.viz` & `offthehook.server`**: UI-ready `GraphProjection` JSON, Mermaid/DOT exporters, FastAPI REST + `/ws/events` WebSocket server (including `/api/chat`, which starts a Claude Code run in the workspace), and a zero-dependency stdlib hook shim (`python -m offthehook.server.shim`).

## Quickstart

Run the debugger UI with [Discovery to Scope](visualizer/README.md#run-locally), the example workspace for this project.

```bash
# Install in editable mode
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Inspect & run the ICM Walk Test on any workspace
oth walk /path/to/icm-workspace

# Install hooks for Antigravity, Claude Code, and/or Codex CLI
oth install /path/to/icm-workspace --harness antigravity --harness claude --harness codex

# Start the live debugger & visualizer daemon
oth serve /path/to/icm-workspace --port 8765
```

In a second terminal, start the harness through OffTheHook.

```bash
cd /path/to/icm-workspace
oth run -- claude
```

Two more commands work without the daemon:

```bash
# Print the workspace graph (mermaid, dot, or json) or a Codex execpolicy (starlark)
oth export /path/to/icm-workspace --format mermaid

# Show the state of the latest recorded run, or of --run-id, at step --seq
oth replay /path/to/icm-workspace
```

OffTheHook does nothing in a project until you run `oth install` there. `oth serve` and `oth run` never install hooks, they only update ones that are already installed, for example after the folder was moved. A hook sends nothing unless the daemon at its address serves the same project. `oth uninstall` removes the hooks. If port 8765 is taken, use another one with `oth serve --port 8766` and `oth run --url http://127.0.0.1:8766`.

## How breakpoints work

A breakpoint is about what happens to a file, not about the command that does it. OffTheHook never reads a command to guess its effect.

| Breakpoint | Pauses before |
| --- | --- |
| Read | A file's contents become available to a program: it is opened for reading, run, or moved or linked elsewhere |
| Write | A file is created or its contents are written |
| Edit | An existing file is changed, moved, or deleted |
| Search | A folder is listed |

**With `oth run` on Linux**, the kernel suspends a program inside the system call that would open or change a file, and OffTheHook decides whether it continues. Every program must make that call, so a new command, language, or model needs no support. The supervision is inherited by every child process and cannot be switched off from inside. System calls that a later Linux version adds are refused until OffTheHook knows them, so programs fall back to the ones it watches. Harness tools such as Claude Code's `Read` pause at the hook, before the tool starts. If you deny a file, the program gets "Permission denied" and the model is told why.

**Without it** (macOS, Windows, or a harness started on its own), OffTheHook sees only the hooks. A tool that declares its file is matched exactly. For anything else, such as a shell command or an unknown tool, a breakpoint that the call could reach pauses *as a precaution*. You get extra pauses rather than missed ones. The debugger shows **File access: Not watched**.

**For exact breakpoints on macOS or Windows**, run both `oth serve` and `oth run` inside Linux, for example in WSL 2 or a container. Docker's default settings are enough. Publish the port so that the debugger UI can reach the daemon:

```bash
docker run -it -p 127.0.0.1:8765:8765 -v "$PWD":/ws -w /ws <image with OffTheHook and your harness> bash
oth install /ws --harness claude
oth serve /ws --host 0.0.0.0 &
oth run -- claude
```

Whether `Brief.md` and `brief.md` are the same file is asked of the folder itself, so breakpoints also hold on file systems that ignore case.

Limits:

- A breakpoint watches a file, not its contents. A copy made earlier or an old version in the git history (`git show HEAD:file`) can be read without a pause.
- This is a debugger, not a security sandbox. A program that works against you could swap a path after it was checked.
- Only the harness and the programs it starts are watched. Work handed to something already running, such as the Docker daemon, is not seen.
- `sudo` and other setuid programs do not gain privileges under `oth run`.
- Workspace rules block the harness's own tools in Debug mode. When a program breaks a rule, that is recorded, and a **Policy violation** breakpoint can pause it.
- Codex runs project hooks only in folders it trusts. Approve them with `/hooks` in Codex. Without hooks, `oth run` still pauses, but cannot name the tool call.
- The harness's own command timeout keeps running during a pause. For Claude Code, `oth run` raises the default to 10 minutes unless `BASH_DEFAULT_TIMEOUT_MS` is set.
- `oth run` needs Linux 5.9 or later on x86-64, ARM64, or RISC-V. If `kernel.yama.ptrace_scope` is 2 or higher, it also needs root. Elsewhere it starts the harness without the supervisor and says so.
