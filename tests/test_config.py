"""Configuration persistence and validation tests."""

from __future__ import annotations

import json

import pytest

from senswear_mouse.config import AppConfig, AxisMap, default_config_path


def test_round_trip_through_json(tmp_path):
    config = AppConfig()
    config.motion.sensitivity = 1.7
    config.motion.bias_dps = (0.1, -0.2, 0.3)
    config.motion.axis_map = AxisMap("x", 1, "z", -1)
    config.gestures.scroll_invert = True
    config.device.device = "Sens Wear (OOB)"
    path = config.save(tmp_path / "config.json")
    loaded = AppConfig.load(path)
    assert loaded == config
    loaded.validate()


def test_load_missing_file_returns_defaults(tmp_path):
    assert AppConfig.load(tmp_path / "missing.json") == AppConfig()


def test_unknown_keys_are_ignored_and_types_checked(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"motion": {"sensitivity": 2, "bogus": 1}, "extra": True}))
    config = AppConfig.load(path)
    assert config.motion.sensitivity == 2.0
    path.write_text(json.dumps({"motion": {"sensitivity": "fast"}}))
    with pytest.raises(ValueError):
        AppConfig.load(path)
    path.write_text(json.dumps({"motion": {"invert_x": 1}}))
    with pytest.raises(ValueError):
        AppConfig.load(path)
    path.write_text("[]")
    with pytest.raises(ValueError):
        AppConfig.load(path)


def test_validation_errors():
    config = AppConfig()
    config.backend = "telepathy"
    with pytest.raises(ValueError):
        config.validate()
    config = AppConfig()
    config.device.drain_period_ms = 0
    with pytest.raises(ValueError):
        config.validate()
    config = AppConfig()
    config.gestures.scroll_ticks = 0
    with pytest.raises(ValueError):
        config.validate()
    config = AppConfig()
    config.motion.axis_map.x_sign = 2
    with pytest.raises(ValueError):
        config.validate()
    config = AppConfig()
    config.bridge_port = 0
    with pytest.raises(ValueError):
        config.validate()


def test_default_path_is_per_user():
    path = default_config_path()
    assert path.name == "config.json"
    assert "senswear" in str(path).lower()
