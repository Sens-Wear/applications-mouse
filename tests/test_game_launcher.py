"""Demo game launcher and the --game command-line option (no browser is opened)."""

from __future__ import annotations

import pytest

from senswear_mouse import game_launcher
from senswear_mouse.app import build_parser


def test_both_games_and_their_scripts_exist():
    scripts = {"ringbay": "game.js", "glide": "glide.js", "wizard": "wizard.js"}
    for name, page in game_launcher.GAMES.items():
        assert page.is_file(), name
        assert scripts[name] in page.read_text(encoding="utf-8")
        assert (page.parent / scripts[name]).is_file()
        assert game_launcher.game_available(name)


def test_open_game_opens_the_file_uri(monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(game_launcher.webbrowser, "open", lambda url: opened.append(url) or True)
    assert game_launcher.open_game("glide") is True
    assert game_launcher.open_game() is True
    assert opened == [game_launcher.GAMES["glide"].as_uri(), game_launcher.GAMES["ringbay"].as_uri()]


def test_bridge_games_need_the_bridge_url(monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(game_launcher.webbrowser, "open", lambda url: opened.append(url) or True)
    assert game_launcher.open_game("wizard") is False
    assert game_launcher.open_game("wizard", base_url="http://127.0.0.1:8787/") is True
    assert opened == ["http://127.0.0.1:8787/wizard.html"]
    assert game_launcher.game_url("glide") == game_launcher.GAMES["glide"].as_uri()


def test_unknown_game_is_rejected():
    with pytest.raises(ValueError):
        game_launcher.open_game("pong")


def test_cli_game_option():
    parser = build_parser()
    assert parser.parse_args([]).game is None
    assert parser.parse_args(["--game"]).game == "ringbay"
    assert parser.parse_args(["--game", "glide"]).game == "glide"
    assert parser.parse_args(["--game", "ringbay"]).game == "ringbay"
    assert parser.parse_args(["--game", "wizard"]).game == "wizard"
    args = parser.parse_args(["--no-bridge", "--bridge-port", "9000"])
    assert args.no_bridge is True and args.bridge_port == 9000
    with pytest.raises(SystemExit):
        parser.parse_args(["--game", "pong"])


def test_launch_game_waits_for_the_bridge(monkeypatch, capsys):
    import time

    from senswear_mouse import app

    opened: list[str] = []
    monkeypatch.setattr(game_launcher.webbrowser, "open", lambda url: opened.append(url) or True)

    class FakeBridge:
        def __init__(self) -> None:
            self.on_ready = []

    bridge = FakeBridge()
    app.launch_game("wizard", bridge)
    assert opened == [] and len(bridge.on_ready) == 1  # nothing opens before the bridge listens
    bridge.on_ready[0]("http://127.0.0.1:9999")
    for _ in range(200):
        if opened:
            break
        time.sleep(0.01)
    assert opened == ["http://127.0.0.1:9999/wizard.html"]

    app.launch_game("wizard", None)
    assert "needs the gesture bridge" in capsys.readouterr().err
    assert len(opened) == 1
