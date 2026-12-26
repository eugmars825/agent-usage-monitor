from __future__ import annotations

from datetime import datetime


def format_clock_time(ts: float, include_weekday: bool = False) -> str:
    """Format timestamp as local '12:10 pm' or 'Sun 5:03 am' without leading hour zero."""
    dt = datetime.fromtimestamp(float(ts))
    hr12 = dt.hour % 12 or 12
    ampm = "am" if dt.hour < 12 else "pm"
    clk = f"{hr12}:{dt.minute:02d} {ampm}"
    if include_weekday:
        return f"{dt.strftime('%a')} {clk}"
    return clk


def format_reset_with_clock(
    reset_sec: int | None,
    resets_at: float | None,
    now_ts: float,
) -> str:
    """Format reset countdown + clock time as 'in 25m · 12:10 pm' or 'in 4d 21h · Sun 5:03 am'."""
    if reset_sec is None and resets_at is None:
        return ""
    if reset_sec is None and resets_at is not None:
        rsec = max(0, int(round(resets_at - now_ts)))
        target = float(resets_at)
    else:
        rsec = max(0, int(reset_sec or 0))
        target = float(resets_at) if resets_at is not None else float(now_ts + rsec)

    if rsec < 60:
        dur = "in <1m"
    elif rsec < 3600:
        dur = f"in {rsec // 60}m"
    elif rsec < 86400:
        hrs = rsec // 3600
        mins = (rsec % 3600) // 60
        dur = f"in {hrs}h {mins}m" if mins > 0 else f"in {hrs}h"
    else:
        days = rsec // 86400
        hrs = (rsec % 86400) // 3600
        dur = f"in {days}d {hrs}h" if hrs > 0 else f"in {days}d"

    clk = format_clock_time(target, include_weekday=(rsec >= 86400))
    return f"{dur} · {clk}"


def compute_pacing(
    used_pct: float | None,
    window_start_ts: float | None,
    resets_at: float | None,
    duration_sec: float,
    now_ts: float,
) -> tuple[float | None, float | None, float | None, float | None]:
    """Return (elapsed_frac, pace_delta_pct, projected_low_pct, projected_high_pct)."""
    if duration_sec <= 0.0:
        return (None, None, None, None)

    start = window_start_ts
    if start is None and resets_at is not None:
        start = float(resets_at) - float(duration_sec)
    if start is None:
        return (None, None, None, None)

    elapsed_frac = max(0.0, min(1.0, (float(now_ts) - float(start)) / float(duration_sec)))
    if used_pct is None:
        return (elapsed_frac, None, None, None)

    used_clamped = max(0.0, min(100.0, float(used_pct)))
    pace_delta = round(used_clamped - (elapsed_frac * 100.0), 1)
    if elapsed_frac < 0.03:
        return (elapsed_frac, pace_delta, None, None)

    proj = used_clamped / elapsed_frac
    spread = max(3.0, min(18.0, proj * 0.14 * (1.0 - elapsed_frac)))
    proj_low = round(max(used_clamped, min(100.0, proj - spread)), 1)
    proj_high = round(max(proj_low, min(150.0, proj + spread)), 1)
    return (elapsed_frac, pace_delta, proj_low, proj_high)


def compute_week_vs_usual(
    cur_week_eff: int,
    elapsed_week_frac: float | None,
    prior_weeks_eff: list[int],
) -> float | None:
    """Return signed percent delta of current weekly usage pace vs prior weeks' average."""
    positives = [int(x) for x in (prior_weeks_eff or []) if int(x) > 0]
    if not positives or elapsed_week_frac is None or elapsed_week_frac < 0.03:
        return None
    avg_week = sum(positives) / len(positives)
    expected_now = avg_week * float(elapsed_week_frac)
    if expected_now <= 0.0:
        return None
    return round(((float(cur_week_eff) - expected_now) / expected_now) * 100.0, 1)


def classify_dot_color(
    used_pct: float | None,
    state: str,
    pace_delta: float | None,
    proj_high: float | None,
    elapsed_frac: float | None = None,
) -> str:
    """Classify indicator color without false-red alarms when quota remaining is high or window just started.

    - grey: unknown/stale/reset/unsynced/inactive
    - red: used_pct > 85% OR (elapsed_frac >= 0.15 and used_pct >= 25% and proj_high >= 100%)
      (when elapsed_frac is None, still never classifies red while used_pct < 25%)
    - amber: used_pct >= 60% OR pace_delta > 5%
    - green: healthy and on/below pace
    """
    st = (state or "").lower()
    if used_pct is None or st in ("stale", "account_unknown", "unsynced", "reset", "inactive"):
        return "grey"
    u = float(used_pct)
    ef = float(elapsed_frac) if elapsed_frac is not None else None
    if u > 85.0:
        return "red"
    if u >= 25.0 and (ef is None or ef >= 0.15) and proj_high is not None and float(proj_high) >= 100.0:
        return "red"
    if u >= 60.0 or (pace_delta is not None and float(pace_delta) > 5.0):
        return "amber"
    return "green"


def format_pace_badge(pace_delta: float | None, decimals: bool = False) -> str:
    if pace_delta is None:
        return "On pace"
    val = float(pace_delta)
    if abs(val) < 0.5:
        return "+0% pace"
    sign = "+" if val > 0 else "\u2212"
    num = f"{abs(val):.1f}" if decimals else f"{abs(val):.0f}"
    return f"{sign}{num}% pace"


def format_pace_tooltip(
    pace_delta: float | None,
    elapsed_frac: float | None,
) -> str:
    """Format concise hover tooltip explaining current burn relative to elapsed window fraction."""
    has_ef = elapsed_frac is not None
    ef_pct = int(round(max(0.0, min(1.0, float(elapsed_frac))) * 100.0)) if has_ef else None
    if pace_delta is None and ef_pct is None:
        return "Pace unavailable until window timing is known."
    if pace_delta is None:
        return f"{ef_pct}% through this window. Waiting for quota usage data."
    pd = float(pace_delta)
    abs_pd = f"{abs(pd):.0f}%"
    if abs(pd) < 0.5:
        pace_clause = "Right on even pace."
    elif pd > 0:
        pace_clause = f"{abs_pd} ahead of even pace."
    else:
        pace_clause = f"{abs_pd} below even pace."
    if ef_pct is not None:
        return f"{ef_pct}% through window. {pace_clause}"
    return pace_clause


def compute_burn_runway(
    remaining_eff: float | None,
    burn_rate_per_min: float | None,
) -> float | None:
    """Return estimated seconds until remaining_eff reaches zero at burn_rate_per_min, or None when idle."""
    if remaining_eff is None or burn_rate_per_min is None:
        return None
    rate = float(burn_rate_per_min)
    if rate <= 0.0:
        return None
    rem = float(remaining_eff)
    if rem <= 0.0:
        return 0.0
    return (rem / rate) * 60.0


def format_runway_text(runway_sec: float | None) -> str | None:
    """Format burn runway seconds as concise human text, returning None when idle."""
    if runway_sec is None:
        return None
    sec = float(runway_sec)
    if sec <= 0.0:
        return "~0m left"
    if sec < 60.0:
        return "~<1m left"
    total_mins = int(round(sec / 60.0))
    if total_mins < 60:
        return f"~{total_mins}m left"
    hrs = total_mins // 60
    mins = total_mins % 60
    if hrs < 24:
        return f"~{hrs}h {mins}m left" if mins > 0 else f"~{hrs}h left"
    days = hrs // 24
    rem_h = hrs % 24
    return f"~{days}d {rem_h}h left" if rem_h > 0 else f"~{days}d left"


def format_projection_text(
    proj_low: float | None,
    proj_high: float | None,
    decimals: bool = False,
) -> str:
    if proj_low is None or proj_high is None:
        return "Projected \u2013 by reset"
    fmt = (lambda v: f"{v:.1f}") if decimals else (lambda v: f"{v:.0f}")
    lo_s = fmt(min(100.0, proj_low))
    if proj_high > 100.0:
        hi_s = "100%+"
    else:
        hi_s = f"{fmt(proj_high)}%"
    return f"Projected {lo_s}\u2013{hi_s} by reset"


def format_projection_in_unit(
    proj_low: float | None,
    proj_high: float | None,
    unit: str = "used",
    decimals: bool = False,
) -> str:
    """Format projected end-of-window range in the active display unit ('used' or 'left')."""
    if unit != "left":
        return format_projection_text(proj_low, proj_high, decimals=decimals)
    if proj_low is None or proj_high is None:
        return "Projected \u2013 left by reset"
    fmt = (lambda v: f"{v:.1f}") if decimals else (lambda v: f"{v:.0f}")
    lo_left = max(0.0, min(100.0, 100.0 - float(proj_high)))
    hi_left = max(lo_left, min(100.0, 100.0 - float(proj_low)))
    if lo_left <= 0.05 and hi_left <= 0.05:
        return "Projected 0% left by reset"
    return f"Projected {fmt(lo_left)}\u2013{fmt(hi_left)}% left by reset"


def format_week_vs_usual(delta_pct: float | None) -> str:
    """Format weekly vs usual delta, capping extreme spikes as multiplier (e.g. '8.3x')."""
    if delta_pct is None:
        return ""
    dv = float(delta_pct)
    if dv >= 150.0:
        mult = 1.0 + (dv / 100.0)
        return f"Week vs usual: {mult:.1f}x"
    sign = "+" if dv >= 0 else "\u2212"
    return f"Week vs usual: {sign}{abs(dv):.0f}%"


def shorten_model_name(name: str) -> str:
    """Shorten verbose model labels so 3 share items never clip inside a 348px card."""
    raw = str(name or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    for token, short in (
        ("hydrogen", "Hydro"),
        ("neon", "Neon"),
        ("helium", "Helium"),
        ("carbon", "Carbon"),
        ("sonnet", "Sonnet"),
        ("opus", "Opus"),
        ("haiku", "Haiku"),
        ("flash", "Flash"),
        ("pro", "Pro"),
    ):
        if token in low:
            return short
    cleaned = raw.replace("Gemini ", "").replace("Claude ", "")
    if "(" in cleaned:
        cleaned = cleaned.split("(", 1)[0].strip()
    return cleaned[:10].strip() or raw[:10]
