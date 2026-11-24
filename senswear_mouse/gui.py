"""Tkinter control panel for the SensWear mouse engine.

The engine runs its asyncio loop on a background thread. Engine events are
queued and drained by the Tk event loop; user interactions call the engine's
thread-safe control methods.
"""

from __future__ import annotations

import asyncio
import logging
import os
import queue
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Optional


def _ensure_tcl_environment() -> None:
    """Point Tcl/Tk at the base interpreter's library when a venv hides it.

    Windows virtual environments created from some python.org builds cannot
    locate ``init.tcl`` relative to the venv launcher. Setting the standard
    environment variables before Tk starts fixes that without side effects.
    """

    if sys.platform != "win32":
        return
    base = Path(sys.base_prefix) / "tcl"
    for variable, pattern, marker in (
        ("TCL_LIBRARY", "tcl8*", "init.tcl"),
        ("TK_LIBRARY", "tk8*", "tk.tcl"),
    ):
        if os.environ.get(variable):
            continue
        for candidate in sorted(base.glob(pattern)):
            if (candidate / marker).exists():
                os.environ[variable] = str(candidate)
                break


_ensure_tcl_environment()

import tkinter as tk  # noqa: E402
from tkinter import messagebox, scrolledtext, ttk  # noqa: E402

from .calibration import WIZARD_INSTRUCTIONS, PhaseResult, WizardPhase
from .config import AXES, AppConfig, AxisMap
from .engine import EngineEvent, MouseEngine, StatusSnapshot

if TYPE_CHECKING:  # pragma: no cover
    from .bridge import GestureBridge

log = logging.getLogger(__name__)

MAX_LOG_LINES = 400


class EngineThread(threading.Thread):
    def __init__(self, engine: MouseEngine) -> None:
        super().__init__(name="senswear-mouse-engine", daemon=True)
        self.engine = engine
        self.error: Optional[BaseException] = None

    def run(self) -> None:
        try:
            asyncio.run(self.engine.run())
        except BaseException as exc:  # pragma: no cover - surfaced to the GUI
            self.error = exc
            log.exception("engine thread crashed")


class WizardDialog(tk.Toplevel):
    """Guides the user through bias + horizontal + vertical measurements."""

    STEPS = (
        ("Hold still", "Rest your arm and keep the device completely still.", 1.5),
        ("Horizontal", WIZARD_INSTRUCTIONS[WizardPhase.HORIZONTAL], 3.0),
        ("Vertical", WIZARD_INSTRUCTIONS[WizardPhase.VERTICAL], 3.0),
    )

    def __init__(self, parent: "MouseGui") -> None:
        super().__init__(parent.root)
        self.parent = parent
        self.title("Axis wizard")
        self.resizable(False, False)
        self.step = 0
        self.running = False
        self.results: list[str] = []
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        self.title_var = tk.StringVar()
        self.text_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.title_var, font=("TkDefaultFont", 11, "bold")).pack(anchor="w")
        ttk.Label(frame, textvariable=self.text_var, wraplength=360, justify="left").pack(anchor="w", pady=(4, 8))
        self.progress = ttk.Progressbar(frame, length=360, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(0, 8))
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        self.start_button = ttk.Button(buttons, text="Start", command=self.start_step)
        self.start_button.pack(side="left")
        ttk.Button(buttons, text="Cancel", command=self.cancel).pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.show_step()

    def show_step(self) -> None:
        if self.step < len(self.STEPS):
            title, text, _ = self.STEPS[self.step]
            self.title_var.set(f"Step {self.step + 1} of {len(self.STEPS)}: {title}")
            self.text_var.set(f"{text}\nPress Start, then move during the countdown.")
            self.start_button.configure(text="Start", state="normal")
        else:
            self.title_var.set("Measurement complete")
            self.text_var.set("\n".join(self.results) or "No results.")
            self.start_button.configure(text="Apply", state="normal")
        self.progress["value"] = 0

    def start_step(self) -> None:
        engine = self.parent.engine
        if self.step >= len(self.STEPS):
            engine.finish_wizard()
            self.destroy()
            return
        self.running = True
        self.start_button.configure(state="disabled")
        duration = self.STEPS[self.step][2]
        if self.step == 0:
            engine.start_bias_calibration(duration)
        elif self.step == 1:
            engine.start_wizard_phase(WizardPhase.HORIZONTAL, duration)
        else:
            engine.start_wizard_phase(WizardPhase.VERTICAL, duration)

    def on_status(self, status: StatusSnapshot) -> None:
        if self.running and self.winfo_exists():
            self.progress["value"] = status.calibration_progress * 100

    def on_bias_done(self) -> None:
        if self.running and self.step == 0:
            self.results.append("Rest bias measured.")
            self.advance()

    def on_phase_done(self, result: PhaseResult) -> None:
        if not self.running:
            return
        sign = "+" if result.sign > 0 else "-"
        screen = "X" if result.phase is WizardPhase.HORIZONTAL else "Y"
        self.results.append(
            f"Screen {screen} <- {sign}{result.axis} (confidence {result.confidence:.0%})"
        )
        self.advance()

    def advance(self) -> None:
        self.running = False
        self.step += 1
        self.show_step()

    def cancel(self) -> None:
        self.parent.engine.cancel_calibration()
        self.destroy()


class MouseGui:
    def __init__(
        self,
        config: AppConfig,
        engine: MouseEngine,
        config_path: Path,
        bridge: Optional["GestureBridge"] = None,
    ) -> None:
        self.config = config
        self.engine = engine
        self.config_path = config_path
        self.bridge = bridge
        self.events: "queue.Queue[EngineEvent]" = queue.Queue()
        self.thread: Optional[EngineThread] = None
        self.wizard: Optional[WizardDialog] = None
        self.status = StatusSnapshot()
        self._updating = False
        self._glide_hint_shown = False

        self.root = tk.Tk()
        self.root.title("SensWear Mouse")
        self.root.minsize(560, 520)
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    # -------------------------------------------------------------- build --
    def _build(self) -> None:
        root = self.root
        pad = {"padx": 6, "pady": 3}

        status = ttk.LabelFrame(root, text="Status", padding=6)
        status.pack(fill="x", padx=8, pady=(8, 4))
        self.conn_var = tk.StringVar(value="Starting ...")
        self.battery_var = tk.StringVar(value="Battery: --")
        self.imu_var = tk.StringVar(value="IMU: --")
        self.touch_var = tk.StringVar(value="Touch: --")
        self.motion_var = tk.StringVar(value="Pointer: --")
        self.gesture_var = tk.StringVar(value="Last gesture: --")
        self.action_var = tk.StringVar(value="Last action: --")
        self.rates_var = tk.StringVar(value="Rates: --")
        self.conn_label = ttk.Label(status, textvariable=self.conn_var, font=("TkDefaultFont", 10, "bold"))
        self.conn_label.grid(row=0, column=0, columnspan=2, sticky="w", **pad)
        ttk.Label(status, textvariable=self.battery_var).grid(row=1, column=0, sticky="w", **pad)
        ttk.Label(status, textvariable=self.imu_var).grid(row=1, column=1, sticky="w", **pad)
        ttk.Label(status, textvariable=self.touch_var).grid(row=2, column=0, sticky="w", **pad)
        ttk.Label(status, textvariable=self.motion_var).grid(row=2, column=1, sticky="w", **pad)
        ttk.Label(status, textvariable=self.gesture_var).grid(row=3, column=0, sticky="w", **pad)
        ttk.Label(status, textvariable=self.action_var).grid(row=3, column=1, sticky="w", **pad)
        ttk.Label(status, textvariable=self.rates_var).grid(row=4, column=0, columnspan=2, sticky="w", **pad)
        status.columnconfigure(0, weight=1)
        status.columnconfigure(1, weight=1)

        controls = ttk.Frame(root, padding=(8, 2))
        controls.pack(fill="x")
        self.pause_button = ttk.Button(controls, text="Pause", command=self.engine.toggle_paused)
        self.pause_button.pack(side="left", padx=(0, 6))
        ttk.Button(controls, text="Calibrate bias", command=lambda: self.engine.start_bias_calibration(1.5)).pack(side="left", padx=(0, 6))
        ttk.Button(controls, text="Axis wizard", command=self.open_wizard).pack(side="left", padx=(0, 6))
        ttk.Button(controls, text="Save settings", command=self.save_settings).pack(side="left", padx=(0, 6))
        ttk.Button(controls, text="Quit", command=self.close).pack(side="right")

        games = ttk.Frame(root, padding=(8, 2))
        games.pack(fill="x")
        ttk.Label(games, text="Demo games:").pack(side="left", padx=(0, 6))
        ttk.Button(games, text="Ring Bay (touch)", command=lambda: self.open_game("ringbay")).pack(side="left", padx=(0, 6))
        ttk.Button(games, text="Glide (move only)", command=lambda: self.open_game("glide")).pack(side="left", padx=(0, 6))
        ttk.Button(games, text="Ring Wizard (wrist gestures)", command=lambda: self.open_game("wizard")).pack(side="left", padx=(0, 6))

        settings = ttk.LabelFrame(root, text="Pointer settings", padding=6)
        settings.pack(fill="x", padx=8, pady=4)
        motion = self.config.motion
        self.sensitivity = self._scale(settings, 0, "Sensitivity", 0.2, 4.0, motion.sensitivity, "sensitivity")
        self.dead_zone = self._scale(settings, 1, "Dead zone (deg/s)", 0.0, 12.0, motion.dead_zone_dps, "dead_zone_dps")
        self.acceleration = self._scale(settings, 2, "Acceleration", 0.0, 2.5, motion.acceleration, "acceleration")

        checks = ttk.Frame(settings)
        checks.grid(row=3, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.invert_x = self._check(checks, "Invert X", motion.invert_x, lambda v: self.engine.update_motion(invert_x=v))
        self.invert_y = self._check(checks, "Invert Y", motion.invert_y, lambda v: self.engine.update_motion(invert_y=v))
        self.invert_scroll = self._check(checks, "Invert scroll", self.config.gestures.scroll_invert, lambda v: self.engine.update_gestures(scroll_invert=v))
        self.freeze = self._check(checks, "Freeze while touching", self.config.gestures.freeze_while_touched, lambda v: self.engine.update_gestures(freeze_while_touched=v))
        self.level = self._check(checks, "Level compensation", motion.level_compensation, lambda v: self.engine.update_motion(level_compensation=v))

        mapping = ttk.Frame(settings)
        mapping.grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(mapping, text="Motion source:").pack(side="left")
        self.source_var = tk.StringVar(value=motion.source)
        source_box = ttk.Combobox(mapping, textvariable=self.source_var, values=("gyro", "quaternion"), width=11, state="readonly")
        source_box.pack(side="left", padx=(4, 12))
        source_box.bind("<<ComboboxSelected>>", lambda _e: self.engine.update_motion(source=self.source_var.get()))
        ttk.Label(mapping, text="Screen X <-").pack(side="left")
        self.x_sign_var = tk.StringVar(value="+" if motion.axis_map.x_sign > 0 else "-")
        self.x_axis_var = tk.StringVar(value=motion.axis_map.x_axis)
        self._axis_boxes(mapping, self.x_sign_var, self.x_axis_var)
        ttk.Label(mapping, text="  Screen Y <-").pack(side="left")
        self.y_sign_var = tk.StringVar(value="+" if motion.axis_map.y_sign > 0 else "-")
        self.y_axis_var = tk.StringVar(value=motion.axis_map.y_axis)
        self._axis_boxes(mapping, self.y_sign_var, self.y_axis_var)
        settings.columnconfigure(1, weight=1)

        hint = ttk.Label(
            root,
            text=(
                "Tap: click   Double tap: double click   Swipe right/left: scroll up/down   "
                "Tap and hold: drag   Double tap and hold: right click"
            ),
            wraplength=540,
            justify="left",
        )
        hint.pack(fill="x", padx=10, pady=(2, 4))

        logframe = ttk.LabelFrame(root, text="Log", padding=4)
        logframe.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.log_text = scrolledtext.ScrolledText(
            logframe, height=12, state="disabled", wrap="word", font="TkDefaultFont"
        )
        self.log_text.pack(fill="both", expand=True)

    def _scale(self, parent: ttk.Frame, row: int, label: str, lo: float, hi: float, value: float, key: str) -> tk.DoubleVar:
        var = tk.DoubleVar(value=value)
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 6))
        value_var = tk.StringVar(value=f"{value:.2f}")

        def changed(_event: object = None) -> None:
            v = round(var.get(), 2)
            value_var.set(f"{v:.2f}")
            self.engine.update_motion(**{key: v})

        scale = ttk.Scale(parent, from_=lo, to=hi, variable=var, orient="horizontal", command=changed)
        scale.grid(row=row, column=1, sticky="ew", padx=4)
        ttk.Label(parent, textvariable=value_var, width=6).grid(row=row, column=2, sticky="w")
        return var

    def _check(self, parent: ttk.Frame, label: str, value: bool, callback) -> tk.BooleanVar:
        var = tk.BooleanVar(value=value)
        ttk.Checkbutton(parent, text=label, variable=var, command=lambda: callback(var.get())).pack(side="left", padx=(0, 10))
        return var

    def _axis_boxes(self, parent: ttk.Frame, sign_var: tk.StringVar, axis_var: tk.StringVar) -> None:
        sign = ttk.Combobox(parent, textvariable=sign_var, values=("+", "-"), width=2, state="readonly")
        sign.pack(side="left", padx=(4, 0))
        axis = ttk.Combobox(parent, textvariable=axis_var, values=AXES, width=2, state="readonly")
        axis.pack(side="left", padx=(2, 0))
        sign.bind("<<ComboboxSelected>>", lambda _e: self._axis_changed())
        axis.bind("<<ComboboxSelected>>", lambda _e: self._axis_changed())

    def _axis_changed(self) -> None:
        if self._updating:
            return
        axis_map = AxisMap(
            x_axis=self.x_axis_var.get(),
            x_sign=1 if self.x_sign_var.get() == "+" else -1,
            y_axis=self.y_axis_var.get(),
            y_sign=1 if self.y_sign_var.get() == "+" else -1,
        )
        try:
            axis_map.validate()
        except ValueError as exc:
            self.append_log(f"Invalid axis map: {exc}", logging.ERROR)
            return
        self.engine.update_motion(axis_map=axis_map)

    # ---------------------------------------------------------- lifecycle --
    def run(self) -> None:
        self.thread = EngineThread(self.engine)
        self.thread.start()
        self.root.after(50, self._poll)
        self.root.mainloop()

    def close(self) -> None:
        self.engine.request_stop()
        if self.thread is not None:
            self.thread.join(6.0)
        self.root.destroy()

    # ------------------------------------------------------------- events --
    def on_engine_event(self, event: EngineEvent) -> None:
        """Listener installed on the engine; runs in the engine thread."""

        self.events.put(event)

    def _poll(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                self._handle(event)
        except queue.Empty:
            pass
        if self.thread is not None and not self.thread.is_alive() and self.thread.error is not None:
            self.conn_var.set(f"Engine stopped: {self.thread.error!r}")
        self.root.after(50, self._poll)

    def _handle(self, event: EngineEvent) -> None:
        if event.kind == "log":
            if event.level >= logging.INFO:
                self.append_log(str(event.payload), event.level)
        elif event.kind == "status":
            self._show_status(event.payload)
        elif event.kind == "bias":
            self._sync_settings()
            if self.wizard is not None and self.wizard.winfo_exists():
                self.wizard.on_bias_done()
        elif event.kind == "wizard-phase":
            if self.wizard is not None and self.wizard.winfo_exists():
                self.wizard.on_phase_done(event.payload)
        elif event.kind == "wizard-done":
            self._sync_settings()

    def _show_status(self, status: StatusSnapshot) -> None:
        self.status = status
        if status.connected and status.touch_available is False and not self._glide_hint_shown:
            self._glide_hint_shown = True
            self.append_log("Without touch gestures, try Ring Bay Glide: it only needs pointer movement.")
        if status.connected:
            name = status.device_name or "SensWear"
            firmware = f" (firmware {status.firmware})" if status.firmware else ""
            self.conn_var.set(f"Connected: {name} {status.address or ''}{firmware}")
        elif status.scanning:
            self.conn_var.set("Scanning for SensWear ...")
        else:
            self.conn_var.set("Disconnected")
        battery = f"{status.battery}%" if status.battery is not None else "--"
        self.battery_var.set(f"Battery: {battery}")
        self.imu_var.set(f"IMU: {status.imu_rate_hz:.0f} samples/s")
        touch = status.touch if status.touch_available is not False else "unavailable"
        self.touch_var.set(f"Touch: {touch}")
        if status.motion_allowed:
            self.motion_var.set("Pointer: moving")
        else:
            self.motion_var.set(f"Pointer: frozen ({status.motion_reason or 'idle'})")
        self.gesture_var.set(f"Last gesture: {status.last_gesture or '--'}")
        self.action_var.set(f"Last action: {status.last_action or '--'}")
        h, v = status.rates_dps
        gravity = ""
        if status.gravity_up is not None:
            gx, gy, gz = status.gravity_up
            gravity = f"   up=({gx:+.2f}, {gy:+.2f}, {gz:+.2f})"
        calibration = f"   {status.calibration} {status.calibration_progress:.0%}" if status.calibration else ""
        self.rates_var.set(f"Rates: h={h:+6.1f} v={v:+6.1f} deg/s{gravity}{calibration}")
        self.pause_button.configure(text="Resume" if status.paused else "Pause")
        if self.wizard is not None and self.wizard.winfo_exists():
            self.wizard.on_status(status)

    def _sync_settings(self) -> None:
        """Refresh widgets after the engine changed the configuration."""

        motion = self.config.motion
        self._updating = True
        try:
            self.x_axis_var.set(motion.axis_map.x_axis)
            self.x_sign_var.set("+" if motion.axis_map.x_sign > 0 else "-")
            self.y_axis_var.set(motion.axis_map.y_axis)
            self.y_sign_var.set("+" if motion.axis_map.y_sign > 0 else "-")
        finally:
            self._updating = False

    def append_log(self, message: str, level: int = logging.INFO) -> None:
        prefix = "" if level < logging.WARNING else ("WARNING: " if level < logging.ERROR else "ERROR: ")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", prefix + message + "\n")
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > MAX_LOG_LINES:
            self.log_text.delete("1.0", f"{lines - MAX_LOG_LINES}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------ actions --
    def open_wizard(self) -> None:
        if self.wizard is not None and self.wizard.winfo_exists():
            self.wizard.lift()
            return
        if not self.status.connected:
            messagebox.showinfo("Axis wizard", "Connect the device first.", parent=self.root)
            return
        self.wizard = WizardDialog(self)

    def open_game(self, name: str = "ringbay") -> None:
        from .game_launcher import BRIDGE_GAMES, GAME_TITLES, game_path, game_url, open_game

        title = GAME_TITLES[name]
        base_url = None
        if name in BRIDGE_GAMES:
            if self.bridge is None or not self.bridge.running:
                self.append_log(
                    f"{title} needs the gesture bridge, which is not running "
                    "(see the log above, or start without --no-bridge)",
                    logging.ERROR,
                )
                return
            base_url = self.bridge.base_url
        if open_game(name, base_url=base_url):
            self.append_log(f"Opened {title} in your browser")
        else:
            where = game_url(name, base_url) if base_url else str(game_path(name))
            self.append_log(f"Could not open {title}; open {where} manually", logging.ERROR)

    def save_settings(self) -> None:
        try:
            path = self.config.save(self.config_path)
        except OSError as exc:
            messagebox.showerror("Save settings", f"Could not save settings:\n{exc}", parent=self.root)
            return
        self.append_log(f"Settings saved to {path}")


def run_gui(
    config: AppConfig,
    engine: MouseEngine,
    config_path: Path,
    bridge: Optional["GestureBridge"] = None,
) -> int:
    gui = MouseGui(config, engine, config_path, bridge)
    engine._listener = gui.on_engine_event
    gui.run()
    return 0
