"""Stands in for a coding assistant: runs the tool calls it is told to, with hooks around each one.

Reads one JSON object per line from stdin and answers with one line on stdout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request


def hook(url: str, event: str, payload: dict) -> dict:
    tracer = os.environ.get("OFFTHEHOOK_TRACER")
    request = urllib.request.Request(
        f"{url}/hook/claude/{event}" + (f"?tracer={tracer}" if tracer else ""),
        data=json.dumps({"session_id": "s1", "cwd": os.getcwd(), "hook_event_name": event, **payload}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def main() -> None:
    url = sys.argv[1]
    if "--no-hooks" not in sys.argv:
        hook(url, "SessionStart", {})
    print(json.dumps({"ready": True, "tracer": os.environ.get("OFFTHEHOOK_TRACER")}), flush=True)
    for line in sys.stdin:
        call = json.loads(line)
        if "outside" in call:  # Something the harness does on its own, between tool calls.
            result = subprocess.run(["sh", "-c", call["outside"]], capture_output=True, text=True)
            print(json.dumps({"output": result.stdout + result.stderr}), flush=True)
            continue
        if "stop" in call:
            hook(url, "Stop", {})
            print("{}", flush=True)
            continue
        tool = {"tool_name": call["tool"], "tool_input": call["input"], "tool_use_id": call["id"]}
        before = hook(url, "PreToolUse", tool)
        if before["exit_code"] == 2:
            print(json.dumps({"denied": before["stderr_text"]}), flush=True)
            continue
        if call["tool"] == "Read":
            try:
                with open(call["input"]["file_path"], encoding="utf-8") as file:
                    output = file.read()
            except OSError as error:
                output = str(error)
        else:
            result = subprocess.run(["sh", "-c", call["run"]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            output = result.stdout
        after = hook(url, "PostToolUse", {**tool, "tool_response": output})
        print(json.dumps({"output": output, "after": after["stdout_json"]}), flush=True)


if __name__ == "__main__":
    main()
