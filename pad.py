import ctypes
import json
import math
import sys
import threading
import time
from pathlib import Path

from keyboard_input import KeyboardDriver
from paths import ensure_appdata_settings

VIGEM_DOWNLOAD_URL = "https://github.com/nefarius/ViGEmBus/releases/latest"
SETTINGS_PATH = ensure_appdata_settings()

DEFAULT_SETTINGS = {
    "max_angle": 25.0,
    "deadzone": 1.0,
    "smoothing": 0.55,
    "invert": False,
    "center_offset": 0.0,
}

# Bitmask positions for protocol field "b"
BTN_A = 1 << 0
BTN_B = 1 << 1
BTN_X = 1 << 2
BTN_Y = 1 << 3
BTN_LB = 1 << 4
BTN_RB = 1 << 5
BTN_BACK = 1 << 6
BTN_START = 1 << 7
BTN_L3 = 1 << 8
BTN_R3 = 1 << 9
BTN_DPAD_UP = 1 << 10
BTN_DPAD_DOWN = 1 << 11
BTN_DPAD_LEFT = 1 << 12
BTN_DPAD_RIGHT = 1 << 13
BTN_GUIDE = 1 << 14


def enable_high_res_timer() -> bool:
    """Request 1 ms timer resolution on Windows via winmm.timeBeginPeriod(1)."""
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)
        return True
    except Exception:
        return False


def disable_high_res_timer() -> None:
    """Release 1 ms timer resolution on Windows via winmm.timeEndPeriod(1)."""
    try:
        ctypes.windll.winmm.timeEndPeriod(1)
    except Exception:
        pass


class ViGEmBusNotFoundError(RuntimeError):
    """Raised when ViGEmBus driver is missing or virtual Xbox 360 controller fails to initialize."""


class SettingsManager:
    """
    Manages settings.json in %APPDATA%\\GyroWheel.
    Loads once and checks disk mtime at most every 2 seconds (never per packet).
    In-process GUI updates apply immediately in memory.
    """

    MTIME_CHECK_INTERVAL = 2.0

    def __init__(self, path: Path = SETTINGS_PATH) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.data = dict(DEFAULT_SETTINGS)
        self._last_mtime: float = -1.0
        self._last_check_mono: float = 0.0
        self._cache_values(self.data)
        self.ensure_exists()
        self.reload_if_changed(force=True)

    def _cache_values(self, d: dict) -> None:
        self._max_angle = max(1.0, float(d.get("max_angle", 25.0)))
        self._deadzone = max(0.0, float(d.get("deadzone", 1.0)))
        self._smoothing = max(0.0, min(0.99, float(d.get("smoothing", 0.55))))
        self._invert = bool(d.get("invert", False))
        self._center_offset = float(d.get("center_offset", 0.0))

    def ensure_exists(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.save()

    def save(self) -> None:
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")
                self._last_mtime = self.path.stat().st_mtime
                self._last_check_mono = time.monotonic()
            except OSError:
                pass

    def reload_if_changed(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_check_mono) < self.MTIME_CHECK_INTERVAL:
            return
        with self._lock:
            self._last_check_mono = now
            try:
                if not self.path.exists():
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self.path.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")
                    self._last_mtime = self.path.stat().st_mtime
                    return
                mtime = self.path.stat().st_mtime
                if mtime != self._last_mtime:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    merged = dict(DEFAULT_SETTINGS)
                    if isinstance(raw, dict):
                        merged.update(raw)
                    self.data = merged
                    self._cache_values(merged)
                    self._last_mtime = mtime
            except Exception:
                pass

    def update_values(
        self,
        *,
        max_angle: float | None = None,
        deadzone: float | None = None,
        smoothing: float | None = None,
        invert: bool | None = None,
        center_offset: float | None = None,
    ) -> None:
        with self._lock:
            if max_angle is not None:
                self.data["max_angle"] = round(max(5.0, min(90.0, float(max_angle))), 1)
            if deadzone is not None:
                self.data["deadzone"] = round(max(0.0, min(10.0, float(deadzone))), 1)
            if smoothing is not None:
                self.data["smoothing"] = round(max(0.05, min(1.0, float(smoothing))), 2)
            if invert is not None:
                self.data["invert"] = bool(invert)
            if center_offset is not None:
                self.data["center_offset"] = round(float(center_offset), 3)
            self._cache_values(self.data)
        self.save()

    def reset_defaults(self) -> dict:
        with self._lock:
            self.data = dict(DEFAULT_SETTINGS)
            self._cache_values(self.data)
        self.save()
        return dict(self.data)

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self.data)

    @property
    def max_angle(self) -> float:
        return self._max_angle

    @property
    def deadzone(self) -> float:
        return self._deadzone

    @property
    def smoothing(self) -> float:
        return self._smoothing

    @property
    def invert(self) -> bool:
        return self._invert

    @property
    def center_offset(self) -> float:
        return self._center_offset

    @center_offset.setter
    def center_offset(self, value: float) -> None:
        self.update_values(center_offset=value)


class WheelPad:
    """
    Virtual Xbox 360 controller + Keyboard driver + dt-aware steering math processor.
    Only calls vgamepad.update() when hardware state actually changes.
    """

    def __init__(self, settings: SettingsManager, exit_on_error: bool = True) -> None:
        self.settings = settings
        self.gamepad, self._btn_table = self._init_gamepad(exit_on_error=exit_on_error)
        self.keyboard = KeyboardDriver()

        self.last_raw_roll: float = 0.0
        self.smoothed_steer: float = 0.0
        self.last_steer_out: float = 0.0
        self.last_gas_out: float = 0.0
        self.last_brake_out: float = 0.0
        self.last_buttons_mask: int = 0
        self.is_neutral: bool = True

        self._prev_buttons_mask: int = 0
        self._last_hw_state: tuple[int, int, int, int, int, int, int] | None = None
        self.reset()

    @staticmethod
    def _init_gamepad(exit_on_error: bool = True):
        try:
            import vgamepad as vg

            gp = vg.VX360Gamepad()
            Xb = vg.XUSB_BUTTON
            btn_table = (
                (BTN_A, Xb.XUSB_GAMEPAD_A),
                (BTN_B, Xb.XUSB_GAMEPAD_B),
                (BTN_X, Xb.XUSB_GAMEPAD_X),
                (BTN_Y, Xb.XUSB_GAMEPAD_Y),
                (BTN_LB, Xb.XUSB_GAMEPAD_LEFT_SHOULDER),
                (BTN_RB, Xb.XUSB_GAMEPAD_RIGHT_SHOULDER),
                (BTN_BACK, Xb.XUSB_GAMEPAD_BACK),
                (BTN_START, Xb.XUSB_GAMEPAD_START),
                (BTN_L3, Xb.XUSB_GAMEPAD_LEFT_THUMB),
                (BTN_R3, Xb.XUSB_GAMEPAD_RIGHT_THUMB),
                (BTN_DPAD_UP, Xb.XUSB_GAMEPAD_DPAD_UP),
                (BTN_DPAD_DOWN, Xb.XUSB_GAMEPAD_DPAD_DOWN),
                (BTN_DPAD_LEFT, Xb.XUSB_GAMEPAD_DPAD_LEFT),
                (BTN_DPAD_RIGHT, Xb.XUSB_GAMEPAD_DPAD_RIGHT),
                (BTN_GUIDE, Xb.XUSB_GAMEPAD_GUIDE),
            )
            return gp, btn_table
        except Exception as exc:
            if exit_on_error:
                print("\n" + "=" * 68)
                print("ERROR: Could not initialize virtual Xbox 360 controller (ViGEmBus).")
                print("Make sure the ViGEmBus driver is installed on Windows.")
                print(f"Download and install ViGEmBus from:\n  {VIGEM_DOWNLOAD_URL}")
                print(f"Details: {exc}")
                print("=" * 68 + "\n")
                sys.exit(1)
            raise ViGEmBusNotFoundError(str(exc)) from exc

    def calibrate(self) -> float:
        """Set the latest raw roll angle as the new center offset."""
        self.settings.center_offset = self.last_raw_roll
        self.smoothed_steer = 0.0
        self.last_steer_out = 0.0
        return self.last_raw_roll

    def compute_gyro_steer(self, roll: float, dt: float) -> float:
        """Compute dt-aware smoothed steering in [-1.0, 1.0] from raw roll degrees."""
        self.last_raw_roll = float(roll)

        # 1. Calibration offset
        angle = self.last_raw_roll - self.settings.center_offset

        # 2. Invert flag
        if self.settings.invert:
            angle = -angle

        # 3. Deadzone and normalization to [-1.0, 1.0]
        dz = self.settings.deadzone
        max_ang = max(self.settings.max_angle, dz + 0.1)

        abs_angle = abs(angle)
        if abs_angle <= dz:
            target_steer = 0.0
        else:
            sign = 1.0 if angle > 0.0 else -1.0
            norm = (abs_angle - dz) / (max_ang - dz)
            target_steer = sign * min(1.0, norm)

        # 4. Time-based (dt-aware) exponential smoothing normalized to 60 Hz reference step
        s = self.settings.smoothing
        if s <= 0.001:
            self.smoothed_steer = target_steer
        else:
            clamped_dt = max(0.001, min(0.1, dt))
            retention = math.pow(s, clamped_dt * 60.0)
            self.smoothed_steer = retention * self.smoothed_steer + (1.0 - retention) * target_steer
            if abs(self.smoothed_steer) < 1e-4 and target_steer == 0.0:
                self.smoothed_steer = 0.0

        steer_out = max(-1.0, min(1.0, self.smoothed_steer))
        self.last_steer_out = steer_out
        return steer_out

    def step_frame(
        self,
        roll: float,
        buttons_mask: int,
        axes: tuple[int, int, int, int, int, int],
        keys: tuple[str, ...],
        gyro_mode: str,
        dt: float,
    ) -> None:
        """
        Called by the 120 Hz pad thread.
        axes = (lt, rt, lx, ly, rx, ry) with lt, rt in 0..1000 and sticks in -1000..1000.
        Updates virtual Xbox 360 controller ONLY if quantized hardware values changed.
        """
        self.settings.reload_if_changed(force=False)

        steer_out = self.compute_gyro_steer(roll, dt)
        lt_raw, rt_raw, lx_raw, ly_raw, rx_raw, ry_raw = axes

        lt_norm = max(0.0, min(1.0, lt_raw / 1000.0))
        rt_norm = max(0.0, min(1.0, rt_raw / 1000.0))
        lx_norm = max(-1.0, min(1.0, lx_raw / 1000.0))
        ly_norm = max(-1.0, min(1.0, ly_raw / 1000.0))
        rx_norm = max(-1.0, min(1.0, rx_raw / 1000.0))
        ry_norm = max(-1.0, min(1.0, ry_raw / 1000.0))

        if gyro_mode == "left_stick_x":
            lx_norm = max(-1.0, min(1.0, lx_norm + steer_out))
        elif gyro_mode == "right_stick_x":
            rx_norm = max(-1.0, min(1.0, rx_norm + steer_out))

        self.last_brake_out = lt_norm
        self.last_gas_out = rt_norm
        self.last_buttons_mask = buttons_mask

        # Quantize to XInput hardware precision (triggers 0..255, sticks -32767..32767)
        lt_byte = int(round(lt_norm * 255))
        rt_byte = int(round(rt_norm * 255))
        lx_short = int(round(lx_norm * 32767))
        ly_short = int(round(ly_norm * 32767))
        rx_short = int(round(rx_norm * 32767))
        ry_short = int(round(ry_norm * 32767))

        hw_state = (
            buttons_mask,
            lt_byte,
            rt_byte,
            lx_short,
            ly_short,
            rx_short,
            ry_short,
        )

        if self.gamepad is not None and hw_state != self._last_hw_state:
            changed_btns = buttons_mask ^ self._prev_buttons_mask
            if changed_btns:
                for mask_bit, xusb_btn in self._btn_table:
                    if changed_btns & mask_bit:
                        if buttons_mask & mask_bit:
                            self.gamepad.press_button(button=xusb_btn)
                        else:
                            self.gamepad.release_button(button=xusb_btn)
                self._prev_buttons_mask = buttons_mask

            self.gamepad.left_trigger(value=lt_byte)
            self.gamepad.right_trigger(value=rt_byte)
            self.gamepad.left_joystick(x_value=lx_short, y_value=ly_short)
            self.gamepad.right_joystick(x_value=rx_short, y_value=ry_short)
            self.gamepad.update()
            self._last_hw_state = hw_state

        self.keyboard.sync_keys(keys)
        self.is_neutral = (
            buttons_mask == 0
            and lt_byte == 0
            and rt_byte == 0
            and lx_short == 0
            and ly_short == 0
            and rx_short == 0
            and ry_short == 0
            and not keys
        )

    def apply_packet(self, roll: float, gas: int, brake: int) -> float:
        """Backwards-compatible helper for Phase 1/2 legacy format."""
        lt = 1000 if brake else 0
        rt = 1000 if gas else 0
        self.step_frame(
            roll=roll,
            buttons_mask=0,
            axes=(lt, rt, 0, 0, 0, 0),
            keys=(),
            gyro_mode="left_stick_x",
            dt=1.0 / 60.0,
        )
        return self.last_steer_out

    def reset(self) -> None:
        """Release all buttons, triggers, sticks, and keyboard keys."""
        self.smoothed_steer = 0.0
        self.last_steer_out = 0.0
        self.last_gas_out = 0.0
        self.last_brake_out = 0.0
        self.last_buttons_mask = 0
        self.keyboard.release_all()

        neutral_hw = (0, 0, 0, 0, 0, 0, 0)
        if self.gamepad is not None and self._last_hw_state != neutral_hw:
            try:
                self.gamepad.reset()
                self.gamepad.update()
            except Exception:
                pass
            self._prev_buttons_mask = 0
            self._last_hw_state = neutral_hw
        self.is_neutral = True

    def close(self) -> None:
        """Release virtual controller and keyboard keys cleanly."""
        self.reset()
        if self.gamepad is not None:
            try:
                del self.gamepad
            except Exception:
                pass
            self.gamepad = None
