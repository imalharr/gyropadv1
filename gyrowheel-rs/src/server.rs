use std::collections::VecDeque;
use std::mem::size_of;
use std::net::SocketAddr;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use axum::extract::ws::{CloseFrame, Message, WebSocket, WebSocketUpgrade};
use axum::extract::State;
use axum::http::{header, HeaderValue, StatusCode};
use axum::response::{Html, IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use axum_server::tls_rustls::RustlsConfig;
use axum_server::Handle;
use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Value};
use tokio::sync::mpsc;
use windows_sys::Win32::Foundation::FILETIME;
use windows_sys::Win32::System::ProcessStatus::{GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS};
use windows_sys::Win32::System::SystemInformation::{GetSystemInfo, SYSTEM_INFO};
use windows_sys::Win32::System::Threading::{GetCurrentProcess, GetProcessTimes};

use crate::certgen::{ensure_cert, get_lan_ip};
use crate::layouts::LayoutsManager;
use crate::pad::{disable_high_res_timer, enable_high_res_timer, SettingsManager, WheelPad};

/// Embedded phone web app (`static/index.html`) — zero external file dependencies!
const STATIC_INDEX_HTML: &str = include_str!("../../static/index.html");

pub const WATCHDOG_TIMEOUT: Duration = Duration::from_millis(400);
pub const DEFAULT_PORT: u16 = 8000;
pub const PAD_TARGET_HZ: f64 = 120.0;
pub const PAD_FRAME_PERIOD: Duration = Duration::from_nanos(8_333_333); // 1/120 s

pub const FIREWALL_CMD: &str = r#"New-NetFirewallRule -DisplayName "GyroWheel HTTPS 8000" -Direction Inbound -LocalPort 8000 -Protocol TCP -Action Allow"#;

#[derive(Debug, Clone)]
pub struct LiveState {
    pub connected: bool,
    pub steer: f64,
    pub gas: f64,
    pub brake: f64,
    pub buttons_mask: u32,
    pub lan_ip: String,
    pub port: u16,
    pub running: bool,
    pub vigem_ok: bool,
    pub active_layout: String,
    pub error_message: String,
}

#[derive(Debug, Clone)]
pub struct StatsSnapshot {
    pub rtt_ms: f64,
    pub phone_fps: f64,
    pub skipped_frames: u64,
    pub pad_hz: f64,
    pub cpu_percent: f64,
    pub ram_mb: f64,
    pub uptime_sec: f64,
}

pub struct LatestFrameSlot {
    pub seq: i64,
    pub recv_instant: Option<Instant>,
    pub roll: f64,
    pub buttons_mask: u32,
    pub axes: [i32; 6],
    pub keys: Vec<String>,
    pub gyro_mode: String,
    pub connected: bool,
    pub skipped_frames: u64,
    pub rtt_ms: f64,
    pub frame_timestamps: VecDeque<Instant>,
}

impl LatestFrameSlot {
    pub fn new(initial_gyro_mode: String) -> Self {
        Self {
            seq: -1,
            recv_instant: None,
            roll: 0.0,
            buttons_mask: 0,
            axes: [0; 6],
            keys: Vec::new(),
            gyro_mode: initial_gyro_mode,
            connected: false,
            skipped_frames: 0,
            rtt_ms: 0.0,
            frame_timestamps: VecDeque::with_capacity(128),
        }
    }

    pub fn reset_session(&mut self) {
        self.seq = -1;
        self.recv_instant = None;
        self.roll = 0.0;
        self.buttons_mask = 0;
        self.axes = [0; 6];
        self.keys.clear();
        self.connected = false;
        self.skipped_frames = 0;
        self.rtt_ms = 0.0;
        self.frame_timestamps.clear();
    }
}

struct ProcSampler {
    last_sample: Instant,
    last_proc_time_100ns: u64,
    num_cpus: f64,
    cached_cpu_pct: f64,
    cached_ram_mb: f64,
}

impl ProcSampler {
    fn new() -> Self {
        let mut sys_info: SYSTEM_INFO = unsafe { std::mem::zeroed() };
        unsafe { GetSystemInfo(&mut sys_info) };
        let num_cpus = (sys_info.dwNumberOfProcessors as f64).max(1.0);
        let proc_time = Self::read_proc_time_100ns();
        let ram_mb = Self::read_ram_mb();
        Self {
            last_sample: Instant::now(),
            last_proc_time_100ns: proc_time,
            num_cpus,
            cached_cpu_pct: 0.0,
            cached_ram_mb: ram_mb,
        }
    }

    fn filetime_to_u64(ft: FILETIME) -> u64 {
        ((ft.dwHighDateTime as u64) << 32) | (ft.dwLowDateTime as u64)
    }

    fn read_proc_time_100ns() -> u64 {
        let mut creation: FILETIME = unsafe { std::mem::zeroed() };
        let mut exit: FILETIME = unsafe { std::mem::zeroed() };
        let mut kernel: FILETIME = unsafe { std::mem::zeroed() };
        let mut user: FILETIME = unsafe { std::mem::zeroed() };
        let ok = unsafe {
            GetProcessTimes(
                GetCurrentProcess(),
                &mut creation,
                &mut exit,
                &mut kernel,
                &mut user,
            )
        };
        if ok != 0 {
            Self::filetime_to_u64(kernel) + Self::filetime_to_u64(user)
        } else {
            0
        }
    }

    fn read_ram_mb() -> f64 {
        let mut pmc: PROCESS_MEMORY_COUNTERS = unsafe { std::mem::zeroed() };
        pmc.cb = size_of::<PROCESS_MEMORY_COUNTERS>() as u32;
        let ok = unsafe {
            GetProcessMemoryInfo(
                GetCurrentProcess(),
                &mut pmc,
                size_of::<PROCESS_MEMORY_COUNTERS>() as u32,
            )
        };
        if ok != 0 {
            pmc.WorkingSetSize as f64 / (1024.0 * 1024.0)
        } else {
            0.0
        }
    }

    fn sample(&mut self) -> (f64, f64) {
        let elapsed = self.last_sample.elapsed();
        if elapsed >= Duration::from_millis(450) {
            let now_proc = Self::read_proc_time_100ns();
            let delta_sec = (now_proc.saturating_sub(self.last_proc_time_100ns)) as f64 * 1e-7;
            let wall_sec = elapsed.as_secs_f64().max(1e-6);
            self.cached_cpu_pct = ((delta_sec / wall_sec) / self.num_cpus * 100.0).clamp(0.0, 100.0);
            self.cached_ram_mb = Self::read_ram_mb();
            self.last_proc_time_100ns = now_proc;
            self.last_sample = Instant::now();
        }
        (self.cached_cpu_pct, self.cached_ram_mb)
    }
}

struct SharedState {
    settings: Arc<SettingsManager>,
    layouts: Arc<LayoutsManager>,
    slot: Mutex<LatestFrameSlot>,
    pad: Mutex<Option<WheelPad>>,
    active_ws_tx: Mutex<Option<mpsc::UnboundedSender<String>>>,
    lan_ip: Mutex<String>,
    port: u16,
    running: AtomicBool,
    vigem_ok: AtomicBool,
    error_message: Mutex<String>,
    start_instant: Mutex<Instant>,
    pad_hz: Mutex<f64>,
    proc_sampler: Mutex<ProcSampler>,
}

impl SharedState {
    fn get_stats(&self) -> StatsSnapshot {
        let (cpu_pct, ram_mb) = self.proc_sampler.lock().unwrap().sample();
        let slot = self.slot.lock().unwrap();
        let now = Instant::now();
        let mut phone_fps = 0.0;
        if slot.connected && slot.frame_timestamps.len() >= 2 {
            if let (Some(&first), Some(&last)) = (
                slot.frame_timestamps.front(),
                slot.frame_timestamps.back(),
            ) {
                if now.saturating_duration_since(last) <= Duration::from_secs(1) {
                    let span = last.saturating_duration_since(first).as_secs_f64();
                    if span > 0.05 {
                        phone_fps = (slot.frame_timestamps.len() - 1) as f64 / span;
                    }
                }
            }
        }
        let running = self.running.load(Ordering::Relaxed);
        let uptime_sec = if running {
            self.start_instant.lock().unwrap().elapsed().as_secs_f64()
        } else {
            0.0
        };
        let pad_hz = if running {
            *self.pad_hz.lock().unwrap()
        } else {
            0.0
        };

        StatsSnapshot {
            rtt_ms: if slot.connected { slot.rtt_ms } else { 0.0 },
            phone_fps,
            skipped_frames: slot.skipped_frames,
            pad_hz,
            cpu_percent: cpu_pct,
            ram_mb,
            uptime_sec,
        }
    }
}

async fn handle_index() -> Response {
    let mut resp = Html(STATIC_INDEX_HTML).into_response();
    resp.headers_mut().insert(
        header::CACHE_CONTROL,
        HeaderValue::from_static("no-store, no-cache, must-revalidate, max-age=0"),
    );
    resp
}

async fn handle_get_layouts(State(st): State<Arc<SharedState>>) -> Json<Value> {
    Json(st.layouts.get_all())
}

async fn handle_put_layouts(
    State(st): State<Arc<SharedState>>,
    Json(body): Json<Value>,
) -> (StatusCode, Json<Value>) {
    let saved = st.layouts.save_all(body);
    let gyro = st.layouts.get_active_gyro_mode();
    st.slot.lock().unwrap().gyro_mode = gyro;
    (StatusCode::OK, Json(saved))
}

async fn handle_get_stats(State(st): State<Arc<SharedState>>) -> Json<Value> {
    let s = st.get_stats();
    let connected = st.slot.lock().unwrap().connected;
    Json(json!({
        "rtt_ms": (s.rtt_ms * 100.0).round() / 100.0,
        "phone_fps": (s.phone_fps * 10.0).round() / 10.0,
        "skipped_frames": s.skipped_frames,
        "pad_hz": (s.pad_hz * 10.0).round() / 10.0,
        "cpu_percent": (s.cpu_percent * 10.0).round() / 10.0,
        "ram_mb": (s.ram_mb * 10.0).round() / 10.0,
        "uptime_sec": (s.uptime_sec * 10.0).round() / 10.0,
        "connected": connected,
    }))
}

async fn handle_ws(
    ws: WebSocketUpgrade,
    State(st): State<Arc<SharedState>>,
) -> impl IntoResponse {
    ws.on_upgrade(move |socket| handle_ws_connection(socket, st))
}

async fn handle_ws_connection(mut socket: WebSocket, st: Arc<SharedState>) {
    // Enforce only one phone at a time
    let (tx, mut rx) = mpsc::unbounded_channel::<String>();
    let is_busy = {
        let mut active = st.active_ws_tx.lock().unwrap();
        if active.is_some() {
            true
        } else {
            *active = Some(tx.clone());
            false
        }
    };
    if is_busy {
        let _ = socket.send(Message::Text(r#"{"error":"busy"}"#.into())).await;
        let _ = socket
            .send(Message::Close(Some(CloseFrame {
                code: 4001,
                reason: "Only one phone allowed at a time".into(),
            })))
            .await;
        return;
    }

    {
        let gyro = st.layouts.get_active_gyro_mode();
        let mut slot = st.slot.lock().unwrap();
        slot.reset_session();
        slot.gyro_mode = gyro;
        slot.connected = true;
        slot.recv_instant = Some(Instant::now());
    }

    let (mut ws_sink, mut ws_stream) = socket.split();

    let send_task = tokio::spawn(async move {
        while let Some(text) = rx.recv().await {
            if ws_sink.send(Message::Text(text)).await.is_err() {
                break;
            }
        }
    });

    while let Some(Ok(msg)) = ws_stream.next().await {
        match msg {
            Message::Text(text) => {
                let Ok(data) = serde_json::from_str::<Value>(&text) else {
                    continue;
                };
                let Some(obj) = data.as_object() else {
                    continue;
                };

                // 1. Fast path: Phase 3 compact frame {s, t, r, b, a, k?}
                if let Some(seq_val) = obj.get("s").and_then(|v| v.as_i64()) {
                    let mut slot = st.slot.lock().unwrap();
                    if seq_val <= slot.seq && (slot.seq - seq_val) < 100_000 {
                        continue;
                    }
                    slot.seq = seq_val;
                    let now = Instant::now();
                    slot.recv_instant = Some(now);
                    if slot.frame_timestamps.len() >= 120 {
                        slot.frame_timestamps.pop_front();
                    }
                    slot.frame_timestamps.push_back(now);
                    slot.roll = obj.get("r").and_then(|v| v.as_f64()).unwrap_or(0.0);
                    slot.buttons_mask = obj.get("b").and_then(|v| v.as_u64()).unwrap_or(0) as u32;

                    if let Some(arr) = obj.get("a").and_then(|v| v.as_array()) {
                        if arr.len() >= 6 {
                            for i in 0..6 {
                                slot.axes[i] = arr[i].as_i64().unwrap_or(0) as i32;
                            }
                        }
                    }

                    slot.keys.clear();
                    if let Some(karr) = obj.get("k").and_then(|v| v.as_array()) {
                        for k in karr.iter().take(16) {
                            if let Some(ks) = k.as_str() {
                                slot.keys.push(ks.to_string());
                            }
                        }
                    }

                    if let Some(g) = obj.get("g").and_then(|v| v.as_str()) {
                        slot.gyro_mode = g.to_string();
                    }
                    continue;
                }

                // 2. Ping/pong {p: t, rtt?: ms, sk?: int}
                if let Some(p_val) = obj.get("p") {
                    {
                        let mut slot = st.slot.lock().unwrap();
                        if let Some(rtt) = obj.get("rtt").and_then(|v| v.as_f64()) {
                            slot.rtt_ms = rtt;
                        }
                        if let Some(sk) = obj.get("sk").and_then(|v| v.as_u64()) {
                            slot.skipped_frames = sk;
                        }
                    }
                    let reply = format!(r#"{{"p":{p_val}}}"#);
                    let _ = tx.send(reply);
                    continue;
                }

                // 3. Calibrate command
                let is_cal = obj.get("cmd").and_then(|v| v.as_str()) == Some("calibrate")
                    || obj.get("c").and_then(|v| v.as_i64()) == Some(1);
                if is_cal {
                    let offset = {
                        let mut pad_guard = st.pad.lock().unwrap();
                        pad_guard.as_mut().map(|p| p.calibrate()).unwrap_or(0.0)
                    };
                    let reply = format!(r#"{{"event":"calibrated","offset":{offset:.2}}}"#);
                    let _ = tx.send(reply);
                    continue;
                }

                // 4. Legacy packet {roll, gas, brake}
                if let Some(roll) = obj.get("roll").and_then(|v| v.as_f64()) {
                    let mut slot = st.slot.lock().unwrap();
                    let now = Instant::now();
                    slot.recv_instant = Some(now);
                    if slot.frame_timestamps.len() >= 120 {
                        slot.frame_timestamps.pop_front();
                    }
                    slot.frame_timestamps.push_back(now);
                    slot.roll = roll;
                    let brake = obj.get("brake").and_then(|v| v.as_i64()).unwrap_or(0);
                    let gas = obj.get("gas").and_then(|v| v.as_i64()).unwrap_or(0);
                    slot.axes = [
                        if brake != 0 { 1000 } else { 0 },
                        if gas != 0 { 1000 } else { 0 },
                        0,
                        0,
                        0,
                        0,
                    ];
                    slot.buttons_mask = 0;
                    slot.keys.clear();
                }
            }
            Message::Close(_) => break,
            _ => {}
        }
    }

    send_task.abort();
    {
        let mut active = st.active_ws_tx.lock().unwrap();
        *active = None;
    }
    st.slot.lock().unwrap().reset_session();
    if let Some(pad) = st.pad.lock().unwrap().as_mut() {
        pad.reset();
    }
}

pub struct GyroWheelController {
    shared: Arc<SharedState>,
    pad_stop: Arc<AtomicBool>,
    pad_thread: Mutex<Option<JoinHandle<()>>>,
    server_handle: Mutex<Option<Handle>>,
    server_thread: Mutex<Option<JoinHandle<()>>>,
}

impl GyroWheelController {
    pub fn new(port: u16) -> Self {
        let settings = Arc::new(SettingsManager::new());
        let layouts = Arc::new(LayoutsManager::new());
        let initial_gyro = layouts.get_active_gyro_mode();
        let lan_ip = get_lan_ip();

        let shared = Arc::new(SharedState {
            settings,
            layouts,
            slot: Mutex::new(LatestFrameSlot::new(initial_gyro)),
            pad: Mutex::new(None),
            active_ws_tx: Mutex::new(None),
            lan_ip: Mutex::new(lan_ip),
            port,
            running: AtomicBool::new(false),
            vigem_ok: AtomicBool::new(false),
            error_message: Mutex::new(String::new()),
            start_instant: Mutex::new(Instant::now()),
            pad_hz: Mutex::new(0.0),
            proc_sampler: Mutex::new(ProcSampler::new()),
        });

        Self {
            shared,
            pad_stop: Arc::new(AtomicBool::new(false)),
            pad_thread: Mutex::new(None),
            server_handle: Mutex::new(None),
            server_thread: Mutex::new(None),
        }
    }

    pub fn settings(&self) -> &Arc<SettingsManager> {
        &self.shared.settings
    }

    pub fn layouts(&self) -> &Arc<LayoutsManager> {
        &self.shared.layouts
    }

    pub fn port(&self) -> u16 {
        self.shared.port
    }

    pub fn url(&self) -> String {
        let ip = self.shared.lan_ip.lock().unwrap().clone();
        format!("https://{ip}:{}", self.shared.port)
    }

    pub fn check_vigem(&self) -> bool {
        {
            let guard = self.shared.pad.lock().unwrap();
            if guard.is_some() {
                self.shared.vigem_ok.store(true, Ordering::Relaxed);
                return true;
            }
        }
        match WheelPad::new(Arc::clone(&self.shared.settings)) {
            Ok(pad) => {
                *self.shared.pad.lock().unwrap() = Some(pad);
                self.shared.vigem_ok.store(true, Ordering::Relaxed);
                self.shared.error_message.lock().unwrap().clear();
                true
            }
            Err(err) => {
                self.shared.vigem_ok.store(false, Ordering::Relaxed);
                *self.shared.error_message.lock().unwrap() = err;
                false
            }
        }
    }

    pub fn get_state(&self) -> LiveState {
        let (steer, gas, brake, buttons_mask) = {
            let guard = self.shared.pad.lock().unwrap();
            if let Some(p) = guard.as_ref() {
                (
                    p.last_steer_out,
                    p.last_gas_out,
                    p.last_brake_out,
                    p.last_buttons_mask,
                )
            } else {
                (0.0, 0.0, 0.0, 0)
            }
        };
        let connected = self.shared.slot.lock().unwrap().connected;
        let lan_ip = self.shared.lan_ip.lock().unwrap().clone();
        let error_message = self.shared.error_message.lock().unwrap().clone();

        LiveState {
            connected,
            steer,
            gas,
            brake,
            buttons_mask,
            lan_ip,
            port: self.shared.port,
            running: self.shared.running.load(Ordering::Relaxed),
            vigem_ok: self.shared.vigem_ok.load(Ordering::Relaxed),
            active_layout: self.shared.layouts.get_active_name(),
            error_message,
        }
    }

    pub fn get_stats(&self) -> StatsSnapshot {
        self.shared.get_stats()
    }

    pub fn calibrate(&self) -> Option<f64> {
        let mut guard = self.shared.pad.lock().unwrap();
        guard.as_mut().map(|p| p.calibrate())
    }

    pub fn set_active_layout(&self, layout_name: &str) {
        self.shared.layouts.set_active(layout_name);
        let gyro = self.shared.layouts.get_active_gyro_mode();
        self.shared.slot.lock().unwrap().gyro_mode = gyro;

        if let Some(tx) = self.shared.active_ws_tx.lock().unwrap().as_ref() {
            let payload = json!({
                "type": "layouts",
                "data": self.shared.layouts.get_all(),
            });
            if let Ok(s) = serde_json::to_string(&payload) {
                let _ = tx.send(s);
            }
        }
    }

    pub fn start(&self) -> bool {
        if self.shared.running.load(Ordering::Relaxed) {
            return true;
        }
        if !self.check_vigem() {
            return false;
        }

        *self.shared.start_instant.lock().unwrap() = Instant::now();
        self.pad_stop.store(false, Ordering::SeqCst);

        // 1. Spawn dedicated 120 Hz Pad Thread
        let shared_pad = Arc::clone(&self.shared);
        let pad_stop = Arc::clone(&self.pad_stop);
        let pad_handle = thread::Builder::new()
            .name("GyroWheelPad120Hz".into())
            .spawn(move || {
                enable_high_res_timer();
                let mut next_tick = Instant::now();
                let mut last_step = next_tick;
                let mut loop_count: u64 = 0;
                let mut rate_window_start = next_tick;
                let mut keys_buf: Vec<String> = Vec::with_capacity(16);
                let mut gyro_buf = String::with_capacity(16);

                while !pad_stop.load(Ordering::Relaxed) {
                    let now = Instant::now();
                    let dt = now.saturating_duration_since(last_step).as_secs_f64();
                    last_step = now;

                    // Snapshot latest frame from slot (buffers reused: no per-tick allocations)
                    let (connected, recv_instant, roll, buttons, axes) = {
                        let slot = shared_pad.slot.lock().unwrap();
                        keys_buf.clear();
                        keys_buf.extend(slot.keys.iter().cloned());
                        gyro_buf.clear();
                        gyro_buf.push_str(&slot.gyro_mode);
                        (
                            slot.connected,
                            slot.recv_instant,
                            slot.roll,
                            slot.buttons_mask,
                            slot.axes,
                        )
                    };

                    {
                        let mut pad_guard = shared_pad.pad.lock().unwrap();
                        if let Some(pad) = pad_guard.as_mut() {
                            if connected {
                                if let Some(recv_t) = recv_instant {
                                    if now.saturating_duration_since(recv_t) > WATCHDOG_TIMEOUT {
                                        if !pad.is_neutral || pad.smoothed_steer != 0.0 {
                                            pad.reset();
                                        }
                                    } else {
                                        pad.step_frame(roll, buttons, axes, &keys_buf, &gyro_buf, dt);
                                    }
                                }
                            } else if !pad.is_neutral || pad.smoothed_steer != 0.0 {
                                pad.reset();
                            }
                        }
                    }

                    // No phone connected: drop to a lazy ~60 Hz poll, no spinning.
                    if !connected {
                        *shared_pad.pad_hz.lock().unwrap() = 0.0;
                        thread::sleep(Duration::from_millis(16));
                        next_tick = Instant::now();
                        last_step = next_tick;
                        rate_window_start = next_tick;
                        loop_count = 0;
                        continue;
                    }

                    loop_count += 1;
                    let window_elapsed = now.saturating_duration_since(rate_window_start).as_secs_f64();
                    if window_elapsed >= 0.5 {
                        *shared_pad.pad_hz.lock().unwrap() = loop_count as f64 / window_elapsed;
                        loop_count = 0;
                        rate_window_start = now;
                    }

                    // Hybrid sleep + short spin to next 120 Hz tick
                    next_tick += PAD_FRAME_PERIOD;
                    let now_after = Instant::now();
                    if next_tick + PAD_FRAME_PERIOD < now_after {
                        next_tick = now_after + PAD_FRAME_PERIOD;
                    }
                    if let Some(rem) = next_tick.checked_duration_since(now_after) {
                        if rem > Duration::from_micros(1500) {
                            thread::sleep(rem - Duration::from_micros(1000));
                        }
                    }
                    while Instant::now() < next_tick {
                        std::hint::spin_loop();
                    }
                }
                disable_high_res_timer();
            })
            .expect("Failed to spawn 120 Hz pad thread");

        *self.pad_thread.lock().unwrap() = Some(pad_handle);

        // 2. Spawn background Tokio HTTPS + WebSocket server thread
        let shared_srv = Arc::clone(&self.shared);
        let handle = Handle::new();
        *self.server_handle.lock().unwrap() = Some(handle.clone());

        let (ready_tx, ready_rx) = std::sync::mpsc::channel::<bool>();

        let srv_thread = thread::Builder::new()
            .name("GyroWheelServer".into())
            .spawn(move || {
                let rt = tokio::runtime::Builder::new_multi_thread()
                    .worker_threads(1)
                    .enable_all()
                    .build()
                    .expect("Failed to build Tokio runtime");

                rt.block_on(async move {
                    let (cert_p, key_p, lan_ip) = match ensure_cert(None) {
                        Ok(res) => res,
                        Err(e) => {
                            *shared_srv.error_message.lock().unwrap() = e;
                            shared_srv.running.store(false, Ordering::Relaxed);
                            let _ = ready_tx.send(false);
                            return;
                        }
                    };
                    *shared_srv.lan_ip.lock().unwrap() = lan_ip;

                    let tls_config = match RustlsConfig::from_pem_file(&cert_p, &key_p).await {
                        Ok(cfg) => cfg,
                        Err(e) => {
                            *shared_srv.error_message.lock().unwrap() =
                                format!("TLS config error: {e}");
                            shared_srv.running.store(false, Ordering::Relaxed);
                            let _ = ready_tx.send(false);
                            return;
                        }
                    };

                    let app = Router::new()
                        .route("/", get(handle_index))
                        .route("/ws", get(handle_ws))
                        .route(
                            "/api/layouts",
                            get(handle_get_layouts).put(handle_put_layouts),
                        )
                        .route("/api/stats", get(handle_get_stats))
                        .with_state(Arc::clone(&shared_srv));

                    // Background 3-second LAN IP monitor
                    let ip_shared = Arc::clone(&shared_srv);
                    let ip_task = tokio::spawn(async move {
                        let mut interval = tokio::time::interval(Duration::from_secs(3));
                        loop {
                            interval.tick().await;
                            let current = get_lan_ip();
                            let prev = ip_shared.lan_ip.lock().unwrap().clone();
                            if current != prev {
                                let _ = ensure_cert(Some(&current));
                                *ip_shared.lan_ip.lock().unwrap() = current;
                            }
                        }
                    });

                    let addr = SocketAddr::from(([0, 0, 0, 0], shared_srv.port));
                    shared_srv.running.store(true, Ordering::Relaxed);
                    shared_srv.error_message.lock().unwrap().clear();
                    let _ = ready_tx.send(true);

                    let res = axum_server::bind_rustls(addr, tls_config)
                        .handle(handle)
                        .serve(app.into_make_service())
                        .await;

                    ip_task.abort();
                    if let Err(e) = res {
                        *shared_srv.error_message.lock().unwrap() = format!("Server error: {e}");
                    }
                    shared_srv.running.store(false, Ordering::Relaxed);
                    shared_srv.slot.lock().unwrap().reset_session();
                });
            })
            .expect("Failed to spawn server thread");

        *self.server_thread.lock().unwrap() = Some(srv_thread);
        ready_rx.recv_timeout(Duration::from_secs(5)).unwrap_or(false)
    }

    pub fn stop(&self, release_pad: bool) {
        self.pad_stop.store(true, Ordering::SeqCst);
        if let Some(h) = self.pad_thread.lock().unwrap().take() {
            let _ = h.join();
        }
        *self.shared.pad_hz.lock().unwrap() = 0.0;

        if let Some(h) = self.server_handle.lock().unwrap().take() {
            h.shutdown();
        }
        if let Some(t) = self.server_thread.lock().unwrap().take() {
            let _ = t.join();
        }

        {
            let mut pad_guard = self.shared.pad.lock().unwrap();
            if release_pad {
                if let Some(mut pad) = pad_guard.take() {
                    pad.close();
                }
                self.shared.vigem_ok.store(false, Ordering::Relaxed);
            } else if let Some(pad) = pad_guard.as_mut() {
                pad.reset();
            }
        }
        self.shared.running.store(false, Ordering::Relaxed);
        self.shared.slot.lock().unwrap().reset_session();
    }
}
