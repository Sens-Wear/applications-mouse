"""Pointer-control backends."""

from __future__ import annotations

import sys
from typing import Callable, Optional

from .base import DryRunBackend, MouseBackend


def create_backend(
    name: str = "auto",
    *,
    relative_moves: bool = False,
    dry_run_sink: Optional[Callable[[str], None]] = None,
) -> MouseBackend:
    """Instantiate the requested backend (``auto`` picks per platform)."""

    if name == "auto":
        name = "windows" if sys.platform == "win32" else "pynput"
    if name == "dry-run":
        return DryRunBackend(dry_run_sink)
    if name == "windows":
        from .windows import WindowsBackend

        return WindowsBackend(relative_moves=relative_moves)
    if name == "pynput":
        from .pynput_backend import PynputBackend

        return PynputBackend(relative_moves=relative_moves)
    raise ValueError(f"unknown backend {name!r}")


__all__ = ["DryRunBackend", "MouseBackend", "create_backend"]
