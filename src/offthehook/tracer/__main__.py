from __future__ import annotations

import argparse

from offthehook.tracer.launcher import launch

parser = argparse.ArgumentParser(prog="python -m offthehook.tracer")
parser.add_argument("--url", default="http://127.0.0.1:8765")
parser.add_argument("--harness", default="auto")
parser.add_argument("command", nargs="+")
options = parser.parse_args()
raise SystemExit(launch(options.command, url=options.url, harness=options.harness))
