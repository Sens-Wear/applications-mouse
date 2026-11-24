"""Native Windows pointer control through ``SendInput`` (ctypes, no dependencies).

Absolute moves read the current cursor position, add the requested delta,
clamp to the virtual desktop and inject an absolute ``MOUSEEVENTF_MOVE``. This
bypasses Windows pointer ballistics (the application applies its own speed
curve) and cooperates with a physical mouse used at the same time. Relative
moves are available for software that consumes raw relative motion.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes
from typing import Optional

from .base import BUTTONS, Button

log = logging.getLogger(__name__)

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
WHEEL_DELTA = 120

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def normalized_coordinate(value: int, origin: int, size: int) -> int:
    """Map a virtual-desktop pixel to the 0..65535 absolute input range."""

    span = max(size - 1, 1)
    clamped = min(max(value - origin, 0), span)
    return int(round(clamped * 65535 / span))


def make_mouse_input(dx: int = 0, dy: int = 0, data: int = 0, flags: int = 0) -> INPUT:
    item = INPUT()
    item.type = INPUT_MOUSE
    item.mi.dx = dx
    item.mi.dy = dy
    item.mi.mouseData = ctypes.c_uint32(data & 0xFFFFFFFF).value
    item.mi.dwFlags = flags
    item.mi.time = 0
    item.mi.dwExtraInfo = 0
    return item


def set_process_dpi_aware() -> None:
    """Make coordinates physical pixels; call before creating any window."""

    user32 = ctypes.windll.user32
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except (AttributeError, OSError):
        pass
    try:
        user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


class WindowsBackend:
    """SendInput-based pointer control."""

    name = "windows"

    def __init__(self, relative_moves: bool = False) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WindowsBackend only works on Windows")
        self.relative_moves = relative_moves
        self._user32 = ctypes.windll.user32
        self._user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        self._user32.SendInput.restype = wintypes.UINT
        self._user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        self._user32.GetCursorPos.restype = wintypes.BOOL
        self._user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
        self._user32.GetSystemMetrics.restype = ctypes.c_int
        self.pressed: set[Button] = set()
        self._blocked_warned = False

    # ------------------------------------------------------------ queries --
    def virtual_screen(self) -> tuple[int, int, int, int]:
        m = self._user32.GetSystemMetrics
        return (
            m(SM_XVIRTUALSCREEN),
            m(SM_YVIRTUALSCREEN),
            m(SM_CXVIRTUALSCREEN),
            m(SM_CYVIRTUALSCREEN),
        )

    def cursor_position(self) -> Optional[tuple[int, int]]:
        point = wintypes.POINT()
        if not self._user32.GetCursorPos(ctypes.byref(point)):
            return None
        return (point.x, point.y)

    # ------------------------------------------------------------ actions --
    def _send(self, *items: INPUT) -> None:
        count = len(items)
        array = (INPUT * count)(*items)
        sent = self._user32.SendInput(count, array, ctypes.sizeof(INPUT))
        if sent != count and not self._blocked_warned:
            self._blocked_warned = True
            log.warning(
                "SendInput injected %d of %d events (error %d). Input is blocked while an "
                "elevated window has focus or the desktop is locked.",
                sent,
                count,
                ctypes.get_last_error(),
            )

    def move(self, dx: int, dy: int) -> None:
        if dx == 0 and dy == 0:
            return
        if self.relative_moves:
            self._send(make_mouse_input(dx, dy, flags=MOUSEEVENTF_MOVE))
            return
        position = self.cursor_position()
        if position is None:
            self._send(make_mouse_input(dx, dy, flags=MOUSEEVENTF_MOVE))
            return
        vx, vy, vw, vh = self.virtual_screen()
        x = position[0] + dx
        y = position[1] + dy
        self._send(
            make_mouse_input(
                normalized_coordinate(x, vx, vw),
                normalized_coordinate(y, vy, vh),
                flags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
            )
        )

    def move_to(self, x: int, y: int) -> None:
        vx, vy, vw, vh = self.virtual_screen()
        self._send(
            make_mouse_input(
                normalized_coordinate(x, vx, vw),
                normalized_coordinate(y, vy, vh),
                flags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
            )
        )

    def press(self, button: Button) -> None:
        self._check_button(button)
        self.pressed.add(button)
        self._send(make_mouse_input(flags=BUTTON_FLAGS[button][0]))

    def release(self, button: Button) -> None:
        self._check_button(button)
        self.pressed.discard(button)
        self._send(make_mouse_input(flags=BUTTON_FLAGS[button][1]))

    def click(self, button: Button, count: int = 1) -> None:
        self._check_button(button)
        down, up = BUTTON_FLAGS[button]
        items = []
        for _ in range(max(1, count)):
            items.append(make_mouse_input(flags=down))
            items.append(make_mouse_input(flags=up))
        self._send(*items)

    def scroll(self, notches: int) -> None:
        if notches == 0:
            return
        self._send(make_mouse_input(data=notches * WHEEL_DELTA, flags=MOUSEEVENTF_WHEEL))

    def release_all(self) -> None:
        for button in tuple(self.pressed):
            self.release(button)

    def close(self) -> None:
        self.release_all()

    @staticmethod
    def _check_button(button: Button) -> None:
        if button not in BUTTONS:
            raise ValueError(f"unknown mouse button {button!r}")
