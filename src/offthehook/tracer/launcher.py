"""Start a harness so that its file accesses can be stopped.

Three processes are involved. The one the user started waits and passes signals on. Its child is the
supervisor, and the supervisor's child becomes the harness. The supervisor is separate so that it can
outlive the harness: a job left in the background still needs someone to answer its system calls.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from typing import NoReturn
from uuid import uuid4

from offthehook.adapters.installer import installed_harnesses, repair_hooks
from offthehook.protocol.events import HarnessName
from offthehook.tracer import seccomp

TRACER_VARIABLE = "OFFTHEHOOK_TRACER"
_PROGRAMS = {"agy": HarnessName.ANTIGRAVITY}  # Harnesses whose program is not called what they are.


def launch(command: list[str], url: str = "http://127.0.0.1:8765", harness: str = "auto") -> int:
    """Run a command and return its exit code."""
    known = _harness_name(command[0]) if harness == "auto" else None if harness == "none" else HarnessName(harness)
    workspace = _daemon_workspace(url)
    if workspace is None:
        _say(f"No daemon answers at {url}. Breakpoints start working once `oth serve` runs.")
    elif known:
        if problem := _not_set_up(known, workspace, url):
            _say(problem)
            return 2
        repair_hooks(workspace, url)

    environment = dict(os.environ)
    if known == HarnessName.CLAUDE:
        # A paused command keeps running into Claude Code's own limit of two minutes. Allow ten.
        environment.setdefault("BASH_DEFAULT_TIMEOUT_MS", "600000")

    if os.environ.get(TRACER_VARIABLE):
        return _run_plainly(command, environment)  # Already supervised from further up.
    reason = seccomp.unsupported_reason()
    if reason is None:
        return _launch_supervised(command, url, known, environment)
    _say(f"File accesses cannot be observed here: {reason}.")
    _say("Breakpoints will pause every call that might reach them." if known else "Breakpoints need hooks here.")
    return _run_plainly(command, environment)


def _not_set_up(harness: HarnessName, workspace: str, url: str) -> str | None:
    """Why this harness cannot be debugged here yet. Installing hooks is left to the user."""
    here = Path.cwd().resolve()
    if not here.is_relative_to(Path(workspace).resolve()):
        return (
            f"The daemon at {url} serves {workspace}, not this folder.\n"
            "Start one for this project with `oth serve . --port 8766` and add `--url http://127.0.0.1:8766` here."
        )
    if harness not in installed_harnesses(workspace):
        return (
            f"OffTheHook is not installed in {workspace}.\n"
            f'Install it with: oth install "{workspace}" --harness {harness.value}'
        )
    return None


def _run_plainly(command: list[str], environment: dict[str, str]) -> int:
    # Windows only finds .exe files by itself, and npm installs harnesses as .cmd files.
    program = shutil.which(command[0])
    if program is None:
        _say(f"command not found: {command[0]}")
        return 127
    return subprocess.call([program, *command[1:]], env=environment)


def _say(text: str) -> None:
    print(f"offthehook: {text}", file=sys.stderr)


def _harness_name(program: str) -> HarnessName | None:
    name = Path(program).stem.lower()
    return _PROGRAMS.get(name) or next((h for h in HarnessName if h != HarnessName.GENERIC and h.value == name), None)


def _daemon_workspace(url: str) -> str | None:
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/api/health", timeout=3) as response:
            return json.load(response)["workspace_root"]
    except (OSError, ValueError, KeyError):
        return None


def _launch_supervised(command: list[str], url: str, known: HarnessName | None, environment: dict[str, str]) -> int:
    status_reader, status_writer = os.pipe()
    supervisor = os.fork()
    if supervisor == 0:
        os.close(status_reader)
        try:
            _supervise(command, url, known, environment, status_writer)
        except BaseException as error:
            _report(status_writer, error=f"{type(error).__name__}: {error}")
        os._exit(1)

    os.close(status_writer)
    harness_pid = 0

    def forward(number: int, _frame: object) -> None:
        if harness_pid:
            os.kill(harness_pid, number)

    # The terminal already sends these two to the harness, which is in the same process group.
    for number in (signal.SIGINT, signal.SIGQUIT):
        signal.signal(number, signal.SIG_IGN)
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, forward)

    with os.fdopen(status_reader, encoding="utf-8") as statuses:
        for line in statuses:
            status = json.loads(line)
            if "pid" in status:
                harness_pid = status["pid"]
            elif "stopped" in status:
                os.kill(os.getpid(), signal.SIGSTOP)  # Lets the shell take over, until `fg`.
                os.kill(harness_pid, signal.SIGCONT)
            elif "unsupervised" in status:
                _say(f"File accesses cannot be observed here: {status['unsupervised']}.")
            elif "error" in status:
                _say(status["error"])
                return 1
            elif "exit" in status:
                return status["exit"]
    _say("The supervisor stopped unexpectedly.")
    return 1


def _report(writer: int, **status: object) -> None:
    try:
        os.write(writer, (json.dumps(status) + "\n").encode())
    except OSError:
        pass  # The launcher was killed.


def _supervise(
    command: list[str], url: str, known: HarnessName | None, environment: dict[str, str], status: int
) -> NoReturn:
    from offthehook.tracer.supervisor import Supervisor

    seccomp.become_subreaper()
    tracer_id = uuid4().hex
    ours, theirs = socket.socketpair()
    harness = os.fork()
    if harness == 0:
        _become_harness(command, {**environment, TRACER_VARIABLE: tracer_id}, theirs, status)
    theirs.close()
    _report(status, pid=harness)

    # Signals to the whole group are meant for the harness, which cannot open files once this process ends.
    for number in (
        *(signal.SIGINT, signal.SIGQUIT, signal.SIGTERM, signal.SIGHUP),
        *(signal.SIGTSTP, signal.SIGTTOU, signal.SIGTTIN),
    ):
        signal.signal(number, signal.SIG_IGN)

    message, descriptors, _, _ = socket.recv_fds(ours, 4096, 1)
    if descriptors:
        listener = seccomp.Listener(descriptors[0])
        supervisor = Supervisor(listener, harness, url, tracer_id, expects_hooks=known is not None)
        supervisor.connect()
        threading.Thread(target=supervisor.serve_connection, daemon=True).start()
    elif message:
        _report(status, unsupervised=message.decode())

    # Let go of the terminal and pipes, so that whoever reads them is not kept waiting.
    null = os.open(os.devnull, os.O_RDWR)
    for descriptor in (0, 1, 2):
        os.dup2(null, descriptor)

    reaper = threading.Thread(target=_reap, args=(harness, status), daemon=True)
    reaper.start()
    if descriptors:
        supervisor.run()
    reaper.join()
    os._exit(0)


def _become_harness(command: list[str], environment: dict[str, str], channel: socket.socket, status: int) -> NoReturn:
    os.close(status)
    for number in (signal.SIGPIPE, signal.SIGXFSZ):  # Python ignores these, which a program would inherit.
        signal.signal(number, signal.SIG_DFL)
    try:
        try:
            seccomp.install_and_send_listener(channel)
        except OSError as error:
            # Without a supervisor the daemon must not be told that there is one.
            environment.pop(TRACER_VARIABLE, None)
            channel.send(f"the kernel refused ({os.strerror(error.errno or 0)})".encode())
        channel.close()
        os.execvpe(command[0], command, environment)
    except FileNotFoundError:
        print(f"offthehook: command not found: {command[0]}", file=sys.stderr)
        os._exit(127)
    except OSError as error:
        print(f"offthehook: {command[0]}: {error.strerror}", file=sys.stderr)
        os._exit(126)
    finally:
        os._exit(1)


def _reap(harness: int, status: int) -> None:
    """Collect ended processes, including orphans, and pass on what happens to the harness."""
    while True:
        try:
            pid, result = os.waitpid(-1, os.WUNTRACED)
        except ChildProcessError:
            return
        if pid != harness:
            continue
        if os.WIFSTOPPED(result):
            _report(status, stopped=True)
        else:
            code = os.waitstatus_to_exitcode(result)
            _report(status, exit=128 - code if code < 0 else code)
            os.close(status)
