"""Open the bundled demo games in the default browser.

* ``ringbay``: Ring Bay, which uses every touch gesture (tap, double tap,
  swipes, hold to drag, double tap and hold for right click).
* ``glide``: Ring Bay Glide, which only needs pointer movement. It suits
  firmware builds without the touch service.
* ``wizard``: Ring Wizard, played with the wrist gestures the IMU detects
  (flick in, flick out, shake). The events reach the page through the gesture
  bridge, so it opens from the bridge's local web address, not from a file.
"""

from __future__ import annotations

import logging
import webbrowser
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

GAME_DIR = Path(__file__).resolve().parent.parent / "game"
GAMES = {
    "ringbay": GAME_DIR / "index.html",
    "glide": GAME_DIR / "glide.html",
    "wizard": GAME_DIR / "wizard.html",
}
GAME_TITLES = {"ringbay": "Ring Bay", "glide": "Ring Bay Glide", "wizard": "Ring Wizard"}
#: Games that need the gesture bridge (served over http://127.0.0.1).
BRIDGE_GAMES = frozenset({"wizard"})
DEFAULT_GAME = "ringbay"
# Kept for callers of the original single-game launcher.
GAME_PATH = GAMES[DEFAULT_GAME]


def game_path(name: str = DEFAULT_GAME) -> Path:
    try:
        return GAMES[name]
    except KeyError:
        raise ValueError(f"unknown game {name!r}; choose one of: {', '.join(GAMES)}") from None


def game_available(name: str = DEFAULT_GAME) -> bool:
    return game_path(name).is_file()


def game_url(name: str = DEFAULT_GAME, base_url: Optional[str] = None) -> str:
    """The page's address: under ``base_url`` when given, else a file URI."""

    path = game_path(name)
    if base_url:
        return f"{base_url.rstrip('/')}/{path.name}"
    return path.as_uri()


def open_game(name: str = DEFAULT_GAME, base_url: Optional[str] = None) -> bool:
    """Launch a game page; returns False when it is missing or cannot open."""

    path = game_path(name)
    if not path.is_file():
        log.error("Game not found at %s", path)
        return False
    if name in BRIDGE_GAMES and not base_url:
        log.error("%s needs the gesture bridge of senswear-mouse", GAME_TITLES[name])
        return False
    try:
        return bool(webbrowser.open(game_url(name, base_url)))
    except Exception as exc:  # pragma: no cover - depends on the desktop
        log.error("Could not open the browser: %r", exc)
        return False
