# GyroWheel

A low-latency Windows 11 desktop application and mobile web controller that turns your phone into a **60 Hz gyroscope steering wheel** and **customizable virtual Xbox 360 gamepad + PC keyboard**.

GyroWheel ships with two feature-equivalent host implementations sharing a unified HTTPS/WSS protocol, web client (`static/index.html`), and preset store (`layouts.json`):

1. **Python Desktop App** — `CustomTkinter` + `aiohttp` + `vgamepad` (`main.py`, packagable to `dist\GyroWheel.exe` via `.\build.ps1`).
2. **Native Rust Port (`gyrowheel-rs/`)** — `gyrowheel` v`3.0.0` built on `eframe`/`egui` + `axum`/`rustls` + `vigem-client`, compiling to a single standalone binary with embedded web assets, `K32EmptyWorkingSet` RAM trimming, and 60 Hz idle sleep when disconnected.

---

## Architecture & Engineering Highlights

- **Fixed-Rate 60 Hz Compact WSS Protocol**:
  - The browser client (`static/index.html`) samples `devicemotion` (`accelerationIncludingGravity`, falling back to `deviceorientation`) in memory only and emits compact JSON frames `{s, t, r, b, a, k, g}` on a fixed 60 Hz loop—plus immediate edge frames on button/key/D-pad state changes.
  - **Backpressure Guard**: Before sending any frame, the client checks `ws.bufferedAmount > 2048` (~2 KB) and skips the frame rather than queuing stale packets.
  - **Mobile UX**: Includes iOS `DeviceMotionEvent` / `DeviceOrientationEvent` permission prompting, fullscreen + landscape orientation lock, Screen Wake Lock, haptic feedback (`navigator.vibrate(14)`), and `visibilitychange` safety zeroing when backgrounded.
- **Zero-Queue Server & Single-Client Guard**:
  - Single-slot overwrite buffer (`LatestFrameSlot`) ensures the hardware loop always reads the freshest input with zero queue buildup and drops out-of-order sequences (`seq <= last_seq`, allowing wraparound `>= 100000`).
  - Rejects concurrent second WebSocket clients with `{"error": "busy"}` and close code `4001`.
  - Python (`aiohttp`) explicitly disables `permessage-deflate` (`compress=False`) and sets `TCP_NODELAY = 1`; Rust (`axum` + `rustls` with `ring`) runs a single-worker Tokio async runtime without WebSocket compression.
- **120 Hz Hardware Output Loop & 400 ms Watchdog**:
  - Dedicated virtual controller thread requests `winmm.timeBeginPeriod(1)` 1 ms timer resolution and runs a hybrid sleep + spin loop at 120 Hz.
  - Applies `dt`-aware exponential steering smoothing, deadzone shaping, and quantized diff-only updates to `ViGEmBus` (`Xbox360`) and Win32 `SendInput` (`KEYEVENTF_SCANCODE`).
  - Automatically releases all gamepad axes, buttons, and held keyboard keys on client disconnect, a **400 ms** packet watchdog timeout, or application exit.
- **Self-Signed TLS & LAN Discovery**:
  - Generates a self-signed X.509 certificate and private key in `%APPDATA%\GyroWheel\` (`cert.pem`, `key.pem`; plus `cert_ip.txt` in Rust) matching the active LAN IPv4 address.
  - Polls for LAN IPv4 changes every **3 seconds** (e.g., switching to a phone hotspot) and updates the QR code and TLS certificate automatically.
- **System Tray & Single-Instance Protection**:
  - Enforces single-instance execution via a Win32 named mutex (`Global\GyroWheel_SingleInstance_Mutex_v1`) and show-window event (`Global\GyroWheel_ShowWindow_Event_v1`).
  - Minimizing to the Windows system tray keeps the server running with minimal overhead: Python cancels GUI `after()` polling completely, while Rust trims its working set with `K32EmptyWorkingSet`, drops the disconnected pad loop to a lazy `16 ms` (~60 Hz) sleep, and wakes the tray event check every `300 ms`.

---

## Controller Features & Layout Editor

### Supported Targets
- **15 Xbox 360 Buttons**: `A`, `B`, `X`, `Y`, `LB`, `RB`, `BACK`, `START`, `L3`, `R3`, `GUIDE`, `DPAD_UP`, `DPAD_DOWN`, `DPAD_LEFT`, `DPAD_RIGHT`
- **6 Analog Triggers & Axes**: `LT`, `RT` (`0..1000`), `LX`, `LY`, `RX`, `RY` (`-1000..1000`)
- **4 Compound Targets**: `left_stick`, `right_stick`, `wasd` (virtual joystick mapped to `KEY_W/A/S/D`), `dpad` (3x3 8-way/4-way cluster)
- **61 Hardware Scan-Code Keyboard Keys** (`SendInput` Set-1 scan codes):
  - `KEY_A`–`KEY_Z` (26), `KEY_0`–`KEY_9` (10), `KEY_F1`–`KEY_F12` (12)
  - Arrows: `KEY_UP`, `KEY_DOWN`, `KEY_LEFT`, `KEY_RIGHT`
  - Special & Modifiers: `KEY_SPACE`, `KEY_SHIFT`, `KEY_CTRL`, `KEY_ALT`, `KEY_ENTER`, `KEY_ESC`, `KEY_TAB`, `KEY_SLASH` (`/`), `KEY_BACKSPACE`

### 7 Control Element Types
1. `button` — Momentary digital button or key press
2. `toggle` — Latching toggle switch
3. `slider` — Analog pedal slider (`0..1000`), configurable as **Spring Return to 0** (`hold: false`) or **Hold Position** (`hold: true`)
4. `pedal_button` — Digital pedal (`0` or `1000`)
5. `joystick` — 2D virtual stick (`left_stick`, `right_stick`, or `wasd`)
6. `dpad` — Multi-directional D-Pad cluster
7. `calibrate` — Recalibrates neutral gyro steering center (`{"cmd": "calibrate"}`)

### 3 Built-In Presets (`layouts.json`)
1. **`Racing`** (`gyro: "left_stick_x"`): Analog `BRAKE` (`LT`) & `GAS` (`RT`) sliders, `NITRO` (`A`), `HANDBRAKE` (`RB`), `LOOK BACK` (`R3`), `RESET CAR` (`Y`), `CAMERA` (`BACK`), `PAUSE` (`START`), `CALIBRATE`, and `A/B/X/Y` buttons.
2. **`Full Gamepad`** (`gyro: "off"`): Dual virtual joysticks (`L STICK`, `R STICK`), `DPAD`, analog `LT`/`RT` sliders, `LB`/`RB`, `BACK`/`START`, `L3`/`R3`, and `A/B/X/Y`.
3. **`Roblox`** (`gyro: "off"`): `MOVE (WASD)` stick, `CAMERA (R-STICK)` stick, `JUMP (SPACE)`, `INTERACT (E)`, `ACTION (F)`, latching `SHIFTLOCK` (`KEY_SHIFT`), `CTRL`, `CHAT (/)` (`KEY_SLASH`), and `ESC`.

### On-Phone Layout Editor & HUD
- **Switch Layouts**: Choose from the PC GUI **Phone Layout** dropdown (immediately synced to the phone over WebSocket) or tap **MENU** -> **Active Layout** on the phone.
- **Edit Mode (`EDIT`)**: Drag any control (2% grid snap), resize via the bottom-right `+` handle, tap a control to edit its Label, Type, Target, Slider behavior, and size, or tap **`+ ADD`** to create a new control.
- **Layout Management (`MENU`)**: Switch active presets, change Gyro Steering axis (`left_stick_x`, `right_stick_x`, `off`), **Duplicate**, **Rename**, **Delete**, **Reset Presets**, or toggle **DEBUG STATS** (`SEQ`, `FPS`, `SKIP`, `RTT`, `BUF`, `ROLL`, `BTNS`, `AXES`, `KEYS`).

---

## Prerequisites (Windows 11)

1. **Install ViGEmBus Driver (Required Once)**:
   Download and install `ViGEmBus_Setup_x64.exe` from:
   https://github.com/nefarius/ViGEmBus/releases/latest
2. **Allow Inbound TCP Port `8000` in Windows Firewall (Required Once, Admin PowerShell)**:
   ```powershell
   New-NetFirewallRule -DisplayName "GyroWheel HTTPS 8000" -Direction Inbound -LocalPort 8000 -Protocol TCP -Action Allow
   ```

---

## Setup, Run & Build

### Option A — Python Desktop App

Requires Python 3.10+ (tested on Python 3.14).

```powershell
# Install dependencies
python -m pip install -r requirements.txt

# Run Desktop GUI
python main.py

# Run Console Mode (prints Unicode QR; [C] Calibrate, [Q] Quit)
python main.py --console

# Custom HTTPS/WSS port (default: 8000)
python main.py --port 8000
python main.py --console --port 8000

# Build standalone dist\GyroWheel.exe via PyInstaller
.\build.ps1
.\dist\GyroWheel.exe
```

### Option B — Native Rust Port (`gyrowheel-rs/`)

Requires the Rust toolchain (`2021` edition, MSVC target on Windows). At compile time, `gyrowheel-rs` embeds `static/index.html`, `layouts.json`, and `gyrowheel.png` from the repository root directly into the binary.

```powershell
cd gyrowheel-rs

# Build optimized release binary (gyrowheel-rs\target\release\gyrowheel.exe)
cargo build --release

# Run Desktop GUI
.\target\release\gyrowheel.exe
# or via Cargo:
cargo run --release

# Run Console Mode (attaches to parent console; [c + Enter] Calibrate, [q + Enter] Quit)
cargo run --release -- --console

# Custom HTTPS/WSS port (default: 8000)
cargo run --release -- --port 8000
cargo run --release -- --console --port 8000
```

### Connecting Your Phone

1. Ensure your phone and PC are on the same Wi-Fi / LAN (or PC connected to the phone's Wi-Fi hotspot).
2. Scan the QR code displayed in the GyroWheel GUI or console, or open `https://<LAN-IP>:8000` in Chrome/Safari.
3. Accept the self-signed HTTPS certificate warning once (**Advanced** -> **Proceed**).
4. Hold the phone in landscape and tap **TAP TO START**.

---

## Configuration, Protocol & Telemetry

### Runtime Files (`%APPDATA%\GyroWheel\`)
Both implementations store runtime state in `%APPDATA%\GyroWheel\`:
- `settings.json` — Steering calibration and response parameters (defaults below)
- `layouts.json` — User-customized control layouts and active preset
- `cert.pem` & `key.pem` — Auto-generated self-signed TLS certificate and RSA/EC key
- `cert_ip.txt` *(Rust only)* — Cached LAN IPv4 address for certificate regeneration checks

Default `settings.json`:
```json
{
  "max_angle": 25.0,
  "deadzone": 1.0,
  "smoothing": 0.55,
  "invert": false,
  "center_offset": 0.0
}
```
*(In Python, `settings.json` from the repo root is bundled via `GyroWheel.spec` and copied to `%APPDATA%\GyroWheel\` on first run; Rust initializes `%APPDATA%\GyroWheel\settings.json` from `Settings::default()`. Both check file `mtime` at most once every 2 seconds.)*

### HTTP & WebSocket Endpoints
| Endpoint | Method / Type | Description |
|---|---|---|
| `/` | `GET` (HTML) | Serves `static/index.html` with `Cache-Control: no-store` |
| `/api/layouts` | `GET` (JSON) | Returns active layout and saved presets |
| `/api/layouts` | `PUT` (JSON) | Persists layout updates or resets defaults (`{"reset_presets": true}`) |
| `/api/stats` | `GET` (JSON) | Returns `rtt_ms`, `phone_fps`, `skipped_frames`, `pad_hz`, `cpu_percent`, `ram_mb`, `uptime_sec`, `connected` |
| `/ws` | `GET` (WebSocket) | Single-client control stream (rejects 2nd client with `{"error":"busy"}` / close `4001`) |

#### WebSocket Frame Schema
- **Compact 60 Hz control frame (Client -> Server)**:
  ```json
  {"s": 123, "t": 45678, "r": -12.34, "b": 1, "a": [0, 850, 0, 0, 0, 0], "k": ["KEY_SPACE"], "g": "left_stick_x"}
  ```
  `a` = `[lt, rt, lx, ly, rx, ry]`; `k` is omitted when empty. Legacy `{"roll", "gas", "brake"}` frames are also accepted.
- **1 Hz RTT ping / telemetry**: Client sends `{"p": <ms>, "rtt": <ms>, "sk": <skippedFrames>}`; server echoes `{"p": <ms>}`.
- **Commands & pushes**: Client sends `{"cmd": "calibrate"}` (or `{"c": 1}`), server replies `{"event": "calibrated", "offset": <deg>}`. PC GUI layout switches push `{"type": "layouts", "data": <layoutsStore>}`.

### Live Stats Panel
The desktop GUI displays live telemetry updated at **2 Hz**:
- **RTT (`ms`)**: WebSocket ping/pong round-trip latency (`< 15 ms` ideal on 5 GHz Wi-Fi)
- **Phone (`fps`)**: Incoming frame rate (`~60.0 fps` steady)
- **Skipped**: Frames dropped client-side by the `ws.bufferedAmount > 2048` backpressure guard
- **Pad (`Hz`)**: Virtual controller loop frequency (`120 Hz` when connected)
- **CPU (`%`) & RAM (`MB`)**: Host process CPU utilization and working set / resident memory
- **Up**: Server uptime

---

## Soak Testing (`tools/soak_test.py`)

With either the Python or Rust server running, launch `tools/soak_test.py` (requires `aiohttp`) in another terminal to simulate a 60 Hz phone client and track RTT + server RAM stability:

```powershell
# Default: https://127.0.0.1:8000 for 30 minutes, printing every 30 seconds
python tools\soak_test.py

# Custom target, duration (minutes), and summary interval (seconds)
python tools\soak_test.py --url https://127.0.0.1:8000 --duration 10 --interval 30
```

---

## Repository Structure

```text
gyropadv1/
├── main.py                 # Python entrypoint (GUI/tray, --console, --port, single-instance mutex)
├── gui.py                  # CustomTkinter desktop GUI, QR code, stats panel, system tray
├── server.py               # aiohttp HTTPS/WSS server, LatestFrameSlot, 120 Hz pad loop, watchdog
├── pad.py                  # ViGEmBus Xbox 360 driver, SettingsManager, smoothing & calibration
├── keyboard_input.py       # Win32 SendInput hardware scan-code driver (61 keys)
├── layouts.py              # Preset definitions & %APPDATA% layouts.json persistence
├── certgen.py              # Self-signed X.509 cert generator & LAN IPv4 probe
├── paths.py                # Resource & %APPDATA%\GyroWheel path resolution, icon generation
├── build.ps1               # PyInstaller build script -> dist\GyroWheel.exe
├── GyroWheel.spec          # PyInstaller spec bundling static/index.html, configs, & icons
├── requirements.txt        # Python dependencies
├── settings.json           # Neutral default steering/calibration configuration
├── layouts.json            # Built-in Racing, Full Gamepad, and Roblox presets
├── gyrowheel.ico           # Windows application icon
├── gyrowheel.png           # Application/tray icon (also embedded by Rust port)
├── static/
│   └── index.html          # Mobile landscape touch + gyro web client & on-phone layout editor
├── tools/
│   └── soak_test.py        # 60 Hz WSS soak test & RTT/RAM trend reporter
└── gyrowheel-rs/           # Native Rust v3.0.0 port
    ├── Cargo.toml
    ├── Cargo.lock
    └── src/
        ├── main.rs         # Win32 single-instance, --console / --port CLI, eframe bootstrap
        ├── gui.rs          # egui/eframe UI, tray-icon, K32EmptyWorkingSet memory trim
        ├── server.rs       # axum + rustls HTTPS/WSS server, LatestFrameSlot, 120 Hz/60 Hz pad loop
        ├── pad.rs          # vigem-client Xbox 360 driver & Settings persistence
        ├── keyboard_input.rs # Win32 SendInput hardware scan-code driver (61 keys)
        ├── layouts.rs      # Embedded layouts.json & %APPDATA% persistence
        ├── certgen.rs      # rcgen self-signed cert & cert_ip.txt check
        └── paths.rs        # %APPDATA%\GyroWheel paths & embedded gyrowheel.png
```

---

## Troubleshooting

- **High RTT or Spikes (`> 25 ms`)**:
  1. **Use 5 GHz Wi-Fi or Phone Hotspot**: 2.4 GHz Wi-Fi suffers from channel congestion and Bluetooth coexistence jitter. Connect both devices to 5 GHz Wi-Fi or a direct phone hotspot.
  2. **Disable Phone Battery Saver**: Android Battery Saver throttles browser timers and Wi-Fi wakeups.
  3. **Keep Screen Awake**: Always enter via **TAP TO START** so Screen Wake Lock remains active.
  4. **Close Background Browser Tabs**: Heavy background tabs contend with 60 Hz timer scheduling.
- **Blocked Port (`ERR_CONNECTION_TIMED_OUT`)**:
  - Click **Open firewall rule** (Python GUI) or **Firewall rule** (Rust GUI) to copy the `New-NetFirewallRule` command and run it in an Administrator PowerShell.
- **Wrong IP on Hotspot / VPN**:
  - GyroWheel checks for LAN IPv4 changes every 3 seconds and updates the certificate and QR code automatically. Disconnect active VPNs if they override the default route.
