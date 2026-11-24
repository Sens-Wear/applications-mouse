"""Pointer motion pipeline and quaternion helper tests."""

from __future__ import annotations

import math

import pytest
from senswear import GyroscopeSample, LinearAccelerationSample, QuaternionSample

from senswear_mouse.config import AxisMap, MotionConfig
from senswear_mouse.motion import (
    OneEuroFilter,
    PointerMotion,
    body_rate_from_quaternions,
    gravity_up_from_quaternion,
    quat_multiply,
    quat_to_rotvec,
    soft_dead_zone,
)

LSB = 16.384
US = 1_000_000


def passthrough_config(**overrides) -> MotionConfig:
    """Configuration without smoothing, acceleration or dead zone."""

    base = dict(
        smoothing_min_cutoff_hz=1e6,
        smoothing_beta=0.0,
        acceleration=0.0,
        dead_zone_dps=0.0,
        gain_px_per_deg=28.0,
        sensitivity=1.0,
        axis_map=AxisMap(x_axis="z", x_sign=-1, y_axis="y", y_sign=-1),
    )
    base.update(overrides)
    return MotionConfig(**base)


def gyro(ts_ms: float, x_dps: float = 0.0, y_dps: float = 0.0, z_dps: float = 0.0) -> GyroscopeSample:
    return GyroscopeSample(int(ts_ms * 1000), round(x_dps * LSB), round(y_dps * LSB), round(z_dps * LSB))


def quat_about(axis: tuple[float, float, float], degrees: float) -> tuple[float, float, float, float]:
    half = math.radians(degrees) / 2
    s = math.sin(half)
    return (axis[0] * s, axis[1] * s, axis[2] * s, math.cos(half))


# ------------------------------------------------------------ helpers ----
def test_quaternion_rotvec_and_product():
    identity = (0.0, 0.0, 0.0, 1.0)
    q = quat_about((0, 0, 1), 90)
    assert quat_multiply(identity, q) == pytest.approx(q)
    rx, ry, rz = quat_to_rotvec(q)
    assert (rx, ry) == pytest.approx((0, 0), abs=1e-9)
    assert rz == pytest.approx(math.pi / 2)
    # Negated quaternion represents the same rotation.
    assert quat_to_rotvec(tuple(-c for c in q)) == pytest.approx((rx, ry, rz))


def test_gravity_up_from_quaternion():
    assert gravity_up_from_quaternion((0.0, 0.0, 0.0, 1.0)) == pytest.approx((0, 0, 1))
    # Rolling the body 90 degrees about X brings world "up" onto body +Y.
    assert gravity_up_from_quaternion(quat_about((1, 0, 0), 90)) == pytest.approx((0, 1, 0), abs=1e-9)
    assert gravity_up_from_quaternion(quat_about((0, 1, 0), 90)) == pytest.approx((-1, 0, 0), abs=1e-9)


def test_body_rate_from_quaternions():
    prev = (0.0, 0.0, 0.0, 1.0)
    cur = quat_about((0, 1, 0), 1.0)
    assert body_rate_from_quaternions(prev, cur, 0.01) == pytest.approx((0, 100, 0), abs=1e-6)
    assert body_rate_from_quaternions(prev, cur, 0.0) == (0, 0, 0)


def test_soft_dead_zone():
    assert soft_dead_zone(1.0, 2.0) == 0.0
    assert soft_dead_zone(5.0, 2.0) == 3.0
    assert soft_dead_zone(-5.0, 2.0) == -3.0


def test_one_euro_filter_tracks_constant_and_smooths_noise():
    f = OneEuroFilter(min_cutoff=1.0, beta=0.0)
    value = 0.0
    for _ in range(300):
        value = f(10.0, 0.01)
    assert value == pytest.approx(10.0, abs=0.01)
    f.reset()
    outputs = [f(10.0 + (1 if i % 2 else -1), 0.01) for i in range(100)]
    assert max(abs(o - 10.0) for o in outputs[50:]) < 0.5


# ------------------------------------------------------------ pipeline ----
def test_gyro_rotation_moves_cursor_through_axis_map():
    motion = PointerMotion(passthrough_config())
    motion.feed_gyro(gyro(0, z_dps=-100))  # first sample only establishes time
    total_x = total_y = 0
    for i in range(1, 11):
        dx, dy = motion.feed_gyro(gyro(10 * i, z_dps=-100))
        total_x += dx
        total_y += dy
    # x_sign=-1 with negative z rate gives rightward motion: 100 deg/s * 28 px/deg * 0.1 s.
    assert total_x == 280
    assert total_y == 0
    assert motion.last_rates_dps == pytest.approx((0, 0, -100), abs=0.1)


def test_vertical_axis_and_inversion():
    motion = PointerMotion(passthrough_config(invert_y=True))
    motion.feed_gyro(gyro(0, y_dps=50))
    total_y = sum(motion.feed_gyro(gyro(10 * i, y_dps=50))[1] for i in range(1, 11))
    # y_sign=-1 then invert_y: positive y rate moves down.
    assert total_y == 140


def test_dead_zone_blocks_slow_rotation_and_subtracts_above():
    motion = PointerMotion(passthrough_config(dead_zone_dps=5.0))
    motion.feed_gyro(gyro(0, z_dps=-4))
    assert all(motion.feed_gyro(gyro(10 * i, z_dps=-4)) == (0, 0) for i in range(1, 21))
    motion = PointerMotion(passthrough_config(dead_zone_dps=5.0))
    motion.feed_gyro(gyro(0, z_dps=-105))
    total = sum(motion.feed_gyro(gyro(10 * i, z_dps=-105))[0] for i in range(1, 11))
    assert total == 280


def test_bias_is_subtracted():
    motion = PointerMotion(passthrough_config(bias_dps=(0.0, 0.0, -3.0)))
    motion.feed_gyro(gyro(0, z_dps=-3))
    assert all(motion.feed_gyro(gyro(10 * i, z_dps=-3)) == (0, 0) for i in range(1, 21))


def test_subpixel_motion_accumulates():
    motion = PointerMotion(passthrough_config(gain_px_per_deg=1.0))
    motion.feed_gyro(gyro(0, z_dps=-25))
    deltas = [motion.feed_gyro(gyro(10 * i, z_dps=-25))[0] for i in range(1, 9)]
    # 0.25 px per sample (the first sample already contributed 0.25 px with
    # the nominal interval): one pixel every four samples.
    assert deltas == [0, 0, 1, 0, 0, 0, 1, 0]


def test_acceleration_scales_fast_motion():
    slow = PointerMotion(passthrough_config(acceleration=1.0, accel_reference_dps=100.0))
    slow.feed_gyro(gyro(0, z_dps=-100))
    slow.feed_gyro(gyro(10, z_dps=-100))
    assert slow.last_speed_factor == pytest.approx(2.0, rel=1e-3)


def test_time_gap_resets_without_jump():
    motion = PointerMotion(passthrough_config())
    motion.feed_gyro(gyro(0, z_dps=-100))
    motion.feed_gyro(gyro(10, z_dps=-100))
    dx, _ = motion.feed_gyro(gyro(5000, z_dps=-100))
    # A 5 s gap must not integrate over the gap: at most one nominal step.
    assert 0 <= dx <= 28
    dx, _ = motion.feed_gyro(gyro(5010, z_dps=-100))
    assert dx == 28


def test_large_dt_is_clamped():
    motion = PointerMotion(passthrough_config(max_dt_s=0.05))
    motion.feed_gyro(gyro(0, z_dps=-100))
    dx, _ = motion.feed_gyro(gyro(200, z_dps=-100))  # 0.2 s gap, clamped to 0.05 s
    assert dx == 140


def test_quaternion_source_matches_gyro_result():
    motion = PointerMotion(passthrough_config(source="quaternion"))
    total = 0
    for i in range(0, 11):
        q = quat_about((0, 0, 1), -1.0 * i)  # -100 deg/s about body z
        sample = QuaternionSample(10 * i * 1000, *(round(c * 16384) for c in q), 0)
        total += motion.feed_quaternion(sample)[0]
    assert total == pytest.approx(280, abs=2)
    assert motion.gravity_up == pytest.approx((0, 0, 1), abs=1e-3)


def test_quaternion_sign_flip_is_handled():
    motion = PointerMotion(passthrough_config(source="quaternion"))
    q0 = quat_about((0, 0, 1), 0)
    q1 = tuple(-c for c in quat_about((0, 0, 1), -1.0))
    motion.feed_quaternion(QuaternionSample(0, *(round(c * 16384) for c in q0), 0))
    dx, _ = motion.feed_quaternion(QuaternionSample(10_000, *(round(c * 16384) for c in q1), 0))
    assert dx == 28


def test_level_compensation_uses_gravity_from_accelerometer():
    config = passthrough_config(level_compensation=True, axis_map=AxisMap("z", -1, "y", -1))
    motion = PointerMotion(config)
    # Device rolled so that body +X points up; a rotation about body X is now a yaw.
    for _ in range(200):
        motion.feed_acceleration(LinearAccelerationSample(0, 4096, 0, 0))
    assert motion.gravity_up == pytest.approx((1, 0, 0), abs=1e-6)
    motion.feed_gyro(gyro(0, x_dps=-100))
    total = sum(motion.feed_gyro(gyro(10 * i, x_dps=-100))[0] for i in range(1, 11))
    assert total == 280
    # The lateral axis y stays horizontal, so vertical motion is unchanged.
    h, v = motion.map_rates((0.0, 40.0, 0.0))
    assert h == pytest.approx(0.0)
    assert v == pytest.approx(-40.0)


def test_level_compensation_falls_back_without_gravity():
    motion = PointerMotion(passthrough_config(level_compensation=True))
    assert motion.map_rates((0.0, 0.0, -10.0)) == (10.0, 0.0)


def test_configure_updates_filters_and_validation():
    motion = PointerMotion(passthrough_config())
    new = passthrough_config(smoothing_min_cutoff_hz=2.0, smoothing_beta=0.1)
    motion.configure(new)
    assert motion._filter_h.min_cutoff == 2.0
    with pytest.raises(ValueError):
        MotionConfig(axis_map=AxisMap("z", -1, "z", 1)).validate()
    with pytest.raises(ValueError):
        MotionConfig(source="magic").validate()
