"""OffTheHook acts only in projects where somebody installed it."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from offthehook.adapters import install_hooks, uninstall_hooks
from offthehook.adapters.installer import installed_harnesses, repair_hooks
from offthehook.tracer.launcher import launch


class Server:
    """Something that listens on a port: a daemon for `workspace`, or an unrelated program."""

    def __init__(self, workspace: Path | None) -> None:
        self.posts: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.answer({"error": "Unknown action"} if workspace is None else {"workspace_root": str(workspace)})

            def do_POST(self) -> None:
                outer.posts.append(self.path)
                self.answer({"exit_code": 2, "stderr_text": "blocked"})

            def answer(self, data: dict) -> None:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            def log_message(self, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def serve() -> Iterator[type[Server]]:
    started: list[Server] = []

    def start(workspace: Path | None) -> Server:
        started.append(Server(workspace))
        return started[-1]

    yield start
    for item in started:
        item.server.shutdown()
        item.server.server_close()


@pytest.fixture
def projects(tmp_path: Path) -> tuple[Path, Path]:
    for name in ("mine", "other"):
        (tmp_path / name).mkdir()
    return tmp_path / "mine", tmp_path / "other"


def run_hook(workspace: Path, url: str, event: str = "Stop") -> int:
    command = [sys.executable, "-P", "-m", "offthehook.server.shim", "claude", event]
    return subprocess.run([*command, "--url", url, "--workspace", str(workspace)], input=b"{}", capture_output=True).returncode


def test_a_hook_only_talks_to_the_daemon_of_its_project(serve: type[Server], projects: tuple[Path, Path]) -> None:
    mine, other = projects
    for server in (serve(other), serve(None)):  # A daemon for another project, and a program that is not ours.
        assert run_hook(mine, server.url) == 0
        assert server.posts == []
    right = serve(mine)
    assert run_hook(mine, right.url) == 2
    assert right.posts == ["/hook/claude/Stop"]


def test_running_never_installs(
    serve: type[Server], projects: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    mine, other = projects
    monkeypatch.chdir(mine)
    assert launch([sys.executable, "-c", ""], serve(mine).url, "claude") == 2
    assert "oth install" in capfd.readouterr().err
    assert launch([sys.executable, "-c", ""], serve(other).url, "claude") == 2
    assert "not this folder" in capfd.readouterr().err
    assert list(mine.iterdir()) == list(other.iterdir()) == []


def test_serving_repairs_but_never_installs(projects: tuple[Path, Path]) -> None:
    mine, other = projects
    assert repair_hooks(mine, "http://127.0.0.1:1") == [] and list(mine.iterdir()) == []
    install_hooks(mine, harnesses=["claude"], daemon_url="http://127.0.0.1:1")
    assert [name.value for name in installed_harnesses(mine)] == ["claude"]
    assert repair_hooks(mine, "http://127.0.0.1:1") == []
    assert repair_hooks(mine, "http://127.0.0.1:2") == ["claude"]  # Another address.
    mine.rename(other / "moved")
    assert repair_hooks(other / "moved", "http://127.0.0.1:2") == ["claude"]  # Another folder.
    uninstall_hooks(other / "moved")
    assert installed_harnesses(other / "moved") == []
