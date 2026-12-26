from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes
import sys
import time
import tkinter as tk
from typing import Callable, Iterator

from PIL import ImageTk

from icons import render_dropdown_option, render_dropdown_trigger, render_nav_icon, render_rounded_button
from theme import (
    RADIUS_CONTROL,
    RADIUS_MD,
    RADIUS_PANEL,
    RADIUS_SM,
    ThemePalette,
    blend_hex,
    glass_key_for,
    is_high_contrast,
    parse_hex_rgb,
    resolve_palette,
)

_WM_SETREDRAW = 0x000B
_RDW_INVALIDATE = 0x0001
_RDW_ERASE = 0x0004
_RDW_ALLCHILDREN = 0x0080
_RDW_UPDATENOW = 0x0100
_RDW_FRAME = 0x0400
_SPI_GETCLIENTAREAANIMATION = 0x1042
_GA_ROOT = 2
_FREEZE_DEPTH: dict[int, int] = {}
_BACKDROP_SIG_CACHE: dict[int, tuple[object, ...]] = {}
_BACKDROP_MODE_CACHE: dict[int, str] = {}
_REDUCED_MOTION_OVERRIDE: bool | None = None
_REDUCED_MOTION_CACHE: tuple[float, bool] | None = None


def set_reduced_motion_override(value: bool | None) -> None:
    """Override Windows Reduced Motion detection for deterministic tests."""
    global _REDUCED_MOTION_OVERRIDE
    _REDUCED_MOTION_OVERRIDE = None if value is None else bool(value)


def prefers_reduced_motion(refresh: bool = False) -> bool:
    """Return True when Windows client-area animations are disabled."""
    global _REDUCED_MOTION_CACHE
    if _REDUCED_MOTION_OVERRIDE is not None:
        return _REDUCED_MOTION_OVERRIDE
    if sys.platform != "win32":
        return False
    now = time.monotonic()
    if not refresh and _REDUCED_MOTION_CACHE is not None and (now - _REDUCED_MOTION_CACHE[0]) < 10.0:
        return _REDUCED_MOTION_CACHE[1]
    enabled = True
    try:
        anim = ctypes.wintypes.BOOL(True)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETCLIENTAREAANIMATION,
            0,
            ctypes.byref(anim),
            0,
        )
        if ok:
            enabled = bool(anim.value)
    except Exception:
        enabled = True
    reduced = not enabled
    _REDUCED_MOTION_CACHE = (now, reduced)
    return reduced

_DWMWA_EXCLUDED_FROM_PEEK = 12
_DWMWA_USE_HOSTBACKDROPBRUSH = 17
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWA_SYSTEMBACKDROP_TYPE = 38
_DWMWCP_ROUND = 2
_DWMSBT_DISABLE = 1
_DWMSBT_MAINWINDOW = 2  # Mica
_DWMSBT_TABBEDWINDOW = 4  # Mica Alt
_WCA_ACCENT_POLICY = 19
_ACCENT_DISABLED = 0
_ACCENT_ENABLE_TRANSPARENTGRADIENT = 2
_ACCENT_ENABLE_BLURBEHIND = 3
_ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_SHOWWINDOW = 0x0040
_GWLP_WNDPROC = -4
_WM_DESTROY = 0x0002
_WM_SHOWWINDOW = 0x0018
_WM_WINDOWPOSCHANGED = 0x0047
_WM_MOUSEWHEEL = 0x020A
_SW_HIDE = 0
_SW_SHOWNOACTIVATE = 4


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


class _ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint),
        ("AnimationId", ctypes.c_int),
    ]


class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


def _acrylic_gradient_color(tint_hex: str, is_light: bool, opacity: float, mode: str = "acrylic") -> int:
    # WCA GradientColor uses 0xAABBGGRR with pure achromatic base and monotonic frost across 0.20..1.00
    s = max(0.20, min(1.0, float(opacity)))
    t = (s - 0.20) / 0.80
    m = str(mode or "acrylic").strip().lower()
    tint_u = (tint_hex or "").strip().upper()
    if is_light:
        tr, _tg, tb = parse_hex_rgb(tint_hex or "#F4F4F7")
        base = "#F6F2EB" if tr > tb + 12 else "#F4F4F7"
        blended = blend_hex(base, tint_hex or base, 0.24)
        if m == "mica":
            alpha = int(round(0x84 + t * (0xEC - 0x84)))
        elif m == "mica_alt":
            alpha = int(round(0x94 + t * (0xF2 - 0x94)))
        else:
            alpha = int(round(0x72 + t * (0xE6 - 0x72)))
    else:
        base = "#16161A"
        if tint_u in ("", "#1C1C1E", "#111317", "#121215", "#161B22", "#141418"):
            blended = base
        else:
            blended = blend_hex(base, tint_hex, 0.28)
        if m == "mica":
            alpha = int(round(0x4C + t * (0xE4 - 0x4C)))
        elif m == "mica_alt":
            alpha = int(round(0x5E + t * (0xEC - 0x5E)))
        else:
            alpha = int(round(0x34 + t * (0xDC - 0x34)))
    r, g, b = parse_hex_rgb(blended)
    return (alpha << 24) | (b << 16) | (g << 8) | r


def apply_win11_backdrop(
    win: tk.Misc | None,
    backdrop: str,
    is_light: bool,
    solid_bg: str,
    is_popup: bool,
    tint_hex: str = "#1C1C1E",
    opacity: float = 0.90,
    use_colorkey: bool = True,
) -> bool:
    """Apply verified Windows 11 Build 26300 DWM backdrop (mica, mica_alt, acrylic, solid)."""
    if sys.platform != "win32" or win is None:
        return False
    mode = str(backdrop or "solid").strip().lower()
    if mode not in {"mica", "mica_alt", "acrylic", "solid"} or is_high_contrast():
        mode = "solid"
    try:
        if not win.winfo_exists():
            return False
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        wid = int(win.winfo_id())
        hwnd = int(user32.GetAncestor(wid, _GA_ROOT) or wid)
        if not hwnd:
            return False
    except Exception:
        return False

    tint_norm = (tint_hex or "#1C1C1E").strip().upper()
    sig = (mode, bool(is_light), tint_norm, bool(is_popup), round(float(opacity), 2), bool(use_colorkey))
    prev_sig = _BACKDROP_SIG_CACHE.get(hwnd)
    if mode == "solid":
        want_key = ""
        want_bg = solid_bg
    elif use_colorkey:
        key_col = glass_key_for(bool(is_light))
        want_key = key_col
        want_bg = key_col
    else:
        want_key = ""
        want_bg = "#000000"
    try:
        win.configure(bg=want_bg)
    except Exception:
        pass
    try:
        cur_key = str(win.wm_attributes("-transparentcolor") or "").lower()
        if cur_key != want_key.lower():
            win.wm_attributes("-transparentcolor", want_key)
    except Exception:
        pass

    if prev_sig == sig:
        return True

    try:
        swca = getattr(user32, "SetWindowCompositionAttribute", None)
        prev_mode = _BACKDROP_MODE_CACHE.get(hwnd)
        uses_wca = (mode == "acrylic") or (is_popup and mode in ("mica", "mica_alt"))
        prev_used_wca = (prev_mode == "acrylic") or (is_popup and prev_mode in ("mica", "mica_alt"))

        # WCA-only live fast path: update opacity/tint without DWM or SWP_FRAMECHANGED flash
        if (
            swca is not None
            and prev_sig is not None
            and len(prev_sig) >= 6
            and uses_wca
            and prev_used_wca
            and prev_mode == mode
            and prev_sig[1] == bool(is_light)
            and prev_sig[3] == bool(is_popup)
            and prev_sig[5] == bool(use_colorkey)
        ):
            swca.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
            swca.restype = ctypes.wintypes.BOOL
            grad = _acrylic_gradient_color(tint_norm, is_light=is_light, opacity=opacity, mode=mode)
            pol = _ACCENT_POLICY(_ACCENT_ENABLE_ACRYLICBLURBEHIND, 2, grad, 0)
            data_live = _WINDOWCOMPOSITIONATTRIBDATA(
                _WCA_ACCENT_POLICY,
                ctypes.addressof(pol),
                ctypes.sizeof(pol),
            )
            swca(ctypes.wintypes.HWND(hwnd), ctypes.byref(data_live))
            _BACKDROP_SIG_CACHE[hwnd] = sig
            return True

        # Disable WCA only when leaving WCA or on initial solid/native setup to prevent glass flicker
        if swca is not None and (not uses_wca) and (prev_used_wca or prev_mode is None):
            swca.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
            swca.restype = ctypes.wintypes.BOOL
            disabled = _ACCENT_POLICY(_ACCENT_DISABLED, 0, 0, 0)
            data_off = _WINDOWCOMPOSITIONATTRIBDATA(
                _WCA_ACCENT_POLICY,
                ctypes.addressof(disabled),
                ctypes.sizeof(disabled),
            )
            swca(ctypes.wintypes.HWND(hwnd), ctypes.byref(data_off))

        dark_val = ctypes.c_int(0 if is_light else 1)
        dwmapi.DwmSetWindowAttribute(
            ctypes.wintypes.HWND(hwnd),
            _DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark_val),
            ctypes.sizeof(dark_val),
        )
        corner = ctypes.c_int(_DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(
            ctypes.wintypes.HWND(hwnd),
            _DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(corner),
            ctypes.sizeof(corner),
        )
        if is_popup and mode != "solid":
            one = ctypes.c_int(1)
            dwmapi.DwmSetWindowAttribute(
                ctypes.wintypes.HWND(hwnd),
                _DWMWA_USE_HOSTBACKDROPBRUSH,
                ctypes.byref(one),
                ctypes.sizeof(one),
            )
            dwmapi.DwmSetWindowAttribute(
                ctypes.wintypes.HWND(hwnd),
                _DWMWA_EXCLUDED_FROM_PEEK,
                ctypes.byref(one),
                ctypes.sizeof(one),
            )

        if mode == "solid":
            sbt = ctypes.c_int(_DWMSBT_DISABLE)
            dwmapi.DwmSetWindowAttribute(ctypes.wintypes.HWND(hwnd), _DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(sbt), ctypes.sizeof(sbt))
            margins = _MARGINS(0, 0, 0, 0)
            dwmapi.DwmExtendFrameIntoClientArea(ctypes.wintypes.HWND(hwnd), ctypes.byref(margins))
        elif mode in ("mica", "mica_alt") and not is_popup:
            margins = _MARGINS(-1, -1, -1, -1)
            dwmapi.DwmExtendFrameIntoClientArea(ctypes.wintypes.HWND(hwnd), ctypes.byref(margins))
            sbt = ctypes.c_int(_DWMSBT_MAINWINDOW if mode == "mica" else _DWMSBT_TABBEDWINDOW)
            dwmapi.DwmSetWindowAttribute(ctypes.wintypes.HWND(hwnd), _DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(sbt), ctypes.sizeof(sbt))
        else:
            # Borderless popups use live WCA Acrylic for all glass modes (native Mica/Mica Alt stall flat on overrideredirect windows)
            sbt = ctypes.c_int(_DWMSBT_DISABLE)
            dwmapi.DwmSetWindowAttribute(ctypes.wintypes.HWND(hwnd), _DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(sbt), ctypes.sizeof(sbt))
            # Extending margins with WCA on framed windows renders black on Win11 Build 26300
            margins = _MARGINS(-1, -1, -1, -1) if is_popup else _MARGINS(0, 0, 0, 0)
            dwmapi.DwmExtendFrameIntoClientArea(ctypes.wintypes.HWND(hwnd), ctypes.byref(margins))
            if swca is not None:
                swca.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
                swca.restype = ctypes.wintypes.BOOL
                grad = _acrylic_gradient_color(tint_norm, is_light=is_light, opacity=opacity, mode=mode)
                pol = _ACCENT_POLICY(_ACCENT_ENABLE_ACRYLICBLURBEHIND, 2, grad, 0)
                data_on = _WINDOWCOMPOSITIONATTRIBDATA(
                    _WCA_ACCENT_POLICY,
                    ctypes.addressof(pol),
                    ctypes.sizeof(pol),
                )
                swca(ctypes.wintypes.HWND(hwnd), ctypes.byref(data_on))

        user32.SetWindowPos(
            ctypes.wintypes.HWND(hwnd),
            0,
            0,
            0,
            0,
            0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
        )
        # Skip RedrawWindow while win32_freeze_redraw holds this HWND so theme swaps composite atomically
        if _FREEZE_DEPTH.get(hwnd, 0) == 0:
            rdw_flags = _RDW_INVALIDATE | _RDW_ALLCHILDREN | _RDW_UPDATENOW | _RDW_FRAME
            user32.RedrawWindow(ctypes.wintypes.HWND(hwnd), None, None, rdw_flags)
        dwmapi.DwmFlush()
        _BACKDROP_SIG_CACHE[hwnd] = sig
        _BACKDROP_MODE_CACHE[hwnd] = mode
        return True
    except Exception:
        return False


@contextlib.contextmanager
def win32_freeze_redraw(widget: tk.Misc | None) -> Iterator[None]:
    """Re-entrantly freeze Win32 repaints on opaque child frames only.

    Never sends WM_SETREDRAW(0) to Toplevels or children of -transparentcolor glass
    windows because DefWindowProc clears WS_VISIBLE and blanks the foreground window.
    """
    hwnd = 0
    user32 = None
    frozen = False
    if sys.platform == "win32" and widget is not None and not isinstance(widget, (tk.Tk, tk.Toplevel)):
        try:
            if widget.winfo_exists() and widget.winfo_viewable():
                top = widget.winfo_toplevel()
                if str(top.wm_attributes("-transparentcolor") or "") == "":
                    user32 = ctypes.windll.user32
                    wid = int(widget.winfo_id())
                    hwnd = wid
                    if hwnd:
                        depth = _FREEZE_DEPTH.get(hwnd, 0) + 1
                        _FREEZE_DEPTH[hwnd] = depth
                        frozen = True
                        if depth == 1:
                            try:
                                user32.SendMessageW(hwnd, _WM_SETREDRAW, 0, 0)
                            except Exception:
                                pass
        except Exception:
            hwnd = 0
            frozen = False
    try:
        yield
    finally:
        if frozen and hwnd and user32 is not None:
            rem = _FREEZE_DEPTH.get(hwnd, 1) - 1
            if rem > 0:
                _FREEZE_DEPTH[hwnd] = rem
            else:
                _FREEZE_DEPTH.pop(hwnd, None)
                # Flush child layout atomically before unfreezing; never call on Toplevels to avoid geometry drift
                if not isinstance(widget, (tk.Tk, tk.Toplevel)):
                    try:
                        if widget.winfo_exists():
                            widget.update_idletasks()
                    except Exception:
                        pass
                try:
                    user32.SendMessageW(hwnd, _WM_SETREDRAW, 1, 0)
                    user32.RedrawWindow(
                        hwnd,
                        None,
                        None,
                        _RDW_INVALIDATE | _RDW_ALLCHILDREN | _RDW_UPDATENOW,
                    )
                except Exception:
                    pass


def animate_window_alpha(
    win: tk.Toplevel,
    start_alpha: float,
    end_alpha: float,
    *,
    duration_ms: int = 140,
    fps: int = 60,
    start_y: int | None = None,
    end_y: int | None = None,
    x: int | None = None,
    width: int | None = None,
    height: int | None = None,
    companion: tk.Toplevel | None = None,
    on_complete: Callable[[], None] | None = None,
) -> Callable[[], None]:
    """Smoothly fade a Toplevel window alpha (and optionally slide Y) at 60fps."""
    state: dict[str, object] = {"after_id": None, "cancelled": False}
    dur_s = max(0.04, float(duration_ms) / 1000.0)
    frame_ms = max(8, int(round(1000.0 / max(15, int(fps)))))
    start_ts = time.monotonic()
    a0 = max(0.0, min(1.0, float(start_alpha)))
    a1 = max(0.0, min(1.0, float(end_alpha)))
    move_y = (start_y is not None and end_y is not None and x is not None)

    def _cancel() -> None:
        state["cancelled"] = True
        aid = state["after_id"]
        state["after_id"] = None
        if aid is not None:
            try:
                win.after_cancel(str(aid))
            except Exception:
                pass

    def _apply(p: float) -> None:
        alpha = max(0.0, min(1.0, a0 + (a1 - a0) * p))
        try:
            win.attributes("-alpha", alpha)
            if companion is not None:
                try:
                    if companion.winfo_exists() and companion.winfo_viewable():
                        companion.attributes("-alpha", alpha)
                except Exception:
                    pass
            if move_y:
                assert start_y is not None and end_y is not None and x is not None
                cur_y = int(round(start_y + (end_y - start_y) * p))
                w = int(width) if width is not None else int(win.winfo_width() or 0)
                h = int(height) if height is not None else int(win.winfo_height() or 0)
                if w > 0 and h > 0:
                    win.geometry(f"{w}x{h}+{int(x)}+{cur_y}")
                else:
                    win.geometry(f"+{int(x)}+{cur_y}")
        except Exception:
            pass

    def _tick() -> None:
        state["after_id"] = None
        if state["cancelled"]:
            return
        try:
            if not win.winfo_exists():
                state["cancelled"] = True
                return
        except Exception:
            state["cancelled"] = True
            return

        raw_t = max(0.0, min(1.0, (time.monotonic() - start_ts) / dur_s))
        eased = _cubic_bezier_y(raw_t)
        _apply(eased)

        if raw_t >= 1.0:
            if companion is not None:
                try:
                    if companion.winfo_exists() and companion.winfo_viewable():
                        companion.attributes("-alpha", a1)
                except Exception:
                    pass
            if on_complete is not None:
                try:
                    on_complete()
                except Exception:
                    pass
            return

        try:
            state["after_id"] = win.after(frame_ms, _tick)
        except Exception:
            state["after_id"] = None

    if prefers_reduced_motion():
        _apply(1.0)
        if on_complete is not None:
            try:
                on_complete()
            except Exception:
                pass
        return _cancel
    _apply(0.0)
    try:
        if win.winfo_exists():
            state["after_id"] = win.after(frame_ms, _tick)
    except Exception:
        pass
    return _cancel


def _cubic_bezier_y(t: float, p1x: float = 0.22, p1y: float = 1.0, p2x: float = 0.36, p2y: float = 1.0) -> float:
    """Evaluate CSS cubic-bezier(0.22, 1, 0.36, 1) easing curve at normalized time t in [0, 1]."""
    x = max(0.0, min(1.0, float(t)))
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0

    # Newton-Raphson solve for parameter u where Bx(u) = x
    u = x
    for _ in range(6):
        inv = 1.0 - u
        bx = 3.0 * inv * inv * u * p1x + 3.0 * inv * u * u * p2x + u * u * u
        dx = 3.0 * inv * inv * p1x + 6.0 * inv * u * (p2x - p1x) + 3.0 * u * u * (1.0 - p2x)
        if abs(dx) < 1e-6:
            break
        u = max(0.0, min(1.0, u - (bx - x) / dx))

    inv = 1.0 - u
    return 3.0 * inv * inv * u * p1y + 3.0 * inv * u * u * p2y + u * u * u


class SpringAnimator:
    """Critically damped spring animator driving 60fps Tk after() callbacks.

    Preset matches @guanmo_ai craft standard: stiffness=450, damping=36, mass=0.8.
    Safe to instantiate with widget=None for deterministic headless unit tests.
    """

    def __init__(
        self,
        widget: tk.Misc | None = None,
        initial: float = 0.0,
        *,
        stiffness: float = 450.0,
        damping: float = 36.0,
        mass: float = 0.8,
        epsilon: float = 0.002,
        fps: int = 60,
        on_update: Callable[[float], None] | None = None,
        on_complete: Callable[[], None] | None = None,
    ) -> None:
        self._widget = widget
        self._value = float(initial)
        self._target = float(initial)
        self._velocity = 0.0
        self.stiffness = float(stiffness)
        self.damping = float(damping)
        self.mass = max(0.05, float(mass))
        self.epsilon = max(1e-5, float(epsilon))
        self._frame_ms = max(8, int(round(1000.0 / max(15, int(fps)))))
        self._on_update = on_update
        self._on_complete = on_complete
        self._after_id: str | None = None
        self._last_ts: float | None = None
        self._destroyed = False

    @property
    def value(self) -> float:
        return self._value

    @property
    def velocity(self) -> float:
        return self._velocity

    @property
    def target(self) -> float:
        return self._target

    @property
    def is_running(self) -> bool:
        return self._after_id is not None

    def step(self, dt: float) -> float:
        """Advance spring state by dt seconds using sub-stepped semi-implicit Euler."""
        rem = max(0.0, min(0.064, float(dt)))
        if rem <= 0.0:
            return self._value
        substeps = max(1, int(rem / 0.004) + 1)
        h = rem / substeps
        k = self.stiffness
        c = self.damping
        m = self.mass
        tgt = self._target
        x = self._value
        v = self._velocity
        for _ in range(substeps):
            acc = (-k * (x - tgt) - c * v) / m
            v += acc * h
            x += v * h
        if abs(x - tgt) < self.epsilon and abs(v) < self.epsilon * 5.0:
            x = tgt
            v = 0.0
        self._value = x
        self._velocity = v
        return x

    def is_settled(self) -> bool:
        return abs(self._value - self._target) <= self.epsilon and abs(self._velocity) <= self.epsilon * 5.0

    def set_value(self, value: float) -> None:
        """Cancel any active transition and snap immediately to value."""
        self.cancel()
        self._value = float(value)
        self._target = float(value)
        self._velocity = 0.0
        if self._on_update is not None and not self._destroyed:
            self._on_update(self._value)

    def animate_to(
        self,
        target: float,
        on_update: Callable[[float], None] | None = None,
        on_complete: Callable[[], None] | None = None,
    ) -> None:
        """Smoothly spring toward target at 60fps via Tk after()."""
        if self._destroyed:
            return
        self._target = float(target)
        if on_update is not None:
            self._on_update = on_update
        if on_complete is not None:
            self._on_complete = on_complete

        if prefers_reduced_motion() or self.is_settled():
            self.cancel()
            self._value = self._target
            self._velocity = 0.0
            if self._on_update is not None:
                self._on_update(self._value)
            if self._on_complete is not None:
                self._on_complete()
            return

        if self._widget is None:
            return

        if self._after_id is None:
            self._last_ts = time.monotonic()
            self._schedule_tick()

    def _schedule_tick(self) -> None:
        if self._destroyed or self._widget is None:
            self._after_id = None
            return
        try:
            if not self._widget.winfo_exists():
                self._destroyed = True
                self._after_id = None
                return
            self._after_id = self._widget.after(self._frame_ms, self._tick)
        except Exception:
            self._after_id = None

    def _tick(self) -> None:
        self._after_id = None
        if self._destroyed or self._widget is None:
            return
        try:
            if not self._widget.winfo_exists():
                self._destroyed = True
                return
        except Exception:
            self._destroyed = True
            return

        now = time.monotonic()
        dt = now - (self._last_ts if self._last_ts is not None else now)
        self._last_ts = now
        if dt <= 0.0:
            dt = self._frame_ms / 1000.0

        val = self.step(dt)
        if self._on_update is not None:
            try:
                self._on_update(val)
            except Exception:
                pass

        if self.is_settled():
            self._value = self._target
            self._velocity = 0.0
            if self._on_update is not None:
                try:
                    self._on_update(self._value)
                except Exception:
                    pass
            cb = self._on_complete
            if cb is not None:
                try:
                    cb()
                except Exception:
                    pass
            return

        self._schedule_tick()

    def cancel(self) -> None:
        aid = self._after_id
        self._after_id = None
        if aid is not None and self._widget is not None:
            try:
                self._widget.after_cancel(aid)
            except Exception:
                pass

    def destroy(self) -> None:
        self._destroyed = True
        self.cancel()


def animate_fade_slide(
    widget: tk.Misc,
    *,
    mode: str = "in",
    duration_ms: int = 200,
    slide_px: int = 6,
    fps: int = 60,
    base_bg: str | None = None,
    fg_target: str | None = None,
    bg_target: str | None = None,
    on_frame: Callable[[float, int], None] | None = None,
    on_complete: Callable[[], None] | None = None,
) -> Callable[[], None]:
    """Run a 200ms eased fade+slide entrance or exit on inline errors and status banners.

    Returns a cancel() callable safe to invoke on retarget or widget destroy.
    """
    state = {"after_id": None, "cancelled": False}
    dur_s = max(0.05, float(duration_ms) / 1000.0)
    frame_ms = max(8, int(round(1000.0 / max(15, int(fps)))))
    start_ts = time.monotonic()
    is_in = (mode or "in").lower() != "out"

    def _cancel() -> None:
        state["cancelled"] = True
        aid = state["after_id"]
        state["after_id"] = None
        if aid is not None:
            try:
                widget.after_cancel(aid)
            except Exception:
                pass

    def _apply_step(p: float, dy: int) -> None:
        if base_bg is not None:
            try:
                cfg: dict[str, str] = {}
                if fg_target is not None:
                    cfg["fg"] = blend_hex(base_bg, fg_target, p)
                if bg_target is not None:
                    cfg["bg"] = blend_hex(base_bg, bg_target, p)
                if cfg:
                    widget.configure(**cfg)
            except Exception:
                pass
        if on_frame is not None:
            try:
                on_frame(p, dy)
            except Exception:
                pass

    def _tick() -> None:
        state["after_id"] = None
        if state["cancelled"]:
            return
        try:
            if not widget.winfo_exists():
                state["cancelled"] = True
                return
        except Exception:
            state["cancelled"] = True
            return

        raw_t = max(0.0, min(1.0, (time.monotonic() - start_ts) / dur_s))
        eased = _cubic_bezier_y(raw_t)
        progress = eased if is_in else (1.0 - eased)
        dy = int(round((1.0 - progress) * float(slide_px)))
        _apply_step(progress, dy)

        if raw_t >= 1.0:
            if on_complete is not None:
                try:
                    on_complete()
                except Exception:
                    pass
            return

        try:
            state["after_id"] = widget.after(frame_ms, _tick)
        except Exception:
            state["after_id"] = None

    if prefers_reduced_motion():
        _apply_step(1.0 if is_in else 0.0, 0 if is_in else slide_px)
        if on_complete is not None:
            try:
                on_complete()
            except Exception:
                pass
        return _cancel

    init_p = 0.0 if is_in else 1.0
    _apply_step(init_p, int(round((1.0 - init_p) * float(slide_px))))
    try:
        if widget.winfo_exists():
            state["after_id"] = widget.after(frame_ms, _tick)
    except Exception:
        pass
    return _cancel


class FloatingUndoToast:
    """Zero-reflow floating bottom pill overlay with Undo action and 5s countdown bar."""

    def __init__(
        self,
        parent: tk.Misc,
        palette: ThemePalette | None = None,
        *,
        bottom_margin: int = 12,
        width: int = 318,
    ) -> None:
        self._parent = parent
        self._palette = palette or resolve_palette("glass", "#111317", 0.95)
        self._bottom_margin = int(bottom_margin)
        self._width = int(width)
        self._height = 40

        self._destroyed = False
        self._visible = False
        self._on_undo: Callable[[], None] | None = None
        self._on_dismiss: Callable[[], None] | None = None
        self._duration_ms = 5000
        self._start_ts = 0.0
        self._countdown_job: str | None = None
        self._cancel_anim: Callable[[], None] | None = None
        self._undo_state = "default"
        self._undo_label = "Undo"
        self._undo_photo: ImageTk.PhotoImage | None = None

        self._build_widgets()

    @property
    def is_visible(self) -> bool:
        return self._visible

    def _build_widgets(self) -> None:
        pal = self._palette
        pill_bg = pal.bg_pill_active if not pal.is_light else "#1E293B"
        pill_fg = pal.text_primary if not pal.is_light else "#F8FAFC"
        pill_border = pal.border_outer if not pal.is_light else "#334155"

        self.frame = tk.Frame(
            self._parent,
            width=self._width,
            height=self._height,
            bg=pill_bg,
            highlightthickness=1,
            highlightbackground=pill_border,
            highlightcolor=pal.focus_ring,
            bd=0,
        )
        self.frame.pack_propagate(False)

        self._content = tk.Frame(self.frame, bg=pill_bg, bd=0)
        self._content.pack(fill="both", expand=True, padx=10, pady=(4, 2))

        self.msg_label = tk.Label(
            self._content,
            text="",
            bg=pill_bg,
            fg=pill_fg,
            font=("Segoe UI Semibold", 9),
            anchor="w",
        )
        self.msg_label.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.undo_btn = tk.Label(
            self._content,
            bg=pill_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            takefocus=1,
        )
        self.undo_btn.pack(side="right")

        self._undo_pressed = False

        def _on_undo_enter(_e: tk.Event) -> None:
            self._set_undo_state("hover")

        def _on_undo_leave(_e: tk.Event) -> None:
            self._undo_pressed = False
            self._set_undo_state("default")

        def _on_undo_press(_e: tk.Event) -> None:
            self._undo_pressed = True
            self._set_undo_state("pressed")

        self.undo_btn.bind("<Enter>", _on_undo_enter)
        self.undo_btn.bind("<Leave>", _on_undo_leave)
        self.undo_btn.bind("<ButtonPress-1>", _on_undo_press)
        self.undo_btn.bind("<ButtonRelease-1>", self._on_undo_click)
        self.undo_btn.bind("<FocusIn>", lambda _e: self._set_undo_state("focused"))
        self.undo_btn.bind("<FocusOut>", lambda _e: self._set_undo_state("default"))
        self.undo_btn.bind("<Return>", lambda _e: self.undo())
        self.undo_btn.bind("<space>", lambda _e: self.undo())

        self._bar_canvas = tk.Canvas(
            self.frame,
            height=3,
            bg=blend_hex(pill_bg, pill_border, 0.45),
            highlightthickness=0,
            bd=0,
        )
        self._bar_canvas.pack(fill="x", side="bottom")
        self._bar_rect = self._bar_canvas.create_rectangle(
            0, 0, self._width, 3, fill=pal.accent, outline=""
        )
        self._render_undo_button()

    def _set_undo_state(self, state: str) -> None:
        if self._destroyed:
            return
        self._undo_state = state
        self._render_undo_button()

    def _render_undo_button(self) -> None:
        if self._destroyed:
            return
        pal = self._palette
        btn_bg = pal.accent
        btn_fg = pal.accent_fg
        if self._undo_state == "hover":
            btn_bg = pal.accent_hover
        elif self._undo_state == "pressed":
            btn_bg = pal.accent_pressed
        elif self._undo_state == "disabled":
            btn_bg = pal.bg_disabled
            btn_fg = pal.fg_disabled
        img = render_rounded_button(
            self._undo_label,
            width=58,
            height=24,
            fill=btn_bg,
            fg=btn_fg,
            radius=RADIUS_CONTROL,
            focused=(self._undo_state == "focused"),
            focus_color=pal.focus_ring,
            bold=True,
            state=self._undo_state,
            palette=pal,
        )
        self._undo_photo = ImageTk.PhotoImage(img)
        try:
            self.undo_btn.configure(image=self._undo_photo)
        except Exception:
            pass

    def update_palette(self, palette: ThemePalette) -> None:
        self._palette = palette
        if self._destroyed:
            return
        pill_bg = palette.bg_pill_active if not palette.is_light else "#1E293B"
        pill_fg = palette.text_primary if not palette.is_light else "#F8FAFC"
        pill_border = palette.border_outer if not palette.is_light else "#334155"
        try:
            self.frame.configure(bg=pill_bg, highlightbackground=pill_border, highlightcolor=palette.focus_ring)
            self._content.configure(bg=pill_bg)
            self.msg_label.configure(bg=pill_bg, fg=pill_fg)
            self.undo_btn.configure(bg=pill_bg)
            self._bar_canvas.configure(bg=blend_hex(pill_bg, pill_border, 0.45))
            self._bar_canvas.itemconfigure(self._bar_rect, fill=palette.accent)
        except Exception:
            pass
        self._render_undo_button()

    def _cancel_timers(self) -> None:
        if self._countdown_job is not None:
            try:
                self._parent.after_cancel(self._countdown_job)
            except Exception:
                pass
            self._countdown_job = None
        if self._cancel_anim is not None:
            try:
                self._cancel_anim()
            except Exception:
                pass
            self._cancel_anim = None

    def show(
        self,
        message: str,
        on_undo: Callable[[], None],
        duration_ms: int = 5000,
        undo_label: str = "Undo",
        on_dismiss: Callable[[], None] | None = None,
    ) -> None:
        """Display floating bottom pill overlay with zero reflow and 5s countdown."""
        if self._destroyed:
            return
        self._cancel_timers()
        self._on_undo = on_undo
        self._on_dismiss = on_dismiss
        self._duration_ms = max(500, int(duration_ms))
        self._undo_label = undo_label or "Undo"
        self._undo_state = "default"
        self._start_ts = time.monotonic()
        self._visible = True

        self.msg_label.configure(text=str(message))
        self._render_undo_button()
        self._update_bar(1.0)

        target_y = -self._bottom_margin
        self.frame.place(relx=0.5, rely=1.0, anchor="s", y=target_y + 10)
        self.frame.lift()

        def _on_enter_frame(_p: float, dy: int) -> None:
            if not self._destroyed and self._visible:
                try:
                    self.frame.place_configure(y=target_y + dy)
                except Exception:
                    pass

        self._cancel_anim = animate_fade_slide(
            self.frame,
            mode="in",
            duration_ms=200,
            slide_px=10,
            on_frame=_on_enter_frame,
        )
        self._schedule_countdown()

    def _update_bar(self, frac: float) -> None:
        if self._destroyed:
            return
        w = max(0, int(round(self._width * max(0.0, min(1.0, frac)))))
        try:
            self._bar_canvas.coords(self._bar_rect, 0, 0, w, 3)
        except Exception:
            pass

    def _schedule_countdown(self) -> None:
        if self._destroyed or not self._visible:
            return
        try:
            if not self._parent.winfo_exists():
                self._destroyed = True
                return
            self._countdown_job = self._parent.after(33, self._countdown_tick)
        except Exception:
            self._countdown_job = None

    def _countdown_tick(self) -> None:
        self._countdown_job = None
        if self._destroyed or not self._visible:
            return
        elapsed_ms = (time.monotonic() - self._start_ts) * 1000.0
        rem_frac = max(0.0, 1.0 - elapsed_ms / float(self._duration_ms))
        self._update_bar(rem_frac)
        if rem_frac <= 0.0:
            self.dismiss(expired=True)
            return
        self._schedule_countdown()

    def _on_undo_click(self, _event: tk.Event) -> None:
        if not self._undo_pressed:
            return
        self._undo_pressed = False
        self.undo()

    def undo(self) -> None:
        if self._destroyed or not self._visible:
            return
        cb = self._on_undo
        self._on_undo = None
        self._on_dismiss = None
        self._hide_animated()
        if cb is not None:
            cb()

    def dismiss(self, expired: bool = False) -> None:
        if self._destroyed or not self._visible:
            return
        cb = self._on_dismiss
        self._on_undo = None
        self._on_dismiss = None
        self._hide_animated()
        if expired and cb is not None:
            cb()

    def _hide_animated(self) -> None:
        self._cancel_timers()
        self._visible = False
        target_y = -self._bottom_margin

        def _on_exit_frame(p: float, _dy: int) -> None:
            if not self._destroyed and not self._visible:
                try:
                    self.frame.place_configure(y=target_y + int(round((1.0 - p) * 10)))
                except Exception:
                    pass

        def _finish_hide() -> None:
            if not self._destroyed and not self._visible:
                try:
                    self.frame.place_forget()
                except Exception:
                    pass

        self._cancel_anim = animate_fade_slide(
            self.frame,
            mode="out",
            duration_ms=180,
            slide_px=10,
            on_frame=_on_exit_frame,
            on_complete=_finish_hide,
        )

    def destroy(self) -> None:
        self._destroyed = True
        self._visible = False
        self._cancel_timers()
        self._on_undo = None
        self._on_dismiss = None
        try:
            self.frame.destroy()
        except Exception:
            pass


class FluentDropdown:
    """Zero-flash, 5-state keyboard-accessible Fluent dropdown with animated menu popup."""

    def __init__(
        self,
        parent: tk.Misc,
        options: list[tuple[str, str, str]],
        value: str,
        on_change: Callable[[str], None],
        palette: ThemePalette | None = None,
        *,
        width: int = 240,
        height: int = 30,
        disabled: bool = False,
        prefer_above: bool = False,
    ) -> None:
        self._parent = parent
        self._options = list(options)
        self._value = value if any(k == value for k, _, _ in self._options) else (self._options[0][0] if self._options else "")
        self._on_change = on_change
        self._palette = palette or resolve_palette("glass", "#111317", 0.95)
        self._width = max(80, int(width))
        self._height = max(24, int(height))
        self._disabled = bool(disabled)
        self._prefer_above = bool(prefer_above)
        self._state = "disabled" if self._disabled else "default"
        self._pressed = False
        self._destroyed = False
        self._popup: tk.Toplevel | None = None
        self._popup_gen = 0
        self._closing_popup = False
        self._anim_cancel: Callable[[], None] | None = None
        self._highlight_idx = self._index_of(self._value)
        self._row_frames: list[tk.Label] = []
        self._menu_photos: list[ImageTk.PhotoImage] = []
        self._photo: ImageTk.PhotoImage | None = None
        self._outside_bind_id: str | None = None

        bg = str(parent.cget("bg")) if hasattr(parent, "cget") else self._palette.bg_elevated
        self.widget = tk.Label(
            parent,
            bg=bg,
            bd=0,
            padx=0,
            pady=0,
            highlightthickness=0,
            takefocus=0 if self._disabled else 1,
            cursor="arrow" if self._disabled else "hand2",
        )
        self.widget.bind("<Enter>", self._on_enter)
        self.widget.bind("<Leave>", self._on_leave)
        self.widget.bind("<ButtonPress-1>", self._on_press)
        self.widget.bind("<ButtonRelease-1>", self._on_release)
        self.widget.bind("<FocusIn>", self._on_focus_in)
        self.widget.bind("<FocusOut>", self._on_focus_out)
        self.widget.bind("<Return>", lambda _e: (self.toggle_popup(), "break")[1])
        self.widget.bind("<space>", lambda _e: (self.toggle_popup(), "break")[1])
        self.widget.bind("<Down>", lambda _e: (self.open_popup(), "break")[1])
        self.widget.bind("<Up>", lambda _e: (self.open_popup(), "break")[1])
        self.widget.bind("<Escape>", lambda _e: (self.close_popup(), "break")[1])
        self.widget.bind("<Destroy>", lambda _e: self.close_popup())
        self._render_trigger()

    def pack(self, **kwargs: object) -> "FluentDropdown":
        self.widget.pack(**kwargs)
        return self

    def grid(self, **kwargs: object) -> "FluentDropdown":
        self.widget.grid(**kwargs)
        return self

    @property
    def value(self) -> str:
        return self._value

    @property
    def is_open(self) -> bool:
        try:
            return (
                self._popup is not None
                and not self._closing_popup
                and bool(self._popup.winfo_exists())
            )
        except Exception:
            return False

    def _index_of(self, key: str) -> int:
        for i, (k, _l, _s) in enumerate(self._options):
            if k == key:
                return i
        return 0

    def _label_for(self, key: str) -> str:
        for k, lbl, _s in self._options:
            if k == key:
                return lbl
        return key

    def set_value(self, value: str, emit: bool = False) -> None:
        if not any(k == value for k, _, _ in self._options):
            return
        self._value = value
        self._highlight_idx = self._index_of(value)
        self._render_trigger()
        if emit:
            self._on_change(value)

    def update_palette(self, palette: ThemePalette, parent_bg: str | None = None) -> None:
        self._palette = palette
        if self._destroyed:
            return
        try:
            if parent_bg is not None:
                self.widget.configure(bg=parent_bg)
        except Exception:
            pass
        self._render_trigger()

    def _render_trigger(self) -> None:
        if self._destroyed:
            return
        try:
            if not self.widget.winfo_exists():
                return
        except Exception:
            return
        im = render_dropdown_trigger(
            self._label_for(self._value),
            width=self._width,
            height=self._height,
            palette=self._palette,
            state="disabled" if self._disabled else self._state,
            is_open=self.is_open,
            surface_bg=str(self.widget.cget("bg")),
        )
        ph = ImageTk.PhotoImage(im, master=self.widget)
        self._photo = ph
        try:
            self.widget.configure(image=ph)
        except Exception:
            pass

    def _on_enter(self, _e: tk.Event) -> None:
        if self._disabled:
            return
        self._state = "hover"
        self._render_trigger()

    def _on_leave(self, _e: tk.Event) -> None:
        if self._disabled:
            return
        self._pressed = False
        self._state = "focused" if self._has_focus() else "default"
        self._render_trigger()

    def _on_press(self, _e: tk.Event) -> None:
        if self._disabled:
            return
        self._pressed = True
        self._state = "pressed"
        self._render_trigger()

    def _on_release(self, _e: tk.Event) -> None:
        if self._disabled:
            return
        was = self._pressed
        self._pressed = False
        self._state = "hover"
        self._render_trigger()
        if was:
            self.toggle_popup()

    def _on_focus_in(self, _e: tk.Event) -> None:
        if self._disabled:
            return
        self._state = "focused"
        self._render_trigger()

    def _on_focus_out(self, _e: tk.Event) -> None:
        if self._disabled:
            return
        self._state = "default"
        self._render_trigger()

    def _has_focus(self) -> bool:
        try:
            return self.widget.focus_get() is self.widget
        except Exception:
            return False

    def toggle_popup(self) -> None:
        if self.is_open:
            self.close_popup()
        else:
            self.open_popup()

    def open_popup(self) -> None:
        if self._disabled or self._destroyed or self.is_open or not self._options:
            return
        if self._popup is not None:
            self.close_popup(immediate=True)
        self._popup_gen += 1
        self._closing_popup = False
        pal = self._palette
        pop_bg = ("#FAFAFC" if pal.is_light else "#18181D") if pal.is_real_glass else pal.bg_elevated
        pop = tk.Toplevel(self.widget)
        pop.withdraw()
        pop.overrideredirect(True)
        pop.attributes("-topmost", True)
        pop.configure(bg=pal.border_outer)
        self._popup = pop
        self._highlight_idx = self._index_of(self._value)
        self._row_frames = []
        self._menu_photos = []

        inner = tk.Frame(pop, bg=pop_bg, padx=5, pady=5)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        has_sub = any(bool(sub) for _k, _l, sub in self._options)
        try:
            max_opt_w = max(160, int(pop.winfo_screenwidth()) - 32)
        except Exception:
            max_opt_w = 480
        opt_w = min(max_opt_w, max(self._width - 12, 232 if has_sub else 160))
        for idx, (key, lbl, subtitle) in enumerate(self._options):
            opt_h = 42 if subtitle else 32
            rf = tk.Label(inner, bg=pop_bg, bd=0, cursor="hand2")
            rf.pack(fill="x", pady=1)
            rf._opt_meta = (key, lbl, subtitle, opt_w, opt_h, pop_bg)  # type: ignore[attr-defined]
            self._row_frames.append(rf)

            def _bind_row(i: int = idx, k: str = key, r: tk.Label = rf) -> None:
                pressed_r = [False]

                def _enter(_e: tk.Event) -> None:
                    self._highlight_idx = i
                    self._paint_rows()

                def _leave(_e: tk.Event) -> None:
                    pressed_r[0] = False

                def _press(_e: tk.Event) -> None:
                    pressed_r[0] = True
                    self._highlight_idx = i
                    self._paint_rows(pressed=True)

                def _release(_e: tk.Event) -> None:
                    was_p = pressed_r[0]
                    pressed_r[0] = False
                    if was_p:
                        self._select_key(k)

                r.bind("<Enter>", _enter)
                r.bind("<Leave>", _leave)
                r.bind("<ButtonPress-1>", _press)
                r.bind("<ButtonRelease-1>", _release)

            _bind_row()

        self._paint_rows()
        pop.bind("<Escape>", lambda _e: (self.close_popup(restore_focus=True), "break")[1])
        pop.bind("<Up>", lambda _e: (self._move_highlight(-1), "break")[1])
        pop.bind("<Down>", lambda _e: (self._move_highlight(1), "break")[1])
        pop.bind("<Return>", lambda _e: (self._select_highlighted(), "break")[1])
        pop.bind("<space>", lambda _e: (self._select_highlighted(), "break")[1])
        pop.bind("<FocusOut>", self._on_popup_focus_out)

        pop.update_idletasks()
        pw = max(self._width, pop.winfo_reqwidth())
        ph = pop.winfo_reqheight()
        try:
            wx = self.widget.winfo_rootx()
            ry = self.widget.winfo_rooty()
            wh = self.widget.winfo_height()
            sw = pop.winfo_screenwidth()
            sh = pop.winfo_screenheight()
            wx = max(8, min(sw - pw - 8, wx))
            if self._prefer_above and (ry - ph - 4) >= 8:
                wy = ry - ph - 4
            else:
                wy = ry + wh + 4
                if wy + ph > sh - 36:
                    wy = max(8, ry - ph - 4)
        except Exception:
            wx, wy = 100, 100

        pop.geometry(f"{pw}x{ph}+{wx}+{wy}")
        try:
            pop.attributes("-alpha", 0.0)
        except Exception:
            pass
        pop.update_idletasks()
        pop.deiconify()
        if sys.platform == "win32":
            try:
                wid = int(pop.winfo_id())
                hwnd = int(ctypes.windll.user32.GetAncestor(wid, _GA_ROOT) or wid)
                if hwnd:
                    corner = ctypes.c_int(_DWMWCP_ROUND)
                    ctypes.windll.dwmapi.DwmSetWindowAttribute(
                        ctypes.wintypes.HWND(hwnd),
                        _DWMWA_WINDOW_CORNER_PREFERENCE,
                        ctypes.byref(corner),
                        ctypes.sizeof(corner),
                    )
                    ctypes.windll.user32.SetWindowPos(
                        ctypes.wintypes.HWND(hwnd),
                        ctypes.wintypes.HWND(-1),
                        wx,
                        wy,
                        pw,
                        ph,
                        _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
                    )
                    ctypes.windll.dwmapi.DwmFlush()
            except Exception:
                pass
        pop.lift()
        try:
            pop.focus_force()
        except Exception:
            pass
        if self._anim_cancel is not None:
            self._anim_cancel()
        def _start_pop_anim() -> None:
            if not self._closing_popup and self._popup is pop:
                try:
                    if pop.winfo_exists():
                        self._anim_cancel = animate_window_alpha(
                            pop, 0.0, 1.0, duration_ms=130, start_y=wy - 4, end_y=wy, x=wx, width=pw, height=ph
                        )
                except Exception:
                    pass
        try:
            pop.after(16, _start_pop_anim)
        except Exception:
            _start_pop_anim()
        self._render_trigger()

        try:
            top = self.widget.winfo_toplevel()
            self._outside_bind_id = top.bind("<Button-1>", self._on_outside_click, add="+")
        except Exception:
            self._outside_bind_id = None

    def _paint_rows(self, pressed: bool = False) -> None:
        pal = self._palette
        self._menu_photos = []
        for i, rf in enumerate(self._row_frames):
            if not rf.winfo_exists():
                continue
            key, lbl, subtitle, opt_w, opt_h, pop_bg = rf._opt_meta  # type: ignore[attr-defined]
            im = render_dropdown_option(
                lbl,
                subtitle=subtitle,
                width=opt_w,
                height=opt_h,
                selected=(key == self._value),
                highlighted=(i == self._highlight_idx),
                pressed=(pressed and i == self._highlight_idx),
                palette=pal,
                surface_bg=pop_bg,
            )
            ph = ImageTk.PhotoImage(im, master=rf)
            self._menu_photos.append(ph)
            rf._photo = ph  # type: ignore[attr-defined]
            rf.configure(image=ph, bg=pop_bg)

    def _move_highlight(self, delta: int) -> None:
        if not self._options:
            return
        self._highlight_idx = (self._highlight_idx + delta) % len(self._options)
        self._paint_rows()

    def _select_highlighted(self) -> None:
        if 0 <= self._highlight_idx < len(self._options):
            self._select_key(self._options[self._highlight_idx][0])

    def _select_key(self, key: str) -> None:
        changed = (key != self._value)
        self._value = key
        self.close_popup(restore_focus=True)
        self._render_trigger()
        if changed:
            self._on_change(key)

    def _on_popup_focus_out(self, _e: tk.Event) -> None:
        pop = self._popup
        if pop is None:
            return
        def _check() -> None:
            if not self.is_open:
                return
            try:
                f = pop.focus_get()
                if f is None or (f.winfo_toplevel() is not pop and f is not self.widget):
                    self.close_popup()
            except Exception:
                self.close_popup()
        try:
            pop.after(60, _check)
        except Exception:
            pass

    def _on_outside_click(self, event: tk.Event) -> None:
        if not self.is_open:
            return
        try:
            w = event.widget
            if w is self.widget or (self._popup is not None and w.winfo_toplevel() is self._popup):
                return
        except Exception:
            pass
        self.close_popup()

    def close_popup(self, restore_focus: bool = False, immediate: bool = False) -> None:
        if self._anim_cancel is not None:
            try:
                self._anim_cancel()
            except Exception:
                pass
            self._anim_cancel = None
        if self._outside_bind_id is not None:
            try:
                self.widget.winfo_toplevel().unbind("<Button-1>", self._outside_bind_id)
            except Exception:
                pass
            self._outside_bind_id = None
        pop = self._popup
        if pop is None:
            return
        gen = self._popup_gen

        def _finish() -> None:
            if self._popup is pop:
                self._popup = None
                self._row_frames = []
                self._closing_popup = False
            if not self._destroyed and restore_focus:
                try:
                    if self.widget.winfo_exists():
                        self.widget.focus_set()
                except Exception:
                    pass
            try:
                if pop.winfo_exists():
                    pop.destroy()
            except Exception:
                pass
            if not self._destroyed:
                self._render_trigger()

        if immediate or self._destroyed or prefers_reduced_motion():
            _finish()
            return
        if self._closing_popup:
            return
        self._closing_popup = True
        try:
            cur_a = float(pop.attributes("-alpha"))
        except Exception:
            cur_a = 1.0
        self._anim_cancel = animate_window_alpha(
            pop,
            cur_a,
            0.0,
            duration_ms=150,
            on_complete=lambda: _finish() if (self._popup_gen == gen and self._popup is pop) else None,
        )

    def destroy(self) -> None:
        self._destroyed = True
        self.close_popup(immediate=True)
        try:
            self.widget.destroy()
        except Exception:
            pass


_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000
_WS_EX_NOACTIVATE = 0x08000000


_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    ctypes.wintypes.HWND,
    ctypes.wintypes.UINT,
    ctypes.c_size_t,
    ctypes.c_ssize_t,
) if sys.platform == "win32" else None


def _get_win32_wndproc_apis() -> tuple[object, object, object] | None:
    if sys.platform != "win32":
        return None
    # Private WinDLL instance avoids mutating global ctypes.windll.user32 argtypes used by taskbar_bar.py
    user32 = ctypes.WinDLL("user32")
    get_ptr = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    set_ptr = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    call_wp = user32.CallWindowProcW
    get_ptr.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
    get_ptr.restype = ctypes.c_ssize_t
    set_ptr.argtypes = [ctypes.wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    set_ptr.restype = ctypes.c_ssize_t
    call_wp.argtypes = [ctypes.c_ssize_t, ctypes.wintypes.HWND, ctypes.wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
    call_wp.restype = ctypes.c_ssize_t
    return (get_ptr, set_ptr, call_wp)


def ensure_frameless_focus(win: tk.Misc | None) -> None:
    """Give keyboard focus to an overrideredirect(True) window so Entry typing works reliably."""
    if win is None:
        return
    try:
        if not win.winfo_exists():
            return
        if sys.platform == "win32":
            wid = int(win.winfo_id())
            hwnd = int(ctypes.windll.user32.GetAncestor(wid, _GA_ROOT) or wid)
            if hwnd:
                ctypes.windll.user32.SetForegroundWindow(ctypes.wintypes.HWND(hwnd))
                ctypes.windll.user32.SetFocus(ctypes.wintypes.HWND(hwnd))
        win.focus_force()
    except Exception:
        try:
            win.focus_set()
        except Exception:
            pass


def _sample_live_cursor_if_down(x_root: int, y_root: int) -> tuple[int, int]:
    """Use live Win32 cursor pos when hardware LBUTTON is held; keep synthetic coords in tests."""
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


def create_frameless_drag_handlers(
    win: tk.Toplevel,
    on_moved: Callable[[int, int], None] | None = None,
    plate: "GlassBackdropPlate | None" = None,
    can_start: Callable[[int, int], bool] | None = None,
) -> tuple[Callable[[int, int], None], Callable[[int, int], None], Callable[[int, int], None]]:
    """Return 120Hz coalesced (on_press_xy, on_motion_xy, on_release_xy) dragging win + plate atomically."""
    drag: dict[str, Any] = {
        "active": False,
        "moved": False,
        "sx": 0,
        "sy": 0,
        "wx": 0,
        "wy": 0,
        "last_flush": 0.0,
        "pending_job": None,
        "pending_xy": None,
    }

    def _work_area() -> tuple[int, int, int, int]:
        if sys.platform == "win32":
            rc = ctypes.wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rc), 0):
                return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
        try:
            return (0, 0, int(win.winfo_screenwidth()), int(win.winfo_screenheight()))
        except Exception:
            return (0, 0, 1920, 1080)

    def _flush_pos(xr: int, yr: int) -> None:
        drag["pending_xy"] = None
        drag["last_flush"] = time.monotonic()
        try:
            if not win.winfo_exists():
                drag["active"] = False
                return
            dx = int(xr) - int(drag["sx"])
            dy = int(yr) - int(drag["sy"])
            wl, wt, wr, wb = _work_area()
            ww = max(120, int(win.winfo_width() or 320))
            wh = max(80, int(win.winfo_height() or 240))
            nx = max(wl + 6, min(wr - ww - 6, int(drag["wx"]) + dx))
            ny = max(wt + 6, min(wb - wh - 6, int(drag["wy"]) + dy))
            if sys.platform == "win32":
                wid = int(win.winfo_id())
                hwnd = int(ctypes.windll.user32.GetAncestor(wid, _GA_ROOT) or wid)
                if hwnd:
                    if plate is not None and plate.move_with_front(hwnd, nx, ny):
                        pass
                    else:
                        ctypes.windll.user32.SetWindowPos(
                            ctypes.wintypes.HWND(hwnd),
                            0,
                            nx,
                            ny,
                            0,
                            0,
                            _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE,
                        )
            else:
                win.geometry(f"+{nx}+{ny}")
            if on_moved is not None:
                on_moved(nx, ny)
        except Exception:
            pass

    def _scheduled_flush() -> None:
        drag["pending_job"] = None
        if not drag["active"]:
            drag["pending_xy"] = None
            return
        pt = drag["pending_xy"]
        if pt is None:
            return
        lx, ly = _sample_live_cursor_if_down(pt[0], pt[1])
        _flush_pos(lx, ly)

    def _press_xy(x_root: int, y_root: int) -> None:
        try:
            if not win.winfo_exists():
                return
            sx, sy = _sample_live_cursor_if_down(x_root, y_root)
            if can_start is not None and not can_start(sx, sy):
                drag["active"] = False
                drag["moved"] = False
                return
            if win.focus_get() is None:
                ensure_frameless_focus(win)
            drag["active"] = True
            drag["moved"] = False
            drag["sx"] = sx
            drag["sy"] = sy
            drag["last_flush"] = 0.0
            drag["pending_xy"] = None
            if sys.platform == "win32":
                rc = ctypes.wintypes.RECT()
                wid = int(win.winfo_id())
                hwnd = int(ctypes.windll.user32.GetAncestor(wid, _GA_ROOT) or wid)
                if hwnd and ctypes.windll.user32.GetWindowRect(ctypes.wintypes.HWND(hwnd), ctypes.byref(rc)):
                    drag["wx"] = int(rc.left)
                    drag["wy"] = int(rc.top)
                    return
            drag["wx"] = int(win.winfo_x())
            drag["wy"] = int(win.winfo_y())
        except Exception:
            drag["active"] = False
            drag["moved"] = False

    def _motion_xy(x_root: int, y_root: int) -> None:
        if not drag["active"]:
            return
        lx, ly = _sample_live_cursor_if_down(x_root, y_root)
        if not drag["moved"]:
            dx0 = abs(int(lx) - int(drag["sx"]))
            dy0 = abs(int(ly) - int(drag["sy"]))
            if dx0 <= 4 and dy0 <= 4:
                return
            drag["moved"] = True
            if plate is not None:
                plate.begin_drag()
        now = time.monotonic()
        if float(drag["last_flush"]) == 0.0 or (now - float(drag["last_flush"])) >= 0.008:
            pj = drag["pending_job"]
            if pj is not None:
                drag["pending_job"] = None
                try:
                    win.after_cancel(str(pj))
                except Exception:
                    pass
            _flush_pos(lx, ly)
            return
        drag["pending_xy"] = (lx, ly)
        if drag["pending_job"] is None:
            try:
                drag["pending_job"] = win.after(8, _scheduled_flush)
            except Exception:
                _flush_pos(lx, ly)

    def _release_xy(_x_root: int = 0, _y_root: int = 0) -> None:
        pj = drag["pending_job"]
        drag["pending_job"] = None
        if pj is not None:
            try:
                win.after_cancel(str(pj))
            except Exception:
                pass
        pt = drag["pending_xy"]
        if drag["active"] and drag["moved"] and pt is not None:
            _flush_pos(pt[0], pt[1])
        drag["active"] = False
        drag["moved"] = False
        drag["pending_xy"] = None
        if plate is not None:
            plate.end_drag()

    return (_press_xy, _motion_xy, _release_xy)


def bind_frameless_drag(
    win: tk.Toplevel,
    handle_widgets: list[tk.Widget] | tuple[tk.Widget, ...],
    on_moved: Callable[[int, int], None] | None = None,
    plate: "GlassBackdropPlate | None" = None,
) -> None:
    """Drag a frameless Toplevel via Win32 SetWindowPos clamped inside the monitor work area."""
    press_xy, motion_xy, release_xy = create_frameless_drag_handlers(win, on_moved=on_moved, plate=plate)
    for w in handle_widgets:
        try:
            w.bind("<ButtonPress-1>", lambda e: press_xy(int(getattr(e, "x_root", 0)), int(getattr(e, "y_root", 0))), add="+")
            w.bind("<B1-Motion>", lambda e: motion_xy(int(getattr(e, "x_root", 0)), int(getattr(e, "y_root", 0))), add="+")
            w.bind("<ButtonRelease-1>", lambda e: release_xy(int(getattr(e, "x_root", 0)), int(getattr(e, "y_root", 0))), add="+")
        except Exception:
            pass


class GlassBackdropPlate:
    """Companion non-colorkey Win11 DWM glass plate placed directly beneath a transparent popup."""

    def __init__(self, root: tk.Misc) -> None:
        self._root = root
        self._destroyed = False
        self._active = False
        self._last_geom: tuple[int, int, int, int] | None = None
        self._plate_hwnd: int = 0
        self._attached_hwnd: int = 0
        self._orig_wndproc: int = 0
        self._wndproc_cb: object | None = None
        self._in_wndproc: bool = False
        self._last_wca_grad: int | None = None
        self._dragging_fast: bool = False
        self._on_wheel_win32: Callable[[int, int, int, int], None] | None = None
        self._pending_wheels: list[tuple[int, int, int, int]] = []
        self._wheel_poll_job: str | None = None
        self._last_wheel_sig: tuple[int, int] = (0, 0)
        self.win: tk.Toplevel | None = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg="#000000")
        try:
            self.win.attributes("-alpha", 1.0)
        except Exception:
            pass
        self._init_styles()

    def _init_styles(self) -> None:
        if sys.platform != "win32" or self.win is None:
            return
        try:
            self.win.update_idletasks()
            hwnd = self.get_hwnd()
            if not hwnd:
                return
            self._plate_hwnd = int(hwnd)
            user32 = ctypes.windll.user32
            ex = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            new_ex = (ex | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE) & ~_WS_EX_APPWINDOW
            if new_ex != ex:
                user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, new_ex)
                user32.SetWindowPos(
                    hwnd, 0, 0, 0, 0, 0,
                    _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
                )
            one = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.wintypes.HWND(hwnd),
                _DWMWA_EXCLUDED_FROM_PEEK,
                ctypes.byref(one),
                ctypes.sizeof(one),
            )
        except Exception:
            pass

    def attach(self, front_win: tk.Misc) -> bool:
        """Subclass front_win with a 64-bit-safe WndProc for synchronous 0px plate lockstep."""
        if sys.platform != "win32" or self._destroyed or _WNDPROC_TYPE is None:
            return False
        try:
            if not front_win.winfo_exists():
                return False
            # Refresh cached plate HWND on the Tk thread; _wndproc must never call Tk
            if not self._plate_hwnd:
                self._plate_hwnd = self.get_hwnd()
            user32 = ctypes.windll.user32
            wid = int(front_win.winfo_id())
            front_hwnd = int(user32.GetAncestor(wid, _GA_ROOT) or wid)
            if not front_hwnd:
                return False
            if self._attached_hwnd == front_hwnd and self._wndproc_cb is not None:
                return True
            if self._attached_hwnd:
                self.detach()
            apis = _get_win32_wndproc_apis()
            if apis is None:
                return False
            get_ptr, set_ptr, call_wp = apis
            orig = int(get_ptr(ctypes.wintypes.HWND(front_hwnd), _GWLP_WNDPROC))
            if not orig:
                return False
            self._orig_wndproc = orig
            self._attached_hwnd = front_hwnd
            win32_u = ctypes.WinDLL("user32")
            win32_u.IsWindowVisible.argtypes = [ctypes.wintypes.HWND]
            win32_u.IsWindowVisible.restype = ctypes.wintypes.BOOL
            win32_u.GetWindowRect.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.RECT)]
            win32_u.GetWindowRect.restype = ctypes.wintypes.BOOL
            win32_u.SetWindowPos.argtypes = [
                ctypes.wintypes.HWND, ctypes.wintypes.HWND,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
            ]
            win32_u.SetWindowPos.restype = ctypes.wintypes.BOOL
            win32_u.ShowWindow.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
            win32_u.ShowWindow.restype = ctypes.wintypes.BOOL

            def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                res = 0
                try:
                    res = int(call_wp(orig, hwnd, msg, wparam, lparam))
                except Exception:
                    res = 0
                if self._in_wndproc:
                    return res
                self._in_wndproc = True
                try:
                    plate_hwnd = self._plate_hwnd
                    if msg == _WM_WINDOWPOSCHANGED:
                        if self._active and not self._destroyed and plate_hwnd and win32_u.IsWindowVisible(ctypes.wintypes.HWND(hwnd)):
                            rc = ctypes.wintypes.RECT()
                            if win32_u.GetWindowRect(ctypes.wintypes.HWND(hwnd), ctypes.byref(rc)):
                                w = int(rc.right - rc.left)
                                h = int(rc.bottom - rc.top)
                                if w > 0 and h > 0:
                                    win32_u.SetWindowPos(
                                        ctypes.wintypes.HWND(plate_hwnd),
                                        ctypes.wintypes.HWND(hwnd),
                                        int(rc.left),
                                        int(rc.top),
                                        w,
                                        h,
                                        _SWP_NOACTIVATE,
                                    )
                    elif msg == _WM_SHOWWINDOW and int(wparam) == 0:
                        if plate_hwnd:
                            win32_u.ShowWindow(ctypes.wintypes.HWND(plate_hwnd), _SW_HIDE)
                    elif msg == _WM_MOUSEWHEEL and self._on_wheel_win32 is not None:
                        raw_d = (int(wparam) >> 16) & 0xFFFF
                        delta = raw_d - 0x10000 if raw_d >= 0x8000 else raw_d
                        xs = int(lparam) & 0xFFFF
                        ys = (int(lparam) >> 16) & 0xFFFF
                        if xs >= 0x8000:
                            xs -= 0x10000
                        if ys >= 0x8000:
                            ys -= 0x10000
                        t_ms = int(time.monotonic() * 1000)
                        if len(self._pending_wheels) < 16:
                            self._pending_wheels.append((delta, xs, ys, t_ms))
                    elif msg == _WM_DESTROY:
                        if plate_hwnd:
                            win32_u.ShowWindow(ctypes.wintypes.HWND(plate_hwnd), _SW_HIDE)
                        if self._attached_hwnd == int(hwnd):
                            self._attached_hwnd = 0
                            self._orig_wndproc = 0
                            self._wndproc_cb = None
                            set_ptr(ctypes.wintypes.HWND(hwnd), _GWLP_WNDPROC, int(orig))
                except Exception:
                    pass
                finally:
                    self._in_wndproc = False
                return res

            cb = _WNDPROC_TYPE(_wndproc)
            self._wndproc_cb = cb
            cb_addr = ctypes.cast(cb, ctypes.c_void_p).value
            if cb_addr is None:
                self._wndproc_cb = None
                self._orig_wndproc = 0
                self._attached_hwnd = 0
                return False
            set_ptr(ctypes.wintypes.HWND(front_hwnd), _GWLP_WNDPROC, int(cb_addr))
            return True
        except Exception:
            return False

    def detach(self) -> None:
        """Restore the original front window WndProc cleanly."""
        hwnd = self._attached_hwnd
        orig = self._orig_wndproc
        self._attached_hwnd = 0
        self._orig_wndproc = 0
        cb = self._wndproc_cb
        self._wndproc_cb = None
        if sys.platform != "win32" or not hwnd or not orig or cb is None:
            return
        try:
            if ctypes.windll.user32.IsWindow(ctypes.wintypes.HWND(hwnd)):
                apis = _get_win32_wndproc_apis()
                if apis is not None:
                    _get_ptr, set_ptr, _call_wp = apis
                    set_ptr(ctypes.wintypes.HWND(hwnd), _GWLP_WNDPROC, int(orig))
        except Exception:
            pass

    def get_hwnd(self) -> int:
        if self._destroyed or self.win is None:
            return 0
        try:
            if not self.win.winfo_exists():
                return 0
            wid = int(self.win.winfo_id())
            if sys.platform == "win32":
                return int(ctypes.windll.user32.GetAncestor(wid, _GA_ROOT) or wid)
            return wid
        except Exception:
            return 0

    def apply(self, backdrop: str, is_light: bool, tint_hex: str, opacity: float) -> bool:
        if self._destroyed or self.win is None:
            return False
        mode = str(backdrop or "solid").strip().lower()
        if mode == "solid" or mode not in {"mica", "mica_alt", "acrylic"} or is_high_contrast():
            self._active = False
            self.hide()
            return False
        ok = apply_win11_backdrop(
            self.win,
            backdrop=mode,
            is_light=bool(is_light),
            solid_bg="#000000",
            is_popup=True,
            tint_hex=tint_hex,
            opacity=opacity,
            use_colorkey=False,
        )
        self._active = bool(ok)
        if self._active:
            self._last_wca_grad = _acrylic_gradient_color(tint_hex, is_light=bool(is_light), opacity=opacity, mode=mode)
            try:
                self.win.attributes("-alpha", 1.0)
            except Exception:
                pass
        return bool(ok)

    def _set_wca_accent(self, accent_state: int, grad: int) -> bool:
        if sys.platform != "win32" or self._destroyed or not self._plate_hwnd:
            return False
        try:
            swca = getattr(ctypes.windll.user32, "SetWindowCompositionAttribute", None)
            if swca is None:
                return False
            swca.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
            swca.restype = ctypes.wintypes.BOOL
            pol = _ACCENT_POLICY(int(accent_state), 2, int(grad), 0)
            data = _WINDOWCOMPOSITIONATTRIBDATA(
                _WCA_ACCENT_POLICY,
                ctypes.addressof(pol),
                ctypes.sizeof(pol),
            )
            return bool(swca(ctypes.wintypes.HWND(self._plate_hwnd), ctypes.byref(data)))
        except Exception:
            return False

    def begin_drag(self) -> None:
        """Mark active drag while keeping real frosted Acrylic (state 4) intact.

        Win11 Build 26300 renders state 3 (BLURBEHIND) solid black and state 2 unblurred.
        Atomic BeginDeferWindowPos(2) + 120Hz coalescing achieves ~3ms/move on real Acrylic.
        """
        if self._destroyed or not self._active or self._dragging_fast:
            return
        self._dragging_fast = True

    def end_drag(self) -> None:
        """Clear drag state; real frosted Acrylic (state 4) stayed active throughout."""
        self._dragging_fast = False

    def move_with_front(self, front_hwnd: int, nx: int, ny: int) -> bool:
        """Atomically move front_hwnd and plate_hwnd together via BeginDeferWindowPos."""
        if sys.platform != "win32" or self._destroyed or not self._active or not self._plate_hwnd or not front_hwnd:
            return False
        prev_in = self._in_wndproc
        self._in_wndproc = True
        try:
            u = ctypes.windll.user32
            u.BeginDeferWindowPos.argtypes = [ctypes.c_int]
            u.BeginDeferWindowPos.restype = ctypes.c_void_p
            u.DeferWindowPos.argtypes = [
                ctypes.c_void_p,
                ctypes.wintypes.HWND,
                ctypes.wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            ]
            u.DeferWindowPos.restype = ctypes.c_void_p
            u.EndDeferWindowPos.argtypes = [ctypes.c_void_p]
            u.EndDeferWindowPos.restype = ctypes.wintypes.BOOL
            hdwp = u.BeginDeferWindowPos(2)
            if not hdwp:
                return False
            hdwp = u.DeferWindowPos(
                hdwp,
                ctypes.wintypes.HWND(int(front_hwnd)),
                0,
                int(nx),
                int(ny),
                0,
                0,
                _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE,
            )
            if not hdwp:
                return False
            hdwp = u.DeferWindowPos(
                hdwp,
                ctypes.wintypes.HWND(int(self._plate_hwnd)),
                ctypes.wintypes.HWND(int(front_hwnd)),
                int(nx),
                int(ny),
                0,
                0,
                _SWP_NOSIZE | _SWP_NOACTIVATE,
            )
            if not hdwp:
                return False
            return bool(u.EndDeferWindowPos(hdwp))
        except Exception:
            return False
        finally:
            self._in_wndproc = prev_in

    def update_opacity(self, backdrop: str, is_light: bool, tint_hex: str, opacity: float) -> bool:
        """Update WCA glass opacity/tint live without hiding, deiconifying, or flashing."""
        if self._destroyed or self.win is None or not self._active:
            return False
        mode = str(backdrop or "solid").strip().lower()
        if mode == "solid" or mode not in {"mica", "mica_alt", "acrylic"} or is_high_contrast():
            return False
        ok = apply_win11_backdrop(
            self.win,
            backdrop=mode,
            is_light=bool(is_light),
            solid_bg="#000000",
            is_popup=True,
            tint_hex=tint_hex,
            opacity=opacity,
            use_colorkey=False,
        )
        if ok:
            self._last_wca_grad = _acrylic_gradient_color(tint_hex, is_light=bool(is_light), opacity=opacity, mode=mode)
        return bool(ok)

    def _ensure_wheel_pump(self) -> None:
        if self._destroyed or self._on_wheel_win32 is None or self._wheel_poll_job is not None:
            return
        try:
            self._wheel_poll_job = self._root.after(24, self._drain_pending_wheels)
        except Exception:
            self._wheel_poll_job = None

    def _drain_pending_wheels(self) -> None:
        self._wheel_poll_job = None
        if self._destroyed or not self._active:
            self._pending_wheels.clear()
            return
        cb = self._on_wheel_win32
        if cb is not None and self._pending_wheels:
            batch = list(self._pending_wheels)
            self._pending_wheels.clear()
            for delta, xs, ys, t_ms in batch:
                sig = (t_ms // 15, delta)
                if sig == self._last_wheel_sig:
                    continue
                self._last_wheel_sig = sig
                try:
                    cb(delta, xs, ys, t_ms)
                except Exception:
                    pass
        if not self._destroyed and self._active and cb is not None:
            self._ensure_wheel_pump()

    def _stop_wheel_pump(self) -> None:
        jid = self._wheel_poll_job
        self._wheel_poll_job = None
        if jid is not None:
            try:
                self._root.after_cancel(jid)
            except Exception:
                pass
        self._pending_wheels.clear()

    def sync(
        self,
        front_win: tk.Misc,
        x: int,
        y: int,
        w: int,
        h: int,
        *,
        visible: bool,
        topmost: bool = True,
        fade_in: bool = False,
    ) -> None:
        _ = topmost
        if self._destroyed or self.win is None or not self._active or not visible or w <= 0 or h <= 0:
            self.hide()
            return
        if not fade_in:
            try:
                if float(self.win.attributes("-alpha")) < 0.99:
                    self.win.attributes("-alpha", 1.0)
            except Exception:
                pass
        self._ensure_wheel_pump()
        try:
            if not self.win.winfo_exists() or not front_win.winfo_exists():
                return
            geom = (int(x), int(y), int(w), int(h))
            if sys.platform == "win32":
                user32 = ctypes.windll.user32
                plate_hwnd = self.get_hwnd()
                fwid = int(front_win.winfo_id())
                front_hwnd = int(user32.GetAncestor(fwid, _GA_ROOT) or fwid)
                if plate_hwnd and front_hwnd:
                    rc = ctypes.wintypes.RECT()
                    if user32.IsWindowVisible(ctypes.wintypes.HWND(front_hwnd)) and user32.GetWindowRect(ctypes.wintypes.HWND(front_hwnd), ctypes.byref(rc)):
                        rx, ry = int(rc.left), int(rc.top)
                        rw, rh = int(rc.right - rc.left), int(rc.bottom - rc.top)
                        if rw > 0 and rh > 0:
                            geom = (rx, ry, rw, rh)
                    self._last_geom = geom
                    was_hidden = not self.win.winfo_viewable()
                    if was_hidden:
                        try:
                            self.win.attributes("-alpha", 0.0)
                        except Exception:
                            pass
                        self.win.geometry(f"{geom[2]}x{geom[3]}+{geom[0]}+{geom[1]}")
                        self.win.update_idletasks()
                        self.win.deiconify()
                    user32.SetWindowPos(
                        ctypes.wintypes.HWND(plate_hwnd),
                        ctypes.wintypes.HWND(front_hwnd),
                        geom[0],
                        geom[1],
                        geom[2],
                        geom[3],
                        _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
                    )
                    if was_hidden and not fade_in:
                        try:
                            self.win.attributes("-alpha", 1.0)
                        except Exception:
                            pass
                    return
            if self._last_geom != geom:
                self._last_geom = geom
                self.win.geometry(f"{geom[2]}x{geom[3]}+{geom[0]}+{geom[1]}")
            if not self.win.winfo_viewable():
                self.win.deiconify()
        except Exception:
            pass

    def hide(self) -> None:
        self._stop_wheel_pump()
        if self._destroyed or self.win is None:
            return
        try:
            if sys.platform == "win32":
                plate_hwnd = self.get_hwnd()
                if plate_hwnd:
                    ctypes.windll.user32.ShowWindow(ctypes.wintypes.HWND(plate_hwnd), _SW_HIDE)
            if self.win.winfo_exists():
                self.win.withdraw()
        except Exception:
            pass

    def bind_forwarding(
        self,
        on_click: Callable[[int, int], None] | None = None,
        on_wheel: Callable[[tk.Event], None] | None = None,
        on_motion: Callable[[int, int], None] | None = None,
        on_leave: Callable[[], None] | None = None,
        on_wheel_win32: Callable[[int, int, int, int], None] | None = None,
        on_drag_press: Callable[[int, int], None] | None = None,
        on_drag_motion: Callable[[int, int], None] | None = None,
        on_drag_release: Callable[[int, int], None] | None = None,
        on_double_click: Callable[[int, int], None] | None = None,
    ) -> None:
        if self._destroyed or self.win is None:
            return
        if on_wheel_win32 is not None:
            self._on_wheel_win32 = on_wheel_win32
            if self._active:
                self._ensure_wheel_pump()
        try:
            if on_click is not None or on_drag_press is not None:
                def _handle_b1_press(e: tk.Event) -> None:
                    xr = int(getattr(e, "x_root", 0))
                    yr = int(getattr(e, "y_root", 0))
                    if on_click is not None:
                        on_click(xr, yr)
                    if on_drag_press is not None:
                        on_drag_press(xr, yr)

                self.win.bind("<ButtonPress-1>", _handle_b1_press)
            if on_drag_motion is not None:
                self.win.bind("<B1-Motion>", lambda e: on_drag_motion(int(getattr(e, "x_root", 0)), int(getattr(e, "y_root", 0))))
            if on_drag_release is not None:
                self.win.bind("<ButtonRelease-1>", lambda e: on_drag_release(int(getattr(e, "x_root", 0)), int(getattr(e, "y_root", 0))))
            if on_double_click is not None:
                self.win.bind("<Double-Button-1>", lambda e: on_double_click(int(getattr(e, "x_root", 0)), int(getattr(e, "y_root", 0))))
            if on_wheel is not None:
                self.win.bind("<MouseWheel>", on_wheel)
                self.win.bind("<Button-4>", on_wheel)
                self.win.bind("<Button-5>", on_wheel)
            if on_motion is not None:
                self.win.bind("<Motion>", lambda e: on_motion(int(getattr(e, "x_root", 0)), int(getattr(e, "y_root", 0))))
            if on_leave is not None:
                self.win.bind("<Leave>", lambda _e: on_leave())
        except Exception:
            pass

    def destroy(self) -> None:
        self._destroyed = True
        self._active = False
        self._stop_wheel_pump()
        hwnd = self._plate_hwnd or self.get_hwnd()
        self._plate_hwnd = 0
        self.detach()
        if hwnd:
            _BACKDROP_SIG_CACHE.pop(hwnd, None)
            _BACKDROP_MODE_CACHE.pop(hwnd, None)
        w = self.win
        self.win = None
        if w is not None:
            try:
                if w.winfo_exists():
                    w.destroy()
            except Exception:
                pass
