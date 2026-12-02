use std::env;
use std::fs;
use std::path::PathBuf;

pub const APP_NAME: &str = "GyroWheel";

/// Embedded PNG icon bytes from the workspace root.
pub const ICON_PNG_BYTES: &[u8] = include_bytes!("../../gyrowheel.png");

/// Return writable `%APPDATA%\GyroWheel` directory for cert.pem, key.pem, settings.json, and layouts.json.
pub fn get_appdata_dir() -> PathBuf {
    let base = if let Ok(appdata) = env::var("APPDATA") {
        PathBuf::from(appdata).join(APP_NAME)
    } else if let Ok(profile) = env::var("USERPROFILE") {
        PathBuf::from(profile)
            .join("AppData")
            .join("Roaming")
            .join(APP_NAME)
    } else {
        PathBuf::from(".")
    };
    let _ = fs::create_dir_all(&base);
    base
}

pub fn settings_path() -> PathBuf {
    get_appdata_dir().join("settings.json")
}

pub fn layouts_path() -> PathBuf {
    get_appdata_dir().join("layouts.json")
}

pub fn cert_path() -> PathBuf {
    get_appdata_dir().join("cert.pem")
}

pub fn key_path() -> PathBuf {
    get_appdata_dir().join("key.pem")
}

pub fn cert_ip_path() -> PathBuf {
    get_appdata_dir().join("cert_ip.txt")
}

/// Decode the embedded steering wheel PNG into (rgba_bytes, width, height).
pub fn load_icon_rgba() -> Option<(Vec<u8>, u32, u32)> {
    let img = image::load_from_memory(ICON_PNG_BYTES).ok()?.to_rgba8();
    let (w, h) = img.dimensions();
    Some((img.into_raw(), w, h))
}
