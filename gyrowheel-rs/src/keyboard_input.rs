use std::collections::HashSet;
use std::mem::size_of;

use windows_sys::Win32::UI::Input::KeyboardAndMouse::{
    SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT, KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP,
    KEYEVENTF_SCANCODE,
};

/// Hardware Set-1 scan codes: (scancode, is_extended)
pub fn lookup_scancode(name: &str) -> Option<(u16, bool)> {
    match name {
        // Letters A-Z
        "KEY_A" => Some((0x1E, false)),
        "KEY_B" => Some((0x30, false)),
        "KEY_C" => Some((0x2E, false)),
        "KEY_D" => Some((0x20, false)),
        "KEY_E" => Some((0x12, false)),
        "KEY_F" => Some((0x21, false)),
        "KEY_G" => Some((0x22, false)),
        "KEY_H" => Some((0x23, false)),
        "KEY_I" => Some((0x17, false)),
        "KEY_J" => Some((0x24, false)),
        "KEY_K" => Some((0x25, false)),
        "KEY_L" => Some((0x26, false)),
        "KEY_M" => Some((0x32, false)),
        "KEY_N" => Some((0x31, false)),
        "KEY_O" => Some((0x18, false)),
        "KEY_P" => Some((0x19, false)),
        "KEY_Q" => Some((0x10, false)),
        "KEY_R" => Some((0x13, false)),
        "KEY_S" => Some((0x1F, false)),
        "KEY_T" => Some((0x14, false)),
        "KEY_U" => Some((0x16, false)),
        "KEY_V" => Some((0x2F, false)),
        "KEY_W" => Some((0x11, false)),
        "KEY_X" => Some((0x2D, false)),
        "KEY_Y" => Some((0x15, false)),
        "KEY_Z" => Some((0x2C, false)),
        // Digits 0-9
        "KEY_1" => Some((0x02, false)),
        "KEY_2" => Some((0x03, false)),
        "KEY_3" => Some((0x04, false)),
        "KEY_4" => Some((0x05, false)),
        "KEY_5" => Some((0x06, false)),
        "KEY_6" => Some((0x07, false)),
        "KEY_7" => Some((0x08, false)),
        "KEY_8" => Some((0x09, false)),
        "KEY_9" => Some((0x0A, false)),
        "KEY_0" => Some((0x0B, false)),
        // Special & Modifiers
        "KEY_SPACE" => Some((0x39, false)),
        "KEY_SHIFT" => Some((0x2A, false)),
        "KEY_CTRL" => Some((0x1D, false)),
        "KEY_ALT" => Some((0x38, false)),
        "KEY_ENTER" => Some((0x1C, false)),
        "KEY_ESC" => Some((0x01, false)),
        "KEY_TAB" => Some((0x0F, false)),
        "KEY_SLASH" => Some((0x35, false)),
        "KEY_BACKSPACE" => Some((0x0E, false)),
        // Arrow keys (extended)
        "KEY_UP" => Some((0x48, true)),
        "KEY_DOWN" => Some((0x50, true)),
        "KEY_LEFT" => Some((0x4B, true)),
        "KEY_RIGHT" => Some((0x4D, true)),
        // Function keys F1-F12
        "KEY_F1" => Some((0x3B, false)),
        "KEY_F2" => Some((0x3C, false)),
        "KEY_F3" => Some((0x3D, false)),
        "KEY_F4" => Some((0x3E, false)),
        "KEY_F5" => Some((0x3F, false)),
        "KEY_F6" => Some((0x40, false)),
        "KEY_F7" => Some((0x41, false)),
        "KEY_F8" => Some((0x42, false)),
        "KEY_F9" => Some((0x43, false)),
        "KEY_F10" => Some((0x44, false)),
        "KEY_F11" => Some((0x57, false)),
        "KEY_F12" => Some((0x58, false)),
        _ => None,
    }
}

fn send_scancode_events(events: &[(u16, bool, bool)]) {
    if events.is_empty() {
        return;
    }
    let mut inputs: Vec<INPUT> = Vec::with_capacity(events.len());
    for &(scancode, is_ext, is_up) in events {
        let mut flags = KEYEVENTF_SCANCODE;
        if is_ext {
            flags |= KEYEVENTF_EXTENDEDKEY;
        }
        if is_up {
            flags |= KEYEVENTF_KEYUP;
        }
        inputs.push(INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: 0,
                    wScan: scancode,
                    dwFlags: flags,
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        });
    }
    unsafe {
        SendInput(
            inputs.len() as u32,
            inputs.as_ptr(),
            size_of::<INPUT>() as i32,
        );
    }
}

/// Diff-based keyboard driver ensuring keys are only pressed/released on state change and never stick.
pub struct KeyboardDriver {
    pressed: HashSet<String>,
}

impl KeyboardDriver {
    pub fn new() -> Self {
        Self {
            pressed: HashSet::new(),
        }
    }

    pub fn sync_keys(&mut self, desired_keys: &[String]) {
        let desired: HashSet<String> = desired_keys
            .iter()
            .filter(|k| lookup_scancode(k.as_str()).is_some())
            .cloned()
            .collect();

        if desired == self.pressed {
            return;
        }

        let mut events = Vec::new();

        for key_name in self.pressed.difference(&desired) {
            if let Some((sc, ext)) = lookup_scancode(key_name) {
                events.push((sc, ext, true));
            }
        }
        for key_name in desired.difference(&self.pressed) {
            if let Some((sc, ext)) = lookup_scancode(key_name) {
                events.push((sc, ext, false));
            }
        }

        self.pressed = desired;
        send_scancode_events(&events);
    }

    pub fn release_all(&mut self) {
        if self.pressed.is_empty() {
            return;
        }
        let mut events = Vec::with_capacity(self.pressed.len());
        for key_name in self.pressed.drain() {
            if let Some((sc, ext)) = lookup_scancode(&key_name) {
                events.push((sc, ext, true));
            }
        }
        send_scancode_events(&events);
    }
}
