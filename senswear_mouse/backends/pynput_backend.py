"""Cross-platform pointer control through the optional ``pynput`` package."""

from __future__ import annotations

from .base import BUTTONS, Button


class PynputBackend:
    name = "pynput"

    def __init__(self, relative_moves: bool = False) -> None:
        try:
            from pynput.mouse import Button as PynputButton, Controller
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise RuntimeError(
                "The pynput backend needs the 'pynput' package: python -m pip install pynput"
            ) from exc
        self._controller = Controller()
        self._buttons = {
            "left": PynputButton.left,
            "right": PynputButton.right,
            "middle": PynputButton.middle,
        }
        self.relative_moves = relative_moves
        self.pressed: set[Button] = set()

    def move(self, dx: int, dy: int) -> None:
        if dx == 0 and dy == 0:
            return
        if self.relative_moves:
            self._controller.move(dx, dy)
        else:
            x, y = self._controller.position
            self._controller.position = (x + dx, y + dy)

    def press(self, button: Button) -> None:
        self._check(button)
        self.pressed.add(button)
        self._controller.press(self._buttons[button])

    def release(self, button: Button) -> None:
        self._check(button)
        self.pressed.discard(button)
        self._controller.release(self._buttons[button])

    def click(self, button: Button, count: int = 1) -> None:
        self._check(button)
        self._controller.click(self._buttons[button], max(1, count))

    def scroll(self, notches: int) -> None:
        if notches:
            self._controller.scroll(0, notches)

    def release_all(self) -> None:
        for button in tuple(self.pressed):
            self.release(button)

    def close(self) -> None:
        self.release_all()

    @staticmethod
    def _check(button: Button) -> None:
        if button not in BUTTONS:
            raise ValueError(f"unknown mouse button {button!r}")
