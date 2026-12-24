"""Checks the kernel filter itself, for every architecture and without needing its hardware."""

from __future__ import annotations

import errno
import re
from pathlib import Path

import pytest

from offthehook.tracer import seccomp

ALLOW, NOTIFY, REFUSE = seccomp._ALLOW, seccomp._NOTIFY, seccomp._ERRNO
HEADERS = {  # Kernel headers that give each architecture its numbers.
    ("x86_64", 0xC000003E): "asm/unistd_64.h",
    ("x86_64", 0x40000003): "asm/unistd_32.h",
    ("aarch64", 0xC00000B7): "asm-generic/unistd.h",
    ("riscv64", 0xC00000F3): "asm-generic/unistd.h",
}
# The only calls that create, open, replace or remove a file by name, or run one.
BY_NAME = re.compile(r"(open|openat\d*|creat|truncate(64)?|(rename|link|unlink|symlink|mknod)(at\d*)?|exec\w+)")


def verdict(program: list[tuple[int, int, int, int]], arch: int, number: int) -> int:
    """Run the filter the way the kernel does."""
    at = value = 0
    while True:
        code, if_true, if_false, k = program[at]
        at += 1
        if code == seccomp._LOAD:
            value = {0: number, 4: arch}[k]
        elif code == seccomp._JUMP:
            at += k
        elif code == seccomp._RETURN:
            return k
        else:
            at += if_true if (value == k if code == seccomp._JUMP_EQ else value >= k) else if_false


@pytest.mark.parametrize(("machine", "arch"), HEADERS)
def test_every_call_of_the_architecture(monkeypatch: pytest.MonkeyPatch, machine: str, arch: int) -> None:
    header = next((p for p in Path("/usr/include").glob(f"**/{HEADERS[machine, arch]}")), None)
    if header is None:
        pytest.skip("needs the kernel headers")
    monkeypatch.setattr("platform.machine", lambda: machine)
    program = seccomp._filter()
    calls = re.findall(r"#define __NR(?:3264)?_(\w+)\s+(\d+)", header.read_text(encoding="utf-8"))
    if dict(calls).get("read") != {"x86_64": {0xC000003E: "0", 0x40000003: "3"}}.get(machine, {arch: "63"})[arch]:
        pytest.skip("these headers are for another architecture")
    assert len(calls) > 250
    for name, number in calls:
        if name == "syscalls" or int(number) > seccomp._NEWEST_CALL:
            continue
        given = verdict(program, arch, int(number))
        if BY_NAME.fullmatch(name):
            assert given == NOTIFY, name
        elif name in {"io_uring_setup", "open_by_handle_at", "uselib"}:
            assert given & 0x7FFF0000 == REFUSE, name
        else:
            assert given == ALLOW, name


@pytest.mark.parametrize(("machine", "arch"), HEADERS)
def test_calls_of_future_kernels_do_not_exist(monkeypatch: pytest.MonkeyPatch, machine: str, arch: int) -> None:
    monkeypatch.setattr("platform.machine", lambda: machine)
    program = seccomp._filter()
    for number in (seccomp._NEWEST_CALL + 1, 500, 5000, 0x40000002, 0xFFFFFFFF):
        assert verdict(program, arch, number) == REFUSE | errno.ENOSYS
    assert verdict(program, 0x12345678, 2) == REFUSE | errno.ENOSYS  # An architecture nobody knows.
