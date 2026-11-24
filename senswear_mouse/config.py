"""Application configuration: dataclasses, defaults, JSON persistence."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

APP_NAME = "SensWearMouse"

AXES = ("x", "y", "z")
MOTION_SOURCES = ("gyro", "quaternion")
BACKENDS = ("auto", "windows", "pynput", "dry-run")


def default_config_path() -> Path:
    """Per-user settings file location."""

    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home())
        return base / APP_NAME / "config.json"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "senswear-mouse" / "config.json"


@dataclass
class AxisMap:
    """Which IMU body axis drives each screen axis, and in which direction.

    ``x_axis``/``y_axis`` name a body axis (``"x"``, ``"y"`` or ``"z"``) whose
    angular rate moves the cursor horizontally/vertically. ``x_sign`` and
    ``y_sign`` are ``+1`` or ``-1``. Positive screen X is to the right and
    positive screen Y is downwards. The defaults assume the board lies on top
    of the wrist with Z pointing away from the skin and X along the forearm;
    run the axis wizard to measure the mapping for the actual strap position.
    """

    x_axis: str = "z"
    x_sign: int = -1
    y_axis: str = "y"
    y_sign: int = -1

    def validate(self) -> None:
        for name in (self.x_axis, self.y_axis):
            if name not in AXES:
                raise ValueError(f"axis must be one of {AXES}, got {name!r}")
        for sign in (self.x_sign, self.y_sign):
            if sign not in (1, -1):
                raise ValueError("axis sign must be +1 or -1")
        if self.x_axis == self.y_axis:
            raise ValueError("screen X and Y must use different body axes")


@dataclass
class MotionConfig:
    """How IMU samples become cursor motion."""

    # "gyro": body-frame angular rate from the gyroscope stream (default).
    # "quaternion": angular rate derived from consecutive Game Rotation Vector
    # samples; tolerant to dropped notifications and bias corrected by the IMU.
    source: str = "gyro"
    # BHI360 gyroscope LSB per degree/second. The firmware does not publish the
    # configured range; 2000 dps full scale (32768 / 2000) is the BHI360 default.
    gyro_lsb_per_dps: float = 16.384
    axis_map: AxisMap = field(default_factory=AxisMap)
    # Use the gravity direction to make horizontal motion a rotation about the
    # world vertical axis regardless of wrist roll. Experimental.
    level_compensation: bool = False
    # Cursor pixels per degree of rotation at low speed, before sensitivity.
    gain_px_per_deg: float = 28.0
    # User-facing multiplier (GUI slider).
    sensitivity: float = 1.0
    # Speed-dependent gain: factor = 1 + acceleration * min(rate / accel_reference, 2).
    acceleration: float = 0.8
    accel_reference_dps: float = 150.0
    # Rates below this (deg/s) are ignored; above it the dead zone is subtracted.
    dead_zone_dps: float = 2.5
    # One Euro filter parameters applied to the mapped angular rates.
    smoothing_min_cutoff_hz: float = 1.5
    smoothing_beta: float = 0.03
    invert_x: bool = False
    invert_y: bool = False
    # Residual angular-rate bias in deg/s (body frame), measured while at rest.
    bias_dps: tuple[float, float, float] = (0.0, 0.0, 0.0)
    # Sample-to-sample time clamp; larger gaps reset the filters.
    max_dt_s: float = 0.05
    nominal_dt_s: float = 0.01

    def validate(self) -> None:
        if self.source not in MOTION_SOURCES:
            raise ValueError(f"motion source must be one of {MOTION_SOURCES}")
        if self.gyro_lsb_per_dps <= 0:
            raise ValueError("gyro_lsb_per_dps must be positive")
        if self.gain_px_per_deg <= 0 or self.sensitivity <= 0:
            raise ValueError("gain and sensitivity must be positive")
        if self.dead_zone_dps < 0 or self.acceleration < 0:
            raise ValueError("dead zone and acceleration must not be negative")
        if self.accel_reference_dps <= 0:
            raise ValueError("accel_reference_dps must be positive")
        if self.smoothing_min_cutoff_hz <= 0 or self.smoothing_beta < 0:
            raise ValueError("invalid smoothing parameters")
        if len(self.bias_dps) != 3:
            raise ValueError("bias_dps needs three components")
        if self.max_dt_s <= 0 or self.nominal_dt_s <= 0:
            raise ValueError("time constants must be positive")
        self.axis_map.validate()


@dataclass
class GestureConfig:
    """How touch gestures become mouse button and wheel actions."""

    # Right swipe (toward the strip tip) scrolls up unless inverted.
    scroll_invert: bool = False
    # Wheel notches per swipe.
    scroll_ticks: int = 1
    # Repeat period while a swipe-and-hold is active, in milliseconds.
    scroll_repeat_ms: int = 150
    # A single click that arrives while the finger has already been down for at
    # least this long is the firmware's flush of the first tap of a
    # double-click-and-hold; wait for the matching click-and-hold.
    double_hold_min_contact_ms: int = 400
    # How long (host time) to wait for that click-and-hold before falling back
    # to a plain left click.
    double_hold_window_ms: int = 250
    # Freeze cursor motion while the finger rests on the strip (except drags).
    freeze_while_touched: bool = True
    # Keep the cursor frozen briefly after the finger lifts.
    release_grace_ms: int = 120
    # While the finger is held, re-read the touch state if no notification
    # arrived for this long (touch notifications are best effort).
    touch_stale_ms: int = 250

    def validate(self) -> None:
        if self.scroll_ticks <= 0:
            raise ValueError("scroll_ticks must be positive")
        for name in (
            "scroll_repeat_ms",
            "double_hold_min_contact_ms",
            "double_hold_window_ms",
            "release_grace_ms",
            "touch_stale_ms",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")


@dataclass
class DeviceConfig:
    """BLE connection options."""

    # BLE address, platform identifier or exact advertised name; None scans
    # for the first SensWear peripheral.
    device: str | None = None
    scan_timeout_s: float = 10.0
    # BHI360 FIFO drain period: samples are delivered in bursts of
    # drain_period_ms / 10 ms. Lower is lower latency but more BLE wakeups.
    drain_period_ms: int = 20
    reconnect_delay_s: float = 2.0
    # Show the mouse state on the on-board RGB LED.
    led_feedback: bool = True
    # Set the device clock from the host on connect.
    time_sync: bool = True

    def validate(self) -> None:
        if self.scan_timeout_s <= 0:
            raise ValueError("scan_timeout_s must be positive")
        if not 1 <= self.drain_period_ms <= 1000:
            raise ValueError("drain_period_ms must be between 1 and 1000")
        if self.reconnect_delay_s < 0:
            raise ValueError("reconnect_delay_s must not be negative")


@dataclass
class AppConfig:
    device: DeviceConfig = field(default_factory=DeviceConfig)
    motion: MotionConfig = field(default_factory=MotionConfig)
    gestures: GestureConfig = field(default_factory=GestureConfig)
    # "auto" picks the native Windows backend on Windows and pynput elsewhere.
    backend: str = "auto"
    # Move the cursor with relative events (OS pointer acceleration applies)
    # instead of absolute positioning.
    relative_moves: bool = False
    # Register Ctrl+Alt+M as a global pause/resume hotkey (Windows).
    hotkey: bool = True
    # Start paused.
    start_paused: bool = False
    # Local gesture bridge (127.0.0.1 only) that streams IMU gestures to
    # browser games such as Ring Wizard.
    bridge: bool = True
    bridge_port: int = 8787

    def validate(self) -> None:
        if self.backend not in BACKENDS:
            raise ValueError(f"backend must be one of {BACKENDS}")
        if not 1 <= self.bridge_port <= 65535:
            raise ValueError("bridge_port must be between 1 and 65535")
        self.device.validate()
        self.motion.validate()
        self.gestures.validate()

    # ----------------------------------------------------------------- JSON --
    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        config = cls()
        _merge_into_dataclass(config, data)
        return config

    def save(self, path: Path | None = None) -> Path:
        path = path or default_config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        """Load settings, returning defaults when the file does not exist."""

        path = path or default_config_path()
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"{path}: expected a JSON object")
        return cls.from_dict(data)


def _merge_into_dataclass(target: Any, data: dict[str, Any]) -> None:
    """Recursively copy known keys from ``data`` onto a dataclass instance."""

    known = {f.name for f in fields(target)}
    for key, value in data.items():
        if key not in known:
            continue
        current = getattr(target, key)
        if is_dataclass(current) and isinstance(value, dict):
            _merge_into_dataclass(current, value)
        elif isinstance(current, tuple) and isinstance(value, (list, tuple)):
            setattr(target, key, tuple(value))
        elif current is None or value is None:
            setattr(target, key, value)
        elif isinstance(current, bool) or isinstance(value, bool):
            if isinstance(current, bool) and isinstance(value, bool):
                setattr(target, key, value)
            else:
                raise ValueError(f"config key {key!r}: expected {type(current).__name__}")
        elif isinstance(current, float) and isinstance(value, (int, float)):
            setattr(target, key, float(value))
        elif isinstance(value, type(current)):
            setattr(target, key, value)
        else:
            raise ValueError(f"config key {key!r}: expected {type(current).__name__}")
