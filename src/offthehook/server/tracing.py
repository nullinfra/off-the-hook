"""The daemon's end of the connection to a supervisor."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from offthehook.debugger.access import Access
from offthehook.engine.calls import Observation
from offthehook.engine.session import ICMEngine

logger = logging.getLogger(__name__)
_ACK_SECONDS = 10.0


class TracerLink:
    def __init__(self, engine: ICMEngine, ws: WebSocket, tracer_id: str) -> None:
        self.id = tracer_id
        self.hooked = False
        self.prompted = False
        self._engine = engine
        self._ws = ws
        self._revision = 0
        self._acks: dict[int, asyncio.Future[None]] = {}
        self._decisions: dict[int, asyncio.Task[None]] = {}

    async def sync(self, new_call: bool = False) -> None:
        self._revision += 1
        revision = self._revision
        ack = self._acks[revision] = asyncio.get_running_loop().create_future()
        try:
            await self._ws.send_json(
                {
                    "type": "policy",
                    "revision": revision,
                    "workspace": str(self._engine.workspace_root),
                    "breakpoints": [bp.model_dump(mode="json") for bp in self._engine.breakpoints.list() if bp.enabled],
                    "hooked": self.hooked,
                    "prompted": self.prompted,
                    "calls_open": bool(self._engine.calls.running(self.id)),
                    "new_call": new_call,
                }
            )
            await asyncio.wait_for(ack, _ACK_SECONDS)
        except Exception:
            # Without an answer nothing is known about this supervisor any more, so stop relying on it.
            # Its harness is then treated as unsupervised, which pauses calls it cannot see into.
            logger.warning("Lost the supervisor %s", self.id)
            await self._engine.remove_tracer(self.id)
        finally:
            self._acks.pop(revision, None)

    async def serve(self) -> None:
        await self._engine.add_tracer(self)
        first_sync = asyncio.create_task(self.sync())
        try:
            while True:
                await self._receive(await self._ws.receive_json())
        finally:
            for task in [first_sync, *self._decisions.values()]:
                task.cancel()
            for ack in self._acks.values():
                if not ack.done():
                    ack.set_exception(ConnectionError("The supervisor disconnected."))
            if self._engine.tracers.get(self.id) is self:
                await self._engine.remove_tracer(self.id)

    async def _receive(self, message: dict[str, Any]) -> None:
        kind = message["type"]
        if kind == "ack":
            ack = self._acks.get(message["revision"])
            if ack and not ack.done():
                ack.set_result(None)
        elif kind == "observed":
            await self._engine.handle_observations(self.id, [_observation(item) for item in message["items"]])
        elif kind == "access":
            request = message["id"]
            task = asyncio.create_task(self._decide(request, _observation(message)))
            self._decisions[request] = task
            task.add_done_callback(lambda _: self._decisions.pop(request, None))
        elif kind == "withdrawn":
            if task := self._decisions.get(message["id"]):
                task.cancel()
        elif kind == "error":
            logger.error("Supervisor %s: %s", self.id, message["message"])

    async def _decide(self, request: int, seen: Observation) -> None:
        try:
            allow = await self._engine.handle_access(self.id, seen)
        except Exception:
            logger.exception("Could not decide on an access")
            allow = True  # A defect here must not freeze the harness for good.
        await self._ws.send_json({"type": "verdict", "id": request, "allow": allow})


def _observation(message: dict[str, Any]) -> Observation:
    accesses = message["accesses"]
    return Observation(
        accesses=None if accesses is None else [Access.from_wire(item) for item in accesses],
        root=message["root"],
        program=message["program"],
        starting=message["starting"],
    )


async def serve_tracer(engine: ICMEngine, ws: WebSocket, tracer_id: str) -> None:
    await ws.accept()
    try:
        await TracerLink(engine, ws, tracer_id).serve()
    except WebSocketDisconnect:
        pass
