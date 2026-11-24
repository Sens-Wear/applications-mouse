"""Command-line entry point: ``senswear-mouse`` / ``python -m senswear_mouse``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Sequence

from senswear import SenswearClient

from . import __version__
from .backends import create_backend
from .backends.base import MouseBackend
from .config import BACKENDS, MOTION_SOURCES, AppConfig, default_config_path
from .engine import EngineEvent, MouseEngine
from .hotkey import GlobalHotkey

if TYPE_CHECKING:  # pragma: no cover
    from .bridge import GestureBridge

log = logging.getLogger("senswear_mouse")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="senswear-mouse",
        description=(
            "Use a SensWear wearable as a mouse: the IMU moves the cursor and the touch "
            "strip clicks, double clicks, scrolls, drags and right clicks."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", metavar="PATH", help="settings file (default: per-user config.json)")
    parser.add_argument("--device", metavar="ID", help="BLE address, platform identifier or exact advertised name")
    parser.add_argument("--scan-timeout", type=float, metavar="S", help="BLE scan/connect timeout in seconds")
    parser.add_argument("--no-gui", action="store_true", help="run headless in the terminal (Ctrl+C to quit)")
    parser.add_argument("--backend", choices=BACKENDS, help="pointer backend (default: auto)")
    parser.add_argument("--dry-run", action="store_true", help="log pointer actions instead of performing them")
    parser.add_argument("--relative", action="store_true", help="use relative pointer moves (OS acceleration applies)")
    parser.add_argument("--source", choices=MOTION_SOURCES, help="IMU stream used for motion (default: gyro)")
    parser.add_argument("--sensitivity", type=float, metavar="X", help="pointer speed multiplier")
    parser.add_argument("--dead-zone", type=float, metavar="DPS", help="ignore rotation slower than this (deg/s)")
    parser.add_argument("--drain-period", type=int, metavar="MS", help="BHI360 FIFO drain period in ms")
    parser.add_argument("--invert-x", action="store_true", help="flip horizontal pointer direction")
    parser.add_argument("--invert-y", action="store_true", help="flip vertical pointer direction")
    parser.add_argument("--invert-scroll", action="store_true", help="right swipe scrolls down instead of up")
    parser.add_argument("--no-freeze", action="store_true", help="keep moving the pointer while the strip is touched")
    parser.add_argument("--no-led", action="store_true", help="do not show the state on the device LED")
    parser.add_argument("--no-time-sync", action="store_true", help="do not set the device clock on connect")
    parser.add_argument("--no-hotkey", action="store_true", help="do not register the Ctrl+Alt+M pause hotkey")
    parser.add_argument("--paused", action="store_true", help="start paused")
    parser.add_argument("--calibrate", action="store_true", help="measure the rest bias right after connecting (hold still)")
    parser.add_argument("--save", action="store_true", help="save the effective settings to the config file and continue")
    parser.add_argument("--list-devices", action="store_true", help="scan for SensWear devices and exit")
    parser.add_argument("--self-test", action="store_true", help="move the pointer in a small square to verify the backend, then exit")
    parser.add_argument(
        "--game",
        nargs="?",
        const="ringbay",
        choices=("ringbay", "glide", "wizard"),
        metavar="NAME",
        help=(
            "also open a demo game in the browser: ringbay (touch gestures, the default), "
            "glide (pointer movement only) or wizard (wrist gestures from the IMU)"
        ),
    )
    parser.add_argument("--no-bridge", action="store_true", help="do not start the local gesture bridge that Ring Wizard needs")
    parser.add_argument("--bridge-port", type=int, metavar="PORT", help="port of the local gesture bridge (default: 8787)")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="more logging (-vv for debug)")
    return parser


def apply_overrides(config: AppConfig, args: argparse.Namespace) -> None:
    if args.device:
        config.device.device = args.device
    if args.scan_timeout is not None:
        config.device.scan_timeout_s = args.scan_timeout
    if args.drain_period is not None:
        config.device.drain_period_ms = args.drain_period
    if args.no_led:
        config.device.led_feedback = False
    if args.no_time_sync:
        config.device.time_sync = False
    if args.backend:
        config.backend = args.backend
    if args.dry_run:
        config.backend = "dry-run"
    if args.relative:
        config.relative_moves = True
    if args.source:
        config.motion.source = args.source
    if args.sensitivity is not None:
        config.motion.sensitivity = args.sensitivity
    if args.dead_zone is not None:
        config.motion.dead_zone_dps = args.dead_zone
    if args.invert_x:
        config.motion.invert_x = True
    if args.invert_y:
        config.motion.invert_y = True
    if args.invert_scroll:
        config.gestures.scroll_invert = True
    if args.no_freeze:
        config.gestures.freeze_while_touched = False
    if args.no_hotkey:
        config.hotkey = False
    if args.paused:
        config.start_paused = True
    if args.no_bridge:
        config.bridge = False
    if args.bridge_port is not None:
        config.bridge_port = args.bridge_port


async def list_devices(timeout: float) -> int:
    print(f"Scanning for {timeout:.0f} s ...")
    devices = await SenswearClient.discover(timeout=timeout)
    if not devices:
        print("No SensWear device found. Make sure it is powered and advertising.")
        return 1
    for item in devices:
        rssi = f"{item.rssi} dBm" if item.rssi is not None else "rssi n/a"
        print(f"  {item.name or '<no name>'}  {item.address}  ({rssi})")
    return 0


def self_test(backend: MouseBackend) -> int:
    """Draw a small square with the pointer; no buttons are pressed."""

    print(f"Backend {backend.name}: moving the pointer in a 120 px square ...")
    steps = [(2, 0)] * 60 + [(0, 2)] * 60 + [(-2, 0)] * 60 + [(0, -2)] * 60
    for dx, dy in steps:
        backend.move(dx, dy)
        time.sleep(0.008)
    backend.close()
    print("Done. If the pointer moved, the backend works.")
    return 0


class ConsoleListener:
    """Prints engine logs for headless mode (status events are ignored)."""

    def __call__(self, event: EngineEvent) -> None:
        return


def run_headless(
    config: AppConfig,
    backend: MouseBackend,
    args: argparse.Namespace,
    bridge: Optional["GestureBridge"] = None,
) -> int:
    engine = MouseEngine(config, backend, ConsoleListener())
    if bridge is not None:
        engine.add_service(bridge)
    engine.calibrate_bias_on_connect = bool(args.calibrate)
    hotkey = start_hotkey(config, engine)
    print("SensWear Mouse running headless. Press Ctrl+C to quit.")
    try:
        asyncio.run(engine.run())
    except KeyboardInterrupt:
        print("Stopping ...")
    finally:
        if hotkey is not None:
            hotkey.stop()
        backend.close()
    return 0


def launch_game(name: str, bridge: Optional["GestureBridge"]) -> None:
    """Open a demo game; bridge games open once the bridge is listening."""

    from .game_launcher import BRIDGE_GAMES, GAME_TITLES, game_path, game_url, open_game

    title = GAME_TITLES[name]
    if name not in BRIDGE_GAMES:
        if open_game(name):
            print(f"Opened {title}: {game_path(name)}")
        else:
            print(f"Could not open {title}; open {game_path(name)} in a browser manually.", file=sys.stderr)
        return
    if bridge is None:
        print(f"{title} needs the gesture bridge; start without --no-bridge.", file=sys.stderr)
        return

    def open_when_ready(base_url: str) -> None:
        # Runs in the engine loop; starting a browser can block, so use a thread.
        def worker() -> None:
            if open_game(name, base_url=base_url):
                print(f"Opened {title}: {game_url(name, base_url)}")
            else:
                print(f"Could not open {title}; browse to {game_url(name, base_url)}", file=sys.stderr)

        threading.Thread(target=worker, name="open-game", daemon=True).start()

    bridge.on_ready.append(open_when_ready)


def start_hotkey(config: AppConfig, engine: MouseEngine) -> Optional[GlobalHotkey]:
    if not config.hotkey or sys.platform != "win32":
        return None
    hotkey = GlobalHotkey(engine.toggle_paused)
    if hotkey.start():
        log.info("Global hotkey %s toggles pause", hotkey.description)
        return hotkey
    return None


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    level = logging.WARNING if args.verbose == 0 else (logging.INFO if args.verbose == 1 else logging.DEBUG)
    if args.no_gui and args.verbose == 0:
        level = logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if level > logging.DEBUG:
        logging.getLogger("bleak").setLevel(logging.WARNING)

    config_path = Path(args.config) if args.config else default_config_path()
    try:
        config = AppConfig.load(config_path)
    except (OSError, ValueError) as exc:
        print(f"Ignoring unreadable settings file {config_path}: {exc}", file=sys.stderr)
        config = AppConfig()
    apply_overrides(config, args)
    try:
        config.validate()
    except ValueError as exc:
        parser.error(str(exc))

    if args.list_devices:
        return asyncio.run(list_devices(config.device.scan_timeout_s))

    if args.save:
        path = config.save(config_path)
        print(f"Settings saved to {path}")

    if sys.platform == "win32" and not args.no_gui:
        # Physical-pixel coordinates for both the pointer backend and Tk; must
        # happen before any window exists.
        from .backends.windows import set_process_dpi_aware

        set_process_dpi_aware()
    try:
        backend = create_backend(
            config.backend,
            relative_moves=config.relative_moves,
            dry_run_sink=lambda message: log.info("dry-run: %s", message),
        )
    except (RuntimeError, ValueError) as exc:
        print(f"Cannot start pointer backend: {exc}", file=sys.stderr)
        return 2

    if args.self_test:
        return self_test(backend)
    bridge = None
    if config.bridge:
        from .bridge import GestureBridge

        bridge = GestureBridge(port=config.bridge_port)
    if args.game:
        launch_game(args.game, bridge)
    if args.no_gui:
        return run_headless(config, backend, args, bridge)

    from .gui import run_gui

    engine = MouseEngine(config, backend)
    if bridge is not None:
        engine.add_service(bridge)
    engine.calibrate_bias_on_connect = bool(args.calibrate)
    hotkey = start_hotkey(config, engine)
    try:
        return run_gui(config, engine, config_path, bridge)
    finally:
        if hotkey is not None:
            hotkey.stop()
        backend.close()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
