"""Suspend a process tree at every system call that reaches a file by name (Linux).

Uses seccomp user notifications: the kernel stops the calling thread before the call runs and hands
it to a supervisor, which lets it continue or fails it with an error. This needs no privileges, is
inherited by all descendants, and applies to any program, including statically linked ones.

Why the set of calls below is enough: file contents and directory listings are only available through
a file descriptor, and a descriptor for a file on disk can only be created by one of the `open` calls.
Names can only change through the rename, link, unlink and create calls. `truncate` and `execve` are
the two that act on contents by name. The ways around these (io_uring and file handles) are refused,
which programs already handle because container runtimes and older kernels refuse them too.

That reasoning covers the calls that exist today. A later kernel may add another way to open a file, so
calls newer than `_NEWEST_CALL` do not exist for the programs here. They fall back to the older ones,
as they do on an older kernel. Raise the number only after checking what the calls in between can reach.
"""

from __future__ import annotations

import array  # noqa: F401  Loaded early: `socket.send_fds` would otherwise import it inside the filter.
import ctypes
import errno
import os
import platform
import re
import select
import socket
import struct
import sys
from typing import NamedTuple

try:
    import fcntl
except ImportError:  # Windows, where `unsupported_reason` keeps everything below from being used.
    fcntl = None  # type: ignore[assignment]

_X86_64 = {
    2: "open", 85: "creat", 257: "openat", 437: "openat2", 76: "truncate",
    82: "rename", 264: "renameat", 316: "renameat2", 86: "link", 265: "linkat",
    87: "unlink", 263: "unlinkat", 88: "symlink", 266: "symlinkat",
    133: "mknod", 259: "mknodat", 59: "execve", 322: "execveat",
}  # fmt: skip
_I386 = {
    5: "open", 8: "creat", 295: "openat", 437: "openat2", 92: "truncate", 193: "truncate",
    38: "rename", 302: "renameat", 353: "renameat2", 9: "link", 303: "linkat",
    10: "unlink", 301: "unlinkat", 83: "symlink", 304: "symlinkat",
    14: "mknod", 297: "mknodat", 11: "execve", 358: "execveat",
}  # fmt: skip
_GENERIC = {  # arm64 and riscv64
    56: "openat", 437: "openat2", 45: "truncate", 38: "renameat", 276: "renameat2", 37: "linkat",
    35: "unlinkat", 36: "symlinkat", 33: "mknodat", 221: "execve", 281: "execveat",
}  # fmt: skip


class _Abi(NamedTuple):
    audit_arch: int
    calls: dict[int, str]
    refused: dict[int, int]


_ABIS = {
    "x86_64": [
        _Abi(0xC000003E, _X86_64, {425: errno.ENOSYS, 304: errno.EPERM, 134: errno.ENOSYS}),
        _Abi(0x40000003, _I386, {425: errno.ENOSYS, 342: errno.EPERM, 86: errno.ENOSYS}),
    ],
    "aarch64": [_Abi(0xC00000B7, _GENERIC, {425: errno.ENOSYS, 265: errno.EPERM})],
    "riscv64": [_Abi(0xC00000F3, _GENERIC, {425: errno.ENOSYS, 265: errno.EPERM})],
}
_NEWEST_CALL = 471  # rseq_slice_yield. New calls get the same number on every architecture since 424.
_SECCOMP_CALL = {"x86_64": 317, "aarch64": 277, "riscv64": 277}

_ALLOW, _NOTIFY, _ERRNO = 0x7FFF0000, 0x7FC00000, 0x00050000
_LOAD, _JUMP, _JUMP_EQ, _JUMP_GE, _RETURN = 0x20, 0x05, 0x15, 0x35, 0x06
_NEW_LISTENER, _WAIT_KILLABLE = 1 << 3, 1 << 5
_PR_SET_NO_NEW_PRIVS, _PR_GET_NO_NEW_PRIVS, _PR_SET_CHILD_SUBREAPER = 38, 39, 36
_IOCTL_RECEIVE, _IOCTL_SEND, _IOCTL_VALID = 0xC0502100, 0xC0182101, 0x40082102
_CONTINUE = 1

_libc = ctypes.CDLL(None, use_errno=True) if sys.platform == "linux" else None


class _Instruction(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint32)]


class _Program(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ushort), ("filter", ctypes.POINTER(_Instruction))]


class Notification(NamedTuple):
    id: int
    tid: int
    call: str
    args: tuple[int, ...]


def unsupported_reason() -> str | None:
    """Why this system cannot suspend file accesses, or None if it can."""
    if sys.platform != "linux":
        return f"file accesses can only be observed on Linux, and this is {platform.system() or sys.platform}"
    if platform.machine() not in _ABIS or sys.maxsize < 2**32:
        return f"{platform.machine()} processors are not supported"
    try:
        with open("/proc/sys/kernel/seccomp/actions_avail", encoding="ascii") as file:
            if "user_notif" not in file.read().split():
                return "this kernel cannot suspend system calls"
    except OSError:
        return "this kernel was built without seccomp"
    # Letting a suspended call continue needs 5.5, and learning that no process is left needs 5.9.
    release = re.match(r"(\d+)\.(\d+)", platform.release())
    if release is None or tuple(map(int, release.groups())) < (5, 9):
        return f"Linux 5.9 or later is needed, and this is {platform.release()}"
    try:
        with open("/proc/sys/kernel/yama/ptrace_scope", encoding="ascii") as file:
            if int(file.read()) >= 2 and os.geteuid() != 0:
                return "kernel.yama.ptrace_scope forbids inspecting child processes"
    except (OSError, ValueError):
        pass
    return None


def _filter() -> list[tuple[int, int, int, int]]:
    program = [(_LOAD, 0, 0, 4)]  # seccomp_data.arch
    for abi in _ABIS[platform.machine()]:
        section = [(_LOAD, 0, 0, 0)]  # seccomp_data.nr
        # Also refuses the x32 variant of x86-64, which has the same calls under numbers from 0x40000000.
        section += [(_JUMP_GE, 0, 1, _NEWEST_CALL + 1), (_RETURN, 0, 0, _ERRNO | errno.ENOSYS)]
        for number in abi.calls:
            section += [(_JUMP_EQ, 0, 1, number), (_RETURN, 0, 0, _NOTIFY)]
        for number, error in abi.refused.items():
            section += [(_JUMP_EQ, 0, 1, number), (_RETURN, 0, 0, _ERRNO | error)]
        section.append((_RETURN, 0, 0, _ALLOW))
        program += [(_JUMP_EQ, 1, 0, abi.audit_arch), (_JUMP, 0, 0, len(section)), *section]
    return [*program, (_RETURN, 0, 0, _ERRNO | errno.ENOSYS)]


def become_subreaper() -> None:
    """Keep orphaned descendants below this process, which is what allows inspecting them."""
    _libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)


def install_and_send_listener(channel: socket.socket) -> None:
    """Filter the calling process and hand the listener to the supervisor.

    Nothing may be opened or imported between the two steps: that would wait for a supervisor that
    does not have the listener yet.
    """
    steps = _filter()
    instructions = (_Instruction * len(steps))(*[_Instruction(*step) for step in steps])
    program = _Program(len(steps), instructions)
    number = ctypes.c_long(_SECCOMP_CALL[platform.machine()])
    listener, flags = -1, _NEW_LISTENER | _WAIT_KILLABLE
    while listener < 0:
        listener = _libc.syscall(number, ctypes.c_long(1), ctypes.c_long(flags), ctypes.byref(program))
        error = ctypes.get_errno()
        if listener < 0 and error == errno.EINVAL and flags & _WAIT_KILLABLE:
            flags = _NEW_LISTENER  # Kernels before 5.19 lack the other flag.
        elif listener < 0 and error == errno.EACCES and not _libc.prctl(_PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0):
            # Anyone but a real administrator must give up gaining privileges. Root in a container is not one.
            if _libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
                break
        elif listener < 0:
            break
    if listener < 0:
        raise OSError(ctypes.get_errno(), "could not install the seccomp filter")
    socket.send_fds(channel, [b"ok"], [listener])
    os.close(listener)


class Listener:
    def __init__(self, fd: int) -> None:
        self.fd = fd
        self._poll = select.poll()
        self._poll.register(fd, select.POLLIN)
        self._calls = {abi.audit_arch: abi.calls for abi in _ABIS[platform.machine()]}

    def receive(self) -> Notification | None:
        """Wait for the next suspended call. None means that no filtered process is left."""
        while True:
            state = self._poll.poll()[0][1]
            if not state & select.POLLIN:
                return None
            data = bytearray(80)
            try:
                fcntl.ioctl(self.fd, _IOCTL_RECEIVE, data, True)
            except OSError as error:
                if error.errno in {errno.ENOENT, errno.EINTR}:
                    continue  # The caller was killed or interrupted in the meantime.
                raise
            identifier, tid, _flags, number, arch, _ip, *args = struct.unpack("<QIIiIQ6Q", data)
            return Notification(identifier, tid, self._calls[arch][number], tuple(args))

    def is_waiting(self, identifier: int) -> bool:
        try:
            fcntl.ioctl(self.fd, _IOCTL_VALID, struct.pack("<Q", identifier))
        except OSError:
            return False
        return True

    def allow(self, identifier: int) -> None:
        self._send(struct.pack("<QqiI", identifier, 0, 0, _CONTINUE))

    def refuse(self, identifier: int) -> None:
        self._send(struct.pack("<QqiI", identifier, 0, -errno.EACCES, 0))

    def _send(self, response: bytes) -> None:
        try:
            fcntl.ioctl(self.fd, _IOCTL_SEND, bytearray(response), True)
        except OSError as error:
            if error.errno != errno.ENOENT:  # The caller is gone.
                raise
