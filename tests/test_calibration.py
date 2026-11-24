"""Bias calibration and axis wizard tests with synthetic motion."""

from __future__ import annotations

import math

import pytest

from senswear_mouse.calibration import (
    AxisWizard,
    BiasCalibrator,
    WizardPhase,
    dominant_axis,
    first_motion_sign,
)
from senswear_mouse.config import AxisMap


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_bias_calibrator_averages_samples():
    clock = FakeClock()
    cal = BiasCalibrator(duration_s=1.0, clock=clock)
    cal.start()
    result = None
    for i in range(101):
        clock.now = i * 0.01
        noise = 0.5 if i % 2 else -0.5
        result = cal.feed((1.0 + noise, -2.0, 0.25), 0.01)
        if result is not None:
            break
    assert result is not None
    assert result.bias_dps == pytest.approx((1.0, -2.0, 0.25), abs=0.01)
    assert result.noise_dps[0] == pytest.approx(0.5, abs=0.01)
    assert result.samples == 101
    assert result.suggested_dead_zone_dps == pytest.approx(1.5, abs=0.05)
    assert cal.progress == 1.0


def test_bias_calibrator_needs_samples():
    cal = BiasCalibrator(duration_s=0.0, clock=FakeClock())
    assert cal.result() is None


def test_dominant_axis_and_sign():
    samples = [(1.0, 20.0, -2.0)] * 10 + [(1.0, -20.0, -2.0)] * 10
    index, energies = dominant_axis(samples)
    assert index == 1
    assert energies[1] > energies[0] + energies[2]
    assert dominant_axis(samples, exclude=1)[0] == 2
    dts = [0.05] * 20
    assert first_motion_sign(samples, dts, 1) == 1
    assert first_motion_sign([(0.0, -20.0, 0.0)] * 20, dts, 1) == -1
    assert first_motion_sign([(0.0, 0.1, 0.0)] * 20, dts, 1) is None


def wave(axis: int, first_positive: bool, duration: float = 3.0, dt: float = 0.01):
    """Angular-rate samples of a sinusoidal wave about one axis."""

    samples = []
    steps = int(duration / dt)
    for i in range(steps):
        rate = 120.0 * math.sin(2 * math.pi * i * dt / 1.0)
        if not first_positive:
            rate = -rate
        vec = [3.0, -2.0, 1.0]  # small cross-axis noise
        vec[axis] += rate
        samples.append(tuple(vec))
    return samples


def run_phase(wizard: AxisWizard, clock: FakeClock, phase: WizardPhase, samples, dt=0.01):
    wizard.start(phase)
    result = None
    for i, s in enumerate(samples):
        clock.now += dt
        result = wizard.feed(s, dt)
        if result is not None:
            break
    if result is None:
        result = wizard.finish_phase()
    return result


def test_axis_wizard_measures_mapping():
    clock = FakeClock()
    wizard = AxisWizard(duration_s=2.5, clock=clock, bias_dps=(3.0, -2.0, 1.0))
    horizontal = run_phase(wizard, clock, WizardPhase.HORIZONTAL, wave(2, first_positive=False))
    assert horizontal is not None
    assert horizontal.axis == "z"
    assert horizontal.sign == -1  # first motion (to the right) was a negative rotation
    assert horizontal.confidence > 0.9

    vertical = run_phase(wizard, clock, WizardPhase.VERTICAL, wave(1, first_positive=True))
    assert vertical is not None
    assert vertical.axis == "y"
    assert vertical.sign == -1  # first motion upwards must become negative screen Y

    axis_map = wizard.build_axis_map(AxisMap("x", 1, "x", 1))
    assert axis_map == AxisMap(x_axis="z", x_sign=-1, y_axis="y", y_sign=-1)
    axis_map.validate()


def test_axis_wizard_vertical_excludes_horizontal_axis():
    clock = FakeClock()
    wizard = AxisWizard(duration_s=2.0, clock=clock)
    run_phase(wizard, clock, WizardPhase.HORIZONTAL, wave(2, True))
    # The same axis dominates the vertical phase: it must pick another one.
    vertical = run_phase(wizard, clock, WizardPhase.VERTICAL, wave(2, True))
    assert vertical is not None
    assert vertical.axis != "z"
    axis_map = wizard.build_axis_map(AxisMap())
    axis_map.validate()


def test_axis_wizard_partial_results_keep_current_map():
    clock = FakeClock()
    wizard = AxisWizard(duration_s=2.0, clock=clock)
    run_phase(wizard, clock, WizardPhase.HORIZONTAL, wave(0, True))
    axis_map = wizard.build_axis_map(AxisMap(x_axis="z", x_sign=-1, y_axis="y", y_sign=1))
    assert axis_map == AxisMap(x_axis="x", x_sign=1, y_axis="y", y_sign=1)


def test_axis_wizard_ignores_samples_without_phase():
    wizard = AxisWizard(clock=FakeClock())
    assert wizard.feed((1.0, 2.0, 3.0), 0.01) is None
    assert wizard.finish_phase() is None
    assert wizard.progress == 0.0
