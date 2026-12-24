"""The program that a harness starts for every hook, run the way a harness runs it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from offthehook.tracer import launcher


@pytest.mark.parametrize("encoding", ["utf-8", "cp1252"])  # The second is what Windows uses.
def test_paths_arrive_as_the_harness_wrote_them(encoding: str) -> None:
    received: list[bytes] = []

    class Daemon(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            received.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"exit_code": 2, "stderr_text": "não → stop"}).encode())

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Daemon)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    payload = {"tool_input": {"file_path": "01_input/café Á 日本.md"}}
    result = subprocess.run(
        [*(sys.executable, "-P", "-m", "offthehook.server.shim", "claude", "PreToolUse"),
         *("--url", f"http://127.0.0.1:{server.server_port}")],
        input=json.dumps(payload, ensure_ascii=False).encode(),
        env={**os.environ, "PYTHONIOENCODING": encoding, "PYTHONUTF8": "0"},
        capture_output=True,
    )
    server.shutdown()
    server.server_close()
    assert result.returncode == 2, result.stderr
    assert json.loads(received[0]) == payload


def test_harness_that_is_a_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / ("tool.cmd" if sys.platform == "win32" else "tool")
    script.write_text("@exit 7\n" if sys.platform == "win32" else "#!/bin/sh\nexit 7\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    assert launcher._run_plainly(["tool"], dict(os.environ)) == 7
    assert launcher._run_plainly(["no-such-harness"], dict(os.environ)) == 127
