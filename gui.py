import threading
import time
import tkinter as tk
import webbrowser
import customtkinter as ctk
import pystray
import qrcode
from PIL import Image

from pad import DEFAULT_SETTINGS, VIGEM_DOWNLOAD_URL
from paths import create_wheel_icon_image, ensure_icon_files, get_appdata_dir
from server import FIREWALL_CMD, GyroWheelController

WINDOW_TITLE = "GyroWheel"
WINDOW_WIDTH = 520
WINDOW_HEIGHT = 640
UI_REFRESH_MS = 33  # ~30 fps single polling loop
STATS_REFRESH_SEC = 0.5  # 2 Hz stats update


def _format_uptime(seconds: float) -> str:
    total = int(max(0, seconds))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


class GyroWheelApp(ctk.CTk):
    def __init__(self, controller: GyroWheelController) -> None:
        super().__init__()
        self.controller = controller
        self._quitting = False
        self._in_tray = False
        self._poll_after_id: str | None = None
        self._last_stats_update_mono: float = 0.0

        # Cached widget values to avoid redundant Tk configure/redraw calls
        self._current_qr_url = ""
        self._prev_connected: bool | None = None
        self._prev_bars: tuple[int, int, int] | None = None
        self._prev_steer_text: str = ""
        self._prev_offset_text: str = ""
        self._prev_layout_names: tuple[str, ...] = ()
        self._prev_active_layout: str = ""
        self._prev_stats_text: dict[str, str] = {}

        self._tray_icon: pystray.Icon | None = None
        self._tray_thread: threading.Thread | None = None

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title(WINDOW_TITLE)
        self.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self.resizable(False, False)
        self.configure(fg_color="#121212")

        try:
            ico_path, _ = ensure_icon_files(get_appdata_dir())
            self.iconbitmap(str(ico_path))
        except Exception:
            pass

        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

        self._build_ui()
        self._load_settings_into_controls()
        self._start_tray()

        self.after(80, self._startup_check_and_run)
        self._schedule_next_poll()

    def _build_ui(self) -> None:
        # 1. Header: App Name + Status Indicator
        header = ctk.CTkFrame(self, fg_color="#1a1a1a", corner_radius=6, height=38)
        header.pack(fill="x", padx=12, pady=(8, 6))
        header.pack_propagate(False)

        title_lbl = ctk.CTkLabel(
            header,
            text="GYROWHEEL",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color="#f0f0f0",
        )
        title_lbl.pack(side="left", padx=12)

        status_frame = ctk.CTkFrame(header, fg_color="transparent")
        status_frame.pack(side="right", padx=12)

        self.status_dot_canvas = tk.Canvas(
            status_frame,
            width=12,
            height=12,
            bg="#1a1a1a",
            highlightthickness=0,
        )
        self.status_dot_canvas.pack(side="left", padx=(0, 8))
        self.status_dot_id = self.status_dot_canvas.create_oval(1, 1, 11, 11, fill="#707070", outline="")

        self.status_label = ctk.CTkLabel(
            status_frame,
            text="Waiting for phone",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#b0b0b0",
        )
        self.status_label.pack(side="left")

        # 2. Top Content Row: QR Code + URL/Copy (left) and Live Preview (right)
        top_row = ctk.CTkFrame(self, fg_color="transparent")
        top_row.pack(fill="x", padx=12, pady=(0, 6))

        qr_card = ctk.CTkFrame(top_row, fg_color="#1a1a1a", corner_radius=6, width=246, height=198)
        qr_card.pack(side="left", fill="y", padx=(0, 6))
        qr_card.pack_propagate(False)

        self.qr_label = ctk.CTkLabel(qr_card, text="", width=144, height=144)
        self.qr_label.pack(pady=(8, 4))

        url_row = ctk.CTkFrame(qr_card, fg_color="transparent")
        url_row.pack(fill="x", padx=8, pady=(2, 6))

        self.url_entry = ctk.CTkEntry(
            url_row,
            height=26,
            font=ctk.CTkFont(family="Consolas", size=11),
            fg_color="#111111",
            border_color="#333333",
            text_color="#e0e0e0",
        )
        self.url_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.url_entry.configure(state="readonly")

        self.copy_url_btn = ctk.CTkButton(
            url_row,
            text="Copy",
            width=50,
            height=26,
            fg_color="#2d2d2d",
            hover_color="#3d3d3d",
            text_color="#f0f0f0",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._copy_url,
        )
        self.copy_url_btn.pack(side="right")

        # Right Card: Live Preview
        preview_card = ctk.CTkFrame(top_row, fg_color="#1a1a1a", corner_radius=6, height=198)
        preview_card.pack(side="left", fill="both", expand=True)
        preview_card.pack_propagate(False)

        ctk.CTkLabel(
            preview_card,
            text="LIVE INPUT PREVIEW",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#a0a0a0",
        ).pack(pady=(8, 2))

        steer_hdr = ctk.CTkFrame(preview_card, fg_color="transparent")
        steer_hdr.pack(fill="x", padx=12)
        ctk.CTkLabel(
            steer_hdr,
            text="STEERING",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#cccccc",
        ).pack(side="left")
        self.steer_val_lbl = ctk.CTkLabel(
            steer_hdr,
            text="+0.00",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color="#cccccc",
        )
        self.steer_val_lbl.pack(side="right")

        self.steer_canvas = tk.Canvas(
            preview_card,
            width=210,
            height=18,
            bg="#101010",
            highlightthickness=1,
            highlightbackground="#333333",
        )
        self.steer_canvas.pack(padx=12, pady=(2, 8))

        pedals_row = ctk.CTkFrame(preview_card, fg_color="transparent")
        pedals_row.pack(fill="both", expand=True, padx=12, pady=(0, 6))

        brake_col = ctk.CTkFrame(pedals_row, fg_color="transparent")
        brake_col.pack(side="left", expand=True, fill="both")
        self.brake_canvas = tk.Canvas(
            brake_col,
            width=36,
            height=76,
            bg="#101010",
            highlightthickness=1,
            highlightbackground="#333333",
        )
        self.brake_canvas.pack(pady=(0, 2))
        ctk.CTkLabel(
            brake_col,
            text="BRAKE",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color="#cccccc",
        ).pack()

        gas_col = ctk.CTkFrame(pedals_row, fg_color="transparent")
        gas_col.pack(side="right", expand=True, fill="both")
        self.gas_canvas = tk.Canvas(
            gas_col,
            width=36,
            height=76,
            bg="#101010",
            highlightthickness=1,
            highlightbackground="#333333",
        )
        self.gas_canvas.pack(pady=(0, 2))
        ctk.CTkLabel(
            gas_col,
            text="GAS",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color="#cccccc",
        ).pack()

        # 3. Settings + Active Layout Section
        settings_card = ctk.CTkFrame(self, fg_color="#1a1a1a", corner_radius=6)
        settings_card.pack(fill="x", padx=12, pady=(0, 6))

        hdr_row = ctk.CTkFrame(settings_card, fg_color="transparent")
        hdr_row.pack(fill="x", padx=12, pady=(8, 4))

        ctk.CTkLabel(
            hdr_row,
            text="STEERING & LAYOUT",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#a0a0a0",
        ).pack(side="left")

        layout_pick_frame = ctk.CTkFrame(hdr_row, fg_color="transparent")
        layout_pick_frame.pack(side="right")

        ctk.CTkLabel(
            layout_pick_frame,
            text="Phone Layout:",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#cccccc",
        ).pack(side="left", padx=(0, 6))

        layout_names = self.controller.layouts.get_layout_names()
        active_layout = self.controller.layouts.get_active_name()
        self._prev_layout_names = tuple(layout_names)
        self._prev_active_layout = active_layout

        self.layout_option = ctk.CTkOptionMenu(
            layout_pick_frame,
            values=layout_names,
            width=136,
            height=24,
            fg_color="#2a2a2a",
            button_color="#383838",
            button_hover_color="#484848",
            text_color="#f0f0f0",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_layout_picked,
        )
        self.layout_option.set(active_layout)
        self.layout_option.pack(side="right")

        self.max_angle_slider, self.max_angle_val_lbl = self._create_slider_row(
            parent=settings_card,
            label_text="Max Angle (deg)",
            from_=5.0,
            to=90.0,
            steps=85,
            command=self._on_max_angle_changed,
        )

        self.deadzone_slider, self.deadzone_val_lbl = self._create_slider_row(
            parent=settings_card,
            label_text="Deadzone (deg)",
            from_=0.0,
            to=10.0,
            steps=100,
            command=self._on_deadzone_changed,
        )

        self.smoothing_slider, self.smoothing_val_lbl = self._create_slider_row(
            parent=settings_card,
            label_text="Smoothing",
            from_=0.05,
            to=1.0,
            steps=95,
            command=self._on_smoothing_changed,
        )

        invert_row = ctk.CTkFrame(settings_card, fg_color="transparent")
        invert_row.pack(fill="x", padx=12, pady=(4, 8))

        self.invert_switch = ctk.CTkSwitch(
            invert_row,
            text="Invert Steering Axis",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#e0e0e0",
            progress_color="#2b7de9",
            command=self._on_invert_changed,
        )
        self.invert_switch.pack(side="left")

        self.offset_lbl = ctk.CTkLabel(
            invert_row,
            text="Center Offset: +0.0°",
            font=ctk.CTkFont(family="Consolas", size=11),
            text_color="#999999",
        )
        self.offset_lbl.pack(side="right")

        # 4. Telemetry & Process Stats Panel (updates at 2 Hz)
        stats_card = ctk.CTkFrame(self, fg_color="#1a1a1a", corner_radius=6)
        stats_card.pack(fill="x", padx=12, pady=(0, 6))

        stats_grid = ctk.CTkFrame(stats_card, fg_color="transparent")
        stats_grid.pack(fill="x", padx=12, pady=6)

        self.stat_labels: dict[str, ctk.CTkLabel] = {}
        stat_defs = [
            ("rtt", "RTT: -- ms"),
            ("fps", "Phone: 0.0 fps"),
            ("skip", "Skipped: 0"),
            ("pad_hz", "Pad: 0 Hz"),
            ("cpu", "CPU: 0.0%"),
            ("ram", "RAM: 0.0 MB"),
            ("up", "Up: 00:00"),
        ]
        row1 = ctk.CTkFrame(stats_grid, fg_color="transparent")
        row1.pack(fill="x", pady=(0, 2))
        row2 = ctk.CTkFrame(stats_grid, fg_color="transparent")
        row2.pack(fill="x")

        for idx, (key, default_txt) in enumerate(stat_defs):
            parent_row = row1 if idx < 4 else row2
            lbl = ctk.CTkLabel(
                parent_row,
                text=default_txt,
                font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
                text_color="#cccccc",
            )
            lbl.pack(side="left", expand=True, anchor="w")
            self.stat_labels[key] = lbl
            self._prev_stats_text[key] = default_txt

        # 5. Action Buttons Row
        btn_card = ctk.CTkFrame(self, fg_color="#1a1a1a", corner_radius=6)
        btn_card.pack(fill="x", padx=12, pady=(0, 6))

        btn_row = ctk.CTkFrame(btn_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=10, pady=8)

        self.calibrate_btn = ctk.CTkButton(
            btn_row,
            text="Calibrate",
            height=32,
            fg_color="#2b7de9",
            hover_color="#1f64c2",
            text_color="#ffffff",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_calibrate_clicked,
        )
        self.calibrate_btn.pack(side="left", expand=True, fill="x", padx=(0, 5))

        self.reset_btn = ctk.CTkButton(
            btn_row,
            text="Reset to defaults",
            height=32,
            fg_color="#2d2d2d",
            hover_color="#3d3d3d",
            text_color="#f0f0f0",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_reset_defaults_clicked,
        )
        self.reset_btn.pack(side="left", expand=True, fill="x", padx=5)

        self.firewall_btn = ctk.CTkButton(
            btn_row,
            text="Open firewall rule",
            height=32,
            fg_color="#2d2d2d",
            hover_color="#3d3d3d",
            text_color="#f0f0f0",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_firewall_clicked,
        )
        self.firewall_btn.pack(side="left", expand=True, fill="x", padx=(5, 0))

        # 6. Footer Server Status / Start-Stop toggle
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=14, pady=(0, 6))

        self.server_state_lbl = ctk.CTkLabel(
            footer,
            text="Server: Starting...",
            font=ctk.CTkFont(size=11),
            text_color="#888888",
        )
        self.server_state_lbl.pack(side="left")

        self.toggle_server_btn = ctk.CTkButton(
            footer,
            text="Stop Server",
            width=104,
            height=24,
            fg_color="#2d2d2d",
            hover_color="#3d3d3d",
            text_color="#e0e0e0",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_toggle_server,
        )
        self.toggle_server_btn.pack(side="right")

    def _create_slider_row(self, parent, label_text: str, from_: float, to: float, steps: int, command):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=3)

        lbl = ctk.CTkLabel(
            row,
            text=label_text,
            width=124,
            anchor="w",
            font=ctk.CTkFont(size=12),
            text_color="#e0e0e0",
        )
        lbl.pack(side="left")

        val_lbl = ctk.CTkLabel(
            row,
            text="",
            width=48,
            anchor="e",
            font=ctk.CTkFont(family="Consolas", size=12, weight="bold"),
            text_color="#f0f0f0",
        )
        val_lbl.pack(side="right")

        slider = ctk.CTkSlider(
            row,
            from_=from_,
            to=to,
            number_of_steps=steps,
            height=16,
            button_color="#2b7de9",
            button_hover_color="#1f64c2",
            progress_color="#2b7de9",
            command=command,
        )
        slider.pack(side="left", fill="x", expand=True, padx=8)
        return slider, val_lbl

    def _load_settings_into_controls(self) -> None:
        data = self.controller.settings.snapshot()
        max_angle = float(data.get("max_angle", DEFAULT_SETTINGS["max_angle"]))
        deadzone = float(data.get("deadzone", DEFAULT_SETTINGS["deadzone"]))
        smoothing = float(data.get("smoothing", DEFAULT_SETTINGS["smoothing"]))
        invert = bool(data.get("invert", DEFAULT_SETTINGS["invert"]))
        offset = float(data.get("center_offset", 0.0))

        self.max_angle_slider.set(max_angle)
        self.max_angle_val_lbl.configure(text=f"{max_angle:.0f}°")

        self.deadzone_slider.set(deadzone)
        self.deadzone_val_lbl.configure(text=f"{deadzone:.1f}°")

        self.smoothing_slider.set(smoothing)
        self.smoothing_val_lbl.configure(text=f"{smoothing:.2f}")

        if invert:
            self.invert_switch.select()
        else:
            self.invert_switch.deselect()

        offset_txt = f"Center Offset: {offset:+.1f}°"
        self.offset_lbl.configure(text=offset_txt)
        self._prev_offset_text = offset_txt

    def _on_layout_picked(self, choice: str) -> None:
        self._prev_active_layout = choice
        self.controller.set_active_layout(choice)

    def _on_max_angle_changed(self, value: float) -> None:
        rounded = round(float(value), 0)
        self.max_angle_val_lbl.configure(text=f"{rounded:.0f}°")
        self.controller.settings.update_values(max_angle=rounded)

    def _on_deadzone_changed(self, value: float) -> None:
        rounded = round(float(value), 1)
        self.deadzone_val_lbl.configure(text=f"{rounded:.1f}°")
        self.controller.settings.update_values(deadzone=rounded)

    def _on_smoothing_changed(self, value: float) -> None:
        rounded = round(float(value), 2)
        self.smoothing_val_lbl.configure(text=f"{rounded:.2f}")
        self.controller.settings.update_values(smoothing=rounded)

    def _on_invert_changed(self) -> None:
        inv = bool(self.invert_switch.get())
        self.controller.settings.update_values(invert=inv)

    def _on_calibrate_clicked(self) -> None:
        offset = self.controller.calibrate()
        if offset is not None:
            txt = f"Center Offset: {offset:+.1f}°"
            self.offset_lbl.configure(text=txt)
            self._prev_offset_text = txt

    def _on_reset_defaults_clicked(self) -> None:
        self.controller.settings.reset_defaults()
        self._load_settings_into_controls()

    def _copy_url(self) -> None:
        url = self.controller.url
        self.clipboard_clear()
        self.clipboard_append(url)
        self.copy_url_btn.configure(text="Copied")
        self.after(1200, lambda: self.copy_url_btn.configure(text="Copy"))

    def _on_firewall_clicked(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(FIREWALL_CMD)

        dlg = ctk.CTkToplevel(self)
        dlg.title("Windows Firewall Rule")
        dlg.geometry("460x210")
        dlg.resizable(False, False)
        dlg.configure(fg_color="#181818")
        dlg.transient(self)
        dlg.grab_set()

        ctk.CTkLabel(
            dlg,
            text="PowerShell command copied to clipboard.",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color="#f0f0f0",
        ).pack(anchor="w", padx=16, pady=(16, 4))

        ctk.CTkLabel(
            dlg,
            text="Run this command in an Administrator PowerShell window to allow TCP port 8000:",
            font=ctk.CTkFont(size=12),
            text_color="#b0b0b0",
            wraplength=428,
            justify="left",
        ).pack(anchor="w", padx=16, pady=(0, 8))

        box = ctk.CTkTextbox(
            dlg,
            height=62,
            fg_color="#101010",
            border_color="#333333",
            border_width=1,
            text_color="#e0e0e0",
            font=ctk.CTkFont(family="Consolas", size=11),
        )
        box.pack(fill="x", padx=16, pady=(0, 12))
        box.insert("1.0", FIREWALL_CMD)
        box.configure(state="disabled")

        ctk.CTkButton(
            dlg,
            text="Close",
            width=90,
            height=30,
            fg_color="#2b7de9",
            hover_color="#1f64c2",
            command=dlg.destroy,
        ).pack(pady=(0, 12))

    def _show_vigem_missing_dialog(self, details: str) -> None:
        dlg = ctk.CTkToplevel(self)
        dlg.title("ViGEmBus Driver Required")
        dlg.geometry("460x230")
        dlg.resizable(False, False)
        dlg.configure(fg_color="#181818")
        dlg.transient(self)
        dlg.grab_set()

        ctk.CTkLabel(
            dlg,
            text="ViGEmBus Driver Not Detected",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color="#ff5555",
        ).pack(anchor="w", padx=16, pady=(16, 6))

        msg = (
            "GyroWheel requires the ViGEmBus driver to create a virtual Xbox 360 "
            "controller on Windows.\n\n"
            f"Download link:\n{VIGEM_DOWNLOAD_URL}"
        )
        ctk.CTkLabel(
            dlg,
            text=msg,
            font=ctk.CTkFont(size=12),
            text_color="#d0d0d0",
            wraplength=428,
            justify="left",
        ).pack(anchor="w", padx=16, pady=(0, 14))

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkButton(
            btn_row,
            text="Open Download Page",
            fg_color="#2b7de9",
            hover_color="#1f64c2",
            command=lambda: webbrowser.open(VIGEM_DOWNLOAD_URL),
        ).pack(side="left", expand=True, fill="x", padx=(0, 6))

        ctk.CTkButton(
            btn_row,
            text="Close",
            fg_color="#2d2d2d",
            hover_color="#3d3d3d",
            command=dlg.destroy,
        ).pack(side="left", expand=True, fill="x", padx=(6, 0))

    def _startup_check_and_run(self) -> None:
        self._refresh_qr_if_needed(self.controller.url)
        if not self.controller.check_vigem():
            state = self.controller.get_state()
            self.server_state_lbl.configure(
                text="ViGEmBus missing — virtual controller disabled",
                text_color="#e05555",
            )
            self.toggle_server_btn.configure(state="disabled", text="Start Disabled")
            self.calibrate_btn.configure(state="disabled")
            self._show_vigem_missing_dialog(state.error_message)
            return

        started = self.controller.start()
        if started:
            self.server_state_lbl.configure(
                text=f"Server running on port {self.controller.port} (120 Hz pad loop)",
                text_color="#888888",
            )
            self.toggle_server_btn.configure(text="Stop Server", state="normal")
        else:
            state = self.controller.get_state()
            self.server_state_lbl.configure(
                text=f"Server error: {state.error_message}",
                text_color="#e05555",
            )
            self.toggle_server_btn.configure(text="Start Server", state="normal")

    def _on_toggle_server(self) -> None:
        state = self.controller.get_state()
        if state.running:
            self.controller.stop(release_pad=False)
            self.server_state_lbl.configure(text="Server stopped", text_color="#888888")
            self.toggle_server_btn.configure(text="Start Server")
        else:
            if not self.controller.check_vigem():
                self.toggle_server_btn.configure(state="disabled", text="Start Disabled")
                self._show_vigem_missing_dialog(self.controller.get_state().error_message)
                return
            if self.controller.start():
                self.server_state_lbl.configure(
                    text=f"Server running on port {self.controller.port} (120 Hz pad loop)",
                    text_color="#888888",
                )
                self.toggle_server_btn.configure(text="Stop Server")

    def _refresh_qr_if_needed(self, url: str) -> None:
        if url == self._current_qr_url:
            return
        self._current_qr_url = url

        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=8,
            border=2,
        )
        qr.add_data(url)
        qr.make(fit=True)
        pil_qr = qr.make_image(fill_color="white", back_color="black").convert("RGB")
        pil_qr = pil_qr.resize((144, 144), Image.Resampling.NEAREST)

        ctk_img = ctk.CTkImage(light_image=pil_qr, dark_image=pil_qr, size=(144, 144))
        self.qr_label.configure(image=ctk_img)
        self.qr_label._image = ctk_img

        self.url_entry.configure(state="normal")
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, url)
        self.url_entry.configure(state="readonly")

    def _draw_live_bars_if_changed(self, steer: float, brake: float, gas: float) -> None:
        steer_txt = f"{steer:+.2f}"
        if steer_txt != self._prev_steer_text:
            self._prev_steer_text = steer_txt
            self.steer_val_lbl.configure(text=steer_txt)

        w = 210
        h = 18
        mid = w // 2
        bw = 36
        bh = 76

        steer_px = int(steer * (mid - 2)) if abs(steer) > 0.005 else 0
        brake_px = int(brake * (bh - 4)) if brake > 0.005 else 0
        gas_px = int(gas * (bh - 4)) if gas > 0.005 else 0

        bar_key = (steer_px, brake_px, gas_px)
        if bar_key == self._prev_bars:
            return
        self._prev_bars = bar_key

        self.steer_canvas.delete("all")
        self.steer_canvas.create_line(mid, 0, mid, h, fill="#444444", width=1)
        if steer_px != 0:
            x0 = min(mid, mid + steer_px)
            x1 = max(mid, mid + steer_px)
            self.steer_canvas.create_rectangle(x0, 2, x1, h - 2, fill="#2b7de9", outline="")

        self.brake_canvas.delete("all")
        if brake_px > 0:
            self.brake_canvas.create_rectangle(
                3, bh - 2 - brake_px, bw - 3, bh - 2, fill="#d13b3b", outline=""
            )

        self.gas_canvas.delete("all")
        if gas_px > 0:
            self.gas_canvas.create_rectangle(
                3, bh - 2 - gas_px, bw - 3, bh - 2, fill="#26b84c", outline=""
            )

    def _update_stats_panel(self) -> None:
        st = self.controller.get_stats()
        updates = {
            "rtt": f"RTT: {st.rtt_ms:.1f} ms" if st.rtt_ms > 0 else "RTT: -- ms",
            "fps": f"Phone: {st.phone_fps:.1f} fps",
            "skip": f"Skipped: {st.skipped_frames}",
            "pad_hz": f"Pad: {st.pad_hz:.0f} Hz",
            "cpu": f"CPU: {st.cpu_percent:.1f}%",
            "ram": f"RAM: {st.ram_mb:.1f} MB",
            "up": f"Up: {_format_uptime(st.uptime_sec)}",
        }
        for key, txt in updates.items():
            if self._prev_stats_text.get(key) != txt:
                self._prev_stats_text[key] = txt
                self.stat_labels[key].configure(text=txt)

    def _schedule_next_poll(self) -> None:
        if self._quitting or self._in_tray:
            self._poll_after_id = None
            return
        self._poll_after_id = self.after(UI_REFRESH_MS, self._update_live_loop)

    def _update_live_loop(self) -> None:
        self._poll_after_id = None
        if self._quitting or self._in_tray:
            return

        state = self.controller.get_state()
        url = f"https://{state.lan_ip}:{state.port}"
        self._refresh_qr_if_needed(url)

        if state.connected != self._prev_connected:
            self._prev_connected = state.connected
            if state.connected:
                self.status_dot_canvas.itemconfig(self.status_dot_id, fill="#26b84c")
                self.status_label.configure(text="Phone connected", text_color="#e8e8e8")
            else:
                self.status_dot_canvas.itemconfig(self.status_dot_id, fill="#707070")
                self.status_label.configure(text="Waiting for phone", text_color="#b0b0b0")

        self._draw_live_bars_if_changed(state.steer, state.brake, state.gas)

        offset = self.controller.settings.center_offset
        offset_txt = f"Center Offset: {offset:+.1f}°"
        if offset_txt != self._prev_offset_text:
            self._prev_offset_text = offset_txt
            self.offset_lbl.configure(text=offset_txt)

        # Sync layout dropdown if phone added/renamed/switched layouts
        current_names = tuple(self.controller.layouts.get_layout_names())
        if current_names != self._prev_layout_names:
            self._prev_layout_names = current_names
            self.layout_option.configure(values=list(current_names))
        if state.active_layout != self._prev_active_layout:
            self._prev_active_layout = state.active_layout
            self.layout_option.set(state.active_layout)

        # Update Stats panel at 2 Hz
        now_mono = time.monotonic()
        if (now_mono - self._last_stats_update_mono) >= STATS_REFRESH_SEC:
            self._last_stats_update_mono = now_mono
            self._update_stats_panel()

        self._schedule_next_poll()

    # ---------------- System Tray Integration ----------------

    def _start_tray(self) -> None:
        icon_img = create_wheel_icon_image(64)
        menu = pystray.Menu(
            pystray.MenuItem("Show", self._tray_show, default=True),
            pystray.MenuItem("Calibrate", self._tray_calibrate),
            pystray.MenuItem("Quit", self._tray_quit),
        )
        self._tray_icon = pystray.Icon("GyroWheel", icon_img, "GyroWheel", menu)
        self._tray_thread = threading.Thread(
            target=self._tray_icon.run,
            name="GyroWheelTrayThread",
            daemon=True,
        )
        self._tray_thread.start()

    def _tray_show(self, icon=None, item=None) -> None:
        self.after(0, self.show_from_tray)

    def _tray_calibrate(self, icon=None, item=None) -> None:
        self.after(0, self._on_calibrate_clicked)

    def _tray_quit(self, icon=None, item=None) -> None:
        self.after(0, self.quit_app)

    def hide_to_tray(self) -> None:
        """Minimize/hide the main window to the system tray and stop the GUI polling loop completely."""
        self._in_tray = True
        if self._poll_after_id is not None:
            try:
                self.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None
        self.withdraw()

    def show_from_tray(self) -> None:
        """Restore and focus the main window and resume the 30 fps GUI polling loop."""
        was_in_tray = self._in_tray
        self._in_tray = False
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()
        if was_in_tray and self._poll_after_id is None:
            self._update_live_loop()

    def quit_app(self) -> None:
        """Cleanly release virtual Xbox 360 pad + keys, stop server, stop tray icon, and exit."""
        if self._quitting:
            return
        self._quitting = True
        self._in_tray = True

        if self._poll_after_id is not None:
            try:
                self.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None

        try:
            self.controller.stop(release_pad=True)
        except Exception:
            pass

        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
            self._tray_icon = None

        try:
            self.quit()
            self.destroy()
        except Exception:
            pass
