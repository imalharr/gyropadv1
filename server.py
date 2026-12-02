import asyncio
from collections import deque
import json
import os
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from aiohttp import WSMsgType, web
import psutil

from certgen import ensure_cert, get_lan_ip
from layouts import LayoutsManager
from pad import (
    SettingsManager,
    ViGEmBusNotFoundError,
    WheelPad,
    disable_high_res_timer,
    enable_high_res_timer,
)
from paths import get_resource_dir

STATIC_INDEX = get_resource_dir() / "static" / "index.html"
WATCHDOG_TIMEOUT_SEC = 0.400  # 400 ms
DEFAULT_PORT = 8000
PAD_TARGET_HZ = 120.0
PAD_FRAME_PERIOD = 1.0 / PAD_TARGET_HZ

FIREWALL_CMD = (
    'New-NetFirewallRule -DisplayName "GyroWheel HTTPS 8000" '
    '-Direction Inbound -LocalPort 8000 -Protocol TCP -Action Allow'
)


@dataclass(frozen=True)
class LiveState:
    connected: bool
    steer: float
    gas: float
    brake: float
    buttons_mask: int
    last_packet_time: float
    lan_ip: str
    port: int
    running: bool
    vigem_ok: bool
    active_layout: str
    error_message: str


@dataclass(frozen=True)
class StatsSnapshot:
    rtt_ms: float
    phone_fps: float
    skipped_frames: int
    pad_hz: float
    cpu_percent: float
    ram_mb: float
    uptime_sec: float


class LatestFrameSlot:
    """
    Single shared overwrite slot between the WebSocket receiver and the 120 Hz pad thread.
    Never queues frames; drops out-of-order frames with seq <= last_seq.
    """

    __slots__ = (
        "seq",
        "client_ts",
        "recv_perf",
        "roll",
        "buttons_mask",
        "axes",
        "keys",
        "gyro_mode",
        "connected",
        "skipped_frames",
        "rtt_ms",
        "frame_timestamps",
    )

    def __init__(self, initial_gyro_mode: str = "left_stick_x") -> None:
        self.seq: int = -1
        self.client_ts: float = 0.0
        self.recv_perf: float = 0.0
        self.roll: float = 0.0
        self.buttons_mask: int = 0
        self.axes: tuple[int, int, int, int, int, int] = (0, 0, 0, 0, 0, 0)
        self.keys: tuple[str, ...] = ()
        self.gyro_mode: str = initial_gyro_mode
        self.connected: bool = False
        self.skipped_frames: int = 0
        self.rtt_ms: float = 0.0
        self.frame_timestamps: deque[float] = deque(maxlen=120)

    def reset_session(self) -> None:
        self.seq = -1
        self.recv_perf = 0.0
        self.roll = 0.0
        self.buttons_mask = 0
        self.axes = (0, 0, 0, 0, 0, 0)
        self.keys = ()
        self.connected = False
        self.skipped_frames = 0
        self.rtt_ms = 0.0
        self.frame_timestamps.clear()


class GyroWheelServer:
    def __init__(
        self,
        pad: WheelPad,
        slot: LatestFrameSlot,
        layouts: LayoutsManager,
        cert_path: Path,
        key_path: Path,
        lan_ip: str,
        port: int = DEFAULT_PORT,
        stats_provider=None,
    ) -> None:
        self.pad = pad
        self.slot = slot
        self.layouts = layouts
        self.cert_path = cert_path
        self.key_path = key_path
        self.lan_ip = lan_ip
        self.port = port
        self._stats_provider = stats_provider

        self.active_ws: web.WebSocketResponse | None = None
        self.ever_received_connection: bool = False
        self._firewall_hint_task: asyncio.Task | None = None

    async def handle_index(self, request: web.Request) -> web.StreamResponse:
        self.ever_received_connection = True
        if not STATIC_INDEX.exists():
            return web.Response(status=404, text="static/index.html not found")
        return web.FileResponse(
            STATIC_INDEX,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            },
        )

    async def handle_get_layouts(self, request: web.Request) -> web.Response:
        self.ever_received_connection = True
        return web.json_response(self.layouts.get_all())

    async def handle_put_layouts(self, request: web.Request) -> web.Response:
        self.ever_received_connection = True
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)
        saved = self.layouts.save_all(body)
        self.slot.gyro_mode = self.layouts.get_active_gyro_mode()
        return web.json_response(saved)

    async def handle_get_stats(self, request: web.Request) -> web.Response:
        if self._stats_provider is not None:
            st: StatsSnapshot = self._stats_provider()
            return web.json_response(
                {
                    "rtt_ms": round(st.rtt_ms, 2),
                    "phone_fps": round(st.phone_fps, 1),
                    "skipped_frames": st.skipped_frames,
                    "pad_hz": round(st.pad_hz, 1),
                    "cpu_percent": round(st.cpu_percent, 1),
                    "ram_mb": round(st.ram_mb, 1),
                    "uptime_sec": round(st.uptime_sec, 1),
                    "connected": self.slot.connected,
                }
            )
        return web.json_response({"connected": self.slot.connected})

    async def push_layouts_to_phone(self) -> None:
        ws = self.active_ws
        if ws is not None and not ws.closed:
            try:
                await ws.send_str(
                    json.dumps(
                        {"type": "layouts", "data": self.layouts.get_all()},
                        separators=(",", ":"),
                    )
                )
            except Exception:
                pass

    async def handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        self.ever_received_connection = True

        # Enforce only one phone at a time
        if self.active_ws is not None and not self.active_ws.closed:
            ws_reject = web.WebSocketResponse(compress=False)
            await ws_reject.prepare(request)
            await ws_reject.send_str('{"error":"busy"}')
            await ws_reject.close(code=4001, message=b"Only one phone allowed at a time")
            return ws_reject

        # compress=False disables permessage-deflate for lowest CPU/latency
        ws = web.WebSocketResponse(compress=False, heartbeat=None)
        await ws.prepare(request)

        # Enable TCP_NODELAY on the underlying socket
        transport = request.transport
        if transport is not None:
            sock = transport.get_extra_info("socket")
            if sock is not None:
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass

        self.active_ws = ws
        self.slot.reset_session()
        self.slot.gyro_mode = self.layouts.get_active_gyro_mode()
        self.slot.connected = True
        self.slot.recv_perf = time.perf_counter()

        slot = self.slot
        loads = json.loads

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = loads(msg.data)
                    except ValueError:
                        continue
                    if not isinstance(data, dict):
                        continue

                    # 1. Fast path: Phase 3 compact frame {s, t, r, b, a, k?}
                    if "s" in data:
                        seq = int(data["s"])
                        # Drop stale/out-of-order frames (allow seq reset on wrap/reconnect)
                        if seq <= slot.seq and (slot.seq - seq) < 100000:
                            continue
                        slot.seq = seq
                        now_perf = time.perf_counter()
                        slot.recv_perf = now_perf
                        slot.frame_timestamps.append(now_perf)
                        slot.client_ts = float(data.get("t", 0.0))
                        slot.roll = float(data.get("r", 0.0))
                        slot.buttons_mask = int(data.get("b", 0))

                        raw_a = data.get("a")
                        if isinstance(raw_a, list) and len(raw_a) >= 6:
                            slot.axes = (
                                int(raw_a[0]),
                                int(raw_a[1]),
                                int(raw_a[2]),
                                int(raw_a[3]),
                                int(raw_a[4]),
                                int(raw_a[5]),
                            )

                        raw_k = data.get("k")
                        if isinstance(raw_k, list) and raw_k:
                            slot.keys = tuple(str(x) for x in raw_k[:16])
                        else:
                            slot.keys = ()

                        if "g" in data:
                            slot.gyro_mode = str(data["g"])
                        continue

                    # 2. Ping/pong {p: t, rtt?: ms, sk?: int}
                    if "p" in data:
                        if "rtt" in data:
                            try:
                                slot.rtt_ms = float(data["rtt"])
                            except (TypeError, ValueError):
                                pass
                        if "sk" in data:
                            try:
                                slot.skipped_frames = int(data["sk"])
                            except (TypeError, ValueError):
                                pass
                        await ws.send_str(f'{{"p":{data["p"]}}}')
                        continue

                    # 3. Calibrate command
                    if data.get("cmd") == "calibrate" or data.get("c") == 1:
                        offset = self.pad.calibrate()
                        await ws.send_str(f'{{"event":"calibrated","offset":{offset:.2f}}}')
                        continue

                    # 4. Backwards-compatible legacy packet {roll, gas, brake}
                    if "roll" in data:
                        now_perf = time.perf_counter()
                        slot.recv_perf = now_perf
                        slot.frame_timestamps.append(now_perf)
                        slot.roll = float(data["roll"])
                        lt = 1000 if int(data.get("brake", 0)) else 0
                        rt = 1000 if int(data.get("gas", 0)) else 0
                        slot.axes = (lt, rt, 0, 0, 0, 0)
                        slot.buttons_mask = 0
                        slot.keys = ()

                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            if self.active_ws is ws:
                self.active_ws = None
                self.slot.reset_session()
                self.pad.reset()

        return ws

    async def _firewall_hint_loop(self) -> None:
        await asyncio.sleep(20.0)
        if not self.ever_received_connection and self.lan_ip != "127.0.0.1":
            print("\n[network] No phone connection received yet.")
            print(f"[network] If https://{self.lan_ip}:{self.port} times out on your phone,")
            print("[network] port 8000 may be blocked by Windows Defender Firewall.")
            print("[network] Run this in an Administrator PowerShell window to allow it:\n")
            print(f"  {FIREWALL_CMD}\n")

    async def start(self) -> web.AppRunner:
        app = web.Application()
        app.router.add_get("/", self.handle_index)
        app.router.add_get("/ws", self.handle_ws)
        app.router.add_get("/api/layouts", self.handle_get_layouts)
        app.router.add_put("/api/layouts", self.handle_put_layouts)
        app.router.add_get("/api/stats", self.handle_get_stats)

        ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ssl_ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))

        runner = web.AppRunner(app, access_log=None, tcp_keepalive=True)
        await runner.setup()

        try:
            site = web.TCPSite(runner, host="0.0.0.0", port=self.port, ssl_context=ssl_ctx)
            await site.start()
        except OSError as exc:
            print(f"\n[server] ERROR: Could not bind to TCP port {self.port}: {exc}")
            print("[server] If the port is blocked by Windows Firewall, run as Administrator:")
            print(f"  {FIREWALL_CMD}\n")
            await runner.cleanup()
            raise

        self._firewall_hint_task = asyncio.create_task(self._firewall_hint_loop())
        return runner

    async def stop(self, runner: web.AppRunner) -> None:
        if self._firewall_hint_task is not None:
            self._firewall_hint_task.cancel()
        if self.active_ws is not None and not self.active_ws.closed:
            await self.active_ws.close(code=1001, message=b"Server shutting down")
        self.slot.reset_session()
        self.pad.reset()
        await runner.cleanup()


class GyroWheelController:
    """
    Thread-safe controller managing:
      1. Dedicated 120 Hz Pad Thread (perf_counter hybrid sleep + spin, completely GUI-free)
      2. Background Asyncio HTTPS/WebSocket Server Thread
      3. Process & telemetry Stats Snapshot
    """

    def __init__(self, port: int = DEFAULT_PORT, exit_on_vigem_error: bool = False) -> None:
        self._lock = threading.Lock()
        self.settings = SettingsManager()
        self.layouts = LayoutsManager()
        self.port = port
        self._exit_on_vigem_error = exit_on_vigem_error

        self.slot = LatestFrameSlot(initial_gyro_mode=self.layouts.get_active_gyro_mode())
        self._lan_ip: str = get_lan_ip()
        self._running: bool = False
        self._vigem_ok: bool = False
        self._error_message: str = ""
        self._start_perf: float = time.perf_counter()

        self.pad: WheelPad | None = None
        self.server: GyroWheelServer | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server_thread: threading.Thread | None = None
        self._pad_thread: threading.Thread | None = None
        self._pad_stop_flag: bool = False
        self._stop_event: asyncio.Event | None = None
        self._ip_monitor_task: asyncio.Task | None = None
        self._started_event = threading.Event()

        # Rolling pad loop rate tracking
        self._pad_hz: float = 0.0
        self._process = psutil.Process(os.getpid())
        try:
            self._process.cpu_percent(interval=None)
        except Exception:
            pass
        self._last_proc_sample_perf: float = 0.0
        self._cached_cpu_pct: float = 0.0
        self._cached_ram_mb: float = 0.0

    def check_vigem(self) -> bool:
        """Initialize the virtual pad if not already initialized. Returns True if ViGEmBus is ready."""
        with self._lock:
            if self.pad is not None and self.pad.gamepad is not None:
                self._vigem_ok = True
                return True
        try:
            pad = WheelPad(self.settings, exit_on_error=self._exit_on_vigem_error)
            with self._lock:
                self.pad = pad
                self._vigem_ok = True
                self._error_message = ""
            return True
        except ViGEmBusNotFoundError as exc:
            with self._lock:
                self._vigem_ok = False
                self._error_message = str(exc)
            return False

    def get_state(self) -> LiveState:
        """Return a thread-safe snapshot of the controller's live state for the 30 fps GUI loop."""
        with self._lock:
            pad = self.pad
            steer = pad.last_steer_out if pad is not None else 0.0
            gas = pad.last_gas_out if pad is not None else 0.0
            brake = pad.last_brake_out if pad is not None else 0.0
            btns = pad.last_buttons_mask if pad is not None else 0
            return LiveState(
                connected=self.slot.connected,
                steer=steer,
                gas=gas,
                brake=brake,
                buttons_mask=btns,
                last_packet_time=self.slot.recv_perf,
                lan_ip=self._lan_ip,
                port=self.port,
                running=self._running,
                vigem_ok=self._vigem_ok,
                active_layout=self.layouts.get_active_name(),
                error_message=self._error_message,
            )

    def get_stats(self) -> StatsSnapshot:
        """Return a thread-safe snapshot of telemetry and process stats (updated at ~2 Hz)."""
        now = time.perf_counter()
        if (now - self._last_proc_sample_perf) >= 0.45:
            self._last_proc_sample_perf = now
            try:
                # Divide by logical CPU count to match Task Manager percentage or show raw process %
                raw_cpu = self._process.cpu_percent(interval=None)
                ncpu = psutil.cpu_count() or 1
                self._cached_cpu_pct = raw_cpu / ncpu
                self._cached_ram_mb = self._process.memory_info().rss / (1024.0 * 1024.0)
            except Exception:
                pass

        # Calculate phone frame rate over the last 1.0 second window
        ts_deque = self.slot.frame_timestamps
        phone_fps = 0.0
        if self.slot.connected and len(ts_deque) >= 2:
            age = now - ts_deque[-1]
            if age <= 1.0:
                span = ts_deque[-1] - ts_deque[0]
                if span > 0.05:
                    phone_fps = (len(ts_deque) - 1) / span

        uptime = max(0.0, now - self._start_perf) if self._running else 0.0

        return StatsSnapshot(
            rtt_ms=self.slot.rtt_ms if self.slot.connected else 0.0,
            phone_fps=phone_fps,
            skipped_frames=self.slot.skipped_frames,
            pad_hz=self._pad_hz if self._running else 0.0,
            cpu_percent=self._cached_cpu_pct,
            ram_mb=self._cached_ram_mb,
            uptime_sec=uptime,
        )

    @property
    def url(self) -> str:
        state = self.get_state()
        return f"https://{state.lan_ip}:{state.port}"

    def calibrate(self) -> float | None:
        with self._lock:
            pad = self.pad
        if pad is None:
            return None
        return pad.calibrate()

    def set_active_layout(self, layout_name: str) -> None:
        self.layouts.set_active(layout_name)
        self.slot.gyro_mode = self.layouts.get_active_gyro_mode()
        loop = self._loop
        srv = self.server
        if loop is not None and srv is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(srv.push_layouts_to_phone(), loop)

    def _pad_loop_main(self) -> None:
        """
        Dedicated 120 Hz hardware update thread.
        Uses perf_counter hybrid sleep + short spin for exact timing.
        Completely free of any GUI or logging calls.
        """
        enable_high_res_timer()
        slot = self.slot
        next_tick = time.perf_counter()
        last_step = next_tick
        loop_count = 0
        rate_window_start = next_tick

        try:
            while not self._pad_stop_flag:
                now = time.perf_counter()
                dt = now - last_step
                last_step = now

                pad = self.pad
                if pad is not None:
                    if slot.connected and slot.recv_perf > 0.0:
                        if (now - slot.recv_perf) > WATCHDOG_TIMEOUT_SEC:
                            if not pad.is_neutral or pad.smoothed_steer != 0.0:
                                pad.reset()
                        else:
                            pad.step_frame(
                                roll=slot.roll,
                                buttons_mask=slot.buttons_mask,
                                axes=slot.axes,
                                keys=slot.keys,
                                gyro_mode=slot.gyro_mode,
                                dt=dt,
                            )
                    else:
                        if not pad.is_neutral or pad.smoothed_steer != 0.0:
                            pad.reset()

                loop_count += 1
                elapsed_window = now - rate_window_start
                if elapsed_window >= 0.5:
                    self._pad_hz = loop_count / elapsed_window
                    loop_count = 0
                    rate_window_start = now

                # Hybrid sleep + short spin to next 120 Hz tick
                next_tick += PAD_FRAME_PERIOD
                now_after = time.perf_counter()
                remaining = next_tick - now_after
                if remaining < -PAD_FRAME_PERIOD:
                    # Catch up without burst if system stalled
                    next_tick = now_after + PAD_FRAME_PERIOD
                    remaining = PAD_FRAME_PERIOD

                if remaining > 0.002:
                    time.sleep(remaining - 0.0015)

                while time.perf_counter() < next_tick:
                    pass
        finally:
            disable_high_res_timer()

    def start(self, timeout: float = 10.0) -> bool:
        """Start the 120 Hz pad thread and background asyncio HTTPS/WebSocket server thread."""
        with self._lock:
            if self._running:
                return True

        if not self.check_vigem():
            return False

        self._start_perf = time.perf_counter()
        self._pad_stop_flag = False
        self._pad_thread = threading.Thread(
            target=self._pad_loop_main,
            name="GyroWheelPadThread120Hz",
            daemon=True,
        )
        self._pad_thread.start()

        self._started_event.clear()
        self._server_thread = threading.Thread(
            target=self._server_thread_main,
            name="GyroWheelServerThread",
            daemon=True,
        )
        self._server_thread.start()
        self._started_event.wait(timeout=timeout)
        return self.get_state().running

    def _server_thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._async_run())
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            loop.close()
            self._loop = None

    async def _ip_monitor_loop(self) -> None:
        while True:
            await asyncio.sleep(3.0)
            current_ip = get_lan_ip()
            with self._lock:
                prev_ip = self._lan_ip
            if current_ip != prev_ip:
                try:
                    ensure_cert(current_ip)
                except Exception:
                    pass
                with self._lock:
                    self._lan_ip = current_ip

    async def _async_run(self) -> None:
        self._stop_event = asyncio.Event()
        runner = None
        try:
            cert_path, key_path, lan_ip = ensure_cert()
            with self._lock:
                self._lan_ip = lan_ip
                pad = self.pad

            assert pad is not None
            self.server = GyroWheelServer(
                pad=pad,
                slot=self.slot,
                layouts=self.layouts,
                cert_path=cert_path,
                key_path=key_path,
                lan_ip=lan_ip,
                port=self.port,
                stats_provider=self.get_stats,
            )
            runner = await self.server.start()
            self._ip_monitor_task = asyncio.create_task(self._ip_monitor_loop())

            with self._lock:
                self._running = True
                self._error_message = ""
            self._started_event.set()

            await self._stop_event.wait()
        except Exception as exc:
            with self._lock:
                self._running = False
                self._error_message = str(exc)
            self._started_event.set()
        finally:
            if self._ip_monitor_task is not None:
                self._ip_monitor_task.cancel()
            if self.server is not None and runner is not None:
                try:
                    await self.server.stop(runner)
                except Exception:
                    pass
            with self._lock:
                self._running = False
            self.slot.reset_session()

    def stop(self, release_pad: bool = True) -> None:
        """Stop the 120 Hz pad thread, background server, and release virtual pad + keyboard keys."""
        self._pad_stop_flag = True
        if self._pad_thread is not None and self._pad_thread.is_alive():
            self._pad_thread.join(timeout=2.0)
        self._pad_thread = None
        self._pad_hz = 0.0

        loop = self._loop
        stop_ev = self._stop_event
        if loop is not None and stop_ev is not None and loop.is_running():
            loop.call_soon_threadsafe(stop_ev.set)

        if self._server_thread is not None and self._server_thread.is_alive():
            self._server_thread.join(timeout=5.0)
        self._server_thread = None

        with self._lock:
            pad = self.pad
            if release_pad and pad is not None:
                pad.close()
                self.pad = None
                self._vigem_ok = False
            elif pad is not None:
                pad.reset()
            self._running = False
        self.slot.reset_session()
