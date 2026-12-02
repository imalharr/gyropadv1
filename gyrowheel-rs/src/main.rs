#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod certgen;
mod gui;
mod keyboard_input;
mod layouts;
mod pad;
mod paths;
mod server;

use std::env;
use std::io::{self, Read};
use std::ptr::null_mut;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;

use eframe::egui;
use qrcode::render::unicode;
use qrcode::QrCode;
use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE, WAIT_OBJECT_0};
use windows_sys::Win32::System::Console::{AttachConsole, ATTACH_PARENT_PROCESS};
use windows_sys::Win32::System::Threading::{
    CreateEventW, CreateMutexW, SetEvent, WaitForSingleObject,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    FindWindowW, SetForegroundWindow, ShowWindow, SW_RESTORE,
};

use crate::gui::{GyroWheelApp, WINDOW_HEIGHT, WINDOW_TITLE, WINDOW_WIDTH};
use crate::paths::load_icon_rgba;
use crate::server::{GyroWheelController, DEFAULT_PORT, FIREWALL_CMD};

fn to_wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

struct SingleInstanceGuard {
    mutex: HANDLE,
    show_event: HANDLE,
}

impl Drop for SingleInstanceGuard {
    fn drop(&mut self) {
        unsafe {
            if !self.show_event.is_null() {
                CloseHandle(self.show_event);
            }
            if !self.mutex.is_null() {
                CloseHandle(self.mutex);
            }
        }
    }
}

fn acquire_single_instance() -> Option<SingleInstanceGuard> {
    let mutex_name = to_wide("Global\\GyroWheel_SingleInstance_Mutex_v1");
    let event_name = to_wide("Global\\GyroWheel_ShowWindow_Event_v1");
    let title_w = to_wide(WINDOW_TITLE);

    unsafe {
        let mutex = CreateMutexW(null_mut(), 0, mutex_name.as_ptr());
        let last_err = GetLastError();
        let show_event = CreateEventW(null_mut(), 0, 0, event_name.as_ptr());

        if last_err == ERROR_ALREADY_EXISTS {
            if !show_event.is_null() {
                SetEvent(show_event);
                CloseHandle(show_event);
            }
            let hwnd = FindWindowW(null_mut(), title_w.as_ptr());
            if !hwnd.is_null() {
                ShowWindow(hwnd, SW_RESTORE);
                SetForegroundWindow(hwnd);
            }
            if !mutex.is_null() {
                CloseHandle(mutex);
            }
            return None;
        }

        Some(SingleInstanceGuard { mutex, show_event })
    }
}

fn print_banner(url: &str) {
    let qr_str = QrCode::new(url.as_bytes())
        .map(|code| {
            code.render::<unicode::Dense1x2>()
                .dark_color(unicode::Dense1x2::Light)
                .light_color(unicode::Dense1x2::Dark)
                .quiet_zone(true)
                .build()
        })
        .unwrap_or_default();

    println!("\n{}", "=".repeat(60));
    println!("  GyroWheel (Rust Console Mode) - Virtual Xbox 360 Steering Wheel");
    println!("{}", "=".repeat(60));
    println!("\n  Phone URL: {url}\n");
    println!("{qr_str}");
    println!("  1. Connect your Android phone to the same Wi-Fi / LAN.");
    println!("  2. Scan the QR code above or open the URL in Chrome.");
    println!("  3. Accept the self-signed HTTPS warning once ('Advanced -> Proceed').");
    println!("  4. Rotate phone to landscape and tap the screen to start.");
    println!("\n  If the page cannot load on your phone (port 8000 blocked),");
    println!("  run this in an Administrator PowerShell:");
    println!("    {FIREWALL_CMD}");
    println!("\n  Console Keys:  [c + Enter] Calibrate Center    [q + Enter] Quit");
    println!("{}\n", "=".repeat(60));
}

fn run_console_mode(port: u16) {
    unsafe {
        AttachConsole(ATTACH_PARENT_PROCESS);
    }

    let controller = GyroWheelController::new(port);
    if !controller.start() {
        let state = controller.get_state();
        eprintln!("[main] Failed to start server: {}", state.error_message);
        std::process::exit(1);
    }

    print_banner(&controller.url());

    let stdin = io::stdin();
    let mut buf = [0u8; 1];
    while stdin.lock().read(&mut buf).unwrap_or(0) > 0 {
        match buf[0] as char {
            'c' | 'C' => {
                if let Some(offset) = controller.calibrate() {
                    println!("[pad] Calibrated center to {offset:+.2} deg");
                }
            }
            'q' | 'Q' => {
                println!("[main] Quit requested.");
                break;
            }
            _ => {}
        }
    }

    controller.stop(true);
    println!("[main] GyroWheel stopped cleanly.");
}

fn run_gui_mode(port: u16) {
    let Some(guard) = acquire_single_instance() else {
        return;
    };

    let restore_flag = Arc::new(AtomicBool::new(false));
    let restore_flag_bg = Arc::clone(&restore_flag);
    let event_raw = guard.show_event as usize;
    thread::Builder::new()
        .name("SingleInstanceFocusWatcher".into())
        .spawn(move || {
            let h = event_raw as HANDLE;
            loop {
                let res = unsafe { WaitForSingleObject(h, 500) };
                if res == WAIT_OBJECT_0 {
                    restore_flag_bg.store(true, Ordering::SeqCst);
                }
            }
        })
        .ok();

    let controller = Arc::new(GyroWheelController::new(port));

    let mut viewport = egui::ViewportBuilder::default()
        .with_inner_size([WINDOW_WIDTH, WINDOW_HEIGHT])
        .with_resizable(false)
        .with_maximize_button(false);

    if let Some((rgba, width, height)) = load_icon_rgba() {
        viewport = viewport.with_icon(Arc::new(egui::IconData {
            rgba,
            width,
            height,
        }));
    }

    let native_options = eframe::NativeOptions {
        viewport,
        ..Default::default()
    };

    let ctrl_clone = Arc::clone(&controller);
    let _ = eframe::run_native(
        WINDOW_TITLE,
        native_options,
        Box::new(move |cc| Ok(Box::new(GyroWheelApp::new(cc, ctrl_clone, restore_flag)))),
    );

    controller.stop(true);
    drop(guard);
}

fn main() {
    // Install rustls ring crypto provider once at startup
    let _ = rustls::crypto::ring::default_provider().install_default();

    let mut console_mode = false;
    let mut port = DEFAULT_PORT;

    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--console" => console_mode = true,
            "--port" => {
                if let Some(p_str) = args.next() {
                    if let Ok(p) = p_str.parse::<u16>() {
                        port = p;
                    }
                }
            }
            _ => {}
        }
    }

    if console_mode {
        run_console_mode(port);
    } else {
        run_gui_mode(port);
    }
}
