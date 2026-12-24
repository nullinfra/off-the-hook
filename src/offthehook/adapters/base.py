from __future__ import annotations

import os
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from offthehook.protocol.decisions import ControlDecision, HarnessWireResponse
from offthehook.protocol.events import CanonicalEvent, HarnessName
from offthehook.workspace.names import on_disk


def normalize_workspace_path(raw_path: str | None, workspace_root: Path | None, cwd: str | None = None) -> str | None:
    if not raw_path or not isinstance(raw_path, str):
        return None
    p = Path(raw_path)
    if not p.is_absolute():
        base = Path(cwd) if cwd else (workspace_root or Path.cwd())
        p = (base / p).resolve()
    else:
        p = p.resolve()

    if workspace_root is not None:
        ws = workspace_root.resolve()
        try:
            return on_disk(ws, os.path.relpath(p, ws).replace(os.sep, "/"))
        except ValueError:  # Another drive on Windows.
            return p.as_posix()
    return p.as_posix()


class BaseHarnessAdapter(ABC):
    name: HarnessName

    @abstractmethod
    def parse_event(
        self,
        raw_event_name: str,
        payload: dict[str, Any],
        workspace_root: Path | None = None,
    ) -> CanonicalEvent:
        """Convert a native harness stdin JSON payload into a CanonicalEvent."""

    @abstractmethod
    def format_decision(
        self,
        event: CanonicalEvent,
        decision: ControlDecision,
    ) -> HarnessWireResponse:
        """Convert a ControlDecision into the exact exit_code/stdout/stderr expected by the harness."""
