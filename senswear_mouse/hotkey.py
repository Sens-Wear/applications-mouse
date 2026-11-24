"""System-wide pause/resume hotkey (Windows only; a no-op elsewhere)."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from typing import Callable, Optional

log = logging.getLogger(__name__)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

MODIFIER_FLAGS = {"ctrl": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "win": MOD_WIN}


class GlobalHotkey:
    """Registers a global hotkey on a background message-loop thread."""

    def __init__(
        self,
        callback: Callable[[], None],
        key: str = "M",
        modifiers: tuple[str, ...] = ("ctrl", "alt"),
    ) -> None:
        if len(key) != 1 or not key.isalnum():
            raise ValueError("hotkey must be a single letter or digit")
        self.callback = callback
        self.key = key.upper()
        self.modifiers = tuple(m.lower() for m in modifiers)
        for m in self.modifiers:
            if m not in MODIFIER_FLAGS:
                raise ValueError(f"unknown modifier {m!r}")
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._ready = threading.Event()
        self.registered = False

    @property
    def description(self) -> str:
        names = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win"}
        return "+".join([names[m] for m in self.modifiers] + [self.key])

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        self._thread = threading.Thread(target=self._run, name="senswear-mouse-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        return self.registered

    def stop(self) -> None:
        if self._thread is None or not self._thread.is_alive() or self._thread_id is None:
            return
        ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(1.0)

    def _run(self) -> None:  # pragma: no cover - needs a Windows message loop
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()
        flags = MOD_NOREPEAT
        for m in self.modifiers:
            flags |= MODIFIER_FLAGS[m]
        self.registered = bool(user32.RegisterHotKey(None, 1, flags, ord(self.key)))
        self._ready.set()
        if not self.registered:
            log.warning("Could not register global hotkey %s (already in use?)", self.description)
            return
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    try:
                        self.callback()
                    except Exception:
                        log.exception("hotkey callback failed")
        finally:
            user32.UnregisterHotKey(None, 1)
