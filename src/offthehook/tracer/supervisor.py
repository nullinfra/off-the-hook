"""Watches one harness and its descendants, and stops them at breakpoints.

The daemon decides; this process only knows which accesses it has to ask about. Every message that
changes that (`policy`) is acknowledged, so when the daemon says a breakpoint is set or lets a tool
call start, each later access is already being checked against it.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from offthehook.debugger.access import CONTENT, Access
from offthehook.debugger.breakpoints import Breakpoint, BreakpointKind
from offthehook.protocol.events import ToolVerb
from offthehook.tracer.effects import EffectReader, Unreadable
from offthehook.tracer.seccomp import Listener, Notification

_Process = tuple[int, int]  # The start time tells apart two processes that got the same id.
_SHIM = re.compile(r'"[^"]+" -P -m offthehook\.server\.shim \w+ \w+ --url \S+ --workspace "[^"]+"')
_FIRST_HOOK_SECONDS = 20.0


class ProcessTree:
    """Tells the agent's processes from the harness's own.

    While a tool call runs, everything counts as the agent's. Between calls, only processes that a
    call left behind do, along with any process whose origin can no longer be determined.
    """

    def __init__(self, harness_pid: int) -> None:
        self.harness = harness_pid
        self._agent: set[_Process] = set()
        self._helpers: set[_Process] = set()

    def lineage(self, tid: int) -> list[_Process]:
        """The process and its ancestors, ending with the harness or below the supervisor."""
        chain: list[_Process] = []
        pid = _thread_group(tid)
        while pid > 1 and pid != os.getpid():
            stat = _stat(pid)
            if stat is None:
                break
            parent, started = stat
            chain.append((pid, started))
            if pid == self.harness:
                break
            pid = parent
        return chain

    def is_agent(self, chain: list[_Process], calls_open: bool) -> bool:
        if calls_open:
            return True
        if any(process in self._agent for process in chain):
            return True
        if any(process in self._helpers for process in chain):
            return False
        return not chain or chain[-1][0] != self.harness

    def started(self, chain: list[_Process], during_call: bool) -> None:
        """Remember when a process first ran a program, which is what decides whose it is."""
        if not chain or chain[0][0] == self.harness:
            return
        if any(process in self._helpers for process in chain):
            self._helpers.add(chain[0])
        elif during_call or any(process in self._agent for process in chain):
            self._agent.add(chain[0])
        elif chain[-1][0] == self.harness:
            self._helpers.add(chain[0])


class Supervisor:
    def __init__(
        self,
        listener: Listener,
        harness_pid: int,
        daemon_url: str,
        tracer_id: str,
        expects_hooks: bool,
    ) -> None:
        self.listener = listener
        self.tree = ProcessTree(harness_pid)
        self._url = re.sub(r"^http", "ws", daemon_url.rstrip("/")) + "/ws/tracer?" + urlencode({"id": tracer_id})
        self._first_hook_due = time.monotonic() + _FIRST_HOOK_SECONDS if expects_hooks else 0.0
        self._lock = threading.Lock()
        self._socket: Any = None
        self._reader: EffectReader | None = None
        self._breakpoints: list[Breakpoint] = []
        self._hooked = False  # A hook has arrived, so the harness does run them.
        self._prompted = False  # The first turn has begun, so tool calls are announced from here on.
        self._calls_open = False
        self._waiting: dict[int, int] = {}  # Request number to the suspended call.
        self._observed: list[dict[str, Any]] = []
        self._reported: set[tuple[Access, int]] = set()
        self._requests = 0
        self._sending = threading.RLock()  # Messages must arrive in the order in which things happened.

    # --- Suspended calls ---

    def run(self) -> None:
        """Handle suspended calls until every supervised process has ended."""
        while (call := self.listener.receive()) is not None:
            try:
                held = self._handle(call)
            except OSError:
                held = False  # The process ended while it was being inspected.
            except Exception as error:  # A defect here must not freeze the harness, but it must be seen.
                self._report_error(call, error)
                held = False
            if not held:
                self.listener.allow(call.id)

    def _handle(self, call: Notification) -> bool:
        with self._lock:
            reader, breakpoints, calls_open = self._reader, self._breakpoints, self._calls_open
            prompted = self._prompted
            starting = not prompted and (self._hooked or time.monotonic() < self._first_hook_due)
        if reader is None:
            return False  # Not connected to a daemon, so there are no breakpoints.
        is_exec = call.call.startswith("exec")
        if is_exec:
            reader.forget()  # Sandboxes finish setting up their mounts before they start a program.
        try:
            accesses: list[Access] | None = reader.effects(call)
        except Unreadable:
            accesses = None
        if not accesses and accesses is not None:
            return False

        chain = self.tree.lineage(call.tid)
        if is_exec:
            self.tree.started(chain, during_call=prompted and calls_open)
        # Before the first turn, and without hooks, there are no tool calls to go by, so everything counts.
        if not self.tree.is_agent(chain, calls_open or not prompted) or _is_hook_shim(chain):
            return False
        if is_exec and chain and chain[0][0] == self.tree.harness:
            return False  # The harness itself is starting.
        if starting:
            # A harness loads settings and instructions while it starts. Only a breakpoint on a location,
            # rather than on every read, is meant for that.
            breakpoints = [bp for bp in breakpoints if bp.kind != BreakpointKind.TOOL_VERB]

        root = next((process for process in reversed(chain) if process[0] != self.tree.harness), None)
        report = {
            "accesses": None if accesses is None else [access.to_wire() for access in accesses],
            "root": None if root is None else f"{root[0]}:{root[1]}",
            "program": _name(chain[0][0] if chain else call.tid),
            "starting": starting,
        }
        if self._must_ask(accesses, breakpoints, Path(reader.workspace)):
            with self._lock:
                if self._socket is None:
                    return False
                self._requests += 1
                request = self._requests
                self._waiting[request] = call.id
            with self._sending:
                self._flush()
                sent = self._send({"type": "access", "id": request, **report})
            if sent:
                return True
            with self._lock:  # The connection broke; whoever removes the request answers the call.
                return self._waiting.pop(request, None) is None
        if not starting:
            self._observe(accesses or [], root, report)
        return False

    @staticmethod
    def _must_ask(accesses: list[Access] | None, breakpoints: list[Breakpoint], workspace: Path) -> bool:
        for bp in breakpoints:
            if accesses is None:
                if bp.could_concern(ToolVerb.RUN_CMD):
                    return True
                continue
            for access in accesses:
                if bp.concerns(access, workspace) is not None:
                    return True
                if bp.kind in {BreakpointKind.STAGE_ENTER, BreakpointKind.VIOLATION}:
                    if access.verbs & CONTENT and not access.is_internal:
                        return True
        return False

    def _observe(self, accesses: list[Access], root: _Process | None, report: dict[str, Any]) -> None:
        """Report an access that nothing stops, once per tool call and process."""
        new = []
        for access in accesses:
            key = (access, root[0] if root else 0)
            repeated = self._prompted and key in self._reported
            if access.verbs & CONTENT and not access.is_internal and not repeated:
                self._reported.add(key)
                new.append(access.to_wire())
        if new:
            with self._lock:
                self._observed.append({**report, "accesses": new})

    def _report_error(self, call: Notification, error: Exception) -> None:
        self._send({"type": "error", "message": f"Could not inspect {call.call}: {type(error).__name__}: {error}"})

    # --- Connection to the daemon ---

    def connect(self) -> bool:
        """Connect and wait for the first policy, so that the harness starts with its breakpoints set."""
        from websockets.sync.client import connect

        try:
            self._socket = connect(self._url, proxy=None, open_timeout=5, max_size=None)
            self._receive(self._socket.recv(timeout=5))
        except Exception:
            self._disconnect()
            return False
        return self._reader is not None

    def serve_connection(self) -> None:
        """Exchange messages with the daemon and reconnect whenever it restarts."""
        while True:
            if self._socket is None and not self.connect():
                time.sleep(1)
                continue
            try:
                self._receive(self._socket.recv(timeout=0.1))
            except TimeoutError:
                self._flush()
                self._withdraw_ended_calls()
            except Exception:
                self._disconnect()

    def _receive(self, raw: str | bytes) -> None:
        message = json.loads(raw)
        if message["type"] == "verdict":
            with self._lock:
                call = self._waiting.pop(message["id"], None)
            if call is not None:
                (self.listener.allow if message["allow"] else self.listener.refuse)(call)
        elif message["type"] == "policy":
            reader = self._reader
            if reader is None or reader.workspace != message["workspace"]:
                reader = EffectReader(message["workspace"])
            with self._lock:
                reader.forget()
                self._reader = reader
                self._breakpoints = [Breakpoint.model_validate(item) for item in message["breakpoints"]]
                self._hooked, self._prompted = message["hooked"], message["prompted"]
                self._calls_open = message["calls_open"]
            self._flush()
            if message["new_call"]:
                self._reported = set()
            self._send({"type": "ack", "revision": message["revision"]})

    def _flush(self) -> None:
        with self._sending:
            with self._lock:
                items, self._observed = self._observed, []
            if items:
                self._send({"type": "observed", "items": items})

    def _withdraw_ended_calls(self) -> None:
        """Tell the daemon about paused processes that were killed, for example by a tool timeout."""
        with self._lock:
            ended = [request for request, call in self._waiting.items() if not self.listener.is_waiting(call)]
            for request in ended:
                del self._waiting[request]
        for request in ended:
            self._send({"type": "withdrawn", "id": request})

    def _send(self, message: dict[str, Any]) -> bool:
        socket = self._socket
        if socket is None:
            return False
        try:
            socket.send(json.dumps(message))
            return True
        except Exception:
            return False

    def _disconnect(self) -> None:
        """Without a daemon nobody can resume a paused call, so release all of them."""
        with self._lock:
            socket, self._socket, self._reader = self._socket, None, None
            released, self._waiting = list(self._waiting.values()), {}
            self._observed = []
        for call in released:
            self.listener.allow(call)
        if socket is not None:
            try:
                socket.close()
            except Exception:
                pass


def _thread_group(tid: int) -> int:
    try:
        with open(f"/proc/{tid}/status", encoding="utf-8", errors="replace") as file:
            return next(int(line.split()[1]) for line in file if line.startswith("Tgid:"))
    except (OSError, StopIteration):
        return 0


def _stat(pid: int) -> tuple[int, int] | None:
    """The parent and the start time of a process."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as file:
            fields = file.read().rpartition(")")[2].split()
    except OSError:
        return None
    return int(fields[1]), int(fields[19])


def _name(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as file:
            return file.read().strip()
    except OSError:
        return ""


def _is_hook_shim(chain: list[_Process]) -> bool:
    """Whether this is OffTheHook's own hook, or the shell that a harness starts it with."""
    if not chain:
        return False
    try:
        with open(f"/proc/{chain[0][0]}/cmdline", "rb") as file:
            args = os.fsdecode(file.read()).rstrip("\0").split("\0")
    except OSError:
        return False
    if args[1:4] == ["-P", "-m", "offthehook.server.shim"]:
        return True
    return len(args) == 3 and args[1].startswith("-") and _SHIM.fullmatch(args[2]) is not None


__all__ = ["ProcessTree", "Supervisor"]

if sys.platform != "linux":  # pragma: no cover
    raise ImportError("Supervision needs Linux. Use offthehook.tracer.launcher, which falls back to hooks.")
