"""Engine integration tests with a fake SensWear client (no BLE hardware)."""

from __future__ import annotations

import asyncio
import logging

import pytest
from senswear import (
    ActivitySample,
    BatteryLevel,
    DaughterBoard,
    DeviceCapabilities,
    DeviceFeature,
    DeviceInfo,
    GestureSample,
    GyroscopeSample,
    TouchGesture,
    TouchGestureSample,
    TouchState,
)

from senswear_mouse import engine as engine_module
from senswear_mouse.backends.base import DryRunBackend
from senswear_mouse.config import AppConfig
from senswear_mouse.engine import MouseEngine

LSB = 16.384


class FakeImu:
    def __init__(self) -> None:
        self.gyro_cb = None
        self.quat_cb = None
        self.accel_cb = None
        self.gesture_cb = None
        self.activity_cb = None
        self.drain_ms = None
        self.phy_enabled = False
        self.unsubscribed = 0

    async def set_drain_period_ms(self, period_ms: int) -> None:
        self.drain_ms = period_ms

    async def set_physical_streams_enabled(self, enabled: bool) -> None:
        self.phy_enabled = enabled

    async def subscribe_gyroscope(self, cb) -> None:
        self.gyro_cb = cb

    async def subscribe_quaternion(self, cb) -> None:
        self.quat_cb = cb

    async def subscribe_linear_acceleration(self, cb) -> None:
        self.accel_cb = cb

    async def subscribe_gesture(self, cb) -> None:
        self.gesture_cb = cb

    async def subscribe_activity(self, cb) -> None:
        self.activity_cb = cb

    async def unsubscribe_all(self) -> None:
        self.unsubscribed += 1
        self.gyro_cb = self.quat_cb = self.accel_cb = None
        self.gesture_cb = self.activity_cb = None


class FakeTouch:
    def __init__(self) -> None:
        self.state_cb = None
        self.gesture_cb = None
        self.sampling = False
        self.state = TouchState(0, False, 0, 0)
        self.reads = 0

    async def subscribe_state(self, cb) -> None:
        self.state_cb = cb

    async def subscribe_gesture(self, cb) -> None:
        self.gesture_cb = cb

    async def sampling_enabled(self) -> bool:
        return self.sampling

    async def set_sampling_enabled(self, enabled: bool) -> None:
        self.sampling = enabled

    async def read_state(self) -> TouchState:
        self.reads += 1
        return self.state

    async def unsubscribe_all(self) -> None:
        self.state_cb = self.gesture_cb = None


class FakeBattery:
    async def read(self) -> BatteryLevel:
        return BatteryLevel(77)

    async def subscribe(self, cb) -> None:
        self.cb = cb

    async def unsubscribe(self) -> None:
        pass


class FakeLed:
    def __init__(self) -> None:
        self.colors: list[str] = []

    async def set(self, color, *, response: bool = True) -> None:
        self.colors.append(color)


class FakeTime:
    async def set(self, value, adjust_reason: int = 0) -> None:
        self.value = value


class FakeDeviceInfo:
    async def read(self) -> DeviceInfo:
        caps = DeviceCapabilities(1, int(DaughterBoard.TOUCH), int(DeviceFeature.IMU | DeviceFeature.TOUCH))
        return DeviceInfo("0.1.0", caps)


class FakeClient:
    instances: list["FakeClient"] = []

    def __init__(self, address_or_name=None, *, timeout: float = 10.0) -> None:
        self.address = "AA:BB:CC:DD:EE:FF"
        self.connected = False
        self.imu = FakeImu()
        self.touch = FakeTouch()
        self.battery = FakeBattery()
        self.led = FakeLed()
        self.time = FakeTime()
        self.device_info = FakeDeviceInfo()
        FakeClient.instances.append(self)

    async def connect(self) -> "FakeClient":
        self.connected = True
        return self

    async def disconnect(self) -> None:
        self.connected = False

    @property
    def is_connected(self) -> bool:
        return self.connected


@pytest.fixture
def fake_client(monkeypatch):
    FakeClient.instances.clear()
    monkeypatch.setattr(engine_module, "SenswearClient", FakeClient)
    return FakeClient


async def wait_for(predicate, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


def gyro(ts_ms: int, z_dps: float) -> GyroscopeSample:
    return GyroscopeSample(ts_ms * 1000, 0, 0, round(z_dps * LSB))


def passthrough(config: AppConfig) -> None:
    config.motion.smoothing_min_cutoff_hz = 1e6
    config.motion.smoothing_beta = 0.0
    config.motion.acceleration = 0.0
    config.motion.dead_zone_dps = 0.0
    config.device.reconnect_delay_s = 0.05


@pytest.mark.asyncio
async def test_engine_moves_clicks_and_tears_down(fake_client):
    config = AppConfig()
    passthrough(config)
    backend = DryRunBackend(lambda m: None)
    events = []
    engine = MouseEngine(config, backend, events.append)
    task = asyncio.create_task(engine.run())
    await wait_for(lambda: engine.status.connected and FakeClient.instances[0].imu.gyro_cb)
    client = FakeClient.instances[0]
    assert client.imu.drain_ms == config.device.drain_period_ms
    assert client.imu.phy_enabled is True
    assert client.touch.sampling is True
    assert engine.status.touch_available is True
    assert engine.status.firmware == "0.1.0"
    assert engine.status.battery == 77

    # Rotation about -z moves the pointer right (default axis map).
    client.imu.gyro_cb(gyro(0, -100))
    for i in range(1, 11):
        client.imu.gyro_cb(gyro(10 * i, -100))
    # 11 samples of 100 deg/s over 10 ms at 28 px/deg (first one uses the nominal interval).
    assert 300 <= backend.x <= 310
    moved = backend.x

    # A tap: touch down, up, then the firmware's delayed single click.
    client.touch.state_cb(TouchState(1_000_000, True, 400, 0))
    client.imu.gyro_cb(gyro(1_010, -100))  # frozen while touching
    assert backend.x == moved
    client.touch.state_cb(TouchState(1_060_000, False, 0, 0))
    client.touch.state_cb(TouchState(1_310_000, False, 0, 0))
    client.touch.gesture_cb(TouchGestureSample(1_310_000, int(TouchGesture.SINGLE_CLICK), 0x10))
    assert ("click", "left", 1) in backend.events

    # Click and hold starts a drag; pointer keeps moving while dragging.
    client.touch.state_cb(TouchState(2_000_000, True, 400, 0))
    client.touch.gesture_cb(TouchGestureSample(2_500_000, int(TouchGesture.CLICK_AND_HOLD), 0x11))
    assert ("press", "left") in backend.events
    client.imu.gyro_cb(gyro(2_510, -100))
    client.imu.gyro_cb(gyro(2_520, -100))
    assert backend.x > moved
    client.touch.state_cb(TouchState(2_800_000, False, 0, 0))
    assert ("release", "left") in backend.events
    await wait_for(lambda: engine_module.LED_DRAG in client.led.colors)

    engine.request_stop()
    await asyncio.wait_for(task, 5.0)
    assert client.connected is False
    assert client.imu.phy_enabled is False
    assert client.touch.sampling is False  # enabled by us, restored on exit
    assert client.led.colors[-1] == engine_module.LED_OFF
    assert any(e.kind == "status" for e in events)


@pytest.mark.asyncio
async def test_engine_polls_touch_state_when_release_notification_is_lost(fake_client):
    config = AppConfig()
    passthrough(config)
    config.gestures.touch_stale_ms = 50
    backend = DryRunBackend(lambda m: None)
    engine = MouseEngine(config, backend)
    task = asyncio.create_task(engine.run())
    await wait_for(lambda: engine.status.connected and FakeClient.instances[0].touch.gesture_cb)
    client = FakeClient.instances[0]
    client.touch.state_cb(TouchState(1_000_000, True, 400, 0))
    client.touch.gesture_cb(TouchGestureSample(1_500_000, int(TouchGesture.CLICK_AND_HOLD), 0x11))
    assert "left" in backend.pressed
    # The release notification never arrives; the cached state says released.
    client.touch.state = TouchState(1_800_000, False, 0, 0)
    await wait_for(lambda: "left" not in backend.pressed, timeout=3.0)
    assert client.touch.reads >= 1
    engine.request_stop()
    await asyncio.wait_for(task, 5.0)


@pytest.mark.asyncio
async def test_pause_blocks_motion_and_releases_buttons(fake_client):
    config = AppConfig()
    passthrough(config)
    backend = DryRunBackend(lambda m: None)
    engine = MouseEngine(config, backend)
    task = asyncio.create_task(engine.run())
    await wait_for(lambda: engine.status.connected and FakeClient.instances[0].imu.gyro_cb)
    client = FakeClient.instances[0]
    client.touch.state_cb(TouchState(1_000_000, True, 400, 0))
    client.touch.gesture_cb(TouchGestureSample(1_500_000, int(TouchGesture.CLICK_AND_HOLD), 0x11))
    assert "left" in backend.pressed
    engine.set_paused(True)
    assert "left" not in backend.pressed
    client.imu.gyro_cb(gyro(0, -100))
    client.imu.gyro_cb(gyro(10, -100))
    assert backend.x == 0
    client.touch.gesture_cb(TouchGestureSample(2_000_000, int(TouchGesture.RIGHT_SWIPE), 0x41))
    assert not any(e[0] == "scroll" for e in backend.events)
    engine.set_paused(False)
    client.touch.gesture_cb(TouchGestureSample(3_000_000, int(TouchGesture.RIGHT_SWIPE), 0x41))
    assert ("scroll", 1) in backend.events
    engine.request_stop()
    await asyncio.wait_for(task, 5.0)


@pytest.mark.asyncio
async def test_engine_reconnects_after_failure(fake_client, monkeypatch):
    attempts = []

    class FlakyClient(FakeClient):
        async def connect(self):
            attempts.append(self)
            if len(attempts) == 1:
                raise OSError("adapter busy")
            return await super().connect()

    monkeypatch.setattr(engine_module, "SenswearClient", FlakyClient)
    config = AppConfig()
    passthrough(config)
    logs = []
    engine = MouseEngine(config, DryRunBackend(lambda m: None), lambda e: logs.append(e) if e.kind == "log" else None)
    task = asyncio.create_task(engine.run())
    await wait_for(lambda: engine.status.connected, timeout=3.0)
    assert len(attempts) == 2
    assert any("Connection failed" in str(e.payload) and e.level == logging.ERROR for e in logs)
    engine.request_stop()
    await asyncio.wait_for(task, 5.0)


@pytest.mark.asyncio
async def test_bias_calibration_and_source_switch(fake_client):
    config = AppConfig()
    passthrough(config)
    backend = DryRunBackend(lambda m: None)
    events = []
    engine = MouseEngine(config, backend, events.append)
    task = asyncio.create_task(engine.run())
    await wait_for(lambda: engine.status.connected and FakeClient.instances[0].imu.gyro_cb)
    client = FakeClient.instances[0]
    engine.start_bias_calibration(0.0)
    client.imu.gyro_cb(gyro(0, 4))
    client.imu.gyro_cb(gyro(10, 4))
    assert config.motion.bias_dps == pytest.approx((0, 0, 4), abs=0.05)  # 4 deg/s rounds to 66 LSB
    assert backend.x == 0  # no motion while calibrating
    assert any(e.kind == "bias" for e in events)

    engine.update_motion(source="quaternion")
    await wait_for(lambda: client.imu.quat_cb is not None)
    assert client.imu.gyro_cb is None
    engine.update_motion(sensitivity=-1.0)  # rejected, previous value kept
    assert config.motion.sensitivity == 1.0
    engine.request_stop()
    await asyncio.wait_for(task, 5.0)


class RecordingService:
    name = "recording service"

    def __init__(self) -> None:
        self.started_with = None
        self.stopped = False

    async def start(self, engine) -> None:
        self.started_with = engine

    async def stop(self) -> None:
        self.stopped = True


@pytest.mark.asyncio
async def test_imu_gestures_are_forwarded_and_hold_freezes_the_pointer(fake_client):
    config = AppConfig()
    passthrough(config)
    backend = DryRunBackend(lambda m: None)
    engine = MouseEngine(config, backend)
    service = RecordingService()
    engine.add_service(service)
    received = []
    engine.add_imu_listener(received.append)
    task = asyncio.create_task(engine.run())
    await wait_for(lambda: engine.status.connected and FakeClient.instances[0].imu.gesture_cb)
    assert service.started_with is engine
    client = FakeClient.instances[0]

    client.imu.gesture_cb(GestureSample(5_000_000, 156, 4))  # flick in
    client.imu.gesture_cb(GestureSample(5_100_000, 156, 0))  # "no gesture" frame: ignored
    client.imu.gesture_cb(GestureSample(5_200_000, 142, 1))  # any motion
    client.imu.activity_cb(ActivitySample(5_300_000, 154, 1, 1))  # walking started
    assert [e["name"] for e in received] == ["flick_in", "any_motion", "walking"]
    assert received[0]["kind"] == "gesture" and received[0]["label"] == "Flick in"
    assert "host_time" in received[0]
    assert engine.status.last_gesture == "wrist flick in"

    # A game holds the pointer: rotation no longer moves it, gestures still arrive.
    engine.set_pointer_hold("game", True)
    client.imu.gyro_cb(gyro(0, -100))
    client.imu.gyro_cb(gyro(10, -100))
    assert backend.x == 0
    client.imu.gesture_cb(GestureSample(6_000_000, 156, 3))
    assert received[-1]["name"] == "shake"
    engine._publish_status()
    assert engine.status.pointer_held and engine.status.motion_reason == "held by game"
    engine.set_pointer_hold("game", False)
    client.imu.gyro_cb(gyro(20, -100))
    client.imu.gyro_cb(gyro(30, -100))
    assert backend.x > 0

    # Switching the motion source keeps the gesture subscription.
    engine.update_motion(source="quaternion")
    await wait_for(lambda: client.imu.quat_cb is not None)
    assert client.imu.gesture_cb is not None and client.imu.activity_cb is not None

    engine.set_pointer_hold("game", True)
    engine.request_stop()
    await asyncio.wait_for(task, 5.0)
    assert service.stopped
    assert not engine._pointer_holds  # holds never outlive the engine
