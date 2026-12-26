from __future__ import annotations

import colorsys
import ctypes
import sys
from dataclasses import dataclass

# Unified border-radius system matching Windows 11 DWMWCP_ROUND (8px)
RADIUS_UNIFIED = 8
RADIUS_XS = RADIUS_UNIFIED
RADIUS_SM = RADIUS_UNIFIED
RADIUS_MD = RADIUS_UNIFIED
RADIUS_LG = RADIUS_UNIFIED
RADIUS_XL = RADIUS_UNIFIED
RADIUS_PILL = 999   # Circular toggle switch tracks
RADIUS_WINDOW = RADIUS_UNIFIED
RADIUS_PANEL = RADIUS_UNIFIED
RADIUS_CONTROL = RADIUS_UNIFIED
RADIUS_BAR = 3      # 6px-tall progress bars
GLASS_KEY = "#010203"        # Dark Win11 DWM Mica/Acrylic key-out (distinct from #000000 text and dark cards)
LIGHT_GLASS_KEY = "#F2EEF3"  # Light Win11 DWM Mica/Acrylic key-out (distinct from slate and Warm Sand surfaces)

_HIGH_CONTRAST_OVERRIDE: bool | None = None
_SPI_GETHIGHCONTRAST = 0x0042
_HCF_HIGHCONTRASTON = 0x00000001


def glass_key_for(is_light: bool) -> str:
    """Return the polarity-matched DWM transparent color key."""
    return LIGHT_GLASS_KEY if is_light else GLASS_KEY


def set_high_contrast_override(value: bool | None) -> None:
    """Override High Contrast detection for deterministic tests."""
    global _HIGH_CONTRAST_OVERRIDE
    _HIGH_CONTRAST_OVERRIDE = None if value is None else bool(value)


def is_high_contrast() -> bool:
    """Return True when Windows High Contrast mode is active."""
    if _HIGH_CONTRAST_OVERRIDE is not None:
        return _HIGH_CONTRAST_OVERRIDE
    if sys.platform != "win32":
        return False
    try:
        class _HIGHCONTRASTW(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_uint),
                ("dwFlags", ctypes.c_uint),
                ("lpszDefaultScheme", ctypes.c_wchar_p),
            ]

        hc = _HIGHCONTRASTW()
        hc.cbSize = ctypes.sizeof(hc)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETHIGHCONTRAST,
            hc.cbSize,
            ctypes.byref(hc),
            0,
        )
        return bool(ok and (hc.dwFlags & _HCF_HIGHCONTRASTON))
    except Exception:
        return False

# Single signature brand scale (cobalt blue, 50-900) reserved strictly for clickable actions and focus cues.
BRAND_SCALE: dict[int, str] = {
    50: "#EFF6FF",
    100: "#DBEAFE",
    200: "#BFDBFE",
    300: "#93C5FD",
    400: "#60A5FA",
    500: "#3B82F6",
    600: "#2563EB",
    700: "#1D4ED8",
    800: "#1E40AF",
    900: "#1E3A8A",
}

# Hue-tinted cool slate neutral scales (2%-4% brand blue bias, never sterile pure grey or #000000).
DARK_NEUTRAL_SCALE: dict[int, str] = {
    50: "#F1F4F8",
    100: "#DDE3EC",
    200: "#C5CDD9",
    300: "#A3AEBE",
    400: "#8590A2",
    500: "#626B7A",
    600: "#3A414E",
    700: "#2C3340",
    800: "#20242C",
    850: "#181B21",
    900: "#111317",
    950: "#0D0F13",
}

LIGHT_NEUTRAL_SCALE: dict[int, str] = {
    50: "#FFFFFF",
    100: "#F4F6F9",
    200: "#E8EDF3",
    300: "#DCE2EA",
    400: "#C4CDD8",
    500: "#94A3B8",
    600: "#475569",
    700: "#334155",
    800: "#1E293B",
    900: "#0F172A",
}

# Semantic status scales kept distinct from the clickable brand accent.
STATUS_SCALES: dict[str, dict[str, str]] = {
    "light": {
        "healthy": "#047857",   # Emerald 700
        "live": "#059669",      # Emerald 600
        "warn": "#B45309",      # Amber 700
        "crit": "#B91C1C",      # Red 700
        "used_up": "#525B6B",   # Tinted slate
        "error_bg": "#FEE2E2",
        "error_fg": "#991B1B",
    },
    "dark": {
        "healthy": "#34D399",   # Desaturated emerald 400
        "live": "#4ADE80",      # Desaturated green 400
        "warn": "#FBBF24",      # Amber 400
        "crit": "#F87171",      # Desaturated red 400
        "used_up": "#94A3B8",   # Cool slate 400
        "error_bg": "#2E191C",
        "error_fg": "#FCA5A5",
    },
}


def parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
    h = (hex_color or "#111317").strip().lstrip("#")
    if len(h) != 6:
        return (17, 19, 23)
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return (17, 19, 23)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(round(r)))):02X}{max(0, min(255, int(round(g)))):02X}{max(0, min(255, int(round(b)))):02X}"


def blend_hex(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, float(t)))
    r1, g1, b1 = parse_hex_rgb(c1)
    r2, g2, b2 = parse_hex_rgb(c2)
    return rgb_to_hex(
        r1 + (r2 - r1) * t,
        g1 + (g2 - g1) * t,
        b1 + (b2 - b1) * t,
    )


def tint_hex(hex_color: str, delta: int) -> str:
    r, g, b = parse_hex_rgb(hex_color)
    return rgb_to_hex(r + delta, g + delta, b + delta)


def perceived_luminance(hex_color: str) -> float:
    r, g, b = parse_hex_rgb(hex_color)
    return 0.299 * r + 0.587 * g + 0.114 * b


def relative_luminance(hex_color: str) -> float:
    r, g, b = [c / 255.0 for c in parse_hex_rgb(hex_color)]

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(fg: str, bg: str) -> float:
    l1 = relative_luminance(fg)
    l2 = relative_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def is_light_surface(hex_color: str) -> bool:
    return contrast_ratio("#000000", hex_color) > contrast_ratio("#FFFFFF", hex_color)


def ensure_contrast(fg: str, bg: str, min_ratio: float = 4.5) -> str:
    """Adjust fg toward black or white until contrast_ratio(fg, bg) >= min_ratio."""
    return ensure_contrast_multi(fg, (bg,), min_ratio=min_ratio)


def ensure_contrast_multi(
    fg: str,
    bgs: tuple[str, ...] | list[str],
    min_ratio: float = 4.5,
) -> str:
    """Adjust fg until contrast_ratio(fg, bg) >= min_ratio against every surface in bgs."""
    if all(contrast_ratio(fg, bg) >= min_ratio for bg in bgs):
        return fg

    dark_min = min(contrast_ratio("#000000", bg) for bg in bgs)
    light_min = min(contrast_ratio("#FFFFFF", bg) for bg in bgs)
    pole = "#05070B" if dark_min >= light_min else "#FFFFFF"
    hard_pole = "#000000" if pole == "#05070B" else "#FFFFFF"

    for step in range(1, 51):
        cand = blend_hex(fg, pole, step / 50.0)
        if all(contrast_ratio(cand, bg) >= min_ratio for bg in bgs):
            return cand

    for step in range(1, 21):
        cand = blend_hex(pole, hard_pole, step / 20.0)
        if all(contrast_ratio(cand, bg) >= min_ratio for bg in bgs):
            return cand

    return hard_pole


def _avoid_glass_keys(hex_color: str, is_light: bool) -> str:
    """Nudge any surface token that collides with a DWM color key by one subtle shade."""
    u = (hex_color or "").strip().upper()
    if u in (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper()):
        return tint_hex(hex_color, -2 if is_light else 2)
    return hex_color


def _best_fg_on(bg: str, dark_fg: str, light_fg: str) -> str:
    return light_fg if contrast_ratio(light_fg, bg) >= contrast_ratio(dark_fg, bg) else dark_fg


def _derive_theme_accent(bar_color: str, is_light: bool) -> tuple[str, bool]:
    """Derive a harmonious interactive accent from the active theme tint.

    Returns (accent_hex, is_themed). Low-chroma neutrals keep cobalt blue.
    """
    hex_u = (bar_color or "#1C1C1E").strip().upper()
    if hex_u == "#D6B77E":
        return ("#8F641E" if is_light else "#E5BE75", True)
    if hex_u == "#0A2E24":
        return ("#047857" if is_light else "#34D399", True)
    if hex_u == "#0F172A":
        return ("#1D4ED8" if is_light else "#60A5FA", True)
    r, g, b = parse_hex_rgb(hex_u)
    if (max(r, g, b) - min(r, g, b)) < 18:
        return ("#2563EB" if is_light else "#60A5FA", False)
    h, _l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    sat = max(0.55, min(0.82, s))
    lit = 0.36 if is_light else 0.62
    nr, ng, nb = colorsys.hls_to_rgb(h, lit, sat)
    return (rgb_to_hex(nr * 255.0, ng * 255.0, nb * 255.0), True)


def _darken_for_white_fg(bg_hex: str, min_ratio: float) -> str:
    """Deepen bg_hex toward black until #FFFFFF achieves >= min_ratio contrast."""
    if contrast_ratio("#FFFFFF", bg_hex) >= min_ratio:
        return bg_hex
    for step in range(1, 31):
        cand = blend_hex(bg_hex, "#000000", step / 30.0)
        if contrast_ratio("#FFFFFF", cand) >= min_ratio:
            return cand
    return "#0F172A"


def greyscale_luminance_spread(palette: "ThemePalette") -> dict[str, float]:
    """Return perceptual luminance (0-255) for core surfaces and text roles to check B&W hierarchy."""
    return {
        "bg_root": round(perceived_luminance(palette.bg_root), 2),
        "bg_elevated": round(perceived_luminance(palette.bg_elevated), 2),
        "bg_pill": round(perceived_luminance(palette.bg_pill), 2),
        "text_muted": round(perceived_luminance(palette.text_muted), 2),
        "text_secondary": round(perceived_luminance(palette.text_secondary), 2),
        "text_primary": round(perceived_luminance(palette.text_primary), 2),
        "accent": round(perceived_luminance(palette.accent), 2),
    }


@dataclass(frozen=True)
class ThemePalette:
    bar_theme: str
    bar_color: str
    bar_opacity: float
    is_light: bool

    # Popover colors (60% bg_root, 30% bg_elevated/bg_pill structure, 10% accent)
    bg_root: str
    bg_elevated: str
    bg_pill: str
    bg_pill_active: str
    bg_hover: str
    bg_pressed: str
    bg_input: str
    border_outer: str
    border_divider: str
    focus_ring: str

    text_primary: str
    text_secondary: str
    text_muted: str
    accent: str
    accent_fg: str

    status_healthy: str
    status_warn: str
    status_crit: str
    status_live: str
    status_used_up: str
    error_bg: str
    error_fg: str

    # Taskbar bar colors
    bar_bg: str
    bar_hover_bg: str
    bar_outline: str
    bar_divider: str
    bar_track: str
    bar_text_primary: str
    bar_text_sub: str
    bar_status_healthy: str
    bar_status_warn: str
    bar_status_crit: str
    bar_status_live: str

    # Semantic 5th-state, interactive scale, shadow, and popover-readability tokens (backward-compatible defaults)
    bg_disabled: str = DARK_NEUTRAL_SCALE[850]
    fg_disabled: str = DARK_NEUTRAL_SCALE[500]
    accent_hover: str = BRAND_SCALE[300]
    accent_pressed: str = BRAND_SCALE[500]
    popover_alpha: float = 0.98
    shadow_tinted: str = "#0A0E17"
    surface_base: str = DARK_NEUTRAL_SCALE[900]
    surface_elevated: str = DARK_NEUTRAL_SCALE[850]
    surface_recessed: str = DARK_NEUTRAL_SCALE[800]
    action_primary: str = BRAND_SCALE[400]
    status_error: str = STATUS_SCALES["dark"]["crit"]
    status_success: str = STATUS_SCALES["dark"]["live"]
    status_warning: str = STATUS_SCALES["dark"]["warn"]
    border_control: str = "#6B7688"
    glass_backdrop: str = "mica"
    is_real_glass: bool = False
    action_glass_bg: str = "#26467C"
    action_glass_hover: str = "#2E5696"
    action_glass_active: str = "#3665B0"
    action_glass_fg: str = "#FFFFFF"
    action_glass_border: str = "#6B98D4"
    action_glass_control_border: str = "#80AEEC"
    action_glass_highlight: str = "#7CA6E0"
    action_glass_thumb_bg: str = "#FFFFFF"
    action_glass_soft_bg: str = "#1E3050"
    action_glass_soft_hover: str = "#253D66"
    action_glass_soft_border: str = "#4F74A8"
    glass_edge_highlight: str = "#4A4A56"
    status_success_bg: str = "#14322A"
    status_success_border: str = "#2C6E5B"
    status_warning_bg: str = "#332813"
    status_warning_border: str = "#7A5E22"
    status_error_bg: str = "#35191C"
    status_error_border: str = "#7E3A40"


def resolve_palette(
    bar_theme: str = "glass",
    bar_color: str = "#1C1C1E",
    bar_opacity: float = 0.90,
    glass_backdrop: str = "mica",
) -> ThemePalette:
    """Resolve harmonized, WCAG AA compliant 60-30-10 tokens for taskbar pill and popover."""
    theme = bar_theme if bar_theme in {"transparent", "glass", "color"} else "glass"
    gb = str(glass_backdrop or "mica").strip().lower()
    if gb not in {"mica", "mica_alt", "acrylic", "solid"}:
        gb = "mica"
    color = bar_color if (bar_color or "").startswith("#") and len(bar_color) == 7 else "#1C1C1E"
    opacity = max(0.20, min(1.0, float(bar_opacity)))

    # Popover stays crisp and opaque regardless of taskbar pill opacity (minimum 0.98).
    popover_alpha = max(0.98, min(1.0, 0.98 if theme != "color" else 1.0))

    light_mode = (theme in {"color", "glass"}) and is_light_surface(color)
    hc_mode = is_high_contrast()
    if hc_mode:
        gb = "solid"
    is_real_glass = (theme == "glass" and gb != "solid" and not hc_mode)

    accent_seed, is_themed = _derive_theme_accent(color, light_mode)

    if light_mode:
        is_neutral_light = color.upper() in {"#F1F5F9", "#F4F6F9", "#F3F4F6"}
        if is_real_glass:
            tr, _tg, tb = parse_hex_rgb(color)
            if tr > tb + 12:
                bg_root = blend_hex(color, "#F6F3EE", 0.78)
            else:
                bg_root = "#F3F4F6"
            bg_elevated = "#FFFFFF"
            if is_neutral_light:
                bg_pill = "#DFE3EA"
                bg_pill_active = "#FFFFFF"
                bg_hover = "#D7DCE6"
                bg_pressed = "#CBD2DF"
                border_outer = "#767E8C"
                border_divider = "#949CA8"
            else:
                bg_pill = blend_hex(color, "#E5DED2", 0.74)
                bg_pill_active = "#FFFFFF"
                bg_hover = blend_hex(color, "#DDD4C6", 0.76)
                bg_pressed = blend_hex(color, "#D1C7B8", 0.72)
                border_outer = blend_hex(color, "#6E6B64", 0.72)
                border_divider = blend_hex(color, "#8E8A82", 0.72)
            bg_input = "#FFFFFF"
            bg_disabled = "#ECEEF2"
            fg_disabled = "#5E6472"
            glass_edge_highlight = "#FFFFFF"
            if is_themed:
                action_glass_bg = blend_hex("#FFFFFF", accent_seed, 0.24)
                action_glass_hover = blend_hex("#FFFFFF", accent_seed, 0.32)
                action_glass_active = blend_hex("#FFFFFF", accent_seed, 0.40)
                action_glass_fg = blend_hex("#000000", accent_seed, 0.35)
                action_glass_border = accent_seed
                action_glass_control_border = accent_seed
                action_glass_highlight = "#FFFFFF"
                action_glass_thumb_bg = blend_hex("#000000", accent_seed, 0.45)
                action_glass_soft_bg = blend_hex("#FFFFFF", accent_seed, 0.16)
                action_glass_soft_hover = blend_hex("#FFFFFF", accent_seed, 0.24)
                action_glass_soft_border = blend_hex("#FFFFFF", accent_seed, 0.55)
            else:
                action_glass_bg = "#CBDDFB"
                action_glass_hover = "#BCD4FA"
                action_glass_active = "#ABC8F8"
                action_glass_fg = "#122B73"
                action_glass_border = "#3E6AD8"
                action_glass_control_border = "#2E5DD4"
                action_glass_highlight = "#FFFFFF"
                action_glass_thumb_bg = "#183EAE"
                action_glass_soft_bg = "#DCE8FC"
                action_glass_soft_hover = "#CFE0FB"
                action_glass_soft_border = "#6E94E2"
            status_success_bg = "#DCF5EB"
            status_success_border = "#6EBFA1"
            status_warning_bg = "#FEF0D1"
            status_warning_border = "#D5A14B"
            status_error_bg = "#FCE3E3"
            status_error_border = "#D98A8A"
        else:
            bg_root = "#F3F4F6" if is_neutral_light else blend_hex(color, "#F3F4F6", 0.78)
            bg_elevated = "#FFFFFF"
            if is_neutral_light:
                bg_pill = "#E8EAEF"
                bg_hover = "#EEF0F4"
                bg_pressed = "#DFE3EC"
                border_outer = "#CDD2DC"
                border_divider = "#E1E4EB"
            else:
                bg_pill = blend_hex(color, "#E8EAEF", 0.74)
                bg_hover = blend_hex(color, "#EEF0F4", 0.78)
                bg_pressed = blend_hex(color, "#DFE3EC", 0.70)
                border_outer = blend_hex(color, "#CDD2DC", 0.74)
                border_divider = blend_hex(color, "#E1E4EB", 0.76)
            bg_pill_active = "#FFFFFF"
            bg_input = "#FFFFFF"
            bg_disabled = "#ECEEF2"
            fg_disabled = "#787E8C"
            glass_edge_highlight = ""
            if is_themed:
                action_glass_bg = _darken_for_white_fg(accent_seed, 7.0)
                action_glass_hover = blend_hex(action_glass_bg, "#000000", 0.12)
                action_glass_active = blend_hex(action_glass_bg, "#000000", 0.22)
                action_glass_fg = "#FFFFFF"
                action_glass_border = action_glass_bg
                action_glass_control_border = action_glass_bg
                action_glass_highlight = ""
                action_glass_thumb_bg = "#FFFFFF"
                action_glass_soft_bg = blend_hex("#FFFFFF", accent_seed, 0.18)
                action_glass_soft_hover = blend_hex("#FFFFFF", accent_seed, 0.26)
                action_glass_soft_border = blend_hex("#FFFFFF", accent_seed, 0.50)
            else:
                action_glass_bg = "#2563EB"
                action_glass_hover = "#1D4ED8"
                action_glass_active = "#1E40AF"
                action_glass_fg = "#FFFFFF"
                action_glass_border = "#2563EB"
                action_glass_control_border = "#2563EB"
                action_glass_highlight = ""
                action_glass_thumb_bg = "#FFFFFF"
                action_glass_soft_bg = "#DBEAFE"
                action_glass_soft_hover = "#BFDBFE"
                action_glass_soft_border = "#93C5FD"
            status_success_bg = "#DCF5EB"
            status_success_border = "#86CEB2"
            status_warning_bg = "#FEF0D1"
            status_warning_border = "#DFB164"
            status_error_bg = "#FEE2E2"
            status_error_border = "#E29B9B"

        bg_root = _avoid_glass_keys(bg_root, True)
        bg_elevated = _avoid_glass_keys(bg_elevated, True)
        bg_pill = _avoid_glass_keys(bg_pill, True)
        bg_pill_active = _avoid_glass_keys(bg_pill_active, True)
        bg_hover = _avoid_glass_keys(bg_hover, True)
        bg_pressed = _avoid_glass_keys(bg_pressed, True)
        bg_input = _avoid_glass_keys(bg_input, True)
        shadow_tinted = "#0F1C3F"

        surfaces = (bg_root, bg_elevated, bg_pill)
        control_surfaces = (bg_root, bg_elevated, bg_pill, bg_input)
        ctrl_seed = LIGHT_NEUTRAL_SCALE[700] if hc_mode else ("#6A707C" if not is_real_glass else "#565C68")
        border_control = ensure_contrast_multi(ctrl_seed, control_surfaces, 4.5 if hc_mode else 3.0)
        if hc_mode:
            border_outer = border_control
        if is_real_glass:
            text_primary = ensure_contrast_multi("#090A0D", surfaces, 10.0)
            text_secondary = ensure_contrast_multi("#181B22", surfaces, 8.0)
            text_muted = ensure_contrast_multi("#262B36", surfaces, 7.0)
            action_glass_fg = ensure_contrast(action_glass_fg, action_glass_bg, 7.0)
            action_glass_border = ensure_contrast_multi(action_glass_border, surfaces, 3.0)
            action_glass_control_border = ensure_contrast_multi(action_glass_control_border, surfaces, 4.5)
            action_glass_thumb_bg = ensure_contrast(action_glass_thumb_bg, action_glass_bg, 5.5)
            if is_themed:
                action_glass_soft_border = ensure_contrast_multi(action_glass_soft_border, surfaces, 2.2)
            accent = ensure_contrast_multi(accent_seed, surfaces, 4.5)
            accent_hover = ensure_contrast_multi(blend_hex(accent, "#000000", 0.14), surfaces, 4.5)
            accent_pressed = ensure_contrast_multi(blend_hex(accent, "#000000", 0.26), surfaces, 4.5)
            accent_fg = ensure_contrast("#FFFFFF", accent, 4.5)
            focus_ring = ensure_contrast_multi(accent_seed, surfaces, 4.5) if is_themed else BRAND_SCALE[700]
        else:
            text_primary = ensure_contrast_multi("#111216", surfaces, 4.5)
            text_secondary = ensure_contrast_multi("#3C404A", surfaces, 4.5)
            text_muted = ensure_contrast_multi("#4C515C", surfaces, 4.5)
            accent = ensure_contrast_multi(accent_seed if is_themed else "#2563EB", surfaces, 4.5)
            accent_hover = ensure_contrast_multi(blend_hex(accent, "#000000", 0.14), surfaces, 4.5)
            accent_pressed = ensure_contrast_multi(blend_hex(accent, "#000000", 0.26), surfaces, 4.5)
            accent_fg = ensure_contrast("#FFFFFF", accent, 4.5)
            if is_themed:
                action_glass_bg = _darken_for_white_fg(ensure_contrast_multi(accent_seed, surfaces, 4.5), 7.0)
                action_glass_hover = blend_hex(action_glass_bg, "#000000", 0.12)
                action_glass_active = blend_hex(action_glass_bg, "#000000", 0.22)
                action_glass_fg = ensure_contrast("#FFFFFF", action_glass_bg, 7.0)
                action_glass_border = ensure_contrast_multi(action_glass_bg, surfaces, 3.0)
                action_glass_control_border = action_glass_bg
                focus_ring = ensure_contrast_multi(accent_seed, surfaces, 4.5)
            else:
                action_glass_bg = "#1E40AF"
                action_glass_hover = "#1D4ED8"
                action_glass_active = "#1E3A8A"
                action_glass_fg = ensure_contrast("#FFFFFF", action_glass_bg, 7.0)
                action_glass_border = ensure_contrast_multi(action_glass_bg, surfaces, 3.0)
                action_glass_control_border = action_glass_bg
                focus_ring = BRAND_SCALE[700]

        status_healthy = ensure_contrast_multi("#065F46", surfaces, 4.5)
        status_warn = ensure_contrast_multi("#92400E", surfaces, 4.5)
        status_crit = ensure_contrast_multi("#991B1B", surfaces, 4.5)
        status_live = ensure_contrast_multi("#065F46", surfaces, 4.5)
        status_used_up = ensure_contrast_multi("#4C515C", surfaces, 4.5)
        error_bg = status_error_bg
        error_fg = ensure_contrast("#991B1B", error_bg, 4.5)
    else:
        # Pure achromatic CrossMac neutrals on real Dark Glass and Dark Solid
        if is_real_glass:
            bg_root = "#141418"
            bg_elevated = "#1F1F24" if gb == "mica" else "#222228"
            bg_pill = "#26262C"
            bg_pill_active = "#32323A"
            bg_hover = "#2E2E36"
            bg_pressed = "#3A3A44"
            bg_input = "#18181D"
            bg_disabled = "#1C1C22"
            border_outer = "#383842"
            border_divider = "#2A2A32"
            glass_edge_highlight = "#4A4A56"
            if is_themed:
                action_glass_bg = blend_hex("#141418", accent_seed, 0.42)
                action_glass_hover = blend_hex("#141418", accent_seed, 0.52)
                action_glass_active = blend_hex("#141418", accent_seed, 0.62)
                action_glass_fg = "#FFFFFF"
                action_glass_border = accent_seed
                action_glass_control_border = blend_hex(accent_seed, "#FFFFFF", 0.25)
                action_glass_highlight = blend_hex(accent_seed, "#FFFFFF", 0.35)
                action_glass_thumb_bg = "#FFFFFF"
                action_glass_soft_bg = blend_hex("#141418", accent_seed, 0.26)
                action_glass_soft_hover = blend_hex("#141418", accent_seed, 0.36)
                action_glass_soft_border = blend_hex("#141418", accent_seed, 0.58)
            else:
                if gb == "mica_alt":
                    action_glass_bg = "#284A82"
                elif gb == "acrylic":
                    action_glass_bg = "#244276"
                else:
                    action_glass_bg = "#26467C"
                action_glass_hover = "#2E5696"
                action_glass_active = "#3665B0"
                action_glass_fg = "#FFFFFF"
                action_glass_border = "#6B98D4"
                action_glass_control_border = "#80AEEC"
                action_glass_highlight = "#7CA6E0"
                action_glass_thumb_bg = "#FFFFFF"
                action_glass_soft_bg = "#1E3050"
                action_glass_soft_hover = "#253D66"
                action_glass_soft_border = "#4F74A8"
            status_success_bg = "#14322A"
            status_success_border = "#2C6E5B"
            status_warning_bg = "#332813"
            status_warning_border = "#7A5E22"
            status_error_bg = "#35191C"
            status_error_border = "#7E3A40"
        elif theme == "color" and color.upper() not in {"#1C1C1E", "#111317", "#121215"}:
            bg_root = blend_hex("#121215", color, 0.22)
            bg_elevated = blend_hex(bg_root, "#DDDDE6", 0.045)
            bg_pill = blend_hex(bg_root, "#DDDDE6", 0.095)
            bg_pill_active = blend_hex(bg_root, "#E4E4EC", 0.175)
            bg_hover = blend_hex(bg_root, "#DDDDE6", 0.13)
            bg_pressed = blend_hex(bg_root, "#DDDDE6", 0.19)
            bg_input = blend_hex(bg_root, "#0E0E11", 0.45)
            bg_disabled = blend_hex(bg_root, "#18181C", 0.50)
            border_outer = blend_hex(bg_root, "#9E9EAC", 0.24)
            border_divider = blend_hex(bg_root, "#9E9EAC", 0.14)
            glass_edge_highlight = ""
            action_glass_bg = "#2563EB"
            action_glass_hover = "#1D4ED8"
            action_glass_active = "#1E40AF"
            action_glass_fg = "#FFFFFF"
            action_glass_border = "#2563EB"
            action_glass_control_border = "#60A5FA"
            action_glass_highlight = ""
            action_glass_thumb_bg = "#FFFFFF"
            action_glass_soft_bg = "#1C2942"
            action_glass_soft_hover = "#223354"
            action_glass_soft_border = "#3B5F96"
            status_success_bg = "#14322A"
            status_success_border = "#2C6E5B"
            status_warning_bg = "#332813"
            status_warning_border = "#7A5E22"
            status_error_bg = "#35191C"
            status_error_border = "#7E3A40"
        else:
            bg_root = "#121215"
            bg_elevated = "#18181C"
            bg_pill = "#1C1C21"
            bg_pill_active = "#2A2A32"
            bg_hover = "#25252C"
            bg_pressed = "#31313A"
            bg_input = "#0E0E11"
            bg_disabled = "#18181C"
            border_outer = "#2C2C36"
            border_divider = "#22222A"
            glass_edge_highlight = ""
            action_glass_bg = "#2563EB"
            action_glass_hover = "#1D4ED8"
            action_glass_active = "#1E40AF"
            action_glass_fg = "#FFFFFF"
            action_glass_border = "#2563EB"
            action_glass_control_border = "#60A5FA"
            action_glass_highlight = ""
            action_glass_thumb_bg = "#FFFFFF"
            action_glass_soft_bg = "#1B2840"
            action_glass_soft_hover = "#223250"
            action_glass_soft_border = "#3A5B8F"
            status_success_bg = "#14322A"
            status_success_border = "#2C6E5B"
            status_warning_bg = "#332813"
            status_warning_border = "#7A5E22"
            status_error_bg = "#35191C"
            status_error_border = "#7E3A40"

        bg_root = _avoid_glass_keys(bg_root, False)
        bg_elevated = _avoid_glass_keys(bg_elevated, False)
        bg_pill = _avoid_glass_keys(bg_pill, False)
        bg_pill_active = _avoid_glass_keys(bg_pill_active, False)
        bg_hover = _avoid_glass_keys(bg_hover, False)
        bg_pressed = _avoid_glass_keys(bg_pressed, False)
        bg_input = _avoid_glass_keys(bg_input, False)
        fg_disabled = "#6E6E7C"
        focus_ring = BRAND_SCALE[400]
        shadow_tinted = "#0A0A0E"

        surfaces = (bg_root, bg_elevated, bg_pill)
        control_surfaces = (bg_root, bg_elevated, bg_pill, bg_input)
        ctrl_seed = "#C5C5D2" if hc_mode else ("#7A7A8A" if not is_real_glass else "#787888")
        border_control = ensure_contrast_multi(ctrl_seed, control_surfaces, 4.5 if hc_mode else 3.0)
        if hc_mode:
            border_outer = border_control
        text_primary = ensure_contrast_multi("#F4F4F6", surfaces, 4.5)
        text_secondary = ensure_contrast_multi("#D2D2DC" if is_real_glass else "#BCBCC8", surfaces, 4.5)
        text_muted = ensure_contrast_multi("#C2C2CE" if is_real_glass else "#9E9EAC", surfaces, 4.5)

        if is_real_glass:
            action_glass_fg = ensure_contrast(action_glass_fg, action_glass_bg, 5.0)
            action_glass_border = ensure_contrast_multi(action_glass_border, surfaces, 3.0)
            if is_themed:
                action_glass_control_border = ensure_contrast_multi(action_glass_control_border, surfaces, 3.5)
                accent = ensure_contrast_multi(accent_seed, surfaces, 4.5)
                accent_hover = ensure_contrast_multi(blend_hex(accent, "#FFFFFF", 0.20), surfaces, 4.5)
                accent_pressed = ensure_contrast_multi(blend_hex(accent, "#000000", 0.16), surfaces, 4.5)
                accent_fg = _best_fg_on(accent, "#0D1B2A", "#FFFFFF")
                if contrast_ratio(accent_fg, accent) < 4.5:
                    accent_fg = ensure_contrast(accent_fg, accent, 4.5)
                focus_ring = accent
            else:
                accent = ensure_contrast_multi("#60A5FA", surfaces, 4.5)
                accent_hover = ensure_contrast_multi("#93C5FD", surfaces, 4.5)
                accent_pressed = ensure_contrast_multi("#3B82F6", surfaces, 4.5)
                accent_fg = ensure_contrast("#0D1B2A", accent, 4.5)
        else:
            if is_themed:
                accent = ensure_contrast_multi(accent_seed, surfaces, 4.5)
                accent_hover = ensure_contrast_multi(blend_hex(accent, "#FFFFFF", 0.18), surfaces, 4.5)
                accent_pressed = ensure_contrast_multi(blend_hex(accent, "#000000", 0.18), surfaces, 4.5)
                accent_fg = _best_fg_on(accent, "#0D1B2A", "#FFFFFF")
                if contrast_ratio(accent_fg, accent) < 4.5:
                    accent_fg = ensure_contrast(accent_fg, accent, 4.5)
                action_glass_bg = _darken_for_white_fg(accent_seed, 5.0)
                action_glass_hover = blend_hex(action_glass_bg, "#000000", 0.12)
                action_glass_active = blend_hex(action_glass_bg, "#000000", 0.22)
                action_glass_fg = ensure_contrast("#FFFFFF", action_glass_bg, 5.0)
                action_glass_border = ensure_contrast_multi(accent_seed, surfaces, 3.0)
                action_glass_control_border = ensure_contrast_multi(blend_hex(accent_seed, "#FFFFFF", 0.22), surfaces, 3.0)
                action_glass_soft_bg = blend_hex(bg_root, accent_seed, 0.24)
                action_glass_soft_hover = blend_hex(bg_root, accent_seed, 0.34)
                action_glass_soft_border = blend_hex(bg_root, accent_seed, 0.54)
                focus_ring = accent
            else:
                accent = ensure_contrast_multi("#2563EB", surfaces, 4.5)
                accent_hover = ensure_contrast_multi("#1D4ED8", surfaces, 4.5)
                accent_pressed = ensure_contrast_multi("#1E40AF", surfaces, 4.5)
                accent_fg = ensure_contrast("#FFFFFF", accent, 4.5)
                action_glass_bg = "#1D4ED8"
                action_glass_hover = "#1E40AF"
                action_glass_active = "#1E3A8A"
                action_glass_fg = ensure_contrast("#FFFFFF", action_glass_bg, 5.0)
                action_glass_border = ensure_contrast_multi("#60A5FA", surfaces, 3.0)

        status_healthy = ensure_contrast_multi("#6EE7B7", surfaces, 4.5)
        status_warn = ensure_contrast_multi("#FCD34D", surfaces, 4.5)
        status_crit = ensure_contrast_multi("#FCA5A5", surfaces, 4.5)
        status_live = ensure_contrast_multi("#6EE7B7", surfaces, 4.5)
        status_used_up = ensure_contrast_multi("#A1A1B0", surfaces, 4.5)
        error_bg = status_error_bg
        error_fg = ensure_contrast("#FCA5A5", error_bg, 4.5)

    # Taskbar bar tokens (pill keeps its own bar_opacity; text strictly >= 4.5:1)
    if theme == "transparent":
        bar_is_light = is_light_surface(color)
        if bar_is_light:
            bar_bg = LIGHT_NEUTRAL_SCALE[100]
            bar_hover_bg = LIGHT_NEUTRAL_SCALE[200]
            bar_outline = LIGHT_NEUTRAL_SCALE[400]
            bar_divider = LIGHT_NEUTRAL_SCALE[500]
            bar_track = LIGHT_NEUTRAL_SCALE[300]
            bar_surfaces = (bar_bg, bar_hover_bg)
            bar_text_primary = ensure_contrast_multi(LIGHT_NEUTRAL_SCALE[900], bar_surfaces, 7.0)
            bar_text_sub = ensure_contrast_multi(LIGHT_NEUTRAL_SCALE[700], bar_surfaces, 5.5)
            bar_status_healthy = ensure_contrast_multi(STATUS_SCALES["light"]["healthy"], bar_surfaces, 4.5)
            bar_status_warn = ensure_contrast_multi("#9A3412", bar_surfaces, 4.5)
            bar_status_crit = ensure_contrast_multi(STATUS_SCALES["light"]["crit"], bar_surfaces, 4.5)
            bar_status_live = ensure_contrast_multi(STATUS_SCALES["light"]["live"], bar_surfaces, 4.5)
        else:
            bar_bg = DARK_NEUTRAL_SCALE[850]
            bar_hover_bg = DARK_NEUTRAL_SCALE[800]
            bar_outline = "#363D4A"
            bar_divider = "#5E6778"
            bar_track = "#262B35"
            bar_surfaces = (bar_bg, bar_hover_bg)
            bar_text_primary = ensure_contrast_multi(DARK_NEUTRAL_SCALE[50], bar_surfaces, 7.0)
            bar_text_sub = ensure_contrast_multi(DARK_NEUTRAL_SCALE[200], bar_surfaces, 5.5)
            bar_status_healthy = ensure_contrast_multi(STATUS_SCALES["dark"]["healthy"], bar_surfaces, 4.5)
            bar_status_warn = ensure_contrast_multi(STATUS_SCALES["dark"]["warn"], bar_surfaces, 4.5)
            bar_status_crit = ensure_contrast_multi(STATUS_SCALES["dark"]["crit"], bar_surfaces, 4.5)
            bar_status_live = ensure_contrast_multi(STATUS_SCALES["dark"]["live"], bar_surfaces, 4.5)
    else:
        bar_bg = color
        bar_is_light = is_light_surface(bar_bg)
        bar_hover_bg = tint_hex(bar_bg, -12 if bar_is_light else 14)
        bar_outline = tint_hex(bar_bg, -38 if bar_is_light else 36)
        bar_divider = tint_hex(bar_bg, -28 if bar_is_light else 24)
        bar_track = tint_hex(bar_bg, -24 if bar_is_light else 20)
        bar_surfaces = (bar_bg, bar_hover_bg)

        if bar_is_light:
            bar_text_primary = ensure_contrast_multi(LIGHT_NEUTRAL_SCALE[900], bar_surfaces, 7.0)
            if min(contrast_ratio(bar_text_primary, s) for s in bar_surfaces) < 5.5:
                bar_text_primary = ensure_contrast_multi("#000000", bar_surfaces, 5.5)
            bar_text_sub = ensure_contrast_multi(LIGHT_NEUTRAL_SCALE[700], bar_surfaces, 5.5)
            bar_status_healthy = ensure_contrast_multi(STATUS_SCALES["light"]["healthy"], bar_surfaces, 4.5)
            bar_status_warn = ensure_contrast_multi("#9A3412", bar_surfaces, 4.5)
            bar_status_crit = ensure_contrast_multi(STATUS_SCALES["light"]["crit"], bar_surfaces, 4.5)
            bar_status_live = ensure_contrast_multi(STATUS_SCALES["light"]["live"], bar_surfaces, 4.5)
        else:
            bar_text_primary = ensure_contrast_multi(DARK_NEUTRAL_SCALE[50], bar_surfaces, 7.0)
            if min(contrast_ratio(bar_text_primary, s) for s in bar_surfaces) < 5.5:
                bar_text_primary = ensure_contrast_multi("#FFFFFF", bar_surfaces, 5.5)
            bar_text_sub = ensure_contrast_multi(DARK_NEUTRAL_SCALE[300], bar_surfaces, 5.5)
            bar_status_healthy = ensure_contrast_multi(STATUS_SCALES["dark"]["healthy"], bar_surfaces, 4.5)
            bar_status_warn = ensure_contrast_multi(STATUS_SCALES["dark"]["warn"], bar_surfaces, 4.5)
            bar_status_crit = ensure_contrast_multi(STATUS_SCALES["dark"]["crit"], bar_surfaces, 4.5)
            bar_status_live = ensure_contrast_multi(STATUS_SCALES["dark"]["live"], bar_surfaces, 4.5)

    return ThemePalette(
        bar_theme=theme,
        bar_color=color,
        bar_opacity=opacity,
        is_light=light_mode,
        bg_root=bg_root,
        bg_elevated=bg_elevated,
        bg_pill=bg_pill,
        bg_pill_active=bg_pill_active,
        bg_hover=bg_hover,
        bg_pressed=bg_pressed,
        bg_input=bg_input,
        border_outer=border_outer,
        border_divider=border_divider,
        focus_ring=focus_ring,
        text_primary=text_primary,
        text_secondary=text_secondary,
        text_muted=text_muted,
        accent=accent,
        accent_fg=accent_fg,
        status_healthy=status_healthy,
        status_warn=status_warn,
        status_crit=status_crit,
        status_live=status_live,
        status_used_up=status_used_up,
        error_bg=error_bg,
        error_fg=error_fg,
        bar_bg=bar_bg,
        bar_hover_bg=bar_hover_bg,
        bar_outline=bar_outline,
        bar_divider=bar_divider,
        bar_track=bar_track,
        bar_text_primary=bar_text_primary,
        bar_text_sub=bar_text_sub,
        bar_status_healthy=bar_status_healthy,
        bar_status_warn=bar_status_warn,
        bar_status_crit=bar_status_crit,
        bar_status_live=bar_status_live,
        bg_disabled=bg_disabled,
        fg_disabled=fg_disabled,
        accent_hover=accent_hover,
        accent_pressed=accent_pressed,
        popover_alpha=popover_alpha,
        shadow_tinted=shadow_tinted,
        surface_base=bg_root,
        surface_elevated=bg_elevated,
        surface_recessed=bg_pill,
        action_primary=accent,
        status_error=status_crit,
        status_success=status_live,
        status_warning=status_warn,
        border_control=border_control,
        glass_backdrop=gb,
        is_real_glass=is_real_glass,
        action_glass_bg=action_glass_bg,
        action_glass_hover=action_glass_hover,
        action_glass_active=action_glass_active,
        action_glass_fg=action_glass_fg,
        action_glass_border=action_glass_border,
        action_glass_control_border=action_glass_control_border,
        action_glass_highlight=action_glass_highlight,
        action_glass_thumb_bg=action_glass_thumb_bg,
        action_glass_soft_bg=action_glass_soft_bg,
        action_glass_soft_hover=action_glass_soft_hover,
        action_glass_soft_border=action_glass_soft_border,
        glass_edge_highlight=glass_edge_highlight,
        status_success_bg=status_success_bg,
        status_success_border=status_success_border,
        status_warning_bg=status_warning_bg,
        status_warning_border=status_warning_border,
        status_error_bg=status_error_bg,
        status_error_border=status_error_border,
    )
