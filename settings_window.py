"""Standalone Settings window for AI Usage Monitor.

One click from the tray icon, the taskbar pill, or the popover Settings button
opens this window. It has an instant Search bar and a sidebar (General, Taskbar
pill, Providers, Alerts, Order, About) and reuses the existing settings pages
from settings_ui at a comfortable size.
"""

from __future__ import annotations

import sys
import time
import tkinter as tk
import types
from dataclasses import dataclass
from typing import Any, Callable

from PIL import ImageTk

from claude_live import find_alternate_browser
from config import APP_VERSION
from icons import (
    render_circle_button,
    render_color_swatch,
    render_glass_text,
    render_multi_segmented_control,
    render_nav_icon,
    render_opacity_slider,
    render_provider_icon,
    render_rounded_button,
    render_segmented_control_animated,
    render_sidebar_nav_item,
    render_status_badge,
)
from motion import (
    FloatingUndoToast,
    FluentDropdown,
    GlassBackdropPlate,
    SpringAnimator,
    animate_fade_slide,
    animate_window_alpha,
    apply_win11_backdrop,
    bind_frameless_drag,
    create_frameless_drag_handlers,
    ensure_frameless_focus,
    prefers_reduced_motion,
)
from settings_ui import (
    GLASS_MATERIAL_OPTIONS,
    render_settings_about_page,
    render_settings_alerts_page,
    render_settings_order_page,
    render_settings_pill_page,
    render_settings_providers_page,
)
from theme import RADIUS_CONTROL, RADIUS_MD, RADIUS_PANEL, RADIUS_PILL, RADIUS_SM, glass_key_for, is_light_surface

WIN_W = 660
WIN_H = 650
SIDEBAR_W = 196
CONTENT_PAD = 22
PAGE_W = WIN_W - SIDEBAR_W - 2 * CONTENT_PAD  # 420
CARD_PAD_X = 14
SEG_W = (PAGE_W - 8) - 2 * CARD_PAD_X - 4  # 380 strictly inside 384px card interior

PAGES: list[tuple[str, str, str]] = [
    ("general", "General", "Window surface, readouts, and startup"),
    ("pill", "Widgets", "Bar, floating bubble, style, and readouts"),
    ("providers", "Providers", "Accounts, Claude OAuth, names, colors and log folders"),
    ("alerts", "Alerts", "When to notify you about limits"),
    ("order", "Order", "Which rows come first"),
    ("about", "About", f"Version {APP_VERSION}"),
]
PAGE_KEYS = [p[0] for p in PAGES]
SIDEBAR_SECTIONS: list[tuple[str, tuple[str, ...]]] = [
    ("APPEARANCE", ("general", "pill")),
    ("ACCOUNTS", ("providers", "order")),
    ("SYSTEM", ("alerts", "about")),
]
PAGE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "general": ("general", "theme", "surface", "glass", "solid", "mica", "mica alt", "acrylic", "backdrop", "material", "color", "tint", "swatch", "custom", "readout", "range", "5h", "7d", "30d", "all time", "startup", "windows", "pin", "data folder"),
    "pill": ("widgets", "widget", "bubble", "bar", "display", "dock", "edge", "pill", "taskbar", "theme box", "tinted box", "warm sand", "blend", "opacity", "size", "width", "mode", "decimal", "monochrome", "compact", "floating", "draggable", "refresh", "reset position", "startup"),
    "providers": ("provider", "account", "name", "short label", "color", "show in popup", "show in pill", "notifications", "decimals", "pool", "antigravity", "openwebui", "url", "log", "folder", "browse", "cap", "claude", "pro", "max", "oauth", "sign in", "sign out", "add account", "manual", "browser", "credential"),
    "alerts": ("alert", "toast", "notification", "50%", "70%", "80%", "90%", "95%", "10%", "reset", "unused", "shrank", "test"),
    "order": ("order", "sort", "hide", "unconfigured", "move", "up", "down", "show", "pill"),
    "about": ("about", "version", "update", "report", "diagnostic", "copy", "quit", "privacy"),
}


def filter_settings_pages(query: str) -> list[tuple[str, str, str]]:
    """Return PAGES whose title, subtitle, or keywords match query."""
    q = (query or "").strip().lower()
    if not q:
        return list(PAGES)
    out: list[tuple[str, str, str]] = []
    for key, label, subtitle in PAGES:
        hay = " ".join((key, label, subtitle, *PAGE_KEYWORDS.get(key, ()))).lower()
        if all(tok in hay for tok in q.split()):
            out.append((key, label, subtitle))
    return out


@dataclass
class SettingsActions:
    """App callbacks the window needs (all run on the Tk thread)."""

    select_theme: Callable[[str, str | None], None]
    select_display_mode: Callable[[str], None]
    select_range: Callable[[str], None]
    toggle_bar: Callable[[], None]
    get_bar_visible: Callable[[], bool]
    toggle_pin: Callable[[], None]
    get_pinned: Callable[[], bool]
    toggle_startup: Callable[[], None]
    get_startup: Callable[[], bool]
    open_data_dir: Callable[[], None]
    claude_sign_in: Callable[..., Any]
    claude_sign_out: Callable[..., Any]
    claude_refresh: Callable[..., Any]
    get_claude_status: Callable[[], Any]
    get_claude_statuses: Callable[[], dict[str, Any]] | None = None
    claude_restore: Callable[[str, Any], Any] | None = None
    claude_cancel_sign_in: Callable[..., Any] | None = None
    claude_reopen_browser: Callable[..., Any] | None = None
    remove_account: Callable[[str, str], Any] | None = None
    restore_account: Callable[[Any], Any] | None = None
    select_backdrop: Callable[[str], None] | None = None
    preview_opacity: Callable[[float, bool], None] | None = None
    toggle_bubble: Callable[[], None] | None = None
    get_bubble_visible: Callable[[], bool] | None = None


# Flyout helpers that must draw into THIS window (they keep images on self._photos
# or parent dialogs to self.win), so they are re-bound to the host.
_HOST_BOUND = {
    "_make_rounded_panel",
    "_make_action_button",
    "_make_toggle_switch_widget",
    "_pick_custom_theme_color",
    "_browse_extra_path",
    "_open_quota_sync_dialog",
    "_open_connect_hub",
    "_toggle_row_visibility_with_undo",
    "_remove_account_with_undo",
    "_remove_quota_account_with_undo",
    "_reset_bar_pos_with_undo",
}
# Flyout actions that change settings without redrawing this window themselves.
_RERENDER_AFTER = {
    "_apply_theme_choice",
    "_pick_custom_theme_color",
    "_browse_extra_path",
}
_HOST_OWN = {"win", "_photos", "_sw", "_fly", "_prov_canvas", "_glass_btn_targets"}


class _PageHost:
    """Stands in for MonitorFlyout so settings_ui pages render into the window."""

    def __init__(self, sw: "SettingsWindow", flyout: Any) -> None:
        object.__setattr__(self, "_sw", sw)
        object.__setattr__(self, "_fly", flyout)
        object.__setattr__(self, "_photos", [])
        object.__setattr__(self, "_glass_btn_targets", [])
        object.__setattr__(self, "win", sw.win)
        object.__setattr__(self, "_prov_canvas", None)
        object.__setattr__(self, "_settings_control_w", SEG_W)
        object.__setattr__(self, "_settings_card_control_w", SEG_W)

    def __getattr__(self, name: str) -> Any:
        fly = object.__getattribute__(self, "_fly")
        sw = object.__getattribute__(self, "_sw")
        if name in _HOST_BOUND:
            fn = getattr(type(fly), name)
            bound = types.MethodType(fn, self)
        else:
            bound = getattr(fly, name)
        if name in _RERENDER_AFTER and callable(bound):
            def _wrapped(*a: Any, _f: Callable[..., Any] = bound, **kw: Any) -> Any:
                try:
                    return _f(*a, **kw)
                finally:
                    sw.schedule_render()
            return _wrapped
        return bound

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _HOST_OWN:
            object.__setattr__(self, name, value)
        else:
            setattr(object.__getattribute__(self, "_fly"), name, value)

    # Overrides used by settings_ui
    def _render_body(self) -> None:
        object.__getattribute__(self, "_sw").schedule_render()

    def _make_settings_viewport(self, box: tk.Frame, width: int = 302, height: int = 264) -> tk.Frame:
        # The whole window scrolls, so a page's own "viewport" is just a frame in place.
        frame = tk.Frame(box, bg=str(box.cget("bg")))
        frame.pack(fill="x")
        return frame

    def _commit_text_fields_if_open(self) -> None:
        fly = object.__getattribute__(self, "_fly")
        was = fly._settings_open
        fly._settings_open = True
        try:
            fly._commit_text_fields_if_open()
        finally:
            fly._settings_open = was

    def show_undo_toast(self, message: str, on_undo: Callable[[], None], duration_ms: int = 5000) -> None:
        object.__getattribute__(self, "_sw").show_undo_toast(message, on_undo, duration_ms=duration_ms)


class SettingsWindow:
    def __init__(
        self,
        root: tk.Tk,
        flyout: Any,
        actions: SettingsActions,
        on_closed: Callable[[], None] | None = None,
        icon_path: str | None = None,
    ) -> None:
        self.root = root
        self.flyout = flyout
        self.actions = actions
        self._on_closed = on_closed
        self._icon_path = icon_path
        self.win: tk.Toplevel | None = None
        self.page = "general"
        self._render_job: str | None = None
        self._tick_job: str | None = None
        self._page_inner: tk.Frame | None = None
        self._canvas: tk.Canvas | None = None
        self._host: _PageHost | None = None
        self._nav_photos: list[ImageTk.PhotoImage] = []
        self._search_var = tk.StringVar(master=self.root, value="")
        self._search_placeholder = "Search settings..."
        self._search_is_placeholder = False
        self._new_claude_name_var = tk.StringVar(master=self.root, value="")
        self._adding_claude = False
        self._nav_list_frame: tk.Frame | None = None
        self._undo_toast: FloatingUndoToast | None = None
        self._active_toast: dict[str, Any] | None = None
        self._copied_link_for: str = ""
        self._search_entry: tk.Entry | None = None
        self._search_had_focus = False
        self._shell_built = False
        self._last_pal_sig: tuple[Any, ...] | None = None
        self._last_titlebar_light: bool | None = None
        self._last_nav_keys: tuple[str, ...] = ()
        self._nav_rows: dict[str, dict[str, Any]] = {}
        self._hovered_nav_key: str | None = None
        self._page_anim_cancel: Callable[[], None] | None = None
        self._win_anim_cancel: Callable[[], None] | None = None
        self._polarity_anim_cancel: Callable[[], None] | None = None
        self._last_providers_sig: tuple[object, ...] | None = None
        self._open_reveal_job: str | None = None
        self._hdr_anim_cancels: list[Callable[[], None]] = []
        self._backdrop_plate: GlassBackdropPlate | None = None
        self._outer_frame: tk.Frame | None = None
        self._inner_shell: tk.Frame | None = None
        self._search_panel_wrap: tk.Frame | None = None
        self._side_head_div: tk.Frame | None = None
        self._hdr_div: tk.Frame | None = None
        self._sb_cv: tk.Canvas | None = None
        self._sb_thumb: int | None = None
        self._sb_cap_t: int | None = None
        self._sb_cap_b: int | None = None
        self._last_light_color: str = "#F1F5F9"
        self._footer_surface_dd: FluentDropdown | None = None
        self._footer_polarity_lbl: tk.Label | None = None
        self._footer_status_lbl: tk.Label | None = None
        self._footer_polarity_photo: ImageTk.PhotoImage | None = None
        self._footer_status_photo: ImageTk.PhotoImage | None = None
        self._hdr_title_photo: ImageTk.PhotoImage | None = None
        self._side_brand_photo: ImageTk.PhotoImage | None = None
        self._side_sub_photo: ImageTk.PhotoImage | None = None
        self._side_logo_photo: ImageTk.PhotoImage | None = None
        self._page_sub_lbl: tk.Label | None = None
        self._close_btn: tk.Label | None = None
        self._close_btn_state: dict[str, bool] = {"hover": False, "pressed": False, "focused": False}
        self._close_btn_photo: ImageTk.PhotoImage | None = None
        self._done_btn_state: dict[str, bool] = {"hover": False, "pressed": False, "focused": False}
        self._done_btn_photo: ImageTk.PhotoImage | None = None
        self._sidebar: tk.Frame | None = None
        self._divider: tk.Frame | None = None
        self._main: tk.Frame | None = None
        self._side_head: tk.Frame | None = None
        self._side_head_inner: tk.Frame | None = None
        self._side_logo_lbl: tk.Label | None = None
        self._side_brand_col: tk.Frame | None = None
        self._side_title: tk.Label | None = None
        self._side_sub: tk.Label | None = None
        self._side_foot: tk.Frame | None = None
        self._side_ver: tk.Label | None = None
        self._search_wrap: tk.Frame | None = None
        self._search_card_outer: tk.Frame | None = None
        self._nav_card_outer: tk.Frame | None = None
        self._search_icon: tk.Label | None = None
        self._search_clear_btn: tk.Label | None = None
        self._side_icon_photos: dict[str, ImageTk.PhotoImage] = {}
        self._hdr: tk.Frame | None = None
        self._hdr_title: tk.Label | None = None
        self._hdr_sub: tk.Label | None = None
        self._footer: tk.Frame | None = None
        self._footer_div: tk.Frame | None = None
        self._footer_done_btn: tk.Label | None = None
        self._footer_hint: tk.Label | None = None
        self._scroll_wrap: tk.Frame | None = None
        self._page_win_id: int | None = None
        self._last_page: str | None = None

    # Public API
    def is_open(self) -> bool:
        try:
            return self.win is not None and bool(self.win.winfo_exists())
        except Exception:
            return False

    def open(self, page: str | None = None) -> None:
        if page == "claude":
            self.page = "providers"
        elif page in PAGE_KEYS:
            self.page = page  # type: ignore[assignment]
        if self.is_open():
            assert self.win is not None
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
            self.render()
            return
        self.flyout._init_settings_vars()
        self.win = tk.Toplevel(self.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.title("Settings")
        self.win.resizable(False, True)
        self.win.minsize(WIN_W, 480)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Escape>", lambda _e: self.close())
        self.win.bind("<ButtonPress-1>", lambda _e: ensure_frameless_focus(self.win), add="+")
        self.win.bind("<MouseWheel>", self._on_wheel)
        self.win.bind("<Button-4>", lambda e: self._scroll(-1))
        self.win.bind("<Button-5>", lambda e: self._scroll(1))
        self.win.bind("<Control-Tab>", lambda _e: self._cycle(1))
        self.win.bind("<Control-Shift-Tab>", lambda _e: self._cycle(-1))
        if self._icon_path:
            try:
                self.win.iconbitmap(self._icon_path)
            except Exception:
                pass
        self._backdrop_plate = GlassBackdropPlate(self.root)

        def _in_drag_zone(_xr: int, yr: int) -> bool:
            if self.win is None or not self.win.winfo_exists():
                return False
            try:
                y_rel = int(yr) - int(self.win.winfo_rooty())
                win_h = max(120, int(self.win.winfo_height() or WIN_H))
                return y_rel <= 58 or y_rel >= (win_h - 54)
            except Exception:
                return False

        dp_press, dp_motion, dp_release = create_frameless_drag_handlers(
            self.win,
            plate=self._backdrop_plate,
            can_start=_in_drag_zone,
        )
        self._backdrop_plate.bind_forwarding(
            on_click=lambda _x, _y: ensure_frameless_focus(self.win),
            on_wheel=self._on_wheel,
            on_drag_press=dp_press,
            on_drag_motion=dp_motion,
            on_drag_release=dp_release,
        )
        self._host = _PageHost(self, self.flyout)
        wl, wt, wr, wb = 0, 0, self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        if sys.platform == "win32":
            try:
                wa = ctypes.wintypes.RECT()
                if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(wa), 0) and wa.right > wa.left and wa.bottom > wa.top:
                    wl, wt, wr, wb = int(wa.left), int(wa.top), int(wa.right), int(wa.bottom)
            except Exception:
                pass
        eff_w = min(WIN_W, max(560, (wr - wl) - 32))
        eff_h = min(WIN_H, max(480, (wb - wt) - 48))
        x = wl + ((wr - wl) - eff_w) // 2
        y = max(wt + 24, wt + ((wb - wt) - eff_h) // 2)
        if self.flyout.is_visible() and self.flyout.config.pinned:
            try:
                fx = int(self.flyout.win.winfo_x())
                if fx > wl + eff_w + 16:
                    x = fx - eff_w - 12
            except Exception:
                pass
        x = max(wl + 8, min(wr - eff_w - 8, x))
        self.geometry_y = y
        self.win.geometry(f"{eff_w}x{eff_h}+{x}+{y}")
        self.flyout._external_settings_win = self.win  # type: ignore[attr-defined]
        self._build_shell()
        self.render()
        self.win.update_idletasks()
        self._backdrop_plate.attach(self.win)
        self._apply_dark_titlebar(force=True)
        plate_win = self._backdrop_plate.win
        plate_active = bool(self._backdrop_plate._active)
        try:
            self.win.attributes("-alpha", 0.0)
            if plate_active and plate_win is not None and plate_win.winfo_exists():
                plate_win.attributes("-alpha", 0.0)
        except Exception:
            pass
        self.win.deiconify()
        if sys.platform == "win32":
            try:
                wid = int(self.win.winfo_id())
                hwnd = int(ctypes.windll.user32.GetAncestor(wid, 2) or wid)
                if hwnd:
                    ctypes.windll.user32.SetWindowPos(
                        ctypes.wintypes.HWND(hwnd),
                        0,
                        x,
                        y,
                        eff_w,
                        eff_h,
                        0x0004 | 0x0040,  # SWP_NOZORDER | SWP_SHOWWINDOW
                    )
                    ctypes.windll.dwmapi.DwmFlush()
            except Exception:
                pass
        if plate_active and self._backdrop_plate is not None:
            self._backdrop_plate.sync(self.win, x, y, eff_w, eff_h, visible=True, topmost=False, fade_in=True)
        self.win.lift()
        ensure_frameless_focus(self.win)
        if self._win_anim_cancel is not None:
            self._win_anim_cancel()
        if self._open_reveal_job is not None:
            try:
                self.root.after_cancel(self._open_reveal_job)
            except Exception:
                pass
            self._open_reveal_job = None

        def _start_reveal() -> None:
            self._open_reveal_job = None
            if not self.is_open() or self.win is None:
                return
            self._win_anim_cancel = animate_window_alpha(
                self.win,
                0.0,
                1.0,
                duration_ms=140,
                companion=(plate_win if plate_active else None),
            )

        try:
            self._open_reveal_job = self.root.after(16, _start_reveal)
        except Exception:
            _start_reveal()
        self._schedule_tick()

    def close(self, animate: bool = False) -> None:
        if not self.is_open():
            return
        if animate and self.win is not None:
            plate_win = self._backdrop_plate.win if self._backdrop_plate is not None else None
            if self._win_anim_cancel is not None:
                try:
                    self._win_anim_cancel()
                except Exception:
                    pass
            try:
                cur_a = float(self.win.attributes("-alpha"))
            except Exception:
                cur_a = 1.0
            self._win_anim_cancel = animate_window_alpha(
                self.win,
                cur_a,
                0.0,
                duration_ms=110,
                companion=plate_win,
                on_complete=lambda: self.close(animate=False),
            )
            return
        assert self.win is not None and self._host is not None
        try:
            self._host._commit_text_fields_if_open()
            self.flyout.config.save()
            self.flyout._on_save_settings(self.flyout.config, self.actions.get_startup())
        except Exception:
            pass
        for job in (self._render_job, self._tick_job, self._open_reveal_job):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
        self._open_reveal_job = None
        self._render_job = self._tick_job = None
        self._cancel_page_anims()
        if self._win_anim_cancel is not None:
            try:
                self._win_anim_cancel()
            except Exception:
                pass
            self._win_anim_cancel = None
        self._open_reveal_job = None
        if self._backdrop_plate is not None:
            try:
                self._backdrop_plate.detach()
            except Exception:
                pass
            try:
                self._backdrop_plate.destroy()
            except Exception:
                pass
            self._backdrop_plate = None
        if self._undo_toast is not None:
            try:
                self._undo_toast.destroy()
            except Exception:
                pass
            self._undo_toast = None
        try:
            self.win.destroy()
        except Exception:
            pass
        self.win = None
        if getattr(self.flyout, "_external_settings_win", None) is not None:
            self.flyout._external_settings_win = None  # type: ignore[attr-defined]
        self._host = None
        self._nav_list_frame = None
        self._search_entry = None
        self._shell_built = False
        self._last_pal_sig = None
        self._last_titlebar_light = None
        self._last_titlebar_sig = None
        self._last_nav_keys = ()
        self._nav_rows.clear()
        self._last_page = None
        self._last_providers_sig = None
        self._outer_frame = None
        self._inner_shell = None
        self._search_panel_wrap = None
        self._side_head_div = None
        self._hdr_div = None
        self._sb_cv = None
        self._footer_surface_dd = None
        self._footer_polarity_lbl = None
        self._footer_status_lbl = None
        self._page_sub_lbl = None
        self._close_btn = None
        self._footer_done_btn = None
        self._sidebar = None
        self._main = None
        self._scroll_wrap = None
        self._page_inner = None
        self._canvas = None
        self._page_win_id = None
        if self._on_closed:
            self._on_closed()

    def _cancel_page_anims(self) -> None:
        if self._polarity_anim_cancel is not None:
            try:
                self._polarity_anim_cancel()
            except Exception:
                pass
            self._polarity_anim_cancel = None
        if self._page_anim_cancel is not None:
            try:
                self._page_anim_cancel()
            except Exception:
                pass
            self._page_anim_cancel = None
        for cancel in self._hdr_anim_cancels:
            try:
                cancel()
            except Exception:
                pass
        self._hdr_anim_cancels.clear()
        for info in self._nav_rows.values():
            c = info.get("cancel_anim")
            if c is not None:
                try:
                    c()
                except Exception:
                    pass
                info["cancel_anim"] = None

    def schedule_render(self) -> None:
        if not self.is_open() or self._render_job is not None:
            return
        self._render_job = self.root.after(10, self._do_scheduled_render)

    def _providers_data_sig(self) -> tuple[object, ...]:
        """Compute lightweight signature of visible Providers data to skip redundant rebuilds."""
        fly = self.flyout
        sel_key = str(getattr(fly, "_settings_selected_row_key", "") or "")
        rep = getattr(fly, "_report", None)
        rows = getattr(rep, "account_rows", None) or []
        row_sig: list[tuple[object, ...]] = []
        for r in rows:
            w5 = getattr(r, "w5h", None)
            w7 = getattr(r, "w7d", None)
            u5 = round(float(w5.used_percent), 1) if (w5 is not None and w5.used_percent is not None) else None
            u7 = round(float(w7.used_percent), 1) if (w7 is not None and w7.used_percent is not None) else None
            row_sig.append((
                str(getattr(r, "row_key", "")),
                str(getattr(r, "status_word", "")),
                u5,
                u7,
                str(getattr(r, "short_label", "")),
                str(getattr(r, "display_name", "")),
            ))
        st_fn = self.actions.get_claude_statuses
        st_sig: list[tuple[object, ...]] = []
        if callable(st_fn):
            try:
                st_map = st_fn() or {}
                for k in sorted(st_map.keys()):
                    st = st_map[k]
                    st_sig.append((
                        str(k),
                        bool(getattr(st, "signed_in", False)),
                        bool(getattr(st, "signing_in", False)),
                        str(getattr(st, "last_error", "") or ""),
                    ))
            except Exception:
                pass
        return (sel_key, tuple(row_sig), tuple(st_sig))

    def notify_data_changed(self) -> None:
        """New report or Claude status: redraw pages that show live data, unless unchanged or typing."""
        if not self.is_open() or self.page not in ("providers",):
            return
        if self._typing():
            return
        if self._providers_data_sig() == self._last_providers_sig:
            return
        self.schedule_render()

    # Rendering
    def _do_scheduled_render(self) -> None:
        self._render_job = None
        self.render()

    def _typing(self) -> bool:
        try:
            w = self.win.focus_get() if self.win else None
        except Exception:
            return False
        return isinstance(w, (tk.Entry, tk.Text))

    def _pane_bg(self, pal: Any) -> str:
        """Full-window glass key on real Win11 glass, else opaque pal.bg_root."""
        real_glass = (pal.bar_theme == "glass" and str(getattr(pal, "glass_backdrop", "mica")) != "solid")
        return glass_key_for(bool(pal.is_light)) if real_glass else pal.bg_root

    def _sidebar_colors(self, pal: Any) -> tuple[str, str]:
        """Return (sidebar_outer_bg, sidebar_item_idle_bg) with opaque carded nav items."""
        return (self._pane_bg(pal), pal.bg_elevated)

    def _clamp_scrollregion(self) -> None:
        if self._canvas is None or not self._canvas.winfo_exists():
            return
        try:
            bbox = self._canvas.bbox("all")
            if bbox:
                self._canvas.configure(scrollregion=(0, 0, max(PAGE_W, int(bbox[2])), max(1, int(bbox[3]))))
        except Exception:
            pass

    def _build_shell(self) -> None:
        if self._shell_built or not self.is_open() or self._host is None:
            return
        assert self.win is not None
        pal = self.flyout._palette
        pane_bg = self._pane_bg(pal)
        self.win.configure(bg=pane_bg)

        outer_frame = tk.Frame(self.win, bg=pal.border_outer)
        outer_frame.pack(fill="both", expand=True)
        inner_shell = tk.Frame(outer_frame, bg=pane_bg)
        inner_shell.pack(fill="both", expand=True, padx=1, pady=1)
        self._outer_frame = outer_frame
        self._inner_shell = inner_shell

        sidebar = tk.Frame(inner_shell, bg=pane_bg, width=SIDEBAR_W)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        divider = tk.Frame(inner_shell, bg=pal.border_divider, width=1)
        divider.pack(side="left", fill="y")
        main = tk.Frame(inner_shell, bg=pane_bg)
        main.pack(side="left", fill="both", expand=True)

        self._sidebar = sidebar
        self._divider = divider
        self._main = main
        sidebar.bind("<Leave>", self._on_sidebar_leave, add="+")

        self._render_sidebar(sidebar, pal, pane_bg)

        hdr = tk.Frame(main, bg=pane_bg, height=56)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        hdr_inner = tk.Frame(hdr, bg=pane_bg)
        hdr_inner.pack(fill="both", expand=True, padx=(CONTENT_PAD, 14))
        hdr_title = tk.Label(hdr_inner, text="", bg=pane_bg, bd=0, anchor="w")
        hdr_title.pack(side="left", anchor="center")

        close_btn = tk.Label(hdr_inner, bg=pane_bg, bd=0, padx=0, pady=0, takefocus=1, highlightthickness=0, cursor="hand2")
        close_btn.pack(side="right", anchor="center")
        hdr_div = tk.Frame(main, bg=pal.border_divider, height=1)
        hdr_div.pack(fill="x")
        self._close_btn = close_btn
        self._hdr_text = hdr_inner
        self._hdr = hdr
        self._hdr_title = hdr_title
        self._hdr_sub = None
        self._hdr_div = hdr_div

        def _c_enter(_e: tk.Event) -> None:
            self._close_btn_state["hover"] = True
            self._render_close_button()

        def _c_leave(_e: tk.Event) -> None:
            self._close_btn_state["hover"] = False
            self._close_btn_state["pressed"] = False
            self._render_close_button()

        def _c_press(_e: tk.Event) -> None:
            self._close_btn_state["pressed"] = True
            self._render_close_button()

        def _c_release(_e: tk.Event) -> None:
            was = self._close_btn_state["pressed"]
            self._close_btn_state["pressed"] = False
            self._render_close_button()
            if was:
                self.close(animate=True)

        close_btn.bind("<Enter>", _c_enter)
        close_btn.bind("<Leave>", _c_leave)
        close_btn.bind("<ButtonPress-1>", _c_press)
        close_btn.bind("<ButtonRelease-1>", _c_release)
        close_btn.bind("<FocusIn>", lambda _e: (self._close_btn_state.__setitem__("focused", True), self._render_close_button()))
        close_btn.bind("<FocusOut>", lambda _e: (self._close_btn_state.__setitem__("focused", False), self._render_close_button()))
        close_btn.bind("<Return>", lambda _e: self.close(animate=True))
        close_btn.bind("<space>", lambda _e: self.close(animate=True))
        self._render_close_button()

        footer = tk.Frame(main, bg=pane_bg)
        footer.pack(side="bottom", fill="x", padx=CONTENT_PAD, pady=(8, 14))
        footer_div = tk.Frame(main, bg=pal.border_divider, height=1)
        footer_div.pack(side="bottom", fill="x")
        done_btn = tk.Label(footer, bg=pane_bg, bd=0, padx=0, pady=0, takefocus=1, highlightthickness=0, cursor="hand2")
        done_btn.pack(side="right")
        self._footer_done_btn = done_btn

        def _d_enter(_e: tk.Event) -> None:
            self._done_btn_state["hover"] = True
            self._update_done_button_in_place(self.flyout._palette)

        def _d_leave(_e: tk.Event) -> None:
            self._done_btn_state["hover"] = False
            self._done_btn_state["pressed"] = False
            self._update_done_button_in_place(self.flyout._palette)

        def _d_press(_e: tk.Event) -> None:
            self._done_btn_state["pressed"] = True
            self._update_done_button_in_place(self.flyout._palette)

        def _d_release(_e: tk.Event) -> None:
            was = self._done_btn_state["pressed"]
            self._done_btn_state["pressed"] = False
            self._update_done_button_in_place(self.flyout._palette)
            if was:
                self.close(animate=True)

        done_btn.bind("<Enter>", _d_enter)
        done_btn.bind("<Leave>", _d_leave)
        done_btn.bind("<ButtonPress-1>", _d_press)
        done_btn.bind("<ButtonRelease-1>", _d_release)
        done_btn.bind("<FocusIn>", lambda _e: (self._done_btn_state.__setitem__("focused", True), self._update_done_button_in_place(self.flyout._palette)))
        done_btn.bind("<FocusOut>", lambda _e: (self._done_btn_state.__setitem__("focused", False), self._update_done_button_in_place(self.flyout._palette)))
        done_btn.bind("<Return>", lambda _e: self.close(animate=True))
        done_btn.bind("<space>", lambda _e: self.close(animate=True))
        self._update_done_button_in_place(pal)

        footer_hint = tk.Label(
            footer, text="Changes apply right away · Esc closes",
            bg=pane_bg, fg=pal.text_muted, font=("Segoe UI", 8),
        )
        footer_hint.pack(side="left")
        self._footer = footer
        self._footer_div = footer_div
        self._footer_hint = footer_hint

        drag_handles: list[tk.Widget] = [hdr, hdr_inner, hdr_title, footer, footer_hint]
        for dh in (
            self._side_head,
            self._side_head_inner,
            self._side_logo_lbl,
            self._side_brand_col,
            self._side_title,
            self._side_sub,
        ):
            if dh is not None:
                drag_handles.append(dh)
        bind_frameless_drag(self.win, drag_handles, plate=self._backdrop_plate)

        wrap = tk.Frame(main, bg=pane_bg)
        wrap.pack(fill="both", expand=True, padx=(CONTENT_PAD, 4), pady=(10, 0))
        sb_cv = tk.Canvas(wrap, bg=pane_bg, width=6, bd=0, highlightthickness=0, cursor="hand2")
        sb_cv.pack(side="right", fill="y", padx=(0, 3), pady=4)
        self._sb_cv = sb_cv
        self._sb_cap_t = sb_cv.create_oval(1, 0, 5, 4, fill=pal.border_outer, outline="")
        self._sb_thumb = sb_cv.create_rectangle(1, 2, 5, 2, fill=pal.border_outer, outline="")
        self._sb_cap_b = sb_cv.create_oval(1, 0, 5, 4, fill=pal.border_outer, outline="")
        canvas = tk.Canvas(wrap, bg=pane_bg, bd=0, highlightthickness=0, width=PAGE_W - 8, height=200, yscrollincrement=14, yscrollcommand=self._update_scrollbar)
        canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(canvas, bg=pane_bg)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw", width=PAGE_W - 8)
        inner.bind("<Configure>", lambda _e: self._clamp_scrollregion())
        canvas.bind("<Configure>", lambda _e: self._update_scrollbar())
        self._scroll_wrap = wrap
        self._canvas = canvas
        self._host._prov_canvas = canvas
        self._page_inner = inner
        self._page_win_id = win_id

        self._undo_toast = FloatingUndoToast(main, palette=pal, bottom_margin=54, width=min(360, PAGE_W))
        self._last_pal_sig = (
            pal.bg_root, pal.bg_elevated, pal.accent, pal.is_light,
            pal.bar_theme, pal.glass_backdrop, pal.bar_color,
        )
        self._shell_built = True

    def _update_scrollbar(self, *_args: object) -> None:
        sb = self._sb_cv
        cv = self._canvas
        if sb is None or cv is None or not (sb.winfo_exists() and cv.winfo_exists()):
            return
        try:
            first, last = cv.yview()
            th = max(1, int(sb.winfo_height() or cv.winfo_height()))
            if (last - first) >= 0.995:
                for iid in (self._sb_cap_t, self._sb_thumb, self._sb_cap_b):
                    if iid is not None:
                        sb.coords(iid, 1, 0, 5, 0)
                return
            y0 = int(round(first * th))
            y1 = min(th, max(y0 + 28, int(round(last * th))))
            if self._sb_cap_t is not None:
                sb.coords(self._sb_cap_t, 1, y0, 5, min(th, y0 + 4))
            if self._sb_thumb is not None:
                sb.coords(self._sb_thumb, 1, y0 + 2, 5, max(y0 + 2, y1 - 2))
            if self._sb_cap_b is not None:
                sb.coords(self._sb_cap_b, 1, max(y0, y1 - 4), 5, y1)
        except Exception:
            pass

    def _render_sidebar_header_text(self, pal: Any, pane_bg: str) -> None:
        if self._side_title is not None and self._side_title.winfo_exists():
            im_b = render_glass_text("Settings", font_size=12, bold=True, color=pal.text_primary, height=20, surface_bg=pane_bg, palette=pal)
            ph_b = ImageTk.PhotoImage(im_b, master=self._side_title)
            self._side_brand_photo = ph_b
            self._side_title._action_text = "Settings"  # type: ignore[attr-defined]
            self._side_title.configure(image=ph_b, text="", bg=pane_bg)
        if self._side_sub is not None and self._side_sub.winfo_exists():
            self._side_sub_photo = None
            self._side_sub.configure(image="", text="", bg=pane_bg)
            try:
                self._side_sub.pack_forget()
            except Exception:
                pass

    def _render_header_title(self, title: str, pal: Any, pane_bg: str) -> None:
        if self._hdr_title is None or not self._hdr_title.winfo_exists():
            return
        im_t = render_glass_text(title, font_size=14, bold=True, color=pal.text_primary, height=26, surface_bg=pane_bg, palette=pal)
        ph_t = ImageTk.PhotoImage(im_t, master=self._hdr_title)
        self._hdr_title_photo = ph_t
        self._hdr_title._action_text = title  # type: ignore[attr-defined]
        self._hdr_title.configure(image=ph_t, text="", bg=pane_bg)

    def _render_sidebar_footer_controls(self, pal: Any, pane_bg: str) -> None:
        if self._footer_status_lbl is not None and self._footer_status_lbl.winfo_exists():
            statuses = self._claude_statuses()
            any_live = any(st and st.signed_in and not st.last_error for st in statuses.values())
            txt = f"v{APP_VERSION} · Live" if any_live else f"v{APP_VERSION} · Ready"
            im_st = render_status_badge(txt, tone="success" if any_live else "neutral", height=20, palette=pal, surface_bg=pane_bg)
            ph_st = ImageTk.PhotoImage(im_st, master=self._footer_status_lbl)
            self._footer_status_photo = ph_st
            self._footer_status_lbl.configure(image=ph_st, bg=pane_bg)

    def _render_close_button(self) -> None:
        btn = self._close_btn
        if btn is None or not btn.winfo_exists():
            return
        pal = self.flyout._palette
        pane_bg = self._pane_bg(pal)
        st = self._close_btn_state
        im = render_circle_button(
            "close",
            size=28,
            active=False,
            hovered=st["hover"],
            pressed=st["pressed"],
            focused=st["focused"],
            palette=pal,
            surface_bg=pane_bg,
        )
        ph = ImageTk.PhotoImage(im, master=btn)
        self._close_btn_photo = ph
        btn._photo = ph  # type: ignore[attr-defined]
        btn.configure(image=ph, bg=pane_bg)

    def _update_done_button_in_place(self, pal: Any) -> None:
        btn = self._footer_done_btn
        if btn is None or not btn.winfo_exists():
            return
        pane_bg = self._pane_bg(pal)
        st = self._done_btn_state
        if st["pressed"]:
            btn_state = "pressed"
            fill = pal.accent_pressed
        elif st["hover"]:
            btn_state = "hover"
            fill = pal.accent_hover
        elif st["focused"]:
            btn_state = "focused"
            fill = pal.accent
        else:
            btn_state = "default"
            fill = pal.accent
        im = render_rounded_button(
            "Done", width=84, height=28,
            fill=fill, fg=pal.accent_fg, radius=RADIUS_CONTROL,
            focused=st["focused"], focus_color=pal.focus_ring,
            bold=True, state=btn_state, palette=pal, surface_bg=pane_bg,
        )
        ph = ImageTk.PhotoImage(im, master=btn)
        self._done_btn_photo = ph
        btn._photo = ph  # type: ignore[attr-defined]
        btn.configure(image=ph, bg=pane_bg)

    def _sync_shell_palette(self, pal: Any) -> bool:
        sig = (
            pal.bg_root, pal.bg_elevated, pal.accent, pal.is_light,
            pal.bar_theme, pal.glass_backdrop, pal.bar_color,
        )
        if sig == self._last_pal_sig or not self._shell_built or self.win is None:
            return False
        self._last_pal_sig = sig
        pane_bg = self._pane_bg(pal)
        real_glass = (pal.bar_theme == "glass" and str(getattr(pal, "glass_backdrop", "mica")) != "solid")
        want_key = glass_key_for(bool(pal.is_light)).lower() if real_glass else ""
        try:
            old_key = str(self.win.wm_attributes("-transparentcolor") or "").lower()
        except Exception:
            old_key = ""
        if old_key == want_key:
            self.win.configure(bg=pane_bg)
        if self._outer_frame is not None:
            self._outer_frame.configure(bg=pal.border_outer)
        if self._inner_shell is not None:
            self._inner_shell.configure(bg=pane_bg)
        if self._sidebar is not None:
            self._sidebar.configure(bg=pane_bg)
        if self._divider is not None:
            self._divider.configure(bg=pal.border_divider)
        if self._main is not None:
            self._main.configure(bg=pane_bg)
        if self._side_head is not None:
            self._side_head.configure(bg=pane_bg)
            stack = list(self._side_head.winfo_children())
            while stack:
                ch = stack.pop()
                try:
                    ch.configure(bg=pane_bg)
                except Exception:
                    pass
                stack.extend(ch.winfo_children())
        if self._side_logo_lbl is not None and self._side_logo_lbl.winfo_exists():
            logo_im = render_nav_icon("general", size=17, color=pal.text_primary, surface_bg=pane_bg)
            logo_ph = ImageTk.PhotoImage(logo_im, master=self._side_logo_lbl)
            self._side_logo_photo = logo_ph
            self._side_logo_lbl.configure(image=logo_ph, bg=pane_bg)
        if self._side_head_div is not None:
            self._side_head_div.configure(bg=pal.border_divider)
        self._render_sidebar_header_text(pal, pane_bg)
        if self._side_foot is not None:
            self._side_foot.configure(bg=pane_bg)
        self._render_sidebar_footer_controls(pal, pane_bg)
        if self._search_card_outer is not None:
            self._search_card_outer.configure(bg=pane_bg)
        if self._search_panel_wrap is not None and hasattr(self._search_panel_wrap, "_restyle_panel"):
            self._search_panel_wrap._restyle_panel(pal.bg_input, pal.border_control, pane_bg)  # type: ignore[attr-defined]
        if self._nav_list_frame is not None:
            self._nav_list_frame.configure(bg=pane_bg)
        if self._search_wrap is not None:
            self._search_wrap.configure(bg=pal.bg_input)
        if self._search_icon is not None:
            sim = render_nav_icon("search", size=13, color=pal.text_muted)
            sph = ImageTk.PhotoImage(sim, master=self._search_icon)
            self._side_icon_photos["search"] = sph
            self._search_icon.configure(bg=pal.bg_input, image=sph)
        if self._search_entry is not None:
            self._search_entry.configure(
                bg=pal.bg_input,
                fg=pal.text_muted if self._search_is_placeholder else pal.text_primary,
                insertbackground=pal.text_primary,
            )
        if self._search_clear_btn is not None:
            has_q = bool(self._effective_search_query())
            if has_q:
                cim = render_nav_icon("close", size=11, color=pal.text_muted)
                cph = ImageTk.PhotoImage(cim, master=self._search_clear_btn)
                self._side_icon_photos["close"] = cph
                self._search_clear_btn.configure(image=cph, text="", bg=pal.bg_input, highlightbackground=pal.bg_input, highlightcolor=pal.focus_ring, highlightthickness=1, takefocus=1, cursor="hand2")
            else:
                self._search_clear_btn.configure(image="", text="", bg=pal.bg_input, highlightbackground=pal.bg_input, highlightcolor=pal.focus_ring, highlightthickness=0, takefocus=0, cursor="arrow")
        if self._hdr is not None:
            self._hdr.configure(bg=pane_bg)
        if getattr(self, "_hdr_text", None) is not None:
            self._hdr_text.configure(bg=pane_bg)  # type: ignore[attr-defined]
        if self._hdr_div is not None:
            self._hdr_div.configure(bg=pal.border_divider)
        cur_title = next((t for k, t, _s in PAGES if k == self.page), "")
        self._render_header_title(cur_title, pal, pane_bg)
        self._render_close_button()
        if self._footer is not None:
            self._footer.configure(bg=pane_bg)
        if self._footer_div is not None:
            self._footer_div.configure(bg=pal.border_divider)
        if self._footer_hint is not None:
            self._footer_hint.configure(bg=pane_bg, fg=pal.text_muted)
        self._update_done_button_in_place(pal)
        if self._scroll_wrap is not None:
            self._scroll_wrap.configure(bg=pane_bg)
        if self._sb_cv is not None:
            self._sb_cv.configure(bg=pane_bg)
            for iid in (self._sb_cap_t, self._sb_thumb, self._sb_cap_b):
                if iid is not None:
                    self._sb_cv.itemconfigure(iid, fill=pal.border_outer)
        if self._canvas is not None:
            self._canvas.configure(bg=pane_bg)
        if self._page_inner is not None:
            self._page_inner.configure(bg=pane_bg)
        if self._undo_toast is not None:
            self._undo_toast.update_palette(pal)
        return True

    def render(self) -> None:
        if not self.is_open() or self._host is None:
            return
        assert self.win is not None
        if not self._shell_built:
            self._build_shell()
        assert self._page_inner is not None and self._canvas is not None and self._scroll_wrap is not None
        pal = self.flyout._palette
        pane_bg = self._pane_bg(pal)
        side_item_bg = pal.bg_elevated

        self._cancel_page_anims()

        y_frac = 0.0
        try:
            y_frac = float(self._canvas.yview()[0])
        except Exception:
            y_frac = 0.0
        prev_page = self._last_page
        same_page = prev_page == self.page
        self._last_page = self.page

        # Build everything in Python first while keeping the current frame visible (never WM_SETREDRAW(0))
        real_glass = (pal.bar_theme == "glass" and str(getattr(pal, "glass_backdrop", "mica")) != "solid")
        want_key = glass_key_for(bool(pal.is_light)).lower() if real_glass else ""
        try:
            old_key = str(self.win.wm_attributes("-transparentcolor") or "").lower()
        except Exception:
            old_key = ""
        key_changed = (old_key != want_key)

        old_photos = self._host._photos
        self._host._photos = []
        self._host._glass_btn_targets = []
        pal_changed = self._sync_shell_palette(pal)
        self._populate_sidebar_nav(pal, pane_bg, force_rebuild=pal_changed)
        self._render_sidebar_footer_controls(pal, pane_bg)

        title, subtitle = next(((t, s) for k, t, s in PAGES if k == self.page), ("", ""))
        self._render_header_title(title, pal, pane_bg)

        for ch in list(self._page_inner.winfo_children()):
            ch.destroy()
        old_photos.clear()

        box = tk.Frame(self._page_inner, bg=pane_bg)
        box.pack(fill="x")
        if subtitle:
            tk.Label(box, text=subtitle, bg=pane_bg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="w").pack(fill="x", pady=(0, 10))
        try:
            self._render_page(box, pal)
        except Exception as exc:  # never leave an empty window
            tk.Label(box, text=f"This page hit an error: {exc}", bg=pane_bg, fg=pal.status_crit,
                     font=("Segoe UI", 9), wraplength=PAGE_W - 10, justify="left").pack(anchor="w")
        tk.Frame(self._page_inner, bg=pane_bg, height=12).pack(fill="x")

        if self.page == "providers":
            self._last_providers_sig = self._providers_data_sig()

        def _flush_layout() -> None:
            try:
                if self._page_win_id is not None:
                    self._canvas.coords(self._page_win_id, 0, 0)
                self._page_inner.update_idletasks()
                self._clamp_scrollregion()
                self._canvas.yview_moveto(y_frac if same_page else 0.0)
                self._update_scrollbar()
                if self._outer_frame is not None and self._outer_frame.winfo_exists():
                    self._outer_frame.update_idletasks()
            except Exception:
                pass

        if key_changed and self.win.winfo_viewable():
            try:
                self.win.attributes("-alpha", 0.0)
            except Exception:
                pass
            self._apply_dark_titlebar(force=True)
            _flush_layout()
            if prefers_reduced_motion():
                try:
                    self.win.attributes("-alpha", 1.0)
                except Exception:
                    pass
            else:
                self._polarity_anim_cancel = animate_window_alpha(self.win, 0.0, 1.0, duration_ms=80)
        else:
            _flush_layout()
            if pal_changed:
                self._apply_dark_titlebar(force=True)
            try:
                if self.win.winfo_viewable() and float(self.win.attributes("-alpha")) < 0.99:
                    self.win.attributes("-alpha", 1.0)
            except Exception:
                pass

        # Keep Undo toast alive and synced without recreating it
        if self._undo_toast is not None and self._active_toast is not None:
            rem_ms = int((float(self._active_toast["expires_at"]) - time.monotonic()) * 1000)
            if rem_ms <= 150:
                self._active_toast = None
            elif not self._undo_toast.is_visible:
                self._undo_toast.show(
                    str(self._active_toast["message"]),
                    on_undo=self._active_toast["on_undo"],
                    duration_ms=rem_ms,
                )

        # Slide/fade only on solid surfaces; skip on real glass to prevent colorkey canvas overlap repaints
        if (not real_glass) and (not same_page) and prev_page is not None and self._page_win_id is not None:
            try:
                if self.win.winfo_viewable():
                    win_id = self._page_win_id
                    cv = self._canvas

                    def _finish_slide() -> None:
                        if cv.winfo_exists():
                            cv.coords(win_id, 0, 0)
                            self._clamp_scrollregion()

                    self._page_anim_cancel = animate_fade_slide(
                        self._page_inner,
                        mode="in",
                        duration_ms=150,
                        slide_px=8,
                        on_frame=lambda _p, dy, c=cv, wid=win_id: c.coords(wid, 0, dy) if c.winfo_exists() else None,
                        on_complete=_finish_slide,
                    )
            except Exception:
                pass

    def show_undo_toast(self, message: str, on_undo: Callable[[], None], duration_ms: int = 5000) -> None:
        def _wrapped_undo() -> None:
            self._active_toast = None
            on_undo()

        self._active_toast = {
            "message": message,
            "on_undo": _wrapped_undo,
            "expires_at": time.monotonic() + max(500, int(duration_ms)) / 1000.0,
        }
        if self._undo_toast is not None and self.is_open():
            self._undo_toast.show(message, on_undo=_wrapped_undo, duration_ms=duration_ms)

    def _effective_search_query(self) -> str:
        if getattr(self, "_search_is_placeholder", False):
            return ""
        raw = self._search_var.get()
        return "" if raw == self._search_placeholder else raw

    def _render_sidebar(self, sidebar: tk.Frame, pal: Any, side_bg: str) -> None:
        assert self._host is not None
        head = tk.Frame(sidebar, bg=side_bg, height=56)
        head.pack(fill="x")
        head.pack_propagate(False)
        head_inner = tk.Frame(head, bg=side_bg)
        head_inner.pack(fill="both", expand=True, padx=14)
        logo_im = render_nav_icon("general", size=17, color=pal.text_primary, surface_bg=side_bg)
        logo_ph = ImageTk.PhotoImage(logo_im, master=head_inner)
        self._side_logo_photo = logo_ph
        logo_lbl = tk.Label(head_inner, image=logo_ph, bg=side_bg, bd=0)
        logo_lbl.pack(side="left", anchor="center", padx=(0, 8))
        brand_col = tk.Frame(head_inner, bg=side_bg)
        brand_col.pack(side="left", fill="x", expand=True, anchor="center")
        st_lbl = tk.Label(brand_col, bg=side_bg, bd=0, anchor="w")
        st_lbl.pack(anchor="w")
        ss_lbl = tk.Label(brand_col, bg=side_bg, bd=0, anchor="w")
        side_head_div = tk.Frame(sidebar, bg=pal.border_divider, height=1)
        side_head_div.pack(fill="x")
        self._side_head = head
        self._side_head_inner = head_inner
        self._side_logo_lbl = logo_lbl
        self._side_brand_col = brand_col
        self._side_head_div = side_head_div
        self._side_title = st_lbl
        self._side_sub = ss_lbl
        self._render_sidebar_header_text(pal, side_bg)

        # Instant Settings Search bar inside 8px-rounded input below y=56 hairline
        search_outer = tk.Frame(sidebar, bg=side_bg)
        search_outer.pack(fill="x", padx=10, pady=(10, 8))
        self._search_card_outer = search_outer
        search_panel_wrap, search_wrap = self._host._make_rounded_panel(
            search_outer,
            fill=pal.bg_input,
            border=pal.border_control,
            radius=RADIUS_SM,
            pad_x=8,
            pad_y=4,
            outer_pad_y=(0, 0),
        )
        self._search_panel_wrap = search_panel_wrap
        s_im = render_nav_icon("search", size=13, color=pal.text_muted)
        s_ph = ImageTk.PhotoImage(s_im, master=search_wrap)
        self._side_icon_photos["search"] = s_ph
        s_icon = tk.Label(search_wrap, image=s_ph, bg=pal.bg_input, bd=0, width=14, height=14)
        s_icon.pack(side="left", padx=(0, 5), pady=2)
        se = tk.Entry(
            search_wrap,
            textvariable=self._search_var,
            bg=pal.bg_input,
            fg=pal.text_primary,
            insertbackground=pal.text_primary,
            relief="flat",
            bd=0,
            font=("Segoe UI", 8),
        )
        se.pack(side="left", fill="x", expand=True, padx=(0, 4), pady=2)
        self._search_wrap = search_wrap
        self._search_icon = s_icon
        self._search_entry = se
        clear_btn = tk.Label(
            search_wrap,
            text="",
            bg=pal.bg_input,
            fg=pal.text_muted,
            cursor="arrow",
            padx=3,
            takefocus=0,
            highlightthickness=0,
            highlightbackground=pal.bg_input,
            highlightcolor=pal.focus_ring,
        )
        clear_btn.pack(side="right")
        self._search_clear_btn = clear_btn

        def _sync_clear_btn(has_q: bool, cur_p: Any) -> None:
            if has_q:
                c_im = render_nav_icon("close", size=11, color=cur_p.text_muted)
                c_ph = ImageTk.PhotoImage(c_im, master=clear_btn)
                self._side_icon_photos["close"] = c_ph
                clear_btn.configure(
                    image=c_ph,
                    text="",
                    bg=cur_p.bg_input,
                    highlightbackground=cur_p.bg_input,
                    highlightcolor=cur_p.focus_ring,
                    highlightthickness=1,
                    takefocus=1,
                    cursor="hand2",
                )
            else:
                clear_btn.configure(
                    image="",
                    text="",
                    bg=cur_p.bg_input,
                    highlightbackground=cur_p.bg_input,
                    highlightcolor=cur_p.focus_ring,
                    highlightthickness=0,
                    takefocus=0,
                    cursor="arrow",
                )

        _sync_clear_btn(bool(self._effective_search_query()), pal)

        def _show_placeholder() -> None:
            cur_p = self.flyout._palette
            if not self._search_var.get().strip() or self._search_is_placeholder:
                self._search_is_placeholder = True
                self._search_var.set(self._search_placeholder)
                se.configure(fg=cur_p.text_muted)
                _sync_clear_btn(False, cur_p)

        def _hide_placeholder() -> None:
            cur_p = self.flyout._palette
            if self._search_is_placeholder or self._search_var.get() == self._search_placeholder:
                self._search_is_placeholder = False
                self._search_var.set("")
            se.configure(fg=cur_p.text_primary)

        if not self._effective_search_query():
            _show_placeholder()
        elif self._search_is_placeholder:
            self._search_is_placeholder = False
            self._search_var.set("")
            se.configure(fg=pal.text_primary)

        def _clear_search(_e: tk.Event | None = None) -> None:
            cur_p = self.flyout._palette
            self._search_is_placeholder = False
            self._search_var.set("")
            se.configure(fg=cur_p.text_primary)
            _sync_clear_btn(False, cur_p)
            self._populate_sidebar_nav(cur_p, self._pane_bg(cur_p))
            se.focus_set()

        clear_btn.bind("<Button-1>", _clear_search)
        clear_btn.bind("<Return>", _clear_search)
        clear_btn.bind("<space>", _clear_search)
        clear_btn.bind("<FocusIn>", lambda _e: clear_btn.configure(highlightbackground=self.flyout._palette.focus_ring) if self._effective_search_query() else None)
        clear_btn.bind("<FocusOut>", lambda _e: clear_btn.configure(highlightbackground=self.flyout._palette.bg_input))

        def _on_search_change(*_args: object) -> None:
            if not (clear_btn.winfo_exists() and self._nav_list_frame is not None and self._nav_list_frame.winfo_exists()):
                return
            raw_v = self._search_var.get()
            if self._search_is_placeholder:
                if raw_v and raw_v != self._search_placeholder:
                    # Programmatic insert before <FocusIn>: drop placeholder prefix cleanly
                    cleaned = raw_v.replace(self._search_placeholder, "")
                    self._search_is_placeholder = False
                    se.configure(fg=self.flyout._palette.text_primary)
                    if cleaned != raw_v:
                        self._search_var.set(cleaned)
                        return
                else:
                    return
            cur_p = self.flyout._palette
            pane_c = self._pane_bg(cur_p)
            q = self._effective_search_query()
            _sync_clear_btn(bool(q), cur_p)
            matches = filter_settings_pages(q)
            self._populate_sidebar_nav(cur_p, pane_c)
            if q.strip() and len(matches) == 1 and matches[0][0] != self.page:
                self.page = matches[0][0]
                self.schedule_render()

        nav_list = tk.Frame(sidebar, bg=side_bg)
        nav_list.pack(fill="x", padx=10, pady=(2, 6))
        nav_list.bind("<Leave>", self._on_sidebar_leave, add="+")
        self._nav_list_frame = nav_list

        se.bind("<FocusIn>", lambda _e: _hide_placeholder())
        se.bind("<FocusOut>", lambda _e: _show_placeholder())
        se.bind("<KeyRelease>", _on_search_change)
        se.bind("<Return>", lambda _e: self._jump_first_search_match())

        old_trace = getattr(self, "_search_trace_id", None)
        if old_trace:
            try:
                self._search_var.trace_remove("write", old_trace)
            except Exception:
                pass
        self._search_trace_id = self._search_var.trace_add("write", _on_search_change)

        self._populate_sidebar_nav(pal, side_bg, force_rebuild=True)

        # Compact sidebar footer: version/status pill only (single theme switch lives in General)
        foot = tk.Frame(sidebar, bg=side_bg)
        foot.pack(side="bottom", fill="x", padx=10, pady=(6, 12))
        st_badge_lbl = tk.Label(foot, bg=side_bg, bd=0, anchor="w")
        st_badge_lbl.pack(anchor="w", padx=2)
        self._footer_status_lbl = st_badge_lbl
        self._footer_surface_dd = None
        self._footer_polarity_lbl = None

        self._side_foot = foot
        self._side_ver = st_badge_lbl
        self._render_sidebar_footer_controls(pal, side_bg)

    def _jump_first_search_match(self) -> None:
        matches = filter_settings_pages(self._effective_search_query())
        if matches:
            self._switch(matches[0][0])

    def _claude_badge_info(self, pal: Any) -> tuple[str, str]:
        statuses = self._claude_statuses()
        any_ok = any(st and st.signed_in and not st.last_error for st in statuses.values())
        any_err = any(st and st.signed_in and st.last_error for st in statuses.values())
        any_wait = any(st and st.signing_in for st in statuses.values())
        dot_col = pal.status_live if any_ok else (pal.status_warn if (any_wait or any_err) else pal.text_muted)
        state_lbl = "Live" if any_ok else ("Wait" if any_wait else ("Err" if any_err else "Off"))
        return state_lbl, dot_col

    def _on_sidebar_leave(self, event: tk.Event) -> None:
        if self._hovered_nav_key is None:
            return
        try:
            under = event.widget.winfo_containing(event.x_root, event.y_root)
            if under is not None and self._hovered_nav_key in self._nav_rows:
                row_w = self._nav_rows[self._hovered_nav_key]["row"]
                cur = under
                while cur is not None:
                    if cur is row_w:
                        return
                    cur = getattr(cur, "master", None)
        except Exception:
            pass
        self._clear_nav_hover()

    def _clear_nav_hover(self) -> None:
        prev = self._hovered_nav_key
        self._hovered_nav_key = None
        if prev and prev in self._nav_rows:
            ent = self._nav_rows[prev]
            ent["pressed"] = False
            ent["hovered"] = False
            self._render_nav_entry(ent)

    def _render_nav_entry(self, ent: dict[str, Any]) -> None:
        cur_p = self.flyout._palette
        pane_bg = self._pane_bg(cur_p)
        btn: tk.Label = ent["row"]
        if not btn.winfo_exists():
            return
        im = render_sidebar_nav_item(
            str(ent["key"]),
            str(ent["label"]),
            width=174,
            height=34,
            active=bool(ent.get("active")),
            hovered=bool(ent.get("hovered")),
            pressed=bool(ent.get("pressed")),
            focused=bool(ent.get("focused")),
            palette=cur_p,
            surface_bg=pane_bg,
        )
        ph = ImageTk.PhotoImage(im, master=btn)
        ent["photo"] = ph
        btn._photo = ph  # type: ignore[attr-defined]
        btn.configure(image=ph, bg=pane_bg)

    def _update_sidebar_active(self, pal: Any, animate: bool = False, force_all: bool = False) -> None:
        _ = (pal, animate)
        for key, info in self._nav_rows.items():
            is_active = (key == self.page)
            changed = bool(info.get("active")) != is_active
            if changed:
                info["active"] = is_active
            if force_all or changed:
                self._render_nav_entry(info)

    def _populate_sidebar_nav(self, pal: Any, side_bg: str, force_rebuild: bool = False) -> None:
        nav_list = self._nav_list_frame
        if nav_list is None or not nav_list.winfo_exists():
            return
        pane_bg = self._pane_bg(pal)
        q = self._effective_search_query().strip()
        matches = filter_settings_pages(q)
        keys_tuple = tuple(m[0] for m in matches) + (("__flat__" if q else "__sec__"),)
        if not force_rebuild and keys_tuple == self._last_nav_keys and (self._nav_rows or not matches):
            self._update_sidebar_active(pal, animate=False)
            return

        self._last_nav_keys = keys_tuple
        self._nav_rows.clear()
        page_map = {k: (k, lbl, sub) for k, lbl, sub in matches}

        for ch in nav_list.winfo_children():
            ch.destroy()

        if not matches:
            empty = tk.Label(
                nav_list,
                text="No settings match.\nClear search to see all.",
                bg=pane_bg,
                fg=pal.text_muted,
                font=("Segoe UI", 8),
                justify="left",
                anchor="w",
                padx=8,
                pady=10,
            )
            empty.pack(fill="x")
            animate_fade_slide(empty, mode="in", duration_ms=180, slide_px=4, base_bg=pane_bg, fg_target=pal.text_muted)
            return

        def _add_nav_btn(key: str, label: str) -> None:
            active = key == self.page
            btn = tk.Label(
                nav_list,
                bg=pane_bg,
                bd=0,
                padx=0,
                pady=0,
                takefocus=1,
                highlightthickness=0,
                cursor="hand2",
            )
            btn._action_text = label  # type: ignore[attr-defined]
            btn.pack(anchor="w", pady=1)
            ent: dict[str, Any] = {
                "key": key,
                "label": label,
                "row": btn,
                "active": active,
                "hovered": False,
                "pressed": False,
                "focused": False,
                "cancel_anim": None,
            }
            self._nav_rows[key] = ent
            self._render_nav_entry(ent)

            def _go(_e: tk.Event | None = None, k: str = key) -> None:
                self._switch(k)

            def _enter(_e: tk.Event, info: dict[str, Any] = ent, k: str = key) -> None:
                if self._hovered_nav_key and self._hovered_nav_key != k:
                    self._clear_nav_hover()
                self._hovered_nav_key = k
                info["hovered"] = True
                self._render_nav_entry(info)

            def _leave(_e: tk.Event, info: dict[str, Any] = ent, k: str = key) -> None:
                info["hovered"] = False
                info["pressed"] = False
                if self._hovered_nav_key == k:
                    self._hovered_nav_key = None
                self._render_nav_entry(info)

            def _press(_e: tk.Event, info: dict[str, Any] = ent) -> None:
                info["pressed"] = True
                self._render_nav_entry(info)

            def _release(_e: tk.Event, info: dict[str, Any] = ent, k: str = key) -> None:
                was = bool(info.get("pressed"))
                info["pressed"] = False
                self._render_nav_entry(info)
                if was:
                    self._switch(k)

            btn.bind("<Enter>", _enter)
            btn.bind("<Leave>", _leave)
            btn.bind("<ButtonPress-1>", _press)
            btn.bind("<ButtonRelease-1>", _release)
            btn.bind("<FocusIn>", lambda _e, info=ent: (info.__setitem__("focused", True), self._render_nav_entry(info)))
            btn.bind("<FocusOut>", lambda _e, info=ent: (info.__setitem__("focused", False), self._render_nav_entry(info)))
            btn.bind("<Return>", _go)
            btn.bind("<space>", _go)
            btn.bind("<Up>", lambda _e: (self._cycle(-1), "break")[1])
            btn.bind("<Down>", lambda _e: (self._cycle(1), "break")[1])

        if q:
            for key, label, _sub in matches:
                _add_nav_btn(key, label)
        else:
            for s_idx, (sec_name, sec_keys) in enumerate(SIDEBAR_SECTIONS):
                items = [page_map[k] for k in sec_keys if k in page_map]
                if not items:
                    continue
                tk.Label(
                    nav_list,
                    text=sec_name,
                    bg=pane_bg,
                    fg=pal.text_muted,
                    font=("Segoe UI Semibold", 7),
                    anchor="w",
                    padx=8,
                ).pack(fill="x", pady=(4 if s_idx == 0 else 10, 3))
                for key, label, _sub in items:
                    _add_nav_btn(key, label)

    def _render_page(self, box: tk.Frame, pal: Any) -> None:
        host = self._host
        if self.page == "general":
            self._render_general_page(box, pal)
        elif self.page == "pill":
            render_settings_pill_page(host, box)
        elif self.page == "providers":
            render_settings_providers_page(host, box)
            self._section(box, "Claude Pro (Browser OAuth)", pal, top=12)
            self._render_claude_page(box, pal)
        elif self.page == "alerts":
            render_settings_alerts_page(host, box)
        elif self.page == "order":
            render_settings_order_page(host, box)
        else:
            render_settings_about_page(host, box)

    # Building blocks
    def _section(self, parent: tk.Widget, text: str, pal: Any, top: int = 14) -> None:
        tk.Label(parent, text=text.upper(), bg=str(parent.cget("bg")), fg=pal.text_muted,
                 font=("Segoe UI Semibold", 7), anchor="w").pack(fill="x", pady=(top, 5))

    def _segmented(
        self,
        parent: tk.Widget,
        pal: Any,
        options: list[tuple[str, str]],
        active: str,
        on_pick: Callable[[str], None],
        rerender_page: bool = False,
    ) -> None:
        assert self._host is not None
        lbl = tk.Label(parent, bg=str(parent.cget("bg")), bd=0, padx=0, pady=0, cursor="hand2", takefocus=1, highlightthickness=0)
        lbl.pack(anchor="w")
        n = len(options)
        keys = [k for k, _ in options]
        init_idx = float(keys.index(active)) if active in keys else 0.0
        st = {"focused": False, "active": active}

        def _draw_at(pos: float) -> None:
            if not lbl.winfo_exists():
                return
            fk = st["active"] if st["focused"] else None
            img = render_segmented_control_animated(
                options, pill_pos_float=pos, width=SEG_W, height=28,
                palette=pal, focused_key=fk, outer_fill=None,
                surface_bg=str(parent.cget("bg")),
            )
            ph = ImageTk.PhotoImage(img, master=lbl)
            lbl._photo = ph  # type: ignore[attr-defined]
            lbl.configure(image=ph)

        spring = SpringAnimator(lbl, initial=init_idx, stiffness=450.0, damping=36.0, mass=0.8, on_update=_draw_at)
        lbl.bind("<Destroy>", lambda _e: spring.destroy())

        def _pick_idx(idx: int) -> None:
            clamped = max(0, min(n - 1, idx))
            key = options[clamped][0]
            st["active"] = key
            spring.animate_to(float(clamped))
            on_pick(key)
            if rerender_page:
                self.schedule_render()

        def _click(e: tk.Event) -> None:
            _pick_idx(int(e.x * n // SEG_W))

        def _cycle(delta: int) -> None:
            cur = keys.index(st["active"]) if st["active"] in keys else 0
            _pick_idx((cur + delta) % n)

        lbl.bind("<Button-1>", _click)
        lbl.bind("<FocusIn>", lambda _e: (st.__setitem__("focused", True), _draw_at(spring.value)))
        lbl.bind("<FocusOut>", lambda _e: (st.__setitem__("focused", False), _draw_at(spring.value)))
        lbl.bind("<Left>", lambda _e: _cycle(-1))
        lbl.bind("<Right>", lambda _e: _cycle(1))
        lbl.bind("<Return>", lambda _e: _cycle(1))
        lbl.bind("<space>", lambda _e: _cycle(1))
        _draw_at(init_idx)

    def _toggle_row(self, parent: tk.Widget, pal: Any, label: str, hint: str,
                    getter: Callable[[], bool], toggler: Callable[[], None]) -> None:
        assert self._host is not None
        bg = str(parent.cget("bg"))
        row = tk.Frame(parent, bg=bg)
        row.pack(fill="x", pady=4)
        txt = tk.Frame(row, bg=bg)
        txt.pack(side="left", fill="x", expand=True)
        tk.Label(txt, text=label, bg=bg, fg=pal.text_primary, font=("Segoe UI", 9), anchor="w").pack(fill="x")
        if hint:
            tk.Label(txt, text=hint, bg=bg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="w",
                     wraplength=PAGE_W - 70, justify="left").pack(fill="x")

        self._host._make_toggle_switch_widget(row, getter, toggler).pack(side="right", padx=(8, 4))

    def _card(self, parent: tk.Widget, pal: Any) -> tk.Frame:
        assert self._host is not None
        fill_bg = glass_key_for(bool(pal.is_light)) if getattr(pal, "is_real_glass", False) else pal.bg_elevated
        _, inner = self._host._make_rounded_panel(
            parent,
            fill=fill_bg,
            border=pal.border_outer,
            radius=RADIUS_MD,
            pad_x=CARD_PAD_X,
            pad_y=12,
            outer_pad_y=(0, 10),
        )
        return inner

    def _render_general_page(self, box: tk.Frame, pal: Any) -> None:
        cfg = self.flyout.config
        a = self.actions
        assert self._host is not None

        # Card 1: Appearance (single Window Surface dropdown + color tint swatches)
        c1 = self._card(box, pal)
        cbg = str(c1.cget("bg"))
        self._section(c1, "Appearance", pal, top=0)
        tk.Label(c1, text="WINDOW SURFACE", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 7), anchor="w").pack(anchor="w", pady=(0, 3))
        cur_gb = cfg.glass_backdrop if cfg.bar_theme == "glass" else "solid"

        def _pick_backdrop(mat: str) -> None:
            if a.select_backdrop is not None:
                a.select_backdrop(mat)
            else:
                cfg.glass_backdrop = mat
                a.select_theme("color" if mat == "solid" else "glass", None)

        FluentDropdown(
            c1,
            GLASS_MATERIAL_OPTIONS,
            value=cur_gb,
            on_change=_pick_backdrop,
            palette=pal,
            width=SEG_W,
            height=30,
        ).pack(anchor="w", pady=(0, 10))

        tk.Label(c1, text="COLOR TINT", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 7), anchor="w").pack(anchor="w", pady=(0, 4))
        sw_row = tk.Frame(c1, bg=cbg)
        sw_row.pack(fill="x", anchor="w")
        swatch_colors = [
            ("Obsidian", "#1C1C1E"),
            ("Warm Sand", "#D6B77E"),
            ("Midnight", "#0F172A"),
            ("Frost", "#F1F5F9"),
            ("Emerald", "#0A2E24"),
        ]
        swatch_lbls: list[tuple[str, tk.Label]] = []

        def _update_swatches_in_place(selected_hex: str) -> None:
            cur_u = selected_hex.upper()
            for hx_item, lbl_item in swatch_lbls:
                if not lbl_item.winfo_exists():
                    continue
                im_u = render_color_swatch(hx_item, selected=(hx_item.upper() == cur_u), size=24, palette=pal, surface_bg=cbg)
                ph_u = ImageTk.PhotoImage(im_u, master=lbl_item)
                lbl_item._photo = ph_u  # type: ignore[attr-defined]
                lbl_item.configure(image=ph_u)

        def _on_pick_swatch(hex_col: str) -> None:
            prev_light = bool(pal.is_light)
            new_theme = "color" if cfg.bar_theme == "transparent" else cfg.bar_theme
            new_light = (new_theme in ("color", "glass")) and is_light_surface(hex_col)
            if prev_light == new_light:
                _update_swatches_in_place(hex_col)
                self._host._apply_theme_choice(new_theme, hex_col, cfg.bar_opacity, rerender=False)
            else:
                self._host._apply_theme_choice(new_theme, hex_col, cfg.bar_opacity, rerender=True)

        for _nm, hx in swatch_colors:
            sel = cfg.bar_color.upper() == hx.upper()
            im = render_color_swatch(hx, selected=sel, size=24, palette=pal, surface_bg=cbg)
            ph = ImageTk.PhotoImage(im)
            self._host._photos.append(ph)
            lb = tk.Label(sw_row, image=ph, bg=cbg, bd=0, padx=0, pady=0, cursor="hand2", takefocus=1)
            lb.pack(side="left", padx=(0, 6))

            def _draw_sw(c: str = hx, widget: tk.Label = lb, focused: bool = False) -> None:
                if not widget.winfo_exists():
                    return
                im_s = render_color_swatch(c, selected=(cfg.bar_color.upper() == c.upper()), size=24, palette=pal, focused=focused, surface_bg=cbg)
                ph_s = ImageTk.PhotoImage(im_s, master=widget)
                widget._photo = ph_s  # type: ignore[attr-defined]
                widget.configure(image=ph_s)

            lb.bind("<Button-1>", lambda _e, c=hx: _on_pick_swatch(c))
            lb.bind("<Return>", lambda _e, c=hx: _on_pick_swatch(c))
            lb.bind("<space>", lambda _e, c=hx: _on_pick_swatch(c))
            lb.bind("<FocusIn>", lambda _e, c=hx, w=lb: _draw_sw(c, w, True))
            lb.bind("<FocusOut>", lambda _e, c=hx, w=lb: _draw_sw(c, w, False))
            swatch_lbls.append((hx, lb))

        self._host._make_action_button(
            sw_row, text="Custom...", width=72, height=24,
            command=self._host._pick_custom_theme_color, fill=pal.bg_pill, fg=pal.text_primary,
        ).pack(side="left", padx=(4, 0))

        # Live Glass Transparency slider (20%-100%, zero-flash WCA fast path)
        op_hdr = tk.Frame(c1, bg=cbg)
        op_hdr.pack(fill="x", pady=(10, 3))
        tk.Label(op_hdr, text="GLASS TRANSPARENCY", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 7), anchor="w").pack(side="left")
        op_val_lbl = tk.Label(op_hdr, text=f"{int(round(float(cfg.bar_opacity) * 100))}%", bg=cbg, fg=pal.text_secondary, font=("Segoe UI Semibold", 8), anchor="e")
        op_val_lbl.pack(side="right")

        op_img = render_opacity_slider(cfg.bar_opacity, width=SEG_W, height=22, palette=pal, surface_bg=cbg)
        op_ph = ImageTk.PhotoImage(op_img)
        self._host._photos.append(op_ph)
        op_lbl = tk.Label(c1, image=op_ph, bg=cbg, bd=0, padx=0, pady=0, cursor="hand2", takefocus=1)
        op_lbl.pack(anchor="w", pady=(0, 2))
        op_focused = [False]
        slider_span = float(max(10, SEG_W - 18))

        def _opacity_from_x(px_x: int) -> float:
            t = max(0.0, min(1.0, (px_x - 9) / slider_span))
            return max(0.20, min(1.0, round((0.20 + t * 0.80) / 0.01) * 0.01))

        def _render_op(val: float) -> None:
            if not op_lbl.winfo_exists():
                return
            im_o = render_opacity_slider(val, width=SEG_W, height=22, palette=pal, focused=op_focused[0], surface_bg=cbg)
            ph_o = ImageTk.PhotoImage(im_o, master=op_lbl)
            op_lbl._photo = ph_o  # type: ignore[attr-defined]
            op_lbl.configure(image=ph_o)
            if op_val_lbl.winfo_exists():
                op_val_lbl.configure(text=f"{int(round(float(val) * 100))}%")

        def _send_op(val: float, commit: bool) -> None:
            _render_op(val)
            if a.preview_opacity is not None:
                a.preview_opacity(val, commit)
            else:
                cfg.bar_opacity = val
                if commit:
                    cfg.save()
                self.update_opacity_live(val)

        def _on_op_drag(e: tk.Event) -> None:
            val = _opacity_from_x(int(getattr(e, "x", 9)))
            if abs(val - float(cfg.bar_opacity)) >= 0.005:
                _send_op(val, False)

        def _nudge_opacity(new_val: float) -> str:
            val = max(0.20, min(1.0, round(float(new_val) / 0.05) * 0.05))
            _send_op(val, True)
            return "break"

        op_lbl.bind("<ButtonPress-1>", _on_op_drag)
        op_lbl.bind("<B1-Motion>", _on_op_drag)
        op_lbl.bind("<ButtonRelease-1>", lambda e: _send_op(_opacity_from_x(int(getattr(e, "x", 9))), True))
        op_lbl.bind("<Left>", lambda _e: _nudge_opacity(float(cfg.bar_opacity) - 0.05))
        op_lbl.bind("<Right>", lambda _e: _nudge_opacity(float(cfg.bar_opacity) + 0.05))
        op_lbl.bind("<Home>", lambda _e: _nudge_opacity(0.20))
        op_lbl.bind("<End>", lambda _e: _nudge_opacity(1.0))
        op_lbl.bind("<FocusIn>", lambda _e: (op_focused.__setitem__(0, True), _render_op(float(cfg.bar_opacity))))
        op_lbl.bind("<FocusOut>", lambda _e: (op_focused.__setitem__(0, False), _render_op(float(cfg.bar_opacity))))

        # Card 2: Readouts
        c2 = self._card(box, pal)
        self._section(c2, "Readouts show", pal, top=0)
        cur_mode = "limit" if cfg.display_mode in ("limit", "5h_limit", "weekly_limit") else "usage"
        self._segmented(c2, pal, [("limit", "Limits left (%)"), ("usage", "Tokens used")], cur_mode,
                        a.select_display_mode)
        self._section(c2, "Token range (for Tokens used)", pal, top=12)
        self._segmented(c2, pal, [("5h", "5 hours"), ("7d", "7 days"), ("30d", "30 days"), ("all", "All time")],
                        cfg.time_range if cfg.time_range in ("5h", "7d", "30d", "all") else "5h", a.select_range)

        # Card 3: Windows & files
        c3 = self._card(box, pal)
        self._section(c3, "Windows & files", pal, top=0)
        self._toggle_row(c3, pal, "Show widget", "Show the taskbar bar or side / floating ring widget.",
                         a.get_bar_visible, a.toggle_bar)
        self._toggle_row(c3, pal, "Keep the popover on top", "It stays open until you click the widget again.",
                         a.get_pinned, a.toggle_pin)
        self._toggle_row(c3, pal, "Start with Windows", "", a.get_startup, a.toggle_startup)
        self._host._make_action_button(c3, text="Open data folder", width=140, height=26, command=a.open_data_dir,
                                       fill=pal.bg_pill, fg=pal.text_primary).pack(anchor="w", pady=(8, 0))

    # Claude page (multi-account OAuth pool)
    def _claude_status(self) -> Any:
        try:
            return self.actions.get_claude_status()
        except Exception:
            return None

    def _claude_statuses(self) -> dict[str, Any]:
        if self.actions.get_claude_statuses is not None:
            try:
                res = self.actions.get_claude_statuses()
                if isinstance(res, dict) and res:
                    return res
            except Exception:
                pass
        st = self._claude_status()
        if st is not None:
            return {"primary": st}
        return {}

    def _render_claude_page(self, box: tk.Frame, pal: Any) -> None:
        assert self._host is not None
        a = self.actions
        statuses = self._claude_statuses()
        bg = str(box.cget("bg"))
        alt_browser = find_alternate_browser()

        if not statuses:
            empty_card = self._card(box, pal)
            tk.Label(
                empty_card,
                text="No Claude accounts added. Click + Add Claude Account below to connect.",
                bg=str(empty_card.cget("bg")),
                fg=pal.text_muted,
                font=("Segoe UI", 9),
                anchor="w",
                wraplength=PAGE_W - 44,
                justify="left",
            ).pack(fill="x")

        # Render a card per Claude Pro/Max account
        for aid, st in statuses.items():
            card = self._card(box, pal)
            cbg = str(card.cget("bg"))
            top = tk.Frame(card, bg=cbg)
            top.pack(fill="x")
            is_waiting = bool(st is not None and st.signing_in)
            pending_url = str(getattr(st, "pending_authorize_url", "") or "") if st is not None else ""
            disp_lbl = (st.display_name if (st and getattr(st, "display_name", "")) else ("Claude Pro (Primary)" if aid == "primary" else f"Claude {aid}"))

            if is_waiting:
                dot = pal.status_warn
                head = f"{disp_lbl}: Waiting for browser sign-in..."
                if alt_browser is not None:
                    sub = f"If your browser shows raw HTML or JSON, click Open in {alt_browser[0]} or Copy link."
                else:
                    sub = "Approve the sign-in on claude.ai, then come back here."
            elif st is not None and st.signed_in:
                who = st.email or disp_lbl
                if st.last_error:
                    err_low = str(st.last_error).lower()
                    dot = pal.status_crit
                    if "expired" in err_low:
                        head = f"Sign-in expired · {who}"
                    elif "offline" in err_low or "could not reach" in err_low:
                        head = f"Offline · {who}"
                    else:
                        head = f"Sync error · {who}"
                    sub = "Last reading may be stale. Click Retry or sign in again."
                else:
                    dot = pal.status_live
                    head = f"Connected to {who}"
                    sub = f"Plan: {st.plan}" if st.plan else "Reading usage every 2 minutes"
            else:
                dot, head, sub = pal.text_muted, f"{disp_lbl}: Not signed in", "Sign in once with browser OAuth and 5h/7d limits update automatically."

            tk.Label(top, text="●", bg=cbg, fg=dot, font=("Segoe UI", 10)).pack(side="left", padx=(0, 8))
            col = tk.Frame(top, bg=cbg)
            col.pack(side="left", fill="x", expand=True)
            tk.Label(col, text=head, bg=cbg, fg=pal.text_primary, font=("Segoe UI Semibold", 10), anchor="w").pack(fill="x")
            tk.Label(col, text=sub, bg=cbg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="w",
                     wraplength=PAGE_W - 86, justify="left").pack(fill="x")

            if st is not None and st.signed_in:
                usage = st.usage or {}
                meters = tk.Frame(card, bg=cbg)
                meters.pack(fill="x", pady=(12, 2))
                for key, label in (("5h", "5-hour session"), ("7d", "Weekly limit")):
                    self._meter(meters, pal, cbg, label, usage.get(key))
                age = ""
                if st.last_ok_at:
                    secs = max(0, int(time.time() - st.last_ok_at))
                    age = "just now" if secs < 60 else f"{secs // 60} min ago"
                tk.Label(card, text=f"Updated {age}" if age else "Reading usage...", bg=cbg, fg=pal.text_muted,
                         font=("Segoe UI", 8), anchor="w").pack(fill="x", pady=(6, 0))

            if is_waiting and self._copied_link_for == aid:
                tk.Label(
                    card,
                    text="Sign-in link copied to clipboard.",
                    bg=cbg,
                    fg=pal.status_live,
                    font=("Segoe UI", 8),
                    anchor="w",
                ).pack(fill="x", pady=(6, 0))

            if st is not None and st.last_error:
                err_l = tk.Label(card, text=st.last_error, bg=cbg, fg=pal.status_crit, font=("Segoe UI", 8), anchor="w",
                                 wraplength=PAGE_W - 44, justify="left")
                err_l.pack(fill="x", pady=(6, 0))
                animate_fade_slide(err_l, mode="in", duration_ms=190, slide_px=4, base_bg=cbg, fg_target=pal.status_crit)

            btns = tk.Frame(card, bg=cbg)
            btns.pack(fill="x", pady=(10, 0))

            def _do_sign_in(acct_id: str = aid, name: str = disp_lbl, browser_exe: str | None = None) -> None:
                self._copied_link_for = ""
                try:
                    if browser_exe is not None:
                        a.claude_sign_in(acct_id, name, browser_exe)
                    else:
                        a.claude_sign_in(acct_id, name)
                except TypeError:
                    a.claude_sign_in()
                self.schedule_render()

            def _do_reopen(acct_id: str = aid, browser_exe: str | None = None) -> None:
                self._copied_link_for = ""
                if a.claude_reopen_browser is not None:
                    a.claude_reopen_browser(acct_id, browser_exe)
                else:
                    try:
                        a.claude_sign_in(acct_id)
                    except TypeError:
                        a.claude_sign_in()
                self.schedule_render()

            def _do_copy_link(acct_id: str = aid, url: str = pending_url) -> None:
                if not url or self.win is None:
                    return
                try:
                    self.win.clipboard_clear()
                    self.win.clipboard_append(url)
                except Exception:
                    return
                self._copied_link_for = acct_id
                self.schedule_render()

            def _do_refresh(acct_id: str = aid) -> None:
                try:
                    a.claude_refresh(acct_id)
                except TypeError:
                    a.claude_refresh()
                self.schedule_render()

            def _do_sign_out(acct_id: str = aid, who_lbl: str = disp_lbl) -> None:
                self._copied_link_for = ""
                snap = None
                try:
                    snap = a.claude_sign_out(acct_id)
                except TypeError:
                    a.claude_sign_out()
                self.schedule_render()
                if a.claude_restore is not None and snap is not None:
                    self.show_undo_toast(
                        f"Signed out of {who_lbl}",
                        on_undo=lambda id_=acct_id, sn=snap: (a.claude_restore(id_, sn), self.schedule_render()),
                    )

            def _do_remove(acct_id: str = aid, who_lbl: str = disp_lbl) -> None:
                self._copied_link_for = ""
                if self._host is not None:
                    self._host._remove_quota_account_with_undo("claude_pro", acct_id, who_lbl)
                self.schedule_render()

            def _do_cancel(acct_id: str = aid) -> None:
                self._copied_link_for = ""
                if a.claude_cancel_sign_in is not None:
                    a.claude_cancel_sign_in(acct_id)
                self.schedule_render()

            if st is not None and st.signed_in:
                self._host._make_action_button(
                    btns, text="Refresh now", width=106, height=26,
                    command=_do_refresh,
                    fill=pal.accent, fg=pal.accent_fg, bold=True,
                    hover_fill=pal.accent_hover, pressed_fill=pal.accent_pressed,
                ).pack(side="left")
                self._host._make_action_button(
                    btns, text="Sign out", width=80, height=26,
                    command=_do_sign_out,
                    fill=pal.bg_pill, fg=pal.text_primary,
                ).pack(side="left", padx=(8, 0))
                self._host._make_action_button(
                    btns, text="Remove", width=72, height=26,
                    command=_do_remove,
                    fill=pal.bg_pill, fg=pal.status_crit,
                ).pack(side="left", padx=(8, 0))
            elif is_waiting:
                self._host._make_action_button(
                    btns, text="Open again", width=92, height=26,
                    command=lambda fn=_do_reopen: fn(browser_exe=None),
                    fill=pal.accent, fg=pal.accent_fg, bold=True,
                    hover_fill=pal.accent_hover, pressed_fill=pal.accent_pressed,
                ).pack(side="left")
                if alt_browser is not None:
                    alt_lbl, alt_exe = alt_browser
                    self._host._make_action_button(
                        btns, text=f"Open in {alt_lbl}", width=106, height=26,
                        command=lambda fn=_do_reopen, exe=alt_exe: fn(browser_exe=exe),
                        fill=pal.bg_pill, fg=pal.accent, bold=True,
                    ).pack(side="left", padx=(6, 0))
                if pending_url:
                    self._host._make_action_button(
                        btns, text="Copy link", width=78, height=26,
                        command=_do_copy_link,
                        fill=pal.bg_pill, fg=pal.text_primary,
                    ).pack(side="left", padx=(6, 0))
                self._host._make_action_button(
                    btns, text="Cancel", width=66, height=26,
                    command=_do_cancel,
                    fill=pal.bg_pill, fg=pal.text_primary,
                ).pack(side="left", padx=(6, 0))
            else:
                self._host._make_action_button(
                    btns, text="Sign in with Claude", width=146, height=28,
                    command=lambda fn=_do_sign_in: fn(browser_exe=None),
                    fill=pal.accent, fg=pal.accent_fg, bold=True,
                    hover_fill=pal.accent_hover, pressed_fill=pal.accent_pressed,
                ).pack(side="left")
                if alt_browser is not None:
                    alt_lbl, alt_exe = alt_browser
                    self._host._make_action_button(
                        btns, text=f"Open in {alt_lbl}", width=108, height=28,
                        command=lambda fn=_do_sign_in, exe=alt_exe: fn(browser_exe=exe),
                        fill=pal.bg_pill, fg=pal.accent, bold=True,
                    ).pack(side="left", padx=(6, 0))
                self._host._make_action_button(
                    btns, text="Remove", width=72, height=28,
                    command=_do_remove,
                    fill=pal.bg_pill, fg=pal.status_crit,
                ).pack(side="left", padx=(6, 0))

            tk.Frame(box, bg=bg, height=8).pack(fill="x")

        # Add secondary Claude Pro/Max account
        if self._adding_claude:
            add_card = self._card(box, pal)
            acbg = str(add_card.cget("bg"))
            tk.Label(add_card, text="Add secondary Claude account", bg=acbg, fg=pal.text_primary, font=("Segoe UI Semibold", 9), anchor="w").pack(fill="x")
            tk.Entry(
                add_card,
                textvariable=self._new_claude_name_var,
                bg=pal.bg_input,
                fg=pal.text_primary,
                insertbackground=pal.text_primary,
                relief="flat",
                highlightthickness=1,
                highlightbackground=pal.border_control,
                highlightcolor=pal.focus_ring,
                font=("Segoe UI", 9),
            ).pack(fill="x", pady=(6, 4))
            add_err = tk.Label(add_card, text="", bg=acbg, fg=pal.status_crit, font=("Segoe UI", 8), anchor="w")
            add_err.pack(fill="x")
            ab = tk.Frame(add_card, bg=acbg)
            ab.pack(fill="x", pady=(6, 0))

            def _confirm_add() -> None:
                nm = self._new_claude_name_var.get().strip()
                if not nm:
                    add_err.configure(text="Enter a label (for example, Work or Personal).")
                    animate_fade_slide(add_err, mode="in", duration_ms=190, slide_px=4, base_bg=acbg, fg_target=pal.status_crit)
                    return
                self._adding_claude = False
                self._new_claude_name_var.set("")
                try:
                    a.claude_sign_in(None, nm)
                except TypeError:
                    a.claude_sign_in()
                self.schedule_render()

            self._host._make_action_button(
                ab, text="Sign in with Claude", width=142, height=26,
                command=_confirm_add, fill=pal.accent, fg=pal.accent_fg, bold=True,
                hover_fill=pal.accent_hover, pressed_fill=pal.accent_pressed,
            ).pack(side="left")
            self._host._make_action_button(
                ab, text="Cancel", width=72, height=26,
                command=lambda: (setattr(self, "_adding_claude", False), self.schedule_render()),
                fill=pal.bg_pill, fg=pal.text_primary,
            ).pack(side="left", padx=(8, 0))
        else:
            add_card_btn = self._card(box, pal)
            self._host._make_action_button(
                add_card_btn, text="+ Add Claude Account", width=164, height=26,
                command=lambda: (setattr(self, "_adding_claude", True), self.schedule_render()),
                fill=pal.bg_pill, fg=pal.accent, bold=True,
            ).pack(anchor="w")

        how_card = self._card(box, pal)
        hbg = str(how_card.cget("bg"))
        self._section(how_card, "How it works", pal, top=0)
        for line in (
            "Sign-in opens claude.ai in your browser using standard PKCE OAuth.",
            "Tokens live only in Windows Credential Manager (AIAgentUsageMonitor:ClaudePro*). Never in config.json.",
            "Claude Code's own sign-in and your local proxy are never touched.",
            "Anthropic does not document this usage endpoint; manual entry remains available as a fallback.",
        ):
            row = tk.Frame(how_card, bg=hbg)
            row.pack(fill="x", pady=2)
            tk.Label(row, text="•", bg=hbg, fg=pal.text_muted, font=("Segoe UI", 9)).pack(side="left", anchor="n", padx=(0, 6))
            tk.Label(row, text=line, bg=hbg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w",
                     wraplength=PAGE_W - 60, justify="left").pack(side="left", fill="x", expand=True)

        fb_card = self._card(box, pal)
        self._section(fb_card, "Fallback", pal, top=0)
        self._host._make_action_button(
            fb_card, text="Manual entry... (Ctrl+Alt+U)", width=210, height=26,
            command=lambda: self._host._open_connect_hub(focus_provider="claude_pro", expand_manual=True),
            fill=pal.bg_pill, fg=pal.text_primary,
        ).pack(anchor="w")

    def _meter(self, parent: tk.Frame, pal: Any, bg: str, label: str, win: dict | None) -> None:
        row = tk.Frame(parent, bg=bg)
        row.pack(fill="x", pady=5)
        head = tk.Frame(row, bg=bg)
        head.pack(fill="x")
        tk.Label(head, text=label, bg=bg, fg=pal.text_secondary, font=("Segoe UI", 9), anchor="w").pack(side="left")
        if not win:
            tk.Label(head, text="–", bg=bg, fg=pal.text_muted, font=("Segoe UI Semibold", 9)).pack(side="right")
            used = 0.0
        else:
            used = float(win.get("used_percent") or 0.0)
            tk.Label(head, text=f"{used:.0f}% used", bg=bg, fg=pal.text_primary,
                     font=("Segoe UI Semibold", 9)).pack(side="right")
        bar_w, bar_h = PAGE_W - 34, 8
        cv = tk.Canvas(row, width=bar_w, height=bar_h, bg=bg, bd=0, highlightthickness=0)
        cv.pack(anchor="w", pady=(4, 2))
        track = pal.bg_pill
        fill = pal.status_healthy if used <= 60 else (pal.status_warn if used <= 85 else pal.status_crit)
        _round_bar(cv, 0, 0, bar_w, bar_h, track)
        if used > 0:
            _round_bar(cv, 0, 0, max(bar_h, int(bar_w * used / 100.0)), bar_h, fill)
        resets = (win or {}).get("resets_at")
        if resets:
            tk.Label(row, text="Resets " + _fmt_reset(float(resets)), bg=bg, fg=pal.text_muted,
                     font=("Segoe UI", 8), anchor="w").pack(fill="x")

    # Events
    def _switch(self, key: str) -> None:
        if key == self.page:
            return
        if self._host is not None:
            self._host._commit_text_fields_if_open()
        self.page = key
        self.render()

    def _cycle(self, delta: int) -> str:
        idx = (PAGE_KEYS.index(self.page) + delta) % len(PAGE_KEYS)
        self._switch(PAGE_KEYS[idx])
        return "break"

    def _scroll(self, units: int) -> str:
        cv = self._canvas
        if cv is not None and cv.winfo_exists():
            bbox = cv.bbox("all")
            if bbox and (bbox[3] - bbox[1]) > cv.winfo_height():
                cv.yview_scroll(units, "units")
        return "break"

    def _on_wheel(self, event: tk.Event) -> str:
        delta = int(getattr(event, "delta", 0) or 0)
        if delta == 0:
            return "break"
        return self._scroll(-1 if delta > 0 else 1) if abs(delta) < 120 else self._scroll(int(-delta / 120) * 2)

    def _schedule_tick(self) -> None:
        """Keep 'Updated x min ago' and reset times current while the Providers page is open."""
        if not self.is_open():
            return
        if self.page == "providers" and not self._typing():
            if self._providers_data_sig() != self._last_providers_sig:
                self.render()
        self._tick_job = self.root.after(30_000, self._schedule_tick)

    def update_opacity_live(self, opacity: float) -> None:
        """Update WCA backdrop opacity live with zero page rebuild or widget flash."""
        if not self.is_open() or self._backdrop_plate is None:
            return
        op = max(0.20, min(1.0, float(opacity)))
        pal = self.flyout._palette
        is_light = bool(getattr(pal, "is_light", False))
        backdrop = pal.glass_backdrop if pal.bar_theme == "glass" else "solid"
        if pal.bar_theme == "glass" and backdrop != "solid":
            self._backdrop_plate.update_opacity(backdrop, is_light, pal.bar_color, op)
            self._last_titlebar_sig = (is_light, backdrop, str(pal.bar_color).upper(), round(op, 2))

    def _apply_dark_titlebar(self, force: bool = False) -> None:
        if sys.platform != "win32" or self.win is None:
            return
        pal = self.flyout._palette
        is_light = bool(getattr(pal, "is_light", False))
        backdrop = pal.glass_backdrop if pal.bar_theme == "glass" else "solid"
        real_glass = (pal.bar_theme == "glass" and backdrop != "solid")
        sig = (is_light, backdrop, str(pal.bar_color).upper(), round(float(pal.bar_opacity), 2))
        if not force and getattr(self, "_last_titlebar_sig", None) == sig:
            return
        self._last_titlebar_sig = sig
        self._last_titlebar_light = is_light
        import ctypes
        try:
            wid = int(self.win.winfo_id())
            hwnd = int(ctypes.windll.user32.GetAncestor(wid, 2) or wid)
            if hwnd:
                pref = ctypes.c_int(2)  # DWMWCP_ROUND
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
                peek_ex = ctypes.c_int(1)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 12, ctypes.byref(peek_ex), ctypes.sizeof(peek_ex))
        except Exception:
            pass
        if real_glass and self._backdrop_plate is not None:
            key_col = glass_key_for(is_light)
            self._backdrop_plate.apply(backdrop, is_light, pal.bar_color, pal.bar_opacity)
            apply_win11_backdrop(
                self.win,
                backdrop="solid",
                is_light=is_light,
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
            if self.win.winfo_viewable():
                self._backdrop_plate.sync(
                    self.win,
                    int(self.win.winfo_x()),
                    int(self.win.winfo_y()),
                    int(self.win.winfo_width()),
                    int(self.win.winfo_height()),
                    visible=True,
                    topmost=False,
                )
                try:
                    if self._backdrop_plate.win is not None and self._backdrop_plate.win.winfo_exists():
                        self._backdrop_plate.win.attributes("-alpha", 1.0)
                except Exception:
                    pass
        else:
            if self._backdrop_plate is not None:
                self._backdrop_plate.hide()
            apply_win11_backdrop(
                self.win,
                backdrop="solid",
                is_light=is_light,
                solid_bg=pal.bg_root,
                is_popup=True,
                tint_hex=pal.bar_color,
                opacity=pal.bar_opacity,
                use_colorkey=False,
            )


def _round_bar(cv: tk.Canvas, x0: int, y0: int, x1: int, y1: int, color: str) -> None:
    r = (y1 - y0) / 2
    cv.create_oval(x0, y0, x0 + 2 * r, y1, fill=color, outline=color)
    cv.create_oval(x1 - 2 * r, y0, x1, y1, fill=color, outline=color)
    if x1 - x0 > 2 * r:
        cv.create_rectangle(x0 + r, y0, x1 - r, y1, fill=color, outline=color)


def _fmt_reset(ts: float) -> str:
    secs = int(ts - time.time())
    if secs <= 0:
        return "now"
    if secs < 3600:
        rel = f"in {secs // 60} min"
    elif secs < 86400:
        rel = f"in {secs // 3600} h {(secs % 3600) // 60} min"
    else:
        rel = f"in {secs // 86400} d {(secs % 86400) // 3600} h"
    when = time.strftime("%a %H:%M", time.localtime(ts))
    return f"{rel} ({when})"
