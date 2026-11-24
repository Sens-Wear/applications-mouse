# SensWear Mouse

A desktop application that turns a SensWear wearable into a mouse. It is built
only on the public [`senswear` Python SDK](https://pypi.org/project/senswear/);
neither the firmware nor the SDK is modified.

| On the device | On the desktop |
| --- | --- |
| Rotate the wrist / forearm (IMU) | Pointer moves |
| Tap the touch strip | Left click |
| Double tap | Double click |
| Swipe right (towards the strip tip) | Scroll up |
| Swipe left (towards the connector) | Scroll down |
| Swipe and keep the finger down | Continuous scrolling until release |
| Tap and hold (about 0.5 s) | Left button held: move the wrist to drag, lift the finger to drop |
| Double tap and hold | Right click |

The wrist gestures the IMU detects on its own (flick in, flick out, shake)
are logged and shown in the control panel, and drive the Ring Wizard demo game.

Extras: a Tkinter control panel with live status and tuning, a rest-bias
calibration and an axis wizard that measures how the device is strapped on,
`Ctrl+Alt+M` as a global pause hotkey (Windows), the on-board LED shows the
state (green active, amber paused, blue dragging, white calibrating), automatic
reconnection, and a `--dry-run` mode that logs instead of moving the pointer.

## Requirements

- Windows 10/11 with a Bluetooth LE adapter (pointer control uses the Win32
  `SendInput` API through `ctypes`, no extra packages).
  macOS/Linux can use the optional `pynput` backend (`pip install pynput`);
  it is untested.
- Python 3.10 or newer with Tk (the standard python.org installer includes it).
- A SensWear device running firmware with the touch daughter board
  (`senswear_touch` build) so that touch gestures are available. Without the
  touch service the pointer still moves but no gestures are generated.

## Installation

```powershell
git clone https://github.com/Sens-Wear/applications-mouse.git
cd applications-mouse
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

The [`senswear` SDK](https://github.com/Sens-Wear/python-sdk) is installed
from PyPI. To run against a local checkout of the SDK instead:

```powershell
.\.venv\Scripts\python.exe -m pip install -e path\to\python-sdk
```

## Running

```powershell
.\.venv\Scripts\python.exe -m senswear_mouse
```

The window connects to the first advertising SensWear device and shows
connection state, battery, IMU sample rate, touch state, why the pointer is
currently frozen (if it is), the last gesture/action and a log. Useful
options (`--help` lists all of them):

| Option | Effect |
| --- | --- |
| `--device "Sens Wear (OOB)"` | Connect to a specific advertised name or BLE address |
| `--list-devices` | Scan and print SensWear devices, then exit |
| `--no-gui` | Headless mode in the terminal (Ctrl+C quits) |
| `--dry-run` | Log pointer actions instead of performing them |
| `--self-test` | Move the pointer in a small square to verify the backend |
| `--calibrate` | Measure the rest bias right after connecting (hold still) |
| `--sensitivity 1.5` | Pointer speed multiplier |
| `--source quaternion` | Derive motion from the orientation stream instead of the gyroscope |
| `--invert-x`, `--invert-y`, `--invert-scroll` | Flip directions |
| `--relative` | Inject relative moves (Windows pointer acceleration applies) |
| `--save` | Persist the effective settings and continue |
| `--game wizard`, `--game glide`, `--game` | Also open Ring Wizard (wrist gestures), Ring Bay Glide (move only) or Ring Bay (touch gestures) |
| `--bridge-port 8787`, `--no-bridge` | Port of the local gesture bridge that Ring Wizard needs, or turn it off |
| `-v` / `-vv` | Verbose / debug logging (`-vv` prints every gesture) |

Settings are stored per user in `%APPDATA%\SensWearMouse\config.json`
(`~/.config/senswear-mouse/config.json` elsewhere). The GUI's **Save settings**
button writes the current sliders, toggles, axis map and calibration.

### First use

1. Start the application and wait for **Connected**.
2. Press **Calibrate bias** and hold the arm still for 1.5 s. This removes the
   residual gyroscope offset that would otherwise make the pointer creep.
3. Press **Axis wizard** if the pointer moves in the wrong direction or on the
   wrong axis. It asks you to hold still, wave left/right starting to the
   right, then wave up/down starting upwards, and derives which IMU axis
   drives screen X and Y and with which sign. Apply, then **Save settings**.
4. Tune **Sensitivity**, **Dead zone** (ignore slow rotation; raise it if the
   pointer drifts while still) and **Acceleration** (extra gain for fast
   motions) to taste.

Press `Ctrl+Alt+M` or the **Pause** button to park the pointer whenever the
device must be handled without moving the cursor.

## Demo games

Three small browser games live in `game/`. Open them from the control panel's
**Demo games** row or with `--game`. Ring Bay and Ring Bay Glide are plain
HTML files that also open directly in any browser. Ring Wizard needs the
running application, which relays the ring's wrist gestures to it. Maximize
the browser window, or press `F` for fullscreen, so the targets are big.

| Game | Needs | Start it with |
| --- | --- | --- |
| Ring Wizard (`game/wizard.html`) | Wrist gestures detected by the IMU | `--game wizard` |
| Ring Bay Glide (`game/glide.html`) | Pointer movement only | `--game glide` |
| Ring Bay (`game/index.html`) | Every touch gesture | `--game` |

### Ring Wizard: wrist gestures

The ring's BHI360 motion sensor recognizes three wrist gestures by itself, and
each one casts a spell. Monsters drift down toward the ring, each carrying the
gesture that banishes it.

```powershell
.\.venv\Scripts\python.exe -m senswear_mouse --game wizard
```

| Gesture on the ring | How | Spell |
| --- | --- | --- |
| Flick in | Twist the wrist quickly inward, then back | Fire |
| Flick out | Twist the wrist quickly outward, then back | Ice |
| Shake | Give the hand a short, quick shake | Lightning |

- **Play** with a shake, or **Practice** with a flick out, straight from the
  menu. Only the closest monster can be hit, a wrong spell resets the combo,
  and a monster that reaches the ring costs one of three lives. Monsters come
  faster over time, and the best score is remembered by the browser.
- **Practice** lights up a card for each recognized gesture and lists
  everything else the IMU reports: any motion, no motion, wrist wear and
  activity changes such as walking started. Start here to learn how firmly to
  flick, and which way counts as in or out on your hand.
- **The pointer stays put while you play.** While a round or Practice is on
  and the game window has focus, the game asks the application to stop moving
  the pointer, so the flicks do not fling it around. Pausing, leaving the
  window or closing the page gives the pointer back immediately. The control
  panel shows "frozen (held by game)" meanwhile.
- Gestures right after a screen change are ignored for a moment, and a paused
  round only resumes in a focused window, so a lingering shake cannot restart
  anything behind your back.
- Without the ring, the keys `Left` (flick in), `Right` (flick out) and
  `Space` (shake) play the same game. `Esc` pauses, `M` mutes, `F` toggles
  fullscreen. Browsers only allow sound after a key press or click.
- The browser console exposes `Wizard.log`, the last 150 gestures, spawns,
  banishes and pointer holds with game timestamps.

How firmly a flick has to be, and whether in and out are swapped on your hand,
depends on the BHI360's built-in wrist-gesture tuning, which assumes a
wrist-worn device. Practice mode shows what the sensor reports.

### The gesture bridge

A web page cannot read the ring's Bluetooth notifications while this
application holds the connection, so the application relays them. On start it
runs a small web server on `http://127.0.0.1:8787` (log line "Gesture bridge
for browser games"). It serves the `game/` folder and streams the IMU events
to the page as Server-Sent Events. It is reachable from this computer only,
answers only requests addressed to `127.0.0.1` or `localhost` (which blocks
DNS rebinding), never sends cross-origin headers, and accepts the pointer-hold
request only with a custom header that other websites cannot send. Use
`--bridge-port` if the port is taken, or `--no-bridge` to turn it off; the
setting persists as `bridge` and `bridge_port` in the settings file.

### Ring Bay Glide: move only

The simple edition. Everything is driven by where the pointer is, so it works
with a ring whose firmware has no touch service. When the connected firmware
reports no touch, the control panel suggests this game in its log.

```powershell
.\.venv\Scripts\python.exe -m senswear_mouse --game glide
```

| On screen | What to do | Points |
| --- | --- | --- |
| Pearl | Glide over it | 10 x combo |
| Golden pearl | Catch it before its ring runs out (3.5 s) | 50 x combo |
| Jellyfish | Avoid; it drifts across the screen | costs a life |
| Urchin | Avoid once its spikes are out; the dashed outline is a harmless warning | costs a life |

- **Menus without clicks.** Move onto a button and hold still for about a
  second; the button fills up and then fires. A button that appears under a
  resting pointer never fires by itself: move off it and back on. A regular
  mouse can simply click.
- **Play (60 s)** is a timed round with three lives. Collecting pearls within
  two seconds of each other builds a combo up to x5, shown as a gold ring
  around the cursor. Hazards appear after a few seconds and become more
  frequent. The best score is remembered by the browser.
- **Practice** has no hazards and no timer; `Esc` finishes it. Its summary
  shows pearls per minute, a simple measure of how well the IMU pointer is
  tuned.
- Pearls are collected along the pointer's whole path between frames, so a
  fast sweep still counts. Hazards only check where the pointer ends up,
  which keeps quick motions forgiving.
- The round pauses on its own when the pointer leaves the game window or the
  window loses focus. Hover over **Resume** to continue, with a one-second
  grace period.
- `Esc` pauses, `M` mutes, `F` toggles fullscreen. Browsers only allow sound
  after a key press or click, so press any key once to hear it.
- The browser console exposes `Glide.log`, the last 150 spawns, collections,
  hits and menu choices with game timestamps.

### Ring Bay: every gesture

`game/index.html` exercises every gesture the ring provides and needs the
touch firmware. Start the mouse application together with the game:

```powershell
.\.venv\Scripts\python.exe -m senswear_mouse --game
```

| Target | Gesture on the ring | Mouse event |
| --- | --- | --- |
| Bubble | Tap | click |
| Golden twin bubble | Double tap | dblclick |
| Balloon | Point at it and swipe right three times (swipe-and-hold inflates continuously) | wheel up |
| Anchor | Point at it and swipe left three times | wheel down |
| Gem | Tap and hold, move it into the chest, lift the finger | mousedown, mousemove, mouseup |
| Bomb | Double tap and hold | contextmenu (right click) |

**Tutorial** walks through the six gestures one target at a time without any
time pressure. **Arcade** is a 60 second round: targets drift in, consecutive
successes build a combo multiplier, a tap on a bomb or an expired fuse costs a
life, and the best score is remembered by the browser. `Esc` pauses, `M`
mutes. The ring reticle in the game turns purple while the button is held and
red on a right click, and the HUD shows the last input it received, which makes
it a handy gesture tester as well. A regular mouse works for comparison. For
debugging, the browser console exposes `RingBay.log`, the last 100 inputs,
spawns and explosions with game timestamps.

Bombs explode on their own when their fuse ring runs out, so an unattended
arcade round ends by itself after three of them.

## How it works

### Pointer motion

The firmware streams the BHI360 gyroscope (and optionally the Game Rotation
Vector quaternion) at 100 Hz once the physical IMU streams are enabled. The
application sets a short FIFO drain period (20 ms by default, so samples
arrive in bursts of two) for low latency and processes every sample:

1. Raw gyroscope counts are scaled to deg/s. The BLE contract does not carry
   the gyroscope range, so the BHI360 default (2000 dps full scale,
   16.384 LSB per deg/s) is assumed; the value only changes what the
   sensitivity numbers mean.
2. The measured rest bias is subtracted.
3. The body-frame rate is projected onto the screen axes through the axis
   map (default: screen X from `-z`, screen Y from `-y`). With
   **Level compensation** the horizontal axis becomes the rotation about the
   world vertical, using gravity from the accelerometer (or the quaternion),
   so wrist roll does not change the mapping.
4. A One Euro filter smooths jitter without adding lag to fast motion, a
   soft dead zone removes drift, and a speed-dependent gain makes small
   movements precise and large movements quick.
5. The result is integrated over the sample interval (taken from firmware
   timestamps) into sub-pixel accumulators and sent as an absolute pointer
   move relative to the current cursor position, so a physical mouse keeps
   working alongside the wearable.

With `--source quaternion` the angular rate is derived from the difference of
consecutive orientation samples. That is immune to dropped notifications and
uses the IMU's own bias correction, at the cost of a little extra latency.

### Gestures

Gesture recognition itself happens in the firmware's slider recognizer
(`mtch6102_slider.c`): a tap is a contact shorter than 500 ms that travels
at most 25 position units, a double tap is a second tap starting within
250 ms, a click-and-hold is emitted once a stationary contact lasts 500 ms,
a swipe is 64 units of travel, and a swipe-and-hold is a swipe followed by
320 ms without movement. Touch frames arrive every 20 ms.

Two things are not provided by the firmware and are reconstructed here:

- **Release of a hold.** No "release" gesture exists, so the end of a drag or
  of continuous scrolling comes from the touch *state* stream (`touched`
  going false). Touch notifications are best effort, so while a hold is
  active and the state stream goes quiet the application re-reads the touch
  state characteristic and releases the button if the finger is gone.
- **Double click and hold.** The recognizer flushes the first tap as
  `SINGLE_CLICK` in the frame in which the held second contact qualifies as
  `CLICK_AND_HOLD`, and delivers the hold one frame later. A single click that
  arrives while the finger has already been down for more than 400 ms is
  therefore held back for up to 250 ms; if the click-and-hold follows, the
  pair becomes a right click, otherwise it is released as a normal left click.
  A plain tap is never delayed because its single click arrives with the
  finger lifted.

To keep clicks and scrolls from disturbing the pointer, cursor motion is
frozen while a finger rests on the strip (except during a drag) and for a
short grace period after it lifts.

### Wrist gestures

The firmware enables a set of BHI360 event sensors that run on the sensor
itself, independent of the 100 Hz motion streams. The application subscribes
to the IMU gesture and activity characteristics and decodes them as follows:

| Sensor ID | Source | Reported as |
| --- | --- | --- |
| 156 | Wrist gesture detector | `flick_in` (4), `flick_out` (5), `shake` (3) |
| 142 | Any motion | `any_motion` |
| 159 | No motion | `no_motion` |
| 158 | Wrist wear | `wrist_wear` |
| 154 | Activity recognition | still, walking, running, bicycle, vehicle, tilting started or ended |

Wrist gestures appear in the log ("Wrist gesture: flick out") and in the
**Last gesture** field. Every decoded event is also handed to the gesture
bridge for browser games. The gestures do not click or scroll; touch gestures
remain the mouse buttons.

## Project layout

```
senswear_mouse/
  app.py          command line entry point, headless mode
  config.py       settings dataclasses and JSON persistence
  engine.py       BLE session, stream wiring, reconnection, action execution
  gestures.py     firmware gesture + touch state -> mouse actions (pure)
  motion.py       IMU samples -> cursor deltas (pure)
  calibration.py  rest-bias calibration and axis wizard (pure)
  gui.py          Tkinter control panel
  hotkey.py       global pause hotkey (Windows)
  game_launcher.py  opens the demo games in the default browser
  imu_events.py   decodes the IMU's wrist gestures, motion and activity events
  bridge.py       local gesture bridge: game files + event stream for browsers
  backends/       pointer control: windows (ctypes SendInput), pynput, dry-run
game/
  wizard.html, wizard.js  Ring Wizard (wrist gestures from the IMU)
  glide.html, glide.js  Ring Bay Glide (pointer movement only)
  index.html, game.js   Ring Bay (every gesture)
tests/            pytest suite, runs without hardware (fake SDK client)
```

Run the tests with:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

## Troubleshooting

- **No device found**: make sure the device is powered, advertising and not
  connected to another host (phone app, nRF Connect). `--list-devices` shows
  what the adapter sees; `--device` selects one explicitly.
- **Pointer creeps while the device is still**: run **Calibrate bias**, then
  raise the dead zone slightly.
- **Pointer moves on the wrong axis or direction**: run the **Axis wizard**, or
  change the `Screen X <-` / `Screen Y <-` selectors or the invert toggles.
- **Gestures never appear**: the firmware must be the touch build
  (`DeviceFeature.TOUCH` in the capabilities, logged at connect time). Check
  `-vv` logs for `Gesture:` lines; the strip reports contact in the
  **Touch** status field.
- **Clicks land elsewhere**: keep **Freeze while touching** enabled; it holds
  the pointer still while the finger is on the strip.
- **Nothing happens in some windows**: Windows blocks injected input into
  applications running with higher privileges (installers, elevated
  consoles). Run the application as administrator if you need to control
  those.
- **Jitter or lag**: the One Euro filter parameters
  (`smoothing_min_cutoff_hz`, `smoothing_beta`) and `drain_period_ms` live in
  the settings file for fine tuning.
