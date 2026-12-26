from __future__ import annotations

import ctypes
import ctypes.wintypes
import time
import tkinter as tk
import winreg
from tkinter import colorchooser
from typing import Any, Callable

import win32gui
from PIL import Image, ImageChops, ImageDraw, ImageTk

from config import AppConfig
from icons import (
    _draw_smooth_rounded_box,
    draw_provider_glyph,
    load_ui_font,
    remaining_color,
)
from models import (
    AccountQuotaRow,
    AggregatedReport,
    AgentSnapshot,
    WindowQuotaState,
    snapshot_claude_pro_limit,
    snapshot_limit_detail,
    snapshot_limit_metrics,
    snapshot_range_metrics,
)
from pacing import format_pace_badge
from pricing import format_tokens
from providers import PROVIDER_MAP, is_local_llm
from theme import (
    RADIUS_WINDOW,
    ThemePalette,
    blend_hex,
    ensure_contrast,
    parse_hex_rgb,
    resolve_palette,
    tint_hex,
)

NOTCH_OUTER_RADIUS = 24
NOTCH_FLARE_RADIUS = 18

DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2

GWL_EXSTYLE = -20
GWLP_WNDPROC = -4
GWLP_HWNDPARENT = -8
WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000

WM_MOUSEACTIVATE = 0x0021
MA_NOACTIVATE = 3
WM_WINDOWPOSCHANGING = 0x0046

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SWP_HIDEWINDOW = 0x0080
SW_SHOWNOACTIVATE = 8
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
GA_ROOT = 2
GW_HWNDPREV = 3
GW_OWNER = 4

VK_LBUTTON = 0x01
VK_RBUTTON = 0x02

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_SYSTEM_MINIMIZEEND = 0x0017
EVENT_OBJECT_CREATE = 0x8000
EVENT_OBJECT_SHOW = 0x8002
EVENT_OBJECT_REORDER = 0x8004
WINEVENT_OUTOFCONTEXT = 0x0000

_TRANSIENT_SHELL_SKIP_CLASSES = frozenset({"#32768", "tooltips_class32", "SysShadow", "DropDown"})

WINEVENTPROC = ctypes.WINFUNCTYPE(
    None,
    ctypes.wintypes.HANDLE,
    ctypes.wintypes.DWORD,
    ctypes.wintypes.HWND,
    ctypes.wintypes.LONG,
    ctypes.wintypes.LONG,
    ctypes.wintypes.DWORD,
    ctypes.wintypes.DWORD,
)

WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    ctypes.wintypes.HWND,
    ctypes.wintypes.UINT,
    ctypes.wintypes.WPARAM,
    ctypes.wintypes.LPARAM,
)


class _WINDOWPOS(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.wintypes.HWND),
        ("hwndInsertAfter", ctypes.wintypes.HWND),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("cx", ctypes.c_int),
        ("cy", ctypes.c_int),
        ("flags", ctypes.wintypes.UINT),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_byte),
        ("BlendFlags", ctypes.c_byte),
        ("SourceConstantAlpha", ctypes.c_byte),
        ("AlphaFormat", ctypes.c_byte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", ctypes.wintypes.WORD),
        ("biBitCount", ctypes.wintypes.WORD),
        ("biCompression", ctypes.wintypes.DWORD),
        ("biSizeImage", ctypes.wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", ctypes.wintypes.DWORD),
        ("biClrImportant", ctypes.wintypes.DWORD),
    ]


_set_window_long_ptr = None
_get_window_long_ptr = None
try:
    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _dwmapi = ctypes.windll.dwmapi
    _user32.GetAncestor.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.UINT]
    _user32.GetAncestor.restype = ctypes.wintypes.HWND
    _user32.GetWindowLongW.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = ctypes.c_long
    _user32.SetWindowLongW.argtypes = [ctypes.wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _user32.SetWindowLongW.restype = ctypes.c_long
    _user32.SetWindowPos.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.wintypes.UINT,
    ]
    _user32.SetWindowPos.restype = ctypes.wintypes.BOOL
    _user32.GetWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.UINT]
    _user32.GetWindow.restype = ctypes.wintypes.HWND
    _user32.GetTopWindow.argtypes = [ctypes.wintypes.HWND]
    _user32.GetTopWindow.restype = ctypes.wintypes.HWND
    _user32.IsWindowVisible.argtypes = [ctypes.wintypes.HWND]
    _user32.IsWindowVisible.restype = ctypes.wintypes.BOOL
    _user32.ShowWindow.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = ctypes.wintypes.BOOL
    _user32.GetWindowRect.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.RECT)]
    _user32.GetWindowRect.restype = ctypes.wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.POINTER(ctypes.wintypes.DWORD),
    ]
    _user32.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD
    _user32.GetClassNameW.argtypes = [ctypes.wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    _user32.FindWindowW.restype = ctypes.wintypes.HWND
    _user32.CallWindowProcW.argtypes = [
        ctypes.c_void_p,
        ctypes.wintypes.HWND,
        ctypes.wintypes.UINT,
        ctypes.wintypes.WPARAM,
        ctypes.wintypes.LPARAM,
    ]
    _user32.CallWindowProcW.restype = ctypes.c_ssize_t
    _dwmapi.DwmSetWindowAttribute.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
    ]
    _dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
    _user32.GetDC.argtypes = [ctypes.wintypes.HWND]
    _user32.GetDC.restype = ctypes.wintypes.HDC
    _user32.ReleaseDC.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.UpdateLayeredWindow.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.wintypes.HDC,
        ctypes.POINTER(_POINT),
        ctypes.POINTER(_SIZE),
        ctypes.wintypes.HDC,
        ctypes.POINTER(_POINT),
        ctypes.wintypes.COLORREF,
        ctypes.POINTER(_BLENDFUNCTION),
        ctypes.wintypes.DWORD,
    ]
    _user32.UpdateLayeredWindow.restype = ctypes.wintypes.BOOL
    _gdi32.CreateCompatibleDC.argtypes = [ctypes.wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = ctypes.wintypes.HDC
    _gdi32.DeleteDC.argtypes = [ctypes.wintypes.HDC]
    _gdi32.DeleteDC.restype = ctypes.wintypes.BOOL
    _gdi32.SelectObject.argtypes = [ctypes.wintypes.HDC, ctypes.wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = ctypes.wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [ctypes.wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = ctypes.wintypes.BOOL
    _gdi32.CreateDIBSection.argtypes = [
        ctypes.wintypes.HDC,
        ctypes.POINTER(_BITMAPINFOHEADER),
        ctypes.wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = ctypes.wintypes.HBITMAP
    _set_window_long_ptr = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
    _set_window_long_ptr.argtypes = [ctypes.wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    _set_window_long_ptr.restype = ctypes.c_void_p
    _get_window_long_ptr = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
    _get_window_long_ptr.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
    _get_window_long_ptr.restype = ctypes.c_void_p
    _user32.SetWinEventHook.restype = ctypes.wintypes.HANDLE
    _user32.SetWinEventHook.argtypes = [
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.HMODULE,
        WINEVENTPROC,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
    ]
    _user32.UnhookWinEvent.argtypes = [ctypes.wintypes.HANDLE]
    _user32.UnhookWinEvent.restype = ctypes.wintypes.BOOL
except Exception:
    pass

TRANSPARENT_KEY = "#010203"
TRANSPARENT_RGB = (1, 2, 3)
DEFAULT_BAR_HEIGHT = 36

_SHORT_BAR_NAMES = {
    "claude": "Claude",
    "antigravity": "Antigrav",
    "gemini": "Gemini",
    "codex": "Codex",
    "ollama": "Ollama",
    "openwebui": "WebUI",
    "opencode": "OpenCode",
    "cursor": "Cursor",
    "copilot": "Copilot",
    "windsurf": "Windsurf",
    "cline": "Cline",
    "deepseek": "DeepSeek",
}


def _get_top_hwnd(win: tk.Misc) -> int:
    wid = win.winfo_id()
    root_hwnd = ctypes.windll.user32.GetAncestor(wid, GA_ROOT)
    return int(root_hwnd or wid)


def _apply_dwm_corner(hwnd: int, round_mode: int) -> None:
    try:
        pref = ctypes.c_int(round_mode)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(pref),
            ctypes.sizeof(pref),
        )
    except Exception:
        pass


def _apply_taskbar_window_styles(hwnd: int, round_mode: int | None = DWMWCP_DONOTROUND) -> None:
    """Enforce WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST without taskbar button."""
    try:
        user32 = ctypes.windll.user32
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        new_style = (ex_style | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST) & ~WS_EX_APPWINDOW
        if new_style != ex_style:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
            user32.SetWindowPos(
                hwnd,
                0,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
    except Exception:
        pass
    if round_mode is not None:
        _apply_dwm_corner(hwnd, round_mode)


def _detach_owner(hwnd: int) -> None:
    """Clear GWLP_HWNDPARENT so the bar remains an independent unowned top-layer window."""
    if not hwnd:
        return
    try:
        if _set_window_long_ptr is not None:
            _set_window_long_ptr(hwnd, GWLP_HWNDPARENT, ctypes.c_void_p(0))
    except Exception:
        pass


def _get_window_class(hwnd: int) -> str:
    try:
        buf = ctypes.create_unicode_buffer(256)
        ln = ctypes.windll.user32.GetClassNameW(hwnd, buf, 256)
        return str(buf.value[:ln]) if ln > 0 else ""
    except Exception:
        return ""


def _get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    try:
        rc = ctypes.wintypes.RECT()
        if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    except Exception:
        pass
    return None


def _rects_intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def _find_occluding_windows(
    hwnd: int,
    tray_hwnd: int | None = None,
    ignore_hwnds: set[int] | None = None,
) -> list[tuple[int, str, tuple[int, int, int, int]]]:
    """Return visible non-ignored windows sitting above hwnd that are tray windows or overlap hwnd."""
    occluding: list[tuple[int, str, tuple[int, int, int, int]]] = []
    if not hwnd:
        return occluding
    try:
        user32 = ctypes.windll.user32
        tray = int(tray_hwnd) if tray_hwnd is not None else int(user32.FindWindowW("Shell_TrayWnd", None) or 0)
        my_rect = _get_window_rect(hwnd)
        ignored = set(ignore_hwnds or ()) | {int(hwnd)}
        cur = int(user32.GetWindow(hwnd, GW_HWNDPREV) or 0)
        for _ in range(1000):
            if not cur:
                break
            if cur not in ignored and user32.IsWindowVisible(cur):
                cls = _get_window_class(cur)
                if cls not in _TRANSIENT_SHELL_SKIP_CLASSES:
                    cur_rect = _get_window_rect(cur) or (0, 0, 0, 0)
                    is_tray = (tray != 0 and cur == tray) or cls in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")
                    overlaps = (
                        my_rect is not None
                        and cur_rect[2] > cur_rect[0]
                        and cur_rect[3] > cur_rect[1]
                        and _rects_intersect(my_rect, cur_rect)
                    )
                    if is_tray or overlaps:
                        occluding.append((cur, cls, cur_rect))
            cur = int(user32.GetWindow(cur, GW_HWNDPREV) or 0)
    except Exception:
        pass
    return occluding


def _is_window_above_taskbar(
    hwnd: int,
    tray_hwnd: int | None = None,
    ignore_hwnds: set[int] | None = None,
) -> bool:
    """Return True if hwnd is visible, unowned with required exstyles, and not occluded by tray or overlapping windows."""
    try:
        user32 = ctypes.windll.user32
        if not user32.IsWindowVisible(hwnd):
            return False
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        required = WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST
        if (ex_style & required) != required or (ex_style & WS_EX_APPWINDOW):
            return False
        if int(user32.GetWindow(hwnd, GW_OWNER) or 0) != 0:
            return False
        return len(_find_occluding_windows(hwnd, tray_hwnd=tray_hwnd, ignore_hwnds=ignore_hwnds)) == 0
    except Exception:
        return False


def select_bar_snapshots(
    report: AggregatedReport | None,
    config: AppConfig,
) -> list[AgentSnapshot]:
    """Return snapshots to display on the taskbar bar.

    When config.bar_only_used is True, shows ONLY providers the user is actively
    using (active process/session, 5h tokens > 0, or today tokens > 0), falling
    back to providers with historical logs if today is empty.
    """
    pinned_ids = list(config.pinned_bar_providers or [])
    by_id: dict[str, AgentSnapshot] = {}
    if report and report.agents:
        by_id = {a.agent_id: a for a in report.agents}

    if not config.bar_only_used:
        out: list[AgentSnapshot] = []
        for pid in pinned_ids[:8]:
            if pid in by_id:
                out.append(by_id[pid])
            elif pid in PROVIDER_MAP:
                m = PROVIDER_MAP[pid]
                out.append(
                    AgentSnapshot(
                        agent_id=m.agent_id,
                        display_name=m.display_name,
                        badge=m.badge,
                        accent_color=m.accent_color,
                        status="Ready",
                    )
                )
        return out

    if not report or not report.agents:
        return []

    used_now: list[AgentSnapshot] = []
    seen: set[str] = set()
    ordered = [by_id[p] for p in pinned_ids if p in by_id] + [
        a for a in report.agents if a.agent_id not in set(pinned_ids)
    ]
    for snap in ordered:
        if snap.agent_id in seen:
            continue
        has_claude_pro_sync = (
            snap.agent_id == "claude"
            and (
                snap.claude_pro_5h_state in ("synced", "stale")
                or snap.claude_pro_7d_state in ("synced", "stale")
            )
        )
        if (
            snap.is_active
            or snap.window_5h_tokens > 0
            or snap.today_tokens > 0
            or snapshot_range_metrics(snap, config.time_range)[0] > 0
            or has_claude_pro_sync
        ):
            used_now.append(snap)
            seen.add(snap.agent_id)

    if used_now:
        pin_rank = {pid: idx for idx, pid in enumerate(pinned_ids)}
        base_n = len(pinned_ids) + len(used_now)
        ranked = sorted(
            enumerate(used_now),
            key=lambda item: (0 if item[1].is_active else 1, pin_rank.get(item[1].agent_id, base_n + item[0])),
        )
        return [snap for _, snap in ranked[:6]]

    with_logs = [a for a in report.agents if a.has_logs and (a.all_time_tokens > 0 or a.total_tokens > 0 or a.window_7d_tokens > 0)]
    with_logs.sort(key=lambda a: a.last_activity_ts or 0.0, reverse=True)
    return with_logs[:3]


def compute_bar_width(num_items: int) -> int:
    if num_items <= 0:
        return 136
    if num_items == 1:
        return 108
    slot_w = 88 if num_items <= 4 else 80
    return min(496, num_items * slot_w + 14)


PILL_SIZE_SPEC: dict[str, dict[str, int]] = {
    "default": {"width": 272, "height": 36, "font_top": 15, "font_bot": 18, "icon_r": 12},
    "large": {"width": 308, "height": 38, "font_top": 17, "font_bot": 20, "icon_r": 13},
    "larger": {"width": 344, "height": 40, "font_top": 19, "font_bot": 22, "icon_r": 14},
    "max": {"width": 384, "height": 42, "font_top": 21, "font_bot": 24, "icon_r": 15},
}

_DOT_COLOR_HEX: dict[str, str] = {
    "green": "#22C55E",
    "amber": "#F59E0B",
    "red": "#EF4444",
    "grey": "#94A3B8",
}
_DOT_SEVERITY: dict[str, int] = {"red": 3, "amber": 2, "green": 1, "grey": 0}


def compute_fixed_bar_width(config: AppConfig) -> tuple[int, int]:
    """Return invariant (width, height) based ONLY on config pill size/mode, never slot count or data."""
    spec = PILL_SIZE_SPEC.get(str(config.pill_size or "default"), PILL_SIZE_SPEC["default"])
    h = int(spec["height"])
    if int(config.pill_fixed_width or 0) > 0:
        w = max(90, min(640, int(config.pill_fixed_width)))
    elif config.pill_ultra_compact:
        w = 112
    else:
        w = int(spec["width"])
    return (w, h)


def _is_windows_taskbar_light() -> bool:
    try:
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, "SystemUsesLightTheme")
            return bool(int(val))
    except Exception:
        return False


def select_pill_slots(
    report: AggregatedReport | None,
    config: AppConfig,
) -> list[AccountQuotaRow]:
    """Select ONLY limit-bearing AccountQuotaRow items for the fixed-width pill (never Ollama/WebUI/tokens)."""
    if not report or not report.account_rows:
        return []
    candidates = [r for r in report.account_rows if r.show_in_pill]
    if not candidates:
        candidates = [r for r in report.account_rows if r.is_primary]

    if config.pill_ultra_compact and config.pill_compact_scope == "most_pertinent" and candidates:
        def _pertinence(row: AccountQuotaRow) -> tuple[float, int]:
            u5 = row.w5h.used_percent if row.w5h.used_percent is not None else -1.0
            u7 = row.w7d.used_percent if row.w7d.used_percent is not None else -1.0
            return (max(u5, u7), 1 if row.is_active_account else 0)
        candidates = [max(candidates, key=_pertinence)]

    fixed_w, _ = compute_fixed_bar_width(config)
    min_slot_w = 24 if config.pill_ultra_compact else 74
    max_slots = max(1, (fixed_w - 8) // min_slot_w)
    return candidates[:max_slots]


def _format_pill_pct(w: WindowQuotaState, unit: str, decimals: bool) -> str:
    if w.state in ("account_unknown", "unsynced", "reset") or w.used_percent is None or w.left_percent is None:
        return "\u2013"
    val = float(w.used_percent if unit == "used" else w.left_percent)
    val = max(0.0, min(100.0, val))
    return f"{val:.1f}%" if decimals else f"{val:.0f}%"


def _format_short_eta(reset_sec: int | None) -> str:
    if reset_sec is None:
        return "\u2013"
    sec = max(0, int(reset_sec))
    if sec < 60:
        return "<1m"
    mins = sec // 60
    hrs = mins // 60
    days = hrs // 24
    if days > 0:
        return f"{days}d{hrs % 24}h"
    if hrs > 0:
        return f"{hrs}h{mins % 60:02d}"
    return f"{mins}m"


def format_pill_slot_lines(
    row: AccountQuotaRow,
    config: AppConfig,
) -> tuple[str, str, str]:
    """Return (top_line, bottom_line, dot_color_name) respecting readout mode, unit, and decimals."""
    mode = row.pill_mode if (row.pill_mode and row.pill_mode != "global") else (config.pill_readout_mode or "5h_weekly")
    decimals = bool(config.pill_decimals or row.decimals)
    tiny = bool(config.pill_show_tiny_labels)
    unit = "left" if config.pill_unit == "left" else "used"

    v5 = _format_pill_pct(row.w5h, unit, decimals)
    v7 = _format_pill_pct(row.w7d, unit, decimals)
    p5 = f"5H {v5}" if (tiny and v5 != "\u2013") else (f"5H \u2013" if tiny else v5)
    p7 = f"W {v7}" if (tiny and v7 != "\u2013") else (f"W \u2013" if tiny else v7)

    # Strip any trailing W/weekly indicator when effective mode is strictly 5h
    if mode == "5h":
        return (row.short_label, p5, row.w5h.dot_color)
    if mode == "5h_pace":
        pace_s = format_pace_badge(row.w5h.pace_delta_pct, decimals=decimals).replace(" pace", "").replace("On ", "~")
        return (p5, pace_s, row.w5h.dot_color)
    if mode == "5h_time":
        return (p5, _format_short_eta(row.w5h.reset_sec), row.w5h.dot_color)
    if mode == "weekly":
        return (row.short_label, p7, row.w7d.dot_color)

    # Default: "5h_weekly"
    worst_dot = max((row.w5h.dot_color, row.w7d.dot_color), key=lambda d: _DOT_SEVERITY.get(d, 0))
    return (p5, p7, worst_dot)


def _clip_pill_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_px: float) -> str:
    if max_px <= 8:
        return ""
    if draw.textlength(text, font=font) <= max_px:
        return text
    clipped = text
    while len(clipped) > 1 and draw.textlength(clipped + "..", font=font) > max_px:
        clipped = clipped[:-1]
    return clipped + ".." if len(clipped) < len(text) else clipped


def _draw_tabular_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    font: Any,
    fill: tuple[int, int, int, int],
) -> None:
    """Draw text with fixed digit advance width so live percentage/ETA updates never jitter."""
    if not any(ch.isdigit() for ch in text):
        draw.text(xy, text, font=font, fill=fill)
        return
    x, y = float(xy[0]), float(xy[1])
    digit_w = max(draw.textlength(d, font=font) for d in "0123456789")
    for ch in text:
        cw = draw.textlength(ch, font=font)
        if ch.isdigit():
            draw.text((x + (digit_w - cw) * 0.5, y), ch, font=font, fill=fill)
            x += digit_w
        else:
            draw.text((x, y), ch, font=font, fill=fill)
            x += cw


def compute_dock_geometry_ex(
    bar_w: int = 278,
    x_offset: int = 0,
    bar_h: int = DEFAULT_BAR_HEIGHT,
    allow_floating_fallback: bool = True,
    tray_visible_override: bool | None = None,
) -> tuple[int, int, int, int, bool]:
    """Compute (x, y, w, h, is_floating) docked on taskbar or floating at work-area bottom-right."""
    user32 = ctypes.windll.user32
    sw = int(user32.GetSystemMetrics(0) or 1920)
    sh = int(user32.GetSystemMetrics(1) or 1080)

    tray_hwnd = 0
    if tray_visible_override is not False:
        try:
            tray_hwnd = int(win32gui.FindWindow("Shell_TrayWnd", None) or 0)
        except Exception:
            tray_hwnd = 0

    tray_ok = bool(tray_hwnd)
    if tray_ok and tray_visible_override is None:
        try:
            tray_ok = bool(user32.IsWindowVisible(tray_hwnd))
        except Exception:
            tray_ok = True

    if tray_ok and tray_hwnd:
        try:
            t_left, t_top, t_right, t_bottom = win32gui.GetWindowRect(tray_hwnd)
            if (t_bottom - t_top) >= 24 and (t_right - t_left) >= 120:
                taskbar_h = max(36, t_bottom - t_top)
                use_h = min(max(28, bar_h), max(28, taskbar_h - 8))
                y = t_top + (taskbar_h - use_h) // 2

                tn_hwnd = win32gui.FindWindowEx(tray_hwnd, 0, "TrayNotifyWnd", None)
                if tn_hwnd:
                    n_left, _, _, _ = win32gui.GetWindowRect(tn_hwnd)
                    chevron_left: int | None = None

                    def _check_child(ch: int, _: object) -> bool:
                        nonlocal chevron_left
                        try:
                            if not win32gui.IsWindowVisible(ch):
                                return True
                            c_left, _, c_right, _ = win32gui.GetWindowRect(ch)
                            cw = c_right - c_left
                            if 14 <= cw <= 56 and (n_left - 56) <= c_left < n_left and c_right <= n_left + 8:
                                if chevron_left is None or c_left < chevron_left:
                                    chevron_left = c_left
                        except Exception:
                            pass
                        return True

                    try:
                        win32gui.EnumChildWindows(tray_hwnd, _check_child, None)
                    except Exception:
                        pass
                    anchor_right = (min(n_left, chevron_left) - 8) if chevron_left is not None else (n_left - 42)
                    x = anchor_right - bar_w + x_offset
                else:
                    x = t_right - 415 - bar_w + x_offset
                x = max(t_left + 8, min(t_right - bar_w - 8, x))
                return (x, y, bar_w, use_h, False)
        except Exception:
            pass

    rect = ctypes.wintypes.RECT()
    user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
    w_left, w_top, w_right, w_bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    if allow_floating_fallback:
        use_h = max(28, bar_h)
        x = w_right - bar_w - 14 + x_offset
        x = max(w_left + 8, min(w_right - bar_w - 8, x))
        y = max(w_top + 8, w_bottom - use_h - 14)
        return (x, y, bar_w, use_h, True)

    taskbar_h = max(36, sh - w_bottom) if w_bottom < sh else 48
    use_h = min(max(28, bar_h), max(28, taskbar_h - 8))
    base_y = w_bottom if w_bottom < sh else (sh - taskbar_h)
    y = base_y + (taskbar_h - use_h) // 2
    x = max(8, min(sw - bar_w - 8, sw - 415 - bar_w + x_offset))
    return (x, y, bar_w, use_h, False)


_BUBBLE_SIZE_MAP = {"default": 52, "large": 56, "larger": 60, "max": 64}


def _get_work_area() -> tuple[int, int, int, int]:
    rect = ctypes.wintypes.RECT()
    try:
        ok = ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
        if ok and rect.right > rect.left and rect.bottom > rect.top:
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:
        pass
    try:
        sw = int(ctypes.windll.user32.GetSystemMetrics(0) or 1920)
        sh = int(ctypes.windll.user32.GetSystemMetrics(1) or 1080)
        return (0, 0, sw, max(200, sh - 48))
    except Exception:
        return (0, 0, 1920, 1032)


def compute_bubble_size(config: AppConfig) -> int:
    return int(_BUBBLE_SIZE_MAP.get(str(config.pill_size or "default"), 52))


def compute_vertical_bar_height(slots_count: int, config: AppConfig) -> int:
    n = max(1, int(slots_count or 1))
    sz = str(config.pill_size or "default")
    row_h = 46 if config.pill_ultra_compact else (58 if sz == "default" else 64)
    return max(72, n * row_h + 16)


def compute_widget_geometry(
    config: AppConfig,
    bar_w: int,
    bar_h: int,
    *,
    slots_count: int = 1,
    tray_visible_override: bool | None = None,
) -> tuple[int, int, int, int, bool]:
    """Compute (x, y, w, h, is_floating) across all 5 dock modes: taskbar/top/left/right/bubble."""
    dock = str(getattr(config, "pill_dock_mode", "taskbar") or "taskbar").strip().lower()
    if dock == "taskbar":
        return compute_dock_geometry_ex(
            bar_w=bar_w,
            x_offset=int(config.taskbar_x_offset or 0),
            bar_h=bar_h,
            allow_floating_fallback=bool(config.pill_floating_fallback),
            tray_visible_override=tray_visible_override,
        )

    w_left, w_top, w_right, w_bottom = _get_work_area()
    off = int(getattr(config, "pill_edge_offset", 0) or 0)

    if dock == "top":
        use_h = max(28, int(bar_h))
        use_w = max(80, int(bar_w))
        cx = w_left + ((w_right - w_left) - use_w) // 2 + off
        x = max(w_left + 8, min(w_right - use_w - 8, cx))
        y = max(w_top + 8, w_top + 8)
        return (x, y, use_w, use_h, True)

    if dock in ("left", "right"):
        sz = str(config.pill_size or "default")
        vw = 64 if sz == "default" else 70
        vh = min(max(72, (w_bottom - w_top) - 16), compute_vertical_bar_height(slots_count, config))
        cy = w_top + ((w_bottom - w_top) - vh) // 2 + off
        y = max(w_top + 8, min(w_bottom - vh - 8, cy))
        x = (w_left + 8) if dock == "left" else (w_right - vw - 8)
        return (x, y, vw, vh, True)

    # bubble
    bsize = compute_bubble_size(config)
    pos = getattr(config, "pill_bubble_pos", None)
    if isinstance(pos, (list, tuple)) and len(pos) == 2:
        bx, by = int(pos[0]), int(pos[1])
    else:
        bx = w_right - bsize - 16
        by = w_top + 84
    x = max(w_left + 6, min(w_right - bsize - 6, bx))
    y = max(w_top + 6, min(w_bottom - bsize - 6, by))
    return (x, y, bsize, bsize, True)


def compute_dock_geometry(
    bar_w: int = 278,
    x_offset: int = 0,
) -> tuple[int, int, int, int]:
    """Compute (x, y, width, height) docked just left of the Windows tray chevron."""
    user32 = ctypes.windll.user32
    sw = int(user32.GetSystemMetrics(0) or 1920)
    sh = int(user32.GetSystemMetrics(1) or 1080)

    tray_hwnd = 0
    try:
        tray_hwnd = win32gui.FindWindow("Shell_TrayWnd", None)
    except Exception:
        tray_hwnd = 0

    if tray_hwnd:
        try:
            t_left, t_top, t_right, t_bottom = win32gui.GetWindowRect(tray_hwnd)
            taskbar_h = max(36, t_bottom - t_top)
            bar_h = min(36, max(28, taskbar_h - 12))
            y = t_top + (taskbar_h - bar_h) // 2

            tn_hwnd = win32gui.FindWindowEx(tray_hwnd, 0, "TrayNotifyWnd", None)
            if tn_hwnd:
                n_left, _, _, _ = win32gui.GetWindowRect(tn_hwnd)
                chevron_left: int | None = None

                def _check_child(ch: int, _: object) -> bool:
                    nonlocal chevron_left
                    try:
                        if not win32gui.IsWindowVisible(ch):
                            return True
                        c_left, _, c_right, _ = win32gui.GetWindowRect(ch)
                        cw = c_right - c_left
                        if 14 <= cw <= 56 and (n_left - 56) <= c_left < n_left and c_right <= n_left + 8:
                            if chevron_left is None or c_left < chevron_left:
                                chevron_left = c_left
                    except Exception:
                        pass
                    return True

                try:
                    win32gui.EnumChildWindows(tray_hwnd, _check_child, None)
                except Exception:
                    pass

                if chevron_left is not None:
                    anchor_right = min(n_left, chevron_left) - 8
                else:
                    anchor_right = n_left - 42
                x = anchor_right - bar_w + x_offset
            else:
                x = t_right - 415 - bar_w + x_offset

            x = max(t_left + 8, min(t_right - bar_w - 8, x))
            return x, y, bar_w, bar_h
        except Exception:
            pass

    rect = ctypes.wintypes.RECT()
    user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
    taskbar_h = max(36, sh - rect.bottom) if rect.bottom < sh else 48
    bar_h = min(36, max(28, taskbar_h - 12))
    base_y = rect.bottom if rect.bottom < sh else (sh - taskbar_h)
    y = base_y + (taskbar_h - bar_h) // 2
    x = sw - 415 - bar_w + x_offset
    x = max(8, min(sw - bar_w - 8, x))
    return x, y, bar_w, bar_h


def _present_layered_rgba(hwnd: int, pil_rgba: Image.Image, x: int, y: int) -> bool:
    """Present a 32-bit RGBA Pillow image with per-pixel alpha via Win32 UpdateLayeredWindow."""
    if not hwnd:
        return False
    rgba = pil_rgba if pil_rgba.mode == "RGBA" else pil_rgba.convert("RGBA")
    w, h = rgba.size
    if w <= 0 or h <= 0:
        return False

    raw = bytearray(rgba.tobytes("raw", "BGRA"))
    for i in range(0, len(raw), 4):
        a = raw[i + 3]
        if a == 0:
            raw[i] = 0
            raw[i + 1] = 0
            raw[i + 2] = 0
        elif a < 255:
            raw[i] = (raw[i] * a + 127) // 255
            raw[i + 1] = (raw[i + 1] * a + 127) // 255
            raw[i + 2] = (raw[i + 2] * a + 127) // 255

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    bmi = _BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.biWidth = w
    bmi.biHeight = -h  # top-down DIB matching Pillow orientation
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = DIB_RGB_COLORS

    screen_dc = user32.GetDC(0)
    if not screen_dc:
        return False
    mem_dc = 0
    hbmp = 0
    old_bmp = 0
    try:
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            return False
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(screen_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            return False
        old_bmp = gdi32.SelectObject(mem_dc, hbmp)
        buf = (ctypes.c_ubyte * len(raw)).from_buffer(raw)
        ctypes.memmove(bits.value, buf, len(raw))

        pt_dst = _POINT(int(x), int(y))
        sz = _SIZE(int(w), int(h))
        pt_src = _POINT(0, 0)
        blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        return bool(
            user32.UpdateLayeredWindow(
                hwnd,
                screen_dc,
                ctypes.byref(pt_dst),
                ctypes.byref(sz),
                mem_dc,
                ctypes.byref(pt_src),
                0,
                ctypes.byref(blend),
                ULW_ALPHA,
            )
        )
    except Exception:
        return False
    finally:
        if mem_dc and old_bmp:
            try:
                gdi32.SelectObject(mem_dc, old_bmp)
            except Exception:
                pass
        if hbmp:
            try:
                gdi32.DeleteObject(hbmp)
            except Exception:
                pass
        if mem_dc:
            try:
                gdi32.DeleteDC(mem_dc)
            except Exception:
                pass
        try:
            user32.ReleaseDC(0, screen_dc)
        except Exception:
            pass


def _rgba_tuple(hex_color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    r, g, b = parse_hex_rgb(hex_color)
    return (r, g, b, max(0, min(255, int(alpha))))


def format_bar_slot_display(
    snap: AgentSnapshot,
    display_mode: str = "usage",
    time_range: str = "5h",
) -> tuple[str, float | None, bool]:
    """Return (bottom_text, limit_left_pct_or_none, win_has_tokens) for a taskbar pill slot."""
    mode = "limit" if display_mode in ("limit", "5h_limit", "weekly_limit") else "usage"
    local_llm = is_local_llm(snap.agent_id)
    if mode == "limit" and not local_llm:
        if snap.agent_id == "claude":
            pro_pct, pro_state, _age, _rsec = snapshot_claude_pro_limit(snap, time_range)
            if pro_pct is not None and pro_state in ("synced", "stale"):
                pct_clamped = max(0.0, min(100.0, float(pro_pct)))
                return f"{pct_clamped:.0f}%", pct_clamped, True
            return "\u2013", None, False
        pct, _used_eff, _budget, raw_toks, _reset_sec, _is_live, _lbl = snapshot_limit_metrics(snap, time_range)
        detail = snapshot_limit_detail(snap, time_range)
        if detail[5] == "account_unknown":
            return "\u2013", None, False
        pct_clamped = max(0.0, min(100.0, float(pct)))
        return f"{pct_clamped:.0f}%", pct_clamped, raw_toks > 0
    range_toks = snapshot_range_metrics(snap, time_range)[0]
    return format_tokens(range_toks), None, range_toks > 0


def render_taskbar_pill_image(
    report: AggregatedReport | None,
    width: int | None = None,
    height: int = DEFAULT_BAR_HEIGHT,
    hovered: bool = False,
    theme: str = "glass",
    bar_color: str = "#1C1C1E",
    bar_opacity: float = 0.90,
    pinned_ids: list[str] | tuple[str, ...] | None = None,
    snapshots: list[AgentSnapshot] | None = None,
    palette: ThemePalette | None = None,
    display_mode: str = "usage",
    time_range: str = "5h",
    pressed: bool = False,
    focused: bool = False,
    disabled: bool = False,
) -> Image.Image:
    """Render compact taskbar pill at 2x supersampling with per-pixel alpha RGBA."""
    if snapshots is not None:
        agents = list(snapshots)
    else:
        tmp_cfg = AppConfig(
            pinned_bar_providers=list(pinned_ids or ["claude", "antigravity", "gemini", "codex", "ollama", "openwebui"]),
            bar_only_used=False,
        )
        agents = select_bar_snapshots(report, tmp_cfg)

    if width is None:
        width = compute_bar_width(len(agents))

    pal = palette or resolve_palette(theme, bar_color, bar_opacity)

    scale = 4
    W, H = width * scale, height * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    text_primary = pal.fg_disabled if disabled else pal.bar_text_primary
    text_sub = pal.fg_disabled if disabled else pal.bar_text_sub
    divider_col = pal.bar_divider
    is_transparent = pal.bar_theme == "transparent"
    light_ink_shadow = (255, 255, 255, 130)
    dark_ink_shadow = (0, 0, 0, 175)
    use_light_shadow = parse_hex_rgb(text_primary)[0] < 128
    shadow_col = light_ink_shadow if use_light_shadow else dark_ink_shadow
    detent = scale if (pressed and not disabled) else 0
    outline_w = (2 * scale) if (focused and not disabled) else scale
    border_active_col = pal.focus_ring if (focused and not disabled) else (pal.accent if (hovered or pressed) else pal.bar_outline)
    r_px = RADIUS_WINDOW * scale

    if is_transparent:
        if disabled:
            _draw_smooth_rounded_box(img, (scale, scale, W - scale - 1, H - scale - 1), radius=r_px, fill=(0, 0, 0, 1))
        elif pressed:
            _draw_smooth_rounded_box(
                img,
                (scale + detent, scale + detent, W - scale - 1 - detent, H - scale - 1 - detent),
                radius=r_px,
                fill=_rgba_tuple(pal.bar_hover_bg, 98),
                outline=_rgba_tuple(border_active_col, 195),
                border_w=outline_w,
            )
        elif hovered or focused:
            _draw_smooth_rounded_box(
                img,
                (scale, scale, W - scale - 1, H - scale - 1),
                radius=r_px,
                fill=_rgba_tuple(pal.bar_hover_bg, 58),
                outline=_rgba_tuple(border_active_col, 165 if focused else 130),
                border_w=outline_w,
            )
        else:
            _draw_smooth_rounded_box(img, (scale, scale, W - scale - 1, H - scale - 1), radius=r_px, fill=(0, 0, 0, 1))
    elif pal.bar_theme == "glass":
        bg_alpha = int(round(255 * max(0.22, min(1.0, pal.bar_opacity))))
        base_surface = pal.bg_disabled if disabled else (tint_hex(pal.bar_hover_bg, -8 if not pal.is_light else -10) if pressed else (pal.bar_hover_bg if hovered else pal.bar_bg))
        top_tint = tint_hex(base_surface, 6 if pressed else (10 if not pal.is_light else 8))
        bot_tint = tint_hex(base_surface, -10 if not pal.is_light else -12)

        grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(grad)
        for row_y in range(H):
            t = row_y / max(1, H - 1)
            row_col = blend_hex(top_tint, bot_tint, t)
            gdraw.line([0, row_y, W - 1, row_y], fill=_rgba_tuple(row_col, bg_alpha), width=1)

        pill_mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(pill_mask).rounded_rectangle(
            [2 + detent, 2 + detent, W - 3 - detent, H - 3 - detent],
            radius=r_px,
            fill=bg_alpha,
        )
        grad.putalpha(pill_mask)
        img = Image.alpha_composite(img, grad)

        rim_col = blend_hex(pal.bar_bg, "#FFFFFF", 0.35 if not pal.is_light else 0.70)
        _draw_smooth_rounded_box(
            img,
            (2 + detent, 2 + detent, W - 3 - detent, H - 3 - detent),
            radius=r_px,
            fill=(0, 0, 0, 0),
            outline=_rgba_tuple(border_active_col if (hovered or pressed or focused) else rim_col, 220 if focused else 195),
            border_w=outline_w,
        )
        draw = ImageDraw.Draw(img)
        if not pressed and not disabled:
            sheen_col = blend_hex(top_tint, "#FFFFFF", 0.45 if not pal.is_light else 0.85)
            draw.line([r_px, 6, W - r_px, 6], fill=_rgba_tuple(sheen_col, 165), width=max(2, scale // 2))
    else:
        bg_alpha = int(round(255 * pal.bar_opacity))
        bg_hex = pal.bg_disabled if disabled else (tint_hex(pal.bar_hover_bg, -8 if not pal.is_light else -10) if pressed else (pal.bar_hover_bg if hovered else pal.bar_bg))
        out_hex = border_active_col if (hovered or pressed or focused) else pal.bar_outline
        _draw_smooth_rounded_box(
            img,
            (2 + detent, 2 + detent, W - 3 - detent, H - 3 - detent),
            radius=r_px,
            fill=_rgba_tuple(bg_hex, bg_alpha),
            outline=_rgba_tuple(out_hex, min(255, bg_alpha + 25)),
            border_w=outline_w,
        )
    draw = ImageDraw.Draw(img)

    font_top = load_ui_font(int(round(8.5 * scale)), bold=False)
    font_bot = load_ui_font(int(round(10.5 * scale)), bold=True)

    if not agents:
        if is_transparent:
            draw_provider_glyph(draw, "claude", 15 * scale, H / 2.0 + scale, 6.5 * scale, shadow_col)
            draw.text((25 * scale, 10 * scale), "AI Monitor · Ready", font=font_top, fill=shadow_col)
        draw_provider_glyph(draw, "claude", 14 * scale, H / 2.0, 6.5 * scale, _rgba_tuple(text_primary, 255))
        draw.text((24 * scale, 9 * scale), "AI Monitor · Ready", font=font_top, fill=_rgba_tuple(text_sub, 255))
        return img.resize((width, height), Image.Resampling.BOX)

    n = len(agents)
    pad_x = 4 * scale
    inner_w = W - pad_x * 2
    slot_w = inner_w / n

    for idx, snap in enumerate(agents):
        sx0 = int(pad_x + idx * slot_w)

        if idx > 0:
            div_alpha = 90 if is_transparent else 210
            div_y0 = (8 if is_transparent else 7) * scale
            draw.line([sx0, div_y0, sx0, H - div_y0], fill=_rgba_tuple(divider_col, div_alpha), width=scale)
        slot_pad = (6 if is_transparent else 5) * scale

        gx = sx0 + slot_pad + 7 * scale
        gy = H / 2.0

        bot_txt, live_pct, win_has_toks = format_bar_slot_display(
            snap, display_mode=display_mode, time_range=time_range
        )
        if live_pct is not None:
            if live_pct <= 30.0 and win_has_toks:
                stat_col = remaining_color(live_pct, palette=pal, for_bar=True)
                glyph_col = stat_col
                val_col = stat_col
            else:
                glyph_col = text_primary
                val_col = text_primary
        else:
            glyph_col = text_primary
            val_col = text_primary

        if is_transparent:
            draw_provider_glyph(draw, snap.agent_id, gx + scale, gy + scale, 7 * scale, shadow_col)
        draw_provider_glyph(draw, snap.agent_id, gx, gy, 7 * scale, _rgba_tuple(glyph_col, 255))

        if snap.is_active:
            if not is_transparent:
                dot_bg = pal.bar_hover_bg if hovered else pal.bar_bg
                draw.ellipse([gx + 4 * scale, gy - 8 * scale, gx + int(9.5 * scale), gy - int(2.5 * scale)], fill=_rgba_tuple(dot_bg, 235))
            draw.ellipse([gx + 5 * scale, gy - 7 * scale, gx + int(8.5 * scale), gy - int(3.5 * scale)], fill=_rgba_tuple(pal.bar_status_live, 255))

        tx = gx + 10 * scale
        top_lbl = _SHORT_BAR_NAMES.get(snap.agent_id, snap.display_name[:8])
        y_off = (scale // 2) if (pressed and not disabled) else 0
        if is_transparent:
            draw.text((tx + scale, 5 * scale + y_off), top_lbl, font=font_top, fill=shadow_col)
            _draw_tabular_text(draw, (tx + scale, 16 * scale + y_off), bot_txt, font_bot, shadow_col)
        draw.text((tx, 4 * scale + y_off), top_lbl, font=font_top, fill=_rgba_tuple(text_sub, 255))
        _draw_tabular_text(draw, (tx, 15 * scale + y_off), bot_txt, font_bot, _rgba_tuple(val_col, 255))

    return img.resize((width, height), Image.Resampling.BOX)


def _draw_pill_surface_bg(
    img: Image.Image,
    config: AppConfig,
    pal: ThemePalette,
    *,
    hovered: bool,
    pressed: bool,
    focused: bool,
    disabled: bool,
    is_floating: bool,
    scale: int,
    radius_px: int,
) -> Image.Image:
    W, H = img.size
    is_blend = (config.pill_style == "blend")
    detent = scale if (pressed and not disabled) else 0
    outline_w = (2 * scale) if (focused and not disabled) else scale
    border_active_col = pal.focus_ring if (focused and not disabled) else (pal.accent if (hovered or pressed) else pal.bar_outline)
    box = (2 + detent, 2 + detent, W - 3 - detent, H - 3 - detent)

    if is_blend and not is_floating:
        bg_alpha = 232 if (pressed and not disabled) else (216 if (hovered or focused) else 138)
        bg_col = pal.bg_disabled if disabled else (tint_hex(pal.bar_hover_bg, -8 if not pal.is_light else -10) if pressed else (pal.bar_hover_bg if hovered else pal.bar_bg))
        out_col = border_active_col if (hovered or pressed or focused) else pal.bar_outline
        _draw_smooth_rounded_box(
            img,
            box,
            radius=radius_px,
            fill=_rgba_tuple(bg_col, bg_alpha),
            outline=_rgba_tuple(out_col, 210 if (hovered or pressed or focused) else 165),
            border_w=outline_w,
        )
        return img

    if pal.bar_theme == "transparent" and not is_floating:
        fill_col = _rgba_tuple(pal.bar_hover_bg, 98) if (pressed and not disabled) else (_rgba_tuple(pal.bar_hover_bg, 64) if (hovered or focused) else (0, 0, 0, 1))
        out_col = _rgba_tuple(border_active_col, 190 if focused else 140) if ((hovered or pressed or focused) and not disabled) else None
        _draw_smooth_rounded_box(img, box, radius=radius_px, fill=fill_col, outline=out_col, border_w=outline_w if out_col else 0)
        return img

    if pal.bar_theme == "glass":
        if pal.is_light:
            t_op = (max(0.20, min(1.0, float(pal.bar_opacity))) - 0.20) / 0.80
            bg_alpha = int(round(255 * (0.72 + t_op * 0.26)))
        else:
            bg_alpha = int(round(255 * max(0.22, min(1.0, pal.bar_opacity))))
        base_surface = pal.bg_disabled if disabled else (tint_hex(pal.bar_hover_bg, -8 if not pal.is_light else -10) if pressed else (pal.bar_hover_bg if hovered else pal.bar_bg))
        top_tint = tint_hex(base_surface, 6 if pressed else (10 if not pal.is_light else 8))
        bot_tint = tint_hex(base_surface, -10 if not pal.is_light else -12)
        grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(grad)
        for row_y in range(H):
            t = row_y / max(1, H - 1)
            row_col = blend_hex(top_tint, bot_tint, t)
            gdraw.line([0, row_y, W - 1, row_y], fill=_rgba_tuple(row_col, bg_alpha), width=1)
        pill_mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(pill_mask).rounded_rectangle(box, radius=radius_px, fill=bg_alpha)
        grad.putalpha(pill_mask)
        img = Image.alpha_composite(img, grad)
        rim_col = blend_hex(pal.bar_bg, "#FFFFFF", 0.35 if not pal.is_light else 0.70)
        _draw_smooth_rounded_box(
            img,
            box,
            radius=radius_px,
            fill=(0, 0, 0, 0),
            outline=_rgba_tuple(border_active_col if (hovered or pressed or focused) else rim_col, 225 if focused else 195),
            border_w=outline_w,
        )
        if not pressed and not disabled:
            sheen_col = blend_hex(top_tint, "#FFFFFF", 0.45 if not pal.is_light else 0.85)
            ImageDraw.Draw(img).line([box[0] + radius_px, box[1] + scale, box[2] - radius_px, box[1] + scale], fill=_rgba_tuple(sheen_col, 165), width=max(2, scale // 2))
        return img

    bg_alpha = 240 if is_floating else int(round(255 * pal.bar_opacity))
    bg_hex = pal.bg_disabled if disabled else (tint_hex(pal.bar_hover_bg, -8 if not pal.is_light else -10) if pressed else (pal.bar_hover_bg if hovered else pal.bar_bg))
    out_hex = border_active_col if (hovered or pressed or focused) else pal.bar_outline
    _draw_smooth_rounded_box(
        img,
        box,
        radius=radius_px,
        fill=_rgba_tuple(bg_hex, bg_alpha),
        outline=_rgba_tuple(out_hex, min(255, bg_alpha + 25)),
        border_w=outline_w,
    )
    return img


def render_taskbar_pill_v2(
    report: AggregatedReport | None,
    config: AppConfig,
    *,
    hovered: bool = False,
    pressed: bool = False,
    focused: bool = False,
    disabled: bool = False,
    palette: ThemePalette | None = None,
    is_floating: bool = False,
    slots_override: list[AccountQuotaRow] | None = None,
) -> tuple[Image.Image, list[tuple[int, int, str]]]:
    """Render theme-synced 4x-supersampled BOX-downsampled taskbar pill."""
    width, height = compute_fixed_bar_width(config)
    spec = PILL_SIZE_SPEC.get(str(config.pill_size or "default"), PILL_SIZE_SPEC["default"])
    slots = list(slots_override) if slots_override is not None else select_pill_slots(report, config)

    pal = palette or resolve_palette(
        config.bar_theme,
        config.bar_color,
        config.bar_opacity,
        glass_backdrop=config.glass_backdrop,
    )

    scale = 4
    s_mul = scale // 2  # spec font/icon values were authored at scale=2
    W, H = width * scale, height * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    img = _draw_pill_surface_bg(
        img,
        config,
        pal,
        hovered=hovered,
        pressed=pressed,
        focused=focused,
        disabled=disabled,
        is_floating=is_floating,
        scale=scale,
        radius_px=RADIUS_WINDOW * scale,
    )
    draw = ImageDraw.Draw(img)

    text_primary = pal.fg_disabled if disabled else pal.bar_text_primary
    text_sub = pal.fg_disabled if disabled else pal.bar_text_sub
    divider_col = pal.bar_divider
    font_top = load_ui_font(int(spec["font_top"]) * s_mul, bold=False)
    font_bot = load_ui_font(int(spec["font_bot"]) * s_mul, bold=True)
    icon_r = int(spec["icon_r"]) * s_mul

    if not slots:
        draw_provider_glyph(draw, "antigravity", 13 * scale, H / 2.0, icon_r, _rgba_tuple(text_primary, 255))
        draw.text((23 * scale, int(H * 0.28)), "Monitor · \u2013", font=font_top, fill=_rgba_tuple(text_sub, 255))
        return img.resize((width, height), Image.Resampling.BOX), []

    n = len(slots)
    pad_x = 3 * scale
    inner_w = W - pad_x * 2
    slot_w = inner_w / n
    hit_rects: list[tuple[int, int, str]] = []

    for idx, row in enumerate(slots):
        sx0 = int(pad_x + idx * slot_w)
        sx1 = int(pad_x + (idx + 1) * slot_w)
        hit_rects.append((sx0 // scale, sx1 // scale, row.row_key))

        if idx > 0:
            draw.line([sx0, 6 * scale, sx0, H - 6 * scale], fill=_rgba_tuple(divider_col, 150), width=scale)

        top_txt, bot_txt, dot_name = format_pill_slot_lines(row, config)
        if config.pill_monochrome_dots:
            dot_hex = text_sub if dot_name == "grey" else text_primary
        else:
            pal_dot_map = {
                "green": pal.bar_status_live,
                "amber": pal.bar_status_warn,
                "red": pal.bar_status_crit,
                "grey": text_sub,
            }
            dot_hex = pal_dot_map.get(dot_name, _DOT_COLOR_HEX.get(dot_name, text_sub))
        dot_rgba = _rgba_tuple(dot_hex, 255)
        icon_prov = "antigravity" if row.provider == "antigravity" else ("claude" if row.provider.startswith("claude") else row.provider)

        if config.pill_ultra_compact:
            cx = (sx0 + sx1) / 2.0
            cy = H / 2.0
            if config.pill_compact_style == "dot":
                d_r = int(4.5 * scale)
                if row.is_working:
                    draw.ellipse([cx - d_r, cy - d_r, cx + d_r, cy + d_r], outline=dot_rgba, width=int(1.5 * scale))
                else:
                    draw.ellipse([cx - d_r, cy - d_r, cx + d_r, cy + d_r], fill=dot_rgba)
            else:
                gx = cx - 2 * scale
                draw_provider_glyph(draw, icon_prov, gx, cy, icon_r, _rgba_tuple(text_primary, 255))
                dx, dy, d_r = gx + icon_r + scale, cy - icon_r + 2 * scale, int(2.5 * scale)
                if row.is_working:
                    draw.ellipse([dx - d_r, dy - d_r, dx + d_r, dy + d_r], outline=dot_rgba, width=scale)
                else:
                    draw.ellipse([dx - d_r, dy - d_r, dx + d_r, dy + d_r], fill=dot_rgba)
            continue

        gx = sx0 + 9 * scale
        gy = H / 2.0
        draw_provider_glyph(draw, icon_prov, gx, gy, icon_r, _rgba_tuple(text_primary, 255))

        dx, dy, d_r = gx + icon_r + int(0.5 * scale), gy - icon_r + int(1.5 * scale), int(2.5 * scale)
        if row.is_working:
            draw.ellipse([dx - d_r, dy - d_r, dx + d_r, dy + d_r], outline=dot_rgba, width=int(1.5 * scale))
        else:
            draw.ellipse([dx - d_r, dy - d_r, dx + d_r, dy + d_r], fill=dot_rgba)

        tx = gx + icon_r + int(4.5 * scale)
        avail_txt_w = max(24.0, sx1 - tx - 3 * scale)
        t_clip = _clip_pill_text(draw, top_txt, font_top, avail_txt_w)
        b_clip = _clip_pill_text(draw, bot_txt, font_bot, avail_txt_w)

        y_off = (scale // 2) if (pressed and not disabled) else 0
        top_y = max(2 * scale, int(H * 0.10)) + y_off
        bot_y = max(top_y + 9 * scale, int(H * 0.48))
        _draw_tabular_text(draw, (tx, top_y), t_clip, font_top, _rgba_tuple(text_sub, 255))
        _draw_tabular_text(draw, (tx, bot_y), b_clip, font_bot, _rgba_tuple(text_primary if (dot_name != "red" or disabled) else dot_hex, 255))

    return img.resize((width, height), Image.Resampling.BOX), hit_rects


def render_vertical_pill_v2(
    report: AggregatedReport | None,
    config: AppConfig,
    *,
    hovered: bool = False,
    pressed: bool = False,
    focused: bool = False,
    disabled: bool = False,
    palette: ThemePalette | None = None,
    slots_override: list[AccountQuotaRow] | None = None,
) -> tuple[Image.Image, list[tuple[int, int, str]]]:
    """Render 4x-supersampled BOX-downsampled vertical capsule for left/right screen edge dock."""
    slots = list(slots_override) if slots_override is not None else select_pill_slots(report, config)
    sz = str(config.pill_size or "default")
    width = 64 if sz == "default" else 70
    height = compute_vertical_bar_height(len(slots), config)
    pal = palette or resolve_palette(
        config.bar_theme,
        config.bar_color,
        config.bar_opacity,
        glass_backdrop=config.glass_backdrop,
    )

    scale = 4
    W, H = width * scale, height * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    img = _draw_pill_surface_bg(
        img,
        config,
        pal,
        hovered=hovered,
        pressed=pressed,
        focused=focused,
        disabled=disabled,
        is_floating=True,
        scale=scale,
        radius_px=RADIUS_WINDOW * scale,
    )
    draw = ImageDraw.Draw(img)

    text_primary = pal.fg_disabled if disabled else pal.bar_text_primary
    text_sub = pal.fg_disabled if disabled else pal.bar_text_sub
    divider_col = pal.bar_divider
    font_top = load_ui_font(int(7.2 * scale), bold=False)
    font_bot = load_ui_font(int(8.8 * scale), bold=True)
    icon_r = 6 * scale

    if not slots:
        draw_provider_glyph(draw, "antigravity", W / 2.0, H / 2.0 - 6 * scale, icon_r, _rgba_tuple(text_primary, 255))
        tb = draw.textbbox((0, 0), "\u2013", font=font_bot)
        draw.text(((W - (tb[2] - tb[0])) / 2.0, H / 2.0 + 4 * scale), "\u2013", font=font_bot, fill=_rgba_tuple(text_sub, 255))
        return img.resize((width, height), Image.Resampling.BOX), []

    pad_y = 8 * scale
    slot_h = (H - pad_y * 2) / len(slots)
    hit_rects: list[tuple[int, int, str]] = []

    for idx, row in enumerate(slots):
        sy0 = int(pad_y + idx * slot_h)
        sy1 = int(pad_y + (idx + 1) * slot_h)
        hit_rects.append((sy0 // scale, sy1 // scale, row.row_key))

        if idx > 0:
            draw.line([10 * scale, sy0, W - 10 * scale, sy0], fill=_rgba_tuple(divider_col, 150), width=scale)

        top_txt, bot_txt, dot_name = format_pill_slot_lines(row, config)
        pal_dot_map = {
            "green": pal.bar_status_live,
            "amber": pal.bar_status_warn,
            "red": pal.bar_status_crit,
            "grey": text_sub,
        }
        dot_hex = (text_sub if dot_name == "grey" else text_primary) if config.pill_monochrome_dots else pal_dot_map.get(dot_name, text_sub)
        dot_rgba = _rgba_tuple(dot_hex, 255)
        icon_prov = "antigravity" if row.provider == "antigravity" else ("claude" if row.provider.startswith("claude") else row.provider)

        cx = W / 2.0
        gy = sy0 + (15 if not config.pill_ultra_compact else (slot_h / (2.0 * scale))) * scale
        draw_provider_glyph(draw, icon_prov, cx, gy, icon_r, _rgba_tuple(text_primary, 255))
        dx, dy, d_r = cx + icon_r + 2 * scale, gy - icon_r + scale, int(2.5 * scale)
        if row.is_working:
            draw.ellipse([dx - d_r, dy - d_r, dx + d_r, dy + d_r], outline=dot_rgba, width=int(1.5 * scale))
        else:
            draw.ellipse([dx - d_r, dy - d_r, dx + d_r, dy + d_r], fill=dot_rgba)

        if config.pill_ultra_compact:
            continue

        avail_w = max(24.0, W - 10 * scale)
        t_clip = _clip_pill_text(draw, top_txt, font_top, avail_w)
        b_clip = _clip_pill_text(draw, bot_txt, font_bot, avail_w)
        tb = draw.textbbox((0, 0), t_clip, font=font_top)
        bb = draw.textbbox((0, 0), b_clip, font=font_bot)
        _draw_tabular_text(draw, ((W - (tb[2] - tb[0])) / 2.0, sy0 + 25 * scale), t_clip, font_top, _rgba_tuple(text_sub, 255))
        _draw_tabular_text(
            draw,
            ((W - (bb[2] - bb[0])) / 2.0, sy0 + 36 * scale),
            b_clip,
            font_bot,
            _rgba_tuple(text_primary if (dot_name != "red" or disabled) else dot_hex, 255),
        )

    return img.resize((width, height), Image.Resampling.BOX), hit_rects


def _build_right_notch_mask(W: int, H: int, outer_r: int, flare_r: int, inset: int = 0) -> Image.Image:
    """Build smooth concave-fillet notch silhouette flush to right edge x=W-1."""
    mask = Image.new("L", (W, H), 0)
    md = ImageDraw.Draw(mask)
    F = max(0, int(flare_r))
    bw = max(0, int(inset))
    x_l = bw
    y_t = F + bw
    y_b = H - 1 - F - bw
    if y_b <= y_t or x_l >= W:
        return mask
    eff_r = max(1, min(int(outer_r) - bw, (W - x_l) // 2, (y_b - y_t) // 2))
    md.rounded_rectangle([x_l, y_t, W + eff_r + bw, y_b], radius=eff_r, fill=255)
    if F > 0:
        # Concave quarter-circle flares blend top/bottom edge seamlessly into x=W-1
        c_r = F + bw
        md.rectangle([W - c_r, 0, W - 1, y_t], fill=255)
        md.ellipse([W - 2 * c_r, -c_r, W, c_r], fill=0)
        md.rectangle([W - c_r, y_b, W - 1, H - 1], fill=255)
        md.ellipse([W - 2 * c_r, H - 1 - c_r, W, H - 1 + c_r], fill=0)
    return mask


def _draw_concave_edge_notch_mask(
    W: int,
    H: int,
    edge: str,
    outer_r: int,
    flare_r: int,
    border_w: int = 4,
) -> tuple[Image.Image, Image.Image]:
    """Return (outer_mask, rim_mask) for concave edge notch ('right'|'left'|'top')."""
    eff_edge = str(edge or "right").strip().lower()
    if eff_edge == "top":
        outer_t = _build_right_notch_mask(H, W, outer_r, flare_r, inset=0)
        inner_t = _build_right_notch_mask(H, W, outer_r, flare_r, inset=border_w)
        outer = outer_t.transpose(Image.Transpose.ROTATE_90)
        inner = inner_t.transpose(Image.Transpose.ROTATE_90)
    elif eff_edge == "left":
        outer_r_m = _build_right_notch_mask(W, H, outer_r, flare_r, inset=0)
        inner_r_m = _build_right_notch_mask(W, H, outer_r, flare_r, inset=border_w)
        outer = outer_r_m.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        inner = inner_r_m.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    else:
        outer = _build_right_notch_mask(W, H, outer_r, flare_r, inset=0)
        inner = _build_right_notch_mask(W, H, outer_r, flare_r, inset=border_w)
    rim = ImageChops.subtract(outer, inner)
    return outer, rim


def compute_bubble_capsule_geometry(
    config: AppConfig,
    slots_count: int = 1,
    *,
    dock_edge_override: str | None = None,
) -> tuple[int, int, int, int]:
    """Compute (x, y, w, h) for multi-ring edge notch or floating stadium capsule."""
    n = max(1, min(4, int(slots_count or 1)))
    edge = str(dock_edge_override or getattr(config, "bubble_dock_edge", "right") or "right").strip().lower()
    if edge not in {"right", "left", "top", "free"}:
        edge = "right"
    is_large = str(config.pill_size or "default") in ("large", "larger", "max")
    wl, wt, wr, wb = _get_work_area()
    pos = getattr(config, "pill_bubble_pos", None)
    has_pos = isinstance(pos, (list, tuple)) and len(pos) == 2

    if edge == "top":
        cell_w = 64 if is_large else 58
        flare = NOTCH_FLARE_RADIUS
        pad_x = 8
        w = n * cell_w + pad_x * 2 + flare * 2
        h = 74 if is_large else 68
        bx = int(pos[0]) if has_pos else (wr - w - 120)
        x = max(wl + 8, min(wr - w - 8, bx))
        y = wt
        return (x, y, w, h)

    w = 64 if is_large else 58
    cell_h = 72 if is_large else 66
    flare = NOTCH_FLARE_RADIUS if edge in ("right", "left") else 0
    pad_y = 10
    h = n * cell_h + pad_y * 2 + flare * 2
    by = int(pos[1]) if has_pos else (wt + 120)
    if edge == "right":
        return (wr - w, max(wt + 8, min(wb - h - 8, by)), w, h)
    if edge == "left":
        return (wl, max(wt + 8, min(wb - h - 8, by)), w, h)
    bx = int(pos[0]) if has_pos else (wr - w - 20)
    return (
        max(wl + 6, min(wr - w - 6, bx)),
        max(wt + 6, min(wb - h - 6, by)),
        w,
        h,
    )


def render_ring_capsule_v2(
    report: AggregatedReport | None,
    config: AppConfig,
    *,
    hovered: bool = False,
    pressed: bool = False,
    focused: bool = False,
    dragging: bool = False,
    dock_edge: str | None = None,
    palette: ThemePalette | None = None,
    slots_override: list[AccountQuotaRow] | None = None,
) -> tuple[Image.Image, list[tuple[int, int, str]]]:
    """Render 4x-supersampled concave edge notch or stadium floating multi-ring capsule."""
    slots = list(slots_override) if slots_override is not None else select_pill_slots(report, config)
    slots = slots[:4]
    n = max(1, len(slots))
    raw_edge = str(dock_edge or getattr(config, "bubble_dock_edge", "right") or "right").strip().lower()
    if raw_edge not in {"right", "left", "top", "free"}:
        raw_edge = "right"
    eff_edge = "free" if dragging else raw_edge
    _gx, _gy, width, height = compute_bubble_capsule_geometry(config, n, dock_edge_override=eff_edge)
    pal = palette or resolve_palette(
        config.bar_theme,
        config.bar_color,
        config.bar_opacity,
        glass_backdrop=config.glass_backdrop,
    )

    scale = 4
    W, H = width * scale, height * scale
    if pal.bar_theme == "glass":
        if pal.is_light:
            t_op = (max(0.20, min(1.0, float(pal.bar_opacity))) - 0.20) / 0.80
            bg_alpha = int(round(255 * (0.72 + t_op * 0.26)))
        else:
            bg_alpha = int(round(255 * max(0.22, min(1.0, pal.bar_opacity))))
    else:
        bg_alpha = 248
    base_hex = (
        tint_hex(pal.bar_hover_bg, -8 if not pal.is_light else -10)
        if pressed
        else (pal.bar_hover_bg if (hovered or dragging) else pal.bar_bg)
    )
    rim_col = pal.focus_ring if focused else (pal.accent if (hovered or dragging or pressed) else pal.bar_outline)
    rim_bw = (2 if focused else 1) * scale

    is_notch = eff_edge in ("right", "left", "top")
    if is_notch:
        outer_r = NOTCH_OUTER_RADIUS * scale
        flare_r = NOTCH_FLARE_RADIUS * scale
        outer_mask, rim_mask = _draw_concave_edge_notch_mask(W, H, eff_edge, outer_r, flare_r, border_w=rim_bw)
    else:
        rad = min(W, H) // 2
        outer_mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(outer_mask).rounded_rectangle([2, 2, W - 3, H - 3], radius=rad, fill=255)
        inner_m = Image.new("L", (W, H), 0)
        ImageDraw.Draw(inner_m).rounded_rectangle(
            [2 + rim_bw, 2 + rim_bw, W - 3 - rim_bw, H - 3 - rim_bw],
            radius=max(1, rad - rim_bw),
            fill=255,
        )
        rim_mask = ImageChops.subtract(outer_mask, inner_m)

    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    fill_layer = Image.new("RGBA", (W, H), _rgba_tuple(base_hex, bg_alpha))
    if pal.bar_theme == "glass":
        top_tint = tint_hex(base_hex, 10 if not pal.is_light else 8)
        bot_tint = tint_hex(base_hex, -10 if not pal.is_light else -12)
        gd = ImageDraw.Draw(fill_layer)
        for yy in range(H):
            t = yy / max(1, H - 1)
            gd.line([(0, yy), (W - 1, yy)], fill=_rgba_tuple(blend_hex(top_tint, bot_tint, t), bg_alpha))
    fill_alpha = outer_mask.point(lambda a: (a * bg_alpha) // 255)
    fill_layer.putalpha(fill_alpha)
    img = Image.alpha_composite(img, fill_layer)

    rim_rgba = _rgba_tuple(rim_col, 235 if (hovered or dragging or focused or pressed) else 200)
    rim_layer = Image.new("RGBA", (W, H), rim_rgba)
    img.paste(rim_layer, (0, 0), rim_mask)
    draw = ImageDraw.Draw(img)

    pal_dot_map = {
        "green": pal.bar_status_live,
        "amber": pal.bar_status_warn,
        "red": pal.bar_status_crit,
        "grey": pal.bar_text_sub,
    }
    hit_rects: list[tuple[int, int, str]] = []
    flare_px = (NOTCH_FLARE_RADIUS if is_notch else 0) * scale
    is_horiz = (eff_edge == "top")
    if is_horiz:
        pad_l = flare_px + 8 * scale
        usable = max(1, W - pad_l * 2)
        cell_sz = usable / n
    else:
        pad_t = flare_px + 10 * scale
        usable = max(1, H - pad_t * 2)
        cell_sz = usable / n

    if not slots:
        draw_provider_glyph(draw, "antigravity", W / 2.0, H / 2.0 - 5 * scale, 7 * scale, _rgba_tuple(pal.bar_text_primary, 255))
        fp = load_ui_font(int(8.5 * scale), bold=True)
        tb = draw.textbbox((0, 0), "\u2013", font=fp)
        draw.text(((W - (tb[2] - tb[0])) / 2.0, H / 2.0 + 4 * scale), "\u2013", font=fp, fill=_rgba_tuple(pal.bar_text_sub, 255))
        return img.resize((width, height), Image.Resampling.BOX), []

    ring_r = int(17.5 * scale)
    ring_w = int(3.2 * scale)
    inner_r = int(ring_r - 4.2 * scale)
    inner_w = int(1.8 * scale)
    for idx, row in enumerate(slots):
        if is_horiz:
            c0 = pad_l + idx * cell_sz
            c1 = c0 + cell_sz
            cx = (c0 + c1) / 2.0
            cy = H / 2.0 - int(7.5 * scale)
            hit_rects.append((int(c0 // scale), int(c1 // scale), row.row_key))
        else:
            c0 = pad_t + idx * cell_sz
            c1 = c0 + cell_sz
            cx = W / 2.0
            cy = (c0 + c1) / 2.0 - int(7.5 * scale)
            hit_rects.append((int(c0 // scale), int(c1 // scale), row.row_key))

        w5 = row.w5h
        w7 = row.w7d
        raw_5 = w5.used_percent if config.pill_unit == "used" else w5.left_percent
        raw_7 = w7.used_percent if config.pill_unit == "used" else w7.left_percent
        pct_5 = max(0.0, min(100.0, float(raw_5))) if raw_5 is not None else None
        pct_7 = max(0.0, min(100.0, float(raw_7))) if raw_7 is not None else None

        dot_name = str(w5.dot_color or "grey")
        if config.pill_monochrome_dots:
            arc_col = pal.bar_text_sub if dot_name == "grey" else pal.bar_text_primary
        elif dot_name in ("amber", "red"):
            arc_col = pal_dot_map[dot_name]
        else:
            arc_col = str(row.accent_color or pal.bar_status_live)

        if pal.is_light:
            arc_col = ensure_contrast(arc_col, pal.bar_bg, 3.2)

        outer_box = [cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r]
        track_rgba = _rgba_tuple(pal.bar_outline, 140) if pal.is_light else _rgba_tuple(pal.bar_track, 145)
        draw.ellipse(outer_box, outline=track_rgba, width=ring_w)
        if pct_5 is not None and pct_5 > 0.0:
            draw.arc(outer_box, start=-90, end=-90 + max(5.0, (pct_5 / 100.0) * 360.0), fill=_rgba_tuple(arc_col, 255), width=ring_w)

        if pct_7 is not None and pct_7 > 0.0:
            inner_box = [cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r]
            inner_alpha = 195 if pal.is_light else 145
            draw.arc(inner_box, start=-90, end=-90 + max(4.0, (pct_7 / 100.0) * 360.0), fill=_rgba_tuple(pal.bar_text_primary, inner_alpha), width=inner_w)

        icon_prov = "antigravity" if row.provider == "antigravity" else ("claude" if row.provider.startswith("claude") else row.provider)
        draw_provider_glyph(draw, icon_prov, cx, cy, 6.2 * scale, _rgba_tuple(pal.bar_text_primary, 255))

        if row.is_working:
            wr = int(2.6 * scale)
            wx, wy = cx + ring_r * 0.72, cy - ring_r * 0.72
            draw.ellipse([wx - wr, wy - wr, wx + wr, wy + wr], fill=_rgba_tuple(base_hex, 255), outline=_rgba_tuple(arc_col, 255), width=int(1.4 * scale))

        if pct_5 is None:
            pct_txt = "\u2013"
        elif config.pill_decimals:
            pct_txt = f"{pct_5:.1f}%"
        else:
            pct_txt = f"{pct_5:.0f}%"
        fp = load_ui_font(int((7.4 if config.pill_decimals else 9.0) * scale), bold=True)
        pb = draw.textbbox((0, 0), pct_txt, font=fp)
        label_y = cy + ring_r + int(3.5 * scale) - pb[1]
        _draw_tabular_text(
            draw,
            (cx - (pb[2] - pb[0]) / 2.0, label_y),
            pct_txt,
            fp,
            _rgba_tuple(pal.bar_text_primary if dot_name != "red" else pal.bar_status_crit, 255),
        )

    return img.resize((width, height), Image.Resampling.BOX), hit_rects


def render_floating_bubble_image(
    report: AggregatedReport | None,
    config: AppConfig,
    *,
    hovered: bool = False,
    pressed: bool = False,
    focused: bool = False,
    palette: ThemePalette | None = None,
    slots_override: list[AccountQuotaRow] | None = None,
) -> Image.Image:
    """Delegate circular/capsule bubble rendering to render_ring_capsule_v2."""
    return render_ring_capsule_v2(
        report,
        config,
        hovered=hovered,
        pressed=pressed,
        focused=focused,
        palette=palette,
        slots_override=slots_override,
    )[0]


class TaskbarWidgetBar:
    """Compact widget docked on the right side of the Windows 11 taskbar."""

    def __init__(
        self,
        root: tk.Tk,
        config: AppConfig,
        on_toggle_popover: Callable[[], None],
        on_refresh: Callable[[], None],
        on_toggle_pin: Callable[[], None],
        on_toggle_startup: Callable[[], None],
        on_hide_bar: Callable[[], None],
        on_quit: Callable[[], None],
        get_startup_state: Callable[[], bool],
        on_theme_changed: Callable[[], None] | None = None,
        on_toggle_only_used: Callable[[], None] | None = None,
        on_external_activity: Callable[[], None] | None = None,
        on_select_range: Callable[[str], None] | None = None,
        on_select_display_mode: Callable[[str], None] | None = None,
        on_click_slot: Callable[[str], None] | None = None,
        on_open_settings: Callable[[], None] | None = None,
        get_claude_menu: Callable[[], tuple[str, bool]] | None = None,
        on_claude_click: Callable[[], None] | None = None,
        on_position_changed: Callable[[], None] | None = None,
        role: str | None = None,
        on_toggle_bar: Callable[[], None] | None = None,
        on_toggle_bubble: Callable[[], None] | None = None,
        get_bar_visible: Callable[[], bool] | None = None,
        get_bubble_visible: Callable[[], bool] | None = None,
        on_detach_to_bubble: Callable[[int, int], None] | None = None,
        on_snap_to_taskbar: Callable[[int], None] | None = None,
    ) -> None:
        self.root = root
        self.config = config
        self._on_toggle_popover = on_toggle_popover
        self._on_refresh = on_refresh
        self._on_toggle_pin = on_toggle_pin
        self._on_toggle_startup = on_toggle_startup
        self._on_hide_bar = on_hide_bar
        self._on_quit = on_quit
        self._get_startup_state = get_startup_state
        self._on_theme_changed = on_theme_changed
        self._on_toggle_only_used = on_toggle_only_used
        self._on_external_activity = on_external_activity
        self._on_select_range = on_select_range
        self._on_select_display_mode = on_select_display_mode
        self._on_click_slot = on_click_slot
        self._on_open_settings = on_open_settings
        self._get_claude_menu = get_claude_menu
        self._on_claude_click = on_claude_click
        self._on_position_changed = on_position_changed
        self._role = str(role).strip().lower() if role in ("bar", "bubble") else None
        self._on_toggle_bar = on_toggle_bar
        self._on_toggle_bubble = on_toggle_bubble
        self._get_bar_visible = get_bar_visible
        self._get_bubble_visible = get_bubble_visible
        self._on_detach_to_bubble = on_detach_to_bubble
        self._on_snap_to_taskbar = on_snap_to_taskbar
        self._temp_detached_bubble = False
        self._slot_hit_rects: list[tuple[int, int, str]] = []
        self._is_floating = False

        self._report: AggregatedReport | None = None
        self._hovered = False
        self._pressed = False
        self._focused = False
        self._visible = bool(config.show_floating_bubble) if self._role == "bubble" else bool(config.show_taskbar_bar)
        self._photo: ImageTk.PhotoImage | None = None
        self._last_geom: tuple[int, int, int, int] = (0, 0, 200, DEFAULT_BAR_HEIGHT)
        self._palette = resolve_palette(
            config.bar_theme,
            config.bar_color,
            config.bar_opacity,
            glass_backdrop=config.glass_backdrop,
        )

        self._drag_active = False
        self._drag_moved = False
        self._drag_shape_free = False
        self._drag_last_flush = 0.0
        self._drag_pending_job: str | None = None
        self._drag_pending_xy: tuple[int, int] | None = None
        self._styles_initialized = False
        self._drag_start_root_x = 0
        self._drag_start_root_y = 0
        self._drag_start_win_x = 0
        self._drag_start_win_y = 0
        self._drag_start_offset = 0
        self._drag_start_edge_offset = 0
        self._menu_open = False
        self._win_event_hook = None
        self._win_event_cb = None
        self._tray_event_hook = None
        self._tray_event_cb = None
        self._hooked_tray_hwnd = 0
        self._orig_wndproc: int | None = None
        self._wndproc_cb: Any = None
        self._reassert_jobs: list[str] = []
        self._ignored_top_hwnds: set[int] = set()
        self._staggered_until = 0.0
        self._pending_activity_notify = False
        self._dock_job: str | None = None
        self._last_mouse_down = False
        self._last_ulw_ok = False
        self._dock_tick = 0
        self._destroyed = False

        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)

        self.label = tk.Label(
            self.win,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self.label.pack(fill="both", expand=True)

        self.label.bind("<Enter>", self._on_enter)
        self.label.bind("<Leave>", self._on_leave)
        self.label.bind("<ButtonPress-1>", self._on_press)
        self.label.bind("<B1-Motion>", self._on_motion)
        self.label.bind("<ButtonRelease-1>", self._on_release)
        self.label.bind("<ButtonRelease-3>", self._on_right_click)
        self.win.bind("<ButtonPress-1>", self._on_press)
        self.win.bind("<B1-Motion>", self._on_motion)
        self.win.bind("<ButtonRelease-1>", self._on_release)

        self._build_context_menu()
        self.win.update_idletasks()
        self._hwnd = _get_top_hwnd(self.win)
        _detach_owner(self._hwnd)
        _apply_taskbar_window_styles(self._hwnd)
        self._styles_initialized = True
        self._install_wndproc_subclass()
        self._install_win_event_hook()
        self._sync_taskbar_event_hook()

        self.apply_theme()
        self._apply_geometry()
        if self._visible:
            self.show()

        self._dock_job = self.root.after(80, self._maintain_dock_loop)

    def set_ignored_top_hwnds(self, hwnds: set[int]) -> None:
        self._ignored_top_hwnds = {int(h) for h in hwnds if h}

    def _install_wndproc_subclass(self) -> None:
        if self._destroyed or not self._hwnd or self._orig_wndproc is not None or _set_window_long_ptr is None:
            return
        try:
            def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                try:
                    if msg == WM_MOUSEACTIVATE:
                        return MA_NOACTIVATE
                    if msg == WM_WINDOWPOSCHANGING and lparam and self._visible and not self._destroyed and not self._menu_open:
                        pos = ctypes.cast(lparam, ctypes.POINTER(_WINDOWPOS)).contents
                        if not (pos.flags & SWP_HIDEWINDOW) and not (pos.flags & SWP_NOZORDER):
                            pos.hwndInsertAfter = ctypes.wintypes.HWND(HWND_TOPMOST)
                except Exception:
                    pass
                if self._orig_wndproc:
                    return int(ctypes.windll.user32.CallWindowProcW(self._orig_wndproc, hwnd, msg, wparam, lparam))
                return 0

            self._wndproc_cb = WNDPROC(_wndproc)
            cb_ptr = ctypes.cast(self._wndproc_cb, ctypes.c_void_p)
            prev = _set_window_long_ptr(self._hwnd, GWLP_WNDPROC, cb_ptr)
            if prev:
                self._orig_wndproc = int(prev)
        except Exception:
            self._orig_wndproc = None
            self._wndproc_cb = None

    def _remove_wndproc_subclass(self) -> None:
        if self._orig_wndproc and self._hwnd and _set_window_long_ptr is not None:
            try:
                _set_window_long_ptr(self._hwnd, GWLP_WNDPROC, ctypes.c_void_p(self._orig_wndproc))
            except Exception:
                pass
        self._orig_wndproc = None
        self._wndproc_cb = None

    def _handle_win_event(
        self,
        _hook: object,
        _event: int,
        event_hwnd: int,
        _id_obj: int,
        _id_child: int,
        _thread_id: int,
        _time_ms: int,
    ) -> None:
        if self._destroyed or not self._visible or self._drag_active or self._menu_open:
            return
        if event_hwnd and int(event_hwnd) == int(self._hwnd):
            return
        try:
            # Never call into _tkinter inside WINEVENTPROC while Tcl_DoOneEvent may hold the Tcl lock with GIL released
            self.ensure_on_top(force=False)
            self._staggered_until = time.monotonic() + 0.22
            self._pending_activity_notify = True
        except Exception:
            pass

    def _handle_tray_win_event(
        self,
        _hook: object,
        event: int,
        event_hwnd: int,
        _id_obj: int,
        _id_child: int,
        _thread_id: int,
        _time_ms: int,
    ) -> None:
        if self._destroyed or not self._visible or self._drag_active or self._menu_open:
            return
        if event_hwnd and int(event_hwnd) == int(self._hwnd):
            return
        try:
            displaced = not _is_window_above_taskbar(self._hwnd, ignore_hwnds=self._ignored_top_hwnds)
            if displaced:
                self._raise_topmost()
            if displaced or event in (EVENT_OBJECT_SHOW, EVENT_OBJECT_REORDER):
                self._staggered_until = time.monotonic() + 0.22
                self._pending_activity_notify = True
        except Exception:
            pass

    def _install_win_event_hook(self) -> None:
        """Listen for foreground and restore changes across all processes to reassert topmost z-order."""
        try:
            self._win_event_cb = WINEVENTPROC(self._handle_win_event)
            hook = ctypes.windll.user32.SetWinEventHook(
                EVENT_SYSTEM_FOREGROUND,
                EVENT_SYSTEM_MINIMIZEEND,
                0,
                self._win_event_cb,
                0,
                0,
                WINEVENT_OUTOFCONTEXT,
            )
            if hook:
                self._win_event_hook = hook
        except Exception:
            self._win_event_hook = None

    def _sync_taskbar_event_hook(self) -> None:
        """Attach a WinEvent hook scoped to Explorer's Shell_TrayWnd thread to catch taskbar reorders."""
        if self._destroyed:
            return
        try:
            user32 = ctypes.windll.user32
            tray = int(user32.FindWindowW("Shell_TrayWnd", None) or 0)
            if tray == self._hooked_tray_hwnd and self._tray_event_hook:
                return
            if self._tray_event_hook:
                try:
                    user32.UnhookWinEvent(self._tray_event_hook)
                except Exception:
                    pass
                self._tray_event_hook = None
            self._hooked_tray_hwnd = tray
            if not tray:
                return
            tray_pid = ctypes.wintypes.DWORD(0)
            tray_tid = int(user32.GetWindowThreadProcessId(tray, ctypes.byref(tray_pid)) or 0)
            if not tray_tid or not tray_pid.value:
                return
            if self._tray_event_cb is None:
                self._tray_event_cb = WINEVENTPROC(self._handle_tray_win_event)
            hook = user32.SetWinEventHook(
                EVENT_OBJECT_CREATE,
                EVENT_OBJECT_REORDER,
                0,
                self._tray_event_cb,
                int(tray_pid.value),
                tray_tid,
                WINEVENT_OUTOFCONTEXT,
            )
            if hook:
                self._tray_event_hook = hook
        except Exception:
            pass

    def _build_context_menu(self) -> None:
        self.menu = tk.Menu(
            self.win,
            tearoff=0,
            bg="#1C1C1E",
            fg="#F5F5F7",
            activebackground="#0A84FF",
            activeforeground="#FFFFFF",
            bd=1,
            relief="solid",
        )

    def apply_theme(self) -> None:
        self._palette = resolve_palette(
            self.config.bar_theme,
            self.config.bar_color,
            self.config.bar_opacity,
            glass_backdrop=self.config.glass_backdrop,
        )
        if not self._styles_initialized:
            _detach_owner(self._hwnd)
            _apply_taskbar_window_styles(self._hwnd, round_mode=DWMWCP_DONOTROUND)
            self._styles_initialized = True
        self._apply_geometry()
        self._render_image()
        if self._visible:
            self._raise_topmost()
            self._schedule_staggered_reassert()

    def update_opacity_live(self, opacity: float) -> None:
        """Update widget translucency via ULW only with zero SWP_FRAMECHANGED or flash."""
        op = max(0.20, min(1.0, float(opacity)))
        self._palette = resolve_palette(
            self.config.bar_theme,
            self.config.bar_color,
            op,
            glass_backdrop=self.config.glass_backdrop,
        )
        self._render_image()

    def _set_theme_preset(self, theme: str, color: str | None = None) -> None:
        self.config.bar_theme = theme
        if color is not None:
            self.config.bar_color = color
        self.config.save()
        self.apply_theme()
        if self._on_theme_changed:
            self._on_theme_changed()

    def _pick_custom_color(self) -> None:
        _, hex_col = colorchooser.askcolor(
            color=self.config.bar_color,
            parent=self.win,
            title="Pick Taskbar Bar Color",
        )
        if hex_col:
            self._set_theme_preset("color", hex_col.upper())

    def update_report(self, report: AggregatedReport) -> None:
        self._report = report
        self._apply_geometry()
        self._render_image()

    def get_hwnd(self) -> int:
        return int(getattr(self, "_hwnd", 0) or 0)

    def _effective_dock_mode(self) -> str:
        if self._role == "bubble":
            return "bubble"
        if self._role == "bar":
            if self._temp_detached_bubble:
                return "bubble"
            dm = str(getattr(self.config, "pill_dock_mode", "taskbar") or "taskbar").strip().lower()
            return dm if dm in {"taskbar", "top", "left", "right"} else "taskbar"
        return str(getattr(self.config, "pill_dock_mode", "taskbar") or "taskbar").strip().lower()

    def set_visible(self, visible: bool) -> None:
        self._visible = bool(visible)
        if self._role == "bubble":
            self.config.show_floating_bubble = bool(visible)
        else:
            self.config.show_taskbar_bar = bool(visible)
        self.config.save()
        if visible:
            self.show()
        else:
            self.win.withdraw()

    def is_visible(self) -> bool:
        return self._visible

    def reset_position(self) -> None:
        self.config.pill_dock_mode = "taskbar"
        self.config.bubble_dock_edge = "right"
        self.config.taskbar_x_offset = 0
        self.config.pill_edge_offset = 0
        self.config.pill_bubble_pos = None
        self.config.save()
        self._apply_geometry()
        self._render_image()
        if self._on_position_changed:
            try:
                self._on_position_changed()
            except Exception:
                pass

    def set_bubble_dock_edge(self, edge: str) -> None:
        e = str(edge or "right").strip().lower()
        if e not in {"right", "left", "top", "free"}:
            return
        self.config.bubble_dock_edge = e
        if not bool(getattr(self.config, "show_floating_bubble", False)) and self._on_toggle_bubble is not None:
            self._on_toggle_bubble()
        else:
            self.config.save()
            self._apply_geometry()
            self._render_image()
            if self._visible:
                self._raise_topmost()
            if self._on_position_changed:
                try:
                    self._on_position_changed()
                except Exception:
                    pass

    def set_dock_mode(self, mode: str) -> None:
        m = str(mode or "taskbar").strip().lower()
        if m not in {"taskbar", "top", "left", "right", "bubble"}:
            return
        self.config.pill_dock_mode = m
        self.config.save()
        self._apply_geometry()
        self._render_image()
        if self._visible:
            self._raise_topmost()
        if self._on_position_changed:
            try:
                self._on_position_changed()
            except Exception:
                pass

    def show(self) -> None:
        self._visible = True
        self._apply_geometry()
        _detach_owner(self._hwnd)
        _apply_taskbar_window_styles(self._hwnd, round_mode=DWMWCP_DONOTROUND)
        self.win.deiconify()
        _detach_owner(self._hwnd)
        _apply_taskbar_window_styles(self._hwnd, round_mode=DWMWCP_DONOTROUND)
        self._install_wndproc_subclass()
        self._raise_topmost()
        self._render_image()
        self._schedule_staggered_reassert()

    def hide(self) -> None:
        self.win.withdraw()

    def get_anchor_rect(self) -> tuple[int, int, int, int]:
        if self._visible and self.win.winfo_viewable():
            try:
                return (
                    self.win.winfo_x(),
                    self.win.winfo_y(),
                    self.win.winfo_x() + self.win.winfo_width(),
                    self.win.winfo_y() + self.win.winfo_height(),
                )
            except Exception:
                pass
        if not self._visible:
            rect = ctypes.wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
            return (int(rect.right) - 220, int(rect.bottom), int(rect.right) - 12, int(rect.bottom) + 40)
        x, y, w, h = self._last_geom
        return (x, y, x + w, y + h)

    def _current_bar_snapshots(self) -> list[AgentSnapshot]:
        return select_bar_snapshots(self._report, self.config)

    def _use_v2_pill(self) -> bool:
        return bool(self._report and self._report.account_rows)

    def _apply_geometry(self) -> None:
        dock = self._effective_dock_mode()
        if dock == "bubble":
            slots = select_pill_slots(self._report, self.config) if self._report else []
            eff_edge = "free" if (self._drag_active and self._drag_moved) else None
            x, y, w, h = compute_bubble_capsule_geometry(
                self.config,
                slots_count=max(1, len(slots)),
                dock_edge_override=eff_edge,
            )
            self._is_floating = True
        elif self._use_v2_pill() or dock != "taskbar":
            bar_w, bar_h = compute_fixed_bar_width(self.config)
            slots = select_pill_slots(self._report, self.config) if self._report else []
            if dock == self.config.pill_dock_mode:
                x, y, w, h, is_flt = compute_widget_geometry(
                    self.config,
                    bar_w=bar_w,
                    bar_h=bar_h,
                    slots_count=max(1, len(slots)),
                )
            else:
                orig_dm = self.config.pill_dock_mode
                try:
                    self.config.pill_dock_mode = dock
                    x, y, w, h, is_flt = compute_widget_geometry(
                        self.config,
                        bar_w=bar_w,
                        bar_h=bar_h,
                        slots_count=max(1, len(slots)),
                    )
                finally:
                    self.config.pill_dock_mode = orig_dm
            self._is_floating = is_flt
        else:
            snaps = self._current_bar_snapshots()
            bar_w = compute_bar_width(len(snaps))
            x, y, w, h = compute_dock_geometry(bar_w, self.config.taskbar_x_offset)
            self._is_floating = False
        needs_move = (x, y, w, h) != self._last_geom
        if not needs_move:
            try:
                cur_rect = win32gui.GetWindowRect(self._hwnd)
                if cur_rect != (x, y, x + w, y + h):
                    needs_move = True
            except Exception:
                needs_move = True
        if needs_move:
            self._last_geom = (x, y, w, h)
            self.win.geometry(f"{w}x{h}+{x}+{y}")
            self.win.update_idletasks()
            self._render_image()

    def _raise_topmost(self) -> None:
        if self._destroyed or not self._visible or self._menu_open:
            return
        try:
            user32 = ctypes.windll.user32
            _detach_owner(self._hwnd)
            _apply_taskbar_window_styles(self._hwnd, round_mode=None)
            if not user32.IsWindowVisible(self._hwnd):
                user32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
            user32.SetWindowPos(
                self._hwnd,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
        except Exception:
            try:
                self.win.lift()
            except Exception:
                pass

    def ensure_on_top(self, force: bool = False) -> None:
        """Verify exstyles and z-order relative to Shell_TrayWnd and overlapping windows, raising if displaced."""
        if self._destroyed or not self._visible or self._drag_active or self._menu_open:
            return
        if force or not _is_window_above_taskbar(self._hwnd, ignore_hwnds=self._ignored_top_hwnds):
            self._raise_topmost()

    def _cancel_reassert_jobs(self) -> None:
        for job_id in self._reassert_jobs:
            try:
                self.root.after_cancel(job_id)
            except Exception:
                pass
        self._reassert_jobs.clear()

    def _schedule_staggered_reassert(self) -> None:
        if self._destroyed:
            return
        self._cancel_reassert_jobs()
        for delay_ms in (15, 60, 160):
            try:
                jid = self.root.after(delay_ms, self._run_scheduled_reassert)
                self._reassert_jobs.append(jid)
            except Exception:
                pass

    def _run_scheduled_reassert(self) -> None:
        self.ensure_on_top(force=False)
        if self._on_external_activity:
            try:
                self._on_external_activity()
            except Exception:
                pass

    def _render_image(self) -> None:
        x, y, w, h = self._last_geom
        dock = self._effective_dock_mode()
        if dock == "bubble":
            is_dragging = bool(self._drag_active and self._drag_moved)
            pil_img, rects = render_ring_capsule_v2(
                self._report,
                self.config,
                hovered=self._hovered,
                pressed=self._pressed,
                focused=self._focused,
                dragging=is_dragging,
                dock_edge="free" if is_dragging else None,
                palette=self._palette,
            )
            self._slot_hit_rects = rects
        elif dock in ("left", "right"):
            pil_img, rects = render_vertical_pill_v2(
                self._report,
                self.config,
                hovered=self._hovered,
                pressed=self._pressed,
                focused=self._focused,
                palette=self._palette,
            )
            self._slot_hit_rects = rects
        elif self._use_v2_pill():
            pil_img, rects = render_taskbar_pill_v2(
                self._report,
                self.config,
                hovered=self._hovered,
                pressed=self._pressed,
                focused=self._focused,
                palette=self._palette,
                is_floating=self._is_floating,
            )
            self._slot_hit_rects = rects
        else:
            self._slot_hit_rects = []
            snaps = self._current_bar_snapshots()
            pil_img = render_taskbar_pill_image(
                self._report,
                width=w,
                height=h,
                hovered=self._hovered,
                pressed=self._pressed,
                focused=self._focused,
                theme=self.config.bar_theme,
                bar_color=self.config.bar_color,
                bar_opacity=self.config.bar_opacity,
                pinned_ids=self.config.pinned_bar_providers,
                snapshots=snaps,
                palette=self._palette,
                display_mode=self.config.display_mode,
                time_range=self.config.time_range,
            )
        _detach_owner(self._hwnd)
        _apply_taskbar_window_styles(self._hwnd, round_mode=None)
        self._last_ulw_ok = _present_layered_rgba(self._hwnd, pil_img, x, y)
        if not self._last_ulw_ok:
            self._photo = ImageTk.PhotoImage(pil_img)
            self.label.configure(image=self._photo)

    def _maintain_dock_loop(self) -> None:
        self._dock_job = None
        if self._destroyed:
            return
        in_burst = False
        try:
            if self._visible and not self._drag_active and not self._menu_open:
                self._dock_tick += 1
                user32 = ctypes.windll.user32
                if not user32.IsWindowVisible(self._hwnd):
                    user32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
                    self._render_image()
                l_down = bool(user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
                r_down = bool(user32.GetAsyncKeyState(VK_RBUTTON) & 0x8000)
                mouse_down = l_down or r_down
                now_mono = time.monotonic()
                if mouse_down != self._last_mouse_down:
                    self._last_mouse_down = mouse_down
                    self._staggered_until = now_mono + 0.22
                    self._pending_activity_notify = True
                in_burst = now_mono < self._staggered_until
                self.ensure_on_top(force=False)
                if self._pending_activity_notify:
                    self._pending_activity_notify = False
                    if self._on_external_activity:
                        self._on_external_activity()
                if self._dock_tick % 12 == 0:
                    self._sync_taskbar_event_hook()
                    self._apply_geometry()
        except Exception:
            pass
        finally:
            if not self._destroyed:
                delay = 20 if in_burst else 80
                try:
                    self._dock_job = self.root.after(delay, self._maintain_dock_loop)
                except Exception:
                    self._dock_job = None

    def get_bar_diagnostics(self) -> dict[str, Any]:
        """Return documented Win32 diagnostic state for taskbar z-order troubleshooting."""
        user32 = ctypes.windll.user32
        hwnd = int(self._hwnd or 0)
        tray_hwnd = int(user32.FindWindowW("Shell_TrayWnd", None) or 0)
        ex_style = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE)) if hwnd else 0
        owner = int(user32.GetWindow(hwnd, GW_OWNER) or 0) if hwnd else 0
        visible = bool(user32.IsWindowVisible(hwnd)) if hwnd else False
        occluding = _find_occluding_windows(hwnd, tray_hwnd=tray_hwnd, ignore_hwnds=self._ignored_top_hwnds)
        return {
            "bar_hwnd": hwnd,
            "ex_style": hex(ex_style),
            "owner": owner,
            "visible": visible,
            "rect": list(_get_window_rect(hwnd) or ()),
            "tray_hwnd": tray_hwnd,
            "tray_rect": list(_get_window_rect(tray_hwnd) or ()) if tray_hwnd else [],
            "ulw_ok": self._last_ulw_ok,
            "occluding_windows": [
                {"hwnd": int(h), "class": cls, "rect": list(rc)} for h, cls, rc in occluding
            ],
        }

    def _on_enter(self, _event: tk.Event) -> None:
        self._hovered = True
        self._render_image()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        if self._drag_active:
            return
        self._pressed = False
        self._render_image()

    def _sample_cursor_or(self, x_root: int, y_root: int) -> tuple[int, int]:
        try:
            u = ctypes.windll.user32
            if u.GetAsyncKeyState(0x01) & 0x8000:
                pt = ctypes.wintypes.POINT()
                if u.GetCursorPos(ctypes.byref(pt)):
                    return (int(pt.x), int(pt.y))
        except Exception:
            pass
        return (int(x_root), int(y_root))

    def _on_press(self, event: tk.Event) -> None:
        rx, ry = self._sample_cursor_or(int(event.x_root), int(event.y_root))
        self._drag_active = True
        self._drag_moved = False
        self._drag_shape_free = False
        self._drag_last_flush = 0.0
        self._drag_pending_xy = None
        self._pressed = True
        self._drag_start_root_x = rx
        self._drag_start_root_y = ry
        self._drag_start_win_x = int(self._last_geom[0])
        self._drag_start_win_y = int(self._last_geom[1])
        self._drag_start_offset = int(self.config.taskbar_x_offset)
        self._drag_start_edge_offset = int(getattr(self.config, "pill_edge_offset", 0) or 0)

    def _move_hwnd_fast(self, nx: int, ny: int) -> None:
        gw, gh = int(self._last_geom[2]), int(self._last_geom[3])
        wl, wt, wr, wb = _get_work_area()
        cx = max(wl - 4, min(wr - gw + 4, int(nx)))
        cy = max(wt - 4, min(wb + 48, int(ny)))
        self._last_geom = (cx, cy, gw, gh)
        if self._hwnd:
            try:
                ctypes.windll.user32.SetWindowPos(
                    ctypes.wintypes.HWND(self._hwnd),
                    HWND_TOPMOST,
                    cx,
                    cy,
                    0,
                    0,
                    SWP_NOSIZE | SWP_NOACTIVATE,
                )
                return
            except Exception:
                pass
        try:
            self.win.geometry(f"+{cx}+{cy}")
        except Exception:
            pass

    def _scheduled_drag_flush(self) -> None:
        self._drag_pending_job = None
        pt = self._drag_pending_xy
        if not self._drag_active or pt is None:
            self._drag_pending_xy = None
            return
        lx, ly = self._sample_cursor_or(pt[0], pt[1])
        self._apply_motion_xy(lx, ly)

    def _on_motion(self, event: tk.Event) -> None:
        if not self._drag_active:
            return
        lx, ly = self._sample_cursor_or(int(event.x_root), int(event.y_root))
        now = time.monotonic()
        if self._drag_last_flush == 0.0 or (now - self._drag_last_flush) >= 0.008:
            if self._drag_pending_job is not None:
                try:
                    self.win.after_cancel(self._drag_pending_job)
                except Exception:
                    pass
                self._drag_pending_job = None
            self._apply_motion_xy(lx, ly)
            return
        self._drag_pending_xy = (lx, ly)
        if self._drag_pending_job is None:
            try:
                self._drag_pending_job = self.win.after(8, self._scheduled_drag_flush)
            except Exception:
                self._apply_motion_xy(lx, ly)

    def _apply_motion_xy(self, rx: int, ry: int) -> None:
        self._drag_pending_xy = None
        self._drag_last_flush = time.monotonic()
        if not self._drag_active:
            return
        dx = rx - self._drag_start_root_x
        dy = ry - self._drag_start_root_y
        was_moved = self._drag_moved
        if not was_moved and (abs(dx) > 5 or abs(dy) > 5):
            self._drag_moved = True
        if not self._drag_moved:
            return

        dock = self._effective_dock_mode()
        can_morph = bool(getattr(self.config, "pill_drag_to_bubble", True))

        if dock == "taskbar":
            if can_morph and abs(dy) > 36:
                slots = select_pill_slots(self._report, self.config) if self._report else []
                _gx, _gy, bw, bh = compute_bubble_capsule_geometry(
                    self.config, slots_count=max(1, len(slots)), dock_edge_override="free"
                )
                if self._role == "bar" and self._on_detach_to_bubble is not None:
                    self._temp_detached_bubble = True
                else:
                    self.config.pill_dock_mode = "bubble"
                    self.config.show_floating_bubble = True
                    self.config.bubble_dock_edge = "free"
                nx, ny = rx - bw // 2, ry - bh // 2
                self.config.pill_bubble_pos = [nx, ny]
                self._drag_start_win_x = nx
                self._drag_start_win_y = ny
                self._drag_start_root_x = rx
                self._drag_start_root_y = ry
                self._drag_shape_free = True
                self._apply_geometry()
                self._render_image()
            else:
                new_off = max(-1400, min(600, self._drag_start_offset + dx))
                self.config.taskbar_x_offset = new_off
                nx = self._drag_start_win_x + (new_off - self._drag_start_offset)
                self._move_hwnd_fast(nx, int(self._drag_start_win_y))
        elif dock == "top":
            if can_morph and dy > 36:
                slots = select_pill_slots(self._report, self.config) if self._report else []
                _gx, _gy, bw, bh = compute_bubble_capsule_geometry(
                    self.config, slots_count=max(1, len(slots)), dock_edge_override="free"
                )
                if self._role == "bar" and self._on_detach_to_bubble is not None:
                    self._temp_detached_bubble = True
                else:
                    self.config.pill_dock_mode = "bubble"
                    self.config.show_floating_bubble = True
                    self.config.bubble_dock_edge = "free"
                nx, ny = rx - bw // 2, ry - bh // 2
                self.config.pill_bubble_pos = [nx, ny]
                self._drag_start_win_x = nx
                self._drag_start_win_y = ny
                self._drag_start_root_x = rx
                self._drag_start_root_y = ry
                self._drag_shape_free = True
                self._apply_geometry()
                self._render_image()
            else:
                self.config.pill_edge_offset = max(-2000, min(2000, self._drag_start_edge_offset + dx))
                self._move_hwnd_fast(self._drag_start_win_x + dx, int(self._drag_start_win_y))
        elif dock in ("left", "right"):
            pull_inward = (dx > 36) if dock == "left" else (dx < -36)
            if can_morph and pull_inward:
                slots = select_pill_slots(self._report, self.config) if self._report else []
                _gx, _gy, bw, bh = compute_bubble_capsule_geometry(
                    self.config, slots_count=max(1, len(slots)), dock_edge_override="free"
                )
                if self._role == "bar" and self._on_detach_to_bubble is not None:
                    self._temp_detached_bubble = True
                else:
                    self.config.pill_dock_mode = "bubble"
                    self.config.show_floating_bubble = True
                    self.config.bubble_dock_edge = "free"
                nx, ny = rx - bw // 2, ry - bh // 2
                self.config.pill_bubble_pos = [nx, ny]
                self._drag_start_win_x = nx
                self._drag_start_win_y = ny
                self._drag_start_root_x = rx
                self._drag_start_root_y = ry
                self._drag_shape_free = True
                self._apply_geometry()
                self._render_image()
            else:
                self.config.pill_edge_offset = max(-2000, min(2000, self._drag_start_edge_offset + dy))
                self._move_hwnd_fast(int(self._drag_start_win_x), self._drag_start_win_y + dy)
        else:
            # Free or edge-notch bubble: morph notch to free-floating ONCE on first drag pixel
            nx = self._drag_start_win_x + dx
            ny = self._drag_start_win_y + dy
            self.config.pill_bubble_pos = [nx, ny]
            if not self._drag_shape_free:
                self._drag_shape_free = True
                cur_edge = str(getattr(self.config, "bubble_dock_edge", "right") or "right").strip().lower()
                if cur_edge != "free":
                    self._apply_geometry()
                    self._render_image()
                    return
            self._move_hwnd_fast(nx, ny)

    def hit_test_slot(self, x_px: int, y_px: int = 0) -> str | None:
        """Return row_key for the pill slot containing local coordinate, if any."""
        dock = self._effective_dock_mode()
        if dock == "bubble":
            bedge = "free" if (self._drag_active and self._drag_moved) else str(getattr(self.config, "bubble_dock_edge", "right") or "right").strip().lower()
            coord = x_px if bedge == "top" else y_px
            for p0, p1, rk in self._slot_hit_rects:
                if p0 <= coord <= p1:
                    return rk
            return None
        coord = y_px if dock in ("left", "right") else x_px
        for p0, p1, rk in self._slot_hit_rects:
            if p0 <= coord <= p1:
                return rk
        return None

    def _on_release(self, event: tk.Event) -> None:
        if self._drag_pending_job is not None:
            try:
                self.win.after_cancel(self._drag_pending_job)
            except Exception:
                pass
            self._drag_pending_job = None
        pt = self._drag_pending_xy
        if self._drag_active and pt is not None:
            self._apply_motion_xy(pt[0], pt[1])
        self._drag_pending_xy = None
        was_pressed = self._pressed
        moved = self._drag_moved
        was_detached = self._temp_detached_bubble
        self._drag_active = False
        self._drag_moved = False
        self._drag_shape_free = False
        self._pressed = False
        self._temp_detached_bubble = False
        if moved:
            if was_detached and self._role == "bar" and self._on_detach_to_bubble is not None:
                pos = self.config.pill_bubble_pos or [self._last_geom[0], self._last_geom[1]]
                self._on_detach_to_bubble(int(pos[0]), int(pos[1]))
                return
            dock = self._effective_dock_mode()
            if dock == "bubble":
                gx, gy, gw, gh = self._last_geom
                cx, cy = gx + gw // 2, gy + gh // 2
                wl, wt, wr, wb = _get_work_area()
                snapped = False
                if True:
                    try:
                        tray_hwnd = int(win32gui.FindWindow("Shell_TrayWnd", None) or 0)
                        if tray_hwnd:
                            tl, tt, tr, tb = win32gui.GetWindowRect(tray_hwnd)
                            if tl <= cx <= tr and (tt - 28) <= cy <= tb:
                                bar_w, bar_h = compute_fixed_bar_width(self.config)
                                bx, _by, _bw, _bh, _fl = compute_dock_geometry_ex(bar_w=bar_w, x_offset=0, bar_h=bar_h)
                                drop_x_off = max(-1400, min(600, cx - (bx + bar_w // 2)))
                                if self._role == "bubble" and self._on_snap_to_taskbar is not None:
                                    self._on_snap_to_taskbar(drop_x_off)
                                    return
                                self.config.pill_dock_mode = "taskbar"
                                self.config.show_floating_bubble = False
                                self.config.pill_bubble_pos = None
                                self.config.taskbar_x_offset = drop_x_off
                                snapped = True
                    except Exception:
                        pass
                if not snapped:
                    if (gx + gw) >= (wr - 36):
                        self.config.bubble_dock_edge = "right"
                    elif gx <= (wl + 36):
                        self.config.bubble_dock_edge = "left"
                    elif gy <= (wt + 36):
                        self.config.bubble_dock_edge = "top"
                    else:
                        self.config.bubble_dock_edge = "free"
                    self.config.pill_bubble_pos = [int(gx), int(gy)]
                self._apply_geometry()
            self.config.save()
            self._render_image()
            if self._on_position_changed:
                try:
                    self._on_position_changed()
                except Exception:
                    pass
        else:
            self._render_image()
            if was_pressed:
                slot_key = self.hit_test_slot(
                    int(getattr(event, "x", -1)),
                    int(getattr(event, "y", -1)),
                )
                if slot_key and self._on_click_slot is not None:
                    self._on_click_slot(slot_key)
                else:
                    self._on_toggle_popover()

    def _toggle_only_used_click(self) -> None:
        if self._on_toggle_only_used:
            self._on_toggle_only_used()
        else:
            self.config.bar_only_used = not self.config.bar_only_used
            self.config.save()
            self._apply_geometry()
            self._render_image()

    def _select_range_click(self, rng: str) -> None:
        if self._on_select_range:
            self._on_select_range(rng)
        else:
            self.config.time_range = rng
            self.config.save()
            self._apply_geometry()
            self._render_image()

    def _select_display_mode_click(self, mode: str) -> None:
        if self._on_select_display_mode:
            self._on_select_display_mode(mode)
        else:
            self.config.display_mode = mode
            self.config.save()
            self._apply_geometry()
            self._render_image()

    def _on_right_click(self, event: tk.Event) -> None:
        pal = self._palette
        self.menu.configure(
            bg=pal.bg_root,
            fg=pal.text_primary,
            activebackground=pal.accent,
            activeforeground=pal.accent_fg,
        )
        self.menu.delete(0, "end")
        # Short menu: the things you do often. Theme, display mode, token range,
        # position and the rest now live in Settings (one click away).
        self.menu.add_command(label="Open Monitor", command=self._on_toggle_popover)
        if self._on_open_settings is not None:
            self.menu.add_command(label="Settings...", command=self._on_open_settings)
        self.menu.add_command(label="Refresh Now", command=self._on_refresh)
        if self._get_claude_menu is not None and self._on_claude_click is not None:
            try:
                c_label, _c_signed_in = self._get_claude_menu()
            except Exception:
                c_label = "Claude Pro..."
            self.menu.add_separator()
            self.menu.add_command(label=c_label[:60], command=self._on_claude_click)
        self.menu.add_separator()
        only_var = tk.BooleanVar(master=self.menu, value=bool(self.config.bar_only_used))
        self.menu.add_checkbutton(
            label="Only Show Active/Used", variable=only_var, command=self._toggle_only_used_click
        )
        bar_vis = bool(self._get_bar_visible()) if self._get_bar_visible is not None else self.is_visible()
        bar_var = tk.BooleanVar(master=self.menu, value=bar_vis)
        self.menu.add_checkbutton(
            label="Show Widget",
            variable=bar_var,
            command=self._on_toggle_bar if self._on_toggle_bar is not None else self._on_hide_bar,
        )
        menu_vars: list[tk.BooleanVar] = [only_var, bar_var]
        cur_dock = str(getattr(self.config, "pill_dock_mode", "taskbar") or "taskbar").strip().lower()
        sw_lbl = "Switch to Taskbar Bar" if cur_dock == "bubble" else "Switch to Side / Bubble"
        sw_cmd = self._on_toggle_bubble if self._on_toggle_bubble is not None else (lambda: self.set_dock_mode("taskbar" if cur_dock == "bubble" else "bubble"))
        self.menu.add_command(label=sw_lbl, command=sw_cmd)

        bub_menu = tk.Menu(
            self.menu,
            tearoff=0,
            bg=pal.bg_root,
            fg=pal.text_primary,
            activebackground=pal.accent,
            activeforeground=pal.accent_fg,
        )
        cur_bedge = str(getattr(self.config, "bubble_dock_edge", "right") or "right").strip().lower()
        for bk, bl in (
            ("right", "Right Edge"),
            ("left", "Left Edge"),
            ("top", "Top Edge"),
            ("free", "Free Floating"),
        ):
            bv = tk.BooleanVar(master=bub_menu, value=(cur_bedge == bk))
            menu_vars.append(bv)

            def _pick_bub_dock(e: str = bk) -> None:
                self.config.bubble_dock_edge = e
                self.config.pill_dock_mode = "bubble"
                self.config.show_floating_bubble = True
                self.config.save()
                self._apply_geometry()
                self._render_image()
                if self._visible:
                    self._raise_topmost()
                if self._on_position_changed:
                    try:
                        self._on_position_changed()
                    except Exception:
                        pass

            bub_menu.add_checkbutton(label=bl, variable=bv, command=_pick_bub_dock)
        self.menu.add_cascade(label="Side / Bubble Dock", menu=bub_menu)
        self.menu.add_command(label="Reset Position", command=self.reset_position)
        self.menu.add_separator()
        self.menu.add_command(label="Quit", command=self._on_quit)
        self._menu_vars = menu_vars
        try:
            self._menu_open = True
            self.menu.tk_popup(int(event.x_root), int(event.y_root) - 10)
        finally:
            self._menu_open = False
            self.menu.grab_release()
            self._schedule_staggered_reassert()

    def destroy(self) -> None:
        self._destroyed = True
        if self._dock_job is not None:
            try:
                self.root.after_cancel(self._dock_job)
            except Exception:
                pass
            self._dock_job = None
        self._cancel_reassert_jobs()
        if self._win_event_hook:
            try:
                ctypes.windll.user32.UnhookWinEvent(self._win_event_hook)
            except Exception:
                pass
            self._win_event_hook = None
        self._win_event_cb = None
        if self._tray_event_hook:
            try:
                ctypes.windll.user32.UnhookWinEvent(self._tray_event_hook)
            except Exception:
                pass
            self._tray_event_hook = None
        self._tray_event_cb = None
        self._remove_wndproc_subclass()
        _detach_owner(self._hwnd)
        try:
            self.win.destroy()
        except Exception:
            pass
