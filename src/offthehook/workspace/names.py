"""When two spellings name the same file.

`Brief.md` and `brief.md` are one file on most Macs and Windows machines and two on most Linux ones,
but that is a property of each folder and not of the system: Linux has folders that ignore case, and
Windows has some that do not. So the folder itself is asked.

`on_disk` gives a path the spelling its existing parts really have. `fold` gives equal results for two
spellings exactly if they lead to the same name, which also works for files that do not exist yet.
"""

from __future__ import annotations

import os
import re
import struct
import sys
import unicodedata

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

_GET_FLAGS, _CASEFOLD = 0x80086601, 0x40000000  # Linux: FS_IOC_GETFLAGS, FS_CASEFOLD_FL
_known: dict[str, bool] = {}


def literal(pattern: str) -> str | None:
    """Undo the `[*]` escaping of a breakpoint pattern; return None if real wildcards remain."""
    if re.search(r"[*?\[]", re.sub(r"\[[*?\[]\]", "", pattern)):
        return None
    return re.sub(r"\[([*?\[])\]", r"\1", pattern)


def ignores_case(folder: str) -> bool:
    """Whether names that differ only in case are the same in this folder. When in doubt, they are."""
    known = _known.get(folder)
    if known is None:
        known = _probe(folder)
        if known is None:  # Nothing in it to tell by, so this may change.
            return _inherited(folder)
        _known[folder] = known
    return known


def on_disk(root: str | os.PathLike[str], path: str) -> str:
    """Spell the parts of a relative path that exist the way their folders list them."""
    folder, parts = os.fspath(root), []
    for part in path.split("/"):
        if part not in {"", ".", ".."} and os.path.isdir(folder) and ignores_case(folder):
            part = _listed(folder, part)
        parts.append(part)
        folder = os.path.join(folder, part)
    return "/".join(parts)


def fold(root: str | os.PathLike[str], path: str) -> str:
    """Reduce a relative path or breakpoint pattern to a form that all its spellings share."""
    folder, parts = os.fspath(root), []
    ignoring = ignores_case(folder)
    for part in path.split("/"):
        parts.append(_fold(part) if ignoring else _compose(part))
        name = literal(part)
        folder = os.path.join(folder, name) if folder and name is not None else ""
        if folder and os.path.isdir(folder):  # What does not exist yet takes after its parent.
            ignoring = ignores_case(folder)
    return "/".join(parts)


def _compose(name: str) -> str:
    if sys.platform == "win32":
        name = name.split(":")[0].rstrip(". ") or name  # `a.md::$DATA` and `a.md.` are both `a.md`.
    return unicodedata.normalize("NFC", name) if sys.platform == "darwin" else name


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", _compose(name)).casefold())


def _listed(folder: str, name: str) -> str:
    try:
        names = os.listdir(folder)
    except OSError:
        return name
    return name if name in names else next((item for item in names if _fold(item) == _fold(name)), name)


def _probe(folder: str) -> bool | None:
    """Look an existing entry up under another spelling."""
    if sys.platform == "linux" and _has_casefold_flag(folder):
        return True
    try:
        names = os.listdir(folder)
    except OSError:
        return None
    for name in names:
        other = "".join(char.swapcase() if char.isascii() else char for char in name)
        if other == name:
            continue
        if other in names:
            return False
        try:
            return os.path.samestat(os.lstat(os.path.join(folder, name)), os.lstat(os.path.join(folder, other)))
        except FileNotFoundError:
            if os.path.lexists(os.path.join(folder, name)):
                return False
        except OSError:
            continue
    return None


def _inherited(folder: str) -> bool:
    parent = os.path.dirname(folder)
    try:
        same_disk = parent != folder and os.stat(parent).st_dev == os.stat(folder).st_dev
    except OSError:
        return True
    return ignores_case(parent) if same_disk else True


def _has_casefold_flag(folder: str) -> bool:
    try:
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return False
    try:
        return bool(struct.unpack("L", fcntl.ioctl(descriptor, _GET_FLAGS, bytes(struct.calcsize("L"))))[0] & _CASEFOLD)
    except OSError:
        return False
    finally:
        os.close(descriptor)
