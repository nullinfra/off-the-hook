"""Spellings of the same file, on a file system that ignores case as most Macs and Windows machines do.

The tests marked `folding` need such a file system and run directly where the temporary folder is on one.
Elsewhere, the first test mounts one, which Linux allows without privileges inside a user namespace,
and runs the others there.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unicodedata
from collections.abc import Iterator
from pathlib import Path

import pytest

from offthehook.debugger import Breakpoint, BreakpointKind, BreakpointManager, declared_evidence
from offthehook.debugger.access import Access
from offthehook.tracer.seccomp import unsupported_reason
from offthehook.workspace import names
from tests.test_breakpoints_without_supervisor import BRIEF, READ, SEARCH, WRITE, claude, hits
from tests.test_supervision import Session, write_files

INSIDE = "OFFTHEHOOK_TEST_FOLDING"


def _folds() -> bool:
    """Ask the file system directly, without the code under test."""
    if INSIDE in os.environ:
        return True
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "a").touch()
        return Path(folder, "A").exists()


FOLDS = _folds()
folding = pytest.mark.skipif(not FOLDS, reason="run by test_on_a_file_system_that_ignores_case")
MOUNT = 'mount -t tmpfs -o casefold tmpfs "$1" && mkdir "$1/d" && chattr +F "$1/d" || exit 77; shift; exec "$@"'


def test_on_a_file_system_that_ignores_case(tmp_path: Path) -> None:
    if FOLDS or sys.platform != "linux":
        pytest.skip("already on one, or not on Linux")
    result = subprocess.run(
        [
            *("unshare", "-Urm", "sh", "-c", MOUNT, "sh", str(tmp_path)),
            *(sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--basetemp={tmp_path}/d/t", __file__),
        ],
        env={**os.environ, INSIDE: "1"},
        capture_output=True,
        text=True,
    )
    if not result.stdout:  # pytest never started.
        pytest.skip(f"cannot mount one here: {result.stderr.strip()}")
    assert result.returncode == 0, result.stdout


def test_names_that_differ_in_case_are_two_files_here(tmp_path: Path) -> None:
    if FOLDS:
        pytest.skip("not on this file system")
    write_files(tmp_path)
    assert not hits(tmp_path, claude(tmp_path, "Write", file_path=str(tmp_path / "01_input/Brief.md")), WRITE)


def test_composed_and_decomposed_letters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    composed, decomposed = (unicodedata.normalize(form, "café.md") for form in ("NFC", "NFD"))
    if not FOLDS:
        assert names.fold(tmp_path, composed) != names.fold(tmp_path, decomposed)
    monkeypatch.setattr(names.sys, "platform", "darwin")
    assert names.fold(tmp_path, composed) == names.fold(tmp_path, decomposed)


def test_windows_spellings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(names.sys, "platform", "win32")
    assert {names.fold(tmp_path, name) for name in ("a.md", "a.md.", "a.md::$DATA")} == {"a.md"}


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    write_files(tmp_path)
    (tmp_path / "02_map/output").mkdir()
    return tmp_path


@folding
def test_declared_paths(ws: Path) -> None:
    def write(path: str, breakpoint: str) -> bool:
        return bool(hits(ws, claude(ws, "Write", file_path=str(ws / path)), WRITE, breakpoint))

    assert hits(ws, claude(ws, "Read", file_path=str(ws / "01_INPUT/Brief.md")), READ)
    assert hits(ws, claude(ws, "Read", file_path=str(ws / "01_INPUT/BRIEF.MD")), READ, "*/brief.*")
    assert write("01_input/New.md", "01_input/new.md")
    assert write("02_MAP/output/Map.md", "02_map/output/map.md")  # Nothing in the folder tells how it behaves.
    assert write("03_New/Sub/A.md", "03_new/sub/a.md")
    assert not write("01_input/other.md", "01_input/new.md")
    for verb in (READ, SEARCH):
        assert hits(ws, claude(ws, "Grep", pattern="x", path=str(ws / "01_INPUT")), verb)
        assert not hits(ws, claude(ws, "Grep", pattern="x", path=str(ws / "02_MAP")), verb)
    assert claude(ws, "Read", file_path=str(ws / "_SHARED/Secret.MD")).tool.target_path == "_shared/secret.md"


@folding
def test_declared_stage_entry(ws: Path) -> None:
    manager = BreakpointManager()
    manager.add(Breakpoint(kind=BreakpointKind.STAGE_ENTER, value="01_input", exact_stage=True))
    event = claude(ws, "Read", file_path=str(ws / "01_INPUT/brief.md"))
    assert manager.hits(event, declared_evidence(event, ws, False), workspace=ws, stage_dirs={"01_input": "01_input"})


@folding
def test_folder_accesses_report_the_breakpoint_as_it_was_written(ws: Path) -> None:
    access = Access("01_input", frozenset({SEARCH}), "dir", recursive=True)
    assert access.match("01_INPUT/Brief.md", SEARCH, ws) == "01_INPUT/Brief.md"


@pytest.fixture
def live(ws: Path) -> Iterator[Session]:
    session = Session(ws)
    yield session
    session.close()


@folding
@pytest.mark.skipif(unsupported_reason() is not None, reason=str(unsupported_reason()))
def test_programs(live: Session) -> None:
    live.pause_on("READ_FILE")
    live.pause_on("WRITE_FILE", "02_map/output/map.md")
    for command, path in (
        ("cat 01_INPUT/BRIEF.md", BRIEF),
        ("cd 01_Input && cat < brief.MD", BRIEF),
        ("echo x > 02_MAP/OUTPUT/Map.md", "02_map/output/Map.md"),
    ):
        output, holds = live.bash(command)
        assert [hold["event"]["tool"]["target_path"] for hold in holds] == [path], (command, output)
    assert not live.bash("echo x > 02_map/output/other.md; cat NOTES.md")[1]
