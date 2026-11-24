"""IMU samples to cursor motion.

Pipeline (per sample)::

    raw gyro / quaternion delta
      -> body-frame angular rate in deg/s, bias removed
      -> mapped to screen axes (fixed axis map, or gravity-levelled)
      -> One Euro smoothing
      -> dead zone, speed-dependent gain
      -> integrated over the sample interval into sub-pixel accumulators
      -> integer cursor delta

Everything here is pure arithmetic; no BLE or OS calls.
"""

from __future__ import annotations

import math
from typing import Optional

from senswear import GyroscopeSample, LinearAccelerationSample, QuaternionSample

from .config import AXES, MotionConfig

Vec3 = tuple[float, float, float]
Quat = tuple[float, float, float, float]  # (x, y, z, w)


# ----------------------------------------------------------- vector maths --
def dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def norm(a: Vec3) -> float:
    return math.sqrt(dot(a, a))


def normalize(a: Vec3) -> Optional[Vec3]:
    length = norm(a)
    if length < 1e-9:
        return None
    return (a[0] / length, a[1] / length, a[2] / length)


def unit_axis(name: str) -> Vec3:
    index = AXES.index(name)
    return tuple(1.0 if i == index else 0.0 for i in range(3))  # type: ignore[return-value]


# ------------------------------------------------------- quaternion maths --
def quat_normalize(q: Quat) -> Optional[Quat]:
    length = math.sqrt(sum(c * c for c in q))
    if length < 1e-9:
        return None
    return (q[0] / length, q[1] / length, q[2] / length, q[3] / length)


def quat_conjugate(q: Quat) -> Quat:
    return (-q[0], -q[1], -q[2], q[3])


def quat_multiply(a: Quat, b: Quat) -> Quat:
    """Hamilton product ``a * b`` for ``(x, y, z, w)`` quaternions."""

    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def quat_to_rotvec(q: Quat) -> Vec3:
    """Rotation vector (axis * angle, radians) of a unit quaternion."""

    x, y, z, w = q
    if w < 0:
        x, y, z, w = -x, -y, -z, -w
    sin_half = math.sqrt(x * x + y * y + z * z)
    if sin_half < 1e-12:
        return (0.0, 0.0, 0.0)
    angle = 2.0 * math.atan2(sin_half, w)
    scale = angle / sin_half
    return (x * scale, y * scale, z * scale)


def gravity_up_from_quaternion(q: Quat) -> Vec3:
    """World "up" expressed in the body frame for a body-to-world quaternion."""

    x, y, z, w = q
    return (2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y))


def body_rate_from_quaternions(previous: Quat, current: Quat, dt: float) -> Vec3:
    """Body-frame angular rate (deg/s) that rotates ``previous`` into ``current``."""

    if dt <= 0:
        return (0.0, 0.0, 0.0)
    delta = quat_multiply(quat_conjugate(previous), current)
    rx, ry, rz = quat_to_rotvec(delta)
    k = math.degrees(1.0) / dt
    return (rx * k, ry * k, rz * k)


# --------------------------------------------------------------- filters --
class OneEuroFilter:
    """Adaptive low-pass filter (Casiez et al. 2012) for noisy, fast signals."""

    def __init__(self, min_cutoff: float, beta: float, d_cutoff: float = 1.0) -> None:
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self._x: Optional[float] = None
        self._dx = 0.0

    def reset(self) -> None:
        self._x = None
        self._dx = 0.0

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, x: float, dt: float) -> float:
        if self._x is None or dt <= 0:
            self._x = x
            self._dx = 0.0
            return x
        dx = (x - self._x) / dt
        a_d = self._alpha(self.d_cutoff, dt)
        self._dx = a_d * dx + (1.0 - a_d) * self._dx
        cutoff = self.min_cutoff + self.beta * abs(self._dx)
        a = self._alpha(cutoff, dt)
        self._x = a * x + (1.0 - a) * self._x
        return self._x


class LowPass3:
    """Exponential low-pass for a 3-vector with a time constant in seconds."""

    def __init__(self, time_constant_s: float) -> None:
        self.time_constant_s = time_constant_s
        self._value: Optional[Vec3] = None

    def reset(self) -> None:
        self._value = None

    @property
    def value(self) -> Optional[Vec3]:
        return self._value

    def __call__(self, v: Vec3, dt: float) -> Vec3:
        if self._value is None or dt <= 0:
            self._value = v
            return v
        a = dt / (self.time_constant_s + dt)
        prev = self._value
        self._value = tuple(a * n + (1.0 - a) * p for n, p in zip(v, prev))  # type: ignore[assignment]
        return self._value


# ------------------------------------------------------------- pipeline --
def soft_dead_zone(rate: float, dead_zone: float) -> float:
    if abs(rate) <= dead_zone:
        return 0.0
    return rate - math.copysign(dead_zone, rate)


class PointerMotion:
    """Convert IMU samples into integer cursor deltas."""

    def __init__(self, config: MotionConfig) -> None:
        self.config = config
        self._filter_h = OneEuroFilter(config.smoothing_min_cutoff_hz, config.smoothing_beta)
        self._filter_v = OneEuroFilter(config.smoothing_min_cutoff_hz, config.smoothing_beta)
        self._gravity_lpf = LowPass3(0.5)
        self._last_ts_us: Optional[int] = None
        self._last_quat: Optional[Quat] = None
        self._acc_x = 0.0
        self._acc_y = 0.0
        self.samples = 0
        # Telemetry for the GUI/calibration.
        self.last_raw_rates_dps: Vec3 = (0.0, 0.0, 0.0)
        self.last_rates_dps: Vec3 = (0.0, 0.0, 0.0)
        self.last_mapped: tuple[float, float] = (0.0, 0.0)
        self.last_dt: float = config.nominal_dt_s
        self.last_speed_factor: float = 1.0
        self._gravity_from_quaternion: Optional[Vec3] = None

    # ----------------------------------------------------------- control ---
    def configure(self, config: MotionConfig) -> None:
        self.config = config
        for f in (self._filter_h, self._filter_v):
            f.min_cutoff = config.smoothing_min_cutoff_hz
            f.beta = config.smoothing_beta

    def reset(self) -> None:
        self._filter_h.reset()
        self._filter_v.reset()
        self._gravity_lpf.reset()
        self._last_ts_us = None
        self._last_quat = None
        self._gravity_from_quaternion = None
        self.clear_accumulators()

    def clear_accumulators(self) -> None:
        self._acc_x = 0.0
        self._acc_y = 0.0

    @property
    def gravity_up(self) -> Optional[Vec3]:
        """Unit vector pointing up, in the body frame, when known."""

        if self.config.source == "quaternion" and self._gravity_from_quaternion is not None:
            return self._gravity_from_quaternion
        value = self._gravity_lpf.value
        return normalize(value) if value is not None else None

    # ------------------------------------------------------------ inputs ---
    def feed_gyro(self, sample: GyroscopeSample) -> tuple[int, int]:
        dt = self._advance_time(sample.timestamp_us, clamp=self.config.max_dt_s)
        scale = 1.0 / self.config.gyro_lsb_per_dps
        raw = (sample.x * scale, sample.y * scale, sample.z * scale)
        return self._process(raw, dt)

    def feed_quaternion(self, sample: QuaternionSample) -> tuple[int, int]:
        q = quat_normalize((sample.x_float, sample.y_float, sample.z_float, sample.w_float))
        if q is None:
            return (0, 0)
        # Allow larger gaps: the orientation delta already spans the gap.
        dt = self._advance_time(sample.timestamp_us, clamp=0.25)
        self._gravity_from_quaternion = normalize(gravity_up_from_quaternion(q))
        previous = self._last_quat
        self._last_quat = q
        if previous is None:
            self.samples += 1
            return (0, 0)
        if dot(previous[:3], q[:3]) + previous[3] * q[3] < 0:
            q = (-q[0], -q[1], -q[2], -q[3])
            self._last_quat = q
        raw = body_rate_from_quaternions(previous, q, dt)
        return self._process(raw, dt)

    def feed_acceleration(self, sample: LinearAccelerationSample) -> None:
        """Track gravity from the (gravity-including) accelerometer stream."""

        self._gravity_lpf((sample.x_g, sample.y_g, sample.z_g), self.config.nominal_dt_s)

    # ----------------------------------------------------------- pipeline ---
    def _advance_time(self, timestamp_us: int, clamp: float) -> float:
        nominal = self.config.nominal_dt_s
        last = self._last_ts_us
        self._last_ts_us = timestamp_us
        if last is None:
            self.last_dt = nominal
            return nominal
        dt = (timestamp_us - last) / 1_000_000.0
        if dt <= 0 or dt > 0.5:
            # Reconnect, clock change or reordered burst: start over.
            self._filter_h.reset()
            self._filter_v.reset()
            self._last_quat = None
            self.clear_accumulators()
            self.last_dt = nominal
            return nominal
        self.last_dt = min(dt, clamp)
        return self.last_dt

    def _process(self, raw: Vec3, dt: float) -> tuple[int, int]:
        cfg = self.config
        self.samples += 1
        self.last_raw_rates_dps = raw
        bias = cfg.bias_dps
        rates: Vec3 = (raw[0] - bias[0], raw[1] - bias[1], raw[2] - bias[2])
        self.last_rates_dps = rates

        h, v = self.map_rates(rates)
        h = self._filter_h(h, dt)
        v = self._filter_v(v, dt)
        self.last_mapped = (h, v)

        h = soft_dead_zone(h, cfg.dead_zone_dps)
        v = soft_dead_zone(v, cfg.dead_zone_dps)
        speed = math.hypot(h, v)
        factor = 1.0 + cfg.acceleration * min(speed / cfg.accel_reference_dps, 2.0)
        self.last_speed_factor = factor
        gain = cfg.gain_px_per_deg * cfg.sensitivity * factor * dt
        self._acc_x += h * gain
        self._acc_y += v * gain
        dx = int(self._acc_x)
        dy = int(self._acc_y)
        self._acc_x -= dx
        self._acc_y -= dy
        return (dx, dy)

    def map_rates(self, rates: Vec3) -> tuple[float, float]:
        """Project body-frame rates (deg/s) onto screen horizontal/vertical."""

        cfg = self.config
        am = cfg.axis_map
        h: Optional[float] = None
        v: Optional[float] = None
        if cfg.level_compensation:
            up = self.gravity_up
            if up is not None:
                h = am.x_sign * dot(rates, up)
                lateral = unit_axis(am.y_axis)
                projection = dot(lateral, up)
                flat = (
                    lateral[0] - projection * up[0],
                    lateral[1] - projection * up[1],
                    lateral[2] - projection * up[2],
                )
                if norm(flat) > 0.3:
                    flat_unit = normalize(flat)
                    if flat_unit is not None:
                        v = am.y_sign * dot(rates, flat_unit)
        if h is None:
            h = am.x_sign * rates[AXES.index(am.x_axis)]
        if v is None:
            v = am.y_sign * rates[AXES.index(am.y_axis)]
        if cfg.invert_x:
            h = -h
        if cfg.invert_y:
            v = -v
        return (h, v)
