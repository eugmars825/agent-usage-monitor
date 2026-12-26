from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

APP_ROOT = Path(__file__).resolve().parent


def generate_app_icon(out_path: Path) -> Path:
    """Create a multi-size 256px Windows application icon."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle(
        [24, 24, size - 24, size - 24],
        radius=110,
        fill="#0D1117",
        outline="#30363D",
        width=14,
    )

    ring_box = [96, 96, size - 96, size - 96]
    ring_w = 52
    draw.arc(ring_box, start=0, end=360, fill="#1F2937", width=ring_w)

    segments = [
        ("#D97757", -90, -34),
        ("#5B9CF6", -26, 30),
        ("#A78BFA", 38, 94),
        ("#34D399", 102, 158),
        ("#F97316", 166, 214),
        ("#06B6D4", 222, 262),
    ]
    for color, s_deg, e_deg in segments:
        draw.arc(ring_box, start=s_deg, end=e_deg, fill=color, width=ring_w)

    draw.ellipse([204, 204, 308, 308], fill="#E6EDF3")
    draw.ellipse([348, 48, 464, 164], fill="#0D1117")
    draw.ellipse([366, 66, 446, 146], fill="#22C55E")

    img.save(
        out_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return out_path


def build() -> int:
    icon_path = generate_app_icon(APP_ROOT / "assets" / "app_icon.ico")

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
