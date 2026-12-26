from __future__ import annotations

import ctypes
import ctypes.wintypes
import threading
import time
from pathlib import Path
from typing import Callable

import win32api
import win32con
import win32gui
from PIL import Image, ImageDraw

from config import DATA_DIR
from models import AggregatedReport
from pricing import format_cost, format_tokens

TRAY_CLASS_NAME = "AIAgentUsageMonitorTrayClass"
TRAY_WINDOW_TITLE = "AIAgentUsageMonitorTrayWindow"

WM_TRAYICON = win32con.WM_USER + 20
WM_SHOW_FLYOUT = win32con.WM_USER + 42
WM_UPDATE_ICON = win32con.WM_USER + 43
WM_HOTKEY = 0x0312
WM_SHOW_TOAST = win32con.WM_USER + 44
HOTKEY_SYNC_ID = 1
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002

try:
    _tray_user32 = ctypes.windll.user32
    _tray_user32.RegisterHotKey.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.c_int,
        ctypes.wintypes.UINT,
        ctypes.wintypes.UINT,
    ]
    _tray_user32.RegisterHotKey.restype = ctypes.wintypes.BOOL
    _tray_user32.UnregisterHotKey.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
    _tray_user32.UnregisterHotKey.restype = ctypes.wintypes.BOOL
except Exception:
    pass

CMD_OPEN = 1001
CMD_REFRESH = 1002
CMD_PIN = 1003
CMD_STARTUP = 1004
CMD_QUIT = 1006
CMD_TOGGLE_BAR = 1007
CMD_TOGGLE_BUBBLE = 1008
CMD_SETTINGS = 1040
CMD_CLAUDE = 1041


def enable_dark_menus() -> None:
    """Let native Win32/Tk menus follow Windows dark mode (uxtheme ordinals 135/136)."""
    try:
        ux = ctypes.WinDLL("uxtheme")
        set_mode = ux[135]  # SetPreferredAppMode
        set_mode.argtypes = [ctypes.c_int]
        set_mode.restype = ctypes.c_int
        set_mode(1)  # AllowDark: dark when Windows apps use dark mode
        flush = ux[136]  # FlushMenuThemes
        flush()
    except Exception:
        pass


DEFAULT_COLORS = {
    "claude": "#D97757",
    "antigravity": "#5B9CF6",
    "gemini": "#A78BFA",
    "codex": "#34D399",
}


def generate_tray_icon_file(
    report: AggregatedReport | None = None,
    out_path: Path | None = None,
) -> Path:
    """Render a crisp supersampled multi-size .ico reflecting agent shares & live status."""
    path = out_path or (DATA_DIR / "tray_icon.ico")
    path.parent.mkdir(parents=True, exist_ok=True)

    size = 128
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded dark tile background
    draw.rounded_rectangle(
        [6, 6, size - 6, size - 6],
        radius=24,
        fill="#111827",
        outline="#30363D",
        width=4,
    )

    # Compute segment weights for the 4 agents
    weights: list[tuple[str, float]] = []
    any_active = False
    if report and report.agents:
        any_active = report.any_active
        total = sum(max(0, a.total_tokens) for a in report.agents)
        if total > 0:
            for a in report.agents:
                if a.total_tokens > 0:
                    weights.append((a.accent_color, a.total_tokens / total))
        else:
            for a in report.agents:
                weights.append((a.accent_color, 0.25))
    else:
        for col in DEFAULT_COLORS.values():
            weights.append((col, 0.25))

    ring_box = [24, 24, size - 24, size - 24]
    ring_w = 15

    # Dim track ring
    draw.arc(ring_box, start=0, end=360, fill="#1F2937", width=ring_w)

    # Draw proportional colored arcs with subtle gaps
    if weights:
        gap = 8 if len(weights) > 1 else 0
        available_deg = 360.0 - gap * len(weights)
        angle = -90.0
        for color, frac in weights:
            span = max(10.0, frac * available_deg)
            draw.arc(
                ring_box,
                start=angle,
                end=angle + span,
                fill=color,
                width=ring_w,
            )
            angle += span + gap

    # Inner core dot
    core_col = "#E6EDF3" if (report and report.total_tokens > 0) else "#6E7681"
    draw.ellipse([52, 52, 76, 76], fill=core_col)

    # Live indicator badge in top-right corner
    if any_active:
        draw.ellipse([86, 12, 118, 44], fill="#111827")
        draw.ellipse([91, 17, 113, 39], fill="#22C55E")

    img.save(
        path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48)],
    )
    return path


def build_tooltip(report: AggregatedReport | None) -> str:
    """Build a Windows-compliant <=127 char tooltip summary."""
    if report is None:
        return "AI Usage Monitor\nInitializing..."
    live_tag = " (Live)" if report.any_active else ""
    parts: list[str] = []
    short_names = {
        "claude": "CC",
        "antigravity": "AG",
        "gemini": "GM",
        "codex": "CX",
    }
    for a in report.agents:
        parts.append(f"{short_names.get(a.agent_id, a.badge)}:{format_tokens(a.total_tokens)}")
    line1 = f"AI Usage Monitor{live_tag}"
    line2 = " ".join(parts)
    line3 = f"Total: {format_tokens(report.total_tokens)} ({format_cost(report.total_cost_usd)})"
    tip = f"{line1}\n{line2}\n{line3}"
    return tip[:127]


class SystemTrayController:
    """Manages the Windows taskbar notification-area icon on a dedicated Win32 message loop."""

    def __init__(
        self,
        on_toggle: Callable[[], None],
        on_show: Callable[[], None],
        on_refresh: Callable[[], None],
        on_toggle_pin: Callable[[], None],
        on_toggle_startup: Callable[[], None],
        on_open_data_dir: Callable[[], None],
        on_quit: Callable[[], None],
        get_pin_state: Callable[[], bool],
        get_startup_state: Callable[[], bool],
        on_toggle_bar: Callable[[], None] | None = None,
        on_reset_bar_pos: Callable[[], None] | None = None,
        get_bar_visible: Callable[[], bool] | None = None,
        on_select_theme: Callable[[str, str | None], None] | None = None,
        get_theme_state: Callable[[], tuple[str, str]] | None = None,
        on_select_range: Callable[[str], None] | None = None,
        get_range_state: Callable[[], str] | None = None,
        on_select_display_mode: Callable[[str], None] | None = None,
        get_display_mode_state: Callable[[], str] | None = None,
        on_hotkey_sync: Callable[[], None] | None = None,
        on_open_settings: Callable[[], None] | None = None,
        get_claude_menu: Callable[[], tuple[str, bool]] | None = None,
        on_claude_click: Callable[[], None] | None = None,
        on_toggle_bubble: Callable[[], None] | None = None,
        get_bubble_visible: Callable[[], bool] | None = None,
    ) -> None:
        self._on_toggle = on_toggle
        self._on_show = on_show
        self._on_refresh = on_refresh
        self._on_toggle_pin = on_toggle_pin
        self._on_toggle_startup = on_toggle_startup
        self._on_open_data_dir = on_open_data_dir
        self._on_quit = on_quit
        self._get_pin_state = get_pin_state
        self._get_startup_state = get_startup_state
        self._on_toggle_bar = on_toggle_bar
        self._on_reset_bar_pos = on_reset_bar_pos
        self._get_bar_visible = get_bar_visible
        self._on_select_theme = on_select_theme
        self._get_theme_state = get_theme_state
        self._on_select_range = on_select_range
        self._get_range_state = get_range_state
        self._on_select_display_mode = on_select_display_mode
        self._get_display_mode_state = get_display_mode_state
        self._on_hotkey_sync = on_hotkey_sync
        self._on_open_settings = on_open_settings
        self._get_claude_menu = get_claude_menu
        self._on_claude_click = on_claude_click
        self._on_toggle_bubble = on_toggle_bubble
        self._get_bubble_visible = get_bubble_visible
        self._hotkey_registered = False
        self._toast_queue: list[tuple[str, str]] = []

        self._lock = threading.Lock()
        self._pending_report: AggregatedReport | None = None
        self._hwnd: int = 0
        self._hicon: int = 0
        self._icon_added = False
        self._taskbar_created_msg = win32gui.RegisterWindowMessage("TaskbarCreated")
        self._ready_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._stopped = False

    def start(self, initial_report: AggregatedReport | None = None) -> None:
        self._pending_report = initial_report
        self._thread = threading.Thread(target=self._run_loop, name="Win32TrayThread", daemon=True)
        self._thread.start()
        self._ready_event.wait(timeout=3.0)

    def update_report(self, report: AggregatedReport) -> None:
        with self._lock:
            self._pending_report = report
            hwnd = self._hwnd
        if hwnd:
            try:
                win32api.PostMessage(hwnd, WM_UPDATE_ICON, 0, 0)
            except Exception:
                pass

    def show_toast(self, title: str, message: str) -> bool:
        """Display a native Windows notification balloon/toast from the tray icon."""
        clean_title = str(title or "AI Usage Monitor")[:63]
        clean_msg = str(message or "")[:255]
        with self._lock:
            hwnd = self._hwnd
            self._toast_queue.append((clean_title, clean_msg))
        if hwnd:
            try:
                win32api.PostMessage(hwnd, WM_SHOW_TOAST, 0, 0)
                return True
            except Exception:
                return False
        return False

    def _flush_toasts(self) -> None:
        with self._lock:
            items = list(self._toast_queue)
            self._toast_queue.clear()
            report = self._pending_report
        if not self._hwnd or not items:
            return
        tip = build_tooltip(report)
        for clean_title, clean_msg in items:
            try:
                nid = (
                    self._hwnd,
                    0,
                    win32gui.NIF_INFO | win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
                    WM_TRAYICON,
                    self._hicon or win32gui.LoadIcon(0, win32con.IDI_APPLICATION),
                    tip,
                    clean_msg,
                    10,
                    clean_title,
                    win32gui.NIIF_INFO,
                )
                win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
            except Exception:
                pass

    def stop(self) -> None:
        self._stopped = True
        hwnd = self._hwnd
        if hwnd:
            try:
                win32api.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _run_loop(self) -> None:
        hinst = win32api.GetModuleHandle(None)
        wc = win32gui.WNDCLASS()
        wc.hInstance = hinst
        wc.lpszClassName = TRAY_CLASS_NAME
        wc.lpfnWndProc = self._wnd_proc

        try:
            class_atom = win32gui.RegisterClass(wc)
        except win32gui.error:
            class_atom = TRAY_CLASS_NAME

        self._hwnd = win32gui.CreateWindow(
            class_atom,
            TRAY_WINDOW_TITLE,
            0,
            0,
            0,
            win32con.CW_USEDEFAULT,
            win32con.CW_USEDEFAULT,
            0,
            0,
            hinst,
            None,
        )
        win32gui.UpdateWindow(self._hwnd)
        enable_dark_menus()
        if self._on_hotkey_sync is not None:
            try:
                self._hotkey_registered = bool(
                    ctypes.windll.user32.RegisterHotKey(
                        self._hwnd, HOTKEY_SYNC_ID, MOD_CONTROL | MOD_ALT, ord("U")
                    )
                )
            except Exception:
                self._hotkey_registered = False
        self._apply_icon(add_if_needed=True)
        self._ready_event.set()
        win32gui.PumpMessages()

    def _load_hicon(self, report: AggregatedReport | None) -> int:
        icon_path = generate_tray_icon_file(report)
        try:
            return win32gui.LoadImage(
                0,
                str(icon_path),
                win32con.IMAGE_ICON,
                0,
                0,
                win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
            )
        except Exception:
            return win32gui.LoadIcon(0, win32con.IDI_APPLICATION)

    def _destroy_hicon(self, hicon: int) -> None:
        if hicon:
            try:
                win32gui.DestroyIcon(hicon)
            except Exception:
                pass

    def _apply_icon(self, add_if_needed: bool = False) -> None:
        if not self._hwnd:
            return
        with self._lock:
            report = self._pending_report

        new_hicon = self._load_hicon(report)
        tip = build_tooltip(report)
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        nid = (self._hwnd, 0, flags, WM_TRAYICON, new_hicon, tip)

        old_hicon = self._hicon
        try:
            if not self._icon_added or add_if_needed:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
                    self._icon_added = True
                except win32gui.error:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
                    self._icon_added = True
            else:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
                except win32gui.error:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
                    self._icon_added = True
            self._hicon = new_hicon
            if old_hicon and old_hicon != new_hicon:
                self._destroy_hicon(old_hicon)
        except Exception:
            if new_hicon != old_hicon:
                self._destroy_hicon(new_hicon)

    def _remove_icon(self) -> None:
        if self._hwnd and self._icon_added:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self._hwnd, 0))
            except Exception:
                pass
            self._icon_added = False
        if self._hicon:
            self._destroy_hicon(self._hicon)
            self._hicon = 0

    def _show_context_menu(self) -> None:
        """Short menu: the things you do often. Everything else lives in Settings."""
        menu = win32gui.CreatePopupMenu()
        try:
            def _check(flag: bool) -> int:
                return win32con.MF_STRING | (win32con.MF_CHECKED if flag else win32con.MF_UNCHECKED)

            win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_OPEN, "Open Monitor")
            win32gui.SetMenuDefaultItem(menu, CMD_OPEN, False)
            if self._on_open_settings is not None:
                win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_SETTINGS, "Settings...")
            win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_REFRESH, "Refresh Now")

            if self._get_claude_menu is not None and self._on_claude_click is not None:
                try:
                    c_label, _c_signed_in = self._get_claude_menu()
                except Exception:
                    c_label = "Claude Pro..."
                win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
                win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_CLAUDE, c_label[:60])

            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            if self._get_bar_visible is not None:
                win32gui.AppendMenu(menu, _check(self._get_bar_visible()), CMD_TOGGLE_BAR, "Show Widget")
            if self._get_bubble_visible is not None and self._on_toggle_bubble is not None:
                sw_lbl = "Switch to Taskbar Bar" if self._get_bubble_visible() else "Switch to Side / Bubble"
                win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_TOGGLE_BUBBLE, sw_lbl)
            win32gui.AppendMenu(menu, _check(self._get_pin_state()), CMD_PIN, "Keep Popover on Top")
            win32gui.AppendMenu(menu, _check(self._get_startup_state()), CMD_STARTUP, "Start with Windows")
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_QUIT, "Quit")

            pos = win32gui.GetCursorPos()
            try:
                win32gui.SetForegroundWindow(self._hwnd)
            except Exception:
                pass
            win32gui.TrackPopupMenu(
                menu,
                win32con.TPM_LEFTALIGN | win32con.TPM_RIGHTBUTTON,
                pos[0],
                pos[1],
                0,
                self._hwnd,
                None,
            )
            win32gui.PostMessage(self._hwnd, win32con.WM_NULL, 0, 0)
        finally:
            win32gui.DestroyMenu(menu)

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == self._taskbar_created_msg:
            self._icon_added = False
            self._apply_icon(add_if_needed=True)
            return 0

        if msg == WM_UPDATE_ICON:
            self._apply_icon(add_if_needed=False)
            return 0

        if msg == WM_SHOW_TOAST:
            self._flush_toasts()
            return 0

        if msg == WM_SHOW_FLYOUT:
            self._on_show()
            return 0

        if msg == WM_HOTKEY and wparam == HOTKEY_SYNC_ID:
            if self._on_hotkey_sync is not None:
                try:
                    self._on_hotkey_sync()
                except Exception:
                    pass
            return 0

        if msg == WM_TRAYICON:
            if lparam == win32con.WM_LBUTTONUP:
                self._on_toggle()
            elif lparam == win32con.WM_RBUTTONUP:
                self._show_context_menu()
            elif lparam == win32con.WM_LBUTTONDBLCLK:
                self._on_show()
            return 0

        if msg == win32con.WM_COMMAND:
            cmd_id = win32api.LOWORD(wparam)
            if cmd_id == CMD_OPEN:
                self._on_show()
            elif cmd_id == CMD_REFRESH:
                self._on_refresh()
            elif cmd_id == CMD_PIN:
                self._on_toggle_pin()
            elif cmd_id == CMD_STARTUP:
                self._on_toggle_startup()
            elif cmd_id == CMD_TOGGLE_BAR and self._on_toggle_bar:
                self._on_toggle_bar()
            elif cmd_id == CMD_TOGGLE_BUBBLE and self._on_toggle_bubble:
                self._on_toggle_bubble()
            elif cmd_id == CMD_SETTINGS and self._on_open_settings:
                self._on_open_settings()
            elif cmd_id == CMD_CLAUDE and self._on_claude_click:
                self._on_claude_click()
            elif cmd_id == CMD_QUIT:
                self._on_quit()
            return 0

        if msg == win32con.WM_CLOSE:
            self._remove_icon()
            win32gui.DestroyWindow(hwnd)
            return 0

        if msg == win32con.WM_DESTROY:
            if self._hotkey_registered and hwnd:
                try:
                    ctypes.windll.user32.UnregisterHotKey(hwnd, HOTKEY_SYNC_ID)
                except Exception:
                    pass
                self._hotkey_registered = False
            self._remove_icon()
            win32gui.PostQuitMessage(0)
            return 0

        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


def signal_existing_instance() -> bool:
    """Find an already-running tray window and ask it to show its flyout."""
    for _ in range(3):
        hwnd = win32gui.FindWindow(TRAY_CLASS_NAME, TRAY_WINDOW_TITLE)
        if hwnd:
            try:
                win32api.PostMessage(hwnd, WM_SHOW_FLYOUT, 0, 0)
                return True
            except Exception:
                return False
        time.sleep(0.1)
    return False
