import argparse
import asyncio
import ctypes
import io
import msvcrt
import sys
import threading
import qrcode

from server import DEFAULT_PORT, FIREWALL_CMD, GyroWheelController

MUTEX_NAME = "Global\\GyroWheel_SingleInstance_Mutex_v1"
SHOW_EVENT_NAME = "Global\\GyroWheel_ShowWindow_Event_v1"
ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0x00000000


def acquire_single_instance() -> tuple[bool, int | None, int | None]:
    """
    Ensure only a single instance of GyroWheel runs at a time on Windows.
    If another instance is already running, signal its show-window event and focus its window.
    Returns (is_primary, mutex_handle, show_event_handle).
    """
    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32

    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    last_err = kernel32.GetLastError()
    show_event = kernel32.CreateEventW(None, False, False, SHOW_EVENT_NAME)

    if last_err == ERROR_ALREADY_EXISTS:
        if show_event:
            kernel32.SetEvent(show_event)
            kernel32.CloseHandle(show_event)

        hwnd = user32.FindWindowW(None, "GyroWheel")
        if hwnd:
            SW_RESTORE = 9
            user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)

        if mutex:
            kernel32.CloseHandle(mutex)
        return False, None, None

    return True, mutex, show_event


def start_show_event_listener(show_event_handle: int, app) -> None:
    """Background thread that listens for a second instance signaling us to restore the GUI."""
    kernel32 = ctypes.windll.kernel32

    def _listen() -> None:
        while True:
            res = kernel32.WaitForSingleObject(show_event_handle, 500)
            if res == WAIT_OBJECT_0:
                try:
                    app.after(0, app.show_from_tray)
                except Exception:
                    break

    t = threading.Thread(target=_listen, name="SingleInstanceFocusWatcher", daemon=True)
    t.start()


def print_banner(url: str) -> None:
    qr = qrcode.QRCode(border=1)
    qr.add_data(url)
    qr.make(fit=True)

    buf = io.StringIO()
    qr.print_ascii(out=buf, invert=True)

    print("\n" + "=" * 60)
    print("  GyroWheel (Console Mode) - Virtual Xbox 360 Steering Wheel")
    print("=" * 60)
    print(f"\n  Phone URL: {url}\n")
    print(buf.getvalue())
    print("  1. Connect your Android phone to the same Wi-Fi / LAN.")
    print("  2. Scan the QR code above or open the URL in Chrome.")
    print("  3. Accept the self-signed HTTPS warning once ('Advanced -> Proceed').")
    print("  4. Rotate phone to landscape and tap the screen to start.")
    print("\n  If the page cannot load on your phone (port 8000 blocked),")
    print("  run this in an Administrator PowerShell:")
    print(f"    {FIREWALL_CMD}")
    print("\n  Console Keys:  [C] Calibrate Center    [Q] Quit")
    print("=" * 60 + "\n")


def run_console_mode(port: int = DEFAULT_PORT) -> None:
    controller = GyroWheelController(port=port, exit_on_vigem_error=True)
    if not controller.start():
        state = controller.get_state()
        print(f"[main] Failed to start server: {state.error_message}")
        sys.exit(1)

    print_banner(controller.url)

    try:
        while True:
            while msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):
                    if msvcrt.kbhit():
                        msvcrt.getwch()
                    continue
                key = ch.lower()
                if key == "c":
                    offset = controller.calibrate()
                    if offset is not None:
                        print(f"[pad] Calibrated center to {offset:+.2f} deg")
                elif key in ("q", "\x03"):
                    print("[main] Quit requested.")
                    return
            asyncio.run(asyncio.sleep(0.05))
    except KeyboardInterrupt:
        print("\n[main] Interrupted. Exiting.")
    finally:
        controller.stop(release_pad=True)
        print("[main] GyroWheel stopped cleanly.")


def run_gui_mode(port: int = DEFAULT_PORT) -> None:
    from gui import GyroWheelApp

    is_primary, mutex_handle, show_event_handle = acquire_single_instance()
    if not is_primary:
        sys.exit(0)

    controller = GyroWheelController(port=port, exit_on_vigem_error=False)
    app = GyroWheelApp(controller)
    if show_event_handle:
        start_show_event_listener(show_event_handle, app)

    try:
        app.mainloop()
    finally:
        controller.stop(release_pad=True)
        if show_event_handle:
            ctypes.windll.kernel32.CloseHandle(show_event_handle)
        if mutex_handle:
            ctypes.windll.kernel32.CloseHandle(mutex_handle)


def main() -> None:
    parser = argparse.ArgumentParser(description="GyroWheel Virtual Xbox 360 Steering Wheel")
    parser.add_argument(
        "--console",
        action="store_true",
        help="Run in terminal/console mode instead of launching the desktop GUI",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="HTTPS + WebSocket port (default: 8000)",
    )
    args = parser.parse_args()

    if args.console:
        run_console_mode(port=args.port)
    else:
        run_gui_mode(port=args.port)


if __name__ == "__main__":
    main()
