"""Gesture interpreter tests driven by firmware-like event sequences."""

from __future__ import annotations

from senswear import TouchGesture, TouchGestureSample, TouchState

from senswear_mouse.config import GestureConfig
from senswear_mouse.gestures import ActionType, GestureInterpreter, HoldKind

MS = 1000  # microseconds per millisecond


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Harness:
    """Feeds touch frames with consistent firmware and host time."""

    def __init__(self, config: GestureConfig | None = None) -> None:
        self.clock = FakeClock()
        self.config = config or GestureConfig()
        self.interp = GestureInterpreter(self.config, self.clock)
        self.fw_ms = 0

    def at(self, fw_ms: int) -> None:
        delta = fw_ms - self.fw_ms
        assert delta >= 0
        self.clock.advance(delta / 1000.0)
        self.fw_ms = fw_ms

    def state(self, fw_ms: int, touched: bool, x: int = 400):
        self.at(fw_ms)
        return self.interp.on_touch_state(TouchState(fw_ms * MS, touched, x if touched else 0, 0))

    def gesture(self, fw_ms: int, gesture: TouchGesture):
        self.at(fw_ms)
        return self.interp.on_gesture(TouchGestureSample(fw_ms * MS, int(gesture), 0))

    def tick(self, fw_ms: int):
        self.at(fw_ms)
        return self.interp.tick()


def types(actions):
    return [a.type for a in actions]


def test_plain_tap_is_an_immediate_left_click():
    h = Harness()
    assert h.state(0, True) == []
    assert h.state(60, False) == []
    # The firmware flushes the tap 250 ms after release, in an untouched frame.
    assert h.state(310, False) == []
    actions = h.gesture(310, TouchGesture.SINGLE_CLICK)
    assert types(actions) == [ActionType.LEFT_CLICK]
    assert not h.interp.pending_click
    assert h.tick(400) == []


def test_double_tap_is_a_double_click():
    h = Harness()
    h.state(0, True)
    h.state(60, False)
    h.state(150, True)
    h.state(210, False)
    actions = h.gesture(210, TouchGesture.DOUBLE_CLICK)
    assert types(actions) == [ActionType.DOUBLE_CLICK]
    assert h.tick(600) == []


def test_click_and_hold_drags_until_release():
    h = Harness()
    h.state(0, True)
    for t in range(20, 500, 20):
        h.state(t, True)
    actions = h.gesture(500, TouchGesture.CLICK_AND_HOLD)
    assert types(actions) == [ActionType.DRAG_START]
    assert h.interp.hold is HoldKind.DRAG
    assert h.interp.motion_allowed() == (True, "drag")
    for t in range(520, 800, 20):
        assert h.state(t, True) == []
    actions = h.state(800, False)
    assert types(actions) == [ActionType.DRAG_END]
    assert h.interp.hold is None
    # Release grace keeps the pointer still briefly.
    assert h.interp.motion_allowed()[0] is False
    h.tick(800 + h.config.release_grace_ms + 5)
    assert h.interp.motion_allowed() == (True, "")


def test_double_click_and_hold_is_a_right_click_only():
    h = Harness()
    h.state(0, True)
    h.state(60, False)
    h.state(150, True)  # second contact within the double-tap window
    for t in range(170, 650, 20):
        h.state(t, True)
    # Frame 650: firmware flushes the first tap while the finger is still down.
    assert h.state(650, True) == []
    assert h.gesture(650, TouchGesture.SINGLE_CLICK) == []
    assert h.interp.pending_click
    assert h.interp.motion_allowed() == (False, "pending click")
    # Next frame carries the queued hold.
    assert h.state(670, True) == []
    actions = h.gesture(670, TouchGesture.CLICK_AND_HOLD)
    assert types(actions) == [ActionType.RIGHT_CLICK]
    assert h.interp.hold is HoldKind.RIGHT_CLICK
    assert h.interp.motion_allowed()[0] is False
    assert h.tick(900) == []
    # Lifting the finger ends the hold without any drag release.
    assert h.state(950, False) == []
    assert h.interp.hold is None


def test_pending_click_falls_back_to_left_click_on_timeout():
    h = Harness()
    h.state(0, True)
    for t in range(20, 500, 20):
        h.state(t, True)
    assert h.gesture(500, TouchGesture.SINGLE_CLICK) == []
    assert h.tick(600) == []
    actions = h.tick(500 + h.config.double_hold_window_ms + 1)
    assert types(actions) == [ActionType.LEFT_CLICK]
    assert not h.interp.pending_click


def test_late_second_contact_flushes_tap_as_left_click_immediately():
    h = Harness()
    h.state(0, True)
    h.state(60, False)
    # Second contact after the double-tap window: firmware flushes the first
    # tap in the frame in which the new contact begins.
    assert h.state(400, True) == []
    actions = h.gesture(400, TouchGesture.SINGLE_CLICK)
    assert types(actions) == [ActionType.LEFT_CLICK]
    assert not h.interp.pending_click


def test_swipes_scroll_and_respect_inversion_and_ticks():
    h = Harness()
    right = h.gesture(100, TouchGesture.RIGHT_SWIPE)
    left = h.gesture(200, TouchGesture.LEFT_SWIPE)
    assert [(a.type, a.amount) for a in right] == [(ActionType.SCROLL, 1)]
    assert [(a.type, a.amount) for a in left] == [(ActionType.SCROLL, -1)]

    inverted = Harness(GestureConfig(scroll_invert=True, scroll_ticks=3))
    right = inverted.gesture(100, TouchGesture.RIGHT_SWIPE)
    assert [(a.type, a.amount) for a in right] == [(ActionType.SCROLL, -3)]


def test_swipe_and_hold_repeats_until_release():
    h = Harness(GestureConfig(scroll_repeat_ms=100))
    h.state(0, True, x=100)
    for t in range(20, 300, 20):
        h.state(t, True, x=100 + t)
    first = h.gesture(300, TouchGesture.RIGHT_SWIPE_AND_HOLD)
    assert [(a.type, a.amount) for a in first] == [(ActionType.SCROLL, 1)]
    assert h.interp.hold is HoldKind.SCROLL
    assert h.tick(350) == []
    assert [a.amount for a in h.tick(405)] == [1]
    assert [a.amount for a in h.tick(510)] == [1]
    assert h.state(530, False) == []
    assert h.interp.hold is None
    assert h.tick(700) == []


def test_motion_is_frozen_while_touching_unless_disabled():
    h = Harness()
    assert h.interp.motion_allowed() == (True, "")
    h.state(0, True)
    assert h.interp.motion_allowed() == (False, "touching")
    h.state(100, False)
    assert h.interp.motion_allowed() == (False, "release grace")
    h.tick(100 + h.config.release_grace_ms + 1)
    assert h.interp.motion_allowed() == (True, "")

    free = Harness(GestureConfig(freeze_while_touched=False))
    free.state(0, True)
    assert free.interp.motion_allowed() == (True, "")


def test_needs_touch_poll_when_notifications_go_quiet():
    h = Harness(GestureConfig(touch_stale_ms=200))
    assert h.interp.needs_touch_poll() is False
    h.state(0, True)
    assert h.interp.needs_touch_poll() is False
    h.at(150)
    assert h.interp.needs_touch_poll() is False
    h.at(250)
    assert h.interp.needs_touch_poll() is True
    h.state(260, False)
    assert h.interp.needs_touch_poll() is False


def test_reset_during_drag_releases_button():
    h = Harness()
    h.state(0, True)
    h.gesture(500, TouchGesture.CLICK_AND_HOLD)
    assert types(h.interp.reset()) == [ActionType.DRAG_END]
    assert h.interp.touched is None
    assert h.interp.reset() == []


def test_without_touch_state_single_click_uses_time_window():
    h = Harness()
    assert h.gesture(500, TouchGesture.SINGLE_CLICK) == []
    actions = h.gesture(520, TouchGesture.CLICK_AND_HOLD)
    assert types(actions) == [ActionType.RIGHT_CLICK]

    h2 = Harness()
    assert h2.gesture(500, TouchGesture.SINGLE_CLICK) == []
    actions = h2.tick(500 + h2.config.double_hold_window_ms + 1)
    assert types(actions) == [ActionType.LEFT_CLICK]


def test_swipe_flushes_a_pending_click_first():
    h = Harness()
    h.state(0, True)
    for t in range(20, 500, 20):
        h.state(t, True)
    assert h.gesture(500, TouchGesture.SINGLE_CLICK) == []
    actions = h.gesture(520, TouchGesture.RIGHT_SWIPE_AND_HOLD)
    assert types(actions) == [ActionType.LEFT_CLICK, ActionType.SCROLL]


def test_double_click_drops_pending_click():
    h = Harness()
    assert h.gesture(500, TouchGesture.SINGLE_CLICK) == []
    assert types(h.gesture(520, TouchGesture.DOUBLE_CLICK)) == [ActionType.DOUBLE_CLICK]
    assert h.tick(1000) == []


def test_unknown_and_legacy_gestures_are_ignored():
    h = Harness()
    assert h.gesture(100, TouchGesture.UP_SWIPE) == []
    assert h.interp.on_gesture(TouchGestureSample(200 * MS, 42, 0)) == []
    assert h.interp.last_gesture == "gesture#42"


def test_describe_touch():
    h = Harness()
    assert h.interp.describe_touch() == "unknown"
    h.state(0, True)
    assert h.interp.describe_touch() == "down"
    h.gesture(500, TouchGesture.CLICK_AND_HOLD)
    assert h.interp.describe_touch() == "down (drag)"
    h.state(600, False)
    assert h.interp.describe_touch() == "up"
