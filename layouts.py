import copy
import json
import threading
from pathlib import Path

from paths import ensure_appdata_layouts

DEFAULT_LAYOUTS_DATA: dict = {
    "active": "Racing",
    "layouts": {
        "Racing": {
            "name": "Racing",
            "gyro": "left_stick_x",
            "elements": [
                {
                    "id": "race_brake",
                    "type": "slider",
                    "label": "BRAKE",
                    "target": "LT",
                    "x": 2,
                    "y": 16,
                    "w": 18,
                    "h": 80,
                    "hold": False,
                },
                {
                    "id": "race_gas",
                    "type": "slider",
                    "label": "GAS",
                    "target": "RT",
                    "x": 80,
                    "y": 16,
                    "w": 18,
                    "h": 80,
                    "hold": False,
                },
                {
                    "id": "race_nitro",
                    "type": "button",
                    "label": "NITRO",
                    "target": "A",
                    "x": 62,
                    "y": 58,
                    "w": 15,
                    "h": 36,
                    "toggle": False,
                },
                {
                    "id": "race_hbrake",
                    "type": "button",
                    "label": "HANDBRAKE",
                    "target": "RB",
                    "x": 23,
                    "y": 58,
                    "w": 15,
                    "h": 36,
                    "toggle": False,
                },
                {
                    "id": "race_lookback",
                    "type": "button",
                    "label": "LOOK BACK",
                    "target": "R3",
                    "x": 23,
                    "y": 36,
                    "w": 15,
                    "h": 18,
                    "toggle": False,
                },
                {
                    "id": "race_reset",
                    "type": "button",
                    "label": "RESET CAR",
                    "target": "Y",
                    "x": 62,
                    "y": 36,
                    "w": 15,
                    "h": 18,
                    "toggle": False,
                },
                {
                    "id": "race_cam",
                    "type": "button",
                    "label": "CAMERA",
                    "target": "BACK",
                    "x": 23,
                    "y": 16,
                    "w": 15,
                    "h": 16,
                    "toggle": False,
                },
                {
                    "id": "race_pause",
                    "type": "button",
                    "label": "PAUSE",
                    "target": "START",
                    "x": 62,
                    "y": 16,
                    "w": 15,
                    "h": 16,
                    "toggle": False,
                },
                {
                    "id": "race_cal",
                    "type": "calibrate",
                    "label": "CALIBRATE",
                    "target": "CALIBRATE",
                    "x": 42,
                    "y": 16,
                    "w": 16,
                    "h": 16,
                },
                {
                    "id": "race_y",
                    "type": "button",
                    "label": "Y",
                    "target": "Y",
                    "x": 46,
                    "y": 38,
                    "w": 8,
                    "h": 16,
                    "toggle": False,
                },
                {
                    "id": "race_x",
                    "type": "button",
                    "label": "X",
                    "target": "X",
                    "x": 40,
                    "y": 56,
                    "w": 8,
                    "h": 16,
                    "toggle": False,
                },
                {
                    "id": "race_b",
                    "type": "button",
                    "label": "B",
                    "target": "B",
                    "x": 52,
                    "y": 56,
                    "w": 8,
                    "h": 16,
                    "toggle": False,
                },
                {
                    "id": "race_a",
                    "type": "button",
                    "label": "A",
                    "target": "A",
                    "x": 46,
                    "y": 74,
                    "w": 8,
                    "h": 16,
                    "toggle": False,
                },
            ],
        },
        "Full Gamepad": {
            "name": "Full Gamepad",
            "gyro": "off",
            "elements": [
                {
                    "id": "gp_lt",
                    "type": "slider",
                    "label": "LT",
                    "target": "LT",
                    "x": 2,
                    "y": 14,
                    "w": 10,
                    "h": 42,
                    "hold": False,
                },
                {
                    "id": "gp_rt",
                    "type": "slider",
                    "label": "RT",
                    "target": "RT",
                    "x": 88,
                    "y": 14,
                    "w": 10,
                    "h": 42,
                    "hold": False,
                },
                {
                    "id": "gp_lb",
                    "type": "button",
                    "label": "LB",
                    "target": "LB",
                    "x": 14,
                    "y": 14,
                    "w": 16,
                    "h": 16,
                    "toggle": False,
                },
                {
                    "id": "gp_rb",
                    "type": "button",
                    "label": "RB",
                    "target": "RB",
                    "x": 70,
                    "y": 14,
                    "w": 16,
                    "h": 16,
                    "toggle": False,
                },
                {
                    "id": "gp_back",
                    "type": "button",
                    "label": "BACK",
                    "target": "BACK",
                    "x": 35,
                    "y": 14,
                    "w": 12,
                    "h": 15,
                    "toggle": False,
                },
                {
                    "id": "gp_start",
                    "type": "button",
                    "label": "START",
                    "target": "START",
                    "x": 53,
                    "y": 14,
                    "w": 12,
                    "h": 15,
                    "toggle": False,
                },
                {
                    "id": "gp_ls",
                    "type": "joystick",
                    "label": "L STICK",
                    "target": "left_stick",
                    "x": 4,
                    "y": 58,
                    "w": 24,
                    "h": 38,
                },
                {
                    "id": "gp_dpad",
                    "type": "dpad",
                    "label": "DPAD",
                    "target": "dpad",
                    "x": 30,
                    "y": 56,
                    "w": 20,
                    "h": 38,
                },
                {
                    "id": "gp_rs",
                    "type": "joystick",
                    "label": "R STICK",
                    "target": "right_stick",
                    "x": 52,
                    "y": 58,
                    "w": 24,
                    "h": 38,
                },
                {
                    "id": "gp_y",
                    "type": "button",
                    "label": "Y",
                    "target": "Y",
                    "x": 82,
                    "y": 56,
                    "w": 8,
                    "h": 14,
                    "toggle": False,
                },
                {
                    "id": "gp_x",
                    "type": "button",
                    "label": "X",
                    "target": "X",
                    "x": 76,
                    "y": 69,
                    "w": 8,
                    "h": 14,
                    "toggle": False,
                },
                {
                    "id": "gp_b",
                    "type": "button",
                    "label": "B",
                    "target": "B",
                    "x": 88,
                    "y": 69,
                    "w": 8,
                    "h": 14,
                    "toggle": False,
                },
                {
                    "id": "gp_a",
                    "type": "button",
                    "label": "A",
                    "target": "A",
                    "x": 82,
                    "y": 82,
                    "w": 8,
                    "h": 14,
                    "toggle": False,
                },
                {
                    "id": "gp_l3",
                    "type": "button",
                    "label": "L3",
                    "target": "L3",
                    "x": 16,
                    "y": 34,
                    "w": 12,
                    "h": 15,
                    "toggle": False,
                },
                {
                    "id": "gp_r3",
                    "type": "button",
                    "label": "R3",
                    "target": "R3",
                    "x": 72,
                    "y": 34,
                    "w": 12,
                    "h": 15,
                    "toggle": False,
                },
            ],
        },
        "Roblox": {
            "name": "Roblox",
            "gyro": "off",
            "elements": [
                {
                    "id": "rbx_move",
                    "type": "joystick",
                    "label": "MOVE (WASD)",
                    "target": "wasd",
                    "x": 4,
                    "y": 46,
                    "w": 26,
                    "h": 48,
                },
                {
                    "id": "rbx_cam",
                    "type": "joystick",
                    "label": "CAMERA (R-STICK)",
                    "target": "right_stick",
                    "x": 54,
                    "y": 48,
                    "w": 24,
                    "h": 46,
                },
                {
                    "id": "rbx_space",
                    "type": "button",
                    "label": "JUMP (SPACE)",
                    "target": "KEY_SPACE",
                    "x": 80,
                    "y": 66,
                    "w": 18,
                    "h": 28,
                    "toggle": False,
                },
                {
                    "id": "rbx_e",
                    "type": "button",
                    "label": "INTERACT (E)",
                    "target": "KEY_E",
                    "x": 80,
                    "y": 42,
                    "w": 18,
                    "h": 20,
                    "toggle": False,
                },
                {
                    "id": "rbx_f",
                    "type": "button",
                    "label": "ACTION (F)",
                    "target": "KEY_F",
                    "x": 80,
                    "y": 18,
                    "w": 18,
                    "h": 20,
                    "toggle": False,
                },
                {
                    "id": "rbx_shift",
                    "type": "toggle",
                    "label": "SHIFTLOCK",
                    "target": "KEY_SHIFT",
                    "x": 4,
                    "y": 18,
                    "w": 16,
                    "h": 20,
                    "toggle": True,
                },
                {
                    "id": "rbx_ctrl",
                    "type": "button",
                    "label": "CTRL",
                    "target": "KEY_CTRL",
                    "x": 22,
                    "y": 18,
                    "w": 14,
                    "h": 20,
                    "toggle": False,
                },
                {
                    "id": "rbx_chat",
                    "type": "button",
                    "label": "CHAT (/)",
                    "target": "KEY_SLASH",
                    "x": 38,
                    "y": 18,
                    "w": 14,
                    "h": 20,
                    "toggle": False,
                },
                {
                    "id": "rbx_esc",
                    "type": "button",
                    "label": "ESC",
                    "target": "KEY_ESC",
                    "x": 54,
                    "y": 18,
                    "w": 12,
                    "h": 20,
                    "toggle": False,
                },
            ],
        },
    },
}


class LayoutsManager:
    """Thread-safe manager for %APPDATA%\\GyroWheel\\layouts.json."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or ensure_appdata_layouts()
        self._lock = threading.Lock()
        self.data: dict = copy.deepcopy(DEFAULT_LAYOUTS_DATA)
        self.load()

    def load(self) -> dict:
        with self._lock:
            if not self.path.exists():
                self._write_locked()
                return copy.deepcopy(self.data)
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("layouts"), dict) and raw["layouts"]:
                    self.data = raw
                    if self.data.get("active") not in self.data["layouts"]:
                        self.data["active"] = next(iter(self.data["layouts"].keys()))
                else:
                    self.data = copy.deepcopy(DEFAULT_LAYOUTS_DATA)
                    self._write_locked()
            except Exception:
                self.data = copy.deepcopy(DEFAULT_LAYOUTS_DATA)
                self._write_locked()
            return copy.deepcopy(self.data)

    def _write_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass

    def get_all(self) -> dict:
        with self._lock:
            return copy.deepcopy(self.data)

    def save_all(self, new_data: dict) -> dict:
        with self._lock:
            if new_data.get("reset_presets"):
                self.data = copy.deepcopy(DEFAULT_LAYOUTS_DATA)
                self._write_locked()
                return copy.deepcopy(self.data)

            if isinstance(new_data, dict) and isinstance(new_data.get("layouts"), dict) and new_data["layouts"]:
                self.data = copy.deepcopy(new_data)
                if self.data.get("active") not in self.data["layouts"]:
                    self.data["active"] = next(iter(self.data["layouts"].keys()))
                self._write_locked()
            return copy.deepcopy(self.data)

    def set_active(self, layout_name: str) -> dict:
        with self._lock:
            if layout_name in self.data.get("layouts", {}):
                self.data["active"] = layout_name
                self._write_locked()
            return copy.deepcopy(self.data)

    def get_active_gyro_mode(self) -> str:
        with self._lock:
            active_name = self.data.get("active", "Racing")
            layout = self.data.get("layouts", {}).get(active_name, {})
            return str(layout.get("gyro", "left_stick_x"))

    def get_layout_names(self) -> list[str]:
        with self._lock:
            return list(self.data.get("layouts", {}).keys())

    def get_active_name(self) -> str:
        with self._lock:
            return str(self.data.get("active", "Racing"))
