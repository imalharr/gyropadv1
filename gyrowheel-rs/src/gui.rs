use std::ops::RangeInclusive;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use eframe::egui::{
    self, Align, Align2, Color32, ColorImage, FontData, FontDefinitions, FontFamily, FontId, Layout,
    Margin, RichText, Rounding, Slider, Stroke, TextStyle, TextureHandle, TextureOptions, Vec2,
};
use qrcode::{Color as QrColor, QrCode};
use tray_icon::menu::{Menu, MenuEvent, MenuId, MenuItem};
use tray_icon::{Icon, TrayIcon, TrayIconBuilder};
use windows_sys::Win32::System::ProcessStatus::K32EmptyWorkingSet;
use windows_sys::Win32::System::Threading::GetCurrentProcess;

use crate::pad::{Settings, VIGEM_DOWNLOAD_URL};
use crate::paths::load_icon_rgba;
use crate::server::{GyroWheelController, StatsSnapshot, FIREWALL_CMD};

pub const WINDOW_TITLE: &str = "GyroWheel";
pub const WINDOW_WIDTH: f32 = 520.0;
pub const WINDOW_HEIGHT: f32 = 700.0;

// ---- Palette ----
const BG: Color32 = Color32::from_rgb(0x0f, 0x11, 0x15);
const CARD: Color32 = Color32::from_rgb(0x17, 0x1a, 0x21);
const BORDER: Color32 = Color32::from_rgb(0x25, 0x29, 0x35);
const TRACK: Color32 = Color32::from_rgb(0x0b, 0x0d, 0x10);
const TEXT: Color32 = Color32::from_rgb(0xe6, 0xe8, 0xee);
const MUTED: Color32 = Color32::from_rgb(0x8b, 0x93, 0xa7);
const ACCENT: Color32 = Color32::from_rgb(0x3b, 0x82, 0xf6);
const GREEN: Color32 = Color32::from_rgb(0x22, 0xc5, 0x5e);
const RED: Color32 = Color32::from_rgb(0xef, 0x44, 0x44);

const PAD: f32 = 12.0;
const GAP: f32 = 8.0;

fn format_uptime(seconds: f64) -> String {
    let total = seconds.max(0.0) as u64;
    let hrs = total / 3600;
    let mins = (total % 3600) / 60;
    let secs = total % 60;
    if hrs > 0 {
        format!("{hrs:02}:{mins:02}:{secs:02}")
    } else {
        format!("{mins:02}:{secs:02}")
    }
}

/// Shrink the resident working set; Windows pages things back in on demand.
fn trim_working_set() {
    unsafe {
        K32EmptyWorkingSet(GetCurrentProcess());
    }
}

fn setup_fonts_and_style(ctx: &egui::Context) {
    let mut fonts = FontDefinitions::default();
    if let Ok(bytes) = std::fs::read(r"C:\Windows\Fonts\segoeui.ttf") {
        fonts
            .font_data
            .insert("segoe".to_owned(), FontData::from_owned(bytes));
        if let Some(fam) = fonts.families.get_mut(&FontFamily::Proportional) {
            fam.insert(0, "segoe".to_owned());
        }
    }
    if let Ok(bytes) = std::fs::read(r"C:\Windows\Fonts\consola.ttf") {
        fonts
            .font_data
            .insert("consolas".to_owned(), FontData::from_owned(bytes));
        if let Some(fam) = fonts.families.get_mut(&FontFamily::Monospace) {
            fam.insert(0, "consolas".to_owned());
        }
    }
    ctx.set_fonts(fonts);

    ctx.style_mut(|s| {
        s.text_styles.insert(TextStyle::Body, FontId::proportional(13.0));
        s.text_styles.insert(TextStyle::Button, FontId::proportional(13.0));
        s.text_styles.insert(TextStyle::Small, FontId::proportional(11.0));
        s.text_styles.insert(TextStyle::Heading, FontId::proportional(16.0));
        s.text_styles.insert(TextStyle::Monospace, FontId::monospace(12.5));
        s.spacing.item_spacing = Vec2::new(GAP, GAP);
        s.spacing.button_padding = Vec2::new(10.0, 5.0);

        let v = &mut s.visuals;
        v.panel_fill = BG;
        v.window_fill = CARD;
        v.window_stroke = Stroke::new(1.0_f32, BORDER);
        v.window_rounding = Rounding::same(10.0);
        v.selection.bg_fill = ACCENT;
        v.slider_trailing_fill = true;
        v.widgets.noninteractive.fg_stroke.color = TEXT;

        let btn = Color32::from_rgb(0x23, 0x27, 0x33);
        v.widgets.inactive.bg_fill = btn;
        v.widgets.inactive.weak_bg_fill = btn;
        v.widgets.inactive.fg_stroke.color = TEXT;
        v.widgets.inactive.rounding = Rounding::same(6.0);
        v.widgets.hovered.bg_fill = Color32::from_rgb(0x2d, 0x33, 0x42);
        v.widgets.hovered.weak_bg_fill = Color32::from_rgb(0x2d, 0x33, 0x42);
        v.widgets.hovered.rounding = Rounding::same(6.0);
        v.widgets.active.bg_fill = Color32::from_rgb(0x38, 0x40, 0x56);
        v.widgets.active.weak_bg_fill = Color32::from_rgb(0x38, 0x40, 0x56);
        v.widgets.active.rounding = Rounding::same(6.0);
    });
}

fn build_qr_texture(ctx: &egui::Context, url: &str) -> Option<TextureHandle> {
    let code = QrCode::new(url.as_bytes()).ok()?;
    let width = code.width();
    let border = 2usize;
    let total = width + border * 2;
    let scale = (148 / total).max(2);
    let img_size = total * scale;

    // Dark modules on a light background — the polarity phone scanners expect.
    let mut pixels = vec![Color32::WHITE; img_size * img_size];
    for y in 0..width {
        for x in 0..width {
            if let QrColor::Dark = code[(x, y)] {
                let px0 = (x + border) * scale;
                let py0 = (y + border) * scale;
                for dy in 0..scale {
                    for dx in 0..scale {
                        pixels[(py0 + dy) * img_size + (px0 + dx)] = Color32::BLACK;
                    }
                }
            }
        }
    }

    let color_img = ColorImage {
        size: [img_size, img_size],
        pixels,
    };
    Some(ctx.load_texture("qr_code", color_img, TextureOptions::NEAREST))
}

fn card(ui: &mut egui::Ui, width: f32, min_h: f32, add: impl FnOnce(&mut egui::Ui)) {
    egui::Frame::none()
        .fill(CARD)
        .stroke(Stroke::new(1.0_f32, BORDER))
        .rounding(Rounding::same(8.0))
        .inner_margin(Margin::same(PAD))
        .show(ui, |ui| {
            ui.set_width(width - 2.0 * PAD - 2.0);
            ui.set_min_height(min_h - 2.0 * PAD - 2.0);
            add(ui);
        });
}

fn section_title(ui: &mut egui::Ui, text: &str) {
    ui.label(RichText::new(text).size(11.0).strong().color(MUTED));
}

fn stat(ui: &mut egui::Ui, key: &str, value: String) {
    ui.horizontal(|ui| {
        ui.spacing_mut().item_spacing.x = 5.0;
        ui.label(RichText::new(key).size(11.0).color(MUTED));
        ui.label(RichText::new(value).monospace().size(12.0).strong().color(TEXT));
    });
}

/// One labelled slider row that fits exactly into `row_w` pixels.
fn slider_row(
    ui: &mut egui::Ui,
    label: &str,
    val: &mut f64,
    range: RangeInclusive<f64>,
    step: f64,
    value_text: String,
    row_w: f32,
) -> bool {
    let mut changed = false;
    ui.horizontal(|ui| {
        ui.allocate_ui_with_layout(
            Vec2::new(112.0, 22.0),
            Layout::left_to_right(Align::Center),
            |ui| {
                ui.label(RichText::new(label).color(TEXT));
            },
        );
        ui.spacing_mut().slider_width = (row_w - 112.0 - 56.0 - 2.0 * GAP - 14.0).max(60.0);
        changed = ui
            .add(Slider::new(val, range).step_by(step).show_value(false))
            .changed();
        ui.allocate_ui_with_layout(
            Vec2::new(56.0, 22.0),
            Layout::right_to_left(Align::Center),
            |ui| {
                ui.label(
                    RichText::new(value_text)
                        .monospace()
                        .size(12.5)
                        .strong()
                        .color(TEXT),
                );
            },
        );
    });
    changed
}

fn paint_vbar(ui: &egui::Ui, center_x: f32, top: f32, fill: f32, color: Color32, label: &str) {
    let (bw, bh) = (44.0, 78.0);
    let rect = egui::Rect::from_min_size(egui::pos2(center_x - bw / 2.0, top), Vec2::new(bw, bh));
    let p = ui.painter();
    p.rect_filled(rect, 5.0, TRACK);
    p.rect_stroke(rect, 5.0, Stroke::new(1.0_f32, BORDER));
    if fill > 0.005 {
        let h = fill.clamp(0.0, 1.0) * (bh - 4.0);
        let bar = egui::Rect::from_min_max(
            egui::pos2(rect.left() + 2.0, rect.bottom() - 2.0 - h),
            egui::pos2(rect.right() - 2.0, rect.bottom() - 2.0),
        );
        p.rect_filled(bar, 3.0, color);
    }
    p.text(
        egui::pos2(center_x, top + bh + 9.0),
        Align2::CENTER_CENTER,
        label,
        FontId::proportional(10.5),
        MUTED,
    );
}

pub struct GyroWheelApp {
    controller: Arc<GyroWheelController>,
    restore_flag: Arc<AtomicBool>,

    settings: Settings,
    qr_url: String,
    qr_texture: Option<TextureHandle>,
    copied_until: Option<Instant>,
    show_firewall_modal: bool,
    show_vigem_modal: bool,
    vigem_error_details: String,

    last_stats_update: Instant,
    cached_stats: StatsSnapshot,

    _tray_icon: Option<TrayIcon>,
    tray_show_id: MenuId,
    tray_cal_id: MenuId,
    tray_quit_id: MenuId,
    in_tray: bool,
    quitting: bool,

    started_at: Instant,
    startup_trimmed: bool,
}

impl GyroWheelApp {
    pub fn new(
        cc: &eframe::CreationContext<'_>,
        controller: Arc<GyroWheelController>,
        restore_flag: Arc<AtomicBool>,
    ) -> Self {
        setup_fonts_and_style(&cc.egui_ctx);

        let show_item = MenuItem::new("Show", true, None);
        let cal_item = MenuItem::new("Calibrate", true, None);
        let quit_item = MenuItem::new("Quit", true, None);
        let tray_show_id = show_item.id().clone();
        let tray_cal_id = cal_item.id().clone();
        let tray_quit_id = quit_item.id().clone();

        let tray_menu = Menu::new();
        let _ = tray_menu.append(&show_item);
        let _ = tray_menu.append(&cal_item);
        let _ = tray_menu.append(&quit_item);

        let tray_icon = load_icon_rgba().and_then(|(rgba, w, h)| {
            let icon = Icon::from_rgba(rgba, w, h).ok()?;
            TrayIconBuilder::new()
                .with_menu(Box::new(tray_menu))
                .with_tooltip("GyroWheel")
                .with_icon(icon)
                .build()
                .ok()
        });

        let mut show_vigem_modal = false;
        let mut vigem_error_details = String::new();
        if !controller.check_vigem() {
            show_vigem_modal = true;
            vigem_error_details = controller.get_state().error_message;
        } else {
            let _ = controller.start();
        }

        let settings = controller.settings().snapshot();
        let url = controller.url();
        let qr_texture = build_qr_texture(&cc.egui_ctx, &url);
        let cached_stats = controller.get_stats();

        Self {
            controller,
            restore_flag,
            settings,
            qr_url: url,
            qr_texture,
            copied_until: None,
            show_firewall_modal: false,
            show_vigem_modal,
            vigem_error_details,
            last_stats_update: Instant::now(),
            cached_stats,
            _tray_icon: tray_icon,
            tray_show_id,
            tray_cal_id,
            tray_quit_id,
            in_tray: false,
            quitting: false,
            started_at: Instant::now(),
            startup_trimmed: false,
        }
    }

    fn copy_to_clipboard(text: &str) {
        if let Ok(mut cb) = arboard::Clipboard::new() {
            let _ = cb.set_text(text.to_string());
        }
    }

    fn show_window(&mut self, ctx: &egui::Context) {
        self.in_tray = false;
        ctx.send_viewport_cmd(egui::ViewportCommand::Visible(true));
        ctx.send_viewport_cmd(egui::ViewportCommand::Minimized(false));
        ctx.send_viewport_cmd(egui::ViewportCommand::Focus);
    }

    fn handle_tray_and_restore(&mut self, ctx: &egui::Context) {
        if self.restore_flag.swap(false, Ordering::SeqCst) {
            self.show_window(ctx);
        }

        while let Ok(ev) = MenuEvent::receiver().try_recv() {
            if ev.id == self.tray_show_id {
                self.show_window(ctx);
            } else if ev.id == self.tray_cal_id {
                if let Some(offset) = self.controller.calibrate() {
                    self.settings.center_offset = offset;
                }
            } else if ev.id == self.tray_quit_id {
                self.quitting = true;
                self.controller.stop(true);
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
            }
        }
    }
}

impl eframe::App for GyroWheelApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.handle_tray_and_restore(ctx);

        // Window close button -> hide to tray
        if ctx.input(|i| i.viewport().close_requested()) && !self.quitting {
            ctx.send_viewport_cmd(egui::ViewportCommand::CancelClose);
            self.in_tray = true;
            ctx.send_viewport_cmd(egui::ViewportCommand::Visible(false));
            trim_working_set();
            return;
        }

        if self.in_tray {
            // Only wake occasionally to notice tray menu / second-instance events.
            ctx.request_repaint_after(Duration::from_millis(300));
            return;
        }

        if !self.startup_trimmed && self.started_at.elapsed() > Duration::from_secs(4) {
            self.startup_trimmed = true;
            trim_working_set();
        }

        let state = self.controller.get_state();

        // 30 fps only while a phone is streaming; otherwise a slow tick is enough.
        ctx.request_repaint_after(if state.connected {
            Duration::from_millis(33)
        } else {
            Duration::from_millis(250)
        });

        let current_url = format!("https://{}:{}", state.lan_ip, state.port);
        if current_url != self.qr_url {
            self.qr_url = current_url;
            self.qr_texture = build_qr_texture(ctx, &self.qr_url);
        }

        self.settings.center_offset = self.controller.settings().center_offset();

        if self.last_stats_update.elapsed() >= Duration::from_millis(500) {
            self.last_stats_update = Instant::now();
            self.cached_stats = self.controller.get_stats();
        }

        egui::CentralPanel::default()
            .frame(egui::Frame::none().fill(BG).inner_margin(Margin::same(14.0)))
            .show(ctx, |ui| {
                let w = ui.available_width();

                // ---------- Header ----------
                card(ui, w, 0.0, |ui| {
                    ui.horizontal(|ui| {
                        ui.label(RichText::new("GYROWHEEL").size(15.0).strong().color(TEXT));
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            let (dot, txt, col) = if state.connected {
                                (GREEN, "Phone connected", TEXT)
                            } else {
                                (Color32::from_rgb(0x6b, 0x72, 0x80), "Waiting for phone", MUTED)
                            };
                            ui.label(RichText::new(txt).strong().color(col));
                            let (r, _) = ui.allocate_exact_size(Vec2::splat(12.0), egui::Sense::hover());
                            ui.painter().circle_filled(r.center(), 5.0, dot);
                        });
                    });
                });

                // ---------- QR + Live preview ----------
                let left_w = ((w - GAP) * 0.46).round();
                let right_w = w - GAP - left_w;
                ui.horizontal_top(|ui| {
                    card(ui, left_w, 226.0, |ui| {
                        let inner = ui.available_width();
                        ui.vertical_centered(|ui| {
                            if let Some(tex) = &self.qr_texture {
                                ui.image((tex.id(), tex.size_vec2()));
                            }
                            ui.label(
                                RichText::new(&self.qr_url)
                                    .monospace()
                                    .size(11.5)
                                    .color(TEXT),
                            );
                            let lbl = match self.copied_until {
                                Some(t) if Instant::now() < t => "Copied",
                                _ => "Copy URL",
                            };
                            if ui
                                .add_sized([inner, 24.0], egui::Button::new(lbl))
                                .clicked()
                            {
                                Self::copy_to_clipboard(&self.qr_url);
                                self.copied_until =
                                    Some(Instant::now() + Duration::from_millis(1200));
                            }
                        });
                    });

                    card(ui, right_w, 226.0, |ui| {
                        let inner = ui.available_width();
                        section_title(ui, "LIVE INPUT PREVIEW");
                        ui.horizontal(|ui| {
                            ui.label(RichText::new("Steering").color(TEXT));
                            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                ui.label(
                                    RichText::new(format!("{:+.2}", state.steer))
                                        .monospace()
                                        .strong()
                                        .color(TEXT),
                                );
                            });
                        });

                        let (rect, _) = ui.allocate_exact_size(Vec2::new(inner, 18.0), egui::Sense::hover());
                        let p = ui.painter();
                        p.rect_filled(rect, 4.0, TRACK);
                        p.rect_stroke(rect, 4.0, Stroke::new(1.0_f32, BORDER));
                        let mid = rect.center().x;
                        p.line_segment(
                            [egui::pos2(mid, rect.top() + 2.0), egui::pos2(mid, rect.bottom() - 2.0)],
                            Stroke::new(1.0_f32, Color32::from_rgb(0x3a, 0x40, 0x50)),
                        );
                        if state.steer.abs() > 0.005 {
                            let dx = (state.steer as f32) * (rect.width() * 0.5 - 3.0);
                            let bar = egui::Rect::from_min_max(
                                egui::pos2(mid.min(mid + dx), rect.top() + 3.0),
                                egui::pos2(mid.max(mid + dx), rect.bottom() - 3.0),
                            );
                            p.rect_filled(bar, 2.0, ACCENT);
                        }

                        let (area, _) = ui.allocate_exact_size(Vec2::new(inner, 100.0), egui::Sense::hover());
                        paint_vbar(ui, area.left() + inner * 0.27, area.top() + 4.0, state.brake as f32, RED, "BRAKE");
                        paint_vbar(ui, area.left() + inner * 0.73, area.top() + 4.0, state.gas as f32, GREEN, "GAS");
                    });
                });

                // ---------- Steering & layout ----------
                card(ui, w, 0.0, |ui| {
                    let row_w = ui.available_width();
                    ui.horizontal(|ui| {
                        section_title(ui, "STEERING & LAYOUT");
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            let names = self.controller.layouts().get_layout_names();
                            let mut selected = state.active_layout.clone();
                            egui::ComboBox::from_id_salt("phone_layout_combo")
                                .width(130.0)
                                .selected_text(&selected)
                                .show_ui(ui, |ui| {
                                    for name in &names {
                                        if ui
                                            .selectable_value(&mut selected, name.clone(), name)
                                            .clicked()
                                        {
                                            self.controller.set_active_layout(&selected);
                                        }
                                    }
                                });
                            ui.label(RichText::new("Phone layout").size(11.5).color(MUTED));
                        });
                    });

                    let txt = format!("{:.0}°", self.settings.max_angle);
                    if slider_row(ui, "Max angle", &mut self.settings.max_angle, 5.0..=90.0, 1.0, txt, row_w) {
                        self.controller.settings().update_values(Some(self.settings.max_angle), None, None, None, None);
                    }
                    let txt = format!("{:.1}°", self.settings.deadzone);
                    if slider_row(ui, "Deadzone", &mut self.settings.deadzone, 0.0..=10.0, 0.1, txt, row_w) {
                        self.controller.settings().update_values(None, Some(self.settings.deadzone), None, None, None);
                    }
                    let txt = format!("{:.2}", self.settings.smoothing);
                    if slider_row(ui, "Smoothing", &mut self.settings.smoothing, 0.05..=1.0, 0.01, txt, row_w) {
                        self.controller.settings().update_values(None, None, Some(self.settings.smoothing), None, None);
                    }

                    ui.horizontal(|ui| {
                        if ui
                            .checkbox(&mut self.settings.invert, RichText::new("Invert steering axis").color(TEXT))
                            .changed()
                        {
                            self.controller.settings().update_values(None, None, None, Some(self.settings.invert), None);
                        }
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            ui.label(
                                RichText::new(format!("Center offset {:+.1}°", self.settings.center_offset))
                                    .monospace()
                                    .size(11.5)
                                    .color(MUTED),
                            );
                        });
                    });
                });

                // ---------- Stats ----------
                card(ui, w, 0.0, |ui| {
                    let st = &self.cached_stats;
                    ui.columns(4, |c| {
                        stat(&mut c[0], "RTT", if st.rtt_ms > 0.0 { format!("{:.1} ms", st.rtt_ms) } else { "-- ms".into() });
                        stat(&mut c[1], "Phone", format!("{:.0} fps", st.phone_fps));
                        stat(&mut c[2], "Skipped", st.skipped_frames.to_string());
                        stat(&mut c[3], "Pad", format!("{:.0} Hz", st.pad_hz));
                    });
                    ui.columns(4, |c| {
                        stat(&mut c[0], "CPU", format!("{:.1}%", st.cpu_percent));
                        stat(&mut c[1], "RAM", format!("{:.0} MB", st.ram_mb));
                        stat(&mut c[2], "Up", format_uptime(st.uptime_sec));
                    });
                });

                // ---------- Actions ----------
                let bw = ((w - 2.0 * PAD - 2.0 - 2.0 * GAP) / 3.0).floor();
                card(ui, w, 0.0, |ui| {
                    ui.horizontal(|ui| {
                        let cal = egui::Button::new(RichText::new("Calibrate").strong().color(Color32::WHITE))
                            .fill(ACCENT);
                        if ui.add_enabled(state.vigem_ok, cal.min_size(Vec2::new(bw, 30.0))).clicked() {
                            if let Some(off) = self.controller.calibrate() {
                                self.settings.center_offset = off;
                            }
                        }
                        if ui
                            .add_sized([bw, 30.0], egui::Button::new("Reset defaults"))
                            .clicked()
                        {
                            self.settings = self.controller.settings().reset_defaults();
                        }
                        if ui
                            .add_sized([bw, 30.0], egui::Button::new("Firewall rule"))
                            .clicked()
                        {
                            Self::copy_to_clipboard(FIREWALL_CMD);
                            self.show_firewall_modal = true;
                        }
                    });
                });

                // ---------- Footer ----------
                ui.horizontal(|ui| {
                    let (txt, col) = if !state.vigem_ok {
                        ("ViGEmBus missing — virtual controller disabled".to_string(), RED)
                    } else if state.running {
                        (format!("Server running on port {}", self.controller.port()), MUTED)
                    } else if !state.error_message.is_empty() {
                        (format!("Server error: {}", state.error_message), RED)
                    } else {
                        ("Server stopped".to_string(), MUTED)
                    };
                    ui.label(RichText::new(txt).size(11.5).color(col));

                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        let lbl = if !state.vigem_ok {
                            "Unavailable"
                        } else if state.running {
                            "Stop server"
                        } else {
                            "Start server"
                        };
                        if ui
                            .add_enabled(
                                state.vigem_ok,
                                egui::Button::new(RichText::new(lbl).strong()).min_size(Vec2::new(104.0, 26.0)),
                            )
                            .clicked()
                        {
                            if state.running {
                                self.controller.stop(false);
                            } else if !self.controller.start() {
                                let st = self.controller.get_state();
                                if !st.vigem_ok {
                                    self.vigem_error_details = st.error_message;
                                    self.show_vigem_modal = true;
                                }
                            }
                        }
                    });
                });
            });

        if self.show_firewall_modal {
            egui::Window::new("Windows Firewall Rule")
                .collapsible(false)
                .resizable(false)
                .anchor(Align2::CENTER_CENTER, Vec2::ZERO)
                .fixed_size(Vec2::new(440.0, 170.0))
                .show(ctx, |ui| {
                    ui.label(RichText::new("PowerShell command copied to clipboard.").size(14.0).strong());
                    ui.label("Run it in an Administrator PowerShell to allow TCP port 8000:");
                    let mut cmd = FIREWALL_CMD.to_string();
                    ui.add(
                        egui::TextEdit::multiline(&mut cmd)
                            .font(FontId::monospace(11.0))
                            .desired_width(f32::INFINITY)
                            .desired_rows(3)
                            .interactive(false),
                    );
                    if ui.button("Close").clicked() {
                        self.show_firewall_modal = false;
                    }
                });
        }

        if self.show_vigem_modal {
            egui::Window::new("ViGEmBus Driver Required")
                .collapsible(false)
                .resizable(false)
                .anchor(Align2::CENTER_CENTER, Vec2::ZERO)
                .fixed_size(Vec2::new(440.0, 180.0))
                .show(ctx, |ui| {
                    ui.label(RichText::new("ViGEmBus driver not detected").size(15.0).strong().color(RED));
                    ui.label(format!(
                        "GyroWheel needs the ViGEmBus driver to create a virtual Xbox 360 controller.\n\n{VIGEM_DOWNLOAD_URL}"
                    ));
                    if !self.vigem_error_details.is_empty() {
                        ui.label(RichText::new(&self.vigem_error_details).size(11.0).color(MUTED));
                    }
                    ui.horizontal(|ui| {
                        if ui.button("Open download page").clicked() {
                            let _ = open::that(VIGEM_DOWNLOAD_URL);
                        }
                        if ui.button("Close").clicked() {
                            self.show_vigem_modal = false;
                        }
                    });
                });
        }
    }

    fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {
        self.controller.stop(true);
    }
}
