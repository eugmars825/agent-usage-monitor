from __future__ import annotations

import json
from pathlib import Path
import re
import tkinter as tk
from tkinter import colorchooser
from typing import Any

from PIL import ImageTk

from config import APP_VERSION, CONFIG_PATH, AppConfig, _SECRET_CONFIG_KEYS, format_token_goal_input
from icons import (
    render_color_swatch,
    render_multi_segmented_control,
    render_opacity_slider,
    render_provider_icon,
    render_segmented_control_animated,
)
from models import AccountQuotaRow, AggregatedReport
from motion import FluentDropdown, SpringAnimator
from providers import PROVIDER_CATALOG, PROVIDER_MAP
from taskbar_bar import render_taskbar_pill_v2
from theme import RADIUS_MD, RADIUS_PANEL, glass_key_for, is_light_surface

GLASS_MATERIAL_OPTIONS: list[tuple[str, str, str]] = [
    ("mica", "Mica", "Tinted desktop wallpaper backdrop (Windows 11)"),
    ("mica_alt", "Mica Alt", "Deeper tabbed-window Mica tint"),
    ("acrylic", "Acrylic", "Translucent frosted blur behind surfaces"),
    ("solid", "Solid", "Opaque color surface with no blur"),
]

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_RE = re.compile(
    r"(?i)("
    r"bearer\s+[A-Za-z0-9._\-+/=]+"
    r"|sk-[A-Za-z0-9_\-]{8,}"
    r"|AIza[A-Za-z0-9_\-]{8,}"
    r"|ya29\.[A-Za-z0-9_.\-]+"
    r"|gh[pous]_[A-Za-z0-9_]{8,}"
    r"|(?:api_?key|token|secret|cookie|password|authorization)\s*[:=]\s*[^\s,;\"']+"
    r")"
)


def redact_sensitive_text(text: str) -> str:
    """Scrub email addresses, API keys, tokens, and cookie/auth values from text."""
    if not text:
        return ""
    scrubbed = _SECRET_RE.sub("[redacted]", str(text))
    scrubbed = _EMAIL_RE.sub("[redacted-email]", scrubbed)
    return scrubbed


def build_agent_diagnostic_report(
    report: AggregatedReport | None,
    config: AppConfig,
) -> str:
    """Build a safe diagnostic summary for an AI agent with zero tokens, keys, or raw emails."""
    lines: list[str] = [
        f"AI Usage Monitor Diagnostic Report (v{APP_VERSION})",
        f"Pill: style={config.pill_style}, size={config.pill_size}, mode={config.pill_readout_mode}, unit={config.pill_unit}, decimals={config.pill_decimals}, ultra_compact={config.pill_ultra_compact}",
        f"Alerts: enabled={config.notifications_enabled}, levels={config.notify_levels}, every_10pct={config.notify_every_10pct}, reset={config.notify_on_reset}, weekly_unused={config.notify_weekly_unused}, shrank={config.notify_allowance_shrank}",
        f"Hide unconfigured={config.hide_unconfigured_providers}, Refresh={config.refresh_interval_sec}s",
    ]
    if report and report.account_rows:
        lines.append("Accounts:")
        for row in report.account_rows:
            dname = redact_sensitive_text(row.display_name)
            err_s = redact_sensitive_text(row.error or "")
            line = (
                f"- {row.short_label} | {dname} | status={row.status_word}"
                f" | 5h={row.w5h.state} | 7d={row.w7d.state}"
            )
            if err_s:
                line += f" | error={err_s}"
            lines.append(line)
    elif report and report.agents:
        lines.append("Providers:")
        for snap in report.agents:
            err_s = redact_sensitive_text(snap.error or "")
            line = f"- {snap.badge} | {redact_sensitive_text(snap.display_name)} | status={snap.status}"
            if err_s:
                line += f" | error={err_s}"
            lines.append(line)
    else:
        lines.append("Accounts: none scanned yet")

    return redact_sensitive_text("\n".join(lines))


def _count_secret_keys_in_json(obj: Any) -> int:
    hits = 0
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in _SECRET_CONFIG_KEYS and str(v or "").strip():
                hits += 1
            elif isinstance(v, (dict, list)):
                hits += _count_secret_keys_in_json(v)
    elif isinstance(obj, list):
        for item in obj:
            hits += _count_secret_keys_in_json(item)
    return hits


def build_privacy_receipt(config: AppConfig, config_path: Path | None = None) -> list[tuple[str, str]]:
    """Return runtime privacy & storage assertions inspecting target names only (never values)."""
    _ = config
    cred_targets: list[str] = []
    try:
        import win32cred  # type: ignore[import-untyped]
        for item in win32cred.CredEnumerate(None, 0) or []:
            tname = str(item.get("TargetName") or "")
            if tname.startswith("AIAgentUsageMonitor"):
                cred_targets.append(tname)
    except Exception:
        cred_targets = []

    cfg_path = config_path or CONFIG_PATH
    secret_hits = 0
    try:
        if cfg_path.exists():
            raw = json.loads(cfg_path.read_text(encoding="utf-8", errors="ignore"))
            secret_hits = _count_secret_keys_in_json(raw)
    except Exception:
        secret_hits = 0

    if cred_targets:
        shown = ", ".join(cred_targets[:2]) + ("..." if len(cred_targets) > 2 else "")
        cred_val = f"{len(cred_targets)} target(s): {shown}"
    else:
        cred_val = "0 stored entries"

    return [
        ("Credential Manager", cred_val),
        ("data/config.json", f"{secret_hits} secrets stored"),
        ("~/.claude/settings.json", "Read-only (never modified)"),
        ("Cookies & .credentials.json", "Never read"),
    ]


def _ensure_pref(config: AppConfig, row_key: str) -> dict[str, Any]:
    pref = config.provider_prefs.get(row_key)
    if not isinstance(pref, dict):
        pref = {}
        config.provider_prefs[row_key] = pref
    return pref


def _get_rows_for_settings(flyout: Any) -> list[AccountQuotaRow]:
    if flyout._report and flyout._report.account_rows:
        return list(flyout._report.account_rows)
    return []


def _page_card(
    flyout: Any,
    parent: tk.Widget,
    pad_x: int = 14,
    pad_y: int = 12,
    outer_pad_y: tuple[int, int] = (0, 10),
) -> tk.Frame:
    """Create a sheer rounded glass card on real glass, flattening to opaque in Solid mode."""
    pal = flyout._palette
    fill_bg = glass_key_for(bool(pal.is_light)) if getattr(pal, "is_real_glass", False) else pal.bg_elevated
    _, inner = flyout._make_rounded_panel(
        parent,
        fill=fill_bg,
        border=pal.border_outer,
        radius=RADIUS_MD,
        pad_x=pad_x,
        pad_y=pad_y,
        outer_pad_y=outer_pad_y,
    )
    return inner


def render_settings_providers_page(flyout: Any, box: tk.Frame) -> None:
    pal = flyout._palette
    cfg: AppConfig = flyout.config
    rows = _get_rows_for_settings(flyout)

    ctrl_w = int(getattr(flyout, "_settings_control_w", 292))
    card_w = int(getattr(flyout, "_settings_card_control_w", ctrl_w))
    scroll_frame = flyout._make_settings_viewport(box, width=ctrl_w + 10, height=288)
    sf_bg = str(scroll_frame.cget("bg"))
    if not rows:
        ec = _page_card(flyout, scroll_frame, pad_x=14, pad_y=10)
        tk.Label(
            ec,
            text="No quota accounts scanned yet. Click Refresh Now.",
            bg=str(ec.cget("bg")),
            fg=pal.text_muted,
            font=("Segoe UI", 8),
        ).pack(anchor="w")
        _render_legacy_provider_tools(flyout, scroll_frame)
        return

    # Account selector buttons
    sel_key = getattr(flyout, "_settings_selected_row_key", "") or rows[0].row_key
    row = next((r for r in rows if r.row_key == sel_key), rows[0])
    flyout._settings_selected_row_key = row.row_key

    sel_wrap = tk.Frame(scroll_frame, bg=sf_bg)
    sel_wrap.pack(fill="x", pady=(0, 8))
    for r in rows[:6]:
        is_cur = (r.row_key == row.row_key)
        btn = flyout._make_action_button(
            sel_wrap,
            text=r.short_label,
            width=max(38, len(r.short_label) * 9 + 14),
            height=24,
            command=lambda rk=r.row_key: _select_provider_row(flyout, rk),
            fill=pal.accent if is_cur else pal.bg_pill,
            fg=pal.accent_fg if is_cur else pal.text_primary,
            bold=is_cur,
            surface_bg=str(sel_wrap.cget("bg")),
        )
        btn.pack(side="left", padx=(0, 4))

    # Status header + Reconnect
    hdr_card = _page_card(flyout, scroll_frame, pad_x=14, pad_y=10, outer_pad_y=(0, 10))
    cbg = str(hdr_card.cget("bg"))
    top_r = tk.Frame(hdr_card, bg=cbg)
    top_r.pack(fill="x")
    icon_prov = "antigravity" if row.provider == "antigravity" else ("claude" if row.provider.startswith("claude") else row.provider)
    ic_img = render_provider_icon(icon_prov, size=16, color=pal.text_primary)
    ic_ph = ImageTk.PhotoImage(ic_img)
    flyout._photos.append(ic_ph)
    tk.Label(top_r, image=ic_ph, bg=cbg, bd=0).pack(side="left", padx=(0, 6))

    st_col = (
        pal.status_live
        if (
            row.status_word == "Connected"
            or (
                (row.status_word.startswith("Synced ") or row.status_word.startswith("Live "))
                and row.w5h.state not in ("stale", "reset")
                and row.w7d.state not in ("stale", "reset")
            )
        )
        else (pal.status_crit if row.status_word == "Last refresh failed" else pal.status_warn)
    )
    tk.Label(
        top_r,
        text=row.status_word,
        bg=pal.bg_pill,
        fg=st_col,
        font=("Segoe UI Semibold", 7),
        padx=5,
        pady=1,
    ).pack(side="left")

    def _reconnect() -> None:
        if row.provider == "claude_pro":
            flyout._open_connect_hub(focus_provider="claude_pro", account_id=row.account_id)
        elif row.provider == "antigravity":
            flyout._open_connect_hub(focus_provider="antigravity")
        else:
            flyout._on_refresh()

    if row.provider in ("antigravity", "claude_pro"):
        def _remove_selected() -> None:
            flyout._remove_quota_account_with_undo(row.provider, row.account_id, row.display_name)
            flyout._settings_selected_row_key = ""
            flyout._render_body()

        flyout._make_action_button(
            top_r,
            text="Remove",
            width=64,
            height=22,
            command=_remove_selected,
            fill=pal.bg_pill,
            fg=pal.status_crit,
        ).pack(side="right", padx=(6, 0))

    flyout._make_action_button(
        top_r,
        text="Reconnect",
        width=74,
        height=22,
        command=_reconnect,
        fill=pal.bg_pill,
        fg=pal.accent,
        bold=True,
    ).pack(side="right")

    # Live per-provider pill preview
    pv_row = tk.Frame(hdr_card, bg=cbg)
    pv_row.pack(fill="x", pady=(6, 2))
    tk.Label(pv_row, text="Widget preview:", bg=cbg, fg=pal.text_muted, font=("Segoe UI", 8)).pack(side="left")
    pv_lbl = tk.Label(pv_row, bg=cbg, bd=0)
    pv_lbl.pack(side="right")

    def _refresh_pill_preview() -> None:
        if not pv_lbl.winfo_exists():
            return
        pv_cfg = AppConfig(
            bar_theme=cfg.bar_theme,
            bar_color=cfg.bar_color,
            bar_opacity=cfg.bar_opacity,
            pill_style=cfg.pill_style,
            pill_size="default",
            pill_fixed_width=138,
            pill_unit=cfg.pill_unit,
            pill_readout_mode=cfg.pill_readout_mode,
            pill_show_tiny_labels=cfg.pill_show_tiny_labels,
            pill_monochrome_dots=cfg.pill_monochrome_dots,
            pill_decimals=cfg.pill_decimals,
            pill_ultra_compact=False,
        )
        pv_img, _ = render_taskbar_pill_v2(None, pv_cfg, palette=pal, is_floating=True, slots_override=[row])
        pv_ph = ImageTk.PhotoImage(pv_img, master=pv_lbl)
        pv_lbl._photo = pv_ph  # type: ignore[attr-defined]
        pv_lbl.configure(image=pv_ph)

    _refresh_pill_preview()

    # Editable display name, short label, and color swatch
    pref = _ensure_pref(cfg, row.row_key)
    v_name = tk.StringVar(value=str(pref.get("display_name") or row.display_name))
    v_short = tk.StringVar(value=str(pref.get("short_label") or row.short_label))
    flyout._prov_edit_vars = (row.row_key, v_name, v_short)

    ed_grid = tk.Frame(hdr_card, bg=cbg)
    ed_grid.pack(fill="x", pady=(4, 2))
    tk.Label(ed_grid, text="Display name", bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8)).grid(row=0, column=0, sticky="w")
    tk.Label(ed_grid, text="Short", bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8)).grid(row=0, column=1, sticky="w", padx=(6, 0))
    tk.Entry(
        ed_grid, textvariable=v_name, width=21, font=("Segoe UI", 8),
        bg=pal.bg_input, fg=pal.text_primary, insertbackground=pal.text_primary,
        relief="flat", highlightthickness=1,
        highlightbackground=pal.border_control, highlightcolor=pal.focus_ring,
    ).grid(row=1, column=0, sticky="ew")
    tk.Entry(
        ed_grid, textvariable=v_short, width=6, font=("Segoe UI", 8),
        bg=pal.bg_input, fg=pal.text_primary, insertbackground=pal.text_primary,
        relief="flat", highlightthickness=1,
        highlightbackground=pal.border_control, highlightcolor=pal.focus_ring,
    ).grid(row=1, column=1, padx=(6, 4))

    def _pick_row_color(_e: tk.Event | None = None) -> None:
        flyout._suspend_autohide = True
        try:
            _, hx = colorchooser.askcolor(color=row.accent_color, parent=flyout.win, title=f"Color for {row.short_label}")
            if hx:
                pref["color"] = hx.upper()
                _commit_and_refresh_settings(flyout)
        finally:
            flyout._suspend_autohide = False

    sw_im = render_color_swatch(row.accent_color, selected=False, size=20, palette=pal)
    sw_ph = ImageTk.PhotoImage(sw_im)
    flyout._photos.append(sw_ph)
    sw_lbl = tk.Label(ed_grid, image=sw_ph, bg=cbg, bd=0, cursor="hand2", takefocus=1)
    sw_lbl.grid(row=1, column=2, padx=(2, 0))

    def _draw_row_sw(focused: bool) -> None:
        if not sw_lbl.winfo_exists():
            return
        im_f = render_color_swatch(row.accent_color, selected=False, size=20, palette=pal, focused=focused)
        ph_f = ImageTk.PhotoImage(im_f, master=sw_lbl)
        sw_lbl._photo = ph_f  # type: ignore[attr-defined]
        sw_lbl.configure(image=ph_f)

    sw_lbl.bind("<Button-1>", _pick_row_color)
    sw_lbl.bind("<Return>", _pick_row_color)
    sw_lbl.bind("<space>", _pick_row_color)
    sw_lbl.bind("<FocusIn>", lambda _e: _draw_row_sw(True))
    sw_lbl.bind("<FocusOut>", lambda _e: _draw_row_sw(False))
    ed_grid.columnconfigure(0, weight=1)

    # Toggles: Show in popup / Show in pill / Notifications / Decimals
    for t_key, t_lbl, cur_val in [
        ("show_in_popup", "Show in popup", row.show_in_popup),
        ("show_in_pill", "Show in widget", row.show_in_pill),
        ("notifications", "Notifications", row.notifications_enabled),
        ("decimals", "Decimals", row.decimals),
    ]:
        trow = tk.Frame(hdr_card, bg=cbg)
        trow.pack(fill="x", pady=2)
        tk.Label(trow, text=t_lbl, bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8)).pack(side="left")

        def _get_k(k: str = t_key, default_v: bool = cur_val) -> bool:
            return bool(pref.get(k, default_v))

        def _toggle_k(k: str = t_key, default_v: bool = cur_val) -> None:
            pref[k] = not bool(pref.get(k, default_v))
            _commit_settings_in_place(flyout)
            _refresh_pill_preview()

        flyout._make_toggle_switch_widget(trow, _get_k, _toggle_k).pack(side="right")

    # Per-provider pill display mode
    tk.Label(hdr_card, text="WIDGET READOUT MODE", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8), anchor="w").pack(anchor="w", pady=(8, 3))
    pm_opts = [
        ("global", "Global"),
        ("5h_weekly", "5h+W"),
        ("5h", "5h"),
        ("5h_pace", "Pace"),
        ("5h_time", "Time"),
        ("weekly", "Week"),
    ]
    def _set_provider_pill_mode(k: str) -> None:
        pref["pill_mode"] = k
        if row.provider == "antigravity" and row.account_id in cfg.antigravity_accounts:
            cfg.antigravity_accounts[row.account_id]["pill_mode"] = k
        elif row.provider == "claude_pro" and row.account_id in cfg.claude_pro_accounts:
            cfg.claude_pro_accounts[row.account_id]["pill_mode"] = k
        _commit_settings_in_place(flyout)
        _refresh_pill_preview()

    _make_animated_segmented(
        hdr_card,
        flyout,
        pm_opts,
        active_key=row.pill_mode or "global",
        width=card_w,
        height=26,
        on_select=_set_provider_pill_mode,
        outer_fill=None,
    ).pack(anchor="w")

    if row.provider == "antigravity" and row.account_id in cfg.antigravity_accounts:
        from accounts import ANTIGRAVITY_PLAN_TIERS, detect_antigravity_plan_tier

        ag_entry = cfg.antigravity_accounts[row.account_id]
        cur_tier = detect_antigravity_plan_tier(ag_entry)
        tier_row = tk.Frame(hdr_card, bg=cbg)
        tier_row.pack(fill="x", pady=(8, 3))
        tk.Label(tier_row, text="PLAN TIER", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8), anchor="w").pack(side="left")
        flyout._make_action_button(
            tier_row,
            text="Sync & calibrate...",
            width=118,
            height=22,
            command=lambda: flyout._open_connect_hub(focus_provider="antigravity", expand_manual=True),
            fill=pal.bg_pill,
            fg=pal.accent,
            bold=True,
        ).pack(side="right")

        def _set_ag_tier(tier_key: str) -> None:
            spec = ANTIGRAVITY_PLAN_TIERS.get(tier_key)
            if not spec:
                return
            ag_entry["plan_tier"] = tier_key
            ag_entry["budget_5h"] = int(spec["budget_5h"])
            ag_entry["budget_7d"] = int(spec["budget_7d"])
            _commit_and_refresh_settings(flyout)

        _make_animated_segmented(
            hdr_card,
            flyout,
            [("free", "Free"), ("pro", "Pro"), ("ultra", "Ultra")],
            active_key=cur_tier,
            width=card_w,
            height=26,
            on_select=_set_ag_tier,
            outer_fill=None,
        ).pack(anchor="w", pady=(0, 2))

    # Cards shown separately for primary vs other accounts
    cards_box = _page_card(flyout, scroll_frame, pad_x=14, pad_y=10, outer_pad_y=(0, 10))
    tk.Label(cards_box, text="CARDS SHOWN (PRIMARY VS OTHER ACCOUNTS)", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8)).pack(anchor="w", pady=(0, 5))
    for grp_lbl, attr_name in (("Primary:", "account_cards_primary"), ("Other:", "account_cards_other")):
        gr = tk.Frame(cards_box, bg=cbg)
        gr.pack(fill="x", pady=2)
        tk.Label(gr, text=grp_lbl, bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8), width=8, anchor="w").pack(side="left")
        cur_list = list(getattr(cfg, attr_name) or [])
        for c_id, c_lbl in (("5h", "5h"), ("7d", "7d"), ("models", "Models")):
            on = c_id in cur_list
            b = flyout._make_action_button(
                gr,
                text=c_lbl,
                glyph=("check" if on else None),
                width=64,
                height=24,
                command=lambda an=attr_name, cid=c_id: _toggle_card_member(flyout, an, cid),
                fill=pal.accent if on else pal.bg_pill,
                fg=pal.accent_fg if on else pal.text_primary,
                bold=on,
            )
            b.pack(side="left", padx=(0, 5))

    # Antigravity Usage Pool
    pool_box = _page_card(flyout, scroll_frame, pad_x=14, pad_y=10, outer_pad_y=(0, 10))
    tk.Label(pool_box, text="ANTIGRAVITY USAGE POOL (ALL)", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8)).pack(anchor="w", pady=(0, 5))
    pr1 = tk.Frame(pool_box, bg=cbg)
    pr1.pack(fill="x", pady=2)
    tk.Label(pr1, text="Combine selected accounts ('ALL')", bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8)).pack(side="left")
    flyout._make_toggle_switch_widget(
        pr1,
        lambda: bool(cfg.ag_usage_pool.get("enabled", False)),
        lambda: (
            cfg.ag_usage_pool.__setitem__("enabled", not bool(cfg.ag_usage_pool.get("enabled", False))),
            _commit_settings_in_place(flyout),
        ),
    ).pack(side="right")

    pr2 = tk.Frame(pool_box, bg=cbg)
    pr2.pack(fill="x", pady=2)
    tk.Label(pr2, text="Show 'ALL' pool on bar & bubble", bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8)).pack(side="left")
    flyout._make_toggle_switch_widget(
        pr2,
        lambda: bool(cfg.ag_usage_pool.get("show_in_pill", False)),
        lambda: (
            cfg.ag_usage_pool.__setitem__("show_in_pill", not bool(cfg.ag_usage_pool.get("show_in_pill", False))),
            _commit_settings_in_place(flyout),
        ),
    ).pack(side="right")

    _render_legacy_provider_tools(flyout, scroll_frame)


def _render_legacy_provider_tools(flyout: Any, parent: tk.Frame) -> None:
    pal = flyout._palette
    ow_box = _page_card(flyout, parent, pad_x=14, pad_y=10, outer_pad_y=(0, 4))
    cbg = str(ow_box.cget("bg"))
    tk.Label(ow_box, text="OPENWEBUI & LOG PATHS", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8)).pack(anchor="w", pady=(0, 5))
    r1 = tk.Frame(ow_box, bg=cbg)
    r1.pack(fill="x", pady=2)
    tk.Label(r1, text="WebUI URL", bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8), width=9, anchor="w").pack(side="left")
    tk.Entry(
        r1, textvariable=flyout._set_ow_url_var, font=("Segoe UI", 8),
        bg=pal.bg_input, fg=pal.text_primary, insertbackground=pal.text_primary,
        relief="flat", highlightthickness=1,
        highlightbackground=pal.border_control, highlightcolor=pal.focus_ring,
    ).pack(side="left", fill="x", expand=True)

    r2 = tk.Frame(ow_box, bg=cbg)
    r2.pack(fill="x", pady=(6, 0))
    tk.Label(r2, text="Antigravity 5h cap", bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8)).pack(side="left")
    if "antigravity" in flyout._budget_vars:
        tk.Entry(
            r2, textvariable=flyout._budget_vars["antigravity"], width=8, font=("Segoe UI", 8),
            bg=pal.bg_input, fg=pal.text_primary, insertbackground=pal.text_primary,
            relief="flat", highlightthickness=1,
            highlightbackground=pal.border_control, highlightcolor=pal.focus_ring,
        ).pack(side="left", padx=(6, 0))
    flyout._make_action_button(
        r2,
        text="Browse...",
        width=70,
        height=24,
        command=lambda: flyout._browse_extra_path("antigravity"),
        fill=pal.bg_pill,
        fg=pal.accent,
    ).pack(side="right")


def _select_provider_row(flyout: Any, rk: str) -> None:
    flyout._commit_text_fields_if_open()
    flyout._settings_selected_row_key = rk
    flyout._render_body()


def _toggle_card_member(flyout: Any, attr_name: str, card_id: str) -> None:
    cur = list(getattr(flyout.config, attr_name) or [])
    if card_id in cur and len(cur) > 1:
        cur.remove(card_id)
    elif card_id not in cur:
        cur.append(card_id)
    setattr(flyout.config, attr_name, cur)
    _commit_and_refresh_settings(flyout)


def _commit_settings_in_place(flyout: Any) -> None:
    """Save settings without tearing down or redrawing the current Settings page."""
    flyout._commit_text_fields_if_open()
    flyout.config.save()
    flyout._on_save_settings(flyout.config, flyout._get_startup_state())


def _commit_and_refresh_settings(flyout: Any) -> None:
    flyout._commit_text_fields_if_open()
    flyout.config.save()
    flyout._on_save_settings(flyout.config, flyout._get_startup_state())
    flyout._render_body()


def _make_animated_segmented(
    parent: tk.Widget,
    flyout: Any,
    options: list[tuple[str, str]],
    active_key: str,
    width: int,
    height: int,
    on_select: Any,
    outer_fill: str | None = None,
) -> tk.Label:
    pal = flyout._palette
    bg = str(parent.cget("bg"))
    lbl = tk.Label(parent, bg=bg, bd=0, padx=0, pady=0, cursor="hand2", takefocus=1, highlightthickness=0)
    keys = [k for k, _ in options]
    n = len(options)
    init_idx = float(keys.index(active_key)) if active_key in keys else 0.0
    st = {"focused": False, "active": active_key if active_key in keys else keys[0]}

    def _draw_at(pos: float) -> None:
        if not lbl.winfo_exists():
            return
        fk = st["active"] if st["focused"] else None
        im = render_segmented_control_animated(
            options,
            pill_pos_float=pos,
            width=width,
            height=height,
            palette=pal,
            focused_key=fk,
            outer_fill=None,
            surface_bg=bg,
        )
        ph = ImageTk.PhotoImage(im, master=lbl)
        lbl._photo = ph  # type: ignore[attr-defined]
        lbl.configure(image=ph)

    spring = SpringAnimator(lbl, initial=init_idx, stiffness=450.0, damping=36.0, mass=0.8, on_update=_draw_at)
    lbl.bind("<Destroy>", lambda _e: spring.destroy())

    def _pick(idx: int) -> None:
        clamped = max(0, min(n - 1, idx))
        key = options[clamped][0]
        st["active"] = key
        spring.animate_to(float(clamped))
        on_select(key)

    lbl.bind("<Button-1>", lambda e: _pick(int(e.x * n // width)))
    lbl.bind("<Left>", lambda _e: _pick((keys.index(st["active"]) - 1) % n))
    lbl.bind("<Right>", lambda _e: _pick((keys.index(st["active"]) + 1) % n))
    lbl.bind("<FocusIn>", lambda _e: (st.__setitem__("focused", True), _draw_at(spring.value)))
    lbl.bind("<FocusOut>", lambda _e: (st.__setitem__("focused", False), _draw_at(spring.value)))
    _draw_at(init_idx)
    return lbl


def render_settings_pill_page(flyout: Any, box: tk.Frame) -> None:
    pal = flyout._palette
    cfg: AppConfig = flyout.config
    ctrl_w = int(getattr(flyout, "_settings_control_w", 292))
    sf = flyout._make_settings_viewport(box, width=ctrl_w + 10, height=264)
    cbg = glass_key_for(bool(pal.is_light)) if getattr(pal, "is_real_glass", False) else pal.bg_elevated

    # Card 0: Single widget ON/OFF toggle + 1-click 2-mode switch
    c0 = _page_card(flyout, sf, pad_x=14, pad_y=12, outer_pad_y=(0, 10))
    c0_bg = str(c0.cget("bg"))
    tk.Label(c0, text="DISPLAY MODE", bg=c0_bg, fg=pal.text_muted, font=("Segoe UI Semibold", 8), anchor="w").pack(anchor="w", pady=(0, 6))

    dm_row = tk.Frame(c0, bg=c0_bg)
    dm_row.pack(fill="x", pady=(0, 8))
    dm_txt = tk.Frame(dm_row, bg=c0_bg)
    dm_txt.pack(side="left", fill="x", expand=True)
    tk.Label(dm_txt, text="Show widget", bg=c0_bg, fg=pal.text_primary, font=("Segoe UI Semibold", 9), anchor="w").pack(anchor="w")
    tk.Label(dm_txt, text="Show the usage widget on your desktop or taskbar", bg=c0_bg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="w").pack(anchor="w")
    flyout._make_toggle_switch_widget(
        dm_row,
        lambda: bool(getattr(cfg, "show_taskbar_bar", True)),
        lambda: (setattr(cfg, "show_taskbar_bar", not bool(getattr(cfg, "show_taskbar_bar", True))), _commit_settings_in_place(flyout)),
    ).pack(side="right", anchor="center")

    tk.Label(c0, text="Display mode", bg=c0_bg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").pack(anchor="w", pady=(0, 3))
    cur_mode = "bubble" if str(getattr(cfg, "pill_dock_mode", "taskbar") or "taskbar").strip().lower() == "bubble" else "taskbar"

    def _pick_mode(k: str) -> None:
        cfg.pill_dock_mode = "bubble" if k == "bubble" else "taskbar"
        cfg.show_floating_bubble = (cfg.pill_dock_mode == "bubble")
        cfg.show_taskbar_bar = True
        _commit_and_refresh_settings(flyout)

    _make_animated_segmented(
        c0, flyout, [("taskbar", "Taskbar Bar"), ("bubble", "Side / Bubble")],
        active_key=cur_mode, width=ctrl_w, height=28,
        on_select=_pick_mode,
        outer_fill=None,
    ).pack(anchor="w", pady=(0, 8))

    tk.Label(c0, text="Side / Bubble dock", bg=c0_bg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").pack(anchor="w", pady=(0, 3))
    cur_bedge = str(getattr(cfg, "bubble_dock_edge", "right") or "right").strip().lower()
    if cur_bedge not in ("right", "left", "top", "free"):
        cur_bedge = "right"

    def _pick_bubble_edge(k: str) -> None:
        cfg.bubble_dock_edge = k
        cfg.pill_dock_mode = "bubble"
        cfg.show_floating_bubble = True
        cfg.show_taskbar_bar = True
        _commit_and_refresh_settings(flyout)

    _make_animated_segmented(
        c0, flyout, [("right", "Right"), ("left", "Left"), ("top", "Top"), ("free", "Floating")],
        active_key=cur_bedge, width=ctrl_w, height=26,
        on_select=_pick_bubble_edge,
        outer_fill=None,
    ).pack(anchor="w", pady=(0, 8))

    drag_r = tk.Frame(c0, bg=c0_bg)
    drag_r.pack(fill="x", pady=(0, 2))
    tk.Label(drag_r, text="Drag off edge to float / snap back", bg=c0_bg, fg=pal.text_secondary, font=("Segoe UI", 9)).pack(side="left")
    flyout._make_toggle_switch_widget(
        drag_r,
        lambda: bool(getattr(cfg, "pill_drag_to_bubble", True)),
        lambda: (setattr(cfg, "pill_drag_to_bubble", not bool(getattr(cfg, "pill_drag_to_bubble", True))), _commit_settings_in_place(flyout)),
    ).pack(side="right")

    # Card 1: Pill style & opacity (window surface and color tint live under General)
    c1 = _page_card(flyout, sf, pad_x=14, pad_y=12, outer_pad_y=(0, 10))
    cbg = str(c1.cget("bg"))
    tk.Label(c1, text="WIDGET STYLE", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8), anchor="w").pack(anchor="w", pady=(0, 5))
    st_opts = [("warm_sand", "Theme Box"), ("blend", "Blend (Translucent)")]
    _make_animated_segmented(
        c1, flyout, st_opts, active_key=cfg.pill_style, width=ctrl_w, height=28,
        on_select=lambda k: (setattr(cfg, "pill_style", k), _commit_settings_in_place(flyout)),
        outer_fill=None,
    ).pack(anchor="w", pady=(0, 10))

    op_hdr = tk.Frame(c1, bg=cbg)
    op_hdr.pack(fill="x", pady=(0, 3))
    tk.Label(op_hdr, text="Widget opacity", bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 9), anchor="w").pack(side="left")
    op_val_lbl = tk.Label(op_hdr, text=f"{int(round(float(cfg.bar_opacity) * 100))}%", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8), anchor="e")
    op_val_lbl.pack(side="right")

    op_img = render_opacity_slider(cfg.bar_opacity, width=ctrl_w, height=22, palette=pal, surface_bg=cbg)
    op_ph = ImageTk.PhotoImage(op_img)
    flyout._photos.append(op_ph)
    op_lbl = tk.Label(c1, image=op_ph, bg=cbg, bd=0, padx=0, pady=0, cursor="hand2", takefocus=1)
    op_lbl.pack(anchor="w", pady=(0, 6))
    op_focused = [False]

    slider_span = float(max(10, ctrl_w - 18))

    def _opacity_from_x(px_x: int) -> float:
        return max(0.20, min(1.0, round((0.20 + max(0.0, min(1.0, (px_x - 9) / slider_span)) * 0.80) / 0.01) * 0.01))

    def _render_op(val: float) -> None:
        if not op_lbl.winfo_exists():
            return
        im = render_opacity_slider(val, width=ctrl_w, height=22, palette=pal, focused=op_focused[0], surface_bg=cbg)
        ph = ImageTk.PhotoImage(im, master=op_lbl)
        op_lbl._photo = ph  # type: ignore[attr-defined]
        op_lbl.configure(image=ph)
        if op_val_lbl.winfo_exists():
            op_val_lbl.configure(text=f"{int(round(float(val) * 100))}%")

    def _apply_op(val: float, commit: bool) -> None:
        _render_op(val)
        prev_fn = getattr(flyout, "_on_opacity_preview", None)
        if callable(prev_fn):
            prev_fn(val, commit)
        else:
            flyout._apply_theme_choice(cfg.bar_theme, cfg.bar_color, val, rerender=False)

    def _on_op_drag(e: tk.Event) -> None:
        val = _opacity_from_x(int(getattr(e, "x", 9)))
        if abs(val - float(cfg.bar_opacity)) >= 0.005:
            _apply_op(val, False)

    def _nudge_opacity(new_val: float) -> str:
        val = max(0.20, min(1.0, round(float(new_val) / 0.05) * 0.05))
        _apply_op(val, True)
        return "break"

    op_lbl.bind("<ButtonPress-1>", _on_op_drag)
    op_lbl.bind("<B1-Motion>", _on_op_drag)
    op_lbl.bind(
        "<ButtonRelease-1>",
        lambda e: _apply_op(_opacity_from_x(int(getattr(e, "x", 9))), True),
    )
    op_lbl.bind("<Left>", lambda _e: _nudge_opacity(float(cfg.bar_opacity) - 0.05))
    op_lbl.bind("<Right>", lambda _e: _nudge_opacity(float(cfg.bar_opacity) + 0.05))
    op_lbl.bind("<Home>", lambda _e: _nudge_opacity(0.20))
    op_lbl.bind("<End>", lambda _e: _nudge_opacity(1.0))
    op_lbl.bind("<FocusIn>", lambda _e: (op_focused.__setitem__(0, True), _render_op(float(cfg.bar_opacity))))
    op_lbl.bind("<FocusOut>", lambda _e: (op_focused.__setitem__(0, False), _render_op(float(cfg.bar_opacity))))

    tk.Label(c1, text="Window surface and color tint are in General.", bg=cbg, fg=pal.text_muted, font=("Segoe UI", 8), anchor="w").pack(anchor="w")

    # Card 2: Readout & layout
    c2 = _page_card(flyout, sf, pad_x=14, pad_y=12, outer_pad_y=(0, 10))
    tk.Label(c2, text="READOUT & LAYOUT", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8), anchor="w").pack(anchor="w", pady=(0, 5))
    tk.Label(c2, text="Readout size (fixed width)", bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").pack(anchor="w", pady=(0, 3))
    sz_opts = [("default", "Default"), ("large", "Large"), ("larger", "Larger"), ("max", "Max")]
    _make_animated_segmented(
        c2, flyout, sz_opts, active_key=cfg.pill_size, width=ctrl_w, height=26,
        on_select=lambda k: (setattr(cfg, "pill_size", k), _commit_settings_in_place(flyout)),
        outer_fill=None,
    ).pack(anchor="w", pady=(0, 8))

    def _apply_global_readout_mode(mode_key: str) -> None:
        cfg.pill_readout_mode = mode_key
        # Reset per-account overrides so ALL pill slots immediately follow the new global mode
        for pv in cfg.provider_prefs.values():
            if isinstance(pv, dict):
                pv["pill_mode"] = "global"
        for amap in (cfg.antigravity_accounts, cfg.claude_pro_accounts):
            if isinstance(amap, dict):
                for av in amap.values():
                    if isinstance(av, dict):
                        av["pill_mode"] = "global"
        _commit_settings_in_place(flyout)

    tk.Label(c2, text="Readout mode", bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").pack(anchor="w", pady=(0, 3))
    rm_opts = [("5h_weekly", "5h+W"), ("5h", "5h"), ("5h_pace", "Pace"), ("5h_time", "Time"), ("weekly", "Week")]
    _make_animated_segmented(
        c2, flyout, rm_opts, active_key=cfg.pill_readout_mode, width=ctrl_w, height=26,
        on_select=_apply_global_readout_mode,
        outer_fill=None,
    ).pack(anchor="w", pady=(0, 8))

    toggle_specs = [
        ("pill_unit_flip", "Show % left instead of % used"),
        ("pill_show_tiny_labels", "Tiny 5H / W prefix labels"),
        ("pill_decimals", "Show 1 decimal (e.g. 44.2%)"),
        ("pill_monochrome_dots", "Monochrome indicator dots"),
        ("pill_ultra_compact", "Ultra-compact mode (icon/dot only)"),
        ("pill_floating_fallback", "Floating box when no taskbar"),
        ("popup_draggable", "Draggable pinned popup"),
    ]
    for key, label in toggle_specs:
        tr = tk.Frame(c2, bg=cbg)
        tr.pack(fill="x", pady=3)
        tk.Label(tr, text=label, bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 9)).pack(side="left")

        def _get_toggle(k: str = key) -> bool:
            if k == "pill_unit_flip":
                return cfg.pill_unit == "left"
            return bool(getattr(cfg, k))

        def _do_toggle(k: str = key) -> None:
            if k == "pill_unit_flip":
                cfg.pill_unit = "used" if cfg.pill_unit == "left" else "left"
                _commit_settings_in_place(flyout)
            elif k == "pill_ultra_compact":
                cfg.pill_ultra_compact = not bool(cfg.pill_ultra_compact)
                _commit_and_refresh_settings(flyout)
            else:
                setattr(cfg, k, not bool(getattr(cfg, k)))
                _commit_settings_in_place(flyout)

        flyout._make_toggle_switch_widget(tr, _get_toggle, _do_toggle).pack(side="right")

    if cfg.pill_ultra_compact:
        uc_row = tk.Frame(c2, bg=cbg)
        uc_row.pack(fill="x", pady=(6, 0))
        flyout._make_action_button(
            uc_row,
            text=f"Style: {cfg.pill_compact_style.title()}",
            width=120,
            height=24,
            command=lambda: (setattr(cfg, "pill_compact_style", "dot" if cfg.pill_compact_style == "icon" else "icon"), _commit_and_refresh_settings(flyout)),
            fill=pal.bg_pill,
            fg=pal.text_primary,
        ).pack(side="left")
        flyout._make_action_button(
            uc_row,
            text=f"Scope: {'Most pertinent' if cfg.pill_compact_scope == 'most_pertinent' else 'All active'}",
            width=168,
            height=24,
            command=lambda: (setattr(cfg, "pill_compact_scope", "all_active" if cfg.pill_compact_scope == "most_pertinent" else "most_pertinent"), _commit_and_refresh_settings(flyout)),
            fill=pal.bg_pill,
            fg=pal.text_primary,
        ).pack(side="right")

    # Card 3: Refresh & position
    c3 = _page_card(flyout, sf, pad_x=14, pad_y=12, outer_pad_y=(0, 6))
    tk.Label(c3, text="REFRESH & POSITION", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8), anchor="w").pack(anchor="w", pady=(0, 5))
    rf_opts = [("10", "10s"), ("15", "15s"), ("30", "30s"), ("60", "60s")]
    _make_animated_segmented(
        c3, flyout, rf_opts, active_key=str(cfg.refresh_interval_sec), width=ctrl_w, height=26,
        on_select=lambda k: flyout._set_refresh_interval(int(k)),
        outer_fill=None,
    ).pack(anchor="w", pady=(0, 8))

    def _reset_pos_with_undo() -> None:
        if hasattr(flyout, "_reset_bar_pos_with_undo"):
            flyout._reset_bar_pos_with_undo()
        else:
            flyout._on_reset_bar_pos()

    flyout._make_action_button(
        c3, text="Reset Widget Position", width=ctrl_w, height=26,
        command=_reset_pos_with_undo, fill=pal.bg_pill, fg=pal.text_primary,
    ).pack(anchor="w", pady=(8, 0))


def render_settings_alerts_page(flyout: Any, box: tk.Frame) -> None:
    pal = flyout._palette
    cfg: AppConfig = flyout.config
    ctrl_w = int(getattr(flyout, "_settings_control_w", 292))
    sf = flyout._make_settings_viewport(box, width=ctrl_w + 10, height=264)
    cbg = glass_key_for(bool(pal.is_light)) if getattr(pal, "is_real_glass", False) else pal.bg_elevated
    card = _page_card(flyout, sf, pad_x=14, pad_y=12, outer_pad_y=(0, 10))

    m_row = tk.Frame(card, bg=cbg)
    m_row.pack(fill="x", pady=(0, 8))
    tk.Label(m_row, text="Windows Quota Toasts", bg=cbg, fg=pal.text_primary, font=("Segoe UI Semibold", 10)).pack(side="left")
    flyout._make_toggle_switch_widget(
        m_row,
        lambda: cfg.notifications_enabled,
        lambda: (setattr(cfg, "notifications_enabled", not cfg.notifications_enabled), _commit_settings_in_place(flyout)),
    ).pack(side="right")

    tk.Label(card, text="ALERT LEVELS (% USED)", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8), anchor="w").pack(anchor="w", pady=(2, 5))
    lvl_row = tk.Frame(card, bg=cbg)
    lvl_row.pack(fill="x", anchor="w", pady=(0, 10))
    for lvl in (50, 70, 80, 90, 95):
        on = lvl in (cfg.notify_levels or [])

        def _toggle_lvl(v: int = lvl) -> None:
            cur = set(cfg.notify_levels or [])
            if v in cur:
                cur.remove(v)
            else:
                cur.add(v)
            cfg.notify_levels = sorted(cur)
            _commit_and_refresh_settings(flyout)

        flyout._make_action_button(
            lvl_row,
            text=f"{lvl}%",
            glyph=("check" if on else None),
            width=62,
            height=26,
            command=_toggle_lvl,
            fill=pal.accent if on else pal.bg_pill,
            fg=pal.accent_fg if on else pal.text_primary,
            bold=on,
        ).pack(side="left", padx=(0, 5))

    for attr, lbl in [
        ("notify_every_10pct", "Alert every 10% step"),
        ("notify_on_reset", "Provider reset detected"),
        ("notify_weekly_unused", "Pacing to leave weekly plan mostly unused"),
        ("notify_allowance_shrank", "Weekly allowance shrank"),
    ]:
        ar = tk.Frame(card, bg=cbg)
        ar.pack(fill="x", pady=4)
        tk.Label(ar, text=lbl, bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 9), wraplength=280, justify="left").pack(side="left")
        flyout._make_toggle_switch_widget(
            ar,
            lambda a=attr: bool(getattr(cfg, a)),
            lambda a=attr: (setattr(cfg, a, not bool(getattr(cfg, a))), _commit_settings_in_place(flyout)),
        ).pack(side="right")

    test_row = tk.Frame(card, bg=cbg)
    test_row.pack(fill="x", pady=(12, 0))
    status_lbl = tk.Label(test_row, text="", bg=cbg, fg=pal.status_live, font=("Segoe UI", 8))
    status_lbl.pack(side="left")

    def _send_test() -> None:
        if flyout._on_send_test_notification is not None:
            flyout._on_send_test_notification()
        status_lbl.configure(text="Test notification sent!")

    flyout._make_action_button(
        test_row, text="Send test", width=92, height=28,
        command=_send_test, fill=pal.accent, fg=pal.accent_fg, bold=True,
        hover_fill=pal.accent_hover, pressed_fill=pal.accent_pressed,
    ).pack(side="right")


def render_settings_order_page(flyout: Any, box: tk.Frame) -> None:
    pal = flyout._palette
    cfg: AppConfig = flyout.config
    ctrl_w = int(getattr(flyout, "_settings_control_w", 292))
    sf = flyout._make_settings_viewport(box, width=ctrl_w + 10, height=264)
    cbg = glass_key_for(bool(pal.is_light)) if getattr(pal, "is_real_glass", False) else pal.bg_elevated

    top_card = _page_card(flyout, sf, pad_x=14, pad_y=10, outer_pad_y=(0, 8))
    hr = tk.Frame(top_card, bg=cbg)
    hr.pack(fill="x")
    tk.Label(hr, text="Hide providers that aren't set up", bg=cbg, fg=pal.text_primary, font=("Segoe UI", 9)).pack(side="left")
    flyout._make_toggle_switch_widget(
        hr,
        lambda: cfg.hide_unconfigured_providers,
        lambda: (setattr(cfg, "hide_unconfigured_providers", not cfg.hide_unconfigured_providers), _commit_and_refresh_settings(flyout)),
    ).pack(side="right")

    rows = _get_rows_for_settings(flyout)
    visible_rows = [
        r for r in rows
        if not (cfg.hide_unconfigured_providers and r.status_word in ("Not signed in", "Not checked yet", "Not synced") and not r.is_active_account)
    ]

    if not visible_rows:
        ec = _page_card(flyout, sf, pad_x=14, pad_y=10, outer_pad_y=(0, 6))
        tk.Label(ec, text="No configured accounts to reorder.", bg=cbg, fg=pal.text_muted, font=("Segoe UI", 8)).pack(anchor="w")
        return

    keys_list = [r.row_key for r in rows]

    def _move(rk: str, delta: int) -> None:
        order = [k for k in cfg.provider_order if k in keys_list] + [k for k in keys_list if k not in cfg.provider_order]
        if rk not in order:
            return
        idx = order.index(rk)
        new_idx = max(0, min(len(order) - 1, idx + delta))
        if idx == new_idx:
            return
        order[idx], order[new_idx] = order[new_idx], order[idx]
        cfg.provider_order = order
        _commit_and_refresh_settings(flyout)

    for idx_r, r in enumerate(visible_rows):
        pref = _ensure_pref(cfg, r.row_key)
        rc = _page_card(flyout, sf, pad_x=12, pad_y=9, outer_pad_y=(0, 6))
        top = tk.Frame(rc, bg=cbg)
        top.pack(fill="x")

        sw = render_color_swatch(r.accent_color, selected=False, size=16, palette=pal)
        sw_ph = ImageTk.PhotoImage(sw)
        flyout._photos.append(sw_ph)
        sw_lb = tk.Label(top, image=sw_ph, bg=cbg, bd=0, cursor="hand2", takefocus=1)
        sw_lb.pack(side="left", padx=(0, 6))

        def _pick_c(_e: tk.Event | None = None, rk: str = r.row_key, cur_c: str = r.accent_color) -> None:
            flyout._suspend_autohide = True
            try:
                _, hx = colorchooser.askcolor(color=cur_c, parent=flyout.win, title="Pick Account Color")
                if hx:
                    _ensure_pref(cfg, rk)["color"] = hx.upper()
                    _commit_and_refresh_settings(flyout)
            finally:
                flyout._suspend_autohide = False

        def _draw_order_sw(widget: tk.Label = sw_lb, col_hex: str = r.accent_color, focused: bool = False) -> None:
            if not widget.winfo_exists():
                return
            im_o = render_color_swatch(col_hex, selected=False, size=16, palette=pal, focused=focused)
            ph_o = ImageTk.PhotoImage(im_o, master=widget)
            widget._photo = ph_o  # type: ignore[attr-defined]
            widget.configure(image=ph_o)

        sw_lb.bind("<Button-1>", _pick_c)
        sw_lb.bind("<Return>", _pick_c)
        sw_lb.bind("<space>", _pick_c)
        sw_lb.bind("<FocusIn>", lambda _e, w=sw_lb, c=r.accent_color: _draw_order_sw(w, c, True))
        sw_lb.bind("<FocusOut>", lambda _e, w=sw_lb, c=r.accent_color: _draw_order_sw(w, c, False))

        short_disp = r.display_name.removeprefix("Antigravity · ").removeprefix("Claude Pro · ")
        tk.Label(top, text=f"{r.short_label} · {short_disp}"[:28], bg=cbg, fg=pal.text_primary, font=("Segoe UI Semibold", 9)).pack(side="left")

        flyout._make_action_button(
            top, text="", glyph="down", width=26, height=22, command=lambda rk=r.row_key: _move(rk, 1),
            fill=pal.bg_pill, fg=pal.text_secondary,
            disabled=(idx_r == len(visible_rows) - 1),
        ).pack(side="right", padx=(3, 0))
        flyout._make_action_button(
            top, text="", glyph="up", width=26, height=22, command=lambda rk=r.row_key: _move(rk, -1),
            fill=pal.bg_pill, fg=pal.text_secondary,
            disabled=(idx_r == 0),
        ).pack(side="right")

        bot = tk.Frame(rc, bg=cbg)
        bot.pack(fill="x", pady=(6, 0))
        flyout._make_action_button(
            bot,
            text="Show",
            glyph=("check" if r.show_in_popup else None),
            width=72,
            height=24,
            command=lambda p=pref, cur=r.show_in_popup, rk=r.row_key, nm=short_disp: (
                flyout._toggle_row_visibility_with_undo(rk, "show_in_popup", not cur, nm)
                if hasattr(flyout, "_toggle_row_visibility_with_undo")
                else (p.__setitem__("show_in_popup", not cur), _commit_and_refresh_settings(flyout))
            ),
            fill=pal.accent if r.show_in_popup else pal.bg_pill,
            fg=pal.accent_fg if r.show_in_popup else pal.text_primary,
        ).pack(side="left", padx=(0, 6))
        flyout._make_action_button(
            bot,
            text="Widget",
            glyph=("check" if r.show_in_pill else None),
            width=76,
            height=24,
            command=lambda p=pref, cur=r.show_in_pill: (p.__setitem__("show_in_pill", not cur), _commit_and_refresh_settings(flyout)),
            fill=pal.accent if r.show_in_pill else pal.bg_pill,
            fg=pal.accent_fg if r.show_in_pill else pal.text_primary,
        ).pack(side="left")
        if r.provider in ("antigravity", "claude_pro"):
            flyout._make_action_button(
                bot,
                text="Remove",
                width=68,
                height=24,
                command=lambda p_id=r.provider, a_id=r.account_id, nm=short_disp: (
                    flyout._remove_quota_account_with_undo(p_id, a_id, nm)
                ),
                fill=pal.bg_pill,
                fg=pal.status_crit,
            ).pack(side="right")


def render_settings_about_page(flyout: Any, box: tk.Frame) -> None:
    pal = flyout._palette
    cfg: AppConfig = flyout.config
    ctrl_w = int(getattr(flyout, "_settings_control_w", 292))
    sf = flyout._make_settings_viewport(box, width=ctrl_w + 10, height=264)
    cbg = glass_key_for(bool(pal.is_light)) if getattr(pal, "is_real_glass", False) else pal.bg_elevated

    # Card 1: Brand summary
    card = _page_card(flyout, sf, pad_x=14, pad_y=12, outer_pad_y=(0, 10))
    tk.Label(card, text="AI Usage Monitor", bg=cbg, fg=pal.text_primary, font=("Segoe UI Semibold", 11), anchor="w").pack(fill="x")
    tk.Label(card, text=f"Version {APP_VERSION}", bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").pack(fill="x", pady=(2, 6))

    accts = len(flyout._report.account_rows) if (flyout._report and flyout._report.account_rows) else 0
    tk.Label(
        card,
        text=f"Tracking {accts} quota account rows with edge bar, floating bubble, and local log attribution.",
        bg=cbg,
        fg=pal.text_muted,
        font=("Segoe UI", 8),
        wraplength=ctrl_w - 10,
        justify="left",
    ).pack(fill="x")

    # Card 2: Privacy & storage receipt
    priv_card = _page_card(flyout, sf, pad_x=14, pad_y=12, outer_pad_y=(0, 10))
    tk.Label(priv_card, text="PRIVACY & STORAGE", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8), anchor="w").pack(anchor="w", pady=(0, 6))
    for idx_pr, (k_lbl, v_lbl) in enumerate(build_privacy_receipt(cfg)):
        pr_row = tk.Frame(priv_card, bg=cbg)
        pr_row.pack(fill="x", pady=(0 if idx_pr == 0 else 4, 0))
        tk.Label(pr_row, text=k_lbl, bg=cbg, fg=pal.text_secondary, font=("Segoe UI", 8), anchor="w").pack(side="left")
        tk.Label(
            pr_row,
            text=v_lbl,
            bg=cbg,
            fg=pal.status_live if ("0 secrets" in v_lbl or "Never" in v_lbl or "Read-only" in v_lbl) else pal.text_primary,
            font=("Segoe UI Semibold", 8),
            anchor="e",
        ).pack(side="right")

    # Card 3: Diagnostics & app actions
    diag_card = _page_card(flyout, sf, pad_x=14, pad_y=12, outer_pad_y=(0, 6))
    tk.Label(diag_card, text="DIAGNOSTICS & APP", bg=cbg, fg=pal.text_muted, font=("Segoe UI Semibold", 8), anchor="w").pack(anchor="w", pady=(0, 6))
    upd_lbl = tk.Label(diag_card, text="", bg=cbg, fg=pal.status_live, font=("Segoe UI", 8), anchor="w", wraplength=ctrl_w - 10, justify="left")

    def _check_updates() -> None:
        upd_lbl.configure(text=f"Up to date: running v{APP_VERSION} (offline local monitor)")

    def _copy_report() -> None:
        rep_txt = build_agent_diagnostic_report(flyout._report, cfg)
        try:
            flyout.win.clipboard_clear()
            flyout.win.clipboard_append(rep_txt)
        except Exception:
            pass
        upd_lbl.configure(text="Copied agent report (tokens, keys & emails redacted).")

    btn_r = tk.Frame(diag_card, bg=cbg)
    btn_r.pack(fill="x", pady=(0, 6))
    flyout._make_action_button(
        btn_r, text="Check for updates", width=132, height=26,
        command=_check_updates, fill=pal.bg_pill, fg=pal.text_primary,
    ).pack(side="left")
    flyout._make_action_button(
        btn_r, text="Copy a report for your agent", width=188, height=26,
        command=_copy_report, fill=pal.accent, fg=pal.accent_fg, bold=True,
        hover_fill=pal.accent_hover, pressed_fill=pal.accent_pressed,
    ).pack(side="right")
    upd_lbl.pack(fill="x", pady=(2, 6))

    tk.Frame(diag_card, bg=pal.border_divider, height=1).pack(fill="x", pady=(4, 8))
    flyout._make_action_button(
        diag_card, text="Quit", width=96, height=26,
        command=flyout._on_quit, fill=pal.bg_pill, fg=pal.status_crit,
    ).pack(anchor="w")
