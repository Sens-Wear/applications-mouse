"""BLE session management and the glue between SDK streams and the pointer.

The engine owns one :class:`senswear.SenswearClient` at a time, keeps the IMU
and touch streams subscribed, feeds samples into :mod:`motion` and
:mod:`gestures`, and executes the resulting pointer actions on a backend. It
reconnects automatically and can be controlled from another thread (GUI)
through the thread-safe public methods.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Callable, Optional, Protocol

from senswear import (
    ActivitySample,
    DeviceFeature,
    DeviceNotFoundError,
    GestureSample,
    GyroscopeSample,
    LinearAccelerationSample,
    QuaternionSample,
    SenswearClient,
    TouchGestureSample,
    TouchState,
)

from .backends.base import MouseBackend
from .calibration import (
    WIZARD_INSTRUCTIONS,
    AxisWizard,
    BiasCalibrator,
    BiasResult,
    PhaseResult,
    WizardPhase,
    describe_energies,
)
from .config import AppConfig, AxisMap
from .gestures import ActionType, GestureInterpreter, HoldKind, MouseAction, gesture_name
from .imu_events import describe_activity_sample, describe_gesture_sample
from .motion import PointerMotion

log = logging.getLogger(__name__)

LED_OFF = "#000000"
LED_ACTIVE = "#002800"  # dim green: connected and moving the pointer
LED_PAUSED = "#281400"  # amber: connected but paused
LED_DRAG = "#000040"  # blue: left button held
LED_CALIBRATING = "#141414"  # white: collecting calibration samples


@dataclass
class StatusSnapshot:
    """Read-only view of the engine for user interfaces."""

    connected: bool = False
    scanning: bool = False
    device_name: Optional[str] = None
    address: Optional[str] = None
    firmware: Optional[str] = None
    battery: Optional[int] = None
    paused: bool = False
    motion_allowed: bool = False
    motion_reason: str = ""
    touch: str = "unknown"
    touch_available: Optional[bool] = None
    imu_rate_hz: float = 0.0
    last_gesture: Optional[str] = None
    last_action: Optional[str] = None
    rates_dps: tuple[float, float] = (0.0, 0.0)
    gravity_up: Optional[tuple[float, float, float]] = None
    calibration: Optional[str] = None
    calibration_progress: float = 0.0
    backend: str = ""
    axis_map: Optional[AxisMap] = None
    # A game asked the engine to stop moving the pointer (gesture bridge).
    pointer_held: bool = False


@dataclass
class EngineEvent:
    """Notification delivered to the listener (in the engine's thread)."""

    kind: str  # "log" | "status" | "bias" | "wizard-phase" | "wizard-done"
    payload: Any = None
    level: int = logging.INFO


Listener = Callable[[EngineEvent], None]
#: Receives decoded IMU events (see :mod:`senswear_mouse.imu_events`).
ImuListener = Callable[[dict], None]


class EngineService(Protocol):
    """Something that runs inside the engine's event loop, e.g. the gesture bridge."""

    name: str

    async def start(self, engine: "MouseEngine") -> None: ...

    async def stop(self) -> None: ...


class MouseEngine:
    def __init__(
        self,
        config: AppConfig,
        backend: MouseBackend,
        listener: Optional[Listener] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.backend = backend
        self._listener = listener
        self._clock = clock
        self.interpreter = GestureInterpreter(config.gestures, clock)
        self.motion = PointerMotion(config.motion)
        self.paused = config.start_paused
        self.calibrate_bias_on_connect = False
        self.status = StatusSnapshot(backend=backend.name, paused=self.paused)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_thread: Optional[int] = None
        self._stop: Optional[asyncio.Event] = None
        self._client: Optional[SenswearClient] = None
        self._bias_calibrator: Optional[BiasCalibrator] = None
        self._wizard: Optional[AxisWizard] = None
        self._imu_count = 0
        self._imu_window_start = clock()
        self._imu_rate_hz = 0.0
        self._led_current: Optional[str] = None
        self._led_wanted: Optional[str] = None
        self._led_task: Optional[asyncio.Task] = None
        self._led_failures = 0
        self._touch_enabled_by_us = False
        self._move_failures = 0
        self._callback_failures = 0
        self._imu_listeners: list[ImuListener] = []
        self._pointer_holds: set[str] = set()
        self._services: list[EngineService] = []

    # ------------------------------------------------------------- events --
    def _emit(self, kind: str, payload: Any = None, level: int = logging.INFO) -> None:
        if self._listener is not None:
            try:
                self._listener(EngineEvent(kind, payload, level))
            except Exception:  # pragma: no cover - listener bugs must not kill the engine
                log.exception("engine listener failed")

    def _log(self, message: str, level: int = logging.INFO) -> None:
        log.log(level, message)
        self._emit("log", message, level)

    def log(self, message: str, level: int = logging.INFO) -> None:
        """Write to the application log (GUI and console); for services."""

        self._log(message, level)

    def add_service(self, service: EngineService) -> None:
        """Run ``service`` in the engine's loop for as long as :meth:`run` runs."""

        self._services.append(service)

    # The IMU listener list is only touched from the engine's loop thread.
    def add_imu_listener(self, listener: ImuListener) -> None:
        if listener not in self._imu_listeners:
            self._imu_listeners.append(listener)

    def remove_imu_listener(self, listener: ImuListener) -> None:
        if listener in self._imu_listeners:
            self._imu_listeners.remove(listener)

    def _publish_imu(self, event: dict) -> None:
        for listener in tuple(self._imu_listeners):
            try:
                listener(event)
            except Exception:  # pragma: no cover - listener bugs must not kill the engine
                log.exception("IMU event listener failed")

    # ---------------------------------------------------------- lifecycle --
    async def run(self) -> None:
        """Connect, stream and reconnect until :meth:`request_stop`."""

        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self._stop = asyncio.Event()
        self._log(f"Pointer backend: {self.backend.name}")
        if self.paused:
            self._log("Starting paused")
        started: list[EngineService] = []
        for service in self._services:
            try:
                await service.start(self)
                started.append(service)
            except Exception as exc:
                self._log(f"{service.name} could not start: {exc!r}", logging.ERROR)
        try:
            while not self._stop.is_set():
                try:
                    await self._session()
                except asyncio.CancelledError:
                    raise
                except DeviceNotFoundError as exc:
                    self._log(str(exc), logging.WARNING)
                except Exception as exc:
                    self._log(f"Connection failed: {exc!r}", logging.ERROR)
                    log.debug("connection failure", exc_info=True)
                if self._stop.is_set():
                    break
                delay = self.config.device.reconnect_delay_s
                self._log(f"Retrying in {delay:.1f} s")
                await self._wait_stop(delay)
        finally:
            for service in reversed(started):
                try:
                    await service.stop()
                except Exception as exc:
                    log.debug("%s stop failed: %r", service.name, exc)
            self._pointer_holds.clear()
            self.backend.release_all()
            self.status = replace(self.status, connected=False, scanning=False)
            self._publish_status()
            self._log("Engine stopped")

    def request_stop(self) -> None:
        self._call_in_loop(self._stop_now)

    def _stop_now(self) -> None:
        if self._stop is not None:
            self._stop.set()

    async def _wait_stop(self, timeout: float) -> None:
        assert self._stop is not None
        try:
            await asyncio.wait_for(self._stop.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    def _call_in_loop(self, fn: Callable[..., Any], *args: Any) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or threading.get_ident() == self._loop_thread:
            fn(*args)
        else:
            loop.call_soon_threadsafe(fn, *args)

    # ------------------------------------------------------------ session --
    async def _session(self) -> None:
        assert self._stop is not None
        device_cfg = self.config.device
        target = device_cfg.device or "the first SensWear device"
        self.status = replace(self.status, scanning=True)
        self._publish_status()
        self._log(f"Scanning for {target} ...")
        client = SenswearClient(device_cfg.device, timeout=device_cfg.scan_timeout_s)
        await client.connect()
        self._client = client
        self._touch_enabled_by_us = False
        self._led_current = None
        self._led_failures = 0
        self.interpreter.reset()
        self.motion.reset()
        self.status = replace(
            self.status,
            connected=True,
            scanning=False,
            address=client.address,
            device_name=device_cfg.device,
            firmware=None,
            battery=None,
            touch_available=None,
        )
        self._log(f"Connected to {client.address or 'unknown address'}")
        try:
            await self._identify(client)
            await self._sync_time(client)
            await self._start_touch(client)
            await self._start_imu(client)
            await self._start_battery(client)
            self._schedule_led()
            self._publish_status()
            if self.calibrate_bias_on_connect:
                self.calibrate_bias_on_connect = False
                self._start_bias_calibration(1.5)
            tasks = [
                asyncio.create_task(self._tick_loop(), name="senswear-mouse-tick"),
                asyncio.create_task(self._touch_poll_loop(), name="senswear-mouse-touch-poll"),
            ]
            try:
                while client.is_connected and not self._stop.is_set():
                    await self._wait_stop(0.5)
                if not client.is_connected:
                    self._log("Device disconnected", logging.WARNING)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self._execute(self.interpreter.reset())
            self.backend.release_all()
            self._cancel_calibration(silent=True)
            await self._teardown(client)
            self._client = None
            self.status = replace(
                self.status,
                connected=False,
                scanning=False,
                imu_rate_hz=0.0,
                touch="unknown",
                motion_allowed=False,
            )
            self._publish_status()

    async def _identify(self, client: SenswearClient) -> None:
        try:
            info = await asyncio.wait_for(client.device_info.read(), 5.0)
        except Exception as exc:
            self._log(f"Device info unavailable ({exc!r}); assuming IMU and touch", logging.DEBUG)
            return
        caps = info.capabilities
        has_imu = caps.has_feature(DeviceFeature.IMU)
        has_touch = caps.has_feature(DeviceFeature.TOUCH)
        shields = ", ".join(s.name.lower() for s in caps.shields) or "none"
        self.status = replace(self.status, firmware=info.firmware_version, touch_available=has_touch)
        self._log(
            f"Firmware {info.firmware_version}; daughter board(s) compiled in: {shields}; "
            f"IMU={has_imu} touch={has_touch}"
        )
        if not has_imu:
            self._log("This firmware build has no IMU service; the pointer cannot move", logging.ERROR)
        if not has_touch:
            self._log(
                "This firmware build has no touch service; gestures are disabled. Flash the "
                "senswear_touch firmware preset to use taps, swipes and holds.",
                logging.WARNING,
            )

    async def _sync_time(self, client: SenswearClient) -> None:
        if not self.config.device.time_sync:
            return
        try:
            await asyncio.wait_for(client.time.set(datetime.now(timezone.utc)), 5.0)
        except Exception as exc:
            self._log(f"Clock sync skipped: {exc!r}", logging.DEBUG)

    async def _start_touch(self, client: SenswearClient) -> None:
        if self.status.touch_available is False:
            return
        try:
            await client.touch.subscribe_state(self._on_touch_state)
            await client.touch.subscribe_gesture(self._on_touch_gesture)
            if not await client.touch.sampling_enabled():
                await client.touch.set_sampling_enabled(True)
                self._touch_enabled_by_us = True
        except Exception as exc:
            self.status = replace(self.status, touch_available=False)
            self._log(f"Touch service unavailable; gestures disabled ({exc!r})", logging.WARNING)
            return
        self.status = replace(self.status, touch_available=True)
        self._log("Touch gestures enabled")

    async def _start_imu(self, client: SenswearClient) -> None:
        drain = self.config.device.drain_period_ms
        await client.imu.set_drain_period_ms(drain)
        await self._subscribe_imu(client)
        await client.imu.set_physical_streams_enabled(True)
        self._log(f"IMU streaming: source={self.config.motion.source}, drain period {drain} ms")

    async def _subscribe_imu(self, client: SenswearClient) -> None:
        motion_cfg = self.config.motion
        await client.imu.unsubscribe_all()
        self.motion.reset()
        if motion_cfg.source == "quaternion":
            await client.imu.subscribe_quaternion(self._on_quaternion)
        else:
            await client.imu.subscribe_gyroscope(self._on_gyro)
            if motion_cfg.level_compensation:
                await client.imu.subscribe_linear_acceleration(self._on_acceleration)
        # Wrist gestures, motion/wear events and activity transitions detected
        # on the BHI360 itself. Optional: pointer control works without them.
        try:
            await client.imu.subscribe_gesture(self._on_imu_gesture)
            await client.imu.subscribe_activity(self._on_imu_activity)
        except Exception as exc:
            self._log(f"IMU gesture events unavailable: {exc!r}", logging.WARNING)

    async def _reconfigure_imu(self) -> None:
        client = self._client
        if client is None or not client.is_connected:
            return
        try:
            await self._subscribe_imu(client)
            self._log(f"IMU source switched to {self.config.motion.source}")
        except Exception as exc:
            self._log(f"IMU reconfiguration failed: {exc!r}", logging.ERROR)

    async def _start_battery(self, client: SenswearClient) -> None:
        try:
            level = await asyncio.wait_for(client.battery.read(), 5.0)
            self.status = replace(self.status, battery=level.percent)
            await client.battery.subscribe(self._on_battery)
        except Exception as exc:
            self._log(f"Battery level unavailable: {exc!r}", logging.DEBUG)

    async def _teardown(self, client: SenswearClient) -> None:
        if client.is_connected:
            steps: list[tuple[str, Callable[[], Any]]] = [
                ("imu unsubscribe", client.imu.unsubscribe_all),
                ("imu streams off", lambda: client.imu.set_physical_streams_enabled(False)),
                ("touch unsubscribe", client.touch.unsubscribe_all),
                ("battery unsubscribe", client.battery.unsubscribe),
                ("led off", lambda: client.led.set(LED_OFF, response=False)),
            ]
            if self._touch_enabled_by_us:
                steps.insert(3, ("touch sampling off", lambda: client.touch.set_sampling_enabled(False)))
            for name, step in steps:
                if name == "led off" and (not self.config.device.led_feedback or self._led_current is None):
                    continue
                try:
                    await asyncio.wait_for(step(), 3.0)
                except Exception as exc:
                    log.debug("teardown step %s failed: %r", name, exc)
        try:
            await asyncio.wait_for(client.disconnect(), 5.0)
        except Exception as exc:
            log.debug("disconnect failed: %r", exc)

    # ---------------------------------------------------------- callbacks --
    # Bleak delivers notifications on the event-loop thread and the SDK calls
    # these synchronously, so they may touch engine state directly. They must
    # never raise: an exception would surface as a loop callback error.
    def _guarded(self, name: str, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as exc:
            self._callback_failures += 1
            if self._callback_failures <= 3:
                self._log(f"{name} handler failed: {exc!r}", logging.ERROR)
                log.debug("handler failure", exc_info=True)

    def _on_gyro(self, sample: GyroscopeSample) -> None:
        self._imu_count += 1
        self._guarded("gyroscope", lambda: self._after_motion_sample(self.motion.feed_gyro(sample)))

    def _on_quaternion(self, sample: QuaternionSample) -> None:
        self._imu_count += 1
        self._guarded(
            "quaternion", lambda: self._after_motion_sample(self.motion.feed_quaternion(sample))
        )

    def _on_acceleration(self, sample: LinearAccelerationSample) -> None:
        self._guarded("acceleration", lambda: self.motion.feed_acceleration(sample))

    def _after_motion_sample(self, delta: tuple[int, int]) -> None:
        if self._feed_calibration():
            self.motion.clear_accumulators()
            return
        if self.paused or self._pointer_holds:
            self.motion.clear_accumulators()
            return
        allowed, _ = self.interpreter.motion_allowed()
        if not allowed:
            self.motion.clear_accumulators()
            return
        dx, dy = delta
        if dx == 0 and dy == 0:
            return
        try:
            self.backend.move(dx, dy)
        except Exception as exc:
            self._move_failures += 1
            if self._move_failures <= 3:
                self._log(f"Pointer move failed: {exc!r}", logging.ERROR)

    def _on_touch_state(self, sample: TouchState) -> None:
        def handle() -> None:
            self._execute(self.interpreter.on_touch_state(sample))
            self._schedule_led()

        self._guarded("touch state", handle)

    def _on_touch_gesture(self, sample: TouchGestureSample) -> None:
        def handle() -> None:
            name = gesture_name(sample)
            self.status = replace(self.status, last_gesture=name)
            self._log(f"Gesture: {name}", logging.DEBUG)
            self._execute(self.interpreter.on_gesture(sample))

        self._guarded("touch gesture", handle)

    def _on_imu_gesture(self, sample: GestureSample) -> None:
        def handle() -> None:
            event = describe_gesture_sample(sample)
            if event is None:
                return
            event["host_time"] = time.time()
            if event["kind"] == "gesture":
                label = event["label"].lower()
                self.status = replace(self.status, last_gesture=f"wrist {label}")
                self._log(f"Wrist gesture: {label}")
            else:
                self._log(f"IMU event: {event['label']}", logging.DEBUG)
            self._publish_imu(event)

        self._guarded("IMU gesture", handle)

    def _on_imu_activity(self, sample: ActivitySample) -> None:
        def handle() -> None:
            event = describe_activity_sample(sample)
            event["host_time"] = time.time()
            self._log(f"Activity: {event['label'].lower()}", logging.DEBUG)
            self._publish_imu(event)

        self._guarded("IMU activity", handle)

    def _on_battery(self, level: Any) -> None:
        self.status = replace(self.status, battery=int(level.percent))

    # ------------------------------------------------------------ actions --
    def _execute(self, actions: list[MouseAction]) -> None:
        for action in actions:
            if self.paused and action.type is not ActionType.DRAG_END:
                continue
            try:
                self._perform(action)
            except Exception as exc:
                self._log(f"Pointer action {action.describe()} failed: {exc!r}", logging.ERROR)
                continue
            self.status = replace(self.status, last_action=action.describe())
            level = logging.DEBUG if action.reason == "scroll repeat" else logging.INFO
            self._log(f"Action: {action.describe()} ({action.reason})", level)
        if actions:
            self._schedule_led()

    def _perform(self, action: MouseAction) -> None:
        backend = self.backend
        if action.type is ActionType.LEFT_CLICK:
            backend.click("left")
        elif action.type is ActionType.DOUBLE_CLICK:
            backend.click("left", 2)
        elif action.type is ActionType.RIGHT_CLICK:
            backend.click("right")
        elif action.type is ActionType.DRAG_START:
            backend.press("left")
        elif action.type is ActionType.DRAG_END:
            backend.release("left")
        elif action.type is ActionType.SCROLL:
            backend.scroll(action.amount)

    # -------------------------------------------------------- background --
    async def _tick_loop(self) -> None:
        next_status = 0.0
        while True:
            await asyncio.sleep(0.02)
            self._execute(self.interpreter.tick())
            now = self._clock()
            if now >= next_status:
                next_status = now + 0.2
                self._publish_status()

    async def _touch_poll_loop(self) -> None:
        while True:
            await asyncio.sleep(0.1)
            client = self._client
            if client is None or not self.status.touch_available:
                continue
            if not self.interpreter.needs_touch_poll():
                continue
            try:
                state = await asyncio.wait_for(client.touch.read_state(), 1.0)
            except Exception as exc:
                log.debug("touch state poll failed: %r", exc)
                continue
            self._on_touch_state(state)

    # ---------------------------------------------------------------- LED --
    def _led_target(self) -> Optional[str]:
        if self._client is None or not self.status.connected:
            return None
        if self._bias_calibrator is not None or (self._wizard is not None and self._wizard.phase):
            return LED_CALIBRATING
        if self.paused:
            return LED_PAUSED
        if self.interpreter.hold is HoldKind.DRAG:
            return LED_DRAG
        return LED_ACTIVE

    def _schedule_led(self) -> None:
        if not self.config.device.led_feedback or self._led_failures >= 3:
            return
        target = self._led_target()
        if target is None or target == self._led_current:
            return
        self._led_wanted = target
        if self._led_task is None or self._led_task.done():
            if self._loop is not None:
                self._led_task = self._loop.create_task(self._led_worker())

    async def _led_worker(self) -> None:
        while self._led_wanted is not None and self._led_wanted != self._led_current:
            client = self._client
            color = self._led_wanted
            if client is None or not client.is_connected:
                return
            try:
                await asyncio.wait_for(client.led.set(color, response=False), 2.0)
                self._led_current = color
            except Exception as exc:
                self._led_failures += 1
                log.debug("LED update failed: %r", exc)
                return

    # ------------------------------------------------------------- status --
    def _publish_status(self) -> None:
        now = self._clock()
        elapsed = now - self._imu_window_start
        if elapsed >= 1.0:
            self._imu_rate_hz = self._imu_count / elapsed
            self._imu_count = 0
            self._imu_window_start = now
        allowed, reason = self.interpreter.motion_allowed(now)
        calibration = None
        progress = 0.0
        if self._bias_calibrator is not None:
            calibration = "bias: hold still"
            progress = self._bias_calibrator.progress
        elif self._wizard is not None and self._wizard.phase is not None:
            calibration = f"wizard: {self._wizard.phase.value}"
            progress = self._wizard.progress
        held = bool(self._pointer_holds)
        if self.paused:
            reason = "paused"
        elif calibration:
            reason = calibration
        elif held:
            reason = "held by game"
        self.status = replace(
            self.status,
            paused=self.paused,
            pointer_held=held,
            motion_allowed=allowed and not self.paused and calibration is None and not held,
            motion_reason=reason,
            touch=self.interpreter.describe_touch(),
            imu_rate_hz=self._imu_rate_hz,
            rates_dps=self.motion.last_mapped,
            gravity_up=self.motion.gravity_up,
            calibration=calibration,
            calibration_progress=progress,
            axis_map=replace(self.config.motion.axis_map),
        )
        self._emit("status", self.status)

    # ----------------------------------------------------------- controls --
    # Every public control is safe to call from any thread.
    def set_pointer_hold(self, owner: str, held: bool) -> None:
        """Stop (or resume) pointer motion on behalf of ``owner``.

        A game played with wrist gestures holds the pointer so flicks do not
        fling it around. Gestures, clicks and the GUI keep working. Motion
        resumes once every owner has released its hold.
        """

        self._call_in_loop(self._set_pointer_hold, owner, held)

    def _set_pointer_hold(self, owner: str, held: bool) -> None:
        before = bool(self._pointer_holds)
        if held:
            self._pointer_holds.add(owner)
        else:
            self._pointer_holds.discard(owner)
        after = bool(self._pointer_holds)
        if before != after:
            self.motion.clear_accumulators()
            self._log("Pointer held while a gesture game is played" if after else "Pointer released by the game")
            self._publish_status()

    def set_paused(self, paused: bool) -> None:
        self._call_in_loop(self._set_paused, paused)

    def toggle_paused(self) -> None:
        self._call_in_loop(lambda: self._set_paused(not self.paused))

    def _set_paused(self, paused: bool) -> None:
        if paused == self.paused:
            return
        if paused:
            self._execute(self.interpreter.reset())
            self.backend.release_all()
        self.paused = paused
        self.motion.clear_accumulators()
        self._log("Paused" if paused else "Resumed")
        self._schedule_led()
        self._publish_status()

    def update_motion(self, **changes: Any) -> None:
        self._call_in_loop(self._update_motion, changes)

    def _update_motion(self, changes: dict[str, Any]) -> None:
        cfg = self.config.motion
        before = replace(cfg, axis_map=replace(cfg.axis_map))
        resubscribe = False
        for key, value in changes.items():
            if key == "axis_map":
                value = value if isinstance(value, AxisMap) else AxisMap(**value)
            if key in ("source", "level_compensation") and getattr(cfg, key) != value:
                resubscribe = True
            setattr(cfg, key, value)
        try:
            cfg.validate()
        except ValueError as exc:
            self._log(f"Rejected motion settings: {exc}", logging.ERROR)
            for f in ("source", "level_compensation", "axis_map", "gain_px_per_deg", "sensitivity",
                      "acceleration", "dead_zone_dps", "invert_x", "invert_y", "bias_dps",
                      "smoothing_min_cutoff_hz", "smoothing_beta"):
                setattr(cfg, f, getattr(before, f))
            return
        self.motion.configure(cfg)
        if resubscribe and self._loop is not None and self._client is not None:
            self._loop.create_task(self._reconfigure_imu())

    def update_gestures(self, **changes: Any) -> None:
        self._call_in_loop(self._update_gestures, changes)

    def _update_gestures(self, changes: dict[str, Any]) -> None:
        cfg = self.config.gestures
        before = replace(cfg)
        for key, value in changes.items():
            setattr(cfg, key, value)
        try:
            cfg.validate()
        except ValueError as exc:
            self._log(f"Rejected gesture settings: {exc}", logging.ERROR)
            for f in before.__dataclass_fields__:
                setattr(cfg, f, getattr(before, f))

    def start_bias_calibration(self, duration_s: float = 1.5) -> None:
        self._call_in_loop(self._start_bias_calibration, duration_s)

    def _start_bias_calibration(self, duration_s: float) -> None:
        self._wizard_phase_stop()
        self._bias_calibrator = BiasCalibrator(duration_s, self._clock)
        self._bias_calibrator.start()
        self._log(f"Calibrating rest bias: hold the device still for {duration_s:.1f} s")
        self._schedule_led()
        self._publish_status()

    def start_wizard_phase(self, phase: WizardPhase, duration_s: float = 3.0) -> None:
        self._call_in_loop(self._start_wizard_phase, phase, duration_s)

    def _start_wizard_phase(self, phase: WizardPhase, duration_s: float) -> None:
        self._bias_calibrator = None
        if self._wizard is None:
            self._wizard = AxisWizard(duration_s, self._clock, self.config.motion.bias_dps)
        self._wizard.duration_s = duration_s
        self._wizard.bias_dps = self.config.motion.bias_dps
        self._wizard.start(phase)
        self._log(f"Axis wizard ({phase.value}): {WIZARD_INSTRUCTIONS[phase]}")
        self._schedule_led()
        self._publish_status()

    def finish_wizard(self) -> None:
        self._call_in_loop(self._finish_wizard)

    def _finish_wizard(self) -> None:
        wizard = self._wizard
        self._wizard = None
        if wizard is None or not wizard.results:
            self._log("Axis wizard: nothing measured", logging.WARNING)
            self._emit("wizard-done", None)
            return
        axis_map = wizard.build_axis_map(self.config.motion.axis_map)
        self._update_motion({"axis_map": axis_map})
        self._log(
            f"Axis map applied: X <- {'+' if axis_map.x_sign > 0 else '-'}{axis_map.x_axis}, "
            f"Y <- {'+' if axis_map.y_sign > 0 else '-'}{axis_map.y_axis}"
        )
        self._emit("wizard-done", axis_map)
        self._schedule_led()
        self._publish_status()

    def cancel_calibration(self) -> None:
        self._call_in_loop(self._cancel_calibration, False)

    def _cancel_calibration(self, silent: bool) -> None:
        active = self._bias_calibrator is not None or self._wizard is not None
        self._bias_calibrator = None
        self._wizard = None
        if active and not silent:
            self._log("Calibration cancelled")
        self._schedule_led()

    def _wizard_phase_stop(self) -> None:
        if self._wizard is not None:
            self._wizard.phase = None

    def _feed_calibration(self) -> bool:
        raw = self.motion.last_raw_rates_dps
        dt = self.motion.last_dt
        if self._bias_calibrator is not None:
            result = self._bias_calibrator.feed(raw, dt)
            if result is not None:
                self._bias_calibrator = None
                self._apply_bias(result)
            return True
        wizard = self._wizard
        if wizard is not None and wizard.phase is not None:
            result = wizard.feed(raw, dt)
            if result is not None:
                self._on_wizard_phase_done(result)
            return True
        return False

    def _apply_bias(self, result: BiasResult) -> None:
        self._update_motion({"bias_dps": tuple(result.bias_dps)})
        bx, by, bz = result.bias_dps
        nx, ny, nz = result.noise_dps
        self._log(
            f"Rest bias set to ({bx:.2f}, {by:.2f}, {bz:.2f}) deg/s from {result.samples} samples; "
            f"noise ({nx:.2f}, {ny:.2f}, {nz:.2f}) deg/s, suggested dead zone "
            f"{result.suggested_dead_zone_dps:.1f} deg/s"
        )
        self._emit("bias", result)
        self._schedule_led()
        self._publish_status()

    def _on_wizard_phase_done(self, result: PhaseResult) -> None:
        sign = "+" if result.sign > 0 else "-"
        self._log(
            f"Axis wizard {result.phase.value}: axis {sign}{result.axis} "
            f"(confidence {result.confidence:.0%}; energy {describe_energies(result.energies)})"
        )
        if result.confidence < 0.5:
            self._log("Low confidence: move more decisively along one direction", logging.WARNING)
        self._emit("wizard-phase", result)
        self._schedule_led()
        self._publish_status()
