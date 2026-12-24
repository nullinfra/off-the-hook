from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Awaitable, Callable

from watchfiles import awatch

from offthehook.workspace.parser import SKIP_DIRS


async def watch_workspace(
    workspace_root: str | Path,
    on_change: Callable[[list[str]], Awaitable[None] | None],
    stop_event: asyncio.Event | None = None,
) -> None:
    """Async filesystem watcher that notifies when ICM files or check.md change on disk."""
    root = Path(workspace_root).resolve()

    def _filter(_change: object, path_str: str) -> bool:
        rel_parts = Path(path_str).relative_to(root).parts
        return not any(part in SKIP_DIRS for part in rel_parts)

    async for changes in awatch(root, watch_filter=_filter, stop_event=stop_event):
        changed_paths = sorted({Path(path).relative_to(root).as_posix() for _change, path in changes})
        if not changed_paths:
            continue
        started = time.monotonic()
        res = on_change(changed_paths)
        if asyncio.iscoroutine(res):
            await res
        # Reading a large workspace again takes time, during which paused programs cannot be answered.
        # Later changes are collected meanwhile and arrive together.
        await asyncio.sleep(min(5.0, 5 * (time.monotonic() - started)))
