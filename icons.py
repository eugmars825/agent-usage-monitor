from __future__ import annotations

import functools
import math
import os
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from pricing import format_tokens
from providers import PROVIDER_MAP
from theme import (
    GLASS_KEY,
    LIGHT_GLASS_KEY,
    RADIUS_BAR,
    RADIUS_CONTROL,
    RADIUS_MD,
    RADIUS_PANEL,
    RADIUS_PILL,
    RADIUS_SM,
    RADIUS_UNIFIED,
    ThemePalette,
    blend_hex,
    parse_hex_rgb,
    resolve_palette,
    tint_hex,
)


def finalize_for_surface(
    img: Image.Image,
    surface_bg: str | None,
    palette: ThemePalette | None = None,
) -> Image.Image:
    """Premultiply semi-transparent edges onto a neutral matte for DWM color-key glass surfaces."""
    if not surface_bg:
        return img
    key_u = str(surface_bg).strip().upper()
    if key_u == LIGHT_GLASS_KEY.upper():
        matte_rgb = parse_hex_rgb(palette.bg_root) if palette is not None else (238, 240, 244)
    elif key_u == GLASS_KEY.upper():
        matte_rgb = parse_hex_rgb(palette.bg_root) if palette is not None else (38, 39, 43)
    else:
        return img
    rgba = img.convert("RGBA")
    cutout = rgba.getchannel("A").point(lambda a: 255 if a >= 64 else 0)
    comp = Image.alpha_composite(Image.new("RGBA", rgba.size, (*matte_rgb, 255)), rgba)
    comp.putalpha(cutout)
    return comp

# Semantic status fallbacks (distinct from clickable cobalt accent)
COLOR_HEALTHY = "#059669"
COLOR_WARN = "#D97706"
COLOR_CRIT = "#DC2626"
COLOR_USED_UP = "#64748B"

INTERACTIVE_STATES = ("default", "hover", "pressed", "focused", "disabled")


def _rgba(hex_color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    r, g, b = parse_hex_rgb(hex_color)
    return (r, g, b, max(0, min(255, int(alpha))))


def remaining_color(
    left_percent: float,
    palette: ThemePalette | None = None,
    for_bar: bool = False,
) -> str:
    """Return semantic status color based on remaining quota percentage with theme contrast."""
    if palette is not None:
        if left_percent <= 0.0:
            return palette.bar_text_sub if for_bar else palette.status_used_up
        if left_percent <= 10.0:
            return palette.bar_status_crit if for_bar else palette.status_crit
        if left_percent <= 30.0:
            return palette.bar_status_warn if for_bar else palette.status_warn
        return palette.bar_status_healthy if for_bar else palette.status_healthy

    if left_percent <= 0.0:
        return COLOR_USED_UP
    if left_percent <= 10.0:
        return COLOR_CRIT
    if left_percent <= 30.0:
        return COLOR_WARN
    return COLOR_HEALTHY


_PANEL_BG_CACHE: dict[tuple[object, ...], Image.Image] = {}
_SIDEBAR_NAV_CACHE: dict[tuple[object, ...], Image.Image] = {}
_ICON_CACHE_MAX = 96


def _cache_put(cache: dict[tuple[object, ...], Image.Image], key: tuple[object, ...], img: Image.Image) -> None:
    if len(cache) >= _ICON_CACHE_MAX:
        try:
            cache.pop(next(iter(cache)))
        except StopIteration:
            pass
    cache[key] = img


@functools.lru_cache(maxsize=64)
def load_ui_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = (
        ["segoeuib.ttf", "seguisb.ttf", "arialbd.ttf"]
        if bold
        else ["seguisb.ttf", "segoeui.ttf", "arial.ttf"]
    )
    for name in candidates:
        fp = fonts_dir / name
        if fp.exists():
            try:
                return ImageFont.truetype(str(fp), size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _quad_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    steps: int = 16,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        pts.append((
            mt * mt * p0[0] + 2.0 * mt * t * p1[0] + t * t * p2[0],
            mt * mt * p0[1] + 2.0 * mt * t * p1[1] + t * t * p2[1],
        ))
    return pts


def _cubic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 16,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        pts.append((
            mt**3 * p0[0] + 3.0 * mt**2 * t * p1[0] + 3.0 * mt * t**2 * p2[0] + t**3 * p3[0],
            mt**3 * p0[1] + 3.0 * mt**2 * t * p1[1] + 3.0 * mt * t**2 * p2[1] + t**3 * p3[1],
        ))
    return pts


def _draw_thick_curve(
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    color: str | tuple[int, int, int, int],
    width: float,
) -> None:
    if len(pts) < 2:
        return
    w = max(1, int(round(width)))
    draw.line(pts, fill=color, width=w, joint="curve")
    cap_r = max(1.0, width / 2.0)
    for px, py in (pts[0], pts[-1]):
        draw.ellipse([px - cap_r, py - cap_r, px + cap_r, py + cap_r], fill=color)


def draw_provider_glyph(
    draw: ImageDraw.ImageDraw,
    agent_id: str,
    cx: float,
    cy: float,
    r: float,
    color: str | tuple[int, int, int, int],
) -> None:
    """Draw a high-craft authentic vector icon for the given AI provider."""
    lw = max(2, int(round(r * 0.21)))

    if agent_id == "claude":
        # Authentic 12-ray organic Anthropic sunburst with tapered petal/spark blades
        rays = (
            (0.0, 0.98, 0.145),
            (31.0, 0.84, 0.125),
            (61.0, 0.95, 0.140),
            (92.0, 0.86, 0.130),
            (122.0, 1.00, 0.150),
            (151.0, 0.83, 0.125),
            (182.0, 0.96, 0.142),
            (211.0, 0.85, 0.128),
            (242.0, 0.99, 0.148),
            (271.0, 0.82, 0.124),
            (300.0, 0.94, 0.140),
            (331.0, 0.87, 0.132),
        )
        for deg, length_f, half_w_f in rays:
            ang = math.radians(deg - 90.0)
            ux, uy = math.cos(ang), math.sin(ang)
            nx, ny = -uy, ux
            r_in = r * 0.14
            r_out = r * length_f
            w_in = r * (half_w_f * 0.42)
            w_out = r * half_w_f
            tip_x, tip_y = cx + ux * r_out, cy + uy * r_out
            base_x, base_y = cx + ux * r_in, cy + uy * r_in
            left_pts = [
                (base_x + nx * w_in, base_y + ny * w_in),
                (cx + ux * (r_out * 0.72) + nx * w_out, cy + uy * (r_out * 0.72) + ny * w_out),
            ]
            cap_pts = _quad_bezier(
                (cx + ux * (r_out * 0.78) + nx * w_out, cy + uy * (r_out * 0.78) + ny * w_out),
                (tip_x + ux * (w_out * 0.42), tip_y + uy * (w_out * 0.42)),
                (cx + ux * (r_out * 0.78) - nx * w_out, cy + uy * (r_out * 0.78) - ny * w_out),
                steps=10,
            )
            right_pts = [
                (cx + ux * (r_out * 0.72) - nx * w_out, cy + uy * (r_out * 0.72) - ny * w_out),
                (base_x - nx * w_in, base_y - ny * w_in),
            ]
            draw.polygon(left_pts + cap_pts + right_pts, fill=color)
        hub_r = r * 0.25
        draw.ellipse([cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r], fill=color)
        return

    if agent_id in ("codex", "openai"):
        # Clean 6-fold hexagonal interlocking ribbon blossom enclosing a crisp central hexagon
        sw = max(2.0, r * 0.165)
        hex_r = r * 0.31
        loop_r = r * 0.56
        verts: list[tuple[float, float]] = []
        for i in range(6):
            ang = math.radians(i * 60.0 - 90.0)
            verts.append((cx + math.cos(ang) * hex_r, cy + math.sin(ang) * hex_r))
        for i in range(6):
            a0 = math.radians(i * 60.0 - 90.0)
            a1 = math.radians((i + 1) * 60.0 - 90.0)
            mid_a = (a0 + a1) / 2.0
            p0 = verts[i]
            p3 = (
                cx + math.cos(a1 + math.radians(26.0)) * (r * 0.88),
                cy + math.sin(a1 + math.radians(26.0)) * (r * 0.88),
            )
            p1 = (cx + math.cos(a0) * (r * 0.90), cy + math.sin(a0) * (r * 0.90))
            p2 = (cx + math.cos(mid_a) * (r * 1.04), cy + math.sin(mid_a) * (r * 1.04))
            curve = _cubic_bezier(p0, p1, p2, p3, steps=18)
            _draw_thick_curve(draw, curve, color, sw)
            # Connect outer arc tip back cleanly along hexagon shoulder
            edge_target = verts[(i + 2) % 6]
            arm = _quad_bezier(
                p3,
                (cx + math.cos(a1 + math.radians(48.0)) * (loop_r * 1.15), cy + math.sin(a1 + math.radians(48.0)) * (loop_r * 1.15)),
                edge_target,
                steps=10,
            )
            _draw_thick_curve(draw, arm, color, sw)
        return

    if agent_id == "antigravity":
        # Sculpted curved arch-ribbon logo with smooth parabolic dome, flaring legs, and concave arch cutout
        def _pt(nx: float, ny: float) -> tuple[float, float]:
            return (cx + nx * r, cy + ny * r)

        outer_left = _cubic_bezier(_pt(-0.84, 0.78), _pt(-0.56, 0.24), _pt(-0.46, -0.84), _pt(0.0, -0.86), steps=18)
        outer_right = _cubic_bezier(_pt(0.0, -0.86), _pt(0.46, -0.84), _pt(0.56, 0.24), _pt(0.84, 0.78), steps=18)
        right_foot = _quad_bezier(_pt(0.84, 0.78), _pt(0.76, 0.92), _pt(0.56, 0.80), steps=10)
        inner_arch = _cubic_bezier(_pt(0.56, 0.80), _pt(0.24, 0.14), _pt(-0.24, 0.14), _pt(-0.56, 0.80), steps=20)
        left_foot = _quad_bezier(_pt(-0.56, 0.80), _pt(-0.76, 0.92), _pt(-0.84, 0.78), steps=10)
        draw.polygon(outer_left + outer_right[1:] + right_foot[1:] + inner_arch[1:] + left_foot[1:], fill=color)
        return

    if agent_id == "gemini":
        # True 4-point concave quadratic-Bezier sparkle
        k = 0.16
        pts = (
            _quad_bezier((cx, cy - r * 0.98), (cx + r * k, cy - r * k), (cx + r * 0.98, cy), steps=14)
            + _quad_bezier((cx + r * 0.98, cy), (cx + r * k, cy + r * k), (cx, cy + r * 0.98), steps=14)[1:]
            + _quad_bezier((cx, cy + r * 0.98), (cx - r * k, cy + r * k), (cx - r * 0.98, cy), steps=14)[1:]
            + _quad_bezier((cx - r * 0.98, cy), (cx - r * k, cy - r * k), (cx, cy - r * 0.98), steps=14)[1:]
        )
        draw.polygon(pts, fill=color)
        return

    if agent_id == "ollama":
        ear_l = (
            _quad_bezier((cx - r * 0.62, cy - r * 0.14), (cx - r * 0.62, cy - r * 0.96), (cx - r * 0.42, cy - r * 0.92), steps=10)
            + _quad_bezier((cx - r * 0.42, cy - r * 0.92), (cx - r * 0.24, cy - r * 0.74), (cx - r * 0.16, cy - r * 0.46), steps=8)[1:]
        )
        ear_r = (
            _quad_bezier((cx + r * 0.62, cy - r * 0.14), (cx + r * 0.62, cy - r * 0.96), (cx + r * 0.42, cy - r * 0.92), steps=10)
            + _quad_bezier((cx + r * 0.42, cy - r * 0.92), (cx + r * 0.24, cy - r * 0.74), (cx + r * 0.16, cy - r * 0.46), steps=8)[1:]
        )
        draw.polygon(ear_l, fill=color)
        draw.polygon(ear_r, fill=color)
        draw.rounded_rectangle(
            [cx - r * 0.70, cy - r * 0.48, cx + r * 0.70, cy + r * 0.84],
            radius=max(3, int(r * 0.48)),
            outline=color,
            width=max(2, int(round(r * 0.18))),
        )
        eye_r = max(1.8, r * 0.125)
        draw.ellipse([cx - r * 0.29 - eye_r, cy - r * 0.02 - eye_r, cx - r * 0.29 + eye_r, cy - r * 0.02 + eye_r], fill=color)
        draw.ellipse([cx + r * 0.29 - eye_r, cy - r * 0.02 - eye_r, cx + r * 0.29 + eye_r, cy - r * 0.02 + eye_r], fill=color)
        smile = _quad_bezier((cx - r * 0.22, cy + r * 0.30), (cx, cy + r * 0.48), (cx + r * 0.22, cy + r * 0.30), steps=10)
        _draw_thick_curve(draw, smile, color, max(1.5, r * 0.11))
        return

    if agent_id == "openwebui":
        draw.ellipse([cx - r * 0.88, cy - r * 0.88, cx + r * 0.88, cy + r * 0.88], outline=color, width=lw)
        draw.arc([cx - r * 0.54, cy - r * 0.54, cx + r * 0.54, cy + r * 0.54], start=210, end=330, fill=color, width=max(2, int(lw * 0.85)))
        draw.ellipse([cx - r * 0.32, cy - r * 0.32, cx + r * 0.32, cy + r * 0.32], fill=color)
        return

    if agent_id == "opencode":
        draw.rounded_rectangle(
            [cx - r * 0.84, cy - r * 0.84, cx + r * 0.84, cy + r * 0.84],
            radius=max(2, int(r * 0.28)),
            outline=color,
            width=lw,
        )
        draw.rounded_rectangle(
            [cx - r * 0.36, cy - r * 0.36, cx + r * 0.36, cy + r * 0.36],
            radius=max(1, int(r * 0.12)),
            fill=color,
        )
        return

    if agent_id == "cursor":
        hex_pts = []
        for i in range(6):
            ang = math.radians(i * 60.0 - 90.0)
            hex_pts.append((cx + math.cos(ang) * r * 0.90, cy + math.sin(ang) * r * 0.90))
        draw.polygon(hex_pts, outline=color, width=lw)
        for idx in (0, 2, 4):
            _draw_thick_curve(draw, [(cx, cy), hex_pts[idx]], color, lw)
        return

    if agent_id == "copilot":
        draw.rounded_rectangle(
            [cx - r * 0.92, cy - r * 0.54, cx + r * 0.92, cy + r * 0.54],
            radius=max(3, int(r * 0.44)),
            outline=color,
            width=lw,
        )
        _draw_thick_curve(draw, [(cx - r * 0.32, cy - r * 0.16), (cx - r * 0.32, cy + r * 0.20)], color, lw)
        _draw_thick_curve(draw, [(cx + r * 0.32, cy - r * 0.16), (cx + r * 0.32, cy + r * 0.20)], color, lw)
        top_arc = _quad_bezier((cx - r * 0.48, cy - r * 0.52), (cx, cy - r * 0.86), (cx + r * 0.48, cy - r * 0.52), steps=12)
        _draw_thick_curve(draw, top_arc, color, max(1.5, lw * 0.85))
        return

    meta = PROVIDER_MAP.get(agent_id)
    txt = (meta.badge[:2] if meta else agent_id[:2]).upper()
    draw.ellipse([cx - r * 0.88, cy - r * 0.88, cx + r * 0.88, cy + r * 0.88], outline=color, width=lw)
    font = load_ui_font(max(8, int(r * 0.90)), bold=True)
    bbox = draw.textbbox((0, 0), txt, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    draw.text((cx - tw / 2, cy - th / 2 - bbox[1] * 0.5), txt, font=font, fill=color)


def draw_footer_glyph(
    draw: ImageDraw.ImageDraw,
    kind: str,
    cx: float,
    cy: float,
    r: float,
    fg: str,
    bg: str | None = None,
) -> None:
    """Draw crisp 2x vector footer action glyphs: connect/plus, refresh, pin, settings, more."""
    lw = max(2, int(round(r * 0.24)))
    k = (kind or "more").lower()

    if k in ("connect", "plus", "add"):
        arm = r * 0.86
        draw.line([cx - arm, cy, cx + arm, cy], fill=fg, width=lw)
        draw.line([cx, cy - arm, cx, cy + arm], fill=fg, width=lw)
        cap = max(1, lw // 2)
        for px, py in ((cx - arm, cy), (cx + arm, cy), (cx, cy - arm), (cx, cy + arm)):
            draw.ellipse([px - cap, py - cap, px + cap, py + cap], fill=fg)
        return

    if k == "refresh":
        box = [cx - r * 0.82, cy - r * 0.82, cx + r * 0.82, cy + r * 0.82]
        draw.arc(box, start=38, end=325, fill=fg, width=lw)
        # Arrowhead at the 325-degree end (upper right)
        ang = math.radians(325)
        ax = cx + math.cos(ang) * r * 0.82
        ay = cy + math.sin(ang) * r * 0.82
        arr = [
            (ax + r * 0.14, ay - r * 0.26),
            (ax + r * 0.12, ay + r * 0.34),
            (ax - r * 0.44, ay + r * 0.12),
        ]
        draw.polygon(arr, fill=fg)
        return

    if k == "pin":
        # Crisp thumbtack / always-on-top pin angled slightly for immediate recognition
        cap_w = r * 0.42
        draw.line([cx - cap_w, cy - r * 0.72, cx + cap_w, cy - r * 0.72], fill=fg, width=lw)
        draw.line([cx - cap_w * 0.65, cy - r * 0.72, cx - cap_w * 0.85, cy - r * 0.02], fill=fg, width=lw)
        draw.line([cx + cap_w * 0.65, cy - r * 0.72, cx + cap_w * 0.85, cy - r * 0.02], fill=fg, width=lw)
        draw.line([cx - r * 0.68, cy - r * 0.02, cx + r * 0.68, cy - r * 0.02], fill=fg, width=lw)
        draw.line([cx, cy - r * 0.02, cx, cy + r * 0.90], fill=fg, width=max(2, lw))
        return

    if k == "settings":
        # Symmetric 8-tooth gear icon with center hole
        outer_r = r * 0.92
        inner_r = r * 0.68
        gpts = []
        for i in range(8):
            base = i * 45.0
            for off, rad in ((-14, inner_r), (-8, outer_r), (8, outer_r), (14, inner_r)):
                a = math.radians(base + off)
                gpts.append((cx + math.cos(a) * rad, cy + math.sin(a) * rad))
        draw.polygon(gpts, fill=fg)
        hole_r = r * 0.30
        if bg is not None:
            draw.ellipse([cx - hole_r, cy - hole_r, cx + hole_r, cy + hole_r], fill=bg)
        else:
            draw.ellipse([cx - hole_r, cy - hole_r, cx + hole_r, cy + hole_r], fill=(0, 0, 0, 0))
        return

    if k == "check":
        p1 = (cx - r * 0.78, cy + r * 0.04)
        p2 = (cx - r * 0.16, cy + r * 0.66)
        p3 = (cx + r * 0.86, cy - r * 0.56)
        draw.line([p1, p2, p3], fill=fg, width=max(2, int(round(r * 0.28))), joint="curve")
        return

    if k == "search":
        cr = r * 0.56
        lcx, lcy = cx - r * 0.16, cy - r * 0.16
        draw.ellipse([lcx - cr, lcy - cr, lcx + cr, lcy + cr], outline=fg, width=lw)
        draw.line(
            [lcx + cr * 0.68, lcy + cr * 0.68, cx + r * 0.82, cy + r * 0.82],
            fill=fg,
            width=max(2, lw),
        )
        return

    if k == "close":
        arm = r * 0.66
        draw.line([cx - arm, cy - arm, cx + arm, cy + arm], fill=fg, width=lw)
        draw.line([cx + arm, cy - arm, cx - arm, cy + arm], fill=fg, width=lw)
        return

    if k == "chevron_right":
        pts = [(cx - r * 0.28, cy - r * 0.62), (cx + r * 0.36, cy), (cx - r * 0.28, cy + r * 0.62)]
        draw.line(pts, fill=fg, width=lw, joint="curve")
        return

    if k == "chevron_down":
        pts = [(cx - r * 0.62, cy - r * 0.26), (cx, cy + r * 0.36), (cx + r * 0.62, cy - r * 0.26)]
        draw.line(pts, fill=fg, width=lw, joint="curve")
        return

    if k == "up":
        pts = [(cx - r * 0.64, cy + r * 0.28), (cx, cy - r * 0.38), (cx + r * 0.64, cy + r * 0.28)]
        draw.line(pts, fill=fg, width=lw, joint="curve")
        return

    if k == "down":
        pts = [(cx - r * 0.64, cy - r * 0.28), (cx, cy + r * 0.38), (cx + r * 0.64, cy - r * 0.28)]
        draw.line(pts, fill=fg, width=lw, joint="curve")
        return

    # Fallback: 3 horizontal dots ("more")
    dot_r = max(2, r * 0.22)
    for dx in (-r * 0.68, 0.0, r * 0.68):
        draw.ellipse([cx + dx - dot_r, cy - dot_r, cx + dx + dot_r, cy + dot_r], fill=fg)


def render_nav_icon(
    kind: str,
    size: int = 16,
    color: str = "#AEAEB2",
    surface_bg: str | None = None,
) -> Image.Image:
    """Render crisp 4x-supersampled BOX-downsampled vector navigation and UI icons."""
    scale = 4
    S = max(8, int(size)) * scale
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx, cy = S / 2.0, S / 2.0
    r = S * 0.40
    lw = max(2, int(round(S * 0.08)))
    k = (kind or "").strip().lower()

    if k == "claude":
        draw_provider_glyph(draw, "claude", cx, cy, r * 0.96, color)
    elif k == "general":
        draw_footer_glyph(draw, "settings", cx, cy, r * 0.96, color)
    elif k == "pill":
        pw, ph = r * 1.96, r * 1.12
        x0, y0, x1, y1 = cx - pw / 2.0, cy - ph / 2.0, cx + pw / 2.0, cy + ph / 2.0
        draw.rounded_rectangle([x0, y0, x1, y1], radius=ph / 2.0, outline=color, width=lw)
        dr = max(2, ph * 0.20)
        dcx = x0 + ph * 0.46
        draw.ellipse([dcx - dr, cy - dr, dcx + dr, cy + dr], fill=color)
        draw.line([dcx + dr * 2.0, cy, x1 - ph * 0.34, cy], fill=color, width=max(2, lw))
    elif k == "providers":
        gap = r * 0.22
        sq = (r * 1.72 - gap) / 2.0
        rad = max(2, sq * 0.26)
        sx0 = cx - r * 0.86
        sy0 = cy - r * 0.86
        for ix in (0, 1):
            for iy in (0, 1):
                bx = sx0 + ix * (sq + gap)
                by = sy0 + iy * (sq + gap)
                draw.rounded_rectangle([bx, by, bx + sq, by + sq], radius=rad, outline=color, width=max(2, lw - 1))
    elif k == "alerts":
        # Real vector bell: top loop, dome arc, flared rim, clapper
        loop_r = r * 0.16
        draw.ellipse([cx - loop_r, cy - r * 0.92, cx + loop_r, cy - r * 0.92 + loop_r * 2], outline=color, width=max(2, lw - 1))
        dome = [cx - r * 0.58, cy - r * 0.64, cx + r * 0.58, cy + r * 0.48]
        draw.arc(dome, start=180, end=360, fill=color, width=lw)
        draw.line([cx - r * 0.58, cy - r * 0.08, cx - r * 0.72, cy + r * 0.48], fill=color, width=lw)
        draw.line([cx + r * 0.58, cy - r * 0.08, cx + r * 0.72, cy + r * 0.48], fill=color, width=lw)
        draw.line([cx - r * 0.84, cy + r * 0.48, cx + r * 0.84, cy + r * 0.48], fill=color, width=lw)
        clap_r = r * 0.18
        draw.arc([cx - clap_r, cy + r * 0.46, cx + clap_r, cy + r * 0.84], start=0, end=180, fill=color, width=max(2, lw))
    elif k == "order":
        # Paired vertical reorder arrows
        lx = cx - r * 0.38
        rx = cx + r * 0.38
        draw.line([lx, cy + r * 0.68, lx, cy - r * 0.62], fill=color, width=lw)
        draw.line([lx - r * 0.28, cy - r * 0.34, lx, cy - r * 0.68, lx + r * 0.28, cy - r * 0.34], fill=color, width=lw, joint="curve")
        draw.line([rx, cy - r * 0.68, rx, cy + r * 0.62], fill=color, width=lw)
        draw.line([rx - r * 0.28, cy + r * 0.34, rx, cy + r * 0.68, rx + r * 0.28, cy + r * 0.34], fill=color, width=lw, joint="curve")
    elif k == "about":
        draw.ellipse([cx - r * 0.88, cy - r * 0.88, cx + r * 0.88, cy + r * 0.88], outline=color, width=lw)
        dot_r = max(2, r * 0.12)
        draw.ellipse([cx - dot_r, cy - r * 0.46 - dot_r, cx + dot_r, cy - r * 0.46 + dot_r], fill=color)
        draw.line([cx, cy - r * 0.14, cx, cy + r * 0.48], fill=color, width=max(2, lw))
    elif k in ("search", "close", "check", "chevron_right", "chevron_down", "up", "down"):
        draw_footer_glyph(draw, k, cx, cy, r * 0.96, color)
    else:
        draw_footer_glyph(draw, "more", cx, cy, r, color)

    out = img.resize((max(8, int(size)), max(8, int(size))), Image.Resampling.BOX)
    return finalize_for_surface(out, surface_bg)


def render_provider_icon(
    agent_id: str,
    size: int = 20,
    color: str = "#AEAEB2",
) -> Image.Image:
    scale = 4
    S = size * scale
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw_provider_glyph(draw, agent_id, S / 2.0, S / 2.0, S * 0.42, color)
    return img.resize((size, size), Image.Resampling.BOX)


def render_ring_badge(
    agent_id: str,
    left_percent: float,
    size: int = 34,
    track_color: str = "#38383A",
    glyph_color: str = "#D1D1D6",
    palette: ThemePalette | None = None,
) -> Image.Image:
    scale = 4
    S = size * scale
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    if palette is not None:
        track_color = palette.border_outer
        glyph_color = palette.text_primary

    pad = 8
    ring_w = 12
    box = [pad, pad, S - pad - 1, S - pad - 1]
    draw.arc(box, start=0, end=360, fill=track_color, width=ring_w)

    pct = max(0.0, min(100.0, left_percent))
    if pct > 0.0:
        span = max(8.0, (pct / 100.0) * 360.0)
        col = remaining_color(pct, palette=palette)
        draw.arc(box, start=-90.0, end=-90.0 + span, fill=col, width=ring_w)

    draw_provider_glyph(draw, agent_id, S / 2.0, S / 2.0, S * 0.24, glyph_color)
    return img.resize((size, size), Image.Resampling.BOX)


def render_pill_progress(
    left_percent: float,
    width: int = 110,
    height: int = 6,
    track_color: str = "#333336",
    palette: ThemePalette | None = None,
    elapsed_frac: float | None = None,
    fill_used: bool = False,
    bar_color_override: str | None = None,
) -> Image.Image:
    scale = 2
    W, H = width * scale, height * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if palette is not None:
        track_color = palette.border_outer
    r = RADIUS_BAR * scale
    draw.rounded_rectangle([0, 0, W - 1, H - 1], radius=r, fill=track_color)

    pct_left = max(0.0, min(100.0, left_percent))
    fill_pct = max(0.0, min(100.0, 100.0 - pct_left if fill_used else pct_left))
    if fill_pct > 0.0:
        fw = max(H + 2, int(W * (fill_pct / 100.0)))
        col = bar_color_override or remaining_color(pct_left, palette=palette)
        draw.rounded_rectangle([0, 0, min(W - 1, fw), H - 1], radius=r, fill=col)

    if elapsed_frac is not None:
        ef = max(0.0, min(1.0, float(elapsed_frac)))
        tx = max(3, min(W - 4, int(round(W * ef))))
        tick_outline = palette.bg_elevated if palette is not None else "#111317"
        tick_core = palette.text_primary if palette is not None else "#F1F4F8"
        draw.line([tx - 1, 0, tx - 1, H - 1], fill=tick_outline, width=2)
        draw.line([tx + 1, 0, tx + 1, H - 1], fill=tick_outline, width=2)
        draw.line([tx, 0, tx, H - 1], fill=tick_core, width=2)

    return img.resize((width, height), Image.Resampling.LANCZOS)


def render_sparkline(
    values: list[float] | tuple[float, ...],
    width: int = 64,
    height: int = 18,
    palette: ThemePalette | None = None,
    accent_color: str | None = None,
    min_scale: float = 0.0,
) -> Image.Image:
    """Render a crisp 2x-supersampled 7-day velocity sparkline with a flat noise floor."""
    scale = 2
    W, H = max(16, int(width)) * scale, max(10, int(height)) * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pal = palette or resolve_palette("glass", "#111317", 0.95)
    # Default to muted semantic status color so clickable blue accent stays exclusive to actions
    stroke_hex = accent_color or pal.status_healthy
    base_hex = pal.border_outer

    clean_vals = [max(0.0, float(v)) for v in (values or [])]
    pad_x = 4
    pad_y = 5
    plot_w = W - pad_x * 2
    plot_h = H - pad_y * 2

    if not clean_vals:
        y_mid = H - pad_y
        draw.line([pad_x, y_mid, W - pad_x, y_mid], fill=_rgba(base_hex, 130), width=2)
        return img.resize((width, height), Image.Resampling.LANCZOS)

    if len(clean_vals) == 1:
        clean_vals = [clean_vals[0], clean_vals[0]]

    vmax = max(clean_vals)
    floor = max(0.0, float(min_scale or 0.0))
    is_flat_noise = (vmax <= 0.0) or (floor > 0.0 and vmax < floor * 0.05)
    scale_top = max(vmax, floor)

    pts: list[tuple[float, float]] = []
    n = len(clean_vals)
    for i, v in enumerate(clean_vals):
        x = pad_x + (i / max(1, n - 1)) * plot_w
        if is_flat_noise or scale_top <= 0.0:
            y = H - pad_y
        else:
            norm = max(0.0, min(1.0, v / scale_top))
            y = (H - pad_y) - norm * plot_h
        pts.append((x, y))

    if is_flat_noise:
        draw.line([pad_x, H - pad_y, W - pad_x, H - pad_y], fill=_rgba(base_hex, 150), width=2)
    else:
        fill_poly = [(pts[0][0], H - 1)] + pts + [(pts[-1][0], H - 1)]
        draw.polygon(fill_poly, fill=_rgba(stroke_hex, 42 if not pal.is_light else 34))
        draw.line(pts, fill=_rgba(stroke_hex, 235), width=3, joint="curve")

    lx, ly = pts[-1]
    dr = 4
    draw.ellipse([lx - dr - 1, ly - dr - 1, lx + dr + 1, ly + dr + 1], fill=_rgba(pal.bg_elevated, 240))
    dot_col = stroke_hex if not is_flat_noise else pal.text_muted
    draw.ellipse([lx - dr, ly - dr, lx + dr, ly + dr], fill=_rgba(dot_col, 255))

    return img.resize((width, height), Image.Resampling.LANCZOS)


def render_bar_strip(
    values: list[float] | tuple[float, ...],
    width: int = 296,
    height: int = 28,
    palette: ThemePalette | None = None,
    accent_color: str | None = None,
    min_scale: float = 0.0,
) -> Image.Image:
    """Render a token-monitor-style hairline daily bar strip (zero gridlines, blank zero days, today lit)."""
    scale = 2
    W, H = max(24, int(width)) * scale, max(12, int(height)) * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pal = palette or resolve_palette("glass", "#111317", 0.95)
    bar_hex = accent_color or pal.status_healthy
    base_hex = pal.border_divider

    base_y = H - 2
    draw.line([0, base_y, W - 1, base_y], fill=_rgba(base_hex, 190), width=2)

    clean_vals = [max(0.0, float(v)) for v in (values or [])]
    n = len(clean_vals)
    if n == 0:
        return img.resize((width, height), Image.Resampling.LANCZOS)

    vmax = max(clean_vals)
    scale_top = max(vmax, max(0.0, float(min_scale or 0.0)))
    if scale_top <= 0.0:
        return img.resize((width, height), Image.Resampling.LANCZOS)

    gap = 4 if n <= 20 else 3
    total_gap = gap * max(0, n - 1)
    bar_w = max(2, int((W - total_gap) // max(1, n)))
    used_w = bar_w * n + total_gap
    x_off = max(0, (W - used_w) // 2)
    max_bar_h = max(4, base_y - 3)

    for i, v in enumerate(clean_vals):
        if v <= 0.0:
            continue
        frac = max(0.0, min(1.0, v / scale_top))
        bh = max(4, int(round(frac * max_bar_h)))
        x0 = x_off + i * (bar_w + gap)
        x1 = x0 + bar_w
        y0 = base_y - bh
        is_today = (i == n - 1)
        alpha = 242 if is_today else (130 if not pal.is_light else 145)
        r = max(1, min(3, bar_w // 2))
        draw.rounded_rectangle([x0, y0, x1, base_y - 1], radius=r, fill=_rgba(bar_hex, alpha))

    return img.resize((width, height), Image.Resampling.LANCZOS)


def render_glass_text(
    text: str,
    font_size: int = 14,
    bold: bool = False,
    color: str = "#F4F4F6",
    width: int | None = None,
    height: int | None = None,
    align: str = "left",
    surface_bg: str | None = None,
    palette: ThemePalette | None = None,
) -> Image.Image:
    """Render 2x-supersampled grayscale-AA Segoe UI text with zero ClearType RGB halo."""
    scale = 2
    font = load_ui_font(max(10, int(round(font_size * 1.333 * scale))), bold=bold)
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0)))
    bbox = probe.textbbox((0, 0), text or " ", font=font)
    tw = max(4, bbox[2] - bbox[0])
    th = max(4, bbox[3] - bbox[1])
    pad_x = 2 * scale
    pad_y = 2 * scale
    W = max(8, int(width) * scale) if width is not None else (tw + pad_x * 2)
    H = max(8, int(height) * scale) if height is not None else (th + pad_y * 2)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if align == "center":
        tx = (W - tw) / 2.0 - bbox[0]
    elif align == "right":
        tx = W - tw - pad_x - bbox[0]
    else:
        tx = float(pad_x - bbox[0]) if width is not None else float(pad_x - bbox[0])
    ty = (H - th) / 2.0 - bbox[1]
    draw.text((tx, ty), text, font=font, fill=color)
    out = img.resize((max(4, W // scale), max(4, H // scale)), Image.Resampling.LANCZOS)
    return finalize_for_surface(out, surface_bg, palette=palette)


def _draw_top_catchlight(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    x1: int,
    r: int,
    color: str | None,
    width: int = 2,
) -> None:
    if not color:
        return
    inset = max(4, int(r * 0.65))
    if (x1 - inset) <= (x0 + inset):
        return
    draw.line([x0 + inset, y0 + max(2, width), x1 - inset, y0 + max(2, width)], fill=color, width=width)


def _draw_smooth_rounded_box(
    img: Image.Image,
    box: tuple[int, int, int, int],
    radius: int,
    fill: str | tuple[int, int, int, int] | None = None,
    outline: str | tuple[int, int, int, int] | None = None,
    border_w: int = 0,
) -> None:
    """Draw a smooth concentric rounded box (never PIL outline=, avoiding octagons & halos)."""
    x0, y0, x1, y1 = int(box[0]), int(box[1]), int(box[2]), int(box[3])
    if x1 <= x0 or y1 <= y0:
        return
    max_r = max(1, min((x1 - x0) // 2, (y1 - y0) // 2))
    r = max(1, min(int(radius), max_r))
    bw = max(0, int(border_w)) if outline else 0
    draw = ImageDraw.Draw(img)

    fill_is_transparent = fill is None or (
        isinstance(fill, tuple) and len(fill) == 4 and int(fill[3]) == 0
    )

    if bw > 0 and outline:
        ix0, iy0, ix1, iy1 = x0 + bw, y0 + bw, x1 - bw, y1 - bw
        ir = max(1, r - bw)
        if not fill_is_transparent and ix1 > ix0 and iy1 > iy0:
            draw.rounded_rectangle([x0, y0, x1, y1], radius=r, fill=outline)
            draw.rounded_rectangle([ix0, iy0, ix1, iy1], radius=ir, fill=fill)
        else:
            mask = Image.new("L", img.size, 0)
            md = ImageDraw.Draw(mask)
            md.rounded_rectangle([x0, y0, x1, y1], radius=r, fill=255)
            if ix1 > ix0 and iy1 > iy0:
                md.rounded_rectangle([ix0, iy0, ix1, iy1], radius=ir, fill=0)
            ring_rgba = _rgba(outline, 255) if isinstance(outline, str) else outline
            ring_layer = Image.new("RGBA", img.size, ring_rgba)
            img.paste(ring_layer, (0, 0), mask)
    elif not fill_is_transparent:
        draw.rounded_rectangle([x0, y0, x1, y1], radius=r, fill=fill)


def render_sidebar_nav_item(
    key: str,
    label: str,
    width: int = 176,
    height: int = 34,
    active: bool = False,
    hovered: bool = False,
    pressed: bool = False,
    focused: bool = False,
    palette: ThemePalette | None = None,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a 4x-supersampled BOX-downsampled 8px-rounded sidebar nav pill (zero ghost idle borders)."""
    scale = 4
    w_log, h_log = max(80, int(width)), max(24, int(height))
    W, H = w_log * scale, h_log * scale
    pal = palette or resolve_palette("glass", "#1C1C1E", 0.90)
    is_glass = bool(getattr(pal, "is_real_glass", False))
    cache_key = (
        key, label, w_log, h_log, bool(active), bool(hovered), bool(pressed), bool(focused),
        str(surface_bg), pal.bg_root, pal.bg_pill_active, pal.bg_hover, pal.bg_pressed,
        pal.border_outer, pal.focus_ring, pal.text_primary, pal.text_secondary, pal.text_muted,
        pal.accent, bool(pal.is_light), bool(is_glass),
    )
    cached_im = _SIDEBAR_NAV_CACHE.get(cache_key)
    if cached_im is not None:
        return cached_im.copy()
    is_idle = (not active and not hovered and not pressed and not focused)

    if is_idle:
        base_col: tuple[int, int, int, int] = (0, 0, 0, 0)
        if not is_glass:
            sb = surface_bg or pal.bg_root
            if str(sb).strip().upper() not in (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper()):
                base_col = _rgba(sb, 255)
        img = Image.new("RGBA", (W, H), base_col)
        draw = ImageDraw.Draw(img)
        if pal.is_light and is_glass:
            icon_col = pal.text_secondary
            txt_col = pal.text_primary
        else:
            icon_col = pal.text_muted
            txt_col = pal.text_secondary
        bold = False
        inset = 1 * scale
    else:
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        r_px = RADIUS_SM * scale
        inset = (1 if not pressed else 2) * scale

        if active:
            fill: str | tuple[int, int, int, int] = pal.bg_pill_active
            border: str | None = pal.focus_ring if focused else pal.border_outer
            bw = (2 if focused else 1) * scale
            icon_col = pal.text_primary
            txt_col = pal.text_primary
            bold = True
        elif pressed:
            fill = pal.bg_pressed
            border = pal.focus_ring if focused else (pal.border_outer if is_glass else None)
            bw = (2 if focused else (1 if border else 0)) * scale
            icon_col = pal.text_primary
            txt_col = pal.text_primary
            bold = False
        elif hovered:
            fill = pal.bg_hover
            border = pal.focus_ring if focused else (pal.border_outer if is_glass else None)
            bw = (2 if focused else (1 if border else 0)) * scale
            icon_col = pal.text_primary
            txt_col = pal.text_primary
            bold = False
        else:
            fill = (0, 0, 0, 0) if is_glass else (surface_bg or pal.bg_root)
            border = pal.focus_ring
            bw = 2 * scale
            icon_col = pal.text_muted
            txt_col = pal.text_secondary
            bold = False

        _draw_smooth_rounded_box(
            img,
            (inset, inset, W - 1 - inset, H - 1 - inset),
            radius=r_px,
            fill=fill,
            outline=border if bw > 0 else None,
            border_w=bw,
        )
        draw = ImageDraw.Draw(img)
        if active and is_glass and pal.glass_edge_highlight:
            _draw_top_catchlight(draw, inset, inset, W - 1 - inset, r_px, pal.glass_edge_highlight, width=scale)

        if active:
            rail_col = pal.action_glass_control_border if is_glass else pal.action_glass_bg
            rail_h = int(H * 0.50)
            ry0 = (H - rail_h) // 2
            draw.rounded_rectangle(
                [inset + 3 * scale, ry0, inset + 6 * scale, ry0 + rail_h],
                radius=max(2, int(1.5 * scale)),
                fill=rail_col,
            )

    icon_sz = 15
    ic = render_nav_icon(key, size=icon_sz, color=icon_col)
    ic_s = ic.resize((icon_sz * scale, icon_sz * scale), Image.Resampling.LANCZOS)
    ic_x = inset + 11 * scale
    ic_y = (H - ic_s.height) // 2
    img.alpha_composite(ic_s, (ic_x, ic_y))

    font = load_ui_font(int(round(9.5 * 1.333 * scale)), bold=bold)
    tb = draw.textbbox((0, 0), label, font=font)
    th = tb[3] - tb[1]
    tx = ic_x + ic_s.width + 9 * scale
    ty = (H - th) / 2.0 - tb[1]
    draw.text((tx, ty), label, font=font, fill=txt_col)

    out = img.resize((w_log, h_log), Image.Resampling.BOX)
    final = finalize_for_surface(out, surface_bg, palette=pal)
    _cache_put(_SIDEBAR_NAV_CACHE, cache_key, final)
    return final.copy()


def render_dropdown_option(
    label: str,
    subtitle: str = "",
    width: int = 228,
    height: int = 34,
    selected: bool = False,
    highlighted: bool = False,
    pressed: bool = False,
    palette: ThemePalette | None = None,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a 4x-supersampled BOX-downsampled 8px-rounded dropdown menu pill option with right checkmark."""
    scale = 4
    w_log, h_log = max(100, int(width)), max(24, int(height))
    W, H = w_log * scale, h_log * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pal = palette or resolve_palette("glass", "#1C1C1E", 0.90)
    is_glass = bool(getattr(pal, "is_real_glass", False))
    r_px = RADIUS_SM * scale
    inset = (1 if pressed else 0) * scale + 2

    if selected:
        fill = pal.action_glass_soft_hover if highlighted else pal.action_glass_soft_bg
        border: str | None = pal.action_glass_soft_border
        bw = scale
    elif pressed:
        fill = pal.bg_pressed
        border = pal.border_outer if is_glass else None
        bw = scale if border else 0
    elif highlighted:
        fill = pal.bg_hover
        border = pal.border_outer if is_glass else None
        bw = scale if border else 0
    else:
        fill = surface_bg or pal.bg_elevated
        border = None
        bw = 0

    _draw_smooth_rounded_box(
        img,
        (inset, inset, W - 1 - inset, H - 1 - inset),
        radius=r_px,
        fill=fill,
        outline=border if bw > 0 else None,
        border_w=bw,
    )
    draw = ImageDraw.Draw(img)
    if selected and is_glass and pal.glass_edge_highlight:
        _draw_top_catchlight(draw, inset, inset, W - 1 - inset, r_px, pal.glass_edge_highlight, width=scale)

    pad_x = 10 * scale
    right_reserve = (32 if selected else 12) * scale
    max_text_w = max(20, W - pad_x - right_reserve)

    def _fit_text(txt: str, font_obj: ImageFont.FreeTypeFont | ImageFont.ImageFont) -> str:
        if not txt:
            return ""
        bb = draw.textbbox((0, 0), txt, font=font_obj)
        if (bb[2] - bb[0]) <= max_text_w:
            return txt
        ell = "..."
        lo, hi = 0, len(txt)
        best = ell
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = txt[:mid].rstrip() + ell
            cb = draw.textbbox((0, 0), cand, font=font_obj)
            if (cb[2] - cb[0]) <= max_text_w:
                best = cand
                lo = mid + 1
            else:
                hi = mid - 1
        return best

    f_title = load_ui_font(int(round(9.0 * 1.333 * scale)), bold=selected)
    f_sub = load_ui_font(int(round(7.3 * 1.333 * scale)), bold=False)
    t_col = pal.action_glass_fg if (selected and pal.is_light and is_glass) else pal.text_primary
    fit_lbl = _fit_text(label, f_title)
    fit_sub = _fit_text(subtitle, f_sub) if subtitle else ""
    if fit_sub:
        tb = draw.textbbox((0, 0), fit_lbl, font=f_title)
        sb = draw.textbbox((0, 0), fit_sub, font=f_sub)
        th, sh = tb[3] - tb[1], sb[3] - sb[1]
        gap = int(2.5 * scale)
        y_top = (H - (th + gap + sh)) / 2.0
        draw.text((pad_x, y_top - tb[1]), fit_lbl, font=f_title, fill=t_col)
        draw.text((pad_x, y_top + th + gap - sb[1]), fit_sub, font=f_sub, fill=pal.text_muted)
    else:
        tb = draw.textbbox((0, 0), fit_lbl, font=f_title)
        draw.text((pad_x, (H - (tb[3] - tb[1])) / 2.0 - tb[1]), fit_lbl, font=f_title, fill=t_col)

    if selected:
        chk_col = pal.action_glass_thumb_bg if (pal.is_light and is_glass) else pal.action_glass_control_border
        draw_footer_glyph(draw, "check", W - 13 * scale, H / 2.0, 6.0 * scale, chk_col)

    return img.resize((w_log, h_log), Image.Resampling.BOX)


def render_status_badge(
    text: str,
    tone: str = "neutral",
    height: int = 20,
    palette: ThemePalette | None = None,
    surface_bg: str | None = None,
    glyph: str | None = None,
) -> Image.Image:
    """Render a 4x-supersampled BOX-downsampled pill-shaped glass status badge."""
    scale = 4
    pal = palette or resolve_palette("glass", "#1C1C1E", 0.90)
    is_glass = bool(getattr(pal, "is_real_glass", False))
    t_key = (tone or "neutral").lower()
    if t_key in ("success", "live", "ok"):
        bg_c, bd_c, fg_c = pal.status_success_bg, pal.status_success_border, pal.status_live
    elif t_key in ("warning", "warn", "stale"):
        bg_c, bd_c, fg_c = pal.status_warning_bg, pal.status_warning_border, pal.status_warn
    elif t_key in ("error", "crit", "danger"):
        bg_c, bd_c, fg_c = pal.status_error_bg, pal.status_error_border, pal.status_crit
    elif t_key in ("accent", "info"):
        bg_c, bd_c, fg_c = pal.action_glass_soft_bg, pal.action_glass_soft_border, (pal.action_glass_fg if pal.is_light and is_glass else pal.text_primary)
    else:
        bg_c, bd_c, fg_c = pal.bg_pill, pal.border_outer, pal.text_secondary

    h_log = max(16, int(height))
    H = h_log * scale
    font = load_ui_font(int(round(7.4 * 1.333 * scale)), bold=True)
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0)))
    tb = probe.textbbox((0, 0), text, font=font)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    dot_space = 9 * scale if (glyph or t_key != "neutral") else 0
    W = max(H, tw + dot_space + 14 * scale)
    w_log = max(16, (W + scale - 1) // scale)
    W = w_log * scale

    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    r_px = RADIUS_UNIFIED * scale
    _draw_smooth_rounded_box(
        img,
        (2, 2, W - 3, H - 3),
        radius=r_px,
        fill=bg_c,
        outline=bd_c,
        border_w=scale,
    )
    draw = ImageDraw.Draw(img)
    if is_glass and pal.glass_edge_highlight:
        _draw_top_catchlight(draw, 2, 2, W - 3, r_px // 2, pal.glass_edge_highlight, width=max(2, scale // 2))

    tx = 7 * scale
    if glyph:
        draw_footer_glyph(draw, glyph, int(9.5 * scale), H / 2.0, 4.5 * scale, fg_c)
        tx = 16 * scale
    elif t_key != "neutral":
        dr = int(2.5 * scale)
        dcx = 9 * scale
        draw.ellipse([dcx - dr, H / 2.0 - dr, dcx + dr, H / 2.0 + dr], fill=fg_c)
        tx = int(15.5 * scale)
    draw.text((tx - tb[0], (H - th) / 2.0 - tb[1]), text, font=font, fill=fg_c)
    out = img.resize((w_log, h_log), Image.Resampling.BOX)
    return finalize_for_surface(out, surface_bg, palette=pal)


def render_segmented_control_animated(
    options: list[tuple[str, str]],
    pill_pos_float: float,
    width: int = 318,
    height: int = 30,
    palette: ThemePalette | None = None,
    focused_key: str | None = None,
    outer_fill: str | None = None,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a 4x-supersampled BOX-downsampled N-option segmented control with spring pill."""
    scale = 4
    W, H = width * scale, height * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    pal = palette or resolve_palette("glass", "#111317", 0.95)
    outer_bg = outer_fill or pal.bg_pill
    outer_is_glass = str(outer_bg or "").strip().upper() in (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper())
    inner_bg = pal.bg_pill_active
    act_fg = pal.text_primary
    idle_fg = pal.text_secondary
    focus_col = pal.focus_ring
    shadow_col = pal.shadow_tinted

    track_outline = (
        pal.border_control
        if (pal.is_light and getattr(pal, "is_real_glass", False))
        else (pal.border_outer if (outer_is_glass or getattr(pal, "is_real_glass", False)) else pal.border_divider)
    )
    _draw_smooth_rounded_box(
        img,
        (0, 0, W - 1, H - 1),
        radius=RADIUS_PANEL * scale,
        fill=(0, 0, 0, 0) if outer_is_glass else outer_bg,
        outline=track_outline,
        border_w=scale,
    )

    draw = ImageDraw.Draw(img)
    n = max(1, len(options))
    inset = int(2.5 * scale)
    seg_w = (W - inset * 2) / n
    pos = max(0.0, min(float(n - 1), float(pill_pos_float)))

    px0 = int(round(inset + pos * seg_w))
    px1 = int(round(inset + (pos + 1.0) * seg_w)) - 1
    draw.rounded_rectangle(
        [px0, inset + 2, px1, H - inset],
        radius=RADIUS_CONTROL * scale,
        fill=_rgba(shadow_col, 46 if not pal.is_light else 26),
    )
    _draw_smooth_rounded_box(
        img,
        (px0, inset, px1, H - inset - 2),
        radius=RADIUS_CONTROL * scale,
        fill=inner_bg,
        outline=_rgba(pal.border_outer, 160 if pal.is_light else 130),
        border_w=max(2, scale // 2),
    )
    draw = ImageDraw.Draw(img)
    if bool(getattr(pal, "is_real_glass", False)) and pal.glass_edge_highlight:
        _draw_top_catchlight(draw, px0, inset, px1, RADIUS_CONTROL * scale, pal.glass_edge_highlight, width=scale)

    font_size = (11 if n <= 2 else (10 if n == 3 else 9)) * scale
    font_active = load_ui_font(font_size, bold=True)
    font_idle = load_ui_font(font_size, bold=False)

    for idx, (key, title) in enumerate(options):
        sx0 = int(inset + idx * seg_w)
        sx1 = int(inset + (idx + 1) * seg_w) - 1
        dist = abs(float(idx) - pos)
        active_weight = max(0.0, 1.0 - dist)
        if focused_key == key:
            _draw_smooth_rounded_box(
                img,
                (sx0, inset, sx1, H - inset - 2),
                radius=RADIUS_CONTROL * scale,
                fill=(0, 0, 0, 0),
                outline=focus_col,
                border_w=2 * scale,
            )
            draw = ImageDraw.Draw(img)

        f = font_active if active_weight >= 0.5 else font_idle
        col = blend_hex(idle_fg, act_fg, active_weight)
        cx = (sx0 + sx1) / 2.0
        bbox = draw.textbbox((0, 0), title, font=f)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        draw.text((cx - tw / 2, H / 2 - th / 2 - bbox[1] * 0.45), title, font=f, fill=col)

    return finalize_for_surface(img.resize((width, height), Image.Resampling.BOX), surface_bg, palette=palette)


def render_multi_segmented_control(
    options: list[tuple[str, str]],
    active_key: str,
    width: int = 318,
    height: int = 30,
    palette: ThemePalette | None = None,
    focused_key: str | None = None,
    outer_fill: str | None = None,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a crisp N-option segmented control with unified RADIUS_PANEL / RADIUS_CONTROL."""
    idx = 0
    for i, (key, _title) in enumerate(options):
        if key == active_key:
            idx = i
            break
    return render_segmented_control_animated(
        options=options,
        pill_pos_float=float(idx),
        width=width,
        height=height,
        palette=palette,
        focused_key=focused_key,
        outer_fill=outer_fill,
        surface_bg=surface_bg,
    )


def render_segmented_control(
    active_tab: str,
    width: int = 318,
    height: int = 32,
    palette: ThemePalette | None = None,
    focused_side: str | None = None,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render unified top-level segmented control (Limits | Usage)."""
    norm_key = "usage" if str(active_tab or "").lower() in ("usage", "all", "30d", "lifetime") else "priority"
    return render_multi_segmented_control(
        [("priority", "Limits"), ("usage", "Usage")],
        active_key=norm_key,
        width=width,
        height=height,
        palette=palette,
        focused_key=focused_side,
        surface_bg=surface_bg,
    )


def render_usage_trend_chart(
    buckets: list[Any],
    width: int = 302,
    height: int = 78,
    palette: ThemePalette | None = None,
    accent_color: str | None = None,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a crisp 2x-supersampled glass-ready area/line trend chart across time buckets."""
    scale = 2
    W, H = max(80, int(width)) * scale, max(40, int(height)) * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pal = palette or resolve_palette("glass", "#111317", 0.95)
    stroke_hex = accent_color or pal.accent
    is_glass = str(surface_bg or "").strip().upper() in (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper())

    pad_l = 8
    pad_r = 8
    top_y = 28
    bot_y = H - 26
    mid_y = (top_y + bot_y) / 2.0
    plot_w = max(10, W - pad_l - pad_r)
    plot_h = max(10, bot_y - top_y)

    # Hairline horizontal baseline and subtle mid reference line
    draw.line([pad_l, bot_y, W - pad_r, bot_y], fill=pal.border_divider, width=2)
    if not is_glass:
        draw.line([pad_l, mid_y, W - pad_r, mid_y], fill=_rgba(pal.border_divider, 140), width=1)
    else:
        # Crisp dashed mid-line so finalize_for_surface stays alias-free on glass
        dash_x = pad_l
        while dash_x < W - pad_r:
            draw.line([dash_x, mid_y, min(W - pad_r, dash_x + 8), mid_y], fill=pal.border_divider, width=1)
            dash_x += 18

    font_lbl = load_ui_font(17, bold=False)
    clean_b = list(buckets or [])
    vals = [max(0, int(getattr(b, "total_tokens", 0) or 0)) for b in clean_b]
    vmax = max(vals) if vals else 0

    if clean_b:
        lbl_start = str(getattr(clean_b[0], "label", "") or "")
        lbl_end = str(getattr(clean_b[-1], "label", "") or "")
        if lbl_start:
            draw.text((pad_l, bot_y + 5), lbl_start, font=font_lbl, fill=pal.text_muted)
        if lbl_end and (len(clean_b) > 1 or not lbl_start):
            eb = draw.textbbox((0, 0), lbl_end, font=font_lbl)
            draw.text((W - pad_r - (eb[2] - eb[0]), bot_y + 5), lbl_end, font=font_lbl, fill=pal.text_muted)

    if not clean_b or vmax <= 0:
        msg = "No usage in range"
        mb = draw.textbbox((0, 0), msg, font=font_lbl)
        mw, mh = mb[2] - mb[0], mb[3] - mb[1]
        draw.text(((W - mw) / 2.0, (top_y + bot_y - mh) / 2.0 - 2), msg, font=font_lbl, fill=pal.text_muted)
        return finalize_for_surface(img.resize((max(80, int(width)), max(40, int(height))), Image.Resampling.LANCZOS), surface_bg, palette=pal)

    # Top-left peak Y label
    draw.text((pad_l, 4), f"Peak {format_tokens(vmax)}", font=font_lbl, fill=pal.text_secondary)

    n = len(vals)
    pts: list[tuple[float, float]] = []
    if n == 1:
        y0 = bot_y - plot_h * 0.85
        pts = [(pad_l + plot_w * 0.5, y0)]
    else:
        for i, v in enumerate(vals):
            x = pad_l + (i / (n - 1)) * plot_w
            y = bot_y - (v / float(vmax)) * plot_h
            pts.append((x, y))

    peak_idx = max(range(n), key=lambda i: vals[i])
    px, py = pts[peak_idx]
    ex, ey = pts[-1]

    # Subtle vertical reference ticks under peak & end
    draw.line([px, py, px, bot_y], fill=pal.border_divider, width=2)
    if peak_idx != n - 1:
        draw.line([ex, ey, ex, bot_y], fill=pal.border_divider, width=2)

    if n >= 2:
        if not is_glass:
            fill_poly = [(pts[0][0], bot_y)] + pts + [(pts[-1][0], bot_y)]
            draw.polygon(fill_poly, fill=_rgba(stroke_hex, 36 if not pal.is_light else 28))
        draw.line(pts, fill=stroke_hex, width=4, joint="curve")

    # Crisp peak and end dots
    pr = 5
    draw.ellipse([px - pr, py - pr, px + pr, py + pr], fill=stroke_hex)
    er = 4
    draw.ellipse([ex - er, ey - er, ex + er, ey + er], fill=stroke_hex)

    return finalize_for_surface(
        img.resize((max(80, int(width)), max(40, int(height))), Image.Resampling.LANCZOS),
        surface_bg,
        palette=pal,
    )


def render_toggle_switch_animated(
    progress: float,
    width: int = 36,
    height: int = 20,
    palette: ThemePalette | None = None,
    focused: bool = False,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a 4x-supersampled BOX-downsampled pill toggle switch at progress in [0.0, 1.0]."""
    p = max(0.0, min(1.0, float(progress)))
    scale = 4
    W, H = width * scale, height * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    pal = palette or resolve_palette("glass", "#1C1C1E", 0.90)
    is_glass = bool(getattr(pal, "is_real_glass", False))
    on_col = pal.action_glass_bg
    on_border = pal.action_glass_control_border if is_glass else pal.action_glass_bg
    off_col = pal.bg_pill
    off_border = getattr(pal, "border_control", pal.border_outer)
    focus_col = pal.focus_ring

    fill = blend_hex(off_col, on_col, p)
    track_outline = focus_col if focused else blend_hex(off_border, on_border, p)
    bw = (2 if focused else 1) * scale
    _draw_smooth_rounded_box(
        img,
        (2, 2, W - 3, H - 3),
        radius=H // 2,
        fill=fill,
        outline=track_outline,
        border_w=bw,
    )
    draw = ImageDraw.Draw(img)
    if is_glass and p > 0.35 and pal.action_glass_highlight:
        _draw_top_catchlight(draw, 2, 2, W - 3, H // 3, pal.action_glass_highlight, width=max(2, scale // 2))

    pad = int(2.6 * scale)
    knob_d = H - pad * 2
    kx0 = int(round(pad + p * (W - 2 * pad - knob_d)))
    knob_col = blend_hex(pal.text_secondary, pal.action_glass_thumb_bg, p) if is_glass else "#FFFFFF"
    draw.ellipse([kx0, pad, kx0 + knob_d, pad + knob_d], fill=knob_col)

    return finalize_for_surface(img.resize((width, height), Image.Resampling.BOX), surface_bg, palette=palette)


def render_toggle_switch(
    is_on: bool,
    width: int = 36,
    height: int = 20,
    palette: ThemePalette | None = None,
    focused: bool = False,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a sleek modern pill toggle switch with sliding circular knob."""
    return render_toggle_switch_animated(
        1.0 if is_on else 0.0,
        width=width,
        height=height,
        palette=palette,
        focused=focused,
        surface_bg=surface_bg,
    )


def render_color_swatch(
    hex_color: str,
    selected: bool,
    size: int = 26,
    palette: ThemePalette | None = None,
    focused: bool = False,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a 4x-supersampled BOX-downsampled rounded color tile with vector checkmark."""
    scale = 4
    S = size * scale
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    border_default = getattr(palette, "border_control", palette.border_outer) if palette else "#6B7688"
    accent_col = palette.accent if palette else "#60A5FA"
    focus_col = palette.focus_ring if palette else "#60A5FA"

    out_col = focus_col if focused else (accent_col if selected else border_default)
    out_w = (2 if (selected or focused) else 1.5) * scale
    # Inset 1px logical so logical pixel (1, size//2) sits squarely on the border ring
    pad = int(0.5 * scale)
    _draw_smooth_rounded_box(
        img,
        (pad, pad, S - 1 - pad, S - 1 - pad),
        radius=RADIUS_CONTROL * scale,
        fill=hex_color,
        outline=out_col,
        border_w=int(round(out_w)),
    )
    draw = ImageDraw.Draw(img)

    if selected:
        chk_col = resolve_palette("color", hex_color, 1.0).bar_text_primary
        cx, cy = S / 2.0, S / 2.0
        r = S * 0.24
        p1 = (cx - r * 0.85, cy + r * 0.05)
        p2 = (cx - r * 0.18, cy + r * 0.72)
        p3 = (cx + r * 0.92, cy - r * 0.62)
        draw.line([p1, p2, p3], fill=chk_col, width=2 * scale, joint="curve")

    return finalize_for_surface(img.resize((size, size), Image.Resampling.BOX), surface_bg, palette=palette)


def render_opacity_slider(
    value: float,
    width: int = 296,
    height: int = 24,
    palette: ThemePalette | None = None,
    focused: bool = False,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a 4x-supersampled BOX-downsampled opacity slider (0.20..1.00) with circular thumb."""
    scale = 4
    W, H = width * scale, height * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    track_col = getattr(palette, "border_control", palette.border_outer) if palette else "#6B7688"
    fill_col = palette.accent if palette else "#60A5FA"
    focus_col = palette.focus_ring if palette else "#60A5FA"

    v = max(0.20, min(1.0, float(value)))
    t = (v - 0.20) / 0.80

    pad_x = 9 * scale
    cy = H // 2
    th = 5 * scale
    y0, y1 = cy - th // 2, cy + th // 2

    draw.rounded_rectangle([pad_x, y0, W - pad_x, y1], radius=RADIUS_BAR * scale, fill=track_col)

    kx = int(pad_x + t * (W - pad_x * 2))
    if kx > pad_x + 2 * scale:
        draw.rounded_rectangle([pad_x, y0, kx, y1], radius=RADIUS_BAR * scale, fill=fill_col)

    kr = 7 * scale
    draw.ellipse(
        [kx - kr, cy - kr, kx + kr, cy + kr],
        fill="#FFFFFF",
        outline=focus_col if focused else fill_col,
        width=int(2.0 * scale) if focused else int(1.5 * scale),
    )

    out = img.resize((width, height), Image.Resampling.BOX)
    return finalize_for_surface(out, surface_bg, palette=palette)


def _resolve_circle_state(
    hovered: bool,
    focused: bool,
    pressed: bool,
    disabled: bool,
    state: str | None,
) -> tuple[str, bool]:
    if state is not None:
        st = state.lower()
        return (st if st in INTERACTIVE_STATES else "default", st == "focused" or focused)
    if disabled:
        return ("disabled", False)
    if pressed:
        return ("pressed", focused)
    if hovered:
        return ("hover", focused)
    if focused:
        return ("focused", True)
    return ("default", False)


def render_circle_button(
    symbol_kind: str,
    size: int = 28,
    active: bool = False,
    hovered: bool = False,
    palette: ThemePalette | None = None,
    focused: bool = False,
    pressed: bool = False,
    disabled: bool = False,
    state: str | None = None,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render 4x-supersampled BOX-downsampled icon button with 5 states and RADIUS_CONTROL rounding."""
    scale = 4
    S = size * scale
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    pal = palette or resolve_palette("glass", "#111317", 0.95)
    eff_state, show_focus = _resolve_circle_state(hovered, focused, pressed, disabled, state)
    focus_col = pal.focus_ring

    border_col: str | None = None
    border_w = 0
    if eff_state == "disabled":
        fill = pal.bg_disabled
        fg = pal.fg_disabled
        border_col = pal.border_divider
        border_w = scale
    elif active:
        if eff_state == "pressed":
            fill = pal.accent_pressed
        elif eff_state == "hover":
            fill = pal.accent_hover
        else:
            fill = pal.accent
        fg = pal.accent_fg
    else:
        if eff_state == "pressed":
            fill = pal.bg_pressed
            fg = pal.text_primary
            border_col = getattr(pal, "border_control", pal.border_outer)
            border_w = scale
        elif eff_state == "hover":
            fill = pal.bg_hover
            fg = pal.text_primary
            border_col = getattr(pal, "border_control", pal.border_outer)
            border_w = scale
        else:
            fill = pal.bg_pill
            fg = pal.text_secondary
            border_col = getattr(pal, "border_control", pal.border_outer)
            border_w = scale

    inset = int(1.5 * scale) if eff_state == "pressed" else 2
    if show_focus and eff_state != "disabled":
        border_col = focus_col
        border_w = 2 * scale

    r = RADIUS_UNIFIED * scale
    surface_u = str(surface_bg or "").strip().upper()
    is_glass_surface = surface_u in (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper())
    is_glass_idle = is_glass_surface and (not active) and eff_state in ("default", "focused", "disabled")
    draw_fill: str | tuple[int, int, int, int] = (0, 0, 0, 0) if is_glass_idle else fill
    if is_glass_idle and border_w <= 0:
        border_col = getattr(pal, "border_control", pal.border_outer)
        border_w = scale
    _draw_smooth_rounded_box(
        img,
        (inset, inset, S - 1 - inset, S - 1 - inset),
        radius=r,
        fill=draw_fill,
        outline=border_col if border_w > 0 else None,
        border_w=border_w,
    )
    draw = ImageDraw.Draw(img)
    if getattr(pal, "is_real_glass", False) and eff_state != "disabled":
        catch = pal.action_glass_highlight if active else pal.glass_edge_highlight
        _draw_top_catchlight(draw, inset, inset, S - 1 - inset, r, catch, width=max(2, scale // 2))

    glyph_r = S * (0.24 if eff_state == "pressed" else 0.26)
    cy = S / 2.0 + (0.5 * scale if eff_state == "pressed" else 0.0)
    draw_footer_glyph(draw, symbol_kind, S / 2.0, cy, glyph_r, fg, bg=None if is_glass_idle else fill)
    return finalize_for_surface(img.resize((size, size), Image.Resampling.BOX), surface_bg, palette=palette)


def render_rounded_button(
    text: str,
    width: int,
    height: int,
    fill: str,
    fg: str,
    border: str | None = None,
    radius: int = RADIUS_CONTROL,
    focused: bool = False,
    focus_color: str = "#60A5FA",
    bold: bool = False,
    state: str = "default",
    palette: ThemePalette | None = None,
    glyph: str | None = None,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a crisp 4x-supersampled BOX-downsampled rounded button with 5 states."""
    scale = 4
    W, H = width * scale, height * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    eff = (state or "default").lower()
    if eff not in INTERACTIVE_STATES:
        eff = "default"
    if focused and eff == "default":
        eff = "focused"
    show_focus = focused or (eff == "focused")

    pal = palette
    is_glass = bool(getattr(pal, "is_real_glass", False)) if pal is not None else False
    use_fill = fill
    use_fg = fg
    use_border = border
    is_light = pal.is_light if pal is not None else False
    is_primary_cta = False
    if pal is not None:
        primary_hexes = {
            pal.accent.upper(),
            pal.accent_hover.upper(),
            pal.accent_pressed.upper(),
            pal.action_glass_bg.upper(),
            pal.action_glass_hover.upper(),
            pal.action_glass_active.upper(),
        }
        is_primary_cta = fill.upper() in primary_hexes

    if eff == "disabled":
        use_fill = pal.bg_disabled if pal is not None else "#1E222B"
        use_fg = pal.fg_disabled if pal is not None else "#64748B"
        use_border = pal.border_divider if pal is not None else "#2B313C"
        show_focus = False
    elif is_primary_cta and pal is not None:
        use_fg = pal.action_glass_fg
        use_border = pal.action_glass_border
        if eff == "hover":
            use_fill = pal.action_glass_hover
        elif eff == "pressed":
            use_fill = pal.action_glass_active
        else:
            use_fill = pal.action_glass_bg
    elif eff == "hover":
        if pal is not None and fill.upper() in (pal.bg_pill.upper(), pal.bg_elevated.upper()):
            use_fill = pal.bg_hover
        else:
            use_fill = tint_hex(fill, -12 if is_light else 14)
    elif eff == "pressed":
        if pal is not None and fill.upper() in (pal.bg_pill.upper(), pal.bg_elevated.upper()):
            use_fill = pal.bg_pressed
        else:
            use_fill = tint_hex(fill, -24 if is_light else -14)

    surface_u = str(surface_bg or "").strip().upper()
    is_glass_surface = surface_u in (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper())
    is_glass_btn = (
        is_glass_surface
        and pal is not None
        and (not is_primary_cta)
        and eff in ("default", "focused", "disabled")
        and fill.upper() in (
            pal.bg_pill.upper(),
            pal.bg_elevated.upper(),
            GLASS_KEY.upper(),
            LIGHT_GLASS_KEY.upper(),
        )
    )
    ring_col = (pal.focus_ring if pal is not None else focus_color) if show_focus else use_border
    if (is_glass_btn or is_primary_cta) and not ring_col and pal is not None:
        ring_col = pal.action_glass_border if is_primary_cta else getattr(pal, "border_control", pal.border_outer)
    out_w = (2 * scale) if show_focus else (scale if (ring_col if (is_glass_btn or is_primary_cta) else use_border) else 0)
    inset = int(1.5 * scale) if eff == "pressed" else 2
    r_px = max(4, radius * scale)
    draw_fill_btn: str | tuple[int, int, int, int] = (0, 0, 0, 0) if is_glass_btn else use_fill

    _draw_smooth_rounded_box(
        img,
        (inset, inset, W - 1 - inset, H - 1 - inset),
        radius=r_px,
        fill=draw_fill_btn,
        outline=ring_col if out_w > 0 else None,
        border_w=out_w,
    )
    draw = ImageDraw.Draw(img)
    if is_glass and eff != "disabled" and pal is not None:
        catch = pal.action_glass_highlight if is_primary_cta else pal.glass_edge_highlight
        _draw_top_catchlight(draw, inset, inset, W - 1 - inset, r_px, catch, width=max(2, scale // 2))

    font_px = max(32, int(height * (0.41 if eff == "pressed" else 0.43) * scale))
    font = load_ui_font(font_px, bold=bold)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    y_shift = 0.5 * scale if eff == "pressed" else 0.0

    glyph_bg = None if is_glass_btn else use_fill
    if glyph and text:
        gr = max(14.0, height * 0.24 * scale)
        gap = 4.0 * scale
        total_w = gr * 2.0 + gap + tw
        gx = (W - total_w) / 2.0 + gr
        gy = H / 2.0 + y_shift
        draw_footer_glyph(draw, glyph, gx, gy, gr, use_fg, bg=glyph_bg)
        tx = gx + gr + gap
        draw.text((tx, (H - th) / 2.0 - bbox[1] * 0.45 + y_shift), text, font=font, fill=use_fg)
    elif glyph:
        gr = max(16.0, height * 0.26 * scale)
        draw_footer_glyph(draw, glyph, W / 2.0, H / 2.0 + y_shift, gr, use_fg, bg=glyph_bg)
    else:
        draw.text(((W - tw) / 2.0, (H - th) / 2.0 - bbox[1] * 0.45 + y_shift), text, font=font, fill=use_fg)

    return finalize_for_surface(img.resize((width, height), Image.Resampling.BOX), surface_bg, palette=palette)


def render_dropdown_trigger(
    label: str,
    width: int = 240,
    height: int = 30,
    palette: ThemePalette | None = None,
    state: str = "default",
    is_open: bool = False,
    radius: int = RADIUS_CONTROL,
    surface_bg: str | None = None,
) -> Image.Image:
    """Render a 4x-supersampled BOX-downsampled Fluent dropdown trigger (left label + right chevron)."""
    scale = 4
    w_log, h_log = max(60, int(width)), max(20, int(height))
    W, H = w_log * scale, h_log * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    pal = palette or resolve_palette("glass", "#111317", 0.95)
    eff = (state or "default").lower()
    if eff not in INTERACTIVE_STATES:
        eff = "default"

    show_focus = (eff == "focused") or is_open
    if eff == "disabled":
        fill = pal.bg_disabled
        fg = pal.fg_disabled
        chev_col = pal.fg_disabled
        border_col = pal.border_divider
        out_w = scale
        show_focus = False
    elif eff == "pressed":
        fill = pal.bg_pressed
        fg = pal.text_primary
        chev_col = pal.text_primary
        border_col = getattr(pal, "border_control", pal.border_outer)
        out_w = scale
    elif eff == "hover":
        fill = pal.bg_hover
        fg = pal.text_primary
        chev_col = pal.text_primary
        border_col = getattr(pal, "border_control", pal.border_outer)
        out_w = scale
    else:
        fill = pal.bg_pill
        fg = pal.text_primary
        chev_col = pal.text_secondary
        border_col = pal.border_outer
        out_w = scale

    if show_focus:
        border_col = pal.focus_ring
        out_w = 2 * scale

    inset = int(1.5 * scale) if eff == "pressed" else 2
    r_px = max(4, radius * scale)
    _draw_smooth_rounded_box(
        img,
        (inset, inset, W - 1 - inset, H - 1 - inset),
        radius=r_px,
        fill=fill,
        outline=border_col,
        border_w=out_w,
    )
    draw = ImageDraw.Draw(img)
    if getattr(pal, "is_real_glass", False) and eff != "disabled" and pal.glass_edge_highlight:
        _draw_top_catchlight(draw, inset, inset, W - 1 - inset, r_px, pal.glass_edge_highlight, width=max(2, scale // 2))

    font_px = max(32, int(height * 0.42 * scale))
    font = load_ui_font(font_px, bold=False)
    pad_x = 12 * scale
    bbox = draw.textbbox((0, 0), label, font=font)
    th = bbox[3] - bbox[1]
    y_shift = 0.5 * scale if eff == "pressed" else 0.0
    draw.text((pad_x, (H - th) / 2.0 - bbox[1] * 0.45 + y_shift), label, font=font, fill=fg)

    cx = W - 16 * scale
    cy = H / 2.0 + y_shift
    cw = 4.5 * scale
    ch = 2.6 * scale
    pts = (
        [(cx - cw, cy + ch), (cx, cy - ch), (cx + cw, cy + ch)]
        if is_open
        else [(cx - cw, cy - ch), (cx, cy + ch), (cx + cw, cy - ch)]
    )
    draw.line(pts, fill=chev_col, width=max(4, int(round(1.6 * scale))), joint="curve")
    return finalize_for_surface(
        img.resize((w_log, h_log), Image.Resampling.BOX),
        surface_bg,
        palette=palette,
    )


def render_rounded_panel_bg(
    width: int,
    height: int,
    fill: str,
    border: str | None = None,
    radius: int = RADIUS_PANEL,
    surface_bg: str | None = None,
    palette: ThemePalette | None = None,
) -> Image.Image:
    """Render a 4x-supersampled BOX-downsampled rounded card/panel with specular rim on glass."""
    scale = 4
    W, H = width * scale, height * scale
    is_glass_fill = str(fill or "").strip().upper() in (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper())
    is_glass_surf = str(surface_bg or "").strip().upper() in (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper())
    is_light_panel = (
        palette.is_light
        if palette is not None
        else (
            str(surface_bg or "").strip().upper() == LIGHT_GLASS_KEY.upper()
            or str(fill or "").strip().upper() == LIGHT_GLASS_KEY.upper()
        )
    )
    is_real_glass = bool(getattr(palette, "is_real_glass", False)) if palette is not None else False
    if border and (is_glass_fill or is_glass_surf):
        if palette is not None and is_real_glass and palette.glass_edge_highlight:
            top_col = palette.glass_edge_highlight
        else:
            top_col = "#FFFFFF" if is_light_panel else blend_hex(border, "#FFFFFF", 0.24)
    else:
        top_col = ""
    cache_key = (
        int(width), int(height), str(fill), str(border), int(radius),
        str(surface_bg), bool(is_light_panel), str(top_col), bool(is_real_glass),
    )
    cached_im = _PANEL_BG_CACHE.get(cache_key)
    if cached_im is not None:
        return cached_im.copy()

    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    r_px = radius * scale

    if border and (is_glass_fill or is_glass_surf):
        if not is_glass_fill:
            _draw_smooth_rounded_box(img, (0, 0, W - 1, H - 1), radius=r_px, fill=fill)
        tr, tg, tb = parse_hex_rgb(top_col)
        br, bg_c, bb = parse_hex_rgb(border)

        mask = Image.new("L", (W, H), 0)
        mdraw = ImageDraw.Draw(mask)
        mdraw.rounded_rectangle([0, 0, W - 1, H - 1], radius=r_px, fill=255)
        bw = scale
        inner_r = max(1, r_px - bw)
        if W > bw * 2 and H > bw * 2:
            mdraw.rounded_rectangle([bw, bw, W - 1 - bw, H - 1 - bw], radius=inner_r, fill=0)

        strip = Image.new("RGBA", (1, H), (0, 0, 0, 0))
        denom = max(1, H - 1)
        px = strip.load()
        assert px is not None
        for yy in range(H):
            t = yy / denom
            px[0, yy] = (
                int(round(tr + (br - tr) * t)),
                int(round(tg + (bg_c - tg) * t)),
                int(round(tb + (bb - tb) * t)),
                255,
            )
        grad = strip.resize((W, H), Image.Resampling.NEAREST)
        img.paste(grad, (0, 0), mask)
    else:
        _draw_smooth_rounded_box(
            img,
            (0, 0, W - 1, H - 1),
            radius=r_px,
            fill=(0, 0, 0, 0) if is_glass_fill else fill,
            outline=border,
            border_w=scale if border else 0,
        )
    final = finalize_for_surface(img.resize((width, height), Image.Resampling.BOX), surface_bg, palette=palette)
    _cache_put(_PANEL_BG_CACHE, cache_key, final)
    return final.copy()
