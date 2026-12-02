import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

ULONG_PTR = wintypes.WPARAM


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_u", _INPUT_UNION),
    ]


# Hardware Set-1 scan codes: (scancode, is_extended)
SCANCODE_MAP: dict[str, tuple[int, bool]] = {
    # Letters A-Z
    "KEY_A": (0x1E, False),
    "KEY_B": (0x30, False),
    "KEY_C": (0x2E, False),
    "KEY_D": (0x20, False),
    "KEY_E": (0x12, False),
    "KEY_F": (0x21, False),
    "KEY_G": (0x22, False),
    "KEY_H": (0x23, False),
    "KEY_I": (0x17, False),
    "KEY_J": (0x24, False),
    "KEY_K": (0x25, False),
    "KEY_L": (0x26, False),
    "KEY_M": (0x32, False),
    "KEY_N": (0x31, False),
    "KEY_O": (0x18, False),
    "KEY_P": (0x19, False),
    "KEY_Q": (0x10, False),
    "KEY_R": (0x13, False),
    "KEY_S": (0x1F, False),
    "KEY_T": (0x14, False),
    "KEY_U": (0x16, False),
    "KEY_V": (0x2F, False),
    "KEY_W": (0x11, False),
    "KEY_X": (0x2D, False),
    "KEY_Y": (0x15, False),
    "KEY_Z": (0x2C, False),
    # Digits 0-9
    "KEY_1": (0x02, False),
    "KEY_2": (0x03, False),
    "KEY_3": (0x04, False),
    "KEY_4": (0x05, False),
    "KEY_5": (0x06, False),
    "KEY_6": (0x07, False),
    "KEY_7": (0x08, False),
    "KEY_8": (0x09, False),
    "KEY_9": (0x0A, False),
    "KEY_0": (0x0B, False),
    # Special & Modifiers
    "KEY_SPACE": (0x39, False),
    "KEY_SHIFT": (0x2A, False),
    "KEY_CTRL": (0x1D, False),
    "KEY_ALT": (0x38, False),
    "KEY_ENTER": (0x1C, False),
    "KEY_ESC": (0x01, False),
    "KEY_TAB": (0x0F, False),
    "KEY_SLASH": (0x35, False),
    "KEY_BACKSPACE": (0x0E, False),
    # Arrow keys (extended)
    "KEY_UP": (0x48, True),
    "KEY_DOWN": (0x50, True),
    "KEY_LEFT": (0x4B, True),
    "KEY_RIGHT": (0x4D, True),
    # Function keys F1-F12
    "KEY_F1": (0x3B, False),
    "KEY_F2": (0x3C, False),
    "KEY_F3": (0x3D, False),
    "KEY_F4": (0x3E, False),
    "KEY_F5": (0x3F, False),
    "KEY_F6": (0x40, False),
    "KEY_F7": (0x41, False),
    "KEY_F8": (0x42, False),
    "KEY_F9": (0x43, False),
    "KEY_F10": (0x44, False),
    "KEY_F11": (0x57, False),
    "KEY_F12": (0x58, False),
}


def _send_scancode_events(events: list[tuple[int, bool, bool]]) -> None:
    """Send a batch of (scancode, is_extended, is_keyup) keyboard events via SendInput."""
    if not events:
        return
    n = len(events)
    inputs = (INPUT * n)()
    for i, (scancode, is_ext, is_up) in enumerate(events):
        flags = KEYEVENTF_SCANCODE
        if is_ext:
            flags |= KEYEVENTF_EXTENDEDKEY
        if is_up:
            flags |= KEYEVENTF_KEYUP
        inputs[i].type = INPUT_KEYBOARD
        inputs[i].ki = KEYBDINPUT(
            wVk=0,
            wScan=scancode,
            dwFlags=flags,
            time=0,
            dwExtraInfo=0,
        )
    user32.SendInput(n, ctypes.byref(inputs), ctypes.sizeof(INPUT))


class KeyboardDriver:
    """Diff-based keyboard driver ensuring keys are only pressed/released on state change and never stick."""

    def __init__(self) -> None:
        self._pressed: set[str] = set()

    def sync_keys(self, desired_keys: tuple[str, ...] | set[str]) -> None:
        desired = {k for k in desired_keys if k in SCANCODE_MAP}
        if desired == self._pressed:
            return

        to_release = self._pressed - desired
        to_press = desired - self._pressed
        events: list[tuple[int, bool, bool]] = []

        for key_name in to_release:
            sc, ext = SCANCODE_MAP[key_name]
            events.append((sc, ext, True))

        for key_name in to_press:
            sc, ext = SCANCODE_MAP[key_name]
            events.append((sc, ext, False))

        self._pressed = desired
        _send_scancode_events(events)

    def release_all(self) -> None:
        if not self._pressed:
            return
        events: list[tuple[int, bool, bool]] = []
        for key_name in self._pressed:
            if key_name in SCANCODE_MAP:
                sc, ext = SCANCODE_MAP[key_name]
                events.append((sc, ext, True))
        self._pressed.clear()
        _send_scancode_events(events)
