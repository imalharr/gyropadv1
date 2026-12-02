import argparse
import asyncio
from collections import deque
import json
import math
import random
import ssl
import sys
import time
import aiohttp


async def run_soak_test(base_url: str, duration_sec: float, summary_interval: float) -> int:
    ws_url = base_url.rstrip("/").replace("https://", "wss://").replace("http://", "ws://") + "/ws"
    stats_url = base_url.rstrip("/") + "/api/stats"

    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE

    print(
        f"[soak] Connecting to {ws_url} | Duration: {duration_sec:.0f}s "
        f"({duration_sec / 60.0:.1f} min) | Summary every {summary_interval:.0f}s"
    )

    timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=None)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.ws_connect(ws_url, ssl=ssl_ctx, compress=0, heartbeat=None) as ws:
            start_perf = time.perf_counter()
            seq = 0
            skipped_frames = 0
            sent_frames = 0
            last_rtt_ms = 0.0
            window_rtts: deque[float] = deque(maxlen=120)
            all_window_avg_rtts: deque[float] = deque(maxlen=256)
            all_window_rams: deque[float] = deque(maxlen=256)
            running = True

            async def receiver_loop() -> None:
                nonlocal last_rtt_ms, running
                try:
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            try:
                                data = json.loads(msg.data)
                            except ValueError:
                                continue
                            if isinstance(data, dict) and "p" in data:
                                sent_t = float(data["p"])
                                now_ms = (time.perf_counter() - start_perf) * 1000.0
                                rtt = max(0.0, now_ms - sent_t)
                                last_rtt_ms = rtt
                                window_rtts.append(rtt)
                        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                            running = False
                            break
                except asyncio.CancelledError:
                    pass

            async def ping_loop() -> None:
                while running:
                    await asyncio.sleep(1.0)
                    if ws.closed:
                        break
                    now_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)
                    payload = json.dumps(
                        {"p": now_ms, "rtt": round(last_rtt_ms, 2), "sk": skipped_frames},
                        separators=(",", ":"),
                    )
                    await ws.send_str(payload)

            async def summary_loop() -> None:
                while running:
                    await asyncio.sleep(summary_interval)
                    elapsed = time.perf_counter() - start_perf
                    if window_rtts:
                        min_rtt = min(window_rtts)
                        avg_rtt = sum(window_rtts) / len(window_rtts)
                        max_rtt = max(window_rtts)
                    else:
                        min_rtt = avg_rtt = max_rtt = 0.0

                    srv_cpu = "--"
                    srv_ram = "--"
                    srv_pad_hz = "--"
                    try:
                        async with session.get(stats_url, ssl=ssl_ctx, timeout=2.0) as resp:
                            if resp.status == 200:
                                st = await resp.json()
                                cpu_val = float(st.get("cpu_percent", 0.0))
                                ram_val = float(st.get("ram_mb", 0.0))
                                pad_val = float(st.get("pad_hz", 0.0))
                                srv_cpu = f"{cpu_val:.1f}%"
                                srv_ram = f"{ram_val:.1f}MB"
                                srv_pad_hz = f"{pad_val:.0f}Hz"
                                all_window_rams.append(ram_val)
                    except Exception:
                        pass

                    if avg_rtt > 0.0:
                        all_window_avg_rtts.append(avg_rtt)

                    print(
                        f"[{elapsed:6.1f}s] frames={sent_frames} skipped={skipped_frames} | "
                        f"RTT min/avg/max={min_rtt:.2f}/{avg_rtt:.2f}/{max_rtt:.2f} ms | "
                        f"Server pad={srv_pad_hz} CPU={srv_cpu} RAM={srv_ram}",
                        flush=True,
                    )
                    window_rtts.clear()

            recv_task = asyncio.create_task(receiver_loop())
            ping_task = asyncio.create_task(ping_loop())
            sum_task = asyncio.create_task(summary_loop())

            frame_period = 1.0 / 60.0
            next_tick = time.perf_counter()
            rng = random.Random(42)
            current_btn_mask = 0

            try:
                while running and (time.perf_counter() - start_perf) < duration_sec:
                    now = time.perf_counter()
                    elapsed = now - start_perf

                    # Check underlying transport write buffer (> 2 KB -> skip frame)
                    transport = ws._writer.transport
                    buf_size = transport.get_write_buffer_size() if transport is not None else 0
                    if buf_size > 2048:
                        skipped_frames += 1
                    else:
                        seq += 1
                        # Sine-wave steering (-22 to +22 deg) + occasional random button taps
                        roll = round(22.0 * math.sin(elapsed * 2.2), 2)
                        gas = int(500 + 500 * math.sin(elapsed * 0.9))
                        brake = int(max(0, 1000 * math.sin(elapsed * 0.45 - 1.2)))
                        if seq % 15 == 0:
                            current_btn_mask = (1 << rng.randint(0, 7)) if rng.random() < 0.35 else 0

                        frame_str = json.dumps(
                            {
                                "s": seq,
                                "t": round(elapsed * 1000.0, 1),
                                "r": roll,
                                "b": current_btn_mask,
                                "a": [brake, gas, 0, 0, 0, 0],
                            },
                            separators=(",", ":"),
                        )
                        await ws.send_str(frame_str)
                        sent_frames += 1

                    next_tick += frame_period
                    sleep_dur = next_tick - time.perf_counter()
                    if sleep_dur > 0:
                        await asyncio.sleep(sleep_dur)
                    elif sleep_dur < -frame_period:
                        next_tick = time.perf_counter()
            finally:
                running = False
                for t in (recv_task, ping_task, sum_task):
                    t.cancel()
                await asyncio.gather(recv_task, ping_task, sum_task, return_exceptions=True)

            total_elapsed = time.perf_counter() - start_perf
            rtt_start = all_window_avg_rtts[0] if all_window_avg_rtts else last_rtt_ms
            rtt_end = all_window_avg_rtts[-1] if all_window_avg_rtts else last_rtt_ms
            ram_start = all_window_rams[0] if all_window_rams else 0.0
            ram_end = all_window_rams[-1] if all_window_rams else 0.0

            print("\n" + "=" * 72)
            print(
                f"[soak] Completed {total_elapsed:.1f}s | Sent: {sent_frames} frames | "
                f"Skipped: {skipped_frames}"
            )
            print(
                f"[soak] RTT Trend: start={rtt_start:.2f} ms -> end={rtt_end:.2f} ms "
                f"(delta={rtt_end - rtt_start:+.2f} ms)"
            )
            print(
                f"[soak] Server RAM Trend: start={ram_start:.1f} MB -> end={ram_end:.1f} MB "
                f"(delta={ram_end - ram_start:+.1f} MB)"
            )
            print("=" * 72)

    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="GyroWheel 60 Hz WebSocket Soak Test")
    parser.add_argument(
        "--url",
        default="https://127.0.0.1:8000",
        help="Server base URL (default: https://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=30.0,
        help="Soak test duration in minutes (default: 30)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=30.0,
        help="Summary print interval in seconds (default: 30)",
    )
    args = parser.parse_args()

    try:
        code = asyncio.run(
            run_soak_test(
                base_url=args.url,
                duration_sec=args.duration * 60.0,
                summary_interval=args.interval,
            )
        )
        sys.exit(code)
    except KeyboardInterrupt:
        print("\n[soak] Interrupted by user.")
        sys.exit(0)


if __name__ == "__main__":
    main()
