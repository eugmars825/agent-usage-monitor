from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

APP_ROOT = Path(__file__).resolve().parent


def generate_app_icon(out_path: Path, png_out_path: Path | None = None) -> Path:
    """Create a 4x-supersampled rounded-corner multi-size Windows icon (and optional 512px PNG)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    size = 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # Subtle vertical obsidian gradient inside a crisp rounded-square mask
    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    top_rgb = (23, 27, 36)
    bot_rgb = (9, 11, 16)
    for y in range(size):
        t = y / (size - 1)
        cr = int(round(top_rgb[0] + (bot_rgb[0] - top_rgb[0]) * t))
        cg = int(round(top_rgb[1] + (bot_rgb[1] - top_rgb[1]) * t))
        cb = int(round(top_rgb[2] + (bot_rgb[2] - top_rgb[2]) * t))
        gdraw.line([(0, y), (size, y)], fill=(cr, cg, cb, 255))

    pad = 40
    outer_r = 232
    base_mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(base_mask).rounded_rectangle([pad, pad, size - pad, size - pad], radius=outer_r, fill=255)
    img.paste(grad, (0, 0), base_mask)

    draw = ImageDraw.Draw(img, "RGBA")
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=outer_r,
        outline="#2F3647",
        width=20,
    )
    rim_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(rim_layer, "RGBA").rounded_rectangle(
        [pad + 20, pad + 20, size - pad - 20, size - pad - 20],
        radius=outer_r - 20,
        outline=(255, 255, 255, 22),
        width=4,
    )
    img = Image.alpha_composite(img, rim_layer)
    draw = ImageDraw.Draw(img, "RGBA")

    ring_r = 284
    ring_w = 86
    cx, cy = size // 2, size // 2
    ring_box = [cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r]
    draw.arc(ring_box, start=0, end=360, fill="#1B202C", width=ring_w)

    segments = [
        ("#D97757", -88, -34),
        ("#5AA6E8", -4, 60),
        ("#34D399", 90, 152),
        ("#A78BFA", 182, 238),
    ]
    cap_r = ring_w / 2.0
    import math
    for color, s_deg, e_deg in segments:
        draw.arc(ring_box, start=s_deg, end=e_deg, fill=color, width=ring_w)
        # Round both arc caps smoothly
        mid_r = ring_r - cap_r
        for deg in (s_deg, e_deg):
            rad = math.radians(deg)
            px = cx + mid_r * math.cos(rad)
            py = cy + mid_r * math.sin(rad)
            draw.ellipse([px - cap_r, py - cap_r, px + cap_r, py + cap_r], fill=color)

    # Central dial disc with soft top highlight
    disc_r = 112
    draw.ellipse([cx - disc_r, cy - disc_r, cx + disc_r, cy + disc_r], fill="#DCE3EC")
    draw.ellipse([cx - disc_r + 10, cy - disc_r + 6, cx + disc_r - 18, cy + disc_r - 28], fill="#F8FAFC")

    # Crisp live status dot at top-right with dark cutout halo & translucent glint
    bx, by = 808, 216
    draw.ellipse([bx - 108, by - 108, bx + 108, by + 108], fill="#0B0E14")
    draw.ellipse([bx - 76, by - 76, bx + 76, by + 76], fill="#22C55E")
    glint_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(glint_layer, "RGBA").ellipse(
        [bx - 42, by - 46, bx - 6, by - 10],
        fill=(255, 255, 255, 92),
    )
    img = Image.alpha_composite(img, glint_layer)

    png_512 = img.resize((512, 512), Image.Resampling.BOX)
    if png_out_path is not None:
        png_out_path.parent.mkdir(parents=True, exist_ok=True)
        png_512.save(png_out_path, format="PNG")

    png_512.save(
        out_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return out_path


def build() -> int:
    icon_path = generate_app_icon(
        APP_ROOT / "assets" / "app_icon.ico",
        png_out_path=APP_ROOT / "docs" / "icon.png",
    )

    hidden_imports = [
        "win32gui",
        "win32api",
        "win32con",
        "win32event",
        "winerror",
        "pywintypes",
        "PIL._tkinter_finder",
        "psutil",
        "sqlite3",
        "tkinter.colorchooser",
        "tkinter.filedialog",
        "providers",
        "models",
        "pricing",
        "config",
        "cache",
        "aggregator",
        "tray",
        "taskbar_bar",
        "theme",
        "icons",
        "motion",
        "accounts",
        "pacing",
        "notifications",
        "settings_ui",
        "settings_window",
        "claude_live",
        "ui",
        "collectors",
        "collectors.base",
        "collectors.claude",
        "collectors.antigravity",
        "collectors.gemini",
        "collectors.codex",
        "collectors.ollama",
        "collectors.openwebui",
        "collectors.opencode",
        "collectors.codexbar_catalog",
    ]

    work_dir = Path(tempfile.gettempdir()) / "AIAgentUsageMonitor_build" / "work"
    dist_dir = Path(tempfile.gettempdir()) / "AIAgentUsageMonitor_build" / "dist"
    spec_dir = Path(tempfile.gettempdir()) / "AIAgentUsageMonitor_build" / "spec"
    work_dir.mkdir(parents=True, exist_ok=True)
    dist_dir.mkdir(parents=True, exist_ok=True)
    spec_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--name",
        "AIAgentUsageMonitor",
        "--icon",
        str(icon_path),
        "--workpath",
        str(work_dir),
        "--distpath",
        str(dist_dir),
        "--specpath",
        str(spec_dir),
        "--paths",
        str(APP_ROOT),
    ]
    for mod in hidden_imports:
        cmd.extend(["--hidden-import", mod])
    cmd.append(str(APP_ROOT / "main.py"))

    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(APP_ROOT))
    if res.returncode != 0:
        return res.returncode

    dist_exe = dist_dir / "AIAgentUsageMonitor.exe"
    target_exe = APP_ROOT / "AIAgentUsageMonitor.exe"
    if not dist_exe.is_file():
        print("ERROR: Expected exe not found:", dist_exe)
        return 1

    shutil.copy2(dist_exe, target_exe)
    size_mb = target_exe.stat().st_size / (1024 * 1024)
    print(f"Built standalone executable: {target_exe} ({size_mb:.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
