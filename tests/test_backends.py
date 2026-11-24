"""Backend tests that never touch the real pointer."""

from __future__ import annotations

import ctypes
import sys

import pytest

from senswear_mouse.backends import create_backend
from senswear_mouse.backends.base import DryRunBackend


def test_dry_run_backend_records_events():
    messages: list[str] = []
    backend = DryRunBackend(messages.append)
    backend.move(3, -2)
    backend.move(0, 0)
    backend.press("left")
    backend.release("left")
    backend.click("right")
    backend.click("left", 2)
    backend.scroll(-1)
    backend.press("left")
    backend.close()
    assert (backend.x, backend.y) == (3, -2)
    assert backend.events == [
        ("move", 3, -2),
        ("press", "left"),
        ("release", "left"),
        ("click", "right", 1),
        ("click", "left", 2),
        ("scroll", -1),
        ("press", "left"),
        ("release", "left"),
    ]
    assert messages[-1] == "release left"
    assert not backend.pressed


def test_create_backend_dry_run_and_unknown():
    assert create_backend("dry-run").name == "dry-run"
    with pytest.raises(ValueError):
        create_backend("nope")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_windows_structures_and_coordinates():
    from senswear_mouse.backends.windows import (
        INPUT,
        MOUSEEVENTF_WHEEL,
        WHEEL_DELTA,
        WindowsBackend,
        make_mouse_input,
        normalized_coordinate,
    )

    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(INPUT) == expected
    assert normalized_coordinate(0, 0, 2560) == 0
    assert normalized_coordinate(2559, 0, 2560) == 65535
    assert normalized_coordinate(-100, 0, 2560) == 0
    assert normalized_coordinate(1279, -1280, 2560) == 65535
    item = make_mouse_input(data=-WHEEL_DELTA, flags=MOUSEEVENTF_WHEEL)
    assert item.mi.mouseData == (-WHEEL_DELTA) & 0xFFFFFFFF
    assert item.mi.dwFlags == MOUSEEVENTF_WHEEL
    backend = WindowsBackend()
    vx, vy, vw, vh = backend.virtual_screen()
    assert vw > 0 and vh > 0
    assert backend.cursor_position() is not None
    with pytest.raises(ValueError):
        backend.press("pinky")
