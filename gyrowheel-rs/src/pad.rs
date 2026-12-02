use std::fs;
use std::path::PathBuf;
use std::sync::{Arc, RwLock};
use std::time::{Duration, Instant, SystemTime};

use serde::{Deserialize, Serialize};
use vigem_client::{Client, TargetId, XButtons, XGamepad, Xbox360Wired};
use windows_sys::Win32::Media::{timeBeginPeriod, timeEndPeriod};

use crate::keyboard_input::KeyboardDriver;
use crate::paths::settings_path;

pub const VIGEM_DOWNLOAD_URL: &str = "https://github.com/nefarius/ViGEmBus/releases/latest";

// Bitmask positions for protocol field "b"
pub const BTN_A: u32 = 1 << 0;
pub const BTN_B: u32 = 1 << 1;
pub const BTN_X: u32 = 1 << 2;
pub const BTN_Y: u32 = 1 << 3;
pub const BTN_LB: u32 = 1 << 4;
pub const BTN_RB: u32 = 1 << 5;
pub const BTN_BACK: u32 = 1 << 6;
pub const BTN_START: u32 = 1 << 7;
pub const BTN_L3: u32 = 1 << 8;
pub const BTN_R3: u32 = 1 << 9;
pub const BTN_DPAD_UP: u32 = 1 << 10;
pub const BTN_DPAD_DOWN: u32 = 1 << 11;
pub const BTN_DPAD_LEFT: u32 = 1 << 12;
pub const BTN_DPAD_RIGHT: u32 = 1 << 13;
pub const BTN_GUIDE: u32 = 1 << 14;

pub fn enable_high_res_timer() {
    unsafe {
        timeBeginPeriod(1);
    }
}

pub fn disable_high_res_timer() {
    unsafe {
        timeEndPeriod(1);
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Settings {
    #[serde(default = "default_max_angle")]
    pub max_angle: f64,
    #[serde(default = "default_deadzone")]
    pub deadzone: f64,
    #[serde(default = "default_smoothing")]
    pub smoothing: f64,
    #[serde(default)]
    pub invert: bool,
    #[serde(default)]
    pub center_offset: f64,
}

fn default_max_angle() -> f64 {
    25.0
}
fn default_deadzone() -> f64 {
    1.0
}
fn default_smoothing() -> f64 {
    0.55
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            max_angle: 25.0,
            deadzone: 1.0,
            smoothing: 0.55,
            invert: false,
            center_offset: 0.0,
        }
    }
}

struct SettingsInner {
    data: Settings,
    last_mtime: Option<SystemTime>,
    last_check: Instant,
}

/// Manages `settings.json` in `%APPDATA%\GyroWheel`.
/// Loads once and checks disk mtime at most every 2 seconds (never per packet).
pub struct SettingsManager {
    path: PathBuf,
    inner: RwLock<SettingsInner>,
}

impl SettingsManager {
    const MTIME_CHECK_INTERVAL: Duration = Duration::from_secs(2);

    pub fn new() -> Self {
        let path = settings_path();
        let mgr = Self {
            path,
            inner: RwLock::new(SettingsInner {
                data: Settings::default(),
                last_mtime: None,
                last_check: Instant::now() - Self::MTIME_CHECK_INTERVAL,
            }),
        };
        mgr.reload_if_changed(true);
        mgr
    }

    fn write_locked(&self, inner: &mut SettingsInner) {
        if let Some(parent) = self.path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        if let Ok(json) = serde_json::to_string_pretty(&inner.data) {
            if fs::write(&self.path, format!("{json}\n")).is_ok() {
                inner.last_mtime = fs::metadata(&self.path).and_then(|m| m.modified()).ok();
                inner.last_check = Instant::now();
            }
        }
    }

    pub fn reload_if_changed(&self, force: bool) {
        if !force {
            let guard = self.inner.read().unwrap();
            if guard.last_check.elapsed() < Self::MTIME_CHECK_INTERVAL {
                return;
            }
        }
        let mut inner = self.inner.write().unwrap();
        inner.last_check = Instant::now();
        if !self.path.exists() {
            self.write_locked(&mut inner);
            return;
        }
        if let Ok(mtime) = fs::metadata(&self.path).and_then(|m| m.modified()) {
            if inner.last_mtime != Some(mtime) {
                if let Ok(text) = fs::read_to_string(&self.path) {
                    if let Ok(mut parsed) = serde_json::from_str::<Settings>(&text) {
                        parsed.max_angle = parsed.max_angle.max(1.0);
                        parsed.deadzone = parsed.deadzone.max(0.0);
                        parsed.smoothing = parsed.smoothing.clamp(0.0, 0.99);
                        inner.data = parsed;
                        inner.last_mtime = Some(mtime);
                    }
                }
            }
        }
    }

    pub fn update_values(
        &self,
        max_angle: Option<f64>,
        deadzone: Option<f64>,
        smoothing: Option<f64>,
        invert: Option<bool>,
        center_offset: Option<f64>,
    ) {
        let mut inner = self.inner.write().unwrap();
        if let Some(v) = max_angle {
            inner.data.max_angle = (v.clamp(5.0, 90.0) * 10.0).round() / 10.0;
        }
        if let Some(v) = deadzone {
            inner.data.deadzone = (v.clamp(0.0, 10.0) * 10.0).round() / 10.0;
        }
        if let Some(v) = smoothing {
            inner.data.smoothing = (v.clamp(0.05, 1.0) * 100.0).round() / 100.0;
        }
        if let Some(v) = invert {
            inner.data.invert = v;
        }
        if let Some(v) = center_offset {
            inner.data.center_offset = (v * 1000.0).round() / 1000.0;
        }
        self.write_locked(&mut inner);
    }

    pub fn reset_defaults(&self) -> Settings {
        let mut inner = self.inner.write().unwrap();
        inner.data = Settings::default();
        self.write_locked(&mut inner);
        inner.data.clone()
    }

    pub fn snapshot(&self) -> Settings {
        self.inner.read().unwrap().data.clone()
    }

    pub fn center_offset(&self) -> f64 {
        self.inner.read().unwrap().data.center_offset
    }

    pub fn set_center_offset(&self, val: f64) {
        self.update_values(None, None, None, None, Some(val));
    }
}

fn map_buttons_mask(mask: u32) -> XButtons {
    let mut raw: u16 = 0;
    if mask & BTN_A != 0 {
        raw |= XButtons::A;
    }
    if mask & BTN_B != 0 {
        raw |= XButtons::B;
    }
    if mask & BTN_X != 0 {
        raw |= XButtons::X;
    }
    if mask & BTN_Y != 0 {
        raw |= XButtons::Y;
    }
    if mask & BTN_LB != 0 {
        raw |= XButtons::LB;
    }
    if mask & BTN_RB != 0 {
        raw |= XButtons::RB;
    }
    if mask & BTN_BACK != 0 {
        raw |= XButtons::BACK;
    }
    if mask & BTN_START != 0 {
        raw |= XButtons::START;
    }
    if mask & BTN_L3 != 0 {
        raw |= XButtons::LTHUMB;
    }
    if mask & BTN_R3 != 0 {
        raw |= XButtons::RTHUMB;
    }
    if mask & BTN_DPAD_UP != 0 {
        raw |= XButtons::UP;
    }
    if mask & BTN_DPAD_DOWN != 0 {
        raw |= XButtons::DOWN;
    }
    if mask & BTN_DPAD_LEFT != 0 {
        raw |= XButtons::LEFT;
    }
    if mask & BTN_DPAD_RIGHT != 0 {
        raw |= XButtons::RIGHT;
    }
    if mask & BTN_GUIDE != 0 {
        raw |= XButtons::GUIDE;
    }
    XButtons { raw }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct HwState {
    buttons: u32,
    lt: u8,
    rt: u8,
    lx: i16,
    ly: i16,
    rx: i16,
    ry: i16,
}

impl Default for HwState {
    fn default() -> Self {
        Self {
            buttons: 0,
            lt: 0,
            rt: 0,
            lx: 0,
            ly: 0,
            rx: 0,
            ry: 0,
        }
    }
}

/// Virtual Xbox 360 controller + Keyboard driver + dt-aware steering math processor.
/// Only submits ViGEmBus updates when quantized hardware state actually changes.
pub struct WheelPad {
    pub settings: Arc<SettingsManager>,
    gamepad: Option<Xbox360Wired<Client>>,
    keyboard: KeyboardDriver,

    pub last_raw_roll: f64,
    pub smoothed_steer: f64,
    pub last_steer_out: f64,
    pub last_gas_out: f64,
    pub last_brake_out: f64,
    pub last_buttons_mask: u32,
    pub is_neutral: bool,

    last_hw_state: Option<HwState>,
}

impl WheelPad {
    pub fn new(settings: Arc<SettingsManager>) -> Result<Self, String> {
        let client = Client::connect().map_err(|e| format!("ViGEmBus connect failed: {e}"))?;
        let mut target = Xbox360Wired::new(client, TargetId::XBOX360_WIRED);
        target
            .plugin()
            .map_err(|e| format!("ViGEmBus plugin failed: {e}"))?;
        target
            .wait_ready()
            .map_err(|e| format!("ViGEmBus wait_ready failed: {e}"))?;

        let mut pad = Self {
            settings,
            gamepad: Some(target),
            keyboard: KeyboardDriver::new(),
            last_raw_roll: 0.0,
            smoothed_steer: 0.0,
            last_steer_out: 0.0,
            last_gas_out: 0.0,
            last_brake_out: 0.0,
            last_buttons_mask: 0,
            is_neutral: true,
            last_hw_state: None,
        };
        pad.reset();
        Ok(pad)
    }

    pub fn calibrate(&mut self) -> f64 {
        let offset = self.last_raw_roll;
        self.settings.set_center_offset(offset);
        self.smoothed_steer = 0.0;
        self.last_steer_out = 0.0;
        offset
    }

    pub fn compute_gyro_steer(&mut self, roll: f64, dt: f64) -> f64 {
        self.last_raw_roll = roll;
        let cfg = self.settings.snapshot();

        // 1. Calibration offset
        let mut angle = self.last_raw_roll - cfg.center_offset;

        // 2. Invert flag
        if cfg.invert {
            angle = -angle;
        }

        // 3. Deadzone and normalization to [-1.0, 1.0]
        let dz = cfg.deadzone;
        let max_ang = cfg.max_angle.max(dz + 0.1);
        let abs_angle = angle.abs();
        let target_steer = if abs_angle <= dz {
            0.0
        } else {
            let sign = if angle > 0.0 { 1.0 } else { -1.0 };
            let norm = (abs_angle - dz) / (max_ang - dz);
            sign * norm.min(1.0)
        };

        // 4. Time-based (dt-aware) exponential smoothing normalized to 60 Hz reference step
        let s = cfg.smoothing;
        if s <= 0.001 {
            self.smoothed_steer = target_steer;
        } else {
            let clamped_dt = dt.clamp(0.001, 0.1);
            let retention = s.powf(clamped_dt * 60.0);
            self.smoothed_steer = retention * self.smoothed_steer + (1.0 - retention) * target_steer;
            if self.smoothed_steer.abs() < 1e-4 && target_steer == 0.0 {
                self.smoothed_steer = 0.0;
            }
        }

        let steer_out = self.smoothed_steer.clamp(-1.0, 1.0);
        self.last_steer_out = steer_out;
        steer_out
    }

    pub fn step_frame(
        &mut self,
        roll: f64,
        buttons_mask: u32,
        axes: [i32; 6],
        keys: &[String],
        gyro_mode: &str,
        dt: f64,
    ) {
        self.settings.reload_if_changed(false);

        let steer_out = self.compute_gyro_steer(roll, dt);

        let lt_norm = (axes[0] as f64 / 1000.0).clamp(0.0, 1.0);
        let rt_norm = (axes[1] as f64 / 1000.0).clamp(0.0, 1.0);
        let mut lx_norm = (axes[2] as f64 / 1000.0).clamp(-1.0, 1.0);
        let ly_norm = (axes[3] as f64 / 1000.0).clamp(-1.0, 1.0);
        let mut rx_norm = (axes[4] as f64 / 1000.0).clamp(-1.0, 1.0);
        let ry_norm = (axes[5] as f64 / 1000.0).clamp(-1.0, 1.0);

        if gyro_mode == "left_stick_x" {
            lx_norm = (lx_norm + steer_out).clamp(-1.0, 1.0);
        } else if gyro_mode == "right_stick_x" {
            rx_norm = (rx_norm + steer_out).clamp(-1.0, 1.0);
        }

        self.last_brake_out = lt_norm;
        self.last_gas_out = rt_norm;
        self.last_buttons_mask = buttons_mask;

        let lt_byte = (lt_norm * 255.0).round() as u8;
        let rt_byte = (rt_norm * 255.0).round() as u8;
        let lx_short = (lx_norm * 32767.0).round() as i16;
        let ly_short = (ly_norm * 32767.0).round() as i16;
        let rx_short = (rx_norm * 32767.0).round() as i16;
        let ry_short = (ry_norm * 32767.0).round() as i16;

        let hw = HwState {
            buttons: buttons_mask,
            lt: lt_byte,
            rt: rt_byte,
            lx: lx_short,
            ly: ly_short,
            rx: rx_short,
            ry: ry_short,
        };

        if self.last_hw_state != Some(hw) {
            if let Some(gp) = self.gamepad.as_mut() {
                let report = XGamepad {
                    buttons: map_buttons_mask(buttons_mask),
                    left_trigger: lt_byte,
                    right_trigger: rt_byte,
                    thumb_lx: lx_short,
                    thumb_ly: ly_short,
                    thumb_rx: rx_short,
                    thumb_ry: ry_short,
                };
                let _ = gp.update(&report);
                self.last_hw_state = Some(hw);
            }
        }

        self.keyboard.sync_keys(keys);
        self.is_neutral = buttons_mask == 0
            && lt_byte == 0
            && rt_byte == 0
            && lx_short == 0
            && ly_short == 0
            && rx_short == 0
            && ry_short == 0
            && keys.is_empty();
    }

    pub fn reset(&mut self) {
        self.smoothed_steer = 0.0;
        self.last_steer_out = 0.0;
        self.last_gas_out = 0.0;
        self.last_brake_out = 0.0;
        self.last_buttons_mask = 0;
        self.keyboard.release_all();

        let neutral = HwState::default();
        if self.last_hw_state != Some(neutral) {
            if let Some(gp) = self.gamepad.as_mut() {
                let _ = gp.update(&XGamepad::default());
            }
            self.last_hw_state = Some(neutral);
        }
        self.is_neutral = true;
    }

    pub fn close(&mut self) {
        self.reset();
        self.gamepad = None;
    }
}
