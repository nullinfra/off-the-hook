"""What a tool call does to files, and whether that concerns a breakpoint.

Nothing here reads a command line. A command is a program, and what a program will do cannot be
derived from its text. Knowledge about a call therefore comes from two sources only:

* The supervisor in `offthehook.tracer`, which sees each file access as the kernel is asked for it.
* The arguments of a file tool, where the harness itself states which path it will touch.

`Evidence` keeps the two honest. `accesses` is what is known, and `complete` says whether anything
else could happen unseen. A breakpoint is passed only if no known access matches it *and* the evidence
is complete, so a gap in knowledge can cause an extra pause but never a missed one.
"""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from offthehook.protocol.events import CanonicalEvent, ToolVerb
from offthehook.workspace.names import fold, literal as _literal, on_disk
from offthehook.workspace.parser import SKIP_DIRS

READ, WRITE, EDIT, SEARCH = ToolVerb.READ_FILE, ToolVerb.WRITE_FILE, ToolVerb.EDIT_FILE, ToolVerb.SEARCH
CONTENT = frozenset({READ, WRITE, EDIT})


@dataclass(frozen=True)
class Access:
    """One effect on one path. The verbs describe the effect, not the tool that caused it.

    READ_FILE   the contents become available to the program
    WRITE_FILE  the file is created or its contents are written
    EDIT_FILE   a file that already existed is changed, replaced, moved or deleted
    SEARCH      the names in a directory are listed
    RUN_CMD     the file is started as a program
    """

    path: str  # Relative to the workspace, "" for its root. Absolute only for programs outside it.
    verbs: frozenset[ToolVerb]
    kind: Literal["file", "dir"] = "file"
    recursive: bool = False

    def match(self, pattern: str, verb: ToolVerb | None = None, root: Path | None = None) -> str | None:
        """Return the path that makes this access match a breakpoint pattern, or None.

        With `root`, names are compared the way the folders there do, and files also by identity,
        which covers hard links.
        """
        if not (self.verbs - {ToolVerb.RUN_CMD} if verb is None else verb in self.verbs):
            return None
        if fnmatch.fnmatchcase(self.path, pattern):
            return self.path
        if root is not None:
            path, folded = fold(root, self.path), fold(root, pattern)
            if (path, folded) != (self.path, pattern):
                found = replace(self, path=path).match(folded, verb)
                if found is not None:
                    return self.path if found == path else _literal(pattern) or found
        folder = pattern.endswith("/*")
        literal = _literal(pattern[:-2] if folder else pattern)
        if self.kind == "dir":
            if literal is None:  # A hand-written wildcard pattern.
                return self.path if self.recursive and _globs_overlap(pattern, f"{self.path}/**".lstrip("/")) else None
            if folder:
                overlaps = _within(literal, self.path) or _within(self.path, literal)
                return self.path if self.path == literal or (self.recursive and overlaps) else None
            if _within(literal, self.path) and (self.recursive or os.path.dirname(literal) == self.path):
                return literal
        elif root is not None and literal is not None:
            candidates = [self.path, *_parents(self.path)] if folder else [self.path]
            if any(_same_file(root / candidate, root / literal) for candidate in candidates):
                return self.path
        return None

    @property
    def is_internal(self) -> bool:
        """Bookkeeping of tools, such as .git. Only a breakpoint on that very path stops there."""
        return any(part in SKIP_DIRS for part in self.path.split("/"))

    def to_wire(self) -> dict[str, Any]:
        return {"path": self.path, "verbs": sorted(v.value for v in self.verbs), "kind": self.kind, "recursive": self.recursive}

    @classmethod
    def from_wire(cls, data: dict[str, Any]) -> Access:
        return cls(data["path"], frozenset(map(ToolVerb, data["verbs"])), data["kind"], data["recursive"])


@dataclass(frozen=True)
class Evidence:
    accesses: list[Access] = field(default_factory=list)
    complete: bool = True  # False if the call may touch files that nobody will see it touch.


def declared_evidence(event: CanonicalEvent, workspace: Path | None, supervised: bool) -> Evidence:
    """What the harness states about a tool call before it runs.

    `supervised` means that every access the call makes will be observed, so whatever is not declared
    here can still be stopped later.
    """
    tool = event.tool
    if tool is None or tool.reach == "none":
        return Evidence()
    if tool.file_changes:
        return Evidence([
            Access(path, _changes(verb, path, workspace)) for verb, paths in tool.file_changes.items() for path in paths
        ])
    if tool.verb == READ and tool.target_path:
        if workspace and (workspace / tool.target_path).is_dir():  # Listed, or everything in it is read.
            return Evidence([Access(tool.target_path, frozenset({SEARCH} if supervised else {SEARCH, READ}), "dir", True)])
        return Evidence([Access(tool.target_path, frozenset({READ}))])
    if tool.verb in {WRITE, EDIT} and tool.target_path:
        return Evidence([Access(tool.target_path, _changes(tool.verb, tool.target_path, workspace))])
    if tool.verb == SEARCH:
        verbs = {SEARCH} if supervised or tool.reach == "names" else {SEARCH, READ}
        scope = _search_scope(event, workspace)
        is_file = bool(workspace and scope and (workspace / scope).is_file())
        return Evidence([Access(scope, frozenset(verbs), "file" if is_file else "dir", recursive=not is_file)])
    return Evidence(complete=supervised)


def _changes(verb: ToolVerb, path: str, workspace: Path | None) -> frozenset[ToolVerb]:
    if verb == EDIT:
        return frozenset({WRITE, EDIT})
    return frozenset({WRITE, EDIT} if workspace and (workspace / path).exists() else {WRITE})


def _search_scope(event: CanonicalEvent, workspace: Path | None) -> str:
    """The folder a search tool is limited to, or the whole workspace if that is not certain."""
    assert event.tool is not None
    scope = event.tool.target_path
    if scope is None:
        others = [value for value in event.tool.raw_args.values() if isinstance(value, str)]
        if workspace is None or event.cwd is None or any(".." in v or v.startswith(("/", "~")) or ":" in v for v in others):
            return ""
        try:
            scope = os.path.relpath(os.path.realpath(event.cwd), os.path.realpath(workspace)).replace(os.sep, "/")
        except ValueError:  # Another drive on Windows.
            return ""
        scope = on_disk(workspace, scope)
    return "" if all(part in {".", ".."} for part in scope.split("/")) else scope


def escape(path: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", path.replace(os.sep, "/"))


def _within(path: str, directory: str) -> bool:
    return not directory or path == directory or path.startswith(directory + "/")


def _parents(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:end]) for end in range(len(parts) - 1, 0, -1)]


def _same_file(first: Path, second: Path) -> bool:
    try:
        return os.path.samefile(first, second)
    except (OSError, ValueError):
        return False


def _globs_overlap(pattern: str, candidate: str) -> bool:
    wanted, given = pattern.split("/"), candidate.split("/")

    def walk(i: int, j: int) -> bool:
        if j < len(given) and given[j] == "**":
            return any(walk(k, j + 1) for k in range(i, len(wanted) + 1))
        if i == len(wanted) or j == len(given):
            return i == len(wanted) and j == len(given)
        if wanted[i] == "*" and i == len(wanted) - 1:
            return True
        return fnmatch.fnmatchcase(given[j], wanted[i]) and walk(i + 1, j + 1)

    return walk(0, 0)
