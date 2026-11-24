"""Rest-bias calibration and the axis-mapping wizard.

Both collectors receive body-frame angular rates in deg/s (before bias
removal) together with the sample interval, and are driven by the engine from
the IMU callback. They are pure so they can be tested with synthetic data.
"""

from __future__ import annotations

import math
import statistics
import time
from dataclasses import dataclass, replace
from enum import Enum
from typing import Callable, Optional

from .config import AXES, AxisMap

Vec3 = tuple[float, float, float]


@dataclass(frozen=True)
class BiasResult:
    bias_dps: Vec3
    noise_dps: Vec3
    samples: int

    @property
    def suggested_dead_zone_dps(self) -> float:
        """Three standard deviations of the noisiest axis, at least 1 deg/s."""

        return max(1.0, 3.0 * max(self.noise_dps))


class BiasCalibrator:
    """Average the angular rate while the device rests."""

    def __init__(self, duration_s: float = 1.5, clock: Callable[[], float] = time.monotonic) -> None:
        self.duration_s = duration_s
        self._clock = clock
        self._started: Optional[float] = None
        self._samples: list[Vec3] = []

    def start(self) -> None:
        self._started = self._clock()
        self._samples = []

    @property
    def progress(self) -> float:
        if self._started is None:
            return 0.0
        if self.duration_s <= 0:
            return 1.0
        return min(1.0, (self._clock() - self._started) / self.duration_s)

    def feed(self, raw_rates_dps: Vec3, dt: float) -> Optional[BiasResult]:
        """Add a sample; returns the result once the duration has elapsed."""

        if self._started is None:
            self.start()
        self._samples.append(raw_rates_dps)
        if self._clock() - self._started < self.duration_s:
            return None
        return self.result()

    def result(self) -> Optional[BiasResult]:
        if len(self._samples) < 2:
            return None
        axes = list(zip(*self._samples))
        bias = tuple(statistics.fmean(axis) for axis in axes)
        noise = tuple(statistics.pstdev(axis) for axis in axes)
        return BiasResult(bias, noise, len(self._samples))  # type: ignore[arg-type]


class WizardPhase(Enum):
    HORIZONTAL = "horizontal"
    VERTICAL = "vertical"


WIZARD_INSTRUCTIONS = {
    WizardPhase.HORIZONTAL: "Wave your hand LEFT and RIGHT, starting towards the RIGHT.",
    WizardPhase.VERTICAL: "Wave your hand UP and DOWN, starting UPWARDS.",
}


@dataclass(frozen=True)
class PhaseResult:
    phase: WizardPhase
    axis: str
    sign: int
    energies: Vec3
    confidence: float
    samples: int


def dominant_axis(samples: list[Vec3], exclude: Optional[int] = None) -> tuple[int, Vec3]:
    """Index of the axis with the most rotational energy, plus energies."""

    energies = [0.0, 0.0, 0.0]
    for s in samples:
        for i in range(3):
            energies[i] += s[i] * s[i]
    best = -1
    for i in range(3):
        if i == exclude:
            continue
        if best < 0 or energies[i] > energies[best]:
            best = i
    return best, (energies[0], energies[1], energies[2])


def first_motion_sign(
    samples: list[Vec3], dts: list[float], axis: int, threshold_deg: float = 8.0
) -> Optional[int]:
    """Sign of the integrated rotation about ``axis`` when it first exceeds the threshold."""

    angle = 0.0
    for s, dt in zip(samples, dts):
        angle += s[axis] * dt
        if abs(angle) >= threshold_deg:
            return 1 if angle > 0 else -1
    return None


class AxisWizard:
    """Measure which body axes map to screen X and Y, and their signs."""

    def __init__(
        self,
        duration_s: float = 3.0,
        clock: Callable[[], float] = time.monotonic,
        bias_dps: Vec3 = (0.0, 0.0, 0.0),
    ) -> None:
        self.duration_s = duration_s
        self._clock = clock
        self.bias_dps = bias_dps
        self.phase: Optional[WizardPhase] = None
        self._started: Optional[float] = None
        self._samples: list[Vec3] = []
        self._dts: list[float] = []
        self.results: dict[WizardPhase, PhaseResult] = {}

    def start(self, phase: WizardPhase) -> None:
        self.phase = phase
        self._started = self._clock()
        self._samples = []
        self._dts = []

    @property
    def progress(self) -> float:
        if self._started is None:
            return 0.0
        if self.duration_s <= 0:
            return 1.0
        return min(1.0, (self._clock() - self._started) / self.duration_s)

    def feed(self, raw_rates_dps: Vec3, dt: float) -> Optional[PhaseResult]:
        if self.phase is None:
            return None
        if self._started is None:
            self._started = self._clock()
        b = self.bias_dps
        self._samples.append(
            (raw_rates_dps[0] - b[0], raw_rates_dps[1] - b[1], raw_rates_dps[2] - b[2])
        )
        self._dts.append(dt)
        if self._clock() - self._started < self.duration_s:
            return None
        return self.finish_phase()

    def finish_phase(self) -> Optional[PhaseResult]:
        phase = self.phase
        if phase is None or len(self._samples) < 5:
            return None
        exclude = None
        if phase is WizardPhase.VERTICAL and WizardPhase.HORIZONTAL in self.results:
            exclude = AXES.index(self.results[WizardPhase.HORIZONTAL].axis)
        index, energies = dominant_axis(self._samples, exclude=exclude)
        total = sum(energies) or 1.0
        confidence = energies[index] / total
        motion_sign = first_motion_sign(self._samples, self._dts, index)
        if motion_sign is None:
            motion_sign = 1
        # Horizontal: the first motion is to the right, so positive rate about
        # this axis must produce positive screen X. Vertical: the first motion
        # is upwards, which is negative screen Y.
        sign = motion_sign if phase is WizardPhase.HORIZONTAL else -motion_sign
        result = PhaseResult(
            phase=phase,
            axis=AXES[index],
            sign=sign,
            energies=energies,
            confidence=confidence,
            samples=len(self._samples),
        )
        self.results[phase] = result
        self.phase = None
        self._started = None
        return result

    def build_axis_map(self, current: AxisMap) -> AxisMap:
        """Combine measured phases with the current map for anything unmeasured."""

        new = replace(current)
        horizontal = self.results.get(WizardPhase.HORIZONTAL)
        vertical = self.results.get(WizardPhase.VERTICAL)
        if horizontal is not None:
            new.x_axis = horizontal.axis
            new.x_sign = horizontal.sign
        if vertical is not None:
            new.y_axis = vertical.axis
            new.y_sign = vertical.sign
        if new.x_axis == new.y_axis:
            # Degenerate measurement; keep the vertical choice on another axis.
            for name in AXES:
                if name != new.x_axis:
                    new.y_axis = name
                    break
        return new


def describe_energies(energies: Vec3) -> str:
    total = sum(energies) or 1.0
    return ", ".join(
        f"{name}={math.sqrt(e):.0f} ({100 * e / total:.0f}%)" for name, e in zip(AXES, energies)
    )
