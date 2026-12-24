"""Translate a suspended system call into its effects on workspace files."""

from __future__ import annotations

import errno
import os
import stat
import struct
from pathlib import Path
from typing import NamedTuple

from offthehook.debugger.access import EDIT, READ, SEARCH, WRITE, Access
from offthehook.protocol.events import ToolVerb
from offthehook.tracer.seccomp import Notification
from offthehook.workspace.names import on_disk
from offthehook.workspace.parser import SKIP_DIRS

_AT_FDCWD, _AT_REMOVEDIR, _AT_SYMLINK_FOLLOW, _AT_SYMLINK_NOFOLLOW = -100, 0x200, 0x400, 0x100
_AT_EMPTY_PATH, _RENAME_EXCHANGE, _TMPFILE = 0x1000, 0x2, 0o20000000
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_PATH = getattr(os, "O_PATH", 0)


class Unreadable(Exception):
    """The process hides its memory, so the path it asked for is not known."""


class _Target(NamedTuple):
    path: str  # Canonical, as the calling process sees it.
    info: os.stat_result | None  # None if there is nothing at the path.

    @property
    def is_dir(self) -> bool:
        return self.info is not None and stat.S_ISDIR(self.info.st_mode)

    @property
    def is_file(self) -> bool:
        return self.info is not None and stat.S_ISREG(self.info.st_mode)


class EffectReader:
    """Works out what a suspended call would do, from its arguments and the state of the disk."""

    def __init__(self, workspace: str) -> None:
        self.workspace = os.path.realpath(workspace)
        info = os.stat(self.workspace)
        self._own_namespace = os.stat("/proc/self/ns/mnt").st_ino
        self._device = f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}"
        self._views: dict[int, list[tuple[str, str]]] = {}
        self._hard_links: dict[tuple[int, int], list[str]] | None = None
        mount = _mount_of(self.workspace, _mounts("self"))
        if mount:
            self._device, root, point = mount
            self._location = _join(root, os.path.relpath(self.workspace, point))
        else:
            self._location = self.workspace

    def forget(self) -> None:
        """Drop what was cached about mounts and hard links."""
        self._views.clear()
        self._hard_links = None

    def effects(self, call: Notification) -> list[Access]:
        """The accesses to workspace files, plus any program the call starts."""
        effects = self._raw_effects(call)
        found: list[Access] = []
        for target, verbs in effects:
            for path in map(_printable, self._workspace_paths(call.tid, target)):
                found.append(Access(path, frozenset(verbs), "dir" if target.is_dir else "file", target.is_dir and EDIT in verbs))
            if ToolVerb.RUN_CMD in verbs and not found:
                found.append(Access(_printable(target.path), frozenset({ToolVerb.RUN_CMD})))
        return found

    def _raw_effects(self, call: Notification) -> list[tuple[_Target, set[ToolVerb]]]:
        name, args, tid = call.call, call.args, call.tid
        at = name.endswith(("at", "at2")) and name != "creat"  # These start with a directory descriptor.
        folder = _signed(args[0]) if at else _AT_FDCWD
        first = 1 if at else 0

        if name in {"open", "openat", "openat2", "creat"}:
            if name == "openat2":
                flags = struct.unpack("<Q", _read(tid, args[2], 8))[0]
            else:
                flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC if name == "creat" else args[first + 1]
            return self._open(tid, folder, args[first], flags)

        if name == "truncate":
            target = self._find(tid, folder, args[0])
            return [(target, {WRITE, EDIT})] if target and target.is_file else []

        if name.startswith("exec"):
            flags = args[4] if at else 0
            target = self._find(tid, folder, args[first], not flags & _AT_SYMLINK_NOFOLLOW, bool(flags & _AT_EMPTY_PATH))
            return [(target, {READ, ToolVerb.RUN_CMD})] if target and target.is_file else []

        if name.startswith("unlink"):
            if at and args[2] & _AT_REMOVEDIR:
                return []  # Only succeeds on an empty directory.
            target = self._find(tid, folder, args[first], follow=False)
            return [(target, {EDIT})] if target and target.info and not target.is_dir else []

        if name.startswith("rename"):
            source = self._find(tid, folder, args[first], follow=False)
            target = self._find(tid, _signed(args[2]) if at else folder, args[3] if at else args[1], follow=False)
            if not source or not source.info or not target:
                return []
            self._hard_links = None
            moved = _Target(target.path, source.info)
            # The contents live on under a name that no breakpoint covers, hence READ.
            changes = [(source, {READ, EDIT}), (moved, {WRITE, EDIT} if target.info else {WRITE})]
            if name == "renameat2" and args[4] & _RENAME_EXCHANGE:
                changes = [(source, {READ, WRITE, EDIT}), (target, {READ, WRITE, EDIT})]
            if source.is_dir:  # Everything below moves along.
                changes = [(where, verbs | {EDIT}) for where, verbs in changes]
            return changes

        if name.startswith("link"):
            flags = args[4] if at else 0
            source = self._find(tid, folder, args[first], bool(flags & _AT_SYMLINK_FOLLOW), bool(flags & _AT_EMPTY_PATH))
            target = self._find(tid, _signed(args[2]) if at else folder, args[3] if at else args[1], follow=False)
            if not source or not source.info or not target or target.info:
                return []
            self._hard_links = None
            return [(source, {READ}), (target, {WRITE})]

        if name.startswith("symlink"):  # The new name is the last argument.
            target = self._find(tid, _signed(args[1]) if at else folder, args[2] if at else args[1], follow=False)
        else:  # mknod
            target = self._find(tid, folder, args[first], follow=False)
        return [(target, {WRITE})] if target and not target.info else []

    def _open(self, tid: int, folder: int, address: int, flags: int) -> list[tuple[_Target, set[ToolVerb]]]:
        if flags & _PATH or flags & _TMPFILE:
            return []  # Gives no access to contents, or creates a file without a name.
        exclusive = flags & os.O_CREAT and flags & os.O_EXCL
        target = self._find(tid, folder, address, follow=not (flags & _NOFOLLOW or exclusive))
        if target is None:
            return []
        if target.info is None:
            return [(target, {WRITE})] if flags & os.O_CREAT else []
        mode = flags & 3
        if target.is_dir:
            return [(target, {SEARCH})] if mode == os.O_RDONLY else []
        if not target.is_file or exclusive or flags & _DIRECTORY:
            return []
        verbs = {READ} if mode in {os.O_RDONLY, os.O_RDWR} else set()
        if mode != os.O_RDONLY or flags & os.O_TRUNC:
            verbs |= {WRITE, EDIT}
        return [(target, verbs)]

    def _find(self, tid: int, folder: int, address: int, follow: bool = True, may_be_empty: bool = False) -> _Target | None:
        """Resolve a path argument the way the kernel would for the calling process."""
        raw = _read_path(tid, address)
        if raw is None or (not raw and not may_be_empty):
            return None
        if raw in {"/dev/stdin", "/dev/stdout", "/dev/stderr"}:
            raw = f"/dev/fd/{('stdin', 'stdout', 'stderr').index(raw[5:])}"
        for prefix, own in (("/dev/fd", f"{tid}/fd"), ("/proc/self", str(tid)), ("/proc/thread-self", str(tid))):
            if raw == prefix or raw.startswith(prefix + "/"):
                raw = f"/proc/{own}{raw[len(prefix):]}"  # Else these would name the supervisor.
        if raw.startswith("/"):
            base = f"/proc/{tid}/root"
        else:
            base = f"/proc/{tid}/cwd" if folder == _AT_FDCWD else f"/proc/{tid}/fd/{folder}"
        return self._locate(tid, f"{base}/{raw}" if raw else base, follow or not raw)

    def _locate(self, tid: int, path: str, follow: bool, depth: int = 0) -> _Target | None:
        try:
            fd = os.open(path, _PATH | os.O_CLOEXEC | (0 if follow else _NOFOLLOW))
        except OSError as error:
            if error.errno != errno.ENOENT or depth > 40:
                return None
        else:
            try:
                return _Target(os.readlink(f"/proc/self/fd/{fd}"), os.fstat(fd))
            finally:
                os.close(fd)
        parent, _, name = path.rstrip("/").rpartition("/")
        if name in {"", ".", ".."}:
            return None
        if follow:
            try:
                link = os.readlink(f"{parent}/{name}")
            except OSError:
                pass
            else:  # Creating a file through a dangling link creates the file it points to.
                return self._locate(tid, f"/proc/{tid}/root{link}" if link.startswith("/") else f"{parent}/{link}", True, depth + 1)
        directory = self._locate(tid, parent, True, depth + 1)
        return _Target(_join(directory.path, name), None) if directory and directory.is_dir else None

    def _workspace_paths(self, tid: int, target: _Target) -> list[str]:
        """Every name in the workspace for this file. There can be several if it has hard links."""
        paths = []
        for prefix, inside in self._view(tid):
            if target.path == prefix or prefix == "/" or target.path.startswith(prefix + "/"):
                paths.append(_join(inside, target.path[len(prefix) :].strip("/")).strip("/"))
                break
        if target.is_file and target.info and target.info.st_nlink > 1:
            if self._hard_links is None:
                self._hard_links = _index_hard_links(self.workspace)
            paths += self._hard_links.get((target.info.st_dev, target.info.st_ino), [])
        return list(dict.fromkeys(on_disk(self.workspace, path) for path in paths))

    def _view(self, tid: int) -> list[tuple[str, str]]:
        """Where the workspace is mounted for this process, as (visible prefix, path inside the workspace).

        A sandbox or container may show it under a different name, and bind mounts may show it twice.
        """
        namespace = os.stat(f"/proc/{tid}/ns/mnt").st_ino
        view = self._views.get(namespace)
        if view is None:
            view = [(self.workspace, "")] if namespace == self._own_namespace else []
            for device, root, point in _mounts(str(tid)):
                if device != self._device:
                    continue
                if _is_within(self._location, root):
                    view.append((_join(point, self._location[len(root) :].strip("/")), ""))
                elif _is_within(root, self._location):
                    view.append((point, root[len(self._location) :].strip("/")))
            view = sorted(set(view), key=lambda item: len(item[0]), reverse=True)
            self._views[namespace] = view
        return view


def _signed(value: int) -> int:
    return struct.unpack("<i", struct.pack("<I", value & 0xFFFFFFFF))[0]


def _join(directory: str, name: str) -> str:
    return directory if name in {"", "."} else f"{directory.rstrip('/')}/{name}"


def _printable(path: str) -> str:
    """File names can be any bytes, but reports and recordings are UTF-8."""
    return path.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _is_within(path: str, directory: str) -> bool:
    return directory == "/" or path == directory or path.startswith(directory + "/")


def _read(tid: int, address: int, size: int) -> bytes:
    try:
        fd = os.open(f"/proc/{tid}/mem", os.O_RDONLY | os.O_CLOEXEC)
        try:
            return os.pread(fd, size, address)
        finally:
            os.close(fd)
    except (PermissionError, OverflowError) as error:
        raise Unreadable from error


def _read_path(tid: int, address: int) -> str | None:
    text = b""
    while len(text) < 4096:
        try:
            part = _read(tid, address + len(text), 4096 - (address + len(text)) % 4096)
        except OSError:
            return None  # An invalid pointer; the call fails on its own.
        end = part.find(b"\0")
        if end >= 0:
            return os.fsdecode(text + part[:end])
        if not part:
            return None
        text += part
    return None


def _mounts(process: str) -> list[tuple[str, str, str]]:
    """(device, path within the file system, mount point) for each mount a process sees."""
    mounts = []
    with open(f"/proc/{process}/mountinfo", encoding="utf-8", errors="surrogateescape") as file:
        for line in file:
            fields = line.split()
            root, point = (_unescape(field) for field in fields[3:5])
            mounts.append((fields[2], root, point))
    return mounts


def _unescape(field: str) -> str:
    for code, char in (("\\040", " "), ("\\011", "\t"), ("\\012", "\n"), ("\\134", "\\")):
        field = field.replace(code, char)
    return field


def _mount_of(path: str, mounts: list[tuple[str, str, str]]) -> tuple[str, str, str] | None:
    # Later mounts cover earlier ones at the same point.
    return max(((len(m[2]), i, m) for i, m in enumerate(mounts) if _is_within(path, m[2])), default=(0, 0, None))[2]


def _index_hard_links(workspace: str) -> dict[tuple[int, int], list[str]]:
    index: dict[tuple[int, int], list[str]] = {}
    for directory, folders, files in os.walk(workspace):
        folders[:] = [name for name in folders if name not in SKIP_DIRS]
        for name in files:
            path = os.path.join(directory, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if info.st_nlink > 1 and stat.S_ISREG(info.st_mode):
                index.setdefault((info.st_dev, info.st_ino), []).append(Path(path).relative_to(workspace).as_posix())
    return index
