from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import sys
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import colorchooser, filedialog
from typing import Callable

from PIL import ImageTk

from accounts import (
    discover_local_providers,
    remove_account_with_undo,
    restore_account_snapshot,
)
from claude_live import find_alternate_browser
from config import (
    APP_DIR,
    AppConfig,
    DATA_DIR,
    format_token_goal_input,
    parse_claude_pro_sync_inputs,
    parse_quota_sync_inputs,
    parse_token_goal,
)
from icons import (
    render_bar_strip,
    render_circle_button,
    render_color_swatch,
    render_glass_text,
    render_multi_segmented_control,
    render_nav_icon,
    render_opacity_slider,
    render_pill_progress,
    render_provider_icon,
    render_ring_badge,
    render_rounded_button,
    render_rounded_panel_bg,
    render_segmented_control,
    render_segmented_control_animated,
    render_sparkline,
    render_status_badge,
    render_toggle_switch,
    render_toggle_switch_animated,
    render_usage_trend_chart,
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
from motion import (
    FloatingUndoToast,
    GlassBackdropPlate,
    SpringAnimator,
    animate_fade_slide,
    animate_window_alpha,
    apply_win11_backdrop,
    bind_frameless_drag,
    create_frameless_drag_handlers,
    ensure_frameless_focus,
    prefers_reduced_motion,
    win32_freeze_redraw,
)
from pacing import (
    format_pace_badge,
    format_pace_tooltip,
    format_projection_in_unit,
    format_projection_text,
    format_week_vs_usual,
    shorten_model_name,
)
from pricing import format_cost, format_tokens
from providers import PROVIDER_CATALOG, PROVIDER_MAP, is_local_llm
from settings_ui import (
    redact_sensitive_text,
    render_settings_about_page,
    render_settings_alerts_page,
    render_settings_order_page,
    render_settings_pill_page,
    render_settings_providers_page,
)
from theme import (
    GLASS_KEY,
    LIGHT_GLASS_KEY,
    RADIUS_CONTROL,
    RADIUS_PANEL,
    ThemePalette,
    blend_hex,
    glass_key_for,
    is_high_contrast,
    resolve_palette,
)


def format_cache_warmth(last_event_ts: float, now: float | None = None) -> str:
    """Return remaining 5-minute Claude Code prompt-cache warmth, or '' when cold/absent."""
    ts = float(last_event_ts or 0.0)
    if ts <= 0.0:
        return ""
    cur = time.time() if now is None else float(now)
    age = cur - ts
    if age < 0.0 or age >= 300.0:
        return ""
    rem = max(0, int(round(300.0 - age)))
    mins, secs = divmod(rem, 60)
    return f"Cache warm · {mins}m {secs:02d}s"


def format_handoff_brief(advice: dict[str, object], report: AggregatedReport | None = None) -> str:
    """Build a redacted 4-line session handoff summary for Smart Switch."""
    src = str(advice.get("source_label") or "Current account").strip()
    tgt = str(advice.get("target_label") or "Target account").strip()
    rtxt = str(advice.get("runway_text") or "low headroom").strip()
    t_left = advice.get("target_left_pct")
    left_str = f" ({float(t_left):.0f}% left)" if isinstance(t_left, (int, float)) else ""
    hint = ""
    if report and report.agents:
        cc = next((a for a in report.agents if a.agent_id == "claude"), None)
        if cc and cc.recent_sessions:
            s0 = cc.recent_sessions[0]
            hint = str(getattr(s0, "project_name", "") or getattr(s0, "title", "") or "").strip()
    lines = [
        "AI Usage Monitor Handoff Brief",
        f"From: {src} ({rtxt})",
        f"To: {tgt}{left_str}",
        f"Resume: {hint + ' | ' if hint else ''}run with --resume in your terminal",
    ]
    return redact_sensitive_text("\n".join(lines))

DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
GA_ROOT = 2

try:
    _ui_user32 = ctypes.windll.user32
    _ui_dwmapi = ctypes.windll.dwmapi
    _ui_user32.GetAncestor.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.UINT]
    _ui_user32.GetAncestor.restype = ctypes.wintypes.HWND
    _ui_user32.GetWindowLongW.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
    _ui_user32.GetWindowLongW.restype = ctypes.c_long
    _ui_user32.SetWindowLongW.argtypes = [ctypes.wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _ui_user32.SetWindowLongW.restype = ctypes.c_long
    _ui_user32.IsWindowVisible.argtypes = [ctypes.wintypes.HWND]
    _ui_user32.IsWindowVisible.restype = ctypes.wintypes.BOOL
    _ui_user32.SetWindowPos.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.wintypes.UINT,
    ]
    _ui_user32.SetWindowPos.restype = ctypes.wintypes.BOOL
    _ui_dwmapi.DwmSetWindowAttribute.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
    ]
    _ui_dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
except Exception:
    pass

POPOVER_WIDTH = 354
POPOVER_MAX_HEIGHT = 560

_TOP_TABS = [("priority", "Limits"), ("usage", "Usage")]
_RANGE_OPTIONS = [("5h", "5h"), ("7d", "7d"), ("30d", "30d"), ("all", "All")]

THEME_SWATCHES = [
    ("Obsidian", "#1C1C1E"),
    ("Warm Sand", "#D6B77E"),
    ("Midnight", "#0F172A"),
    ("Light Frost", "#F1F5F9"),
    ("Emerald", "#0A2E24"),
    ("Crimson", "#2A1620"),
]

_CAT_LABELS = {
    "local-agent": "Agent",
    "local-llm": "Local LLM",
    "ide-agent": "IDE",
    "cloud-api": "Cloud API",
}


def _format_compact_countdown(sec: int | None) -> str:
    if sec is None:
        return "Ready"
    if sec <= 60:
        return "<1m"
    mins = sec // 60
    hrs = mins // 60
    days = hrs // 24
    if days > 0:
        rem_h = hrs % 24
        return f"{days}d {rem_h}h"
    if hrs > 0:
        rem_m = mins % 60
        return f"{hrs}h {rem_m}m"
    return f"{mins}m"


def _format_rel_time(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "never"
    cur = now or time.time()
    diff = max(0, int(cur - ts))
    if diff < 60:
        return f"{diff}s ago"
    if diff < 3600:
        return f"{diff // 60}m ago"
    if diff < 86400:
        return f"{diff // 3600}h ago"
    return f"{diff // 86400}d ago"


def _format_compact_age(sec: int | None) -> str:
    if sec is None:
        return "stale"
    if sec < 60:
        return "just now"
    if sec < 3600:
        return f"{sec // 60}m ago"
    if sec < 86400:
        return f"{sec // 3600}h ago"
    return f"{sec // 86400}d ago"


class _HoverTooltip:
    """Lightweight themed hover tooltip with delayed show and safe teardown."""

    def __init__(self, widget: tk.Widget, text_getter: Callable[[], str], palette_getter: Callable[[], ThemePalette]) -> None:
        self._widget = widget
        self._text_getter = text_getter
        self._palette_getter = palette_getter
        self._after_id: str | None = None
        self._tip_win: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _schedule(self, _e: tk.Event | None = None) -> None:
        self._cancel()
        try:
            self._after_id = self._widget.after(280, self._show)
        except Exception:
            self._after_id = None

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self._widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        try:
            if not self._widget.winfo_exists():
                return
            txt = (self._text_getter() or "").strip()
            if not txt:
                return
            pal = self._palette_getter()
            self._destroy_win()
            tip = tk.Toplevel(self._widget)
            tip.overrideredirect(True)
            tip.attributes("-topmost", True)
            tip.configure(bg=pal.border_outer)
            inner = tk.Label(
                tip,
                text=txt,
                bg=pal.bg_elevated,
                fg=pal.text_primary,
                font=("Segoe UI", 8),
                padx=8,
                pady=4,
                justify="left",
                wraplength=240,
            )
            inner.pack(padx=1, pady=1)
            x = self._widget.winfo_rootx() + 6
            y = self._widget.winfo_rooty() - 28
            sw = tip.winfo_screenwidth()
            sh = tip.winfo_screenheight()
            tip.update_idletasks()
            tw, th = tip.winfo_reqwidth(), tip.winfo_reqheight()
            x = max(8, min(sw - tw - 8, x))
            if y < 8:
                y = self._widget.winfo_rooty() + self._widget.winfo_height() + 6
            y = max(8, min(sh - th - 8, y))
            tip.geometry(f"+{x}+{y}")
            self._tip_win = tip
        except Exception:
            self._destroy_win()

    def _destroy_win(self) -> None:
        tw = self._tip_win
        self._tip_win = None
        if tw is not None:
            try:
                tw.destroy()
            except Exception:
                pass

    def _hide(self, _e: tk.Event | None = None) -> None:
        self._cancel()
        self._destroy_win()


def format_limit_card_metrics(
    row: AccountQuotaRow,
    w: WindowQuotaState,
    config: AppConfig,
) -> dict[str, str]:
    """Build formatted strings for a Part D Limit card (headline, pace, projection, week vs usual, reset)."""
    decimals = bool(config.pill_decimals or row.decimals)
    if w.state in ("account_unknown", "unsynced", "reset") or w.used_percent is None or w.left_percent is None:
        headline = "\u2013"
    else:
        val = w.used_percent if config.pill_unit == "used" else w.left_percent
        val = max(0.0, min(100.0, float(val)))
        num = f"{val:.1f}" if decimals else f"{val:.0f}"
        suffix = "% used" if config.pill_unit == "used" else "% left"
        headline = f"{num}{suffix}"

    pace_txt = ""
    if w.state not in ("account_unknown", "unsynced", "reset") and w.used_percent is not None:
        pace_txt = format_pace_badge(w.pace_delta_pct, decimals=decimals)

    proj_txt = ""
    proj_unit_txt = ""
    if w.state not in ("account_unknown", "unsynced", "reset") and w.used_percent is not None:
        proj_txt = format_projection_text(w.projected_low_pct, w.projected_high_pct, decimals=decimals)
        proj_unit_txt = format_projection_in_unit(
            w.projected_low_pct, w.projected_high_pct, unit=config.pill_unit, decimals=decimals
        )

    wk_txt = ""
    if row.w7d.week_vs_usual_pct is not None and w.state not in ("account_unknown", "unsynced"):
        wk_txt = format_week_vs_usual(row.w7d.week_vs_usual_pct)

    return {
        "headline": headline,
        "pace": pace_txt,
        "projection": proj_txt,
        "projection_unit": proj_unit_txt,
        "week_vs_usual": wk_txt,
        "reset": w.reset_display or "",
        "dot_color": w.dot_color,
    }


@dataclass
class _PriorityItem:
    snap: AgentSnapshot
    window_label: str  # "Session" | "Weekly" | "Local" | "5h Logs" | "Today" | "7d Logs" | "Local Logs"
    left_percent: float
    reset_sec: int | None
    is_pinned: bool
    is_local_only: bool = False
    is_live_quota: bool = False
    metric_top: str = ""
    metric_sub: str = ""
    is_muted_value: bool = False
    display_name_override: str = ""
    allow_active_section: bool = True
    has_usage_override: bool | None = None
    sync_hint_due: bool = False


class MonitorFlyout:
    """Headroom whole-app themed popover anchored above the Windows 11 taskbar widget."""

    def __init__(
        self,
        root: tk.Tk,
        config: AppConfig,
        get_anchor_rect: Callable[[], tuple[int, int, int, int]],
        on_range_change: Callable[[str], None],
        on_refresh: Callable[[], None],
        on_toggle_pin: Callable[[], None],
        on_save_settings: Callable[[AppConfig, bool], None],
        on_reset_bar_pos: Callable[[], None],
        on_quit: Callable[[], None],
        get_startup_state: Callable[[], bool],
        on_theme_preview: Callable[[str, str, float], None] | None = None,
        on_visibility_changed: Callable[[bool], None] | None = None,
        on_display_mode_change: Callable[[str], None] | None = None,
        on_send_test_notification: Callable[[], object] | None = None,
        get_anchor_mode: Callable[[], str] | None = None,
    ) -> None:
        self.root = root
        self.config = config
        self._get_anchor_rect = get_anchor_rect
        self._get_anchor_mode = get_anchor_mode
        self._on_range_change = on_range_change
        self._on_refresh = on_refresh
        self._on_toggle_pin = on_toggle_pin
        self._on_save_settings = on_save_settings
        self._on_reset_bar_pos = on_reset_bar_pos
        self._on_quit = on_quit
        self._get_startup_state = get_startup_state
        self._on_theme_preview = on_theme_preview
        self._on_visibility_changed = on_visibility_changed
        self._on_display_mode_change = on_display_mode_change
        self._on_send_test_notification = on_send_test_notification

        self._report: AggregatedReport | None = None
        self._expanded_agents: set[str] = set()
        self._show_unused = False
        self._show_usage_providers = False
        self._inline_range_label: tk.Label | None = None
        self._inline_range_photo: ImageTk.PhotoImage | None = None
        self._settings_open = False
        self._settings_tab = "providers"  # "providers" | "pill" | "alerts" | "order" | "about"
        self._settings_expanded_provider: str | None = None
        self._settings_selected_row_key: str = ""
        self._prov_edit_vars: tuple[str, tk.StringVar, tk.StringVar] | None = None
        self._is_loading = False
        self._suspend_autohide = False
        self._focus_out_job: str | None = None
        self._pin_job: str | None = None
        self._countdown_job: str | None = None
        self._destroyed = False
        self._last_shown_at = 0.0
        self._last_sync_at = time.monotonic()
        self._photos: list[ImageTk.PhotoImage] = []
        self._glass_click_targets: list[tuple[tk.Widget, Callable[[], None]]] = []
        self._glass_btn_targets: list[tuple[tk.Widget, Callable[[], None], Callable[[bool], None]]] = []
        self._active_glass_btn_targets: list[tuple[tk.Widget, Callable[[], None], Callable[[bool], None]]] | None = None
        self._seg_focused: str | None = None
        self._range_focused: str | None = None
        self._footer_btn_state: dict[str, dict[str, bool]] = {
            "connect": {"hover": False, "pressed": False, "focused": False},
            "refresh": {"hover": False, "pressed": False, "focused": False},
            "pin": {"hover": False, "pressed": False, "focused": False},
            "settings": {"hover": False, "pressed": False, "focused": False},
        }
        self._footer_btns: dict[str, tk.Label] = {}
        self._footer_btn_cmds: dict[str, Callable[[], None]] = {}
        self._footer_photos: dict[str, ImageTk.PhotoImage] = {}
        self._tooltips: list[_HoverTooltip] = []

        self._prov_canvas: tk.Canvas | None = None
        self._prov_list_frame: tk.Frame | None = None
        self._prov_search_var = tk.StringVar(value="")
        self._sync_dialog: tk.Toplevel | None = None
        self._connect_callbacks: dict[str, Callable[..., object]] = {}
        self._connect_manual_expanded = False
        self._connect_adding_claude = False
        self._connect_refresh_fn: Callable[[], None] | None = None
        self._dismissed_switch_key: str = ""
        self._body_slide_cancel: Callable[[], None] | None = None
        self._win_anim_cancel: Callable[[], None] | None = None
        self._polarity_anim_cancel: Callable[[], None] | None = None
        self._last_geometry_tuple: tuple[int, int, int, int] | None = None
        self._last_wheel_key: tuple[int, int] | None = None
        self._sb_thumb: int | None = None
        self._sb_drag: dict[str, float | bool] = {"active": False, "sy": 0.0, "first": 0.0}
        self._hiding = False
        self._pending_body_animate = False
        # Set by the app: opens the standalone Settings window on a page.
        self._on_open_settings: Callable[[str], None] | None = None
        self._on_opacity_preview: Callable[[float, bool], None] | None = None
        self._get_antigravity_events: Callable[[], list] | None = None
        self._reveal_job: str | None = None
        self._focused_slot_key: str | None = None
        self._pop_drag_active = False
        self._pop_drag_moved = False
        self._pop_drag_last_flush = 0.0
        self._pop_drag_pending_job: str | None = None
        self._pop_drag_pending_xy: tuple[int, int] | None = None
        self._pop_drag_sx = 0
        self._pop_drag_sy = 0
        self._pop_drag_wx = 0
        self._pop_drag_wy = 0
        self._discover_cache: tuple[float, list[dict[str, object]]] | None = None
        self._discover_in_flight = False
        self._connect_apply_focus_fn: Callable[[str | None, str | None, bool], None] | None = None

        self._palette: ThemePalette = resolve_palette(
            config.bar_theme,
            config.bar_color,
            config.bar_opacity,
            glass_backdrop=config.glass_backdrop,
        )

        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg=self._palette.border_outer)
        self.win.attributes("-topmost", True)

        self.outer = tk.Frame(self.win, bg=self._palette.bg_root, bd=0)
        self.outer.pack(fill="both", expand=True, padx=1, pady=1)

        self._build_shell()

        self.win.bind("<FocusOut>", self._handle_focus_out)
        self.win.bind("<Escape>", self._on_escape)

        tab_keys = [k for k, _ in _TOP_TABS]
        rng_keys = [k for k, _ in _RANGE_OPTIONS]
        init_tab_idx = float(tab_keys.index(config.active_tab)) if config.active_tab in tab_keys else 0.0
        init_rng_idx = float(rng_keys.index(config.time_range)) if config.time_range in rng_keys else 0.0
        self._tab_spring = SpringAnimator(
            self.seg_label,
            initial=init_tab_idx,
            stiffness=450.0,
            damping=36.0,
            mass=0.8,
            on_update=self._render_segmented_header_at,
        )
        self._range_spring = SpringAnimator(
            self.range_seg_label,
            initial=init_rng_idx,
            stiffness=450.0,
            damping=36.0,
            mass=0.8,
            on_update=self._render_range_bar_at,
        )
        self._undo_toast = FloatingUndoToast(
            self.outer,
            palette=self._palette,
            bottom_margin=52,
            width=POPOVER_WIDTH - 24,
        )
        self._backdrop_plate = GlassBackdropPlate(self.root)

        def _on_plate_drag_press(xr: int, yr: int) -> None:
            if not self._try_plate_hit(xr, yr):
                self._on_top_drag_press_xy(xr, yr)

        def _on_plate_dbl(xr: int, yr: int) -> None:
            try:
                wy = int(self.win.winfo_rooty())
                if wy <= yr <= wy + 56:
                    self._on_top_drag_reset()
            except Exception:
                pass

        self._backdrop_plate.bind_forwarding(
            on_wheel=self._on_mousewheel,
            on_motion=self._on_plate_motion,
            on_leave=self._on_plate_leave,
            on_wheel_win32=self._on_wheel_win32,
            on_drag_press=_on_plate_drag_press,
            on_drag_motion=self._on_top_drag_motion_xy,
            on_drag_release=self._on_top_drag_release_xy,
            on_double_click=_on_plate_dbl,
        )

        self.win.update_idletasks()
        self._backdrop_plate.attach(self.win)
        self._apply_win32_chrome()
        self.apply_theme(render_body=False)
        self._pin_job = self.root.after(250, self._maintain_pin_loop)
        self._countdown_job = self.root.after(1000, self._tick_countdown)

    def _apply_win32_chrome(self) -> None:
        try:
            user32 = ctypes.windll.user32
            wid = self.win.winfo_id()
            hwnd = user32.GetAncestor(wid, GA_ROOT) or wid
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            new_style = (ex_style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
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
            pref = ctypes.c_int(DWMWCP_ROUND)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd,
                DWMWA_WINDOW_CORNER_PREFERENCE,
                ctypes.byref(pref),
                ctypes.sizeof(pref),
            )
            peek_ex = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd,
                12,  # DWMWA_EXCLUDED_FROM_PEEK
                ctypes.byref(peek_ex),
                ctypes.sizeof(peek_ex),
            )
            pal = self._palette
            real_glass = (pal.bar_theme == "glass" and pal.glass_backdrop != "solid" and not is_high_contrast())
            if real_glass:
                self._backdrop_plate.apply(
                    pal.glass_backdrop,
                    bool(pal.is_light),
                    pal.bar_color,
                    pal.bar_opacity,
                )
                key_col = glass_key_for(bool(pal.is_light))
                apply_win11_backdrop(
                    self.win,
                    backdrop="solid",
                    is_light=bool(pal.is_light),
                    solid_bg=key_col,
                    is_popup=True,
                    tint_hex=pal.bar_color,
                    opacity=pal.bar_opacity,
                    use_colorkey=True,
                )
                try:
                    self.win.configure(bg=key_col)
                    if str(self.win.wm_attributes("-transparentcolor") or "").lower() != key_col.lower():
                        self.win.wm_attributes("-transparentcolor", key_col)
                except Exception:
                    pass
            else:
                self._backdrop_plate.hide()
                apply_win11_backdrop(
                    self.win,
                    backdrop="solid",
                    is_light=bool(pal.is_light),
                    solid_bg=pal.bg_root,
                    is_popup=True,
                    tint_hex=pal.bar_color,
                    opacity=pal.bar_opacity,
                    use_colorkey=True,
                )
            if self.win.winfo_viewable():
                user32.SetWindowPos(
                    hwnd,
                    HWND_TOPMOST,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
        except Exception:
            pass

    def _build_shell(self) -> None:
        pal = self._palette
        self.glass_rim = tk.Frame(self.outer, bg=pal.border_outer, height=1)
        self.glass_rim.pack(fill="x")

        self.top_bar = tk.Frame(self.outer, bg=pal.bg_root, padx=14, pady=10)
        self.top_bar.pack(fill="x")
        self.top_bar.bind("<ButtonPress-1>", self._on_top_drag_press)
        self.top_bar.bind("<B1-Motion>", self._on_top_drag_motion)
        self.top_bar.bind("<ButtonRelease-1>", self._on_top_drag_release)
        self.top_bar.bind("<Double-Button-1>", self._on_top_drag_reset)

        self.seg_label = tk.Label(
            self.top_bar,
            bg=pal.bg_root,
            bd=0,
            padx=0,
            pady=0,
            takefocus=1,
            highlightthickness=0,
            cursor="hand2",
        )
        self.seg_label.pack()
        self.seg_label.bind("<Button-1>", self._on_seg_click)
        self.seg_label.bind("<FocusIn>", lambda _e: self._on_seg_focus(True))
        self.seg_label.bind("<FocusOut>", lambda _e: self._on_seg_focus(False))
        self.seg_label.bind("<Left>", lambda _e: self._cycle_main_tab(-1))
        self.seg_label.bind("<Right>", lambda _e: self._cycle_main_tab(1))
        self.seg_label.bind("<Return>", lambda _e: self._cycle_main_tab(1))
        self.seg_label.bind("<space>", lambda _e: self._cycle_main_tab(1))

        self.control_bar = tk.Frame(self.outer, bg=pal.bg_root, padx=14, pady=0)
        self.control_bar.pack(fill="x")
        self.control_bar.bind("<ButtonPress-1>", self._on_top_drag_press)
        self.control_bar.bind("<B1-Motion>", self._on_top_drag_motion)
        self.control_bar.bind("<ButtonRelease-1>", self._on_top_drag_release)

        self.range_seg_label = tk.Label(
            self.control_bar,
            bg=pal.bg_root,
            bd=0,
            padx=0,
            pady=0,
            takefocus=1,
            highlightthickness=0,
            cursor="hand2",
        )
        self.range_seg_label.pack(pady=(0, 6))
        self.range_seg_label.bind("<Button-1>", self._on_range_click)
        self.range_seg_label.bind("<FocusIn>", lambda _e: self._on_range_focus(True))
        self.range_seg_label.bind("<FocusOut>", lambda _e: self._on_range_focus(False))
        self.range_seg_label.bind("<Left>", lambda _e: self._cycle_range(-1))
        self.range_seg_label.bind("<Right>", lambda _e: self._cycle_range(1))

        self.footer = tk.Frame(self.outer, bg=pal.bg_root, padx=14, pady=9)
        self.footer.pack(side="bottom", fill="x")
        self.footer.bind("<ButtonPress-1>", self._on_top_drag_press)
        self.footer.bind("<B1-Motion>", self._on_top_drag_motion)
        self.footer.bind("<ButtonRelease-1>", self._on_top_drag_release)

        self.scroll_container = tk.Frame(self.outer, bg=pal.bg_root)
        self.scroll_container.pack(fill="both", expand=True)

        self._sb_w = 5
        self.sb_canvas = tk.Canvas(
            self.scroll_container,
            bg=pal.bg_root,
            width=self._sb_w,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self.sb_canvas.pack(side="right", fill="y", padx=(0, 3), pady=4)
        self._sb_cap_t = self.sb_canvas.create_oval(1, 0, self._sb_w - 1, 0, fill=pal.border_control, outline="")
        self._sb_thumb = self.sb_canvas.create_rectangle(1, 0, self._sb_w - 1, 0, fill=pal.border_control, outline="")
        self._sb_cap_b = self.sb_canvas.create_oval(1, 0, self._sb_w - 1, 0, fill=pal.border_control, outline="")

        def _sb_set_thumb_color(col: str) -> None:
            for _iid in (getattr(self, "_sb_cap_t", None), self._sb_thumb, getattr(self, "_sb_cap_b", None)):
                if _iid is not None:
                    self.sb_canvas.itemconfigure(_iid, fill=col)

        def _sb_press(e: tk.Event) -> None:
            _sb_set_thumb_color(self._palette.text_secondary)
            try:
                th = max(1, int(self.sb_canvas.winfo_height() or self.canvas.winfo_height()))
                first, last = self.canvas.yview()
                span = max(0.001, last - first)
                if span >= 0.995:
                    return
                frac = max(0.0, min(1.0, float(e.y) / th))
                if first <= frac <= last:
                    self._sb_drag = {"active": True, "sy": float(e.y), "first": first}
                else:
                    target = max(0.0, min(1.0 - span, frac - span * 0.5))
                    self.canvas.yview_moveto(target)
                    self._update_popover_scrollbar()
                    self._sb_drag = {"active": True, "sy": float(e.y), "first": target}
            except Exception:
                pass

        def _sb_motion(e: tk.Event) -> None:
            if not self._sb_drag.get("active"):
                return
            try:
                th = max(1, int(self.sb_canvas.winfo_height() or self.canvas.winfo_height()))
                first, last = self.canvas.yview()
                span = max(0.001, last - first)
                if span >= 0.995:
                    return
                df = (float(e.y) - float(self._sb_drag["sy"])) / th
                target = max(0.0, min(1.0 - span, float(self._sb_drag["first"]) + df))
                self.canvas.yview_moveto(target)
                self._update_popover_scrollbar()
            except Exception:
                pass

        def _sb_release(_e: tk.Event) -> None:
            self._sb_drag["active"] = False
            _sb_set_thumb_color(self._palette.border_control)

        self.sb_canvas.bind("<Enter>", lambda _e: _sb_set_thumb_color(self._palette.text_secondary))
        self.sb_canvas.bind("<Leave>", lambda _e: None if self._sb_drag.get("active") else _sb_set_thumb_color(self._palette.border_control))
        self.sb_canvas.bind("<ButtonPress-1>", _sb_press)
        self.sb_canvas.bind("<B1-Motion>", _sb_motion)
        self.sb_canvas.bind("<ButtonRelease-1>", _sb_release)

        cv_w = POPOVER_WIDTH - 2 - 8
        self.canvas = tk.Canvas(
            self.scroll_container,
            bg=pal.bg_root,
            bd=0,
            highlightthickness=0,
            width=cv_w,
            yscrollincrement=14,
            yscrollcommand=self._update_popover_scrollbar,
        )
        self.canvas.pack(side="left", fill="both", expand=True)

        self.body_frame = tk.Frame(self.canvas, bg=pal.bg_root, padx=14, pady=4)
        self._body_window_id = self.canvas.create_window(
            (0, 0),
            window=self.body_frame,
            anchor="nw",
            width=cv_w,
        )
        self.body_frame.bind("<Configure>", self._on_body_configure)
        self.canvas.bind("<Configure>", lambda _e: self._update_popover_scrollbar())
        self._wheel_bind_ids: list[tuple[str, str]] = []
        for _ev_name in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.win.bind(_ev_name, self._on_mousewheel)
            try:
                bid = self.root.bind_all(_ev_name, self._on_mousewheel, add="+")
                if bid:
                    self._wheel_bind_ids.append((_ev_name, bid))
            except Exception:
                pass
        self.win.bind(
            "<ButtonPress-1>",
            lambda e: ensure_frameless_focus(self.win) if not isinstance(getattr(e, "widget", None), tk.Entry) else None,
            add="+",
        )

        self.footer_left = tk.Label(
            self.footer,
            text="Next update in 15s",
            bg=pal.bg_root,
            fg=pal.text_muted,
            font=("Segoe UI", 8),
            takefocus=1,
            highlightthickness=1,
            highlightbackground=pal.bg_root,
            highlightcolor=pal.focus_ring,
            padx=4,
            pady=2,
            cursor="hand2",
        )
        self.footer_left.pack(side="left")
        self.footer_left.bind("<ButtonPress-1>", self._on_top_drag_press)
        self.footer_left.bind("<B1-Motion>", self._on_top_drag_motion)
        self.footer_left.bind("<ButtonRelease-1>", lambda e: (self._on_refresh() if not self._pop_drag_moved else None, self._on_top_drag_release(e))[1])
        self.footer_left.bind("<Return>", lambda _e: self._on_refresh())
        self.footer_left.bind("<space>", lambda _e: self._on_refresh())
        self.footer_left.bind("<Enter>", lambda _e: self.footer_left.configure(fg=self._palette.text_primary))
        self.footer_left.bind("<Leave>", lambda _e: self._update_footer_status_style())
        self._tooltips.append(
            _HoverTooltip(self.footer_left, lambda: "Click to refresh usage now", lambda: self._palette)
        )

        # 1-click footer action bar (replaces legacy floating '...' Win32 menu)
        # Packed right-to-left so visual order is: + Connect | Refresh | Pin | Settings
        footer_specs: list[tuple[str, str, Callable[[], None], Callable[[], str]]] = [
            ("settings", "settings", self._toggle_settings, lambda: "Open Settings"),
            ("pin", "pin", self._toggle_pin_click, lambda: "Unpin popover" if self.config.pinned else "Keep popover on top"),
            ("refresh", "refresh", self._on_refresh, lambda: "Refresh now"),
            ("connect", "connect", lambda: self._open_connect_hub(), lambda: "Connect account or tool"),
        ]
        for idx_f, (key, _glyph, cmd, tip_fn) in enumerate(footer_specs):
            btn = tk.Label(
                self.footer,
                bg=pal.bg_root,
                bd=0,
                takefocus=1,
                highlightthickness=0,
                cursor="hand2",
            )
            btn.pack(side="right", padx=(0, 0 if idx_f == 0 else 6))
            self._footer_btns[key] = btn
            self._footer_btn_cmds[key] = cmd

            def _make_bind(k: str = key, c: Callable[[], None] = cmd, b: tk.Label = btn) -> None:
                def _enter(_e: tk.Event) -> None:
                    self._footer_btn_state[k]["hover"] = True
                    self._render_footer_buttons()

                def _leave(_e: tk.Event) -> None:
                    self._footer_btn_state[k]["hover"] = False
                    self._footer_btn_state[k]["pressed"] = False
                    self._render_footer_buttons()

                def _press(_e: tk.Event) -> None:
                    self._footer_btn_state[k]["pressed"] = True
                    self._render_footer_buttons()

                def _release(_e: tk.Event) -> None:
                    was = self._footer_btn_state[k]["pressed"]
                    self._footer_btn_state[k]["pressed"] = False
                    self._render_footer_buttons()
                    if was:
                        c()

                b.bind("<Enter>", _enter)
                b.bind("<Leave>", _leave)
                b.bind("<ButtonPress-1>", _press)
                b.bind("<ButtonRelease-1>", _release)
                b.bind("<FocusIn>", lambda _e: (self._footer_btn_state[k].__setitem__("focused", True), self._render_footer_buttons()))
                b.bind("<FocusOut>", lambda _e: (self._footer_btn_state[k].__setitem__("focused", False), self._render_footer_buttons()))
                b.bind("<Return>", lambda _e: c())
                b.bind("<space>", lambda _e: c())

            _make_bind()
            self._tooltips.append(_HoverTooltip(btn, tip_fn, lambda: self._palette))

        # Backwards-compatible attribute aliases
        self.pin_btn = self._footer_btns["pin"]
        self.connect_btn = self._footer_btns["connect"]
        self.refresh_btn = self._footer_btns["refresh"]
        self.settings_btn = self._footer_btns["settings"]

        self._render_segmented_header()
        self._render_control_bars()
        self._render_footer_buttons()

    def _card_surface_bg(self, pal: ThemePalette) -> str:
        """Return glass color key when real Win11 glass is active, else opaque elevated card fill."""
        real_glass = (pal.bar_theme == "glass" and pal.glass_backdrop != "solid" and not is_high_contrast())
        return glass_key_for(bool(pal.is_light)) if real_glass else pal.bg_elevated

    def _shell_colors(self, pal: ThemePalette) -> tuple[str, str]:
        """Return (outer_shell_bg, text_surface_bg) matching both Dark and Light Glass polarity."""
        real_glass = (pal.bar_theme == "glass" and pal.glass_backdrop != "solid" and not is_high_contrast())
        if real_glass:
            key_col = glass_key_for(bool(pal.is_light))
            return (key_col, key_col)
        return (pal.bg_root, pal.bg_root)

    def _on_plate_motion(self, x_root: int, y_root: int) -> None:
        if self._destroyed:
            return
        hit_body = None
        for w, _cmd, set_hov in list(self._glass_btn_targets):
            try:
                if not (w.winfo_exists() and w.winfo_viewable()):
                    continue
                rx, ry = w.winfo_rootx(), w.winfo_rooty()
                rw, rh = w.winfo_width(), w.winfo_height()
                inside = (rx <= x_root <= rx + rw and ry <= y_root <= ry + rh)
                if inside and hit_body is None:
                    hit_body = w
                    set_hov(True)
                else:
                    set_hov(False)
            except Exception:
                continue
        changed_footer = False
        for key, fbtn in list(self._footer_btns.items()):
            try:
                if not (fbtn.winfo_exists() and fbtn.winfo_viewable()):
                    want = False
                else:
                    rx, ry = fbtn.winfo_rootx(), fbtn.winfo_rooty()
                    rw, rh = fbtn.winfo_width(), fbtn.winfo_height()
                    is_dis = (key == "refresh" and bool(self._is_loading))
                    want = (not is_dis) and (hit_body is None) and (rx <= x_root <= rx + rw and ry <= y_root <= ry + rh)
                if self._footer_btn_state[key]["hover"] != want:
                    self._footer_btn_state[key]["hover"] = want
                    changed_footer = True
            except Exception:
                continue
        if changed_footer:
            self._render_footer_buttons()

    def _on_plate_leave(self) -> None:
        if self._destroyed:
            return
        try:
            px, py = self.win.winfo_pointerxy()
        except Exception:
            px, py = -99999, -99999
        for w, _cmd, set_hov in list(self._glass_btn_targets):
            try:
                if w.winfo_exists() and w.winfo_viewable():
                    rx, ry = w.winfo_rootx(), w.winfo_rooty()
                    rw, rh = w.winfo_width(), w.winfo_height()
                    if rx <= px <= rx + rw and ry <= py <= ry + rh:
                        continue
                set_hov(False)
            except Exception:
                continue
        changed_footer = False
        for key, fbtn in list(self._footer_btns.items()):
            try:
                if fbtn.winfo_exists() and fbtn.winfo_viewable():
                    rx, ry = fbtn.winfo_rootx(), fbtn.winfo_rooty()
                    rw, rh = fbtn.winfo_width(), fbtn.winfo_height()
                    if rx <= px <= rx + rw and ry <= py <= ry + rh:
                        continue
                if self._footer_btn_state[key]["hover"]:
                    self._footer_btn_state[key]["hover"] = False
                    changed_footer = True
            except Exception:
                continue
        if changed_footer:
            self._render_footer_buttons()

    def _try_plate_hit(self, x_root: int, y_root: int) -> bool:
        if self._destroyed:
            return False
        for w, cmd, _set_hov in list(self._glass_btn_targets):
            try:
                if not (w.winfo_exists() and w.winfo_viewable()):
                    continue
                rx, ry = w.winfo_rootx(), w.winfo_rooty()
                rw, rh = w.winfo_width(), w.winfo_height()
                if rx <= x_root <= rx + rw and ry <= y_root <= ry + rh:
                    cmd()
                    return True
            except Exception:
                continue
        for key, fbtn in list(self._footer_btns.items()):
            try:
                if not (fbtn.winfo_exists() and fbtn.winfo_viewable()):
                    continue
                if key == "refresh" and bool(self._is_loading):
                    continue
                rx, ry = fbtn.winfo_rootx(), fbtn.winfo_rooty()
                rw, rh = fbtn.winfo_width(), fbtn.winfo_height()
                if rx <= x_root <= rx + rw and ry <= y_root <= ry + rh:
                    cmd_f = self._footer_btn_cmds.get(key)
                    if cmd_f is not None:
                        cmd_f()
                    return True
            except Exception:
                continue
        irl = getattr(self, "_inline_range_label", None)
        if irl is not None:
            try:
                if irl.winfo_exists() and irl.winfo_viewable():
                    rx, ry = irl.winfo_rootx(), irl.winfo_rooty()
                    rw, rh = irl.winfo_width(), irl.winfo_height()
                    if rw > 0 and rx <= x_root <= rx + rw and ry <= y_root <= ry + rh:
                        idx_r = max(0, min(len(_RANGE_OPTIONS) - 1, int((x_root - rx) * len(_RANGE_OPTIONS) // rw)))
                        self._select_range(_RANGE_OPTIONS[idx_r][0])
                        return True
            except Exception:
                pass
        for w, cmd in list(self._glass_click_targets):
            try:
                if not (w.winfo_exists() and w.winfo_viewable()):
                    continue
                rx, ry = w.winfo_rootx(), w.winfo_rooty()
                rw, rh = w.winfo_width(), w.winfo_height()
                if rx <= x_root <= rx + rw and ry <= y_root <= ry + rh:
                    cmd()
                    return True
            except Exception:
                continue
        try:
            self.win.focus_set()
        except Exception:
            pass
        return False

    def _on_plate_click(self, x_root: int, y_root: int) -> None:
        self._try_plate_hit(x_root, y_root)

    def _sync_backdrop_plate(self, visible: bool | None = None, fade_in: bool = False) -> None:
        plate = getattr(self, "_backdrop_plate", None)
        if plate is None or self._destroyed:
            return
        pal = self._palette
        real_glass = (pal.bar_theme == "glass" and pal.glass_backdrop != "solid" and not is_high_contrast())
        vis = self.is_visible() if visible is None else bool(visible)
        if not real_glass or not vis:
            plate.hide()
            return
        geom = self._last_geometry_tuple
        if geom is not None:
            pw, ph, gx, gy = geom
        else:
            try:
                pw = int(self.win.winfo_width())
                ph = int(self.win.winfo_height())
                gx = int(self.win.winfo_x())
                gy = int(self.win.winfo_y())
            except Exception:
                return
        plate.sync(self.win, gx, gy, pw, ph, visible=True, topmost=True, fade_in=fade_in)

    def update_opacity_live(self, opacity: float) -> None:
        """Update popover backdrop opacity live without rebuilding body widgets or flashing."""
        op = max(0.20, min(1.0, float(opacity)))
        self._palette = resolve_palette(
            self.config.bar_theme,
            self.config.bar_color,
            op,
            glass_backdrop=self.config.glass_backdrop,
        )
        pal = self._palette
        plate = getattr(self, "_backdrop_plate", None)
        if plate is not None and pal.bar_theme == "glass" and pal.glass_backdrop != "solid":
            plate.update_opacity(pal.glass_backdrop, bool(pal.is_light), pal.bar_color, op)

    def apply_theme(self, render_body: bool = True) -> None:
        """Apply theme mode, glass backdrop, color, and opacity across the popover."""
        self._palette = resolve_palette(
            self.config.bar_theme,
            self.config.bar_color,
            self.config.bar_opacity,
            glass_backdrop=self.config.glass_backdrop,
        )
        pal = self._palette
        real_glass = (pal.bar_theme == "glass" and pal.glass_backdrop != "solid")
        shell_bg, text_bg = self._shell_colors(pal)

        # Real Win11 glass and solid modes use full alpha so DWM handles translucency and solid has zero bleed
        win_alpha = 1.0 if (real_glass or pal.bar_theme != "transparent") else max(0.98, float(pal.popover_alpha))
        if real_glass:
            key_col = glass_key_for(bool(pal.is_light))
            rim_col = key_col
            outer_border = key_col
        elif pal.bar_theme == "transparent":
            rim_col = blend_hex(pal.bg_root, "#FFFFFF", 0.16)
            outer_border = pal.border_outer
        elif pal.bar_theme == "glass":
            rim_col = blend_hex(pal.bg_root, "#FFFFFF", 0.45 if not pal.is_light else 0.90)
            outer_border = blend_hex(pal.border_outer, "#FFFFFF", 0.25 if not pal.is_light else 0.0)
        else:
            rim_col = pal.bg_root
            outer_border = pal.border_outer

        try:
            old_key = str(self.win.wm_attributes("-transparentcolor") or "").lower()
        except Exception:
            old_key = ""
        want_key = glass_key_for(bool(pal.is_light)).lower() if real_glass else ""
        key_changed = (old_key != want_key)
        if self._polarity_anim_cancel is not None:
            try:
                self._polarity_anim_cancel()
            except Exception:
                pass
            self._polarity_anim_cancel = None

        self.outer.configure(bg=shell_bg)
        self.glass_rim.configure(bg=rim_col)
        self.top_bar.configure(bg=shell_bg)
        self.seg_label.configure(bg=shell_bg)
        self.control_bar.configure(bg=shell_bg)
        self.range_seg_label.configure(bg=shell_bg)
        self.scroll_container.configure(bg=shell_bg)
        if hasattr(self, "sb_canvas") and self.sb_canvas is not None:
            self.sb_canvas.configure(bg=shell_bg)
            for _iid in (getattr(self, "_sb_cap_t", None), self._sb_thumb, getattr(self, "_sb_cap_b", None)):
                if _iid is not None:
                    self.sb_canvas.itemconfigure(_iid, fill=pal.border_control)
        self.canvas.configure(bg=shell_bg)
        self.body_frame.configure(bg=shell_bg)
        self.footer.configure(bg=text_bg)
        self.footer_left.configure(
            bg=text_bg,
            highlightbackground=text_bg,
            highlightcolor=pal.focus_ring,
        )
        self._update_footer_status_style()
        for fbtn in self._footer_btns.values():
            fbtn.configure(bg=text_bg)
        if hasattr(self, "_undo_toast") and self._undo_toast is not None:
            self._undo_toast.update_palette(pal)

        self._render_segmented_header()
        self._render_control_bars()
        self._render_footer_buttons()
        if render_body:
            self._render_body()

        if key_changed and self.win.winfo_viewable():
            try:
                self.win.attributes("-alpha", 0.0)
            except Exception:
                pass
            self.win.configure(bg=outer_border)
            self._apply_win32_chrome()
            self._sync_backdrop_plate()
            try:
                self.win.update_idletasks()
            except Exception:
                pass
            if prefers_reduced_motion():
                try:
                    self.win.attributes("-alpha", win_alpha)
                except Exception:
                    pass
            else:
                self._polarity_anim_cancel = animate_window_alpha(self.win, 0.0, win_alpha, duration_ms=80)
        else:
            try:
                self.win.attributes("-alpha", win_alpha)
            except Exception:
                pass
            self.win.configure(bg=outer_border)
            self._apply_win32_chrome()
            self._sync_backdrop_plate()

    def _update_footer_status_style(self) -> None:
        pal = self._palette
        if self._is_loading:
            self.footer_left.configure(text="Scanning agent logs...", fg=pal.text_secondary)
        else:
            self.footer_left.configure(fg=pal.text_muted)

    def set_loading(self, loading: bool) -> None:
        self._is_loading = loading
        self._update_footer_status_style()
        if not loading:
            self._last_sync_at = time.monotonic()

    def _make_rounded_panel(
        self,
        parent: tk.Widget,
        fill: str,
        border: str | None = None,
        radius: int = RADIUS_PANEL,
        pad_x: int = 10,
        pad_y: int = 10,
        outer_pad_y: tuple[int, int] = (0, 0),
    ) -> tuple[tk.Frame, tk.Frame]:
        parent_bg = str(parent.cget("bg"))
        eff_pad_x = max(pad_x, 8) if radius >= 8 else pad_x
        wrapper = tk.Frame(parent, bg=parent_bg, bd=0)
        wrapper.pack(fill="x", pady=outer_pad_y)

        bg_lbl = tk.Label(wrapper, bg=parent_bg, bd=0, highlightthickness=0)
        bg_lbl.place(x=0, y=0, relwidth=1, relheight=1)

        inner = tk.Frame(wrapper, bg=fill, bd=0)
        inner.pack(fill="both", expand=True, padx=eff_pad_x, pady=pad_y)
        bg_lbl.lower()

        panel_state: dict[str, str | None] = {"fill": fill, "border": border, "surface_bg": parent_bg}
        last_size = [0, 0]

        def _render_panel_img(w: int, h: int) -> None:
            if w < 6 or h < 6:
                return
            pal_cur = getattr(self, "_palette", None)
            if pal_cur is None and hasattr(self, "_fly"):
                pal_cur = getattr(self._fly, "_palette", None)
            im = render_rounded_panel_bg(
                w,
                h,
                fill=str(panel_state["fill"] or "#181B21"),
                border=panel_state["border"],
                radius=radius,
                surface_bg=panel_state["surface_bg"],
                palette=pal_cur,
            )
            ph = ImageTk.PhotoImage(im, master=bg_lbl)
            bg_lbl._photo = ph  # type: ignore[attr-defined]
            self._photos.append(ph)
            bg_lbl.configure(image=ph)

        def _on_resize(event: tk.Event) -> None:
            w, h = int(event.width), int(event.height)
            if w < 6 or h < 6 or (w == last_size[0] and h == last_size[1]):
                return
            last_size[0], last_size[1] = w, h
            _render_panel_img(w, h)

        def _restyle_panel(new_fill: str, new_border: str | None, new_surface_bg: str) -> None:
            panel_state["fill"] = new_fill
            panel_state["border"] = new_border
            panel_state["surface_bg"] = new_surface_bg
            wrapper.configure(bg=new_surface_bg)
            bg_lbl.configure(bg=new_surface_bg)
            inner.configure(bg=new_fill)
            last_size[0], last_size[1] = 0, 0
            try:
                w = int(wrapper.winfo_width() or 0)
                h = int(wrapper.winfo_height() or 0)
                if w >= 6 and h >= 6:
                    last_size[0], last_size[1] = w, h
                    _render_panel_img(w, h)
            except Exception:
                pass

        wrapper._restyle_panel = _restyle_panel  # type: ignore[attr-defined]
        wrapper.bind("<Configure>", _on_resize)
        return wrapper, inner

    def _make_action_button(
        self,
        parent: tk.Widget,
        text: str,
        width: int,
        height: int,
        command: Callable[[], None],
        fill: str,
        fg: str,
        border: str | None = None,
        bold: bool = False,
        hover_fill: str | None = None,
        pressed_fill: str | None = None,
        disabled: bool = False,
        glyph: str | None = None,
        surface_bg: str | None = None,
    ) -> tk.Label:
        pal = self._palette
        is_accent = fill.upper() == pal.accent.upper()
        h_fill = hover_fill if (hover_fill and hover_fill.upper() != fill.upper()) else (pal.accent_hover if is_accent else pal.bg_hover)
        p_fill = pressed_fill if (pressed_fill and pressed_fill.upper() != fill.upper()) else (pal.accent_pressed if is_accent else pal.bg_pressed)
        parent_bg = str(surface_bg if surface_bg is not None else parent.cget("bg"))

        lbl = tk.Label(
            parent,
            bg=parent_bg,
            bd=0,
            takefocus=0 if disabled else 1,
            highlightthickness=0,
            cursor="arrow" if disabled else "hand2",
        )
        lbl._action_text = text  # type: ignore[attr-defined]
        state = {"hover": False, "pressed": False, "focused": False, "disabled": bool(disabled)}

        def _redraw() -> None:
            if state["disabled"]:
                btn_state = "disabled"
                cur_fill = pal.bg_disabled
            elif state["pressed"]:
                btn_state = "pressed"
                cur_fill = p_fill
            elif state["hover"]:
                btn_state = "hover"
                cur_fill = h_fill
            elif state["focused"]:
                btn_state = "focused"
                cur_fill = fill
            else:
                btn_state = "default"
                cur_fill = fill
            im = render_rounded_button(
                text=text,
                width=width,
                height=height,
                fill=cur_fill,
                fg=pal.fg_disabled if state["disabled"] else fg,
                border=border,
                radius=RADIUS_CONTROL,
                focused=(state["focused"] and not state["disabled"]),
                focus_color=pal.focus_ring,
                bold=bold,
                state=btn_state,
                palette=pal,
                glyph=glyph,
                surface_bg=parent_bg,
            )
            ph = ImageTk.PhotoImage(im, master=lbl)
            lbl._photo = ph  # type: ignore[attr-defined]
            lbl.configure(image=ph)

        def _enter(_e: tk.Event) -> None:
            if state["disabled"]:
                return
            state["hover"] = True
            _redraw()

        def _leave(_e: tk.Event) -> None:
            if state["disabled"]:
                return
            state["hover"] = False
            state["pressed"] = False
            _redraw()

        def _press(_e: tk.Event) -> None:
            if state["disabled"]:
                return
            state["pressed"] = True
            _redraw()

        def _release(_e: tk.Event) -> None:
            if state["disabled"]:
                return
            was_pressed = state["pressed"]
            state["pressed"] = False
            _redraw()
            if was_pressed:
                command()

        def _focus_in(_e: tk.Event) -> None:
            if state["disabled"]:
                return
            state["focused"] = True
            _redraw()

        def _focus_out(_e: tk.Event) -> None:
            state["focused"] = False
            _redraw()

        def _activate(_e: tk.Event) -> None:
            if not state["disabled"]:
                command()

        lbl.bind("<Enter>", _enter)
        lbl.bind("<Leave>", _leave)
        lbl.bind("<ButtonPress-1>", _press)
        lbl.bind("<ButtonRelease-1>", _release)
        lbl.bind("<FocusIn>", _focus_in)
        lbl.bind("<FocusOut>", _focus_out)
        lbl.bind("<Return>", _activate)
        lbl.bind("<space>", _activate)
        def _set_hover_ext(val: bool) -> None:
            want = bool(val)
            if state["disabled"] or state["hover"] == want:
                return
            state["hover"] = want
            _redraw()

        if parent_bg.upper() in (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper()) and not disabled:
            bucket = getattr(self, "_active_glass_btn_targets", None)
            if bucket is None:
                bucket = getattr(self, "_glass_btn_targets", None)
            if bucket is not None:
                bucket.append((lbl, command, _set_hover_ext))
        _redraw()
        return lbl

    def _make_toggle_switch_widget(
        self,
        parent: tk.Widget,
        is_on_getter: Callable[[], bool],
        on_toggle: Callable[[], None],
    ) -> tk.Label:
        pal = self._palette
        parent_bg = str(parent.cget("bg"))
        lbl = tk.Label(
            parent,
            bg=parent_bg,
            bd=0,
            takefocus=1,
            highlightthickness=0,
            cursor="hand2",
        )
        st = {"focused": False}

        def _draw_at(val: float) -> None:
            if not lbl.winfo_exists():
                return
            im = render_toggle_switch_animated(
                val,
                width=36,
                height=20,
                palette=pal,
                focused=st["focused"],
                surface_bg=str(parent.cget("bg")),
            )
            ph = ImageTk.PhotoImage(im, master=lbl)
            lbl._photo = ph  # type: ignore[attr-defined]
            lbl.configure(image=ph)

        init_val = 1.0 if bool(is_on_getter()) else 0.0
        spring = SpringAnimator(
            lbl,
            initial=init_val,
            stiffness=480.0,
            damping=36.0,
            mass=0.75,
            on_update=_draw_at,
        )
        lbl.bind("<Destroy>", lambda _e: spring.destroy())

        def _activate(_e: tk.Event) -> None:
            on_toggle()
            if lbl.winfo_exists():
                spring.animate_to(1.0 if bool(is_on_getter()) else 0.0)

        lbl.bind("<Button-1>", _activate)
        lbl.bind("<Return>", _activate)
        lbl.bind("<space>", _activate)
        lbl.bind("<FocusIn>", lambda _e: (st.__setitem__("focused", True), _draw_at(spring.value)))
        lbl.bind("<FocusOut>", lambda _e: (st.__setitem__("focused", False), _draw_at(spring.value)))
        _draw_at(init_val)
        return lbl

    def _on_seg_focus(self, focused: bool) -> None:
        if focused and not self._settings_open:
            self._seg_focused = self.config.active_tab
        else:
            self._seg_focused = None
        self._render_segmented_header()

    def _set_footer_focus(self, which: str, focused: bool) -> None:
        if which in self._footer_btn_state:
            self._footer_btn_state[which]["focused"] = focused
        self._render_footer_buttons()

    def _on_range_focus(self, focused: bool) -> None:
        self._range_focused = self.config.time_range if focused else None
        self._render_control_bars()

    def _render_inline_range_bar_at(self, pos: float) -> None:
        irl = getattr(self, "_inline_range_label", None)
        if self._destroyed or irl is None:
            return
        try:
            if not irl.winfo_exists():
                self._inline_range_label = None
                return
            cbg = str(irl.cget("bg"))
            im = render_segmented_control_animated(
                _RANGE_OPTIONS,
                pill_pos_float=pos,
                width=148,
                height=24,
                palette=self._palette,
                focused_key=self._range_focused,
                outer_fill=cbg,
                surface_bg=cbg,
            )
            ph = ImageTk.PhotoImage(im)
            self._inline_range_photo = ph
            irl.configure(image=ph)
        except Exception:
            pass

    def _render_range_bar_at(self, pos: float) -> None:
        if self._destroyed or not self.range_seg_label.winfo_exists():
            return
        range_img = render_segmented_control_animated(
            _RANGE_OPTIONS,
            pill_pos_float=pos,
            width=324,
            height=24,
            palette=self._palette,
            focused_key=self._range_focused,
            outer_fill=self._card_surface_bg(self._palette),
            surface_bg=str(self.range_seg_label.cget("bg")),
        )
        self._range_photo = ImageTk.PhotoImage(range_img)
        self.range_seg_label.configure(image=self._range_photo)
        self._render_inline_range_bar_at(pos)

    def _render_control_bars(self) -> None:
        keys = [k for k, _ in _RANGE_OPTIONS]
        idx = float(keys.index(self.config.time_range)) if self.config.time_range in keys else 0.0
        if hasattr(self, "_range_spring") and self._range_spring is not None:
            if self.is_visible() and abs(self._range_spring.value - idx) > 0.02:
                self._range_spring.animate_to(idx)
                return
            self._range_spring.set_value(idx)
        self._render_range_bar_at(idx)

    def _sync_control_bar_visibility(self) -> None:
        # 2-tab wireframe keeps the inline range switcher inside Usage Card 1; control_bar stays hidden on all tabs
        if bool(self.control_bar.winfo_manager()):
            self.control_bar.pack_forget()

    def _select_range(self, rng: str) -> None:
        if rng not in {"5h", "7d", "30d", "all"}:
            return
        if self._range_focused is not None:
            self._range_focused = rng
        self._pending_body_animate = True
        keys = [k for k, _ in _RANGE_OPTIONS]
        idx = float(keys.index(rng))
        if hasattr(self, "_range_spring") and self._range_spring is not None:
            self._range_spring.animate_to(idx)
        self._on_range_change(rng)
        self._render_control_bars()

    def _on_range_click(self, event: tk.Event) -> None:
        idx = max(0, min(len(_RANGE_OPTIONS) - 1, int(event.x * len(_RANGE_OPTIONS) // 324)))
        self._select_range(_RANGE_OPTIONS[idx][0])

    def _cycle_range(self, delta: int) -> None:
        keys = [k for k, _ in _RANGE_OPTIONS]
        idx = keys.index(self.config.time_range) if self.config.time_range in keys else 0
        self._select_range(keys[(idx + delta) % len(keys)])

    def _render_segmented_header_at(self, pos: float) -> None:
        if self._destroyed or not self.seg_label.winfo_exists():
            return
        seg_bg = str(self.seg_label.cget("bg"))
        track_fill = self._card_surface_bg(self._palette)
        if self._settings_open:
            seg_img = render_segmented_control(
                "",
                width=324,
                height=32,
                palette=self._palette,
                focused_side=None,
                surface_bg=seg_bg,
            )
        else:
            seg_img = render_segmented_control_animated(
                _TOP_TABS,
                pill_pos_float=pos,
                width=324,
                height=32,
                palette=self._palette,
                focused_key=self._seg_focused,
                outer_fill=track_fill,
                surface_bg=seg_bg,
            )
        self._seg_photo = ImageTk.PhotoImage(seg_img)
        self.seg_label.configure(image=self._seg_photo)

    def _render_segmented_header(self) -> None:
        keys = [k for k, _ in _TOP_TABS]
        norm = "usage" if str(self.config.active_tab or "").lower() in ("usage", "all", "30d", "lifetime") else "priority"
        idx = float(keys.index(norm)) if norm in keys else 0.0
        if not self._settings_open and hasattr(self, "_tab_spring") and self._tab_spring is not None:
            if self.is_visible() and abs(self._tab_spring.value - idx) > 0.02:
                self._tab_spring.animate_to(idx)
                return
            self._tab_spring.set_value(idx)
        self._render_segmented_header_at(idx)

    def _render_footer_buttons(self) -> None:
        connect_open = bool(self._sync_dialog is not None and self._sync_dialog.winfo_exists()) if self._sync_dialog else False
        specs = [
            ("connect", "connect", connect_open, False),
            ("refresh", "refresh", False, bool(self._is_loading)),
            ("pin", "pin", bool(self.config.pinned), False),
            ("settings", "settings", bool(self._settings_open), False),
        ]
        for key, glyph, is_active, is_disabled in specs:
            btn = self._footer_btns.get(key)
            if btn is None:
                continue
            st = self._footer_btn_state[key]
            btn.configure(cursor="arrow" if is_disabled else "hand2")
            im = render_circle_button(
                glyph,
                size=28,
                active=is_active,
                hovered=st["hover"],
                pressed=st["pressed"],
                focused=st["focused"],
                disabled=is_disabled,
                palette=self._palette,
                surface_bg=str(btn.cget("bg")),
            )
            ph = ImageTk.PhotoImage(im)
            self._footer_photos[key] = ph
            btn.configure(image=ph)

    def _switch_main_tab(self, new_tab: str) -> None:
        alias = {
            "all": "usage",
            "30d": "usage",
            "lifetime": "usage",
            "usage": "usage",
            "overview": "priority",
            "limit": "priority",
            "priority": "priority",
        }
        norm = alias.get(str(new_tab or "").lower(), "")
        if norm not in {"priority", "usage"}:
            return
        if self._settings_open:
            self._commit_text_fields_if_open()
            self._settings_open = False
        self.config.active_tab = norm
        self.config.display_mode = "usage" if norm == "usage" else "limit"
        if self._seg_focused is not None:
            self._seg_focused = norm
        self._pending_body_animate = True
        keys = [k for k, _ in _TOP_TABS]
        if hasattr(self, "_tab_spring") and self._tab_spring is not None:
            self._tab_spring.animate_to(float(keys.index(norm)))
        self._render_footer_buttons()
        if self._on_display_mode_change:
            self._on_display_mode_change(self.config.display_mode)
        else:
            self.config.save()
            self._render_segmented_header()
            self._render_control_bars()
            self._render_body()

    def _cycle_main_tab(self, delta: int) -> None:
        keys = [k for k, _ in _TOP_TABS]
        norm = "usage" if str(self.config.active_tab or "").lower() in ("usage", "all", "30d", "lifetime") else "priority"
        idx = keys.index(norm) if norm in keys else 0
        self._switch_main_tab(keys[(idx + delta) % len(keys)])

    def _on_seg_click(self, event: tk.Event) -> None:
        idx = max(0, min(len(_TOP_TABS) - 1, int(event.x * len(_TOP_TABS) // 324)))
        self._switch_main_tab(_TOP_TABS[idx][0])

    def _sync_pin_button(self) -> None:
        self._render_footer_buttons()

    def _toggle_pin_click(self) -> None:
        self._on_toggle_pin()
        self._render_footer_buttons()

    def _commit_text_fields_if_open(self) -> None:
        if not self._settings_open:
            return
        changed = False
        if hasattr(self, "_set_ow_url_var"):
            new_u = self._set_ow_url_var.get().strip().rstrip("/")
            new_k = self._set_ow_key_var.get().strip()
            if new_u != self.config.openwebui_url or new_k != self.config.openwebui_api_key:
                self.config.openwebui_url = new_u
                self.config.openwebui_api_key = new_k
                changed = True
        if hasattr(self, "_budget_vars"):
            for pid, var in self._budget_vars.items():
                meta = PROVIDER_MAP.get(pid)
                if meta:
                    parsed = parse_token_goal(var.get(), default=meta.default_5h_budget)
                    if self.config.agent_5h_budgets.get(pid) != parsed:
                        self.config.agent_5h_budgets[pid] = parsed
                        changed = True
        if self._prov_edit_vars is not None:
            rk, vn, vs = self._prov_edit_vars
            try:
                new_dn = vn.get().strip()
                new_sl = vs.get().strip()[:6]
                pref = self.config.provider_prefs.get(rk)
                if not isinstance(pref, dict):
                    pref = {}
                if new_dn and pref.get("display_name") != new_dn:
                    pref["display_name"] = new_dn
                    self.config.provider_prefs[rk] = pref
                    changed = True
                if new_sl and pref.get("short_label") != new_sl:
                    pref["short_label"] = new_sl
                    self.config.provider_prefs[rk] = pref
                    changed = True
            except Exception:
                pass
        if changed:
            self.config.save()

    def _close_settings_and_commit(self) -> None:
        self._commit_text_fields_if_open()
        self._settings_open = False
        self._render_segmented_header()
        self._render_footer_buttons()
        self._render_body()

    def _toggle_settings(self) -> None:
        if self._on_open_settings is not None:
            if self._settings_open:
                self._close_settings_and_commit()
            self._on_open_settings("")  # "" = reopen on the last page used
            return
        if self._settings_open:
            self._close_settings_and_commit()
            return
        self._settings_open = True
        self._init_settings_vars()
        self._render_segmented_header()
        self._render_footer_buttons()
        self._render_body()

    def show_undo_toast(self, message: str, on_undo: Callable[[], None], duration_ms: int = 5000) -> None:
        if hasattr(self, "_undo_toast") and self._undo_toast is not None and not self._destroyed:
            self._undo_toast.show(message, on_undo=on_undo, duration_ms=duration_ms)

    def notify_connect_changed(self) -> None:
        if self._destroyed:
            return
        fn = self._connect_refresh_fn
        if fn is not None and self._sync_dialog is not None:
            try:
                if self._sync_dialog.winfo_exists():
                    fn()
            except Exception:
                pass

    def _reset_bar_pos_with_undo(self) -> None:
        get_pos = self._connect_callbacks.get("get_bar_pos")
        restore_pos = self._connect_callbacks.get("restore_bar_pos")
        prev_snap = get_pos() if callable(get_pos) else {
            "taskbar_x_offset": int(getattr(self.config, "taskbar_x_offset", 0)),
            "popup_drag_pos": list(self.config.popup_drag_pos) if isinstance(getattr(self.config, "popup_drag_pos", None), (list, tuple)) else None,
        }
        self._on_reset_bar_pos()

        def _undo() -> None:
            if callable(restore_pos):
                restore_pos(prev_snap)
            elif isinstance(prev_snap, dict):
                for k, v in prev_snap.items():
                    if hasattr(self.config, k):
                        setattr(self.config, k, v)
                try:
                    self.config.save()
                except Exception:
                    pass
                self._reposition()

        self.show_undo_toast("Reset taskbar bar position", on_undo=_undo)

    def _toggle_row_visibility_with_undo(self, row_key: str, field: str, new_val: bool, label: str = "") -> None:
        pref = self.config.provider_prefs.get(row_key)
        if not isinstance(pref, dict):
            pref = {}
            self.config.provider_prefs[row_key] = pref
        had_key = field in pref
        old_val = pref.get(field)
        pref[field] = bool(new_val)
        try:
            self.config.save()
        except Exception:
            pass
        self._on_save_settings(self.config, self._get_startup_state())
        self._render_body()

        if not new_val:
            def _undo() -> None:
                p = self.config.provider_prefs.get(row_key)
                if not isinstance(p, dict):
                    p = {}
                    self.config.provider_prefs[row_key] = p
                if had_key:
                    p[field] = old_val
                else:
                    p[field] = True
                try:
                    self.config.save()
                except Exception:
                    pass
                self._on_save_settings(self.config, self._get_startup_state())
                self._render_body()

            disp = (label or row_key)[:18]
            self.show_undo_toast(f"Hidden {disp}", on_undo=_undo)

    def _remove_account_with_undo(
        self,
        section_attr: str,
        account_key: str,
        display_name: str = "",
        toast_cb: Callable[[str, Callable[[], None]], None] | None = None,
    ) -> bool:
        amap = getattr(self.config, section_attr, None)
        if not isinstance(amap, dict):
            return False
        snap = remove_account_with_undo(amap, account_key)
        if snap is None:
            return False
        try:
            self.config.save_config_section(section_attr, dict(amap))
        except Exception:
            pass
        self._on_refresh()

        def _undo() -> None:
            cur_map = getattr(self.config, section_attr, None)
            if isinstance(cur_map, dict) and restore_account_snapshot(cur_map, snap):
                try:
                    self.config.save_config_section(section_attr, dict(cur_map))
                except Exception:
                    pass
                self._on_refresh()

        msg = f"Removed {display_name or account_key}"
        if callable(toast_cb):
            toast_cb(msg, _undo)
        else:
            self.show_undo_toast(msg, on_undo=_undo)
        return True

    def _remove_quota_account_with_undo(
        self,
        provider: str,
        account_id: str,
        display_name: str = "",
        toast_cb: Callable[[str, Callable[[], None]], None] | None = None,
    ) -> bool:
        rem_cb = self._connect_callbacks.get("remove_account")
        res_cb = self._connect_callbacks.get("restore_account")
        label = display_name or account_id
        if callable(rem_cb):
            snap = rem_cb(provider, account_id)
            if snap is None:
                return False

            def _undo() -> None:
                if callable(res_cb):
                    res_cb(snap)

            msg = f"Removed {label}"
            if callable(toast_cb):
                toast_cb(msg, _undo)
            else:
                self.show_undo_toast(msg, on_undo=_undo)
            return True

        # Standalone fallback when MonitorFlyout runs without main.py callbacks
        section_attr = "claude_pro_accounts" if provider == "claude_pro" else "antigravity_accounts"
        if provider == "antigravity":
            row_key = f"antigravity::{str(account_id or '').strip().lower()}"
            if row_key not in self.config.dismissed_accounts:
                self.config.dismissed_accounts = sorted({*self.config.dismissed_accounts, row_key})
                try:
                    self.config.save_config_section("dismissed_accounts", list(self.config.dismissed_accounts))
                except Exception:
                    pass
        return self._remove_account_with_undo(section_attr, account_id, display_name=label, toast_cb=toast_cb)

    def _open_claude_pro_sync_dialog(self) -> None:
        self._open_connect_hub(focus_provider="claude_pro")

    def _open_quota_sync_dialog(
        self,
        provider: str = "claude_pro",
        account_id: str | None = None,
    ) -> None:
        self._open_connect_hub(focus_provider=provider, account_id=account_id)

    def _open_connect_hub(
        self,
        focus_provider: str | None = None,
        account_id: str | None = None,
        expand_manual: bool = False,
    ) -> None:
        """Open the 1-Click Multi-Account Connect Hub modal.

        Prioritizes 1-click Claude Browser OAuth (primary + secondary via ClaudeLivePool),
        live auto-detected Antigravity accounts, and local CLI tools from discover_local_providers().
        Legacy manual '%' entry is tucked behind a collapsed 'Manual entry...' disclosure link.
        """
        if self._sync_dialog is not None:
            try:
                if self._sync_dialog.winfo_exists():
                    if self._connect_apply_focus_fn is not None:
                        self._connect_apply_focus_fn(focus_provider, account_id, bool(expand_manual))
                    elif expand_manual:
                        self._connect_manual_expanded = True
                    self._sync_dialog.deiconify()
                    self._sync_dialog.lift()
                    self._sync_dialog.focus_force()
                    if self._connect_refresh_fn is not None:
                        self._connect_refresh_fn()
                    return
            except Exception:
                pass

        pal = self._palette
        dlg = tk.Toplevel(self.win)
        dlg.withdraw()
        self._sync_dialog = dlg
        self._suspend_autohide = True
        self._connect_manual_expanded = bool(expand_manual)
        self._connect_adding_claude = False
        is_ag = (focus_provider == "antigravity")

        dlg.overrideredirect(True)
        dlg.title("Connect Account or Tool")
        dlg.resizable(False, False)
        dlg.configure(bg=pal.border_outer)
        for ico in (APP_DIR / "assets" / "app_icon.ico", DATA_DIR / "tray_icon.ico"):
            if ico.is_file():
                try:
                    dlg.iconbitmap(str(ico))
                    break
                except Exception:
                    pass
        dlg.attributes("-topmost", True)
        try:
            dlg.transient(self.win)
        except Exception:
            pass

        hub_backdrop = pal.glass_backdrop if pal.bar_theme == "glass" else "solid"
        hub_real_glass = (pal.bar_theme == "glass" and hub_backdrop != "solid" and not is_high_contrast())
        hub_shell_bg = glass_key_for(bool(pal.is_light)) if hub_real_glass else pal.bg_root
        hub_card_bg = glass_key_for(bool(pal.is_light)) if hub_real_glass else pal.bg_elevated
        hub_hdr_glass_btns: list[tuple[tk.Widget, Callable[[], None], Callable[[bool], None]]] = []
        hub_glass_btns: list[tuple[tk.Widget, Callable[[], None], Callable[[bool], None]]] = []
        hub_plate = GlassBackdropPlate(self.root) if hub_real_glass else None
        if hub_plate is not None:
            hub_plate.apply(hub_backdrop, bool(pal.is_light), pal.bar_color, pal.bar_opacity)
            apply_win11_backdrop(
                dlg,
                backdrop="solid",
                is_light=bool(pal.is_light),
                solid_bg=hub_shell_bg,
                is_popup=True,
                tint_hex=pal.bar_color,
                opacity=pal.bar_opacity,
                use_colorkey=True,
            )
            try:
                dlg.configure(bg=hub_shell_bg)
                if str(dlg.wm_attributes("-transparentcolor") or "").lower() != hub_shell_bg.lower():
                    dlg.wm_attributes("-transparentcolor", hub_shell_bg)
            except Exception:
                pass
        else:
            apply_win11_backdrop(
                dlg,
                backdrop="solid",
                is_light=bool(pal.is_light),
                solid_bg=pal.bg_root,
                is_popup=True,
                tint_hex=pal.bar_color,
                opacity=pal.bar_opacity,
                use_colorkey=True,
            )
        try:
            dlg.update_idletasks()
            if sys.platform == "win32":
                d_wid = int(dlg.winfo_id())
                d_hwnd = int(ctypes.windll.user32.GetAncestor(d_wid, GA_ROOT) or d_wid)
                if d_hwnd:
                    pref_d = ctypes.c_int(DWMWCP_ROUND)
                    ctypes.windll.dwmapi.DwmSetWindowAttribute(d_hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref_d), ctypes.sizeof(pref_d))
                    peek_d = ctypes.c_int(1)
                    ctypes.windll.dwmapi.DwmSetWindowAttribute(d_hwnd, 12, ctypes.byref(peek_d), ctypes.sizeof(peek_d))
        except Exception:
            pass
        if hub_plate is not None:
            hub_plate.attach(dlg)
        dlg_outer = tk.Frame(dlg, bg=pal.border_outer)
        dlg_outer.pack(fill="both", expand=True)
        shell = tk.Frame(dlg_outer, bg=hub_shell_bg)
        shell.pack(fill="both", expand=True, padx=1, pady=1)

        dlg_width = 408
        dlg_toast = FloatingUndoToast(shell, palette=pal, bottom_margin=10, width=dlg_width - 28)

        def _close_dlg() -> None:
            self._connect_refresh_fn = None
            self._sync_dialog = None
            self._suspend_autohide = False
            hub_glass_btns.clear()
            hub_hdr_glass_btns.clear()
            if hub_plate is not None:
                try:
                    hub_plate.detach()
                except Exception:
                    pass
                try:
                    hub_plate.destroy()
                except Exception:
                    pass
            try:
                dlg_toast.destroy()
            except Exception:
                pass
            try:
                dlg.destroy()
            except Exception:
                pass
            self._render_footer_buttons()
            if not self._destroyed and self.config.pinned:
                try:
                    self.win.focus_force()
                except Exception:
                    pass

        dlg.protocol("WM_DELETE_WINDOW", _close_dlg)
        dlg.bind("<ButtonPress-1>", lambda _e: ensure_frameless_focus(dlg), add="+")

        # Scrollable modal body with flush 56px draggable frameless header
        hdr = tk.Frame(shell, bg=hub_shell_bg, height=56)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        hdr_top = tk.Frame(hdr, bg=hub_shell_bg)
        hdr_top.pack(fill="both", expand=True, padx=(16, 12))
        hub_title_im = render_glass_text(
            "Connect Accounts & Tools",
            font_size=12,
            bold=True,
            color=pal.text_primary,
            height=22,
            surface_bg=hub_shell_bg,
            palette=pal,
        )
        hub_title_ph = ImageTk.PhotoImage(hub_title_im, master=dlg)
        hub_title = tk.Label(hdr_top, image=hub_title_ph, bg=hub_shell_bg, bd=0, anchor="w")
        hub_title._photo = hub_title_ph  # type: ignore[attr-defined]
        hub_title._action_text = "Connect Accounts & Tools"  # type: ignore[attr-defined]
        hub_title.pack(side="left", anchor="center")
        bind_frameless_drag(dlg, (hdr, hdr_top, hub_title), plate=hub_plate)
        prev_hdr_targets = self._active_glass_btn_targets
        self._active_glass_btn_targets = hub_hdr_glass_btns
        try:
            hub_close_btn = self._make_action_button(
                hdr_top,
                text="",
                glyph="close",
                width=28,
                height=28,
                command=_close_dlg,
                fill=pal.bg_pill,
                fg=pal.text_secondary,
                surface_bg=hub_shell_bg,
            )
            hub_close_btn._action_text = "Close"  # type: ignore[attr-defined]
            hub_close_btn.pack(side="right", anchor="center")
        finally:
            self._active_glass_btn_targets = prev_hdr_targets

        tk.Frame(shell, bg=pal.border_divider, height=1).pack(fill="x")

        cv_wrap = tk.Frame(shell, bg=hub_shell_bg)
        cv_wrap.pack(fill="both", expand=True)

        sb_w = 6
        sb_cv = tk.Canvas(cv_wrap, bg=hub_shell_bg, width=sb_w, bd=0, highlightthickness=0)
        sb_cv.pack(side="right", fill="y", padx=(0, 3), pady=4)
        sb_cap_t = sb_cv.create_oval(1, 0, sb_w - 1, 4, fill=pal.border_outer, outline="")
        sb_thumb = sb_cv.create_rectangle(1, 2, sb_w - 1, 20, fill=pal.border_outer, outline="")
        sb_cap_b = sb_cv.create_oval(1, 18, sb_w - 1, 22, fill=pal.border_outer, outline="")

        cv_inner_w = dlg_width - sb_w - 6
        cv = tk.Canvas(cv_wrap, bg=hub_shell_bg, bd=0, highlightthickness=0, width=cv_inner_w, height=460, yscrollincrement=14)
        cv.pack(side="left", fill="both", expand=True)
        body = tk.Frame(cv, bg=hub_shell_bg, padx=14, pady=8)
        cv.create_window((0, 0), window=body, anchor="nw", width=cv_inner_w)
        tk.Label(
            body,
            text="1-click browser OAuth and auto-detected local tools. Tokens stay in Windows Credential Manager.",
            bg=hub_shell_bg,
            fg=pal.text_muted,
            font=("Segoe UI", 8),
            anchor="w",
            wraplength=cv_inner_w - 28,
            justify="left",
        ).pack(fill="x", pady=(0, 6))

        def _update_sb(*_args: object) -> None:
            if not (cv.winfo_exists() and sb_cv.winfo_exists()):
                return
            try:
                first, last = cv.yview()
                track_h = max(1, int(sb_cv.winfo_height() or cv.winfo_height()))
                if (last - first) >= 0.995:
                    for iid in (sb_cap_t, sb_thumb, sb_cap_b):
                        sb_cv.coords(iid, 1, 0, sb_w - 1, 0)
                else:
                    y0 = int(round(first * track_h))
                    y1 = min(track_h, max(y0 + 28, int(round(last * track_h))))
                    sb_cv.coords(sb_cap_t, 1, y0, sb_w - 1, min(track_h, y0 + 4))
                    sb_cv.coords(sb_thumb, 1, y0 + 2, sb_w - 1, max(y0 + 2, y1 - 2))
                    sb_cv.coords(sb_cap_b, 1, max(y0, y1 - 4), sb_w - 1, y1)
            except Exception:
                pass

        cv.configure(yscrollcommand=lambda f, l: _update_sb(f, l))
        body.bind("<Configure>", lambda _e: (cv.configure(scrollregion=cv.bbox("all")), _update_sb()) if cv.winfo_exists() else None)
        cv.bind("<Configure>", lambda _e: _update_sb())
        dlg.bind("<MouseWheel>", lambda e: (cv.yview_scroll(int(-1 * (e.delta / 120)), "units"), _update_sb()) if cv.winfo_exists() else None)

        if hub_plate is not None:
            def _on_hub_plate_motion(x_root: int, y_root: int) -> None:
                hit = None
                for w, _cmd, set_hov in [*hub_hdr_glass_btns, *hub_glass_btns]:
                    try:
                        if not (w.winfo_exists() and w.winfo_viewable()):
                            continue
                        rx, ry = w.winfo_rootx(), w.winfo_rooty()
                        rw, rh = w.winfo_width(), w.winfo_height()
                        if hit is None and rx <= x_root <= rx + rw and ry <= y_root <= ry + rh:
                            hit = w
                            set_hov(True)
                        else:
                            set_hov(False)
                    except Exception:
                        continue

            def _on_hub_plate_leave() -> None:
                try:
                    px, py = dlg.winfo_pointerxy()
                except Exception:
                    px, py = -99999, -99999
                for w, _cmd, set_hov in [*hub_hdr_glass_btns, *hub_glass_btns]:
                    try:
                        if w.winfo_exists() and w.winfo_viewable():
                            rx, ry = w.winfo_rootx(), w.winfo_rooty()
                            rw, rh = w.winfo_width(), w.winfo_height()
                            if rx <= px <= rx + rw and ry <= py <= ry + rh:
                                continue
                        set_hov(False)
                    except Exception:
                        continue

            def _on_hub_plate_click(x_root: int, y_root: int) -> None:
                for w, cmd, _set_hov in [*hub_hdr_glass_btns, *hub_glass_btns]:
                    try:
                        if not (w.winfo_exists() and w.winfo_viewable()):
                            continue
                        rx, ry = w.winfo_rootx(), w.winfo_rooty()
                        rw, rh = w.winfo_width(), w.winfo_height()
                        if rx <= x_root <= rx + rw and ry <= y_root <= ry + rh:
                            cmd()
                            return
                    except Exception:
                        continue
                try:
                    dlg.focus_set()
                except Exception:
                    pass

            def _on_hub_plate_wheel(e: tk.Event) -> None:
                try:
                    if not cv.winfo_exists():
                        return
                    num = int(getattr(e, "num", 0) or 0)
                    delta = int(getattr(e, "delta", 0) or 0)
                    units = -1 if num == 4 else (1 if num == 5 else int(-1 * (delta / 120)))
                    if units:
                        cv.yview_scroll(units, "units")
                        _update_sb()
                except Exception:
                    pass

            hub_dp_press, hub_dp_motion, hub_dp_release = create_frameless_drag_handlers(dlg, plate=hub_plate)

            def _on_hub_plate_drag_press(x_root: int, y_root: int) -> None:
                for w, cmd, _set_hov in [*hub_hdr_glass_btns, *hub_glass_btns]:
                    try:
                        if not (w.winfo_exists() and w.winfo_viewable()):
                            continue
                        rx, ry = w.winfo_rootx(), w.winfo_rooty()
                        rw, rh = w.winfo_width(), w.winfo_height()
                        if rx <= x_root <= rx + rw and ry <= y_root <= ry + rh:
                            cmd()
                            return
                    except Exception:
                        continue
                try:
                    dlg.focus_set()
                except Exception:
                    pass
                hub_dp_press(x_root, y_root)

            hub_plate.bind_forwarding(
                on_wheel=_on_hub_plate_wheel,
                on_motion=_on_hub_plate_motion,
                on_leave=_on_hub_plate_leave,
                on_drag_press=_on_hub_plate_drag_press,
                on_drag_motion=hub_dp_motion,
                on_drag_release=hub_dp_release,
            )

        # Shared state variables for inline add account & manual entry
        v_new_claude_name = tk.StringVar(master=dlg, value="")
        selected_cp_id = [account_id or "primary"]
        manual_provider = ["antigravity" if is_ag else "claude_pro"]
        v_sess_used = tk.StringVar(master=dlg, value="")
        v_sess_reset = tk.StringVar(master=dlg, value="")
        v_week_used = tk.StringVar(master=dlg, value="")
        v_week_reset = tk.StringVar(master=dlg, value="")
        v_manual_new_name = tk.StringVar(master=dlg, value="")

        def _sync_key_for_cp(aid: str) -> str:
            return f"claude_pro::{aid}" if aid and aid != "primary" else "claude_pro"

        def _prefill_manual() -> None:
            if manual_provider[0] == "antigravity":
                active_ag_key = ""
                if self._report and self._report.agents:
                    ag_snap = next((a for a in self._report.agents if a.agent_id == "antigravity"), None)
                    if ag_snap is not None:
                        active_ag_key = ag_snap.active_account_id
                sk = f"antigravity::{active_ag_key}" if active_ag_key else "antigravity"
            else:
                sk = _sync_key_for_cp(selected_cp_id[0])
            ent = (
                self.config.quota_sync.get(sk)
                or (self.config.quota_sync.get("claude_pro::primary") if sk == "claude_pro" else None)
                or {}
            )
            e5 = ent.get("5h") if isinstance(ent.get("5h"), dict) else {}
            e7 = ent.get("7d") if isinstance(ent.get("7d"), dict) else {}
            v_sess_used.set(f"{float(e5['used_percent']):g}" if e5.get("used_percent") is not None else "")
            v_sess_reset.set(str(e5.get("resets_label") or ""))
            v_week_used.set(f"{float(e7['used_percent']):g}" if e7.get("used_percent") is not None else "")
            v_week_reset.set(str(e7.get("resets_label") or ""))

        _prefill_manual()

        def _get_claude_statuses() -> dict[str, Any]:
            fn = self._connect_callbacks.get("get_statuses")
            if callable(fn):
                try:
                    res = fn()
                    if isinstance(res, dict):
                        return res
                except Exception:
                    pass
            # Fallback to config entries when launched standalone without pool callbacks
            cp = self.config.claude_pro_accounts if isinstance(self.config.claude_pro_accounts, dict) else {}
            return {k: None for k in cp.keys()}

        hub_copied_for = [""]
        alt_browser = find_alternate_browser()

        def _get_discovered_providers() -> list[dict[str, object]]:
            now = time.monotonic()
            cached = self._discover_cache
            if cached is not None and (now - cached[0]) < 60.0:
                return cached[1]
            # Fast fallback: show stale cache (or empty placeholder) and scan off-thread
            if not self._discover_in_flight:
                self._discover_in_flight = True

                def _scan_bg() -> None:
                    try:
                        found = discover_local_providers()
                    except Exception:
                        found = []
                    self._discover_cache = (time.monotonic(), found)
                    self._discover_in_flight = False
                    if not self._destroyed:
                        try:
                            self.root.after(0, lambda: self.notify_connect_changed())
                        except Exception:
                            pass

                threading.Thread(target=_scan_bg, name="DiscoverProvidersThread", daemon=True).start()
            return cached[1] if cached is not None else []

        def _apply_focus(fp: str | None, aid: str | None, exp_man: bool) -> None:
            if exp_man:
                self._connect_manual_expanded = True
            if fp == "antigravity":
                manual_provider[0] = "antigravity"
            elif fp == "claude_pro":
                manual_provider[0] = "claude_pro"
            if aid:
                selected_cp_id[0] = aid
            _prefill_manual()

        self._connect_apply_focus_fn = _apply_focus

        def _render_hub() -> None:
            if not dlg.winfo_exists():
                return
            hub_glass_btns.clear()
            prev_btn_targets = self._active_glass_btn_targets
            self._active_glass_btn_targets = hub_glass_btns
            try:
                with win32_freeze_redraw(cv_wrap):
                    _render_hub_contents()
            finally:
                self._active_glass_btn_targets = prev_btn_targets

        def _render_hub_contents() -> None:
            for ch in body.winfo_children():
                ch.destroy()

            # Claude Pro / Max (Browser OAuth)
            tk.Label(
                body,
                text="CLAUDE PRO / MAX (BROWSER OAUTH)",
                bg=hub_shell_bg,
                fg=pal.text_muted,
                font=("Segoe UI Semibold", 7),
                anchor="w",
            ).pack(fill="x", pady=(0, 4))

            statuses = _get_claude_statuses()
            sign_in_cb = self._connect_callbacks.get("sign_in")
            sign_out_cb = self._connect_callbacks.get("sign_out")
            restore_cb = self._connect_callbacks.get("restore")
            refresh_cb = self._connect_callbacks.get("refresh")
            cancel_cb = self._connect_callbacks.get("cancel_sign_in")
            reopen_cb = self._connect_callbacks.get("reopen_browser")

            if not statuses:
                _, empty_c = self._make_rounded_panel(
                    body,
                    fill=hub_card_bg,
                    border=pal.border_divider,
                    radius=RADIUS_PANEL,
                    pad_x=10,
                    pad_y=8,
                    outer_pad_y=(2, 4),
                )
                tk.Label(
                    empty_c,
                    text="No Claude accounts added yet.",
                    bg=hub_card_bg,
                    fg=pal.text_muted,
                    font=("Segoe UI", 8),
                    anchor="w",
                ).pack(fill="x")

            for aid, st in statuses.items():
                _, card = self._make_rounded_panel(
                    body,
                    fill=hub_card_bg,
                    border=pal.border_outer,
                    radius=RADIUS_PANEL,
                    pad_x=10,
                    pad_y=8,
                    outer_pad_y=(2, 4),
                )
                is_waiting = bool(st is not None and st.signing_in)
                pending_url = str(getattr(st, "pending_authorize_url", "") or "") if st is not None else ""
                is_signed_in = bool(st is not None and st.signed_in)
                disp_name = (
                    (getattr(st, "display_name", "") or "").strip()
                    or str((self.config.claude_pro_accounts.get(aid) or {}).get("display_name") or ("Claude Pro" if aid == "primary" else f"Claude {aid}"))
                )

                top_r = tk.Frame(card, bg=hub_card_bg)
                top_r.pack(fill="x")
                dot_c = pal.status_warn if is_waiting else (pal.status_live if (is_signed_in and not st.last_error) else (pal.status_crit if (is_signed_in and st.last_error) else pal.text_muted))
                tk.Label(top_r, text="●", bg=hub_card_bg, fg=dot_c, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
                title_lbl = disp_name if len(disp_name) <= 24 else disp_name[:22] + ".."
                tk.Label(top_r, text=title_lbl, bg=hub_card_bg, fg=pal.text_primary, font=("Segoe UI Semibold", 9), anchor="w").pack(side="left")

                err_str = str(getattr(st, "last_error", "") or "") if is_signed_in else ""
                err_low = err_str.lower()
                if is_waiting:
                    badge_txt = "Waiting"
                    badge_tone = "warning"
                elif is_signed_in and err_str:
                    badge_txt = "Expired" if "expired" in err_low else ("Offline" if ("offline" in err_low or "could not reach" in err_low) else "Error")
                    badge_tone = "error"
                elif is_signed_in and getattr(st, "plan", ""):
                    badge_txt = f"Live · {st.plan}"
                    badge_tone = "success"
                elif is_signed_in:
                    badge_txt = "Connected"
                    badge_tone = "success"
                else:
                    badge_txt = "Not signed in"
                    badge_tone = "neutral"
                b_im = render_status_badge(
                    badge_txt, tone=badge_tone, height=20, palette=pal, surface_bg=hub_card_bg,
                )
                b_ph = ImageTk.PhotoImage(b_im, master=top_r)
                b_lbl = tk.Label(top_r, image=b_ph, bg=hub_card_bg, bd=0)
                b_lbl._photo = b_ph  # type: ignore[attr-defined]
                b_lbl._action_text = badge_txt  # type: ignore[attr-defined]
                b_lbl.pack(side="right")

                if is_waiting:
                    wait_txt = (
                        f"If your browser shows raw HTML or JSON, click Open in {alt_browser[0]} or Copy link."
                        if alt_browser is not None
                        else "Waiting for browser sign-in... Approve on claude.ai."
                    )
                    wait_l = tk.Label(
                        card,
                        text=wait_txt,
                        bg=hub_card_bg,
                        fg=pal.status_warn,
                        font=("Segoe UI", 8),
                        anchor="w",
                        wraplength=dlg_width - 60,
                        justify="left",
                    )
                    wait_l.pack(fill="x", pady=(4, 0))
                    if hub_copied_for[0] == aid:
                        tk.Label(card, text="Sign-in link copied to clipboard.", bg=hub_card_bg, fg=pal.status_live, font=("Segoe UI", 8), anchor="w").pack(fill="x", pady=(2, 0))
                elif is_signed_in and err_str:
                    err_short = err_str if len(err_str) <= 90 else err_str[:87] + "..."
                    err_l = tk.Label(card, text=err_short, bg=hub_card_bg, fg=pal.status_crit, font=("Segoe UI", 8), anchor="w", wraplength=dlg_width - 60, justify="left")
                    err_l.pack(fill="x", pady=(4, 0))
                    if len(err_str) > 90:
                        _HoverTooltip(err_l, lambda full=err_str: full, lambda: self._palette)
                elif is_signed_in and getattr(st, "email", ""):
                    tk.Label(card, text=str(st.email), bg=hub_card_bg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="w").pack(fill="x", pady=(2, 0))

                act_r = tk.Frame(card, bg=hub_card_bg)
                act_r.pack(fill="x", pady=(7, 0))

                def _do_oauth(acct_id: str = aid, name: str = disp_name, browser_exe: str | None = None) -> None:
                    hub_copied_for[0] = ""
                    if callable(sign_in_cb):
                        try:
                            if browser_exe is not None:
                                sign_in_cb(acct_id, name, browser_exe)
                            else:
                                sign_in_cb(acct_id, name)
                        except TypeError:
                            sign_in_cb(acct_id, name)
                    _render_hub()

                def _do_reopen_hub(acct_id: str = aid, browser_exe: str | None = None) -> None:
                    hub_copied_for[0] = ""
                    if callable(reopen_cb):
                        reopen_cb(acct_id, browser_exe)
                    elif callable(sign_in_cb):
                        sign_in_cb(acct_id)
                    _render_hub()

                def _do_copy_hub(acct_id: str = aid, url: str = pending_url) -> None:
                    if not url:
                        return
                    try:
                        dlg.clipboard_clear()
                        dlg.clipboard_append(url)
                    except Exception:
                        return
                    hub_copied_for[0] = acct_id
                    _render_hub()

                def _do_cancel_wait(acct_id: str = aid) -> None:
                    hub_copied_for[0] = ""
                    if callable(cancel_cb):
                        cancel_cb(acct_id)
                    _render_hub()

                def _do_refresh_acct(acct_id: str = aid) -> None:
                    if callable(refresh_cb):
                        refresh_cb(acct_id)
                    self._on_refresh()
                    _render_hub()

                def _do_sign_out_acct(acct_id: str = aid, name: str = disp_name) -> None:
                    if not callable(sign_out_cb):
                        return
                    undo_snap = sign_out_cb(acct_id)
                    _render_hub()

                    def _undo() -> None:
                        if callable(restore_cb):
                            restore_cb(acct_id, undo_snap)
                        _render_hub()

                    if undo_snap is not None:
                        dlg_toast.show(f"Signed out of {name}", on_undo=_undo)

                def _do_remove_claude(acct_id: str = aid, name: str = disp_name) -> None:
                    hub_copied_for[0] = ""
                    self._remove_quota_account_with_undo(
                        "claude_pro",
                        acct_id,
                        display_name=name,
                        toast_cb=lambda msg, u: dlg_toast.show(msg, on_undo=lambda: (u(), _render_hub())),
                    )
                    _render_hub()

                if is_waiting:
                    self._make_action_button(
                        act_r, text="Open again", width=88, height=24,
                        command=lambda fn=_do_reopen_hub: fn(browser_exe=None),
                        fill=pal.accent, fg=pal.accent_fg, bold=True,
                        hover_fill=pal.accent_hover, pressed_fill=pal.accent_pressed,
                    ).pack(side="left")
                    if alt_browser is not None:
                        alt_lbl, alt_exe = alt_browser
                        self._make_action_button(
                            act_r, text=f"Open in {alt_lbl}", width=102, height=24,
                            command=lambda fn=_do_reopen_hub, exe=alt_exe: fn(browser_exe=exe),
                            fill=pal.bg_pill, fg=pal.accent, bold=True,
                        ).pack(side="left", padx=(6, 0))
                    act_r2 = tk.Frame(card, bg=hub_card_bg)
                    act_r2.pack(fill="x", pady=(5, 0))
                    if pending_url:
                        self._make_action_button(
                            act_r2, text="Copy link", width=76, height=22,
                            command=_do_copy_hub, fill=pal.bg_pill, fg=pal.text_primary,
                        ).pack(side="left")
                    self._make_action_button(
                        act_r2, text="Cancel", width=64, height=22,
                        command=_do_cancel_wait, fill=pal.bg_pill, fg=pal.text_primary,
                    ).pack(side="left", padx=(6 if pending_url else 0, 0))
                elif is_signed_in:
                    self._make_action_button(
                        act_r, text="Refresh", width=72, height=24,
                        command=_do_refresh_acct, fill=pal.bg_pill, fg=pal.text_primary,
                    ).pack(side="left")
                    self._make_action_button(
                        act_r, text="Sign out", width=72, height=24,
                        command=_do_sign_out_acct, fill=pal.bg_pill, fg=pal.text_primary,
                    ).pack(side="left", padx=(6, 0))
                    self._make_action_button(
                        act_r, text="Remove", width=68, height=24,
                        command=_do_remove_claude, fill=pal.bg_pill, fg=pal.status_crit,
                    ).pack(side="left", padx=(6, 0))
                else:
                    self._make_action_button(
                        act_r,
                        text="Sign in with Claude",
                        width=136,
                        height=26,
                        command=lambda fn=_do_oauth: fn(browser_exe=None),
                        fill=pal.accent,
                        fg=pal.accent_fg,
                        bold=True,
                        hover_fill=pal.accent_hover,
                        pressed_fill=pal.accent_pressed,
                    ).pack(side="left")
                    if alt_browser is not None:
                        alt_lbl, alt_exe = alt_browser
                        self._make_action_button(
                            act_r,
                            text=f"Try in {alt_lbl}",
                            width=88,
                            height=26,
                            command=lambda fn=_do_oauth, exe=alt_exe: fn(browser_exe=exe),
                            fill=pal.bg_pill,
                            fg=pal.accent,
                            bold=True,
                        ).pack(side="left", padx=(6, 0))
                    self._make_action_button(
                        act_r,
                        text="Remove",
                        width=66,
                        height=26,
                        command=_do_remove_claude,
                        fill=pal.bg_pill,
                        fg=pal.status_crit,
                    ).pack(side="left", padx=(6, 0))

            # Add secondary Claude Pro/Max account inline
            if self._connect_adding_claude:
                _, acard = self._make_rounded_panel(
                    body, fill=hub_card_bg, border=pal.border_divider,
                    radius=RADIUS_PANEL, pad_x=10, pad_y=8, outer_pad_y=(2, 6),
                )
                tk.Label(acard, text="Secondary Claude account label", bg=hub_card_bg, fg=pal.text_primary, font=("Segoe UI Semibold", 8), anchor="w").pack(fill="x")
                e_new = tk.Entry(
                    acard, textvariable=v_new_claude_name, bg=pal.bg_input, fg=pal.text_primary,
                    insertbackground=pal.text_primary, relief="flat", highlightthickness=1,
                    highlightbackground=pal.border_outer, highlightcolor=pal.focus_ring, font=("Segoe UI", 8),
                )
                e_new.pack(fill="x", pady=(4, 2))
                add_err_lbl = tk.Label(acard, text="", bg=hub_card_bg, fg=pal.status_crit, font=("Segoe UI", 8), anchor="w")
                add_err_lbl.pack(fill="x")
                ab = tk.Frame(acard, bg=hub_card_bg)
                ab.pack(fill="x", pady=(5, 0))

                def _confirm_add_claude() -> None:
                    nm = v_new_claude_name.get().strip()
                    if not nm:
                        add_err_lbl.configure(text="Enter a label (e.g. Work or Personal).")
                        animate_fade_slide(add_err_lbl, mode="in", duration_ms=190, slide_px=4, base_bg=hub_card_bg, fg_target=pal.status_crit)
                        return
                    self._connect_adding_claude = False
                    v_new_claude_name.set("")
                    if callable(sign_in_cb):
                        sign_in_cb(None, nm)
                    _render_hub()

                self._make_action_button(
                    ab, text="Sign in with Claude", width=138, height=24,
                    command=_confirm_add_claude, fill=pal.accent, fg=pal.accent_fg, bold=True,
                    hover_fill=pal.accent_hover, pressed_fill=pal.accent_pressed,
                ).pack(side="left")
                self._make_action_button(
                    ab, text="Cancel", width=66, height=24,
                    command=lambda: (setattr(self, "_connect_adding_claude", False), _render_hub()),
                    fill=pal.bg_pill, fg=pal.text_primary,
                ).pack(side="left", padx=(6, 0))
                e_new.bind("<Return>", lambda _e: _confirm_add_claude())
                e_new.focus_set()
            else:
                self._make_action_button(
                    body, text="+ Add Claude Account", width=152, height=24,
                    command=lambda: (setattr(self, "_connect_adding_claude", True), _render_hub()),
                    fill=pal.bg_pill, fg=pal.accent, bold=True,
                ).pack(anchor="w", pady=(2, 10))

            # Antigravity (auto-detected)
            tk.Label(
                body,
                text="ANTIGRAVITY (AUTO-DETECTED)",
                bg=hub_shell_bg,
                fg=pal.text_muted,
                font=("Segoe UI Semibold", 7),
                anchor="w",
            ).pack(fill="x", pady=(2, 4))

            ag_rows = [
                r for r in (self._report.account_rows if (self._report and self._report.account_rows) else [])
                if r.provider == "antigravity"
            ]
            if ag_rows:
                for ar in ag_rows[:4]:
                    _, ag_card = self._make_rounded_panel(
                        body, fill=hub_card_bg, border=pal.border_divider,
                        radius=RADIUS_PANEL, pad_x=10, pad_y=6, outer_pad_y=(1, 3),
                    )
                    rtop = tk.Frame(ag_card, bg=hub_card_bg)
                    rtop.pack(fill="x")
                    ag_nm = ar.display_name.removeprefix("Antigravity · ")
                    tk.Label(rtop, text=ar.short_label, bg=pal.bg_pill, fg=pal.text_secondary, font=("Segoe UI Semibold", 7), padx=4, pady=1).pack(side="left", padx=(0, 5))
                    tk.Label(rtop, text=ag_nm[:18], bg=hub_card_bg, fg=pal.text_primary, font=("Segoe UI Semibold", 8)).pack(side="left")

                    def _toggle_ag_track(rk: str = ar.row_key, lbl: str = ag_nm) -> None:
                        cur_pref = self.config.provider_prefs.get(rk)
                        cur_show = bool(cur_pref.get("show_in_popup", ar.show_in_popup)) if isinstance(cur_pref, dict) else bool(ar.show_in_popup)
                        self._toggle_row_visibility_with_undo(rk, "show_in_popup", not cur_show, lbl)

                    def _get_ag_track(rk: str = ar.row_key, fallback: bool = ar.show_in_popup) -> bool:
                        cur_pref = self.config.provider_prefs.get(rk)
                        return bool(cur_pref.get("show_in_popup", fallback)) if isinstance(cur_pref, dict) else bool(fallback)

                    def _remove_ag(acct_id: str = ar.account_id, lbl: str = ag_nm) -> None:
                        self._remove_quota_account_with_undo(
                            "antigravity",
                            acct_id,
                            display_name=lbl,
                            toast_cb=lambda msg, u: dlg_toast.show(msg, on_undo=lambda: (u(), _render_hub())),
                        )
                        _render_hub()

                    self._make_toggle_switch_widget(rtop, _get_ag_track, _toggle_ag_track).pack(side="right", padx=(6, 0))
                    self._make_action_button(
                        rtop, text="Remove", width=56, height=20,
                        command=_remove_ag,
                        fill=pal.bg_pill, fg=pal.status_crit,
                    ).pack(side="right", padx=(4, 0))
                    self._make_action_button(
                        rtop, text="Refresh", width=56, height=20,
                        command=lambda: (self._on_refresh(), _render_hub()),
                        fill=pal.bg_pill, fg=pal.text_primary,
                    ).pack(side="right")
            else:
                _, ag_empty = self._make_rounded_panel(
                    body, fill=hub_card_bg, border=pal.border_divider,
                    radius=RADIUS_PANEL, pad_x=10, pad_y=6, outer_pad_y=(1, 3),
                )
                rtop = tk.Frame(ag_empty, bg=hub_card_bg)
                rtop.pack(fill="x")
                tk.Label(rtop, text="No active Antigravity account detected yet.", bg=hub_card_bg, fg=pal.text_muted, font=("Segoe UI", 8)).pack(side="left")

                def _rescan_ag() -> None:
                    self.config.dismissed_accounts = [
                        k for k in (self.config.dismissed_accounts or [])
                        if not str(k).startswith("antigravity::")
                    ]
                    try:
                        self.config.save_config_section("dismissed_accounts", list(self.config.dismissed_accounts))
                    except Exception:
                        pass
                    self._on_refresh()
                    _render_hub()

                self._make_action_button(
                    rtop, text="Scan", width=52, height=20,
                    command=_rescan_ag,
                    fill=pal.bg_pill, fg=pal.accent,
                ).pack(side="right")

            # Local CLI tools
            tk.Label(
                body,
                text="LOCAL CLI TOOLS",
                bg=hub_shell_bg,
                fg=pal.text_muted,
                font=("Segoe UI Semibold", 7),
                anchor="w",
            ).pack(fill="x", pady=(10, 4))

            discovered = _get_discovered_providers()
            for item in discovered:
                pid = str(item.get("provider_id") or "")
                if not pid:
                    continue
                is_enabled = pid in self.config.enabled_providers
                detected = bool(item.get("detected"))
                _, prow = self._make_rounded_panel(
                    body, fill=hub_card_bg, border=pal.border_divider,
                    radius=RADIUS_PANEL, pad_x=9, pad_y=4, outer_pad_y=(1, 2),
                )
                lr = tk.Frame(prow, bg=hub_card_bg)
                lr.pack(fill="x")
                ic_img = render_provider_icon(pid, size=14, color=pal.text_primary if detected else pal.text_muted)
                ic_ph = ImageTk.PhotoImage(ic_img, master=lr)
                self._photos.append(ic_ph)
                tk.Label(lr, image=ic_ph, bg=hub_card_bg, bd=0).pack(side="left", padx=(0, 6))
                mid = tk.Frame(lr, bg=hub_card_bg)
                mid.pack(side="left", fill="x", expand=True)
                tk.Label(mid, text=str(item.get("display_name") or pid), bg=hub_card_bg, fg=pal.text_primary, font=("Segoe UI Semibold", 8), anchor="w").pack(anchor="w")
                det_txt = str(item.get("detail") or ("Detected" if detected else "Not detected"))
                tk.Label(mid, text=det_txt[:42], bg=hub_card_bg, fg=pal.status_live if detected else pal.text_muted, font=("Segoe UI", 7), anchor="w").pack(anchor="w")

                def _toggle_cli(p: str = pid, name: str = str(item.get("display_name") or pid)) -> None:
                    was_on = p in self.config.enabled_providers
                    self._toggle_provider_enabled(p)
                    if was_on and p not in self.config.enabled_providers:
                        dlg_toast.show(
                            f"Disabled {name}",
                            on_undo=lambda id_=p: (self._toggle_provider_enabled(id_), _render_hub()),
                        )

                self._make_toggle_switch_widget(lr, lambda p=pid: p in self.config.enabled_providers, _toggle_cli).pack(side="right")

            # Manual entry disclosure (crisp vector chevron, zero tofu)
            disc_row = tk.Frame(body, bg=hub_shell_bg)
            disc_row.pack(fill="x", pady=(10, 2))
            chev_im = render_nav_icon("chevron_down" if self._connect_manual_expanded else "chevron_right", size=12, color=pal.accent)
            chev_ph = ImageTk.PhotoImage(chev_im, master=disc_row)
            disc_wrap = tk.Frame(disc_row, bg=hub_shell_bg, cursor="hand2", takefocus=1)
            disc_wrap.pack(anchor="w")
            disc_ic = tk.Label(disc_wrap, image=chev_ph, bg=hub_shell_bg, bd=0, cursor="hand2")
            disc_ic._photo = chev_ph  # type: ignore[attr-defined]
            disc_ic.pack(side="left", padx=(0, 3))
            disc_lbl = tk.Label(
                disc_wrap,
                text=("Hide manual entry" if self._connect_manual_expanded else "Manual entry..."),
                bg=hub_shell_bg,
                fg=pal.accent,
                font=("Segoe UI", 8),
                cursor="hand2",
            )
            disc_lbl.pack(side="left")

            def _toggle_manual(_e: tk.Event | None = None) -> None:
                self._connect_manual_expanded = not self._connect_manual_expanded
                _render_hub()

            for _dw in (disc_wrap, disc_ic, disc_lbl):
                _dw.bind("<Button-1>", _toggle_manual)
            disc_wrap.bind("<Return>", _toggle_manual)
            disc_wrap.bind("<space>", _toggle_manual)

            if self._connect_manual_expanded:
                _, mcard = self._make_rounded_panel(
                    body, fill=hub_card_bg, border=pal.border_outer,
                    radius=RADIUS_PANEL, pad_x=10, pad_y=8, outer_pad_y=(4, 6),
                )
                # Provider selector buttons (replaces unthemed tk.OptionMenu)
                pm_row = tk.Frame(mcard, bg=hub_card_bg)
                pm_row.pack(fill="x", pady=(0, 6))
                for pk, plbl in (("claude_pro", "Claude Pro"), ("antigravity", "Antigravity")):
                    on = (manual_provider[0] == pk)
                    self._make_action_button(
                        pm_row, text=plbl, width=96, height=22,
                        command=lambda k=pk: (manual_provider.__setitem__(0, k), _prefill_manual(), _render_hub()),
                        fill=pal.accent if on else pal.bg_pill,
                        fg=pal.accent_fg if on else pal.text_primary,
                        bold=on,
                    ).pack(side="left", padx=(0, 6))

                if manual_provider[0] == "claude_pro":
                    cp_accts = self.config.claude_pro_accounts if isinstance(self.config.claude_pro_accounts, dict) else {}
                    if cp_accts:
                        ap_row = tk.Frame(mcard, bg=hub_card_bg)
                        ap_row.pack(fill="x", pady=(0, 6))
                        for aid_k, meta_v in list(cp_accts.items())[:4]:
                            nm_k = str((meta_v or {}).get("display_name") or aid_k)[:12]
                            is_sel = (selected_cp_id[0] == aid_k)
                            self._make_action_button(
                                ap_row, text=nm_k, width=max(56, len(nm_k) * 7 + 14), height=20,
                                command=lambda k=aid_k: (selected_cp_id.__setitem__(0, k), _prefill_manual(), _render_hub()),
                                fill=pal.bg_pill_active if is_sel else pal.bg_pill,
                                fg=pal.text_primary,
                                bold=is_sel,
                            ).pack(side="left", padx=(0, 4))

                grid = tk.Frame(mcard, bg=hub_card_bg)
                grid.pack(fill="x")
                tk.Label(grid, text="5h % used", bg=hub_card_bg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").grid(row=0, column=0, sticky="w")
                tk.Label(grid, text="5h resets", bg=hub_card_bg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").grid(row=0, column=1, sticky="w", padx=(10, 0))
                tk.Entry(
                    grid, textvariable=v_sess_used, width=10, font=("Segoe UI", 8),
                    bg=pal.bg_input, fg=pal.text_primary, insertbackground=pal.text_primary,
                    relief="flat", highlightthickness=1, highlightbackground=pal.border_outer, highlightcolor=pal.focus_ring,
                ).grid(row=1, column=0, sticky="w", pady=(2, 6))
                tk.Entry(
                    grid, textvariable=v_sess_reset, width=18, font=("Segoe UI", 8),
                    bg=pal.bg_input, fg=pal.text_primary, insertbackground=pal.text_primary,
                    relief="flat", highlightthickness=1, highlightbackground=pal.border_outer, highlightcolor=pal.focus_ring,
                ).grid(row=1, column=1, sticky="ew", padx=(10, 0), pady=(2, 6))

                tk.Label(grid, text="7d % used", bg=hub_card_bg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").grid(row=2, column=0, sticky="w")
                tk.Label(grid, text="7d resets", bg=hub_card_bg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").grid(row=2, column=1, sticky="w", padx=(10, 0))
                tk.Entry(
                    grid, textvariable=v_week_used, width=10, font=("Segoe UI", 8),
                    bg=pal.bg_input, fg=pal.text_primary, insertbackground=pal.text_primary,
                    relief="flat", highlightthickness=1, highlightbackground=pal.border_outer, highlightcolor=pal.focus_ring,
                ).grid(row=3, column=0, sticky="w", pady=(2, 2))
                tk.Entry(
                    grid, textvariable=v_week_reset, width=18, font=("Segoe UI", 8),
                    bg=pal.bg_input, fg=pal.text_primary, insertbackground=pal.text_primary,
                    relief="flat", highlightthickness=1, highlightbackground=pal.border_outer, highlightcolor=pal.focus_ring,
                ).grid(row=3, column=1, sticky="ew", padx=(10, 0), pady=(2, 2))
                grid.columnconfigure(1, weight=1)

                err_lbl = tk.Label(
                    mcard, text="", bg=hub_card_bg, fg=pal.status_crit,
                    font=("Segoe UI", 8), anchor="w", wraplength=dlg_width - 62, justify="left",
                )
                err_lbl.pack(fill="x", pady=(6, 0))

                def _save_manual() -> None:
                    err, parsed = parse_quota_sync_inputs(
                        v_sess_used.get(), v_sess_reset.get(),
                        v_week_used.get(), v_week_reset.get(),
                    )
                    if err:
                        err_lbl.configure(text=err)
                        animate_fade_slide(err_lbl, mode="in", duration_ms=200, slide_px=5, base_bg=hub_card_bg, fg_target=pal.status_crit)
                        return
                    if manual_provider[0] == "antigravity":
                        from accounts import calibrate_antigravity_from_sync

                        active_ag_key = ""
                        if self._report and self._report.agents:
                            ag_snap = next((a for a in self._report.agents if a.agent_id == "antigravity"), None)
                            if ag_snap is not None:
                                active_ag_key = ag_snap.active_account_id
                        sk = f"antigravity::{active_ag_key}" if active_ag_key else "antigravity"
                        if active_ag_key and active_ag_key in (self.config.antigravity_accounts or {}):
                            e5 = parsed.get("5h") if isinstance(parsed.get("5h"), dict) else {}
                            e7 = parsed.get("7d") if isinstance(parsed.get("7d"), dict) else {}
                            get_evs = self._get_antigravity_events
                            ag_evs = list(get_evs()) if callable(get_evs) else []
                            updated_acct = calibrate_antigravity_from_sync(
                                self.config.antigravity_accounts.get(active_ag_key),
                                ag_evs,
                                used_5h_pct=e5.get("used_percent"),
                                resets_5h_ts=e5.get("resets_at"),
                                used_7d_pct=e7.get("used_percent"),
                                resets_7d_ts=e7.get("resets_at"),
                                now_ts=time.time(),
                            )
                            accts_copy = dict(self.config.antigravity_accounts)
                            accts_copy[active_ag_key] = updated_acct
                            self.config.save_config_section("antigravity_accounts", accts_copy)
                    else:
                        sk = _sync_key_for_cp(selected_cp_id[0])
                    base_map = dict(self.config.quota_sync.get(sk) or {})
                    base_map.update(parsed)
                    self.config.save_quota_sync(sk, base_map)
                    if sk == "claude_pro":
                        self.config.save_quota_sync("claude_pro::primary", base_map)
                    _close_dlg()
                    self._on_refresh()

                btn_m = tk.Frame(mcard, bg=hub_card_bg)
                btn_m.pack(fill="x", pady=(6, 0))
                self._make_action_button(
                    btn_m, text="Save Manual Entry", width=132, height=26,
                    command=_save_manual, fill=pal.accent, fg=pal.accent_fg, bold=True,
                    hover_fill=pal.accent_hover, pressed_fill=pal.accent_pressed,
                ).pack(side="right")

            tk.Frame(body, bg=hub_shell_bg, height=16).pack(fill="x")

        self._connect_refresh_fn = _render_hub
        _render_hub()
        self._render_footer_buttons()

        dlg.bind("<Escape>", lambda _e: _close_dlg())
        dlg.update_idletasks()
        try:
            sw = dlg.winfo_screenwidth()
            sh = dlg.winfo_screenheight()
            max_h = min(620, max(420, sh - 120))
            dw = dlg_width + 2
            dh = min(max_h, max(360, body.winfo_reqheight() + 92))
            cv.configure(height=max(260, dh - 82))
            _update_sb()
            parent_w = max(POPOVER_WIDTH, int(self.win.winfo_width() or POPOVER_WIDTH))
            px = self.win.winfo_rootx() + max(0, (parent_w - dw) // 2)
            py = self.win.winfo_rooty() + max(16, (self.win.winfo_height() - dh) // 2)
            px = max(12, min(sw - dw - 12, px))
            py = max(12, min(sh - dh - 48, py))
            dlg.geometry(f"{dw}x{dh}+{px}+{py}")
            if hub_plate is not None:
                hub_plate.sync(dlg, px, py, dw, dh, visible=True, topmost=True)
            dlg.after(30, _update_sb)
        except Exception:
            pass
        hub_plate_active = bool(hub_plate is not None and hub_plate._active)
        try:
            dlg.attributes("-alpha", 0.0)
            if hub_plate_active and hub_plate is not None and hub_plate.win is not None:
                hub_plate.win.attributes("-alpha", 0.0)
        except Exception:
            pass
        dlg.deiconify()
        if hub_plate_active and hub_plate is not None:
            try:
                hub_plate.sync(dlg, int(dlg.winfo_x()), int(dlg.winfo_y()), int(dlg.winfo_width()), int(dlg.winfo_height()), visible=True, topmost=True, fade_in=True)
            except Exception:
                pass
        try:
            dlg.lift()
            ensure_frameless_focus(dlg)
        except Exception:
            pass
        animate_window_alpha(
            dlg,
            0.0,
            1.0,
            duration_ms=130,
            companion=(hub_plate.win if (hub_plate_active and hub_plate is not None) else None),
        )

    def _on_escape(self, _event: tk.Event) -> None:
        if self._settings_open:
            self._close_settings_and_commit()
        else:
            self.hide()

    def get_hwnd(self) -> int:
        try:
            wid = self.win.winfo_id()
            return int(ctypes.windll.user32.GetAncestor(wid, GA_ROOT) or wid)
        except Exception:
            return 0

    def get_backdrop_hwnd(self) -> int:
        plate = getattr(self, "_backdrop_plate", None)
        return int(plate.get_hwnd()) if plate is not None else 0

    def ensure_on_top(self) -> None:
        if self._destroyed or not self.config.pinned or not self.is_visible():
            return
        if self._suspend_autohide:
            return
        if self._sync_dialog is not None:
            try:
                if self._sync_dialog.winfo_exists():
                    return
            except Exception:
                pass
        try:
            hwnd = self.get_hwnd()
            if hwnd:
                ctypes.windll.user32.SetWindowPos(
                    hwnd,
                    HWND_TOPMOST,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
            self._sync_backdrop_plate(visible=True)
        except Exception:
            pass

    def _maintain_pin_loop(self) -> None:
        self._pin_job = None
        if self._destroyed:
            return
        try:
            if not self._pop_drag_active:
                self.ensure_on_top()
        finally:
            if not self._destroyed:
                try:
                    self._pin_job = self.root.after(250, self._maintain_pin_loop)
                except Exception:
                    self._pin_job = None

    def _tick_countdown(self) -> None:
        self._countdown_job = None
        if self._destroyed:
            return
        try:
            if not self._settings_open and not self._is_loading:
                elapsed = int(time.monotonic() - self._last_sync_at)
                rem = max(0, self.config.refresh_interval_sec - elapsed)
                self.footer_left.configure(
                    text="Updating..." if rem == 0 else f"Next update in {rem}s",
                    fg=self._palette.text_muted,
                )
        except Exception:
            pass
        finally:
            if not self._destroyed:
                try:
                    self._countdown_job = self.root.after(1000, self._tick_countdown)
                except Exception:
                    self._countdown_job = None

    def _update_popover_scrollbar(self, *_args: object) -> None:
        sb = getattr(self, "sb_canvas", None)
        thumb = getattr(self, "_sb_thumb", None)
        if sb is None or thumb is None or self._destroyed:
            return
        try:
            if not (self.canvas.winfo_exists() and sb.winfo_exists()):
                return
            first, last = self.canvas.yview()
            track_h = max(1, int(sb.winfo_height() or self.canvas.winfo_height()))
            if (last - first) >= 0.995:
                for _iid in (getattr(self, "_sb_cap_t", None), thumb, getattr(self, "_sb_cap_b", None)):
                    if _iid is not None:
                        sb.coords(_iid, 1, 0, self._sb_w - 1, 0)
            else:
                y0 = int(round(first * track_h))
                y1 = min(track_h, max(y0 + 26, int(round(last * track_h))))
                if getattr(self, "_sb_cap_t", None) is not None:
                    sb.coords(self._sb_cap_t, 1, y0, self._sb_w - 1, min(track_h, y0 + 4))
                sb.coords(thumb, 1, y0 + 2, self._sb_w - 1, max(y0 + 2, y1 - 2))
                if getattr(self, "_sb_cap_b", None) is not None:
                    sb.coords(self._sb_cap_b, 1, max(y0, y1 - 4), self._sb_w - 1, y1)
        except Exception:
            pass

    def _clamp_scrollregion(self) -> None:
        try:
            bbox = self.canvas.bbox("all")
            if bbox:
                self.canvas.configure(scrollregion=(0, 0, max(POPOVER_WIDTH - 2 - 8, int(bbox[2])), max(1, int(bbox[3]))))
            self._update_popover_scrollbar()
        except Exception:
            pass

    def _on_body_configure(self, _event: tk.Event) -> None:
        # Never resize the visible popover on configure; scroll inside the capped viewport
        self._clamp_scrollregion()
        self._update_popover_scrollbar()

    def _pointer_inside_widget(self, widget: tk.Widget | None, event: tk.Event) -> bool:
        if widget is None:
            return False
        try:
            if not widget.winfo_exists():
                return False
            rx, ry = widget.winfo_rootx(), widget.winfo_rooty()
            rw, rh = widget.winfo_width(), widget.winfo_height()
            return rx <= event.x_root <= rx + rw and ry <= event.y_root <= ry + rh
        except Exception:
            return False

    @staticmethod
    def _safe_int(val: object, default: int = 0) -> int:
        if val is None or isinstance(val, bool):
            return default
        try:
            return int(val)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            try:
                return int(float(val))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return default

    def _on_wheel_win32(self, delta: int, px: int, py: int, t_ms: int) -> None:
        if not self.is_visible() or self._destroyed:
            return
        units = -3 if delta > 0 else (3 if delta < 0 else 0)
        if units == 0:
            return
        ev_key = (int(t_ms) // 15, int(delta))
        if ev_key == self._last_wheel_key:
            return
        self._last_wheel_key = ev_key
        if not self._cursor_targets_flyout(px, py):
            return
        bbox = self.canvas.bbox("all")
        if bbox and (bbox[3] - bbox[1]) > self.canvas.winfo_height():
            self.canvas.yview_scroll(units, "units")
            self._update_popover_scrollbar()

    def _cursor_targets_flyout(self, px: int, py: int) -> bool:
        if sys.platform != "win32":
            return True
        if px < 0 or py < 0:
            try:
                pt = ctypes.wintypes.POINT()
                if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                    px, py = int(pt.x), int(pt.y)
            except Exception:
                return False
        rc = ctypes.wintypes.RECT()
        if self._sync_dialog is not None and self._sync_dialog.winfo_exists() and self._sync_dialog.winfo_viewable():
            try:
                dwid = int(self._sync_dialog.winfo_id())
                dhwnd = int(ctypes.windll.user32.GetAncestor(dwid, GA_ROOT) or dwid)
                if dhwnd and ctypes.windll.user32.GetWindowRect(ctypes.wintypes.HWND(dhwnd), ctypes.byref(rc)):
                    if rc.left <= px <= rc.right and rc.top <= py <= rc.bottom:
                        return False
            except Exception:
                pass
        sw_win = getattr(self, "_external_settings_win", None)
        if sw_win is not None:
            try:
                if sw_win.winfo_exists() and sw_win.winfo_viewable():
                    swid = int(sw_win.winfo_id())
                    shwnd = int(ctypes.windll.user32.GetAncestor(swid, GA_ROOT) or swid)
                    if shwnd and ctypes.windll.user32.GetWindowRect(ctypes.wintypes.HWND(shwnd), ctypes.byref(rc)):
                        if rc.left <= px <= rc.right and rc.top <= py <= rc.bottom:
                            return False
            except Exception:
                pass
        my_hwnd = self.get_hwnd()
        if my_hwnd and ctypes.windll.user32.GetWindowRect(ctypes.wintypes.HWND(my_hwnd), ctypes.byref(rc)):
            return bool(rc.left <= px <= rc.right and rc.top <= py <= rc.bottom)
        return True

    def _on_mousewheel(self, event: tk.Event) -> None:
        if not self.is_visible() or self._destroyed:
            return
        try:
            ev_t = self._safe_int(getattr(event, "time", 0), 0)
            ev_s = self._safe_int(getattr(event, "serial", 0), 0)
            ev_key = (ev_t, ev_s)
            if ev_key != (0, 0) and ev_key == self._last_wheel_key:
                return
            self._last_wheel_key = ev_key

            px = self._safe_int(getattr(event, "x_root", -1), -1)
            py = self._safe_int(getattr(event, "y_root", -1), -1)
            if not self._cursor_targets_flyout(px, py):
                return

            num = self._safe_int(getattr(event, "num", 0), 0)
            delta = self._safe_int(getattr(event, "delta", 0), 0)
            units = -3 if (num == 4 or delta > 0) else (3 if (num == 5 or delta < 0) else 0)
            if units == 0:
                return
            if self._settings_open and self._pointer_inside_widget(self._prov_canvas, event):
                if self._prov_canvas is not None:
                    bbox = self._prov_canvas.bbox("all")
                    if bbox and (bbox[3] - bbox[1]) > self._prov_canvas.winfo_height():
                        self._prov_canvas.yview_scroll(units, "units")
                return
            bbox = self.canvas.bbox("all")
            if not bbox:
                return
            if (bbox[3] - bbox[1]) > self.canvas.winfo_height():
                self.canvas.yview_scroll(units, "units")
                self._update_popover_scrollbar()
        except Exception:
            pass

    def is_visible(self) -> bool:
        try:
            return bool(not self._hiding and self.win.winfo_viewable())
        except Exception:
            return False

    def show(self) -> None:
        self._last_shown_at = time.monotonic()
        was_hiding = bool(self._hiding)
        self._hiding = False
        if self._win_anim_cancel is not None:
            try:
                self._win_anim_cancel()
            except Exception:
                pass
            self._win_anim_cancel = None
        was_visible = self.is_visible()
        real_glass = (self._palette.bar_theme == "glass" and self._palette.glass_backdrop != "solid")
        # Real Win11 glass and solid modes require alpha=1.0 so LWA_ALPHA never washes out DWM or bleeds solid
        target_alpha = 1.0 if (real_glass or self._palette.bar_theme != "transparent") else max(0.98, float(self._palette.popover_alpha))
        start_alpha = 0.0
        if was_hiding:
            try:
                start_alpha = max(0.0, min(target_alpha, float(self.win.attributes("-alpha"))))
            except Exception:
                start_alpha = 0.0
        self._sync_control_bar_visibility()
        self._render_segmented_header()
        self._render_control_bars()
        self._render_footer_buttons()
        self._reposition(allow_resize=True)
        if not was_visible:
            geom = self._last_geometry_tuple
            plate = getattr(self, "_backdrop_plate", None)
            plate_active = bool(plate is not None and plate._active)
            plate_win = getattr(plate, "win", None)
            try:
                self.win.attributes("-alpha", start_alpha)
                if plate_active and plate_win is not None and plate_win.winfo_exists():
                    plate_win.attributes("-alpha", start_alpha)
            except Exception:
                pass
            if geom is not None and not was_hiding:
                _pw, _ph, gx, gy = geom
                try:
                    self.win.geometry(f"+{gx}+{gy + 6}")
                except Exception:
                    pass
            self.win.update_idletasks()
            self.win.deiconify()
            try:
                wid = self.win.winfo_id()
                hwnd = ctypes.windll.user32.GetAncestor(wid, GA_ROOT) or wid
                ctypes.windll.user32.SetWindowPos(
                    hwnd,
                    HWND_TOPMOST,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
                )
                ctypes.windll.dwmapi.DwmFlush()
            except Exception:
                self.win.lift()
            self._sync_backdrop_plate(visible=True, fade_in=True)
            if self._reveal_job is not None:
                try:
                    self.win.after_cancel(self._reveal_job)
                except Exception:
                    pass
                self._reveal_job = None

            def _start_flyout_reveal() -> None:
                self._reveal_job = None
                if self._destroyed or self._hiding or not self.is_visible():
                    return
                if geom is not None and not was_hiding:
                    _pw, _ph, gx, gy = geom
                    self._win_anim_cancel = animate_window_alpha(
                        self.win, start_alpha, target_alpha, duration_ms=140, start_y=gy + 6, end_y=gy, x=gx,
                        companion=(plate_win if plate_active else None),
                    )
                else:
                    self._win_anim_cancel = animate_window_alpha(
                        self.win, start_alpha, target_alpha, duration_ms=110,
                        companion=(plate_win if plate_active else None),
                    )

            try:
                self._reveal_job = self.win.after(16, _start_flyout_reveal)
            except Exception:
                _start_flyout_reveal()
        else:
            try:
                self.win.attributes("-alpha", target_alpha)
            except Exception:
                pass
            try:
                wid = self.win.winfo_id()
                hwnd = ctypes.windll.user32.GetAncestor(wid, GA_ROOT) or wid
                ctypes.windll.user32.SetWindowPos(
                    hwnd,
                    HWND_TOPMOST,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
                )
            except Exception:
                self.win.lift()
            self._sync_backdrop_plate(visible=True)
        self.win.focus_force()
        if self._on_visibility_changed:
            self._on_visibility_changed(True)

    def hide(self, immediate: bool = False) -> None:
        if self._reveal_job is not None:
            try:
                self.win.after_cancel(self._reveal_job)
            except Exception:
                pass
            self._reveal_job = None
        if self._win_anim_cancel is not None:
            try:
                self._win_anim_cancel()
            except Exception:
                pass
            self._win_anim_cancel = None
        if self._focus_out_job:
            try:
                self.win.after_cancel(self._focus_out_job)
            except Exception:
                pass
            self._focus_out_job = None

        def _finish_hide() -> None:
            if hasattr(self, "_backdrop_plate") and self._backdrop_plate is not None:
                self._backdrop_plate.hide()
            if not self._destroyed:
                self.win.withdraw()
            if self._settings_open:
                self._commit_text_fields_if_open()
                self._settings_open = False
                self._render_segmented_header()
                self._render_footer_buttons()
                self._render_body()
            self._hiding = False
            if self._on_visibility_changed:
                self._on_visibility_changed(False)

        if immediate or not self.is_visible():
            _finish_hide()
            return

        self._hiding = True
        try:
            cur_alpha = float(self.win.attributes("-alpha"))
        except Exception:
            _real_glass = (self._palette.bar_theme == "glass" and self._palette.glass_backdrop != "solid")
            cur_alpha = 1.0 if (_real_glass or self._palette.bar_theme != "transparent") else max(0.98, float(self._palette.popover_alpha))
        plate_win_h = getattr(getattr(self, "_backdrop_plate", None), "win", None)
        self._win_anim_cancel = animate_window_alpha(
            self.win,
            cur_alpha,
            0.0,
            duration_ms=100,
            companion=plate_win_h,
            on_complete=lambda: _finish_hide() if self._hiding else None,
        )

    def toggle(self) -> None:
        if self.is_visible():
            self._focused_slot_key = None
            self.hide()
        else:
            self.show()

    def toggle_for_slot(self, row_key: str) -> None:
        """Open popup on clicked provider slot, or close if same slot is clicked again."""
        if self.is_visible() and self._focused_slot_key == row_key:
            self._focused_slot_key = None
            self.hide()
            return
        self._focused_slot_key = row_key
        self._settings_open = False
        if self.config.active_tab == "usage":
            self.config.active_tab = "priority"
            self.config.display_mode = "limit"
        self._render_segmented_header()
        self._render_body()
        self.show()

    def _handle_focus_out(self, _event: tk.Event) -> None:
        if self._pop_drag_active or self.config.pinned or self._suspend_autohide:
            return
        if (time.monotonic() - self._last_shown_at) < 0.25:
            return
        if self._focus_out_job:
            try:
                self.win.after_cancel(self._focus_out_job)
            except Exception:
                pass
        self._focus_out_job = self.win.after(140, self._check_focus_and_hide)

    def _check_focus_and_hide(self) -> None:
        self._focus_out_job = None
        if self._pop_drag_active or self.config.pinned or self._suspend_autohide:
            return
        try:
            focused = self.win.focus_get()
            plate_win = getattr(getattr(self, "_backdrop_plate", None), "win", None)
            if focused is None:
                self.hide()
            elif plate_win is not None and focused.winfo_toplevel() is plate_win:
                return
        except Exception:
            self.hide()

    def _sample_cursor_or(self, x_root: int, y_root: int) -> tuple[int, int]:
        if sys.platform == "win32":
            try:
                user32 = ctypes.windll.user32
                if user32.GetAsyncKeyState(0x01) & 0x8000:
                    pt = ctypes.wintypes.POINT()
                    if user32.GetCursorPos(ctypes.byref(pt)):
                        return (int(pt.x), int(pt.y))
            except Exception:
                pass
        return (int(x_root), int(y_root))

    def _flush_top_drag_xy(self, x_root: int, y_root: int) -> None:
        self._pop_drag_pending_xy = None
        self._pop_drag_last_flush = time.monotonic()
        if not self._pop_drag_active:
            return
        dx = int(x_root) - self._pop_drag_sx
        dy = int(y_root) - self._pop_drag_sy
        if abs(dx) > 3 or abs(dy) > 3:
            self._pop_drag_moved = True
        w_left, w_top, w_right, w_bottom = self._get_work_area()
        wh = max(200, int(self.win.winfo_height() or 360))
        nx = max(w_left + 10, min(w_right - POPOVER_WIDTH - 10, self._pop_drag_wx + dx))
        ny = max(w_top + 10, min(w_bottom - wh - 10, self._pop_drag_wy + dy))
        self.config.popup_drag_pos = [nx, ny]
        if self._last_geometry_tuple is not None:
            pw, ph, _ox, _oy = self._last_geometry_tuple
            self._last_geometry_tuple = (pw, ph, nx, ny)
        if sys.platform == "win32":
            try:
                wid = int(self.win.winfo_id())
                hwnd = int(ctypes.windll.user32.GetAncestor(wid, GA_ROOT) or wid)
                if hwnd:
                    plate = getattr(self, "_backdrop_plate", None)
                    if plate is not None and plate.move_with_front(hwnd, nx, ny):
                        return
                    ctypes.windll.user32.SetWindowPos(
                        ctypes.wintypes.HWND(hwnd),
                        0,
                        nx,
                        ny,
                        0,
                        0,
                        SWP_NOSIZE | 0x0004 | SWP_NOACTIVATE,
                    )
                    return
            except Exception:
                pass
        self.win.geometry(f"+{nx}+{ny}")
        self._sync_backdrop_plate(visible=True)

    def _on_top_drag_press_xy(self, x_root: int, y_root: int) -> None:
        sx, sy = self._sample_cursor_or(x_root, y_root)
        self._pop_drag_active = True
        self._pop_drag_moved = False
        self._pop_drag_last_flush = 0.0
        self._pop_drag_pending_xy = None
        self._pop_drag_sx = sx
        self._pop_drag_sy = sy
        if sys.platform == "win32":
            try:
                rc = ctypes.wintypes.RECT()
                wid = int(self.win.winfo_id())
                hwnd = int(ctypes.windll.user32.GetAncestor(wid, GA_ROOT) or wid)
                if hwnd and ctypes.windll.user32.GetWindowRect(ctypes.wintypes.HWND(hwnd), ctypes.byref(rc)):
                    self._pop_drag_wx = int(rc.left)
                    self._pop_drag_wy = int(rc.top)
                    return
            except Exception:
                pass
        self._pop_drag_wx = int(self.win.winfo_x())
        self._pop_drag_wy = int(self.win.winfo_y())

    def _scheduled_top_drag_flush(self) -> None:
        self._pop_drag_pending_job = None
        pt = self._pop_drag_pending_xy
        if not self._pop_drag_active or pt is None:
            self._pop_drag_pending_xy = None
            return
        lx, ly = self._sample_cursor_or(pt[0], pt[1])
        self._flush_top_drag_xy(lx, ly)

    def _on_top_drag_motion_xy(self, x_root: int, y_root: int) -> None:
        if not self._pop_drag_active:
            return
        lx, ly = self._sample_cursor_or(x_root, y_root)
        if not self._pop_drag_moved:
            if abs(int(lx) - self._pop_drag_sx) <= 4 and abs(int(ly) - self._pop_drag_sy) <= 4:
                return
            self._pop_drag_moved = True
            plate = getattr(self, "_backdrop_plate", None)
            if plate is not None:
                plate.begin_drag()
        now = time.monotonic()
        if self._pop_drag_last_flush == 0.0 or (now - self._pop_drag_last_flush) >= 0.008:
            if self._pop_drag_pending_job is not None:
                try:
                    self.win.after_cancel(self._pop_drag_pending_job)
                except Exception:
                    pass
                self._pop_drag_pending_job = None
            self._flush_top_drag_xy(lx, ly)
            return
        self._pop_drag_pending_xy = (lx, ly)
        if self._pop_drag_pending_job is None:
            try:
                self._pop_drag_pending_job = self.win.after(8, self._scheduled_top_drag_flush)
            except Exception:
                self._flush_top_drag_xy(lx, ly)

    def _on_top_drag_release_xy(self, _x_root: int = 0, _y_root: int = 0) -> None:
        if self._pop_drag_pending_job is not None:
            try:
                self.win.after_cancel(self._pop_drag_pending_job)
            except Exception:
                pass
            self._pop_drag_pending_job = None
        pt = self._pop_drag_pending_xy
        if self._pop_drag_active and pt is not None:
            self._flush_top_drag_xy(pt[0], pt[1])
        self._pop_drag_pending_xy = None
        plate = getattr(self, "_backdrop_plate", None)
        if plate is not None:
            plate.end_drag()
        if not self._pop_drag_active:
            return
        was_moved = self._pop_drag_moved
        self._pop_drag_active = False
        self._pop_drag_moved = False
        if was_moved and self.config.popup_drag_pos is not None:
            try:
                from config import CONFIG_PATH
                if CONFIG_PATH.exists():
                    self.config.save_config_section("popup_drag_pos", list(self.config.popup_drag_pos))
            except Exception:
                pass

    def _on_top_drag_press(self, event: tk.Event) -> None:
        self._on_top_drag_press_xy(int(getattr(event, "x_root", 0)), int(getattr(event, "y_root", 0)))

    def _on_top_drag_motion(self, event: tk.Event) -> None:
        self._on_top_drag_motion_xy(int(getattr(event, "x_root", 0)), int(getattr(event, "y_root", 0)))

    def _on_top_drag_release(self, event: tk.Event) -> None:
        self._on_top_drag_release_xy(int(getattr(event, "x_root", 0)), int(getattr(event, "y_root", 0)))

    def _on_top_drag_reset(self, _event: tk.Event | None = None) -> None:
        self.config.popup_drag_pos = None
        try:
            from config import CONFIG_PATH
            if CONFIG_PATH.exists():
                self.config.save_config_section("popup_drag_pos", None)
        except Exception:
            pass
        self._reposition(allow_resize=True)

    def _get_work_area(self) -> tuple[int, int, int, int]:
        rect = ctypes.wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))

    def _reposition(self, allow_resize: bool = True) -> None:
        if self.is_visible() and not allow_resize:
            self._clamp_scrollregion()
            self._update_popover_scrollbar()
            return
        self.outer.update_idletasks()
        self.body_frame.update_idletasks()
        w_left, w_top, w_right, w_bottom = self._get_work_area()
        a_left, a_top, a_right, a_bottom = self._get_anchor_rect()

        max_win_h = min(POPOVER_MAX_HEIGHT, max(360, (w_bottom - w_top) - 48))
        content_h = self.body_frame.winfo_reqheight()
        top_h = max(52, self.top_bar.winfo_reqheight())
        ctrl_h = 0
        foot_h = max(48, self.footer.winfo_height() if self.footer.winfo_height() > 1 else self.footer.winfo_reqheight())
        chrome_h = max(104, top_h + ctrl_h + foot_h + 6)
        desired_h = content_h + chrome_h
        final_h = min(desired_h, max_win_h)
        canvas_h = max(160, final_h - chrome_h)

        self.canvas.configure(height=canvas_h)
        self._clamp_scrollregion()
        self._update_popover_scrollbar()

        if (
            self.config.pinned
            and self.config.popup_draggable
            and isinstance(self.config.popup_drag_pos, (list, tuple))
            and len(self.config.popup_drag_pos) == 2
        ):
            x = int(self.config.popup_drag_pos[0])
            y = int(self.config.popup_drag_pos[1])
        else:
            dock = str(
                (self._get_anchor_mode() if self._get_anchor_mode is not None else getattr(self.config, "pill_dock_mode", "taskbar"))
                or "taskbar"
            ).strip().lower()
            if dock == "top":
                x = a_right - POPOVER_WIDTH
                y = a_bottom + 10
            elif dock == "left":
                x = a_right + 10
                y = (a_top + a_bottom - final_h) // 2
            elif dock == "right":
                x = a_left - POPOVER_WIDTH - 10
                y = (a_top + a_bottom - final_h) // 2
            elif dock == "bubble":
                bedge = str(getattr(self.config, "bubble_dock_edge", "right") or "right").strip().lower()
                b_cy = (a_top + a_bottom) // 2
                w_mid_x = (w_left + w_right) // 2
                w_mid_y = (w_top + w_bottom) // 2
                if bedge == "right":
                    x = a_left - POPOVER_WIDTH - 10
                    y = b_cy - final_h // 2
                elif bedge == "left":
                    x = a_right + 10
                    y = b_cy - final_h // 2
                elif bedge == "top":
                    x = a_right - POPOVER_WIDTH
                    y = a_bottom + 10
                else:
                    b_cx = (a_left + a_right) // 2
                    if b_cx <= w_mid_x and (a_right + 10 + POPOVER_WIDTH) <= (w_right - 10):
                        x = a_right + 10
                    else:
                        x = a_left - POPOVER_WIDTH - 10
                    y = a_top if b_cy <= w_mid_y else (a_bottom - final_h)
            else:
                x = a_right - POPOVER_WIDTH
                y = min(a_top, w_bottom) - final_h - 10

        x = max(w_left + 10, min(w_right - POPOVER_WIDTH - 10, x))
        y = max(w_top + 10, min(w_bottom - final_h - 10, y))

        if self._win_anim_cancel is not None:
            try:
                self._win_anim_cancel()
            except Exception:
                pass
            self._win_anim_cancel = None

        geom_tuple = (POPOVER_WIDTH, final_h, x, y)
        live_drift = False
        if self.win.winfo_viewable():
            try:
                live_tuple = (
                    int(self.win.winfo_width()),
                    int(self.win.winfo_height()),
                    int(self.win.winfo_x()),
                    int(self.win.winfo_y()),
                )
                live_drift = (live_tuple != geom_tuple)
            except Exception:
                live_drift = False
        if geom_tuple != self._last_geometry_tuple or live_drift:
            self._last_geometry_tuple = geom_tuple
            self.win.geometry(f"{POPOVER_WIDTH}x{final_h}+{x}+{y}")
        if self.is_visible():
            self._sync_backdrop_plate(visible=True)

    def update_report(self, report: AggregatedReport) -> None:
        self._report = report
        self._is_loading = False
        self._last_sync_at = time.monotonic()
        self._update_footer_status_style()
        self._render_footer_buttons()
        if not self._settings_open:
            self._render_body(preserve_scroll=True)

    def _clear_body(self) -> None:
        self._prov_canvas = None
        self._prov_list_frame = None
        self._inline_range_label = None
        self._inline_range_photo = None
        self._glass_click_targets.clear()
        self._glass_btn_targets.clear()
        for child in list(self.body_frame.winfo_children()):
            child.destroy()
        self._photos.clear()

    def _render_body(self, preserve_scroll: bool = False) -> None:
        if self._body_slide_cancel is not None:
            try:
                self._body_slide_cancel()
            except Exception:
                pass
            self._body_slide_cancel = None
        saved_y = 0.0
        if preserve_scroll:
            try:
                saved_y = float(self.canvas.yview()[0])
            except Exception:
                saved_y = 0.0
        do_anim = bool(self._pending_body_animate and self.is_visible() and not preserve_scroll)
        self._pending_body_animate = False
        with win32_freeze_redraw(self.scroll_container):
            self._clear_body()
            self._sync_control_bar_visibility()
            self._render_control_bars()
            if self._settings_open:
                self._render_settings_view()
            elif self.config.active_tab in ("usage", "all", "30d", "lifetime"):
                self._render_all_usage_view()
            else:
                self._render_priority_view()
            try:
                self.canvas.coords(self._body_window_id, 0, 0)
            except Exception:
                pass
            self._clamp_scrollregion()
            try:
                self.canvas.yview_moveto(saved_y if preserve_scroll else 0.0)
            except Exception:
                pass
            self._update_popover_scrollbar()
        self._reposition(allow_resize=not preserve_scroll)
        if do_anim:
            def _finish_body_slide() -> None:
                if self.canvas.winfo_exists():
                    self.canvas.coords(self._body_window_id, 0, 0)
                    self._clamp_scrollregion()

            self._body_slide_cancel = animate_fade_slide(
                self.body_frame,
                mode="in",
                duration_ms=140,
                slide_px=6,
                on_frame=lambda _p, dy: self.canvas.coords(self._body_window_id, 0, dy) if self.canvas.winfo_exists() else None,
                on_complete=_finish_body_slide,
            )

    # PRIORITY / LIMIT VIEW
    def _collect_priority_items(
        self,
    ) -> tuple[list[_PriorityItem], list[_PriorityItem], list[_PriorityItem], list[_PriorityItem]]:
        if not self._report or not self._report.agents:
            return [], [], [], []

        pinned_set = set(self.config.pinned_bar_providers)
        is_limit_tab = self.config.active_tab == "limit"
        rng = self.config.time_range
        items: list[_PriorityItem] = []

        for snap in self._report.agents:
            r_tok, r_unc, r_cr, r_lbl = snapshot_range_metrics(snap, rng)
            has_claude_pro = snap.agent_id == "claude" and (
                snap.claude_pro_5h_state in ("synced", "stale", "reset")
                or snap.claude_pro_7d_state in ("synced", "stale", "reset")
            )
            used_or_active = (
                snap.is_active
                or r_tok > 0
                or snap.window_5h_tokens > 0
                or snap.window_7d_tokens > 0
                or snap.today_tokens > 0
                or snap.all_time_tokens > 0
                or snap.has_logs
                or has_claude_pro
            )
            if not used_or_active:
                continue

            is_pin = snap.agent_id in pinned_set
            local_llm = is_local_llm(snap.agent_id)
            if local_llm:
                cost_val = snap.all_time_cost_usd if rng == "all" else snap.estimated_cost_usd
                if r_tok <= 0:
                    m_sub = f"No {r_lbl} usage" if snap.all_time_tokens > 0 else "Ready"
                elif snap.agent_id == "ollama" or cost_val < 0.005:
                    m_sub = "Local $0"
                else:
                    m_sub = format_cost(cost_val)
                items.append(
                    _PriorityItem(
                        snap=snap,
                        window_label=f"{r_lbl} Local",
                        left_percent=100.0,
                        reset_sec=None,
                        is_pinned=is_pin,
                        is_local_only=True,
                        is_live_quota=False,
                        metric_top=format_tokens(r_tok),
                        metric_sub=m_sub,
                    )
                )
                continue

            if snap.agent_id == "claude":
                if is_limit_tab:
                    pro_pct, pro_state, pro_age, pro_rsec = snapshot_claude_pro_limit(snap, rng)
                    if pro_state in ("synced", "stale") and pro_pct is not None:
                        pro_top = f"{pro_pct:.0f}% left"
                        pro_sub = f"Synced {_format_compact_age(pro_age)}"
                        pro_muted = (pro_state == "stale")
                        pro_ring = pro_pct
                        pro_is_live = True
                        pro_has_usage = True
                        pro_hint = snap.claude_pro_7d_sync_hint if rng == "7d" else snap.claude_pro_5h_sync_hint
                    elif pro_state == "reset":
                        pro_top = "\u2013"
                        pro_sub = "Reset · sync again"
                        pro_muted = True
                        pro_ring = 100.0
                        pro_is_live = False
                        pro_has_usage = False
                        pro_hint = True
                    elif pro_state == "unsupported":
                        pro_top = "\u2013"
                        pro_sub = "5h & 7d only"
                        pro_muted = True
                        pro_ring = 100.0
                        pro_is_live = False
                        pro_has_usage = False
                        pro_hint = False
                    else:
                        pro_top = "\u2013"
                        pro_sub = "Not synced"
                        pro_muted = True
                        pro_ring = 100.0
                        pro_is_live = False
                        pro_has_usage = False
                        pro_hint = True
                    items.append(
                        _PriorityItem(
                            snap=snap,
                            window_label=f"{r_lbl} Limit",
                            left_percent=pro_ring,
                            reset_sec=pro_rsec,
                            is_pinned=is_pin,
                            is_local_only=False,
                            is_live_quota=pro_is_live,
                            metric_top=pro_top,
                            metric_sub=pro_sub,
                            is_muted_value=pro_muted,
                            display_name_override="Claude Pro",
                            allow_active_section=False,
                            has_usage_override=pro_has_usage,
                            sync_hint_due=pro_hint,
                        )
                    )
                    proxy_top = format_tokens(r_tok) if r_tok > 0 else "0"
                    items.append(
                        _PriorityItem(
                            snap=snap,
                            window_label=f"{r_lbl} Proxy",
                            left_percent=100.0,
                            reset_sec=None,
                            is_pinned=is_pin,
                            is_local_only=False,
                            is_live_quota=False,
                            metric_top=proxy_top,
                            metric_sub="Local proxy",
                            is_muted_value=True,
                            display_name_override="Claude Code (proxy)",
                            allow_active_section=True,
                        )
                    )
                    continue

                proxy_top = format_tokens(r_tok) if r_tok > 0 else "0"
                if r_tok <= 0:
                    proxy_sub = f"No {r_lbl} usage" if snap.all_time_tokens > 0 else "Local proxy"
                else:
                    proxy_sub = "Local proxy"
                items.append(
                    _PriorityItem(
                        snap=snap,
                        window_label=f"{r_lbl} Usage",
                        left_percent=100.0,
                        reset_sec=None,
                        is_pinned=is_pin,
                        is_local_only=False,
                        is_live_quota=False,
                        metric_top=proxy_top,
                        metric_sub=proxy_sub,
                        display_name_override="Claude Code",
                        allow_active_section=True,
                    )
                )
                continue

            if is_limit_tab:
                pct, used_eff, budget, raw_toks, reset_sec, q_state, stale_age, l_lbl = snapshot_limit_detail(snap, rng)
                muted = False
                ring_pct = pct
                is_live_item = q_state != "cli_only"
                if q_state == "live":
                    m_top = f"{pct:.0f}% left"
                    m_sub = f"Live · {_format_compact_countdown(reset_sec)}" if reset_sec is not None else "Live"
                elif q_state == "stale":
                    m_top = f"{pct:.0f}% · {_format_compact_age(stale_age)}"
                    m_sub = "Stale"
                    muted = True
                elif q_state == "synced":
                    m_top = f"{pct:.0f}% left"
                    m_sub = f"Synced · {_format_compact_countdown(reset_sec)}" if reset_sec is not None else "Synced"
                elif q_state == "account_unknown":
                    m_top = "\u2013"
                    m_sub = "Est. · account unknown"
                    muted = True
                    ring_pct = 100.0
                elif q_state == "cli_only":
                    m_top = format_tokens(raw_toks) if raw_toks > 0 else "0"
                    m_sub = "Est. · CLI usage"
                    muted = True
                    ring_pct = 100.0
                else:
                    m_top = f"{pct:.0f}% left"
                    if snap.agent_id == "antigravity" and rng == "5h":
                        if snap.window_5h_block_end_ts is not None and snap.window_5h_reset_sec is not None:
                            m_sub = (
                                f"Est. · {format_tokens(used_eff)} / {format_tokens(budget)}"
                                f" · {_format_compact_countdown(snap.window_5h_reset_sec)}"
                            )
                        else:
                            m_sub = "Est. · Ready"
                    elif raw_toks > 0 or used_eff > 0:
                        prefix = "Est. (roll)" if (rng == "7d" and snap.window_7d_cycle_start_ts is None) else "Est."
                        m_sub = f"{prefix} · {format_tokens(used_eff)} / {format_tokens(budget)}"
                    else:
                        m_sub = "Est. · Ready"
                disp_override = (
                    f"{snap.display_name} · {snap.active_account_label}"
                    if (snap.agent_id == "antigravity" and snap.active_account_label)
                    else ""
                )
                items.append(
                    _PriorityItem(
                        snap=snap,
                        window_label=f"{l_lbl} Limit",
                        left_percent=ring_pct,
                        reset_sec=reset_sec,
                        is_pinned=is_pin,
                        is_local_only=False,
                        is_live_quota=is_live_item,
                        metric_top=m_top,
                        metric_sub=m_sub,
                        is_muted_value=muted,
                        display_name_override=disp_override,
                    )
                )
                continue

            w_lbl = f"{r_lbl} Usage"
            m_top = format_tokens(r_tok)
            if r_tok <= 0:
                m_sub = f"No {r_lbl} usage" if snap.all_time_tokens > 0 else "Ready"
            elif r_cr > 0:
                cache_pct = (r_cr / r_tok) * 100.0
                m_sub = f"{format_tokens(r_unc)} new · {cache_pct:.0f}% cache"
            else:
                m_sub = f"{format_tokens(r_unc or r_tok)} tokens"

            items.append(
                _PriorityItem(
                    snap=snap,
                    window_label=w_lbl,
                    left_percent=100.0,
                    reset_sec=None,
                    is_pinned=is_pin,
                    is_local_only=False,
                    is_live_quota=False,
                    metric_top=m_top,
                    metric_sub=m_sub,
                )
            )

        active_list: list[_PriorityItem] = []
        pinned_list: list[_PriorityItem] = []
        running_out: list[_PriorityItem] = []
        used_up: list[_PriorityItem] = []
        active_primary_placed: set[str] = set()

        for it in items:
            r_tok = snapshot_range_metrics(it.snap, rng)[0]
            can_active = it.snap.is_active and it.allow_active_section and it.snap.agent_id not in active_primary_placed
            if not it.is_live_quota:
                if can_active:
                    active_list.append(it)
                    active_primary_placed.add(it.snap.agent_id)
                elif (
                    it.is_pinned
                    or r_tok > 0
                    or it.snap.today_tokens > 0
                    or it.snap.window_5h_tokens > 0
                    or it.snap.window_7d_tokens > 0
                ):
                    pinned_list.append(it)
                continue

            has_win_usage = (
                it.has_usage_override
                if it.has_usage_override is not None
                else (snapshot_limit_metrics(it.snap, rng)[3] > 0)
            )
            if can_active:
                active_list.append(it)
                active_primary_placed.add(it.snap.agent_id)
                continue

            if it.left_percent <= 0.0 and has_win_usage:
                used_up.append(it)
            elif it.left_percent <= 30.0 and has_win_usage:
                running_out.append(it)
            elif it.is_pinned or has_win_usage:
                pinned_list.append(it)

        active_list.sort(
            key=lambda x: (0 if x.is_pinned else 1, -snapshot_range_metrics(x.snap, rng)[0], -x.snap.today_tokens, x.left_percent)
        )
        running_out.sort(key=lambda x: x.left_percent)
        pinned_list.sort(
            key=lambda x: (
                0 if (x.snap.is_active and x.allow_active_section) else 1,
                0 if x.display_name_override == "Claude Pro" else 1,
                -snapshot_range_metrics(x.snap, rng)[0],
                -x.snap.today_tokens,
                -x.snap.window_7d_tokens,
                x.left_percent,
            )
        )
        return active_list, pinned_list, running_out, used_up

    def _render_guided_empty_state(self, headline: str, detail: str) -> None:
        pal = self._palette
        cbg = self._card_surface_bg(pal)
        _, inner = self._make_rounded_panel(
            self.body_frame,
            fill=cbg,
            border=pal.border_outer,
            radius=RADIUS_PANEL,
            pad_x=14,
            pad_y=16,
            outer_pad_y=(8, 8),
        )
        tk.Label(
            inner,
            text=headline,
            bg=cbg,
            fg=pal.text_primary,
            font=("Segoe UI Semibold", 10),
        ).pack()
        tk.Label(
            inner,
            text=detail,
            bg=cbg,
            fg=pal.text_muted,
            font=("Segoe UI", 8),
            wraplength=280,
            justify="center",
        ).pack(pady=(4, 10))
        btn = self._make_action_button(
            inner,
            text="Open Provider Settings",
            width=168,
            height=28,
            command=self._open_provider_settings,
            fill=pal.accent,
            fg=pal.accent_fg,
            bold=True,
            hover_fill=pal.accent_hover,
            pressed_fill=pal.accent_pressed,
        )
        btn.pack()

    def _open_provider_settings(self) -> None:
        if self._on_open_settings is not None:
            self._on_open_settings("providers")
            return
        self._settings_tab = "providers"
        if not self._settings_open:
            self._toggle_settings()
        else:
            self._render_body()

    def _dot_hex_for_name(self, name: str) -> str:
        pal = self._palette
        return {
            "green": pal.status_live,
            "amber": pal.status_warn,
            "red": pal.status_crit,
        }.get(name, pal.status_used_up)

    def _render_smart_switch_banner(self) -> None:
        """Show conditional Smart Switch & Burn Runway banner ONLY when advice triggers."""
        advice = getattr(self._report, "smart_switch_advice", None) if self._report is not None else None
        if not isinstance(advice, dict):
            return
        src = str(advice.get("source_label") or "").strip()
        tgt = str(advice.get("target_label") or "").strip()
        if not src or not tgt:
            return
        rtxt = str(advice.get("runway_text") or "").strip()
        t_left = advice.get("target_left_pct")
        key = f"{src}|{tgt}|{rtxt}|{t_left}"
        if key == self._dismissed_switch_key:
            return

        pal = self._palette
        real_glass = (pal.bar_theme == "glass" and pal.glass_backdrop != "solid" and not is_high_contrast())
        banner_bg = self._card_surface_bg(pal) if real_glass else blend_hex(pal.bg_elevated, pal.status_warn, 0.08 if not pal.is_light else 0.07)
        banner_border = blend_hex(pal.border_outer, pal.status_warn, 0.55 if real_glass else 0.30)
        _, b_in = self._make_rounded_panel(
            self.body_frame,
            fill=banner_bg,
            border=banner_border,
            radius=RADIUS_PANEL,
            pad_x=10,
            pad_y=7,
            outer_pad_y=(2, 5),
        )
        top = tk.Frame(b_in, bg=banner_bg)
        top.pack(fill="x")
        tk.Label(
            top,
            text="Switch suggested",
            bg=banner_bg,
            fg=pal.status_warn,
            font=("Segoe UI Semibold", 8),
            anchor="w",
        ).pack(side="left")

        dismiss_lbl = tk.Label(
            top,
            text="×",
            bg=banner_bg,
            fg=pal.text_muted,
            font=("Segoe UI Semibold", 9),
            cursor="hand2",
            padx=4,
            takefocus=1,
        )
        dismiss_lbl.pack(side="right")

        def _dismiss(_e: tk.Event | None = None) -> None:
            self._dismissed_switch_key = key
            self._render_body()

        dismiss_lbl.bind("<Button-1>", _dismiss)
        dismiss_lbl.bind("<Return>", _dismiss)
        dismiss_lbl.bind("<space>", _dismiss)
        dismiss_lbl.bind("<Enter>", lambda _e: dismiss_lbl.configure(fg=pal.text_primary))
        dismiss_lbl.bind("<Leave>", lambda _e: dismiss_lbl.configure(fg=pal.text_muted))
        _HoverTooltip(dismiss_lbl, lambda: "Dismiss suggestion", lambda: self._palette)

        def _copy_handoff() -> None:
            brief = format_handoff_brief(advice, self._report)
            try:
                self.win.clipboard_clear()
                self.win.clipboard_append(brief)
            except Exception:
                pass
            self.show_undo_toast("Handoff brief copied", on_undo=lambda: None, duration_ms=2600)

        copy_btn = self._make_action_button(
            top,
            text="Copy handoff",
            width=82,
            height=22,
            command=_copy_handoff,
            fill=pal.bg_pill,
            fg=pal.text_primary,
            border=pal.border_control,
        )
        copy_btn.pack(side="right", padx=(0, 6))
        _HoverTooltip(copy_btn, lambda: "Copy redacted session handoff brief", lambda: self._palette)

        left_part = f" ({float(t_left):.0f}% left)" if t_left is not None else ""
        msg = f"{src}: {rtxt}. Switch to {tgt}{left_part}." if rtxt else f"{src} is running low. Switch to {tgt}{left_part}."
        tk.Label(
            b_in,
            text=msg,
            bg=banner_bg,
            fg=pal.text_primary,
            font=("Segoe UI", 8),
            anchor="w",
            wraplength=296,
            justify="left",
        ).pack(fill="x", pady=(2, 0))

    def _bar_color_for_row(self, row: AccountQuotaRow, dot_name: str, headline: str, for_trend: bool = False) -> str:
        """Semantic emerald/amber/red for quota health bars; vendor hue reserved for trend strips."""
        pal = self._palette
        if headline == "\u2013" or dot_name == "grey":
            return pal.status_used_up
        if dot_name == "red":
            return pal.status_crit
        if dot_name == "amber":
            return pal.status_warn
        if not for_trend:
            return pal.status_healthy
        vendor_hex = str(row.accent_color or pal.status_live).strip()
        if not vendor_hex.startswith("#") or len(vendor_hex) != 7:
            return pal.status_live
        if pal.is_light:
            return blend_hex(vendor_hex, pal.text_primary, 0.14)
        return blend_hex(vendor_hex, pal.bg_elevated, 0.08)

    def _make_ag_sync_chip(self, parent: tk.Widget, row: AccountQuotaRow) -> tk.Label:
        _ = row
        pal = self._palette
        chip = self._make_action_button(
            parent,
            text="Sync",
            width=46,
            height=20,
            command=lambda: self._open_connect_hub(focus_provider="antigravity", expand_manual=True),
            fill=pal.bg_pill,
            fg=pal.accent,
            border=pal.border_outer,
            bold=True,
        )
        _HoverTooltip(chip, lambda: "Calibrate Antigravity % from Settings > Models", lambda: self._palette)
        return chip

    def _is_idle_limit_row(self, row: AccountQuotaRow, win: WindowQuotaState) -> bool:
        return (
            win.state in ("est", "live", "synced")
            and win.used_percent is not None
            and float(win.used_percent) <= 0.1
            and not row.is_working
            and not win.sync_hint_due
            and row.pool_kind != "pool"
            and not win.best_room_label
            and not (row.pool_kind == "gemini" and bool(row.model_shares))
        )

    def _is_urgent_runway(self, row: AccountQuotaRow, win: WindowQuotaState) -> bool:
        rsec = getattr(row, "runway_sec", None)
        if not row.runway_text or rsec is None or win.used_percent is None:
            return False
        if float(win.used_percent) < 15.0:
            return False
        if win.reset_sec is not None and float(rsec) >= float(win.reset_sec):
            return False
        return True

    def _make_connect_hint_chip(self, parent: tk.Widget, row: AccountQuotaRow, win: WindowQuotaState) -> tk.Label:
        pal = self._palette
        hint_txt = "Connect" if win.state == "unsynced" else "Sync?"
        return self._make_action_button(
            parent,
            text=hint_txt,
            width=58 if hint_txt == "Connect" else 48,
            height=20,
            command=lambda aid=row.account_id: self._open_connect_hub(focus_provider="claude_pro", account_id=aid),
            fill=pal.bg_pill,
            fg=pal.accent,
            border=pal.border_outer,
            bold=True,
        )

    def _render_row_header_left(
        self,
        hdr: tk.Frame,
        row: AccountQuotaRow,
        bg: str,
        max_name_chars: int = 22,
    ) -> None:
        pal = self._palette
        icon_prov = "antigravity" if row.provider == "antigravity" else ("claude" if row.provider.startswith("claude") else row.provider)
        ic_img = render_provider_icon(icon_prov, size=14, color=pal.text_primary)
        ic_ph = ImageTk.PhotoImage(ic_img)
        self._photos.append(ic_ph)
        tk.Label(hdr, image=ic_ph, bg=bg, bd=0).pack(side="left", padx=(0, 6))

        tk.Label(
            hdr,
            text=row.short_label,
            bg=pal.bg_pill,
            fg=pal.text_secondary,
            font=("Segoe UI Semibold", 7),
            padx=4,
            pady=1,
        ).pack(side="left", padx=(0, 5))

        name_txt = row.display_name
        if len(name_txt) > max_name_chars:
            name_txt = name_txt[: max(8, max_name_chars - 2)] + ".."
        tk.Label(
            hdr,
            text=name_txt,
            bg=bg,
            fg=pal.text_primary,
            font=("Segoe UI Semibold", 9),
            anchor="w",
        ).pack(side="left")

    def _render_limit_cards_view(self, force_range: str | None = None) -> None:
        pal = self._palette
        self._render_smart_switch_banner()
        rows = list(self._report.account_rows) if (self._report and self._report.account_rows) else []
        rng = force_range or self.config.time_range
        visible_rows = []
        for r in rows:
            if not r.show_in_popup:
                continue
            if self.config.hide_unconfigured_providers and r.status_word in ("Not signed in", "Not checked yet", "Not synced") and not r.is_active_account:
                continue
            visible_rows.append(r)

        if visible_rows:
            cbg = self._card_surface_bg(pal)
            _, surface = self._make_rounded_panel(
                self.body_frame,
                fill=cbg,
                border=pal.border_outer,
                radius=RADIUS_PANEL,
                pad_x=10,
                pad_y=3,
                outer_pad_y=(3, 4),
            )
            for idx, row in enumerate(visible_rows):
                if idx > 0:
                    tk.Frame(surface, bg=pal.border_divider, height=1).pack(fill="x")
                allowed_cards = set(
                    self.config.account_cards_primary if row.is_primary else self.config.account_cards_other
                )
                is_focused = (self._focused_slot_key == row.row_key)
                row_wrap = tk.Frame(surface, bg=cbg)
                row_wrap.pack(fill="x")
                tk.Frame(
                    row_wrap,
                    bg=pal.accent if is_focused else cbg,
                    width=2,
                ).pack(side="left", fill="y", padx=(0, 6))
                row_body = tk.Frame(row_wrap, bg=cbg, pady=7)
                row_body.pack(side="left", fill="x", expand=True)

                if rng == "30d":
                    self._render_limit_row_30d(row_body, row)
                elif rng == "all":
                    self._render_limit_row_all(row_body, row)
                else:
                    win = row.w7d if rng == "7d" else row.w5h
                    if rng in ("5h", "today") and "5h" not in allowed_cards and "7d" in allowed_cards:
                        win = row.w7d
                    elif rng == "7d" and "7d" not in allowed_cards and "5h" in allowed_cards:
                        win = row.w5h
                    self._render_limit_row_window(
                        row_body,
                        row,
                        win,
                        rng="7d" if win.window_key == "7d" else "5h",
                        show_models=("models" in allowed_cards),
                    )

        # Always keep Claude Code (proxy) raw-token row at the bottom (never multi-account, never %)
        if self._report and self._report.agents:
            cc_snap = next((a for a in self._report.agents if a.agent_id == "claude"), None)
            if cc_snap is not None:
                r_tok, _, _, r_lbl = snapshot_range_metrics(cc_snap, rng)
                self._render_section_header("Proxy & Local", top_pad=8 if visible_rows else 2)
                warm_txt = format_cache_warmth(getattr(cc_snap, "last_event_ts", 0.0))
                proxy_it = _PriorityItem(
                    snap=cc_snap,
                    window_label=f"{r_lbl} Proxy",
                    left_percent=100.0,
                    reset_sec=None,
                    is_pinned=True,
                    metric_top=format_tokens(r_tok) if r_tok > 0 else "0",
                    metric_sub=warm_txt or "Local proxy",
                    is_muted_value=True,
                    display_name_override="Claude Code",
                    allow_active_section=True,
                )
                self._render_priority_row(proxy_it)

    def _render_limit_row_window(
        self,
        parent: tk.Frame,
        row: AccountQuotaRow,
        win: WindowQuotaState,
        rng: str = "5h",
        show_models: bool = True,
    ) -> None:
        pal = self._palette
        bg = str(parent.cget("bg"))
        fmt = format_limit_card_metrics(row, win, self.config)
        dot_col = self._dot_hex_for_name(fmt["dot_color"])
        bar_col = self._bar_color_for_row(row, fmt["dot_color"], fmt["headline"])
        hero_col = (
            pal.text_muted
            if fmt["headline"] == "\u2013"
            else (dot_col if fmt["dot_color"] in ("amber", "red") else pal.text_primary)
        )

        # Collapse idle 100%-left rows to one calm single line
        if self._is_idle_limit_row(row, win):
            hdr = tk.Frame(parent, bg=bg)
            hdr.pack(fill="x", pady=1)
            self._render_row_header_left(hdr, row, bg, max_name_chars=24)
            idle_lbl = tk.Label(
                hdr,
                text=f"{fmt['headline']} · idle",
                bg=bg,
                fg=pal.text_muted,
                font=("Segoe UI", 8),
                anchor="e",
            )
            idle_lbl.pack(side="right")
            tip_lines = [p for p in (row.status_word, fmt["reset"], fmt["projection_unit"]) if p]
            if tip_lines:
                _HoverTooltip(idle_lbl, lambda t="\n".join(tip_lines): t, lambda: self._palette)
            return

        # Row 1: icon + badge + name + optional Limit reached / Sync / Connect chip + hero %
        hdr = tk.Frame(parent, bg=bg)
        hdr.pack(fill="x")
        self._render_row_header_left(hdr, row, bg, max_name_chars=22)
        is_hit_limit = (win.left_percent is not None and float(win.left_percent) <= 0.5 and fmt["headline"] != "\u2013")
        if is_hit_limit:
            lim_im = render_status_badge("Limit reached", tone="error", height=18, palette=pal, surface_bg=bg)
            lim_ph = ImageTk.PhotoImage(lim_im)
            self._photos.append(lim_ph)
            lim_lbl = tk.Label(hdr, image=lim_ph, bg=bg, bd=0)
            lim_lbl._action_text = "Limit reached"  # type: ignore[attr-defined]
            lim_lbl.pack(side="left", padx=(5, 0))
        if row.provider == "antigravity":
            self._make_ag_sync_chip(hdr, row).pack(side="left", padx=(5, 0))
        elif row.provider == "claude_pro" and (win.sync_hint_due or win.state == "unsynced"):
            self._make_connect_hint_chip(hdr, row, win).pack(side="left", padx=(5, 0))
        tk.Label(
            hdr,
            text=fmt["headline"],
            bg=bg,
            fg=hero_col,
            font=("Segoe UI Semibold", 10),
            anchor="e",
        ).pack(side="right")

        # Row 2: full-width slim progress bar with elapsed tick (empty muted track when unknown)
        bar_w = 292
        is_unknown_bar = (win.left_percent is None) or (fmt["headline"] == "\u2013")
        left_for_bar = 0.0 if is_unknown_bar else float(win.left_percent)  # type: ignore[arg-type]
        fill_used = (not is_unknown_bar) and (self.config.pill_unit == "used") and (win.used_percent is not None)
        bar_img = render_pill_progress(
            left_for_bar,
            width=bar_w,
            height=7,
            palette=pal,
            elapsed_frac=win.elapsed_frac,
            fill_used=fill_used,
            bar_color_override=bar_col,
        )
        bar_ph = ImageTk.PhotoImage(bar_img)
        self._photos.append(bar_ph)
        bar_lbl = tk.Label(parent, image=bar_ph, bg=bg, bd=0)
        bar_lbl.pack(anchor="w", pady=(5, 4))

        pace_tip = format_pace_tooltip(win.pace_delta_pct, win.elapsed_frac)
        proj_unit_tip = fmt.get("projection_unit") or ""
        full_tip = "\n".join(p for p in (pace_tip, proj_unit_tip) if p)
        if full_tip:
            _HoverTooltip(bar_lbl, lambda t=full_tip: t, lambda: self._palette)

        # Row 3: ONE calm meta line (reset left, urgent runway or pace right)
        m1 = tk.Frame(parent, bg=bg)
        m1.pack(fill="x")
        if fmt["reset"]:
            tk.Label(m1, text=fmt["reset"], bg=bg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="w").pack(side="left")

        if rng == "5h" and self._is_urgent_runway(row, win):
            r_lbl = tk.Label(
                m1,
                text=row.runway_text.replace(" at current burn", ""),
                bg=bg,
                fg=pal.status_crit if fmt["dot_color"] == "red" else pal.status_warn,
                font=("Segoe UI Semibold", 8),
                anchor="e",
            )
            r_lbl.pack(side="right")
            _HoverTooltip(r_lbl, lambda t=row.runway_text: f"15m burn estimate: {t}", lambda: self._palette)
        elif fmt["pace"]:
            pace_col = dot_col if fmt["dot_color"] in ("amber", "red") else pal.text_secondary
            p_lbl = tk.Label(m1, text=fmt["pace"], bg=bg, fg=pace_col, font=("Segoe UI", 8), anchor="e")
            p_lbl.pack(side="right")
            if full_tip:
                _HoverTooltip(p_lbl, lambda t=full_tip: t, lambda: self._palette)
        elif row.is_working:
            tk.Label(m1, text="Working", bg=bg, fg=pal.status_live, font=("Segoe UI Semibold", 7), anchor="e").pack(side="right")

        # 7d-only: matching 7-day trend sparkline (with noise floor) + capped Week vs usual
        if rng == "7d":
            spark_vals = list(getattr(row, "daily_sparkline", None) or [])
            has_real_spark = len(spark_vals) >= 2 and max(spark_vals) >= 10_000.0
            if has_real_spark or fmt["week_vs_usual"]:
                t_row = tk.Frame(parent, bg=bg)
                t_row.pack(fill="x", pady=(4, 0))
                if has_real_spark:
                    min_sc = max(10_000.0, float(win.budget or 0) * 0.02)
                    sp_img = render_sparkline(spark_vals, width=72, height=16, palette=pal, accent_color=bar_col, min_scale=min_sc)
                    sp_ph = ImageTk.PhotoImage(sp_img)
                    self._photos.append(sp_ph)
                    sp_l = tk.Label(t_row, image=sp_ph, bg=bg, bd=0)
                    sp_l.pack(side="left")
                    tk.Label(t_row, text="7d trend", bg=bg, fg=pal.text_muted, font=("Segoe UI", 7)).pack(side="left", padx=(5, 0))
                    _HoverTooltip(sp_l, lambda: "7-day daily effective token trend", lambda: self._palette)
                if fmt["week_vs_usual"]:
                    tk.Label(t_row, text=fmt["week_vs_usual"], bg=bg, fg=pal.text_muted, font=("Segoe UI", 7), anchor="e").pack(side="right")

        if win.best_room_label:
            tk.Label(
                parent,
                text=f"Most room: {win.best_room_label}",
                bg=bg,
                fg=pal.text_secondary,
                font=("Segoe UI", 7),
                anchor="w",
            ).pack(fill="x", pady=(3, 0))

        # Shortened non-clipping model share strip (full names in hover tooltip)
        if show_models and row.pool_kind == "gemini" and row.model_shares:
            parts = [f"{shorten_model_name(m)} {pct:.0f}%" for m, pct, _ in row.model_shares[:3]]
            mod_lbl = tk.Label(
                parent,
                text="Models: " + " · ".join(parts),
                bg=bg,
                fg=pal.text_muted,
                font=("Segoe UI", 7),
                anchor="w",
            )
            mod_lbl.pack(fill="x", pady=(3, 0))
            full_mod_tip = "\n".join(f"{m}: {pct:.1f}%" for m, pct, _ in row.model_shares[:6])
            _HoverTooltip(mod_lbl, lambda t=full_mod_tip: t, lambda: self._palette)

        if row.secondary_pool_note:
            tk.Label(
                parent,
                text=row.secondary_pool_note,
                bg=bg,
                fg=pal.text_muted,
                font=("Segoe UI", 7),
                anchor="w",
            ).pack(fill="x", pady=(2, 0))

    def _render_limit_row_30d(self, parent: tk.Frame, row: AccountQuotaRow) -> None:
        pal = self._palette
        bg = str(parent.cget("bg"))
        h = row.history_30d

        hdr = tk.Frame(parent, bg=bg)
        hdr.pack(fill="x")
        self._render_row_header_left(hdr, row, bg, max_name_chars=24)
        if not h.has_local_history:
            tk.Label(hdr, text="5h & 7d only", bg=bg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="e").pack(side="right")
            fmt7 = format_limit_card_metrics(row, row.w7d, self.config)
            sub_txt = f"No 30d cap · 7d: {fmt7['headline']}"
            if fmt7["reset"]:
                sub_txt += f" ({fmt7['reset'].split('·')[0].strip()})"
            sub_r = tk.Frame(parent, bg=bg)
            sub_r.pack(fill="x", pady=(3, 0))
            tk.Label(sub_r, text=sub_txt, bg=bg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="w").pack(side="left")
            if row.provider == "claude_pro" and row.w7d.state == "unsynced":
                self._make_connect_hint_chip(sub_r, row, row.w7d).pack(side="right")
            return

        right_txt = f"30d · {format_tokens(h.total_tokens)}"
        if h.est_api_cost_usd >= 1.0:
            right_txt += f" · ${h.est_api_cost_usd:,.0f}"
        tk.Label(hdr, text=right_txt, bg=bg, fg=pal.text_primary, font=("Segoe UI Semibold", 9), anchor="e").pack(side="right")

        bar_col = self._bar_color_for_row(row, "green", "ok", for_trend=True)
        strip_im = render_bar_strip(h.daily_eff, width=292, height=26, palette=pal, accent_color=bar_col)
        strip_ph = ImageTk.PhotoImage(strip_im)
        self._photos.append(strip_ph)
        strip_lbl = tk.Label(parent, image=strip_ph, bg=bg, bd=0)
        strip_lbl.pack(anchor="w", pady=(5, 1))
        tip = f"30d daily burn (today lit) · Streak: {h.streak_days}d · Est. API eq: ${h.est_api_cost_usd:,.0f}"
        _HoverTooltip(strip_lbl, lambda t=tip: t, lambda: self._palette)

        dates = tk.Frame(parent, bg=bg)
        dates.pack(fill="x")
        if h.start_label:
            tk.Label(dates, text=h.start_label, bg=bg, fg=pal.text_muted, font=("Segoe UI", 7), anchor="w").pack(side="left")
        if h.end_label:
            tk.Label(dates, text=h.end_label, bg=bg, fg=pal.text_muted, font=("Segoe UI", 7), anchor="e").pack(side="right")

        cyc_word = "cycle" if h.cycles_tracked == 1 else "cycles"
        kpi = f"{h.active_days}d active · {h.cycles_tracked} {cyc_word} · {h.near_limit_cycles} >=80% · Peak {h.peak_5h_pct:.0f}%"
        tk.Label(parent, text=kpi, bg=bg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").pack(fill="x", pady=(3, 0))

    def _render_limit_row_all(self, parent: tk.Frame, row: AccountQuotaRow) -> None:
        pal = self._palette
        bg = str(parent.cget("bg"))
        h = row.history_all

        hdr = tk.Frame(parent, bg=bg)
        hdr.pack(fill="x")
        self._render_row_header_left(hdr, row, bg, max_name_chars=24)
        if not h.has_local_history:
            tk.Label(hdr, text=row.status_word, bg=bg, fg=pal.text_muted, font=("Segoe UI", 7), anchor="e").pack(side="right")
            fmt5 = format_limit_card_metrics(row, row.w5h, self.config)
            fmt7 = format_limit_card_metrics(row, row.w7d, self.config)
            tk.Label(
                parent,
                text=f"No lifetime cap · 5h: {fmt5['headline']} · 7d: {fmt7['headline']}",
                bg=bg,
                fg=pal.text_muted,
                font=("Segoe UI", 8),
                anchor="w",
            ).pack(fill="x", pady=(3, 0))
            return

        tk.Label(
            hdr,
            text=f"All · {format_tokens(h.total_tokens)}",
            bg=bg,
            fg=pal.text_primary,
            font=("Segoe UI Semibold", 9),
            anchor="e",
        ).pack(side="right")

        # Calm 2x2 Lifetime Capacity Scorecard (token-monitor trends KPI style)
        grid = tk.Frame(parent, bg=bg)
        grid.pack(fill="x", pady=(5, 0))
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

        val_4 = f"${h.est_api_cost_usd:,.0f}" if h.est_api_cost_usd >= 1.0 else f"{h.active_days}d"
        lbl_4 = "Est. API eq" if h.est_api_cost_usd >= 1.0 else "Active days"
        cells = (
            (0, 0, "Cycles", str(h.cycles_tracked)),
            (0, 1, "Hit >=80%", str(h.near_limit_cycles)),
            (1, 0, "Peak 5h", f"{h.peak_5h_pct:.0f}%"),
            (1, 1, lbl_4, val_4),
        )
        for rr, cc, k_lbl, k_val in cells:
            cell = tk.Frame(grid, bg=bg)
            cell.grid(row=rr, column=cc, sticky="ew", padx=(0, 8) if cc == 0 else (8, 0), pady=1)
            tk.Label(cell, text=k_lbl, bg=bg, fg=pal.text_muted, font=("Segoe UI", 7), anchor="w").pack(side="left")
            tk.Label(cell, text=k_val, bg=bg, fg=pal.text_primary, font=("Segoe UI Semibold", 8), anchor="e").pack(side="right")

    def _render_overview_cards_view(self) -> None:
        pal = self._palette
        self._render_smart_switch_banner()
        rows = list(self._report.account_rows) if (self._report and self._report.account_rows) else []
        configured: list[AccountQuotaRow] = []
        unconfigured: list[tuple[str, str, Callable[[], None]]] = []

        for row in rows:
            if row.status_word in ("Not signed in", "Not checked yet", "Not synced") and not row.is_active_account and row.w5h.state == "unsynced":
                if row.unconfigured_fix:
                    cmd = (
                        (lambda aid=row.account_id: self._open_connect_hub(focus_provider="claude_pro", account_id=aid))
                        if row.provider == "claude_pro"
                        else self._open_provider_settings
                    )
                    unconfigured.append((row.display_name, row.unconfigured_fix, cmd))
                continue
            if row.w5h.state == "unsynced" and row.w7d.state == "unsynced" and row.unconfigured_fix:
                cmd = (
                    (lambda aid=row.account_id: self._open_connect_hub(focus_provider="claude_pro", account_id=aid))
                    if row.provider == "claude_pro"
                    else self._open_provider_settings
                )
                unconfigured.append((row.display_name, row.unconfigured_fix, cmd))
                continue
            if row.show_in_popup:
                configured.append(row)

        if configured:
            self._render_section_header("Quota Accounts")
            bg = self._card_surface_bg(pal)
            _, surface = self._make_rounded_panel(
                self.body_frame,
                fill=bg,
                border=pal.border_outer,
                radius=RADIUS_PANEL,
                pad_x=10,
                pad_y=3,
                outer_pad_y=(3, 4),
            )
            for idx, row in enumerate(configured):
                if idx > 0:
                    tk.Frame(surface, bg=pal.border_divider, height=1).pack(fill="x")
                is_focused = (self._focused_slot_key == row.row_key)
                row_wrap = tk.Frame(surface, bg=bg)
                row_wrap.pack(fill="x")
                tk.Frame(row_wrap, bg=pal.accent if is_focused else bg, width=2).pack(side="left", fill="y", padx=(0, 6))
                rwrap = tk.Frame(row_wrap, bg=bg, pady=6)
                rwrap.pack(side="left", fill="x", expand=True)

                hdr = tk.Frame(rwrap, bg=bg)
                hdr.pack(fill="x")
                hit_limit = any(
                    (w.left_percent is not None and float(w.left_percent) <= 0.5 and format_limit_card_metrics(row, w, self.config)["headline"] != "\u2013")
                    for w in (row.w5h, row.w7d)
                )
                show_ag_sync = row.provider == "antigravity" and (hit_limit or row.w5h.left_percent is None or row.w7d.left_percent is None)
                show_cl_conn = row.provider == "claude_pro" and (row.w5h.sync_hint_due or row.w5h.state == "unsynced")
                self._render_row_header_left(hdr, row, bg, max_name_chars=24)
                if show_ag_sync:
                    self._make_ag_sync_chip(hdr, row).pack(side="left", padx=(6, 0))
                elif show_cl_conn:
                    self._make_connect_hint_chip(hdr, row, row.w5h).pack(side="left", padx=(6, 0))

                both_idle = self._is_idle_limit_row(row, row.w5h) and self._is_idle_limit_row(row, row.w7d)
                if both_idle:
                    tk.Label(hdr, text="100% left · idle", bg=bg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="e").pack(side="right")
                    continue

                st_txt = "Working" if row.is_working else (row.status_word if row.is_active_account else "Inactive")
                st_col = pal.status_live if row.is_working else (pal.text_secondary if row.is_active_account else pal.text_muted)
                tk.Label(hdr, text=st_txt, bg=bg, fg=st_col, font=("Segoe UI", 7), anchor="e").pack(side="right")

                # 2-column side-by-side 5h | 7d meters
                meters = tk.Frame(rwrap, bg=bg)
                meters.pack(fill="x", pady=(4, 0))
                meters.columnconfigure(0, weight=1)
                meters.columnconfigure(1, weight=1)

                for col_idx, (lbl_w, w) in enumerate((("5h", row.w5h), ("7d", row.w7d))):
                    mcol = tk.Frame(meters, bg=bg)
                    mcol.grid(row=0, column=col_idx, sticky="ew", padx=(0, 6) if col_idx == 0 else (6, 0))
                    m_fmt = format_limit_card_metrics(row, w, self.config)
                    m_top = tk.Frame(mcol, bg=bg)
                    m_top.pack(fill="x")
                    tk.Label(m_top, text=lbl_w, bg=bg, fg=pal.text_muted, font=("Segoe UI Semibold", 7), anchor="w").pack(side="left")
                    tk.Label(
                        m_top,
                        text=m_fmt["headline"],
                        bg=bg,
                        fg=self._dot_hex_for_name(w.dot_color) if w.dot_color in ("amber", "red") else (pal.text_primary if m_fmt["headline"] != "\u2013" else pal.text_muted),
                        font=("Segoe UI Semibold", 8),
                        anchor="e",
                    ).pack(side="right")

                    bar_col = self._bar_color_for_row(row, w.dot_color, m_fmt["headline"])
                    is_unknown_bar = (w.left_percent is None) or (m_fmt["headline"] == "\u2013")
                    l_pct = 0.0 if is_unknown_bar else float(w.left_percent)  # type: ignore[arg-type]
                    f_used = (not is_unknown_bar) and (self.config.pill_unit == "used") and (w.used_percent is not None)
                    b_img = render_pill_progress(
                        l_pct,
                        width=136,
                        height=6,
                        palette=pal,
                        elapsed_frac=w.elapsed_frac,
                        fill_used=f_used,
                        bar_color_override=bar_col,
                    )
                    b_ph = ImageTk.PhotoImage(b_img)
                    self._photos.append(b_ph)
                    b_lbl = tk.Label(mcol, image=b_ph, bg=bg, bd=0)
                    b_lbl.pack(anchor="w", pady=(2, 1))
                    p_tip = "\n".join(p for p in (format_pace_tooltip(w.pace_delta_pct, w.elapsed_frac), m_fmt.get("projection_unit") or "") if p)
                    if p_tip:
                        _HoverTooltip(b_lbl, lambda t=p_tip: t, lambda: self._palette)

                    eta_s = (w.reset_display.split("·")[0].strip() if "·" in (w.reset_display or "") else (w.reset_display or ""))[:18]
                    w_hit = (w.left_percent is not None and float(w.left_percent) <= 0.5 and m_fmt["headline"] != "\u2013")
                    if eta_s or w_hit:
                        m_foot = tk.Frame(mcol, bg=bg)
                        m_foot.pack(fill="x")
                        if eta_s:
                            tk.Label(m_foot, text=eta_s, bg=bg, fg=pal.text_muted, font=("Segoe UI", 7), anchor="w").pack(side="left")
                        if w_hit:
                            lim_im = render_status_badge("Limit reached", tone="error", height=18, palette=pal, surface_bg=bg)
                            lim_ph = ImageTk.PhotoImage(lim_im)
                            self._photos.append(lim_ph)
                            lim_lbl = tk.Label(m_foot, image=lim_ph, bg=bg, bd=0)
                            lim_lbl._action_text = "Limit reached"  # type: ignore[attr-defined]
                            lim_lbl.pack(side="right")

                if self._is_urgent_runway(row, row.w5h):
                    tk.Label(
                        rwrap,
                        text=row.runway_text,
                        bg=bg,
                        fg=pal.status_crit if row.w5h.dot_color == "red" else pal.status_warn,
                        font=("Segoe UI", 7),
                        anchor="w",
                    ).pack(fill="x", pady=(2, 0))

                if row.w5h.best_room_label or row.w7d.best_room_label:
                    parts_mr = []
                    if row.w5h.best_room_label:
                        parts_mr.append(f"5h {row.w5h.best_room_label}")
                    if row.w7d.best_room_label:
                        parts_mr.append(f"7d {row.w7d.best_room_label}")
                    tk.Label(
                        rwrap,
                        text="Most room: " + " · ".join(parts_mr),
                        bg=bg,
                        fg=pal.text_secondary,
                        font=("Segoe UI", 7),
                        anchor="w",
                    ).pack(fill="x", pady=(2, 0))

                allowed_cards = set(
                    self.config.account_cards_primary if row.is_primary else self.config.account_cards_other
                )
                if self.config.time_range == "7d":
                    fmt7 = format_limit_card_metrics(row, row.w7d, self.config)
                    spark_vals = list(getattr(row, "daily_sparkline", None) or [])
                    has_real_spark = len(spark_vals) >= 2 and max(spark_vals) >= 10_000.0
                    if has_real_spark or fmt7["week_vs_usual"]:
                        t_row = tk.Frame(rwrap, bg=bg)
                        t_row.pack(fill="x", pady=(3, 0))
                        if has_real_spark:
                            min_sc = max(10_000.0, float(row.w7d.budget or 0) * 0.02)
                            b_col7 = self._bar_color_for_row(row, row.w7d.dot_color, fmt7["headline"])
                            sp_img = render_sparkline(spark_vals, width=72, height=16, palette=pal, accent_color=b_col7, min_scale=min_sc)
                            sp_ph = ImageTk.PhotoImage(sp_img)
                            self._photos.append(sp_ph)
                            sp_l = tk.Label(t_row, image=sp_ph, bg=bg, bd=0)
                            sp_l.pack(side="left")
                            tk.Label(t_row, text="7d trend", bg=bg, fg=pal.text_muted, font=("Segoe UI", 7)).pack(side="left", padx=(5, 0))
                            _HoverTooltip(sp_l, lambda: "7-day daily effective token trend", lambda: self._palette)
                        if fmt7["week_vs_usual"]:
                            tk.Label(t_row, text=fmt7["week_vs_usual"], bg=bg, fg=pal.text_muted, font=("Segoe UI", 7), anchor="e").pack(side="right")
                if "models" in allowed_cards and row.pool_kind == "gemini" and row.model_shares:
                    parts_m = [f"{shorten_model_name(m)} {pct:.0f}%" for m, pct, _ in row.model_shares[:3]]
                    mod_lbl = tk.Label(
                        rwrap,
                        text="Models: " + " · ".join(parts_m),
                        bg=bg,
                        fg=pal.text_muted,
                        font=("Segoe UI", 7),
                        anchor="w",
                    )
                    mod_lbl.pack(fill="x", pady=(2, 0))
                    full_models = "\n".join(f"{m}: {pct:.1f}%" for m, pct, _ in row.model_shares[:6])
                    _HoverTooltip(mod_lbl, lambda t=full_models: t, lambda: self._palette)

        # Always append Claude Code (proxy) card at bottom of 5h & 7d view
        if self._report and self._report.agents:
            cc_snap = next((a for a in self._report.agents if a.agent_id == "claude"), None)
            if cc_snap is not None:
                r_tok, _, _, r_lbl = snapshot_range_metrics(cc_snap, "5h")
                self._render_section_header("Proxy & Local", top_pad=8 if configured else 2)
                warm_txt = format_cache_warmth(getattr(cc_snap, "last_event_ts", 0.0))
                self._render_priority_row(
                    _PriorityItem(
                        snap=cc_snap,
                        window_label=f"{r_lbl} Proxy",
                        left_percent=100.0,
                        reset_sec=None,
                        is_pinned=True,
                        metric_top=format_tokens(r_tok) if r_tok > 0 else "0",
                        metric_sub=warm_txt or "Local proxy",
                        is_muted_value=True,
                        display_name_override="Claude Code",
                        allow_active_section=True,
                    )
                )

        if self._report and self._report.agents:
            ow = next((a for a in self._report.agents if a.agent_id == "openwebui"), None)
            if ow is not None and not self.config.openwebui_url and not ow.has_logs:
                unconfigured.append(("OpenWebUI", "Add OpenWebUI URL in Settings > Providers", self._open_provider_settings))

        if unconfigured:
            self._render_section_header("Setup Needed", top_pad=8 if configured else 2)
            u_bg = self._card_surface_bg(pal)
            for pname, fix_txt, cmd in unconfigured:
                _, ucard = self._make_rounded_panel(
                    self.body_frame,
                    fill=u_bg,
                    border=pal.border_divider,
                    radius=RADIUS_PANEL,
                    pad_x=9,
                    pad_y=6,
                    outer_pad_y=(2, 2),
                )
                row_u = tk.Frame(ucard, bg=u_bg, cursor="hand2")
                row_u.pack(fill="x")
                txt_u = tk.Frame(row_u, bg=u_bg, cursor="hand2")
                txt_u.pack(side="left", fill="x", expand=True)
                lbl_un = tk.Label(txt_u, text=pname, bg=u_bg, fg=pal.text_primary, font=("Segoe UI Semibold", 8), anchor="w", cursor="hand2")
                lbl_un.pack(anchor="w")
                lbl_uf = tk.Label(txt_u, text=fix_txt, bg=u_bg, fg=pal.accent, font=("Segoe UI", 7), anchor="w", wraplength=220, justify="left", cursor="hand2")
                lbl_uf.pack(anchor="w")
                extras_u: list[tk.Widget] = [txt_u, lbl_un, lbl_uf]
                if "claude" in pname.lower():
                    c_chip = tk.Label(
                        row_u,
                        text="Connect",
                        bg=pal.bg_pill,
                        fg=pal.accent,
                        font=("Segoe UI Semibold", 7),
                        padx=6,
                        pady=2,
                        cursor="hand2",
                    )
                    c_chip.pack(side="right", padx=(6, 0))
                    extras_u.append(c_chip)
                self._bind_interactive_row(row_u, extras_u, cmd, u_bg)

        if not configured and not unconfigured:
            self._render_guided_empty_state(
                "No active usage detected yet",
                "No session or daily token logs were found. Start a session in Antigravity, Claude Code, Ollama, or configure extra log folders.",
            )

    def _render_priority_view(self) -> None:
        if self._report and self._report.account_rows:
            if self.config.active_tab == "30d":
                self._render_limit_cards_view(force_range="30d")
            elif self.config.active_tab == "lifetime":
                self._render_limit_cards_view(force_range="all")
            elif self.config.active_tab == "limit" and self.config.time_range in ("30d", "all"):
                self._render_limit_cards_view(force_range=self.config.time_range)
            else:
                self._render_overview_cards_view()
            return

        active_list, pinned_list, running_out, used_up = self._collect_priority_items()

        if not active_list and not pinned_list and not running_out and not used_up:
            self._render_guided_empty_state(
                "No active usage detected yet",
                "No session or daily token logs were found. Start a session in Claude Code, Antigravity, Ollama, or configure extra log folders.",
            )
            return

        if active_list:
            self._render_section_header("Active")
            for it in active_list[:6]:
                self._render_priority_row(it)

        if pinned_list:
            self._render_section_header("Pinned", top_pad=10 if active_list else 2)
            for it in pinned_list[:6]:
                self._render_priority_row(it)

        if running_out:
            self._render_section_header("Running Out", top_pad=10 if (active_list or pinned_list) else 2)
            for it in running_out:
                self._render_priority_row(it)

        if used_up:
            self._render_section_header(
                "Used Up",
                top_pad=10 if (active_list or pinned_list or running_out) else 2,
            )
            for it in used_up:
                self._render_used_up_row(it)

    def _render_section_header(self, title: str, top_pad: int = 2) -> None:
        pal = self._palette
        tk.Label(
            self.body_frame,
            text=title,
            bg=str(self.body_frame.cget("bg")),
            fg=pal.text_muted,
            font=("Segoe UI Semibold", 9),
            anchor="w",
        ).pack(fill="x", pady=(top_pad, 4))

    def _jump_to_agent_all_usage(self, agent_id: str) -> None:
        self._expanded_agents.add(agent_id)
        self._show_usage_providers = True
        self._switch_main_tab("usage")

    def _bind_interactive_row(
        self,
        row: tk.Frame,
        widgets: list[tk.Widget],
        command: Callable[[], None],
        base_bg: str,
    ) -> None:
        pal = self._palette
        row.configure(
            takefocus=1,
            highlightthickness=2,
            highlightbackground=base_bg,
            highlightcolor=pal.focus_ring,
        )

        pressed = [False]

        def _set_bg(bg_col: str) -> None:
            row.configure(bg=bg_col)
            for w in widgets:
                try:
                    w.configure(bg=bg_col)
                except Exception:
                    pass

        def _on_enter(_e: tk.Event) -> None:
            _set_bg(pal.bg_hover)

        def _on_leave(_e: tk.Event) -> None:
            pressed[0] = False
            _set_bg(base_bg)

        def _on_press(_e: tk.Event) -> None:
            pressed[0] = True
            _set_bg(pal.bg_pressed)

        def _on_release(_e: tk.Event) -> None:
            was = pressed[0]
            pressed[0] = False
            _set_bg(base_bg)
            if was:
                command()

        row.bind("<Enter>", _on_enter)
        row.bind("<Leave>", _on_leave)
        row.bind("<FocusIn>", lambda _e: row.configure(highlightbackground=pal.focus_ring))
        row.bind("<FocusOut>", lambda _e: row.configure(highlightbackground=base_bg))
        row.bind("<Return>", lambda _e: command())
        row.bind("<space>", lambda _e: command())

        for w in [row, *widgets]:
            w.bind("<Leave>", _on_leave, add="+")
            w.bind("<ButtonPress-1>", _on_press)
            w.bind("<ButtonRelease-1>", _on_release)
        self._glass_click_targets.append((row, command))

    def _render_priority_row(self, it: _PriorityItem) -> None:
        pal = self._palette
        snap = it.snap
        cbg = self._card_surface_bg(pal)
        _, card = self._make_rounded_panel(
            self.body_frame,
            fill=cbg,
            border=pal.border_outer,
            radius=RADIUS_PANEL,
            pad_x=10,
            pad_y=7,
            outer_pad_y=(2, 3),
        )
        row = tk.Frame(card, bg=cbg, padx=2, pady=1, cursor="hand2")
        row.pack(fill="x")

        ring_img = render_ring_badge(snap.agent_id, it.left_percent, size=34, palette=pal)
        ring_photo = ImageTk.PhotoImage(ring_img)
        self._photos.append(ring_photo)
        ring_lbl = tk.Label(row, image=ring_photo, bg=cbg, bd=0)
        ring_lbl.pack(side="left", padx=(0, 10))

        mid = tk.Frame(row, bg=cbg)
        mid.pack(side="left", fill="x", expand=True, padx=(0, 8))

        top_lbl = tk.Label(
            mid,
            text=it.window_label,
            bg=cbg,
            fg=pal.text_muted if it.is_muted_value else pal.text_primary,
            font=("Segoe UI Semibold", 10),
            anchor="w",
        )
        top_lbl.pack(anchor="w")

        disp_name = it.display_name_override or snap.display_name
        show_active = snap.is_active and it.allow_active_section
        sub_txt = disp_name + (" · Active" if show_active else "")
        sub_lbl = tk.Label(
            mid,
            text=sub_txt,
            bg=cbg,
            fg=pal.status_live if show_active else pal.text_muted,
            font=("Segoe UI", 8),
            anchor="w",
        )
        sub_lbl.pack(anchor="w")

        right = tk.Frame(row, bg=cbg)
        right.pack(side="right")

        if it.metric_top or it.metric_sub:
            r_top = it.metric_top or f"{it.left_percent:.0f}% left"
            r_bot = it.metric_sub or _format_compact_countdown(it.reset_sec)
        elif it.is_live_quota:
            r_top = f"{it.left_percent:.0f}% left"
            r_bot = _format_compact_countdown(it.reset_sec)
        else:
            r_top = format_tokens(
                snap.today_tokens or snap.window_7d_tokens or snap.all_time_tokens or snap.total_tokens
            )
            r_bot = "Local $0" if it.is_local_only else "Local logs"

        rt_lbl = tk.Label(
            right,
            text=r_top,
            bg=cbg,
            fg=pal.text_muted if it.is_muted_value else pal.text_primary,
            font=("Segoe UI Semibold", 10),
            anchor="e",
        )
        rt_lbl.pack(anchor="e")

        rb_row = tk.Frame(right, bg=cbg)
        rb_row.pack(anchor="e")
        rb_lbl = tk.Label(
            rb_row,
            text=r_bot,
            bg=cbg,
            fg=pal.text_muted,
            font=("Segoe UI", 8),
            anchor="e",
        )
        rb_lbl.pack(side="left")
        extra_click_widgets = [ring_lbl, mid, top_lbl, sub_lbl, right, rt_lbl, rb_row, rb_lbl]
        if it.sync_hint_due:
            hint_lbl = tk.Label(
                rb_row,
                text="Sync?",
                bg=pal.bg_pill,
                fg=pal.accent,
                font=("Segoe UI Semibold", 7),
                padx=5,
                pady=1,
                cursor="hand2",
                takefocus=1,
                highlightthickness=2,
                highlightbackground=pal.bg_pill,
                highlightcolor=pal.focus_ring,
            )
            hint_lbl.pack(side="left", padx=(5, 0))
            hint_lbl.bind("<Button-1>", lambda _e: self._open_connect_hub(focus_provider="claude_pro"))
            hint_lbl.bind("<Return>", lambda _e: self._open_connect_hub(focus_provider="claude_pro"))
            hint_lbl.bind("<space>", lambda _e: self._open_connect_hub(focus_provider="claude_pro"))
            hint_lbl.bind("<FocusIn>", lambda _e: hint_lbl.configure(highlightbackground=pal.focus_ring))
            hint_lbl.bind("<FocusOut>", lambda _e: hint_lbl.configure(highlightbackground=pal.bg_pill))

        self._bind_interactive_row(
            row,
            extra_click_widgets,
            lambda aid=snap.agent_id: self._jump_to_agent_all_usage(aid),
            cbg,
        )

    def _render_used_up_row(self, it: _PriorityItem) -> None:
        pal = self._palette
        snap = it.snap
        cbg = self._card_surface_bg(pal)
        _, card = self._make_rounded_panel(
            self.body_frame,
            fill=cbg,
            border=pal.border_outer,
            radius=RADIUS_PANEL,
            pad_x=10,
            pad_y=6,
            outer_pad_y=(2, 3),
        )
        row = tk.Frame(card, bg=cbg, padx=2, pady=1, cursor="hand2")
        row.pack(fill="x")

        icon_img = render_provider_icon(snap.agent_id, size=16, color=pal.status_used_up)
        icon_photo = ImageTk.PhotoImage(icon_img)
        self._photos.append(icon_photo)
        ic_lbl = tk.Label(row, image=icon_photo, bg=cbg, bd=0)
        ic_lbl.pack(side="left", padx=(2, 8))

        w_lbl = tk.Label(row, text=it.window_label, bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 9))
        w_lbl.pack(side="left")

        p_lbl = tk.Label(row, text=f"  {snap.display_name}", bg=cbg, fg=pal.text_muted, font=("Segoe UI", 8))
        p_lbl.pack(side="left")

        cd_lbl = tk.Label(
            row,
            text=_format_compact_countdown(it.reset_sec),
            bg=cbg,
            fg=pal.text_muted,
            font=("Segoe UI", 8),
        )
        cd_lbl.pack(side="right")

        self._bind_interactive_row(
            row,
            [ic_lbl, w_lbl, p_lbl, cd_lbl],
            lambda aid=snap.agent_id: self._jump_to_agent_all_usage(aid),
            cbg,
        )

    def _toggle_usage_providers(self) -> None:
        self._show_usage_providers = not self._show_usage_providers
        self._render_body(preserve_scroll=True)
        if self._show_usage_providers:
            try:
                bbox = self.canvas.bbox("all")
                cv_h = max(1, int(self.canvas.winfo_height() or 1))
                if bbox and (bbox[3] - bbox[1]) > cv_h + 24 and float(self.canvas.yview()[0]) > 0.0:
                    self.canvas.yview_scroll(3, "units")
                    self._update_popover_scrollbar()
                elif not bbox or (bbox[3] - bbox[1]) <= cv_h:
                    self.canvas.yview_moveto(0.0)
                    self._update_popover_scrollbar()
            except Exception:
                pass

    # ALL USAGE VIEW (2-tab wireframe: Hero + inline range + trend chart, Projects, collapsible Providers & Models)
    def _render_all_usage_view(self) -> None:
        pal = self._palette
        rep = self._report
        card_bg = self._card_surface_bg(pal)
        rng = (self.config.time_range or "5h").lower()
        if rng not in {"5h", "7d", "30d", "all"}:
            rng = "5h"
        rng_lbl = {"5h": "Last 5h", "7d": "Last 7d", "30d": "Last 30d", "all": "All time"}.get(rng, rng)
        rng_short = "All" if rng == "all" else rng

        agents = list(rep.agents) if (rep and rep.agents) else []
        active_or_used: list[AgentSnapshot] = []
        unused: list[AgentSnapshot] = []
        for snap in agents:
            if snap.is_active or snap.has_logs or snap.total_tokens > 0 or snap.all_time_tokens > 0 or snap.error:
                active_or_used.append(snap)
            else:
                unused.append(snap)

        # Card 1: Hero usage + inline 5h|7d|30d|All pill + smooth trend chart + top-3 provider legend
        total_tok = int(rep.total_tokens) if rep else 0
        total_cost = float(rep.total_cost_usd) if rep else 0.0
        total_turns = int(rep.total_turns) if rep else 0
        cache_hit = float(rep.cache_hit_ratio) if rep else 0.0
        buckets = list(rep.buckets) if (rep and rep.buckets) else []

        _, hero_card = self._make_rounded_panel(
            self.body_frame,
            fill=card_bg,
            border=pal.border_outer,
            radius=RADIUS_PANEL,
            pad_x=10,
            pad_y=9,
            outer_pad_y=(2, 6),
        )
        hdr_row = tk.Frame(hero_card, bg=card_bg)
        hdr_row.pack(fill="x")

        hero_left = tk.Frame(hdr_row, bg=card_bg)
        hero_left.pack(side="left", fill="x", expand=True)
        hero_txt = format_tokens(total_tok)
        hero_im = render_glass_text(
            hero_txt,
            font_size=14,
            bold=True,
            color=pal.text_primary,
            height=24,
            surface_bg=card_bg,
            palette=pal,
        )
        hero_ph = ImageTk.PhotoImage(hero_im)
        self._photos.append(hero_ph)
        hero_lbl = tk.Label(hero_left, image=hero_ph, bg=card_bg, bd=0, anchor="w")
        hero_lbl._action_text = hero_txt  # type: ignore[attr-defined]
        hero_lbl.pack(anchor="w")
        tk.Label(
            hero_left,
            text=f"{format_cost(total_cost)} est. · {rng_lbl}",
            bg=card_bg,
            fg=pal.text_muted,
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(anchor="w")

        range_lbl = tk.Label(
            hdr_row,
            bg=card_bg,
            bd=0,
            padx=0,
            pady=0,
            takefocus=1,
            highlightthickness=0,
            cursor="hand2",
        )
        range_lbl.pack(side="right", anchor="n", pady=(2, 0))
        self._inline_range_label = range_lbl

        def _on_inline_range_click(e: tk.Event) -> None:
            rw = max(1, int(range_lbl.winfo_width() or 148))
            idx_r = max(0, min(len(_RANGE_OPTIONS) - 1, int(e.x * len(_RANGE_OPTIONS) // rw)))
            self._select_range(_RANGE_OPTIONS[idx_r][0])

        range_lbl.bind("<Button-1>", _on_inline_range_click)
        range_lbl.bind("<Left>", lambda _e: self._cycle_range(-1))
        range_lbl.bind("<Right>", lambda _e: self._cycle_range(1))
        range_lbl.bind("<FocusIn>", lambda _e: self._on_range_focus(True))
        range_lbl.bind("<FocusOut>", lambda _e: self._on_range_focus(False))
        r_keys = [k for k, _ in _RANGE_OPTIONS]
        r_pos = float(r_keys.index(rng)) if rng in r_keys else 0.0
        self._render_inline_range_bar_at(r_pos)

        chart_im = render_usage_trend_chart(
            buckets,
            width=292,
            height=78,
            palette=pal,
            accent_color=pal.accent,
            surface_bg=card_bg,
        )
        chart_ph = ImageTk.PhotoImage(chart_im)
        self._photos.append(chart_ph)
        chart_lbl = tk.Label(hero_card, image=chart_ph, bg=card_bg, bd=0)
        chart_lbl.pack(fill="x", pady=(8, 4))

        if buckets:
            peak_b = max(buckets, key=lambda b: int(getattr(b, "total_tokens", 0) or 0))
            peak_txt = f"Peak {peak_b.label}: {format_tokens(peak_b.total_tokens)}"
        else:
            peak_txt = "No buckets in range"
        tip_txt = f"{peak_txt} · {total_turns} turns · {cache_hit * 100.0:.0f}% cache hit"
        self._tooltips.append(_HoverTooltip(chart_lbl, lambda t=tip_txt: t, lambda: self._palette))

        # Top-3 active provider legend strip
        prov_totals: list[tuple[AgentSnapshot, int]] = []
        for s in active_or_used:
            p_tok = snapshot_range_metrics(s, rng)[0]
            if p_tok > 0:
                prov_totals.append((s, int(p_tok)))
        prov_totals.sort(key=lambda pair: pair[1], reverse=True)
        if prov_totals:
            leg = tk.Frame(hero_card, bg=card_bg)
            leg.pack(fill="x", pady=(2, 0))
            denom = max(1, sum(t for _, t in prov_totals))
            for i_leg, (s, p_tok) in enumerate(prov_totals[:3]):
                if i_leg > 0:
                    tk.Label(leg, text="·", bg=card_bg, fg=pal.text_muted, font=("Segoe UI", 8)).pack(side="left", padx=(4, 4))
                tk.Label(leg, text="●", bg=card_bg, fg=s.accent_color, font=("Segoe UI", 7)).pack(side="left", padx=(0, 3))
                short_nm = (s.display_name or s.agent_id).split()[0][:11]
                pct_val = (p_tok / denom) * 100.0
                tk.Label(leg, text=f"{short_nm} {pct_val:.0f}%", bg=card_bg, fg=pal.text_secondary, font=("Segoe UI", 7)).pack(side="left")

        # Card 2: Projects real per-project breakdown
        _, proj_card = self._make_rounded_panel(
            self.body_frame,
            fill=card_bg,
            border=pal.border_outer,
            radius=RADIUS_PANEL,
            pad_x=10,
            pad_y=8,
            outer_pad_y=(0, 6),
        )
        phdr = tk.Frame(proj_card, bg=card_bg)
        phdr.pack(fill="x", pady=(0, 4))
        tk.Label(phdr, text="Projects", bg=card_bg, fg=pal.text_primary, font=("Segoe UI Semibold", 9), anchor="w").pack(side="left")
        tk.Label(phdr, text=rng_short, bg=card_bg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="e").pack(side="right")

        projects = list(rep.projects) if (rep and getattr(rep, "projects", None)) else []
        if projects:
            for pi, p in enumerate(projects[:5]):
                if pi > 0:
                    tk.Frame(proj_card, bg=pal.border_divider, height=1).pack(fill="x", pady=(5, 5))
                prow = tk.Frame(proj_card, bg=card_bg)
                prow.pack(fill="x")
                tk.Label(prow, text="●", bg=card_bg, fg=p.accent_color, font=("Segoe UI", 7)).pack(side="left", padx=(0, 5))
                full_nm = str(p.project or p.top_agent or "Unknown")
                disp_nm = (full_nm[:22] + "...") if len(full_nm) > 22 else full_nm
                nm_lbl = tk.Label(prow, text=disp_nm, bg=card_bg, fg=pal.text_primary, font=("Segoe UI", 8), anchor="w")
                nm_lbl.pack(side="left")
                if full_nm != disp_nm:
                    self._tooltips.append(_HoverTooltip(nm_lbl, lambda fn=full_nm: fn, lambda: self._palette))
                tk.Label(prow, text=format_cost(p.estimated_cost_usd), bg=card_bg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="e").pack(side="right")
                tk.Label(prow, text=format_tokens(p.total_tokens), bg=card_bg, fg=pal.text_primary, font=("Segoe UI Semibold", 8), anchor="e").pack(side="right", padx=(0, 6))
                sbar_im = render_pill_progress(p.share_pct, width=292, height=4, palette=pal, bar_color_override=p.accent_color)
                sbar_ph = ImageTk.PhotoImage(sbar_im)
                self._photos.append(sbar_ph)
                tk.Label(proj_card, image=sbar_ph, bg=card_bg, bd=0).pack(anchor="w", pady=(3, 0))
        else:
            tk.Label(
                proj_card,
                text="No project activity in this range.",
                bg=card_bg,
                fg=pal.text_muted,
                font=("Segoe UI", 8),
                anchor="w",
            ).pack(fill="x", pady=(2, 2))

        if not active_or_used and not unused:
            self._render_guided_empty_state(
                "No providers enabled",
                "Enable at least one AI agent or LLM provider to monitor local token usage.",
            )
            return

        # Collapsible Providers & Models (N) disclosure below Projects
        prov_count = len(active_or_used)
        _, p_disc = self._make_rounded_panel(
            self.body_frame,
            fill=card_bg,
            border=pal.border_outer,
            radius=RADIUS_PANEL,
            pad_x=10,
            pad_y=7,
            outer_pad_y=(0, 4),
        )
        dhdr = tk.Frame(p_disc, bg=card_bg, padx=2, pady=2, cursor="hand2")
        dhdr.pack(fill="x")
        dchev_im = render_nav_icon("chevron_down" if self._show_usage_providers else "chevron_right", size=12, color=pal.text_muted)
        dchev_ph = ImageTk.PhotoImage(dchev_im)
        self._photos.append(dchev_ph)
        dlbl = tk.Label(
            dhdr,
            text=f"Providers & Models ({prov_count})",
            bg=card_bg,
            fg=pal.text_secondary,
            font=("Segoe UI Semibold", 8),
        )
        dlbl.pack(side="left")
        dchev_lbl = tk.Label(dhdr, image=dchev_ph, bg=card_bg, bd=0)
        dchev_lbl.pack(side="left", padx=(5, 0))
        self._bind_interactive_row(dhdr, [dlbl, dchev_lbl], self._toggle_usage_providers, card_bg)

        if not self._show_usage_providers:
            return

        if not active_or_used:
            self._render_guided_empty_state(
                "No logs recorded yet",
                "All enabled providers are ready. Run a session or add a custom log folder in Provider Settings.",
            )

        pinned_set = set(self.config.pinned_bar_providers)
        active_or_used.sort(
            key=lambda s: (
                0 if s.is_active else 1,
                0 if s.agent_id in pinned_set else 1,
                -snapshot_range_metrics(s, rng)[0],
                -s.today_tokens,
                -s.window_7d_tokens,
                -s.all_time_tokens,
            )
        )

        for snap in active_or_used:
            self._render_all_usage_section(snap)

        if unused:
            u_bg = self._card_surface_bg(pal)
            _, u_card = self._make_rounded_panel(
                self.body_frame,
                fill=u_bg,
                border=pal.border_outer,
                radius=RADIUS_PANEL,
                pad_x=10,
                pad_y=7,
                outer_pad_y=(4, 4),
            )
            hdr = tk.Frame(u_card, bg=u_bg, padx=2, pady=2, cursor="hand2")
            hdr.pack(fill="x")
            chev_im = render_nav_icon("chevron_down" if self._show_unused else "chevron_right", size=12, color=pal.text_muted)
            chev_ph = ImageTk.PhotoImage(chev_im)
            self._photos.append(chev_ph)
            lbl = tk.Label(
                hdr,
                text=f"Ready / No Logs ({len(unused)})",
                bg=u_bg,
                fg=pal.text_muted,
                font=("Segoe UI", 8),
            )
            lbl.pack(side="left")
            chev_lbl = tk.Label(hdr, image=chev_ph, bg=u_bg, bd=0)
            chev_lbl.pack(side="left", padx=(4, 0))
            self._bind_interactive_row(hdr, [lbl, chev_lbl], self._toggle_unused, u_bg)

            if self._show_unused:
                for snap in unused:
                    urow = tk.Frame(u_card, bg=u_bg, padx=4, pady=3)
                    urow.pack(fill="x")
                    ic = render_provider_icon(snap.agent_id, size=14, color=pal.text_muted)
                    ic_p = ImageTk.PhotoImage(ic)
                    self._photos.append(ic_p)
                    tk.Label(urow, image=ic_p, bg=u_bg, bd=0).pack(side="left", padx=(2, 6))
                    tk.Label(urow, text=snap.display_name, bg=u_bg, fg=pal.text_secondary, font=("Segoe UI", 8)).pack(side="left")
                    tk.Label(urow, text=snap.status, bg=u_bg, fg=pal.text_muted, font=("Segoe UI", 8)).pack(side="right")

    def _toggle_unused(self) -> None:
        self._show_unused = not self._show_unused
        self._render_body(preserve_scroll=True)

    def _render_all_usage_section(self, snap: AgentSnapshot) -> None:
        pal = self._palette
        cbg = self._card_surface_bg(pal)
        _, sec = self._make_rounded_panel(
            self.body_frame,
            fill=cbg,
            border=pal.border_outer,
            radius=RADIUS_PANEL,
            pad_x=10,
            pad_y=8,
            outer_pad_y=(2, 4),
        )

        hdr_wrap = tk.Frame(sec, bg=cbg, padx=2, pady=2, cursor="hand2")
        hdr_wrap.pack(fill="x")

        hdr = tk.Frame(hdr_wrap, bg=cbg)
        hdr.pack(fill="x")
        title_lbl = tk.Label(
            hdr,
            text=snap.display_name,
            bg=cbg,
            fg=pal.text_primary,
            font=("Segoe UI Semibold", 11),
        )
        title_lbl.pack(side="left")

        icon_img = render_provider_icon(snap.agent_id, size=18, color=pal.text_secondary)
        icon_photo = ImageTk.PhotoImage(icon_img)
        self._photos.append(icon_photo)
        icon_lbl = tk.Label(hdr, image=icon_photo, bg=cbg, bd=0)
        icon_lbl.pack(side="right")

        sub = tk.Frame(hdr_wrap, bg=cbg)
        sub.pack(fill="x", pady=(2, 2))
        local_llm = is_local_llm(snap.agent_id)
        if snap.is_active:
            status_txt = "Active now" if snap.has_live_quota else "Active now · Local logs"
        elif local_llm:
            status_txt = "Local LLM"
        else:
            status_txt = "Local Logs"
        st_lbl = tk.Label(
            sub,
            text=status_txt,
            bg=cbg,
            fg=pal.status_live if snap.is_active else pal.text_muted,
            font=("Segoe UI", 8),
        )
        st_lbl.pack(side="left")

        pill_txt = "Local" if local_llm else ("Active" if snap.is_active else snap.badge)
        pill_img = render_rounded_button(
            pill_txt,
            width=max(36, len(pill_txt) * 7 + 12),
            height=18,
            fill=pal.bg_pill,
            fg=pal.text_secondary,
            radius=RADIUS_CONTROL,
            surface_bg=cbg,
        )
        pill_photo = ImageTk.PhotoImage(pill_img)
        self._photos.append(pill_photo)
        pill_lbl = tk.Label(sub, image=pill_photo, bg=cbg, bd=0)
        pill_lbl.pack(side="right")

        self._bind_interactive_row(
            hdr_wrap,
            [hdr, title_lbl, icon_lbl, sub, st_lbl, pill_lbl],
            lambda aid=snap.agent_id: self._toggle_agent_expand(aid),
            cbg,
        )

        if snap.error:
            _, err_inner = self._make_rounded_panel(
                sec,
                fill=pal.error_bg,
                border=pal.status_crit,
                radius=RADIUS_PANEL,
                pad_x=8,
                pad_y=6,
                outer_pad_y=(4, 4),
            )
            tk.Label(
                err_inner,
                text=f"Sync error: {snap.error}. Check path or URL in Provider Settings.",
                bg=pal.error_bg,
                fg=pal.error_fg,
                font=("Segoe UI", 8),
                wraplength=290,
                justify="left",
            ).pack(anchor="w")

        rng = self.config.time_range
        r_tok, r_unc, r_cr, r_lbl = snapshot_range_metrics(snap, rng)

        suffix = "Local" if local_llm else "Logs"
        self._render_token_window_row(
            sec,
            f"{r_lbl} {suffix}",
            r_tok,
            r_unc,
            r_cr,
            empty_label="Idle" if rng == "5h" else "0",
        )
        if rng == "5h":
            self._render_token_window_row(
                sec,
                f"7d {suffix}",
                snap.window_7d_tokens,
                snap.window_7d_uncached_tokens,
                snap.window_7d_cache_read_tokens,
                empty_label="0",
            )
        elif rng == "7d":
            self._render_token_window_row(
                sec,
                f"30d {suffix}",
                snap.window_30d_tokens,
                snap.window_30d_uncached_tokens,
                snap.window_30d_cache_read_tokens,
                empty_label="0",
            )
        elif rng == "30d":
            self._render_token_window_row(
                sec,
                f"All {suffix}",
                snap.all_time_tokens or snap.total_tokens,
                snap.all_time_uncached_tokens,
                snap.all_time_cache_read_tokens,
                empty_label="0",
            )
        else:
            self._render_token_window_row(
                sec,
                f"30d {suffix}",
                snap.window_30d_tokens,
                snap.window_30d_uncached_tokens,
                snap.window_30d_cache_read_tokens,
                empty_label="0",
            )

        t_row = tk.Frame(sec, bg=cbg, padx=4, pady=2)
        t_row.pack(fill="x")
        if rng in ("5h", "today"):
            sum_lbl = "Today"
            if snap.today_tokens > 0:
                is_zero_local = snap.agent_id == "ollama" or (local_llm and snap.today_cost_usd < 0.005)
                cost_part = " · Local $0" if is_zero_local else f" · {format_cost(snap.today_cost_usd)}"
                today_str = f"{format_tokens(snap.today_tokens)} tokens{cost_part}"
            else:
                today_str = f"{format_tokens(snap.all_time_tokens or snap.total_tokens)} all-time"
        else:
            sum_lbl = f"{r_lbl} Total"
            cost_val = snap.all_time_cost_usd if rng == "all" else snap.estimated_cost_usd
            is_zero_local = snap.agent_id == "ollama" or (local_llm and cost_val < 0.005)
            cost_part = " · Local $0" if is_zero_local else f" · {format_cost(cost_val)}"
            today_str = f"{format_tokens(r_tok)} tokens{cost_part}"
        tk.Label(t_row, text=sum_lbl, bg=cbg, fg=pal.text_primary, font=("Segoe UI", 9)).pack(side="left")
        tk.Label(t_row, text=today_str, bg=cbg, fg=pal.text_muted, font=("Segoe UI", 9)).pack(side="right")

        if snap.agent_id in self._expanded_agents:
            self._render_expanded_details(sec, snap)

    def _render_token_window_row(
        self,
        parent: tk.Frame,
        label: str,
        total_toks: int,
        uncached_toks: int,
        cache_read_toks: int,
        empty_label: str = "0",
    ) -> None:
        pal = self._palette
        pbg = str(parent.cget("bg"))
        row = tk.Frame(parent, bg=pbg, padx=4, pady=2)
        row.pack(fill="x")

        tk.Label(
            row,
            text=label,
            bg=pbg,
            fg=pal.text_primary,
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(side="left")

        if total_toks <= 0:
            right_txt = empty_label
        elif cache_read_toks > 0:
            cache_pct = (cache_read_toks / total_toks) * 100.0
            right_txt = f"{format_tokens(total_toks)} ({format_tokens(uncached_toks)} new · {cache_pct:.0f}% cache)"
        else:
            right_txt = f"{format_tokens(total_toks)} tokens"

        tk.Label(
            row,
            text=right_txt,
            bg=pbg,
            fg=pal.text_muted if total_toks <= 0 else pal.text_secondary,
            font=("Segoe UI", 8),
            anchor="e",
        ).pack(side="right")

    def _render_metric_bar_row(
        self,
        parent: tk.Frame,
        label: str,
        left_percent: float,
        countdown: str,
    ) -> None:
        pal = self._palette
        row = tk.Frame(parent, bg=pal.bg_root, padx=4, pady=3)
        row.pack(fill="x")

        tk.Label(
            row,
            text=label,
            bg=pal.bg_root,
            fg=pal.text_primary,
            font=("Segoe UI", 9),
            width=7,
            anchor="w",
        ).pack(side="left")

        bar_img = render_pill_progress(left_percent, width=124, height=6, palette=pal)
        bar_photo = ImageTk.PhotoImage(bar_img)
        self._photos.append(bar_photo)
        tk.Label(row, image=bar_photo, bg=pal.bg_root, bd=0).pack(side="left", padx=(4, 8))

        tk.Label(
            row,
            text=f"{left_percent:.0f}%",
            bg=pal.bg_root,
            fg=pal.text_secondary,
            font=("Segoe UI", 9),
            width=4,
            anchor="e",
        ).pack(side="left")

        tk.Label(
            row,
            text=countdown,
            bg=pal.bg_root,
            fg=pal.text_muted,
            font=("Segoe UI", 8),
            anchor="e",
        ).pack(side="right")

    def _render_expanded_details(self, parent: tk.Frame, snap: AgentSnapshot) -> None:
        pal = self._palette
        _, detail = self._make_rounded_panel(
            parent,
            fill=pal.bg_elevated,
            border=pal.border_outer,
            radius=RADIUS_PANEL,
            pad_x=10,
            pad_y=8,
            outer_pad_y=(6, 2),
        )

        if snap.models:
            tk.Label(
                detail,
                text="TOP MODELS",
                bg=pal.bg_elevated,
                fg=pal.text_muted,
                font=("Segoe UI Semibold", 7),
            ).pack(anchor="w", pady=(0, 2))
            for mb in snap.models[:3]:
                mrow = tk.Frame(detail, bg=pal.bg_elevated)
                mrow.pack(fill="x", pady=1)
                tk.Label(mrow, text=mb.display_name, bg=pal.bg_elevated, fg=pal.text_primary, font=("Segoe UI", 8)).pack(side="left")
                tk.Label(
                    mrow,
                    text=f"{format_tokens(mb.total_tokens)} · {format_cost(mb.estimated_cost_usd)}",
                    bg=pal.bg_elevated,
                    fg=pal.text_muted,
                    font=("Segoe UI", 8),
                ).pack(side="right")

        if snap.recent_sessions:
            tk.Label(
                detail,
                text="RECENT SESSIONS",
                bg=pal.bg_elevated,
                fg=pal.text_muted,
                font=("Segoe UI Semibold", 7),
            ).pack(anchor="w", pady=(6, 2))
            for ss in snap.recent_sessions[:2]:
                srow = tk.Frame(detail, bg=pal.bg_elevated)
                srow.pack(fill="x", pady=1)
                title = ss.title if len(ss.title) <= 24 else ss.title[:21] + "..."
                tk.Label(srow, text=title, bg=pal.bg_elevated, fg=pal.text_secondary, font=("Segoe UI", 8)).pack(side="left")
                tk.Label(
                    srow,
                    text=f"{format_tokens(ss.total_tokens)} · {_format_rel_time(ss.last_timestamp)}",
                    bg=pal.bg_elevated,
                    fg=pal.text_muted,
                    font=("Segoe UI", 8),
                ).pack(side="right")

        if not snap.has_live_quota and not is_local_llm(snap.agent_id):
            note_target = "Antigravity Settings" if snap.agent_id == "antigravity" else snap.display_name
            tk.Label(
                detail,
                text=f"Plan quota % is only shown inside {note_target}; local logs track token usage.",
                bg=pal.bg_elevated,
                fg=pal.text_muted,
                font=("Segoe UI", 7),
                wraplength=286,
                justify="left",
            ).pack(anchor="w", pady=(6, 0))

        path_row = tk.Frame(detail, bg=pal.bg_elevated)
        path_row.pack(fill="x", pady=(6, 0))
        watched_str = snap.watched_paths[0] if snap.watched_paths else ""
        disp = watched_str if len(watched_str) <= 27 else "..." + watched_str[-24:]
        tk.Label(path_row, text=disp, bg=pal.bg_elevated, fg=pal.text_muted, font=("Segoe UI", 7)).pack(side="left")
        if watched_str:
            open_btn = self._make_action_button(
                path_row,
                text="Open Folder",
                width=78,
                height=22,
                command=lambda p=watched_str: self._open_folder(p),
                fill=pal.bg_pill,
                fg=pal.accent,
            )
            open_btn.pack(side="right")

    def _open_folder(self, path_str: str) -> None:
        p = Path(path_str)
        target = p if p.exists() else p.parent
        if target.exists():
            try:
                os.startfile(str(target))
            except Exception:
                pass

    def _toggle_agent_expand(self, agent_id: str) -> None:
        if agent_id in self._expanded_agents:
            self._expanded_agents.remove(agent_id)
        else:
            self._expanded_agents.add(agent_id)
        self._render_body()

    # SETTINGS VIEW (General | Theme | Providers)
    def _init_settings_vars(self) -> None:
        self._set_ow_url_var = tk.StringVar(value=self.config.openwebui_url)
        self._set_ow_key_var = tk.StringVar(value=self.config.openwebui_api_key)
        self._prov_search_var = tk.StringVar(value="")
        self._budget_vars: dict[str, tk.StringVar] = {
            m.agent_id: tk.StringVar(
                value=format_token_goal_input(
                    self.config.agent_5h_budgets.get(m.agent_id, m.default_5h_budget)
                )
            )
            for m in PROVIDER_CATALOG
        }

    def _switch_settings_tab(self, tab: str) -> None:
        self._commit_text_fields_if_open()
        norm = "pill" if tab in ("general", "theme") else tab
        if norm not in ("providers", "pill", "alerts", "order", "about"):
            norm = "providers"
        self._settings_tab = norm
        self._render_body()

    def _make_settings_viewport(self, box: tk.Frame, width: int = 302, height: int = 264) -> tk.Frame:
        pal = self._palette
        list_wrap = tk.Frame(box, bg=pal.bg_elevated, height=height)
        list_wrap.pack(fill="x")
        list_wrap.pack_propagate(False)

        cvs = tk.Canvas(
            list_wrap,
            bg=pal.bg_elevated,
            bd=0,
            highlightthickness=0,
            height=height,
            width=width,
        )
        cvs.pack(side="left", fill="both", expand=True)
        self._prov_canvas = cvs

        inner = tk.Frame(cvs, bg=pal.bg_elevated)
        cvs.create_window((0, 0), window=inner, anchor="nw", width=width)
        inner.bind(
            "<Configure>",
            lambda _e, c=cvs: c.configure(scrollregion=c.bbox("all")) if c.winfo_exists() else None,
        )
        return inner

    def _render_settings_view(self) -> None:
        if not hasattr(self, "_set_ow_url_var"):
            self._init_settings_vars()
        pal = self._palette
        self._prov_edit_vars = None
        _, box = self._make_rounded_panel(
            self.body_frame,
            fill=pal.bg_elevated,
            border=pal.border_outer,
            radius=RADIUS_PANEL,
            pad_x=10,
            pad_y=10,
        )

        # Seamless 5-tab Settings header: Providers | Pill | Alerts | Order | About
        tab_options = [
            ("providers", "Providers"),
            ("pill", "Pill"),
            ("alerts", "Alerts"),
            ("order", "Order"),
            ("about", "About"),
        ]
        cur_tab = "pill" if self._settings_tab in ("general", "theme") else self._settings_tab
        if cur_tab not in ("providers", "pill", "alerts", "order", "about"):
            cur_tab = "providers"
        self._settings_tab = cur_tab

        tab_img = render_multi_segmented_control(
            tab_options,
            active_key=cur_tab,
            width=302,
            height=28,
            palette=pal,
            outer_fill=pal.bg_root,
        )
        tab_ph = ImageTk.PhotoImage(tab_img)
        self._photos.append(tab_ph)
        tab_lbl = tk.Label(box, image=tab_ph, bg=pal.bg_elevated, bd=0, takefocus=1, cursor="hand2")
        tab_lbl.pack(pady=(0, 8))
        tab_lbl.bind("<Button-1>", lambda e: self._on_subtab_click(e, tab_options, 302))
        tab_lbl.bind("<Left>", lambda _e: self._cycle_subtab(-1))
        tab_lbl.bind("<Right>", lambda _e: self._cycle_subtab(1))

        if cur_tab == "providers":
            render_settings_providers_page(self, box)
        elif cur_tab == "pill":
            render_settings_pill_page(self, box)
        elif cur_tab == "alerts":
            render_settings_alerts_page(self, box)
        elif cur_tab == "order":
            render_settings_order_page(self, box)
        else:
            render_settings_about_page(self, box)

        actions = tk.Frame(box, bg=pal.bg_elevated)
        actions.pack(fill="x", pady=(10, 0))

        exp_btn = self._make_action_button(
            actions,
            text="Export",
            width=62,
            height=26,
            command=self._export_json,
            fill=pal.bg_pill,
            fg=pal.text_secondary,
        )
        exp_btn.pack(side="left")

        done_btn = self._make_action_button(
            actions,
            text="Done",
            width=68,
            height=26,
            command=self._save_settings_click,
            fill=pal.accent,
            fg=pal.accent_fg,
            bold=True,
            hover_fill=pal.accent_hover,
            pressed_fill=pal.accent_pressed,
        )
        done_btn.pack(side="right")

    def _on_subtab_click(self, event: tk.Event, options: list[tuple[str, str]], width: int) -> None:
        idx = max(0, min(len(options) - 1, int(event.x * len(options) // width)))
        self._switch_settings_tab(options[idx][0])

    def _cycle_subtab(self, delta: int) -> None:
        order = ["providers", "pill", "alerts", "order", "about"]
        cur = "pill" if self._settings_tab in ("general", "theme") else self._settings_tab
        idx = (order.index(cur) + delta) % len(order)
        self._switch_settings_tab(order[idx])

    def _set_refresh_interval(self, sec: int) -> None:
        self.config.refresh_interval_sec = sec
        self.config.save()
        self._on_save_settings(self.config, self._get_startup_state())
        self._render_body()

    def _toggle_show_bar_setting(self) -> None:
        self.config.show_taskbar_bar = not self.config.show_taskbar_bar
        self.config.save()
        self._on_save_settings(self.config, self._get_startup_state())

    def _toggle_only_used_setting(self) -> None:
        self.config.bar_only_used = not self.config.bar_only_used
        self.config.save()
        self._on_save_settings(self.config, self._get_startup_state())

    def _toggle_startup_setting(self) -> None:
        wanted = not self._get_startup_state()
        self._on_save_settings(self.config, wanted)

    def _render_settings_general(self, box: tk.Frame) -> None:
        pal = self._palette
        tk.Label(box, text="REFRESH INTERVAL", bg=pal.bg_elevated, fg=pal.text_muted, font=("Segoe UI Semibold", 7)).pack(anchor="w", pady=(0, 4))

        ref_opts = [("10", "10s"), ("15", "15s"), ("30", "30s"), ("60", "60s")]
        ref_img = render_multi_segmented_control(
            ref_opts,
            active_key=str(self.config.refresh_interval_sec),
            width=302,
            height=26,
            palette=pal,
            outer_fill=pal.bg_root,
        )
        ref_ph = ImageTk.PhotoImage(ref_img)
        self._photos.append(ref_ph)
        ref_lbl = tk.Label(box, image=ref_ph, bg=pal.bg_elevated, bd=0, takefocus=1, cursor="hand2")
        ref_lbl.pack(pady=(0, 10))
        ref_lbl.bind(
            "<Button-1>",
            lambda e: self._set_refresh_interval(int(ref_opts[max(0, min(3, int(e.x * 4 // 302)))][0])),
        )

        # Toggle switches replacing Win32 checkboxes
        row1 = tk.Frame(box, bg=pal.bg_elevated)
        row1.pack(fill="x", pady=4)
        tk.Label(row1, text="Show Taskbar Bar", bg=pal.bg_elevated, fg=pal.text_primary, font=("Segoe UI", 8)).pack(side="left")
        sw1 = self._make_toggle_switch_widget(row1, lambda: self.config.show_taskbar_bar, self._toggle_show_bar_setting)
        sw1.pack(side="right")
        reset_btn = self._make_action_button(
            row1,
            text="Reset Pos",
            width=66,
            height=20,
            command=self._on_reset_bar_pos,
            fill=pal.bg_pill,
            fg=pal.accent,
        )
        reset_btn.pack(side="right", padx=(0, 8))

        row2 = tk.Frame(box, bg=pal.bg_elevated)
        row2.pack(fill="x", pady=4)
        tk.Label(row2, text="Only show active/used tools", bg=pal.bg_elevated, fg=pal.text_primary, font=("Segoe UI", 8)).pack(side="left")
        self._make_toggle_switch_widget(row2, lambda: self.config.bar_only_used, self._toggle_only_used_setting).pack(side="right")

        row3 = tk.Frame(box, bg=pal.bg_elevated)
        row3.pack(fill="x", pady=(4, 10))
        tk.Label(row3, text="Start with Windows", bg=pal.bg_elevated, fg=pal.text_primary, font=("Segoe UI", 8)).pack(side="left")
        self._make_toggle_switch_widget(row3, self._get_startup_state, self._toggle_startup_setting).pack(side="right")

        tk.Label(
            box,
            text="OpenWebUI URL (optional)",
            bg=pal.bg_elevated,
            fg=pal.text_secondary,
            font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(2, 2))

        tk.Entry(
            box,
            textvariable=self._set_ow_url_var,
            bg=pal.bg_input,
            fg=pal.text_primary,
            insertbackground=pal.text_primary,
            relief="flat",
            highlightthickness=1,
            highlightbackground=pal.border_outer,
            highlightcolor=pal.focus_ring,
            font=("Segoe UI", 8),
        ).pack(fill="x", pady=(0, 6))

        tk.Label(
            box,
            text="OpenWebUI API Key (optional)",
            bg=pal.bg_elevated,
            fg=pal.text_secondary,
            font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(0, 2))

        tk.Entry(
            box,
            textvariable=self._set_ow_key_var,
            show="*",
            bg=pal.bg_input,
            fg=pal.text_primary,
            insertbackground=pal.text_primary,
            relief="flat",
            highlightthickness=1,
            highlightbackground=pal.border_outer,
            highlightcolor=pal.focus_ring,
            font=("Segoe UI", 8),
        ).pack(fill="x")

    def _apply_theme_choice(self, theme: str, color: str, opacity: float, rerender: bool = True, backdrop: str | None = None) -> None:
        self.config.bar_theme = theme
        if backdrop is not None:
            self.config.glass_backdrop = backdrop
        self.config.bar_color = color
        self.config.bar_opacity = opacity
        self.config.save()
        self.apply_theme(render_body=rerender)
        if self._on_theme_preview:
            self._on_theme_preview(theme, color, opacity)

    def _pick_theme_mode(self, mode: str) -> None:
        self._apply_theme_choice(mode, self.config.bar_color, self.config.bar_opacity, rerender=True)

    def _pick_theme_swatch(self, hex_col: str) -> None:
        new_theme = "color" if self.config.bar_theme == "transparent" else self.config.bar_theme
        self._apply_theme_choice(new_theme, hex_col, self.config.bar_opacity, rerender=True)

    def _pick_custom_theme_color(self) -> None:
        self._suspend_autohide = True
        try:
            _, hex_col = colorchooser.askcolor(
                color=self.config.bar_color,
                parent=self.win,
                title="Pick App Theme Color",
            )
            if hex_col:
                self._apply_theme_choice("color", hex_col.upper(), self.config.bar_opacity, rerender=True)
        finally:
            self._suspend_autohide = False
            self.win.focus_force()

    def _render_settings_theme(self, box: tk.Frame) -> None:
        from motion import FluentDropdown
        from settings_ui import GLASS_MATERIAL_OPTIONS

        pal = self._palette
        tk.Label(box, text="WINDOW SURFACE", bg=pal.bg_elevated, fg=pal.text_muted, font=("Segoe UI Semibold", 7)).pack(anchor="w", pady=(0, 4))
        cur_gb = self.config.glass_backdrop if self.config.bar_theme == "glass" else "solid"

        def _pick_surface(mat: str) -> None:
            self.config.glass_backdrop = mat
            self._apply_theme_choice("color" if mat == "solid" else "glass", self.config.bar_color, self.config.bar_opacity, rerender=True)

        FluentDropdown(
            box,
            GLASS_MATERIAL_OPTIONS,
            value=cur_gb,
            on_change=_pick_surface,
            palette=pal,
            width=302,
            height=28,
        ).pack(anchor="w", pady=(0, 10))

        tk.Label(box, text="COLOR & TINT", bg=pal.bg_elevated, fg=pal.text_muted, font=("Segoe UI Semibold", 7)).pack(anchor="w", pady=(0, 5))
        sw_row = tk.Frame(box, bg=pal.bg_elevated)
        sw_row.pack(fill="x", pady=(0, 10))
        cur_col = self.config.bar_color.upper()

        for _name, hex_col in THEME_SWATCHES:
            sel = cur_col == hex_col.upper()
            sw_lbl = tk.Label(sw_row, bg=pal.bg_elevated, bd=0, takefocus=1, cursor="hand2")
            sw_lbl.pack(side="left", padx=(0, 5))

            def _make_swatch_handlers(target_lbl: tk.Label, hc: str, is_sel: bool) -> None:
                def _draw(foc: bool = False) -> None:
                    im = render_color_swatch(hc, selected=is_sel, size=26, palette=pal, focused=foc)
                    ph = ImageTk.PhotoImage(im)
                    self._photos.append(ph)
                    target_lbl.configure(image=ph)

                target_lbl.bind("<Button-1>", lambda _e, c=hc: self._pick_theme_swatch(c))
                target_lbl.bind("<Return>", lambda _e, c=hc: self._pick_theme_swatch(c))
                target_lbl.bind("<space>", lambda _e, c=hc: self._pick_theme_swatch(c))
                target_lbl.bind("<FocusIn>", lambda _e: _draw(True))
                target_lbl.bind("<FocusOut>", lambda _e: _draw(False))
                _draw(False)

            _make_swatch_handlers(sw_lbl, hex_col, sel)

        pick_btn = self._make_action_button(
            sw_row,
            text="Custom...",
            width=68,
            height=26,
            command=self._pick_custom_theme_color,
            fill=pal.bg_pill,
            fg=pal.text_primary,
        )
        pick_btn.pack(side="right")

        op_lbl = tk.Label(
            box,
            text=f"Opacity ({int(round(self.config.bar_opacity * 100))}%)",
            bg=pal.bg_elevated,
            fg=pal.text_secondary,
            font=("Segoe UI", 8),
        )
        op_lbl.pack(anchor="w", pady=(0, 2))

        slider_w = 302
        slider_lbl = tk.Label(box, bg=pal.bg_elevated, bd=0, takefocus=1, cursor="hand2")
        slider_lbl.pack(fill="x")
        sl_state = {"focused": False}

        def _redraw_slider() -> None:
            op_lbl.configure(text=f"Opacity ({int(round(self.config.bar_opacity * 100))}%)")
            im = render_opacity_slider(
                self.config.bar_opacity,
                width=slider_w,
                height=24,
                palette=pal,
                focused=sl_state["focused"],
            )
            ph = ImageTk.PhotoImage(im)
            self._photos.append(ph)
            slider_lbl.configure(image=ph)

        def _set_from_x(px_x: int, commit: bool = False) -> None:
            pad_x = 9
            span = max(1, slider_w - pad_x * 2)
            t = max(0.0, min(1.0, (px_x - pad_x) / span))
            val = round(0.20 + t * 0.80, 2)
            val = max(0.20, min(1.0, round(val / 0.01) * 0.01))
            if abs(val - self.config.bar_opacity) >= 0.005 or commit:
                if callable(self._on_opacity_preview):
                    self._on_opacity_preview(val, commit)
                else:
                    self._apply_theme_choice(self.config.bar_theme, self.config.bar_color, val, rerender=False)
                _redraw_slider()

        def _step_op(delta: float) -> None:
            val = max(0.20, min(1.0, round(self.config.bar_opacity + delta, 2)))
            if callable(self._on_opacity_preview):
                self._on_opacity_preview(val, True)
            else:
                self._apply_theme_choice(self.config.bar_theme, self.config.bar_color, val, rerender=False)
            _redraw_slider()

        slider_lbl.bind("<ButtonPress-1>", lambda e: _set_from_x(e.x))
        slider_lbl.bind("<B1-Motion>", lambda e: _set_from_x(e.x))
        slider_lbl.bind("<ButtonRelease-1>", lambda e: _set_from_x(e.x, commit=True))
        slider_lbl.bind("<Left>", lambda _e: _step_op(-0.05))
        slider_lbl.bind("<Right>", lambda _e: _step_op(0.05))
        slider_lbl.bind("<Home>", lambda _e: _step_op(-1.0))
        slider_lbl.bind("<End>", lambda _e: _step_op(1.0))
        slider_lbl.bind("<FocusIn>", lambda _e: (sl_state.__setitem__("focused", True), _redraw_slider()))
        slider_lbl.bind("<FocusOut>", lambda _e: (sl_state.__setitem__("focused", False), _redraw_slider()))
        _redraw_slider()

    # MODERN COMPACT PROVIDERS TAB (NO EXCEL SPREADSHEET)
    def _render_settings_providers(self, box: tk.Frame) -> None:
        pal = self._palette
        s_row = tk.Frame(box, bg=pal.bg_elevated)
        s_row.pack(fill="x", pady=(0, 8))
        tk.Label(s_row, text="Search:", bg=pal.bg_elevated, fg=pal.text_secondary, font=("Segoe UI", 8)).pack(side="left", padx=(0, 6))
        se = tk.Entry(
            s_row,
            textvariable=self._prov_search_var,
            bg=pal.bg_input,
            fg=pal.text_primary,
            insertbackground=pal.text_primary,
            relief="flat",
            highlightthickness=1,
            highlightbackground=pal.border_outer,
            highlightcolor=pal.focus_ring,
            font=("Segoe UI", 8),
        )
        se.pack(side="left", fill="x", expand=True)
        se.bind("<KeyRelease>", lambda _e: self._refresh_provider_list())

        # Fixed-height internal scrollable viewport so popover never stretches to 1080px
        list_wrap = tk.Frame(box, bg=pal.bg_elevated, height=236)
        list_wrap.pack(fill="x")
        list_wrap.pack_propagate(False)

        self._prov_canvas = tk.Canvas(
            list_wrap,
            bg=pal.bg_elevated,
            bd=0,
            highlightthickness=0,
            height=236,
        )
        self._prov_canvas.pack(side="left", fill="both", expand=True)

        self._prov_list_frame = tk.Frame(self._prov_canvas, bg=pal.bg_elevated)
        self._prov_canvas.create_window(
            (0, 0),
            window=self._prov_list_frame,
            anchor="nw",
            width=302,
        )
        self._prov_list_frame.bind(
            "<Configure>",
            lambda _e: self._prov_canvas.configure(scrollregion=self._prov_canvas.bbox("all")) if self._prov_canvas else None,
        )
        self._refresh_provider_list()

    def _toggle_provider_enabled(self, pid: str) -> None:
        enabled = list(self.config.enabled_providers)
        if pid in enabled:
            if len(enabled) <= 1:
                return
            enabled.remove(pid)
            if pid in self.config.pinned_bar_providers:
                self.config.pinned_bar_providers = [p for p in self.config.pinned_bar_providers if p != pid]
            if self._settings_expanded_provider == pid:
                self._settings_expanded_provider = None
        else:
            enabled.append(pid)
        self.config.enabled_providers = enabled
        self.config.save()
        self._on_save_settings(self.config, self._get_startup_state())
        self._refresh_provider_list()

    def _toggle_provider_pinned(self, pid: str) -> None:
        pinned = list(self.config.pinned_bar_providers)
        if pid in pinned:
            pinned.remove(pid)
        else:
            if len(pinned) >= 8:
                return
            pinned.append(pid)
            if pid not in self.config.enabled_providers:
                self.config.enabled_providers.append(pid)
        self.config.pinned_bar_providers = pinned
        self.config.save()
        self._on_save_settings(self.config, self._get_startup_state())
        self._refresh_provider_list()

    def _toggle_provider_drawer(self, pid: str) -> None:
        self._commit_text_fields_if_open()
        self._settings_expanded_provider = None if self._settings_expanded_provider == pid else pid
        self._refresh_provider_list()

    def _refresh_provider_list(self) -> None:
        if self._prov_list_frame is None or not self._prov_list_frame.winfo_exists():
            return
        pal = self._palette
        for ch in self._prov_list_frame.winfo_children():
            ch.destroy()

        q = self._prov_search_var.get().strip().lower()
        enabled_set = set(self.config.enabled_providers)
        pinned_set = set(self.config.pinned_bar_providers)

        enabled_metas = []
        avail_metas = []
        for meta in PROVIDER_CATALOG:
            pid = meta.agent_id
            if q and q not in meta.display_name.lower() and q not in pid and q not in meta.category:
                continue
            if pid in enabled_set:
                enabled_metas.append(meta)
            else:
                avail_metas.append(meta)

        if enabled_metas:
            tk.Label(
                self._prov_list_frame,
                text=f"ENABLED ({len(enabled_metas)})",
                bg=pal.bg_elevated,
                fg=pal.text_muted,
                font=("Segoe UI Semibold", 7),
                anchor="w",
            ).pack(fill="x", pady=(0, 4))

            for meta in enabled_metas:
                pid = meta.agent_id
                is_open = self._settings_expanded_provider == pid
                prow = tk.Frame(self._prov_list_frame, bg=pal.bg_elevated, padx=4, pady=4, cursor="hand2")
                prow.pack(fill="x", pady=1)

                ic_img = render_provider_icon(pid, size=18, color=pal.text_primary)
                ic_ph = ImageTk.PhotoImage(ic_img)
                self._photos.append(ic_ph)
                ic_lbl = tk.Label(prow, image=ic_ph, bg=pal.bg_elevated, bd=0)
                ic_lbl.pack(side="left", padx=(0, 8))

                mid = tk.Frame(prow, bg=pal.bg_elevated)
                mid.pack(side="left", fill="x", expand=True)
                name_lbl = tk.Label(mid, text=meta.display_name, bg=pal.bg_elevated, fg=pal.text_primary, font=("Segoe UI Semibold", 9), anchor="w")
                name_lbl.pack(anchor="w")

                b_txt = format_token_goal_input(self.config.agent_5h_budgets.get(pid, meta.default_5h_budget))
                sub_parts = [f"5h {b_txt}"]
                if pid in pinned_set:
                    sub_parts.append("Pinned")
                if self.config.extra_paths.get(pid):
                    sub_parts.append("Custom path")
                sub_lbl = tk.Label(mid, text=" · ".join(sub_parts), bg=pal.bg_elevated, fg=pal.text_muted, font=("Segoe UI", 7), anchor="w")
                sub_lbl.pack(anchor="w")

                sw = self._make_toggle_switch_widget(
                    prow,
                    lambda p=pid: p in self.config.enabled_providers,
                    lambda p=pid: self._toggle_provider_enabled(p),
                )
                sw.pack(side="right", padx=(6, 0))

                for w in (prow, ic_lbl, mid, name_lbl, sub_lbl):
                    w.configure(cursor="hand2")
                    w.bind("<Button-1>", lambda _e, p=pid: self._toggle_provider_drawer(p))
                prow.configure(takefocus=1, highlightthickness=2, highlightbackground=pal.bg_elevated, highlightcolor=pal.focus_ring)
                prow.bind("<Return>", lambda _e, p=pid: self._toggle_provider_drawer(p))
                prow.bind("<space>", lambda _e, p=pid: self._toggle_provider_drawer(p))
                prow.bind("<FocusIn>", lambda _e, r=prow: r.configure(highlightbackground=pal.focus_ring))
                prow.bind("<FocusOut>", lambda _e, r=prow: r.configure(highlightbackground=pal.bg_elevated))

                if is_open:
                    _, drawer = self._make_rounded_panel(
                        self._prov_list_frame,
                        fill=pal.bg_root,
                        border=pal.border_divider,
                        radius=RADIUS_PANEL,
                        pad_x=8,
                        pad_y=7,
                        outer_pad_y=(2, 6),
                    )
                    d_r1 = tk.Frame(drawer, bg=pal.bg_root)
                    d_r1.pack(fill="x", pady=2)
                    tk.Label(d_r1, text="Pin on Taskbar", bg=pal.bg_root, fg=pal.text_secondary, font=("Segoe UI", 8)).pack(side="left")
                    self._make_toggle_switch_widget(
                        d_r1,
                        lambda p=pid: p in self.config.pinned_bar_providers,
                        lambda p=pid: self._toggle_provider_pinned(p),
                    ).pack(side="right")

                    d_r2 = tk.Frame(drawer, bg=pal.bg_root)
                    d_r2.pack(fill="x", pady=3)
                    tk.Label(d_r2, text="5h Budget", bg=pal.bg_root, fg=pal.text_secondary, font=("Segoe UI", 8)).pack(side="left")
                    tk.Entry(
                        d_r2,
                        textvariable=self._budget_vars[pid],
                        width=7,
                        bg=pal.bg_input,
                        fg=pal.text_primary,
                        insertbackground=pal.text_primary,
                        relief="flat",
                        highlightthickness=1,
                        highlightbackground=pal.border_outer,
                        highlightcolor=pal.focus_ring,
                        font=("Segoe UI", 8),
                    ).pack(side="right")

                    d_r3 = tk.Frame(drawer, bg=pal.bg_root)
                    d_r3.pack(fill="x", pady=(3, 0))
                    cur_paths = self.config.extra_paths.get(pid, [])
                    p_txt = cur_paths[0] if cur_paths else "Default location"
                    if len(p_txt) > 26:
                        p_txt = "..." + p_txt[-23:]
                    tk.Label(d_r3, text=p_txt, bg=pal.bg_root, fg=pal.text_muted, font=("Segoe UI", 7)).pack(side="left")
                    self._make_action_button(
                        d_r3,
                        text="Browse...",
                        width=62,
                        height=20,
                        command=lambda p=pid: self._browse_extra_path(p),
                        fill=pal.bg_pill,
                        fg=pal.accent,
                    ).pack(side="right")

        if avail_metas:
            tk.Label(
                self._prov_list_frame,
                text=f"AVAILABLE (CODEXBAR · {len(avail_metas)})",
                bg=pal.bg_elevated,
                fg=pal.text_muted,
                font=("Segoe UI Semibold", 7),
                anchor="w",
            ).pack(fill="x", pady=(10 if enabled_metas else 0, 4))

            for meta in avail_metas:
                pid = meta.agent_id
                arow = tk.Frame(self._prov_list_frame, bg=pal.bg_elevated, padx=4, pady=3)
                arow.pack(fill="x", pady=1)

                ic_img = render_provider_icon(pid, size=16, color=pal.text_muted)
                ic_ph = ImageTk.PhotoImage(ic_img)
                self._photos.append(ic_ph)
                tk.Label(arow, image=ic_ph, bg=pal.bg_elevated, bd=0).pack(side="left", padx=(0, 8))

                mid = tk.Frame(arow, bg=pal.bg_elevated)
                mid.pack(side="left", fill="x", expand=True)
                tk.Label(mid, text=meta.display_name, bg=pal.bg_elevated, fg=pal.text_primary, font=("Segoe UI", 8), anchor="w").pack(anchor="w")
                tk.Label(mid, text=_CAT_LABELS.get(meta.category, meta.category), bg=pal.bg_elevated, fg=pal.text_muted, font=("Segoe UI", 7), anchor="w").pack(anchor="w")

                self._make_action_button(
                    arow,
                    text="+ Add",
                    width=52,
                    height=22,
                    command=lambda p=pid: self._toggle_provider_enabled(p),
                    fill=pal.bg_pill,
                    fg=pal.accent,
                    bold=True,
                ).pack(side="right")

        if not enabled_metas and not avail_metas:
            tk.Label(
                self._prov_list_frame,
                text="No providers matched that filter.",
                bg=pal.bg_elevated,
                fg=pal.text_muted,
                font=("Segoe UI", 8),
            ).pack(pady=14)

    def _browse_extra_path(self, agent_id: str) -> None:
        self._suspend_autohide = True
        try:
            meta = PROVIDER_MAP.get(agent_id)
            title = meta.display_name if meta else agent_id
            chosen = filedialog.askdirectory(parent=self.win, title=f"Select log folder for {title}")
            if chosen:
                paths = list(self.config.extra_paths.get(agent_id, []))
                if chosen not in paths:
                    paths.insert(0, chosen)
                self.config.extra_paths[agent_id] = paths
                if agent_id not in self.config.enabled_providers:
                    self.config.enabled_providers.append(agent_id)
                self.config.save()
                self._on_save_settings(self.config, self._get_startup_state())
                self._refresh_provider_list()
        finally:
            self._suspend_autohide = False
            self.win.focus_force()

    def _export_json(self) -> None:
        if not self._report:
            return
        self._suspend_autohide = True
        try:
            dest = filedialog.asksaveasfilename(
                parent=self.win,
                title="Export Usage Snapshot",
                defaultextension=".json",
                initialfile=f"headroom_snapshot_{self._report.time_range}.json",
                filetypes=[("JSON files", "*.json")],
            )
            if dest:
                Path(dest).write_text(json.dumps(self._report.to_dict(), indent=2), encoding="utf-8")
        finally:
            self._suspend_autohide = False
            self.win.focus_force()

    def _save_settings_click(self) -> None:
        self._commit_text_fields_if_open()
        self.config.save()
        startup_wanted = self._get_startup_state()
        self._settings_open = False
        self._on_save_settings(self.config, startup_wanted)
        self.apply_theme(render_body=True)

    def destroy(self) -> None:
        self._destroyed = True
        self._hiding = False
        for ev_name, bid in getattr(self, "_wheel_bind_ids", []):
            try:
                self.root.unbind(ev_name, bid)
            except Exception:
                pass
        self._wheel_bind_ids = []
        for cancel_attr in ("_win_anim_cancel", "_body_slide_cancel"):
            cfn = getattr(self, cancel_attr, None)
            if cfn is not None:
                try:
                    cfn()
                except Exception:
                    pass
                setattr(self, cancel_attr, None)
        for job_attr in ("_pin_job", "_countdown_job", "_focus_out_job"):
            jid = getattr(self, job_attr, None)
            if jid is not None:
                try:
                    self.root.after_cancel(jid)
                except Exception:
                    pass
                setattr(self, job_attr, None)
        for sp_attr in ("_tab_spring", "_range_spring"):
            sp = getattr(self, sp_attr, None)
            if sp is not None:
                try:
                    sp.destroy()
                except Exception:
                    pass
                setattr(self, sp_attr, None)
        if hasattr(self, "_undo_toast") and self._undo_toast is not None:
            try:
                self._undo_toast.destroy()
            except Exception:
                pass
        if hasattr(self, "_backdrop_plate") and self._backdrop_plate is not None:
            try:
                self._backdrop_plate.destroy()
            except Exception:
                pass
        if self._sync_dialog is not None:
            try:
                self._sync_dialog.destroy()
            except Exception:
                pass
            self._sync_dialog = None
        try:
            self.win.destroy()
        except Exception:
            pass
