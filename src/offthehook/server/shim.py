"""Zero-dependency stdlib hook shim invoked by Antigravity, Claude Code, and Codex CLI.

Usage:
    python -m offthehook.server.shim <harness> <event> --url http://127.0.0.1:8765 --workspace /path

Nothing about the session leaves this program unless the address belongs to an OffTheHook daemon that
serves this very workspace. Another program may be using the port, or a daemon for another project.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def _serves(url: str, workspace: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/api/health", timeout=10) as resp:
            served = json.loads(resp.read().decode("utf-8"))["workspace_root"]
        return served == workspace or os.path.samefile(served, workspace)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="offthehook-shim")
    parser.add_argument("harness", choices=["antigravity", "claude", "codex", "generic"])
    parser.add_argument("event")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--workspace")
    parser.add_argument("--timeout", type=float, default=295.0)
    args = parser.parse_args(argv)

    # Harnesses write UTF-8, while Python would assume the system's own encoding on Windows.
    raw_stdin = sys.stdin.buffer.read().decode("utf-8", errors="replace").strip()
    try:
        payload = json.loads(raw_stdin) if raw_stdin else {}
    except Exception:
        payload = {"raw": raw_stdin}

    if args.workspace and not _serves(args.url, args.workspace):
        sys.stdout.write("{}\n")
        return 0

    endpoint = f"{args.url.rstrip('/')}/hook/{args.harness}/{args.event}"
    if tracer := os.environ.get("OFFTHEHOOK_TRACER"):  # Set by `oth run` for everything it supervises.
        endpoint += f"?tracer={urllib.parse.quote(tracer)}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        # Daemon is offline or unreachable: fail open cleanly so normal agent runs never break.
        sys.stdout.write("{}\n")
        return 0

    exit_code = int(data.get("exit_code", 0))
    stdout_json = data.get("stdout_json", {})
    stderr_text = str(data.get("stderr_text", ""))

    if stderr_text:
        sys.stderr.write(stderr_text + "\n")
    sys.stdout.write(json.dumps(stdout_json) + "\n")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
