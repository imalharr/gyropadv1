import os
import shutil
import sys
from pathlib import Path
from PIL import Image, ImageDraw

APP_NAME = "GyroWheel"


def get_resource_dir() -> Path:
    """Return directory containing bundled read-only resources (handles PyInstaller _MEIPASS)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def get_appdata_dir() -> Path:
    """Return writable %APPDATA%\\GyroWheel directory for cert.pem, key.pem, settings.json, and layouts.json."""
    appdata_root = os.environ.get("APPDATA")
    if appdata_root:
        base = Path(appdata_root) / APP_NAME
    else:
        base = Path.home() / "AppData" / "Roaming" / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def ensure_appdata_settings() -> Path:
    """Ensure settings.json exists in %APPDATA%\\GyroWheel, copying bundled defaults if missing."""
    appdata_settings = get_appdata_dir() / "settings.json"
    if not appdata_settings.exists():
        bundled_settings = get_resource_dir() / "settings.json"
        if bundled_settings.exists():
            try:
                shutil.copyfile(bundled_settings, appdata_settings)
            except OSError:
                pass
    return appdata_settings


def ensure_appdata_layouts() -> Path:
    """Ensure layouts.json exists in %APPDATA%\\GyroWheel, copying bundled defaults if missing."""
    appdata_layouts = get_appdata_dir() / "layouts.json"
    if not appdata_layouts.exists():
        bundled_layouts = get_resource_dir() / "layouts.json"
        if bundled_layouts.exists():
            try:
                shutil.copyfile(bundled_layouts, appdata_layouts)
            except OSError:
                pass
    return appdata_layouts


def create_wheel_icon_image(size: int = 256) -> Image.Image:
    """
    Generate a crisp geometric steering-wheel ring icon with Pillow (no emoji, no gradients).
    """
    scale = 4
    canvas_size = size * scale
    img = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    cx = canvas_size // 2
    cy = canvas_size // 2

    # Dark circular badge background
    bg_margin = int(canvas_size * 0.04)
    draw.ellipse(
        [bg_margin, bg_margin, canvas_size - bg_margin, canvas_size - bg_margin],
        fill=(20, 20, 20, 255),
    )

    wheel_color = (235, 235, 235, 255)
    rim_outer = int(canvas_size * 0.42)
    rim_width = int(canvas_size * 0.085)
    spoke_width = int(canvas_size * 0.07)
    hub_radius = int(canvas_size * 0.12)

    # Steering spokes (left, right, bottom)
    inner_reach = rim_outer - rim_width // 2
    draw.line(
        [(cx - inner_reach, cy + int(canvas_size * 0.03)), (cx + inner_reach, cy + int(canvas_size * 0.03))],
        fill=wheel_color,
        width=spoke_width,
    )
    draw.line(
        [(cx, cy), (cx, cy + inner_reach)],
        fill=wheel_color,
        width=spoke_width,
    )

    # Outer steering ring
    draw.ellipse(
        [cx - rim_outer, cy - rim_outer, cx + rim_outer, cy + rim_outer],
        outline=wheel_color,
        width=rim_width,
    )

    # Top center marker on the rim
    marker_w = int(canvas_size * 0.035)
    draw.rectangle(
        [
            cx - marker_w,
            cy - rim_outer - 2,
            cx + marker_w,
            cy - rim_outer + rim_width + 2,
        ],
        fill=(46, 204, 113, 255),
    )

    # Center hub
    draw.ellipse(
        [cx - hub_radius, cy - hub_radius, cx + hub_radius, cy + hub_radius],
        fill=wheel_color,
    )
    inner_hub = int(canvas_size * 0.05)
    draw.ellipse(
        [cx - inner_hub, cy - inner_hub, cx + inner_hub, cy + inner_hub],
        fill=(20, 20, 20, 255),
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def ensure_icon_files(target_dir: Path | None = None) -> tuple[Path, Path]:
    """Ensure gyrowheel.ico and gyrowheel.png exist for window/tray/PyInstaller."""
    if target_dir is None:
        target_dir = Path(__file__).resolve().parent
    target_dir.mkdir(parents=True, exist_ok=True)
    ico_path = target_dir / "gyrowheel.ico"
    png_path = target_dir / "gyrowheel.png"

    if not ico_path.exists() or not png_path.exists():
        img = create_wheel_icon_image(256)
        img.save(png_path, format="PNG")
        img.save(
            ico_path,
            format="ICO",
            sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
        )
    return ico_path, png_path
