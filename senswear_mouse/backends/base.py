"""Mouse backend interface and the dry-run implementation."""

from __future__ import annotations

import logging
from typing import Callable, Optional, Protocol

Button = str  # "left" | "right" | "middle"
BUTTONS = ("left", "right", "middle")

log = logging.getLogger(__name__)


class MouseBackend(Protocol):
    """Minimal pointer control surface used by the engine."""

    name: str

    def move(self, dx: int, dy: int) -> None: ...

    def press(self, button: Button) -> None: ...

    def release(self, button: Button) -> None: ...

    def click(self, button: Button, count: int = 1) -> None: ...

    def scroll(self, notches: int) -> None:
        """Vertical wheel; positive scrolls up (away from the user)."""
        ...

    def release_all(self) -> None: ...

    def close(self) -> None: ...


class DryRunBackend:
    """Backend that only records what it would do.

    Keeps a virtual cursor position so the output stays meaningful; useful for
    tests and for trying the device without touching the real pointer.
    """

    name = "dry-run"

    def __init__(self, sink: Optional[Callable[[str], None]] = None) -> None:
        self.sink = sink or (lambda message: log.info("%s", message))
        self.x = 0
        self.y = 0
        self.pressed: set[Button] = set()
        self.events: list[tuple] = []

    def _emit(self, event: tuple, message: str) -> None:
        self.events.append(event)
        self.sink(message)

    def move(self, dx: int, dy: int) -> None:
        if dx == 0 and dy == 0:
            return
        self.x += dx
        self.y += dy
        self.events.append(("move", dx, dy))

    def press(self, button: Button) -> None:
        self.pressed.add(button)
        self._emit(("press", button), f"press {button}")

    def release(self, button: Button) -> None:
        self.pressed.discard(button)
        self._emit(("release", button), f"release {button}")

    def click(self, button: Button, count: int = 1) -> None:
        self._emit(("click", button, count), f"click {button} x{count} at ({self.x}, {self.y})")

    def scroll(self, notches: int) -> None:
        self._emit(("scroll", notches), f"scroll {notches:+d}")

    def release_all(self) -> None:
        for button in tuple(self.pressed):
            self.release(button)

    def close(self) -> None:
        self.release_all()
