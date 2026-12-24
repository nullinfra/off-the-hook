"""Exports load on first use so the hook shim does not import the server stack."""

from importlib import import_module
from typing import Any

_EXPORTS = {
    "create_app": "offthehook.server.app",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(_EXPORTS[name]), name)
    globals()[name] = value
    return value
