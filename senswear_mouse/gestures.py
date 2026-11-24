"""Translate firmware touch gestures and touch state into mouse actions.

The SensWear firmware decodes taps, double taps, click-and-hold and swipes on
the 1D touch strip and publishes them on the touch gesture characteristic.
This module maps those events onto mouse semantics:

* ``SINGLE_CLICK``  -> left click
* ``DOUBLE_CLICK``  -> left double click
* ``RIGHT_SWIPE`` / ``LEFT_SWIPE`` -> wheel up / wheel down
* ``*_SWIPE_AND_HOLD`` -> repeated wheel notches until the finger lifts
* ``CLICK_AND_HOLD`` -> left button held (drag) until the finger lifts
* double click and hold -> right click

The firmware never emits a "release" gesture. The end of a hold is taken from
the touch state stream (``touched`` going false). A double-click-and-hold is
not a dedicated firmware gesture either: the recognizer flushes the first tap
as ``SINGLE_CLICK`` in the same frame in which the second, held contact
qualifies as ``CLICK_AND_HOLD`` (the hold is delivered one frame later). That
pair is recognised here by the fact that the single click arrives while the
finger has already been down for longer than the tap limit.

All logic is pure and uses an injectable clock so it can be unit tested.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

from senswear import TouchGesture, TouchGestureSample, TouchState

from .config import GestureConfig


class ActionType(Enum):
    LEFT_CLICK = "left-click"
    DOUBLE_CLICK = "double-click"
    RIGHT_CLICK = "right-click"
    DRAG_START = "drag-start"
    DRAG_END = "drag-end"
    SCROLL = "scroll"


@dataclass(frozen=True)
class MouseAction:
    type: ActionType
    # Wheel notches for SCROLL: positive scrolls up (away from the user).
    amount: int = 0
    reason: str = ""

    def describe(self) -> str:
        if self.type is ActionType.SCROLL:
            direction = "up" if self.amount > 0 else "down"
            return f"scroll {direction} x{abs(self.amount)}"
        return self.type.value


class HoldKind(Enum):
    DRAG = "drag"
    SCROLL = "scroll"
    RIGHT_CLICK = "right-click"


@dataclass
class _PendingClick:
    deadline: float
    timestamp_us: int


def gesture_name(sample: TouchGestureSample) -> str:
    gesture = sample.gesture_type
    if isinstance(gesture, TouchGesture):
        return gesture.name
    return f"gesture#{gesture}"


class GestureInterpreter:
    """State machine from touch notifications to :class:`MouseAction` lists."""

    def __init__(
        self,
        config: GestureConfig,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._clock = clock
        self.touched: Optional[bool] = None
        self.contact_start_us: Optional[int] = None
        self.last_state_us: Optional[int] = None
        self.last_state_host: Optional[float] = None
        self.release_host: Optional[float] = None
        self.hold: Optional[HoldKind] = None
        self._pending: Optional[_PendingClick] = None
        self._scroll_direction = 0
        self._next_scroll_host = 0.0
        self.last_gesture: Optional[str] = None

    # ------------------------------------------------------------ inputs ---
    def on_touch_state(self, sample: TouchState) -> list[MouseAction]:
        now = self._clock()
        was = self.touched
        self.touched = bool(sample.touched)
        self.last_state_us = sample.timestamp_us
        self.last_state_host = now
        actions: list[MouseAction] = []
        if self.touched:
            if was is not True:
                self.contact_start_us = sample.timestamp_us
        elif was is not False:
            self.release_host = now
            self.contact_start_us = None
            actions.extend(self._end_hold())
        return actions

    def on_gesture(self, sample: TouchGestureSample) -> list[MouseAction]:
        now = self._clock()
        gesture = sample.gesture_type
        self.last_gesture = gesture_name(sample)
        actions: list[MouseAction] = []

        if gesture is TouchGesture.SINGLE_CLICK:
            actions.extend(self._on_single_click(sample.timestamp_us, now))
        elif gesture is TouchGesture.CLICK_AND_HOLD:
            if self._pending is not None:
                self._pending = None
                self.hold = HoldKind.RIGHT_CLICK
                actions.append(
                    MouseAction(ActionType.RIGHT_CLICK, reason="double click and hold")
                )
            elif self.hold is None:
                self.hold = HoldKind.DRAG
                actions.append(MouseAction(ActionType.DRAG_START, reason="click and hold"))
        elif gesture is TouchGesture.DOUBLE_CLICK:
            # A double click cannot coexist with a pending single click from
            # the same taps; drop the pending one rather than triple clicking.
            self._pending = None
            actions.append(MouseAction(ActionType.DOUBLE_CLICK, reason="double click"))
        elif gesture in (TouchGesture.RIGHT_SWIPE, TouchGesture.LEFT_SWIPE):
            actions.extend(self._flush_pending())
            direction = self._scroll_sign(gesture is TouchGesture.RIGHT_SWIPE)
            actions.append(self._scroll_action(direction, "swipe"))
        elif gesture in (
            TouchGesture.RIGHT_SWIPE_AND_HOLD,
            TouchGesture.LEFT_SWIPE_AND_HOLD,
        ):
            actions.extend(self._flush_pending())
            direction = self._scroll_sign(gesture is TouchGesture.RIGHT_SWIPE_AND_HOLD)
            if self.hold is None:
                self.hold = HoldKind.SCROLL
                self._scroll_direction = direction
                self._next_scroll_host = now + self.config.scroll_repeat_ms / 1000.0
                actions.append(self._scroll_action(direction, "swipe and hold"))
        # UP/DOWN swipe codes are legacy values the slider firmware never emits.
        return actions

    def tick(self, now: Optional[float] = None) -> list[MouseAction]:
        """Advance timers; call periodically (every 10-50 ms)."""

        now = self._clock() if now is None else now
        actions: list[MouseAction] = []
        if self._pending is not None and now >= self._pending.deadline:
            self._pending = None
            actions.append(
                MouseAction(ActionType.LEFT_CLICK, reason="single click (hold timeout)")
            )
        if self.hold is HoldKind.SCROLL and now >= self._next_scroll_host:
            self._next_scroll_host = now + self.config.scroll_repeat_ms / 1000.0
            actions.append(self._scroll_action(self._scroll_direction, "scroll repeat"))
        return actions

    def reset(self) -> list[MouseAction]:
        """Forget all touch state, ending any active hold."""

        actions = self._end_hold()
        self.touched = None
        self.contact_start_us = None
        self.last_state_us = None
        self.last_state_host = None
        self.release_host = None
        self._pending = None
        return actions

    # ----------------------------------------------------------- queries ---
    def motion_allowed(self, now: Optional[float] = None) -> tuple[bool, str]:
        """Whether IMU motion may move the cursor right now, and why not."""

        now = self._clock() if now is None else now
        if self.hold is HoldKind.DRAG:
            return True, "drag"
        if self.hold is not None:
            return False, self.hold.value
        if self._pending is not None:
            return False, "pending click"
        if self.config.freeze_while_touched and self.touched:
            return False, "touching"
        if (
            self.release_host is not None
            and now - self.release_host < self.config.release_grace_ms / 1000.0
        ):
            return False, "release grace"
        return True, ""

    def needs_touch_poll(self, now: Optional[float] = None) -> bool:
        """True when the finger is believed down but notifications went quiet."""

        now = self._clock() if now is None else now
        if not (self.touched or self.hold is not None):
            return False
        if self.last_state_host is None:
            return True
        return now - self.last_state_host >= self.config.touch_stale_ms / 1000.0

    @property
    def pending_click(self) -> bool:
        return self._pending is not None

    def describe_touch(self) -> str:
        if self.touched is None:
            return "unknown"
        if self.hold is not None:
            return f"down ({self.hold.value})"
        return "down" if self.touched else "up"

    # ----------------------------------------------------------- helpers ---
    def _on_single_click(self, timestamp_us: int, now: float) -> list[MouseAction]:
        min_contact_us = self.config.double_hold_min_contact_ms * 1000
        window_s = self.config.double_hold_window_ms / 1000.0
        if self.touched is None:
            # No touch-state information at all: fall back to a time window.
            self._pending = _PendingClick(now + window_s, timestamp_us)
            return []
        if (
            self.touched
            and self.contact_start_us is not None
            and timestamp_us - self.contact_start_us >= min_contact_us
        ):
            # The finger has been down longer than a tap: this is the flushed
            # first tap of a double-click-and-hold. Wait for CLICK_AND_HOLD.
            self._pending = _PendingClick(now + window_s, timestamp_us)
            return []
        return [MouseAction(ActionType.LEFT_CLICK, reason="single click")]

    def _flush_pending(self) -> list[MouseAction]:
        if self._pending is None:
            return []
        self._pending = None
        return [MouseAction(ActionType.LEFT_CLICK, reason="single click (flushed)")]

    def _end_hold(self) -> list[MouseAction]:
        hold = self.hold
        self.hold = None
        self._scroll_direction = 0
        if hold is HoldKind.DRAG:
            return [MouseAction(ActionType.DRAG_END, reason="release")]
        return []

    def _scroll_sign(self, right_swipe: bool) -> int:
        direction = 1 if right_swipe else -1
        return -direction if self.config.scroll_invert else direction

    def _scroll_action(self, direction: int, reason: str) -> MouseAction:
        return MouseAction(
            ActionType.SCROLL, amount=direction * self.config.scroll_ticks, reason=reason
        )
