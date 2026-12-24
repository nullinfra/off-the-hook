from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Iterable

from offthehook.adapters.antigravity import AntigravityAdapter
from offthehook.adapters.base import BaseHarnessAdapter
from offthehook.adapters.claude import ClaudeCodeAdapter
from offthehook.adapters.codex import CodexAdapter
from offthehook.protocol.events import HarnessName

ADAPTERS: dict[HarnessName, BaseHarnessAdapter] = {
    HarnessName.ANTIGRAVITY: AntigravityAdapter(),
    HarnessName.CLAUDE: ClaudeCodeAdapter(),
    HarnessName.CODEX: CodexAdapter(),
}


def get_adapter(harness: HarnessName | str) -> BaseHarnessAdapter:
    key = HarnessName(harness) if isinstance(harness, str) else harness
    if key not in ADAPTERS:
        raise ValueError(f"Unsupported harness: {harness}")
    return ADAPTERS[key]


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


_CONFIGS = {
    HarnessName.ANTIGRAVITY: ".agents/hooks.json",
    HarnessName.CLAUDE: ".claude/settings.json",
    HarnessName.CODEX: ".codex/hooks.json",
}
_EVENTS = (
    *("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop"),
    *("PreInvocation", "PostInvocation"),
)


def _shim_cmd(python_exe: str, harness: str, event: str, daemon_url: str, workspace: Path) -> str:
    # -P keeps files in the workspace from shadowing the modules the shim imports.
    return (
        f'"{python_exe}" -P -m offthehook.server.shim {harness} {event} '
        f'--url {daemon_url} --workspace "{workspace}"'
    )


def install_hooks(
    workspace_root: str | Path,
    harnesses: Iterable[HarnessName | str] = (HarnessName.ANTIGRAVITY, HarnessName.CLAUDE, HarnessName.CODEX),
    daemon_url: str = "http://127.0.0.1:8765",
    python_executable: str | None = None,
    timeout_seconds: int = 300,
    claude_use_http: bool = False,
) -> dict[str, str]:
    """Safely merge OffTheHook lifecycle hooks into workspace config files."""
    root = Path(workspace_root).resolve()
    py = python_executable or sys.executable
    written: dict[str, str] = {}

    for h in harnesses:
        harness = HarnessName(h) if isinstance(h, str) else h

        if harness == HarnessName.ANTIGRAVITY:
            cfg_path = root / ".agents" / "hooks.json"
            data = _load_json(cfg_path)
            data["offthehook"] = {
                "enabled": True,
                "SessionStart": [
                    {
                        "type": "command",
                        "command": _shim_cmd(py, "antigravity", "SessionStart", daemon_url, root),
                        "timeout": timeout_seconds,
                    }
                ],
                "PreToolUse": [
                    {
                        "matcher": "*",
                        "hooks": [
                            {
                                "type": "command",
                                "command": _shim_cmd(py, "antigravity", "PreToolUse", daemon_url, root),
                                "timeout": timeout_seconds,
                            }
                        ],
                    }
                ],
                "PostToolUse": [
                    {
                        "matcher": "*",
                        "hooks": [
                            {
                                "type": "command",
                                "command": _shim_cmd(py, "antigravity", "PostToolUse", daemon_url, root),
                                "timeout": timeout_seconds,
                            }
                        ],
                    }
                ],
                "PreInvocation": [
                    {
                        "type": "command",
                        "command": _shim_cmd(py, "antigravity", "PreInvocation", daemon_url, root),
                        "timeout": timeout_seconds,
                    }
                ],
                "PostInvocation": [
                    {
                        "type": "command",
                        "command": _shim_cmd(py, "antigravity", "PostInvocation", daemon_url, root),
                        "timeout": timeout_seconds,
                    }
                ],
                "Stop": [
                    {
                        "type": "command",
                        "command": _shim_cmd(py, "antigravity", "Stop", daemon_url, root),
                        "timeout": timeout_seconds,
                    }
                ],
            }
            _save_json(cfg_path, data)
            written[harness.value] = str(cfg_path)

        elif harness == HarnessName.CLAUDE:
            cfg_path = root / ".claude" / "settings.json"
            data = _load_json(cfg_path)
            hooks = data.setdefault("hooks", {})
            for ev in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop"):
                handler: dict[str, Any]
                if claude_use_http:
                    handler = {"type": "http", "url": f"{daemon_url.rstrip('/')}/hook/claude/{ev}"}
                else:
                    handler = {
                        "type": "command",
                        "command": _shim_cmd(py, "claude", ev, daemon_url, root),
                        "timeout": timeout_seconds,
                    }
                entry: dict[str, Any] = {"hooks": [handler]}
                if ev in {"PreToolUse", "PostToolUse", "PostToolUseFailure"}:
                    entry = {"matcher": "*", "hooks": [handler]}
                existing = [
                    item
                    for item in hooks.get(ev, [])
                    if "offthehook" not in json.dumps(item)
                ]
                existing.append(entry)
                hooks[ev] = existing
            _save_json(cfg_path, data)
            written[harness.value] = str(cfg_path)

        elif harness == HarnessName.CODEX:
            cfg_path = root / ".codex" / "hooks.json"
            data = _load_json(cfg_path)
            hooks = data.setdefault("hooks", {})
            for ev in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"):
                handler = {
                    "type": "command",
                    "command": _shim_cmd(py, "codex", ev, daemon_url, root),
                    "timeout": timeout_seconds,
                }
                entry = {"matcher": "*", "hooks": [handler]} if ev in {"PreToolUse", "PostToolUse"} else {"hooks": [handler]}
                existing = [
                    item
                    for item in hooks.get(ev, [])
                    if "offthehook" not in json.dumps(item)
                ]
                existing.append(entry)
                hooks[ev] = existing
            _save_json(cfg_path, data)
            written[harness.value] = str(cfg_path)

    return written


def uninstall_hooks(
    workspace_root: str | Path,
    harnesses: Iterable[HarnessName | str] = (HarnessName.ANTIGRAVITY, HarnessName.CLAUDE, HarnessName.CODEX),
) -> list[str]:
    """Remove OffTheHook entries without disturbing other user hooks."""
    root = Path(workspace_root).resolve()
    modified: list[str] = []

    for h in harnesses:
        harness = HarnessName(h) if isinstance(h, str) else h
        if harness == HarnessName.ANTIGRAVITY:
            cfg_path = root / ".agents" / "hooks.json"
            if cfg_path.is_file():
                data = _load_json(cfg_path)
                if "offthehook" in data:
                    del data["offthehook"]
                    _save_json(cfg_path, data)
                    modified.append(str(cfg_path))
        elif harness in {HarnessName.CLAUDE, HarnessName.CODEX}:
            cfg_path = root / (".claude/settings.json" if harness == HarnessName.CLAUDE else ".codex/hooks.json")
            if cfg_path.is_file():
                data = _load_json(cfg_path)
                hooks = data.get("hooks", {})
                changed = False
                for ev in list(hooks.keys()):
                    filtered = [item for item in hooks[ev] if "offthehook" not in json.dumps(item)]
                    if len(filtered) != len(hooks[ev]):
                        changed = True
                        if filtered:
                            hooks[ev] = filtered
                        else:
                            del hooks[ev]
                if changed:
                    _save_json(cfg_path, data)
                    modified.append(str(cfg_path))
    return modified


def installed_harnesses(workspace_root: str | Path) -> list[HarnessName]:
    """The harnesses whose hooks were installed in this workspace."""
    root = Path(workspace_root)
    return [
        name
        for name, config in _CONFIGS.items()
        if _shim_commands(data := _load_json(root / config)) or "/hook/claude/" in json.dumps(data.get("hooks"))
    ]


def repair_hooks(workspace_root: str | Path, daemon_url: str) -> list[str]:
    """Update hooks that were installed for another Python, folder or address. Never installs new ones.

    A harness ignores a hook command that cannot start, and a hook ignores a daemon of another workspace.
    So after a folder was moved, for example, breakpoints would silently stop working.
    """
    root = Path(workspace_root).resolve()
    outdated: list[str] = []
    for harness in installed_harnesses(root):
        current = {_shim_cmd(sys.executable, harness.value, event, daemon_url, root) for event in _EVENTS}
        if not current.issuperset(_shim_commands(_load_json(root / _CONFIGS[harness]))):
            install_hooks(root, harnesses=[harness], daemon_url=daemon_url)
            outdated.append(harness.value)
    return outdated


def _shim_commands(data: Any) -> list[str]:
    if isinstance(data, dict):
        command = data.get("command")
        if isinstance(command, str) and "offthehook.server.shim" in command:
            return [command]
        return [found for value in data.values() for found in _shim_commands(value)]
    return [found for value in data for found in _shim_commands(value)] if isinstance(data, list) else []
