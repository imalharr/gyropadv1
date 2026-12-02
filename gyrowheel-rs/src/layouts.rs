use std::fs;
use std::path::PathBuf;
use std::sync::RwLock;

use serde_json::Value;

use crate::paths::layouts_path;

/// Embedded default layouts JSON (Racing, Full Gamepad, Roblox).
const DEFAULT_LAYOUTS_JSON: &str = include_str!("../../layouts.json");

fn default_layouts_value() -> Value {
    serde_json::from_str(DEFAULT_LAYOUTS_JSON).expect("Embedded layouts.json must be valid JSON")
}

/// Thread-safe manager for `%APPDATA%\GyroWheel\layouts.json`.
pub struct LayoutsManager {
    path: PathBuf,
    data: RwLock<Value>,
}

impl LayoutsManager {
    pub fn new() -> Self {
        let path = layouts_path();
        let mgr = Self {
            path,
            data: RwLock::new(default_layouts_value()),
        };
        mgr.load();
        mgr
    }

    fn write_value(&self, val: &Value) {
        if let Some(parent) = self.path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        if let Ok(text) = serde_json::to_string_pretty(val) {
            let _ = fs::write(&self.path, format!("{text}\n"));
        }
    }

    pub fn load(&self) -> Value {
        let mut guard = self.data.write().unwrap();
        if !self.path.exists() {
            self.write_value(&guard);
            return guard.clone();
        }
        if let Ok(raw_str) = fs::read_to_string(&self.path) {
            if let Ok(mut raw) = serde_json::from_str::<Value>(&raw_str) {
                let valid = raw
                    .get("layouts")
                    .and_then(|v| v.as_object())
                    .map(|m| !m.is_empty())
                    .unwrap_or(false);
                if valid {
                    let active_ok = raw
                        .get("active")
                        .and_then(|v| v.as_str())
                        .map(|a| {
                            raw.get("layouts")
                                .and_then(|l| l.as_object())
                                .map(|m| m.contains_key(a))
                                .unwrap_or(false)
                        })
                        .unwrap_or(false);
                    if !active_ok {
                        if let Some(first_key) = raw
                            .get("layouts")
                            .and_then(|l| l.as_object())
                            .and_then(|m| m.keys().next())
                            .cloned()
                        {
                            raw["active"] = Value::String(first_key);
                        }
                    }
                    *guard = raw;
                    return guard.clone();
                }
            }
        }
        *guard = default_layouts_value();
        self.write_value(&guard);
        guard.clone()
    }

    pub fn get_all(&self) -> Value {
        self.data.read().unwrap().clone()
    }

    pub fn save_all(&self, new_data: Value) -> Value {
        let mut guard = self.data.write().unwrap();
        if new_data
            .get("reset_presets")
            .and_then(|v| v.as_bool())
            .unwrap_or(false)
        {
            *guard = default_layouts_value();
            self.write_value(&guard);
            return guard.clone();
        }

        let valid = new_data
            .get("layouts")
            .and_then(|v| v.as_object())
            .map(|m| !m.is_empty())
            .unwrap_or(false);
        if valid {
            let mut val = new_data;
            let active_ok = val
                .get("active")
                .and_then(|v| v.as_str())
                .map(|a| {
                    val.get("layouts")
                        .and_then(|l| l.as_object())
                        .map(|m| m.contains_key(a))
                        .unwrap_or(false)
                })
                .unwrap_or(false);
            if !active_ok {
                if let Some(first_key) = val
                    .get("layouts")
                    .and_then(|l| l.as_object())
                    .and_then(|m| m.keys().next())
                    .cloned()
                {
                    val["active"] = Value::String(first_key);
                }
            }
            *guard = val;
            self.write_value(&guard);
        }
        guard.clone()
    }

    pub fn set_active(&self, layout_name: &str) -> Value {
        let mut guard = self.data.write().unwrap();
        let exists = guard
            .get("layouts")
            .and_then(|l| l.as_object())
            .map(|m| m.contains_key(layout_name))
            .unwrap_or(false);
        if exists {
            guard["active"] = Value::String(layout_name.to_string());
            self.write_value(&guard);
        }
        guard.clone()
    }

    pub fn get_active_gyro_mode(&self) -> String {
        let guard = self.data.read().unwrap();
        let active = guard
            .get("active")
            .and_then(|v| v.as_str())
            .unwrap_or("Racing");
        guard
            .get("layouts")
            .and_then(|l| l.get(active))
            .and_then(|lay| lay.get("gyro"))
            .and_then(|g| g.as_str())
            .unwrap_or("left_stick_x")
            .to_string()
    }

    pub fn get_layout_names(&self) -> Vec<String> {
        let guard = self.data.read().unwrap();
        guard
            .get("layouts")
            .and_then(|l| l.as_object())
            .map(|m| m.keys().cloned().collect())
            .unwrap_or_default()
    }

    pub fn get_active_name(&self) -> String {
        let guard = self.data.read().unwrap();
        guard
            .get("active")
            .and_then(|v| v.as_str())
            .unwrap_or("Racing")
            .to_string()
    }
}
