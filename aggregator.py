from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config as config_module
from accounts import (
    DEFAULT_AG_7D_BUDGET,
    compute_smart_switch_advice,
    filter_events_for_account,
    is_claude_gpt_model,
    is_gemini_model,
    reconcile_antigravity_active_account,
)
from cache import FileEventCache
from collectors import (
    AgentCollector,
    CollectorResult,
    build_collector,
)
from collectors.base import get_running_process_names
from config import AppConfig
from models import (
    AccountQuotaRow,
    AgentSnapshot,
    AggregatedReport,
    CycleHistorySummary,
    ModelBreakdown,
    ProjectBreakdown,
    SessionSummary,
    TimeBucket,
    UsageEvent,
    UsagePoolSummary,
    WindowQuotaState,
)
from pacing import (
    classify_dot_color,
    compute_pacing,
    compute_week_vs_usual,
    format_reset_with_clock,
)
from pricing import estimate_cost, pretty_model_name
from providers import PROVIDER_MAP

CLAUDE_5H_STALE_SEC = 30 * 60
CLAUDE_7D_STALE_SEC = 6 * 3600
CLAUDE_PRO_STALE_SEC = 6 * 3600
CLAUDE_PRO_LIVE_FRESH_SEC = 15 * 60
SESSION_BLOCK_5H_SEC = 5 * 3600.0
WEEK_SECONDS = 7 * 86400.0


def _local_midnight_ts(now_ts: float, days_back: int = 0) -> float:
    dt = datetime.fromtimestamp(now_ts).replace(hour=0, minute=0, second=0, microsecond=0)
    if days_back:
        dt -= timedelta(days=days_back)
    return dt.timestamp()


def _range_start_ts(time_range: str, now_ts: float) -> float:
    if time_range == "5h":
        return now_ts - 5 * 3600.0
    if time_range == "today":
        return _local_midnight_ts(now_ts, 0)
    if time_range == "7d":
        return now_ts - 7 * 86400.0
    if time_range == "30d":
        return now_ts - 30 * 86400.0
    return 0.0


def _build_buckets(
    time_range: str,
    now_ts: float,
    events: list[UsageEvent],
    agent_keys: tuple[str, ...] | list[str] = ("claude", "antigravity", "gemini", "codex"),
) -> list[TimeBucket]:
    keys = tuple(agent_keys)

    def empty_map() -> dict[str, int]:
        return {k: 0 for k in keys}

    buckets: list[TimeBucket] = []

    if time_range == "5h":
        win_start = now_ts - 5 * 3600.0
        step = 1800.0  # 30-minute buckets
        for i in range(10):
            s = win_start + i * step
            e = s + step
            if i == 9:
                lbl = "Now"
            else:
                rem_h = (9 - i) * 0.5
                lbl = f"-{int(rem_h)}h" if rem_h.is_integer() else f"-{rem_h:.1f}h"
            buckets.append(TimeBucket(label=lbl, start_ts=s, end_ts=e, by_agent=empty_map()))
        for ev in events:
            idx = int((ev.timestamp - win_start) // step)
            if idx == 10 and ev.timestamp <= now_ts + 60.0:
                idx = 9
            if 0 <= idx < 10 and ev.agent in buckets[idx].by_agent:
                buckets[idx].by_agent[ev.agent] += ev.total_tokens
        return buckets

    if time_range == "today":
        day_start = _local_midnight_ts(now_ts, 0)
        for h in range(24):
            s = day_start + h * 3600.0
            e = s + 3600.0
            buckets.append(TimeBucket(label=f"{h:02d}h", start_ts=s, end_ts=e, by_agent=empty_map()))
        for ev in events:
            idx = int((ev.timestamp - day_start) // 3600.0)
            if 0 <= idx < 24 and ev.agent in buckets[idx].by_agent:
                buckets[idx].by_agent[ev.agent] += ev.total_tokens
        return buckets

    if time_range in ("7d", "30d"):
        days = 7 if time_range == "7d" else 30
        start = _local_midnight_ts(now_ts, days - 1)
        for d in range(days):
            dt = datetime.fromtimestamp(start) + timedelta(days=d)
            s = dt.timestamp()
            e = (dt + timedelta(days=1)).timestamp()
            if days == 7:
                lbl = "Today" if d == days - 1 else dt.strftime("%a")
            else:
                lbl = dt.strftime("%m/%d")
            buckets.append(TimeBucket(label=lbl, start_ts=s, end_ts=e, by_agent=empty_map()))
        for ev in events:
            idx = max(0, min(days - 1, int((ev.timestamp - start) // 86400.0)))
            if ev.agent in buckets[idx].by_agent:
                buckets[idx].by_agent[ev.agent] += ev.total_tokens
        return buckets

    # "all": up to 12 evenly spaced buckets from earliest event to end of today
    end_ts = _local_midnight_ts(now_ts, 0) + 86400.0
    if not events:
        return _build_buckets("7d", now_ts, [], agent_keys=keys)

    min_ts = min(ev.timestamp for ev in events)
    min_day = datetime.fromtimestamp(min_ts).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    span = max(86400.0, end_ts - min_day)
    total_days = max(1, int(round(span / 86400.0)))

    if total_days <= 12:
        n_buckets = total_days
    else:
        n_buckets = 12
    step = span / n_buckets

    for i in range(n_buckets):
        s = min_day + i * step
        e = min_day + (i + 1) * step
        lbl = datetime.fromtimestamp(s).strftime("%m/%d")
        buckets.append(TimeBucket(label=lbl, start_ts=s, end_ts=e, by_agent=empty_map()))

    for ev in events:
        idx = int((ev.timestamp - min_day) // step)
        if idx >= n_buckets:
            idx = n_buckets - 1
        if 0 <= idx < n_buckets and ev.agent in buckets[idx].by_agent:
            buckets[idx].by_agent[ev.agent] += ev.total_tokens
    return buckets


def _effective_quota_tokens(ev: UsageEvent) -> int:
    return (
        ev.input_tokens
        + int(round(ev.cache_read_tokens * 0.10))
        + int(round(ev.cache_write_tokens * 1.25))
        + ev.output_tokens
    )


def _build_daily_eff_sparkline(
    events: list[UsageEvent],
    now_ts: float,
    days: int = 7,
) -> list[float]:
    """Return `days` daily effective-token totals ending today (oldest first)."""
    n_days = max(1, int(days))
    start_ts = _local_midnight_ts(now_ts, n_days - 1)
    totals = [0.0] * n_days
    hi_cap = float(now_ts) + 60.0
    for ev in events:
        if ev.timestamp < start_ts or ev.timestamp > hi_cap:
            continue
        idx = int((ev.timestamp - start_ts) // 86400.0)
        if 0 <= idx < n_days:
            totals[idx] += float(_effective_quota_tokens(ev))
    return totals


def _format_runway_sec(runway_sec: float) -> str:
    sec = max(0.0, float(runway_sec))
    if sec < 60.0:
        return "<1m left at current burn"
    if sec < 3600.0:
        mins = max(1, int(round(sec / 60.0)))
        return f"~{mins}m left at current burn"
    if sec < 86400.0:
        hrs = int(sec // 3600.0)
        mins = int((sec % 3600.0) // 60.0)
        if mins > 0:
            return f"~{hrs}h {mins}m left at current burn"
        return f"~{hrs}h left at current burn"
    days = max(1, int(round(sec / 86400.0)))
    return f"~{days}d left at current burn"


def _compute_runway(
    events: list[UsageEvent],
    w5h: WindowQuotaState,
    now_ts: float,
) -> tuple[str, float | None]:
    """Compute live burn-rate runway (text, seconds) from 15m effective-token burn.

    Returns ('', None) when idle (burn <= 0), unsupported (percentage-only budget), or unknown/stale.
    """
    if w5h.budget < 1000:
        return ("", None)
    st = (w5h.state or "").lower()
    if st in ("account_unknown", "unsynced", "stale", "inactive", "reset"):
        return ("", None)
    burn_start = float(now_ts) - 15.0 * 60.0
    hi_cap = float(now_ts) + 60.0
    burn_eff = sum(
        _effective_quota_tokens(ev)
        for ev in events
        if burn_start <= ev.timestamp <= hi_cap
    )
    if burn_eff <= 0:
        return ("", None)
    eff_per_sec = float(burn_eff) / (15.0 * 60.0)
    if eff_per_sec <= 0.0:
        return ("", None)
    if st in ("live", "synced") and w5h.left_percent is not None:
        remaining_eff = (max(0.0, float(w5h.left_percent)) / 100.0) * float(w5h.budget)
    else:
        remaining_eff = max(0.0, float(w5h.budget) - float(w5h.used_eff))
    if remaining_eff <= 0.0:
        return ("Exhausted", 0.0)
    sec = remaining_eff / eff_per_sec
    return (_format_runway_sec(sec), sec)


def _compute_runway_text(
    events: list[UsageEvent],
    w5h: WindowQuotaState,
    now_ts: float,
) -> str:
    return _compute_runway(events, w5h, now_ts)[0]


def _build_cycle_history(
    events: list[UsageEvent],
    budget_5h: int,
    budget_7d: int,
    now_ts: float,
    days: int | None,
    overrides: dict[str, dict[str, float]],
    agent_id: str,
) -> CycleHistorySummary:
    """Reconstruct real sequential 5h/7d cycle history and daily burn from local events."""
    hi_cap = float(now_ts) + 60.0
    lo_ts = (float(now_ts) - float(days) * 86400.0) if days is not None else 0.0
    scoped = [ev for ev in events if lo_ts <= ev.timestamp <= hi_cap]
    if not scoped:
        return CycleHistorySummary(has_local_history=False)

    scoped_sorted = sorted(scoped, key=lambda e: e.timestamp)
    cap_5h = max(1, int(budget_5h or 1))
    cap_7d = max(1, int(budget_7d or 1))

    # Daily effective buckets & active dates
    eff_by_date: dict[Any, float] = {}
    total_tokens = 0
    est_cost = 0.0
    for ev in scoped_sorted:
        d = datetime.fromtimestamp(ev.timestamp).date()
        eff = float(_effective_quota_tokens(ev))
        if eff > 0.0:
            eff_by_date[d] = eff_by_date.get(d, 0.0) + eff
        total_tokens += int(ev.total_tokens)
        est_cost += float(
            estimate_cost(
                ev.model,
                ev.input_tokens,
                ev.cache_read_tokens,
                ev.cache_write_tokens,
                ev.output_tokens,
                overrides=overrides,
                agent_id=agent_id,
            )
        )

    active_days = len(eff_by_date)
    today = datetime.fromtimestamp(float(now_ts)).date()
    streak_days = 0
    cursor = today if today in eff_by_date else (today - timedelta(days=1))
    while cursor in eff_by_date:
        streak_days += 1
        cursor = cursor - timedelta(days=1)

    daily_eff: list[float] = []
    start_label = ""
    end_label = ""
    if days is not None and days > 0:
        first_d = today - timedelta(days=days - 1)
        daily_eff = [eff_by_date.get(first_d + timedelta(days=i), 0.0) for i in range(days)]
        start_label = f"{first_d.month}/{first_d.day}"
        end_label = f"{today.month}/{today.day}"

    # Reconstruct sequential 5-hour session blocks (first event starts a 5h block)
    cycles_tracked = 0
    near_limit_cycles = 0
    capped_cycles = 0
    peak_5h_pct = 0.0
    blk_end = -1.0
    blk_eff = 0.0

    def _flush_block(eff_sum: float) -> None:
        nonlocal cycles_tracked, near_limit_cycles, capped_cycles, peak_5h_pct
        if eff_sum <= 0.0:
            return
        cycles_tracked += 1
        pct = min(100.0, (eff_sum / cap_5h) * 100.0)
        if pct > peak_5h_pct:
            peak_5h_pct = pct
        if pct >= 80.0:
            near_limit_cycles += 1
        if pct >= 100.0:
            capped_cycles += 1

    for ev in scoped_sorted:
        eff = float(_effective_quota_tokens(ev))
        if eff <= 0.0:
            continue
        if blk_end < 0.0 or ev.timestamp >= blk_end:
            _flush_block(blk_eff)
            blk_end = ev.timestamp + SESSION_BLOCK_5H_SEC
            blk_eff = eff
        else:
            blk_eff += eff
    _flush_block(blk_eff)

    # Peak 7-day rolling-day effective sum
    peak_7d_pct = 0.0
    if eff_by_date:
        sorted_dates = sorted(eff_by_date.keys())
        max_7d_eff = 0.0
        for anchor_d in sorted_dates:
            lo_d = anchor_d - timedelta(days=6)
            win_sum = sum(v for dt_k, v in eff_by_date.items() if lo_d <= dt_k <= anchor_d)
            if win_sum > max_7d_eff:
                max_7d_eff = win_sum
        peak_7d_pct = min(100.0, (max_7d_eff / cap_7d) * 100.0)

    return CycleHistorySummary(
        has_local_history=True,
        daily_eff=daily_eff,
        start_label=start_label,
        end_label=end_label,
        active_days=active_days,
        streak_days=streak_days,
        cycles_tracked=cycles_tracked,
        near_limit_cycles=near_limit_cycles,
        capped_cycles=capped_cycles,
        peak_5h_pct=round(peak_5h_pct, 1),
        peak_7d_pct=round(peak_7d_pct, 1),
        total_tokens=total_tokens,
        est_api_cost_usd=round(est_cost, 2),
    )


def _eval_quota_sync(
    entry: Any,
    events: list[UsageEvent],
    budget: int,
    now: float,
) -> tuple[float, int | None, float] | None:
    if not isinstance(entry, dict):
        return None
    raw_left = entry.get("left_percent")
    raw_anch = entry.get("anchored_at")
    if raw_left is None or raw_anch is None:
        return None
    try:
        anchor_left = float(raw_left)
        anchored_at = float(raw_anch)
    except (TypeError, ValueError):
        return None
    if not (0.0 <= anchor_left <= 100.0):
        return None
    raw_reset = entry.get("resets_at")
    resets_at: float | None = None
    if raw_reset is not None:
        try:
            resets_at = float(raw_reset)
        except (TypeError, ValueError):
            resets_at = None
    if resets_at is not None and now >= resets_at:
        return None
    delta_eff = sum(
        _effective_quota_tokens(ev)
        for ev in events
        if anchored_at < ev.timestamp <= (now + 60.0)
    )
    left = max(0.0, min(100.0, anchor_left - (delta_eff / max(1, budget)) * 100.0))
    reset_sec = max(0, int(resets_at - now)) if resets_at is not None else None
    return (left, reset_sec, anchored_at)


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_age_short(age_sec: int | None) -> str:
    if age_sec is None:
        return "recently"
    s = max(0, int(age_sec))
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def _make_window_state(
    *,
    window_key: str,
    left_percent: float | None,
    used_eff: int,
    budget: int,
    reset_sec: int | None,
    resets_at: float | None,
    window_start_ts: float | None,
    duration_sec: float,
    state: str,
    now: float,
    provider_for_reset_text: str,
    is_active_account: bool,
    age_sec: int | None = None,
    sync_hint_due: bool = False,
    prior_weeks_eff: list[int] | None = None,
) -> WindowQuotaState:
    used_pct = None if left_percent is None else max(0.0, min(100.0, 100.0 - float(left_percent)))
    left_pct = None if left_percent is None else max(0.0, min(100.0, float(left_percent)))
    elapsed_frac, pace_delta, proj_lo, proj_hi = compute_pacing(
        used_pct=used_pct,
        window_start_ts=window_start_ts,
        resets_at=resets_at,
        duration_sec=duration_sec,
        now_ts=now,
    )
    wk_usual = (
        compute_week_vs_usual(used_eff, elapsed_frac, prior_weeks_eff)
        if (window_key == "7d" and prior_weeks_eff)
        else None
    )
    if state == "account_unknown":
        r_disp = "Est. · account unknown"
        used_pct = None
        left_pct = None
    elif state == "reset":
        r_disp = "Reset · sync again" if provider_for_reset_text == "claude_pro" else "Reset · likely 100%"
    elif state == "unsynced":
        r_disp = "Not synced"
        used_pct = None
        left_pct = None
    elif state == "inactive" or (not is_active_account and age_sec is not None):
        seen_txt = f"seen {_format_age_short(age_sec)}"
        if resets_at is not None and resets_at > now:
            base = format_reset_with_clock(reset_sec, resets_at, now)
            r_disp = f"{base} · {seen_txt}" if base else seen_txt
        else:
            r_disp = seen_txt
    else:
        r_disp = format_reset_with_clock(reset_sec, resets_at, now)

    dot = classify_dot_color(used_pct, state, pace_delta, proj_hi, elapsed_frac=elapsed_frac)
    return WindowQuotaState(
        window_key=window_key,
        used_percent=round(used_pct, 2) if used_pct is not None else None,
        left_percent=round(left_pct, 2) if left_pct is not None else None,
        used_eff=int(used_eff),
        budget=int(budget),
        reset_sec=reset_sec,
        resets_at=resets_at,
        window_start_ts=window_start_ts,
        window_duration_sec=float(duration_sec),
        state=state,
        age_sec=age_sec,
        sync_hint_due=sync_hint_due,
        elapsed_frac=elapsed_frac,
        pace_delta_pct=pace_delta,
        projected_low_pct=proj_lo,
        projected_high_pct=proj_hi,
        week_vs_usual_pct=wk_usual,
        reset_display=r_disp,
        dot_color=dot,
    )


def _compute_5h_session_block(
    events: list[UsageEvent],
    now: float,
    block_anchor_ts: float | None = None,
) -> tuple[list[UsageEvent], float | None, float | None]:
    """Group events into sequential 5h session blocks and return active block at `now`."""
    ordered = sorted(
        (ev for ev in events if ev.timestamp <= (now + 60.0)),
        key=lambda ev: ev.timestamp,
    )
    b_start: float | None = None
    b_end: float | None = None
    b_evs: list[UsageEvent] = []

    if (
        block_anchor_ts is not None
        and block_anchor_ts <= now < (block_anchor_ts + SESSION_BLOCK_5H_SEC)
        and all(ev.timestamp >= block_anchor_ts for ev in ordered)
    ):
        # Active seeded block started at block_anchor_ts (all events are on or after anchor)
        b_start = float(block_anchor_ts)
        b_end = b_start + SESSION_BLOCK_5H_SEC
        b_evs = [ev for ev in ordered if b_start <= ev.timestamp < b_end]
        return (b_evs, b_start, b_end)

    if block_anchor_ts is not None and block_anchor_ts <= now:
        # Chain real blocks forward from the known block start (anchor): each new block
        # begins at the first event after the previous block expired. Events before the
        # anchor belong to an earlier (already reset) block and are ignored.
        a_start = float(block_anchor_ts)
        a_end = a_start + SESSION_BLOCK_5H_SEC
        a_evs: list[UsageEvent] = []
        for ev in ordered:
            if ev.timestamp < a_start:
                continue
            if ev.timestamp >= a_end:
                a_start = ev.timestamp
                a_end = a_start + SESSION_BLOCK_5H_SEC
                a_evs = [ev]
            else:
                a_evs.append(ev)
        if a_start <= now < a_end:
            return (a_evs, a_start, a_end)
        return ([], None, None)

    for ev in ordered:
        if (
            b_start is not None
            and b_end is not None
            and block_anchor_ts is not None
            and b_start < block_anchor_ts < b_end
        ):
            b_end = block_anchor_ts
        if b_start is None or b_end is None or ev.timestamp >= b_end:
            b_start = ev.timestamp
            b_end = b_start + SESSION_BLOCK_5H_SEC
            b_evs = [ev]
        else:
            b_evs.append(ev)

    if (
        b_start is not None
        and b_end is not None
        and block_anchor_ts is not None
        and b_start < block_anchor_ts < b_end
    ):
        b_end = block_anchor_ts

    if b_start is not None and b_end is not None and b_start <= now < b_end:
        return (b_evs, b_start, b_end)
    return ([], None, None)


def _eval_claude_pro_sync(
    entry: Any,
    now: float,
) -> tuple[float | None, str, int | None, int | None]:
    """Evaluate manual 1C Claude Pro sync without subtracting local proxy burn."""
    if not isinstance(entry, dict):
        return (None, "unsynced", None, None)
    raw_left = entry.get("left_percent")
    raw_anch = entry.get("anchored_at")
    if raw_left is None or raw_anch is None:
        return (None, "unsynced", None, None)
    try:
        left = max(0.0, min(100.0, float(raw_left)))
        anchored_at = float(raw_anch)
    except (TypeError, ValueError):
        return (None, "unsynced", None, None)

    resets_at: float | None = None
    if entry.get("resets_at") is not None:
        try:
            resets_at = float(entry["resets_at"])
        except (TypeError, ValueError):
            resets_at = None

    age_sec = max(0, int(now - anchored_at))
    if resets_at is not None and now >= resets_at:
        return (None, "reset", age_sec, None)

    reset_sec = max(0, int(resets_at - now)) if resets_at is not None else None
    if age_sec > CLAUDE_PRO_STALE_SEC:
        return (left, "stale", age_sec, reset_sec)
    return (left, "synced", age_sec, reset_sec)


def _resolve_live_or_fallback_window(
    *,
    agent_id: str,
    used_percent: float | None,
    resets_at: float | None,
    written_at: float | None,
    source: str,
    stale_threshold_sec: int,
    sync_val: tuple[float, int | None, float] | None,
    events: list[UsageEvent],
    window_events: list[UsageEvent],
    raw_tokens: int,
    eff_tokens: int,
    budget: int,
    now: float,
    window_sec: float | None,
    fallback_reset_sec: int | None,
) -> tuple[float, float, float, int | None, str, int | None]:
    """Return (pct_used_raw, left_pct, eff_left_pct, reset_sec, state, stale_age_sec)."""
    default_pct = min(100.0, (raw_tokens / budget) * 100.0)
    default_left = max(0.0, 100.0 - default_pct)
    default_eff_left = max(0.0, 100.0 - min(100.0, (eff_tokens / budget) * 100.0))
    default_reset = fallback_reset_sec
    if default_reset is None and window_sec is not None and window_events:
        oldest = min(ev.timestamp for ev in window_events)
        default_reset = max(0, int(oldest + window_sec - now))

    is_claude_rl = (agent_id == "claude" or source == "claude_statusline")
    if used_percent is not None:
        if is_claude_rl:
            expired = resets_at is not None and now >= resets_at
            if not expired:
                age_sec = max(0, int(now - written_at)) if written_at is not None else None
                if age_sec is not None and age_sec <= stale_threshold_sec:
                    pct_val = min(100.0, max(0.0, float(used_percent)))
                    left_val = max(0.0, 100.0 - pct_val)
                    rsec = max(0, int(resets_at - now)) if resets_at is not None else None
                    return (pct_val, left_val, left_val, rsec, "live", None)
                if sync_val is not None and sync_val[2] > (written_at or 0.0):
                    return (100.0 - sync_val[0], sync_val[0], sync_val[0], sync_val[1], "synced", None)
                pct_val = min(100.0, max(0.0, float(used_percent)))
                left_val = max(0.0, 100.0 - pct_val)
                return (pct_val, left_val, left_val, None, "stale", age_sec)
            if sync_val is not None:
                return (100.0 - sync_val[0], sync_val[0], sync_val[0], sync_val[1], "synced", None)
            return (default_pct, default_left, default_eff_left, default_reset, "cli_only", None)

        pct_val = min(100.0, max(0.0, float(used_percent)))
        left_val = max(0.0, 100.0 - pct_val)
        rsec = max(0, int(resets_at - now)) if resets_at else default_reset
        return (pct_val, left_val, left_val, rsec, "live", None)

    if sync_val is not None:
        return (100.0 - sync_val[0], sync_val[0], sync_val[0], sync_val[1], "synced", None)
    if agent_id == "claude":
        return (default_pct, default_left, default_eff_left, default_reset, "cli_only", None)
    return (default_pct, default_left, default_eff_left, default_reset, "est", None)


class UsageAggregator:
    """Collects usage across enabled AI agents/providers and builds an AggregatedReport."""

    def __init__(
        self,
        cache: FileEventCache | None = None,
        home_dir: Path | None = None,
        collectors: list[AgentCollector] | None = None,
        rollover_log_path: Path | None = None,
        persist_accounts: bool = True,
    ) -> None:
        self.cache = cache or FileEventCache()
        self.home_dir = home_dir
        self._explicit_collectors = collectors
        self.collectors: list[AgentCollector] = list(collectors) if collectors is not None else []
        self._last_results: list[CollectorResult] = []
        self._rollover_log_path = rollover_log_path
        self._persist_accounts = persist_accounts
        self._last_logged_7d_reset: dict[str, float] = {}

    def _log_rollover_cycle(
        self,
        agent_id: str,
        now_ts: float,
        last_reset_ts: float,
        next_reset_ts: float,
        prev_cycle_eff: int,
        cur_cycle_eff: int,
        left_pct: float,
    ) -> None:
        if self._last_logged_7d_reset.get(agent_id) == last_reset_ts:
            return
        self._last_logged_7d_reset[agent_id] = last_reset_ts
        target = self._rollover_log_path or (config_module.DATA_DIR / "quota_rollover.log")
        line = (
            f"{_iso_utc(now_ts)} | agent={agent_id} | window=7d"
            f" | last_reset={_iso_utc(last_reset_ts)}"
            f" | next_reset={_iso_utc(next_reset_ts)}"
            f" | prev_cycle_eff={prev_cycle_eff}"
            f" | cur_cycle_eff={cur_cycle_eff}"
            f" | left={left_pct:.1f}%\n"
        )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass

    def _sync_collectors(self, config: AppConfig) -> list[AgentCollector]:
        if self._explicit_collectors is not None:
            return self._explicit_collectors
        cols: list[AgentCollector] = []
        for pid in config.enabled_providers:
            col = build_collector(
                pid,
                home_dir=self.home_dir,
                openwebui_url=config.openwebui_url,
                openwebui_api_key=config.openwebui_api_key,
            )
            if col is not None:
                cols.append(col)
        self.collectors = cols
        return cols

    def scan(self, config: AppConfig) -> list[CollectorResult]:
        running_procs = get_running_process_names()
        cols = self._sync_collectors(config)
        results: list[CollectorResult] = []
        for col in cols:
            extra = config.extra_paths.get(col.agent_id, [])
            res = col.collect(self.cache, running_procs, extra_paths=extra)
            results.append(res)
        self.cache.save()
        self._last_results = results
        return results

    def build_report(
        self,
        config: AppConfig,
        time_range: str | None = None,
        rescan: bool = True,
        now_ts: float | None = None,
    ) -> AggregatedReport:
        t0 = time.perf_counter()
        if rescan or not self._last_results:
            results = self.scan(config)
        else:
            results = self._last_results

        now = now_ts if now_ts is not None else time.time()
        rng = time_range or config.time_range or "5h"
        start_ts = _range_start_ts(rng, now)
        win5_start = now - 5 * 3600.0
        win7_start = now - 7 * 86400.0
        win30_start = now - 30 * 86400.0
        today_start = _local_midnight_ts(now, 0)
        burn_start = now - 15 * 60.0

        all_filtered_events: list[UsageEvent] = []
        snapshots: list[AgentSnapshot] = []
        events_by_agent: dict[str, list[UsageEvent]] = {}
        project_map: dict[str, dict[str, Any]] = {}
        ag_prior_weeks_eff: list[int] = []
        ag_account_unknown_flag = False
        overrides = config.pricing_overrides

        total_in = 0
        total_cr = 0
        total_cw = 0
        total_out = 0
        total_turns = 0
        total_cost = 0.0
        any_active = False

        for res in results:
            events_by_agent[res.agent_id] = list(res.events)
            filtered = [ev for ev in res.events if ev.timestamp >= start_ts]
            all_filtered_events.extend(filtered)

            a_in = 0
            a_cr = 0
            a_cw = 0
            a_out = 0
            a_cost = 0.0
            last_act: float | None = None

            model_map: dict[str, ModelBreakdown] = {}
            sess_map: dict[str, SessionSummary] = {}

            # Find overall latest timestamp (even outside range for status awareness)
            for ev in res.events:
                if last_act is None or ev.timestamp > last_act:
                    last_act = ev.timestamp

            for ev in filtered:
                ev_cost = estimate_cost(
                    ev.model,
                    ev.input_tokens,
                    ev.cache_read_tokens,
                    ev.cache_write_tokens,
                    ev.output_tokens,
                    overrides=overrides,
                    agent_id=res.agent_id,
                )
                a_in += ev.input_tokens
                a_cr += ev.cache_read_tokens
                a_cw += ev.cache_write_tokens
                a_out += ev.output_tokens
                a_cost += ev_cost

                proj_key = (ev.project or res.session_projects.get(ev.session_id, "") or "").strip()
                if not proj_key:
                    proj_key = res.display_name
                pb = project_map.get(proj_key)
                if pb is None:
                    pb = {"tokens": 0, "cost": 0.0, "turns": 0, "by_agent": {}}
                    project_map[proj_key] = pb
                pb["tokens"] += ev.total_tokens
                pb["cost"] += ev_cost
                pb["turns"] += 1
                pb["by_agent"][res.agent_id] = pb["by_agent"].get(res.agent_id, 0) + ev.total_tokens

                mb = model_map.get(ev.model)
                if mb is None:
                    mb = ModelBreakdown(
                        model=ev.model,
                        display_name=pretty_model_name(ev.model),
                    )
                    model_map[ev.model] = mb
                mb.turns += 1
                mb.input_tokens += ev.input_tokens
                mb.cache_read_tokens += ev.cache_read_tokens
                mb.cache_write_tokens += ev.cache_write_tokens
                mb.output_tokens += ev.output_tokens
                mb.total_tokens += ev.total_tokens
                mb.estimated_cost_usd += ev_cost

                sid = ev.session_id or "default"
                ss = sess_map.get(sid)
                if ss is None:
                    proj = ev.project or res.session_projects.get(sid, "")
                    title = res.session_titles.get(sid) or proj or (sid[:12] if len(sid) > 12 else sid)
                    ss = SessionSummary(
                        session_id=sid,
                        title=title,
                        project=proj,
                        last_timestamp=ev.timestamp,
                        is_active=sid in res.active_sessions,
                        model=pretty_model_name(ev.model),
                    )
                    sess_map[sid] = ss
                ss.turns += 1
                ss.total_tokens += ev.total_tokens
                ss.estimated_cost_usd += ev_cost
                if ev.timestamp >= ss.last_timestamp:
                    ss.last_timestamp = ev.timestamp
                    ss.model = pretty_model_name(ev.model)
                    if ev.project and not ss.project:
                        ss.project = ev.project

            a_tot = a_in + a_cr + a_cw + a_out
            models_sorted = sorted(
                model_map.values(),
                key=lambda m: m.total_tokens,
                reverse=True,
            )
            sessions_sorted = sorted(
                sess_map.values(),
                key=lambda s: s.last_timestamp,
                reverse=True,
            )[:3]

            meta = PROVIDER_MAP.get(res.agent_id)
            default_5h = meta.default_5h_budget if meta else 5_000_000
            win5_budget = max(10_000, int(config.agent_5h_budgets.get(res.agent_id, default_5h)))
            using_default_5h = meta is not None and win5_budget == meta.default_5h_budget
            win7_budget = (
                meta.default_7d_budget
                if (using_default_5h and meta and meta.default_7d_budget)
                else max(50_000, win5_budget * 5)
            )
            win30_budget = (
                meta.default_30d_budget
                if (using_default_5h and meta and meta.default_30d_budget)
                else max(200_000, win5_budget * 20)
            )
            all_time_budget = win30_budget

            # Always compute rolling 5h window and 15-min burn rate across all events
            rl = res.rate_limits
            rl_source = rl.source if rl is not None else ""
            rl_written_at = rl.written_at if rl is not None else None
            agent_sync = config.quota_sync.get(res.agent_id) or {}

            active_acct_id = ""
            active_acct_label = ""
            acct_entry: dict[str, Any] | None = None
            ag_multi_acct = (
                res.agent_id == "antigravity"
                and (bool(config.antigravity_accounts) or bool(res.active_account_email))
            )
            ag_account_unknown = False
            ag_claude_5h_left = 100.0
            ag_claude_7d_left = 100.0
            ag_model_shares: list[tuple[str, float, int]] = []
            quota_events = res.events
            claude_gpt_events: list[UsageEvent] = []
            sched_entry = config.quota_reset_schedule.get(res.agent_id) or {}

            if ag_multi_acct:
                dismissed_ag = {
                    k.split("::", 1)[1].strip().lower()
                    for k in (config.dismissed_accounts or [])
                    if isinstance(k, str) and k.startswith("antigravity::")
                }
                norm_active_email = (res.active_account_email or "").strip().lower()
                resolved_key, acct_mutated = reconcile_antigravity_active_account(
                    config.antigravity_accounts,
                    res.active_account_email,
                    now,
                    dismissed_emails=dismissed_ag,
                )
                if acct_mutated and self._persist_accounts and config_module.CONFIG_PATH.exists():
                    try:
                        config.save_config_section("antigravity_accounts", config.antigravity_accounts)
                    except Exception:
                        pass
                if resolved_key is None or resolved_key not in config.antigravity_accounts:
                    ag_account_unknown = not (
                        norm_active_email
                        and norm_active_email in dismissed_ag
                        and not config.antigravity_accounts
                    )
                    quota_events = []
                else:
                    acct_entry = config.antigravity_accounts[resolved_key]
                    active_acct_id = resolved_key
                    active_acct_label = str(acct_entry.get("display_name") or resolved_key)
                    if acct_entry.get("budget_5h"):
                        win5_budget = max(10_000, int(acct_entry["budget_5h"]))
                    if acct_entry.get("budget_7d"):
                        win7_budget = max(10_000, int(acct_entry["budget_7d"]))
                    agent_sync = config.quota_sync.get(f"antigravity::{resolved_key}") or {}
                    acct_events_all, _ = filter_events_for_account(
                        res.events,
                        acct_entry,
                        win30_start,
                        now,
                        config.antigravity_accounts,
                    )
                    quota_events = [ev for ev in acct_events_all if is_gemini_model(ev.model)]
                    claude_gpt_events = [ev for ev in acct_events_all if is_claude_gpt_model(ev.model)]
                    sched_entry = {
                        "5h_reset_anchor_ts": acct_entry.get("5h_reset_anchor_ts"),
                        "7d_reset_anchor_ts": acct_entry.get("7d_reset_anchor_ts"),
                    }

            all_time_tokens = sum(ev.total_tokens for ev in res.events)
            all_time_uncached = sum(ev.input_tokens + ev.cache_write_tokens + ev.output_tokens for ev in res.events)
            all_time_cr = sum(ev.cache_read_tokens for ev in res.events)
            all_time_cost = sum(
                estimate_cost(
                    ev.model,
                    ev.input_tokens,
                    ev.cache_read_tokens,
                    ev.cache_write_tokens,
                    ev.output_tokens,
                    overrides=overrides,
                    agent_id=res.agent_id,
                )
                for ev in res.events
            )

            win5_events = [ev for ev in quota_events if ev.timestamp >= win5_start]
            win5_tokens = sum(ev.total_tokens for ev in win5_events)
            win5_uncached = sum(ev.input_tokens + ev.cache_write_tokens + ev.output_tokens for ev in win5_events)
            win5_cr = sum(ev.cache_read_tokens for ev in win5_events)

            win5_block_start: float | None = None
            win5_block_end: float | None = None
            win5_block_reset: int | None = None
            has_gap_5h = False
            if res.agent_id == "antigravity":
                anchor_5h = sched_entry.get("5h_reset_anchor_ts")
                block_evs, win5_block_start, win5_block_end = _compute_5h_session_block(
                    quota_events,
                    now,
                    block_anchor_ts=float(anchor_5h) if anchor_5h else None,
                )
                if ag_multi_acct and not ag_account_unknown:
                    gap_check_start_5h = win5_block_start if win5_block_start is not None else win5_start
                    _, has_gap_5h = filter_events_for_account(
                        res.events,
                        acct_entry,
                        gap_check_start_5h,
                        now,
                        config.antigravity_accounts,
                    )
                win5_limit_events = block_evs
                win5_eff = sum(_effective_quota_tokens(ev) for ev in block_evs)
                if win5_block_end is not None:
                    win5_block_reset = max(0, int(win5_block_end - now))
                if claude_gpt_events:
                    cg5_evs, _, _ = _compute_5h_session_block(
                        claude_gpt_events,
                        now,
                        block_anchor_ts=float(anchor_5h) if anchor_5h else None,
                    )
                    cg5_eff = sum(_effective_quota_tokens(ev) for ev in cg5_evs)
                    ag_claude_5h_left = max(0.0, 100.0 - min(100.0, (cg5_eff / max(1, win5_budget)) * 100.0))
                win5_window_sec: float | None = None
            else:
                win5_limit_events = win5_events
                win5_eff = sum(_effective_quota_tokens(ev) for ev in win5_events)
                win5_window_sec = 5 * 3600.0

            sync5 = _eval_quota_sync(agent_sync.get("5h"), quota_events, win5_budget, now)
            win5_pct, win5_left, win5_eff_left, win5_reset, win5_state, win5_stale_age = (
                _resolve_live_or_fallback_window(
                    agent_id=res.agent_id,
                    used_percent=rl.primary_used_percent if rl is not None else None,
                    resets_at=rl.resets_at if rl is not None else None,
                    written_at=rl_written_at,
                    source=rl_source,
                    stale_threshold_sec=CLAUDE_5H_STALE_SEC,
                    sync_val=sync5,
                    events=quota_events,
                    window_events=win5_limit_events,
                    raw_tokens=win5_tokens,
                    eff_tokens=win5_eff,
                    budget=win5_budget,
                    now=now,
                    window_sec=win5_window_sec,
                    fallback_reset_sec=win5_block_reset,
                )
            )
            if ag_account_unknown or (has_gap_5h and sync5 is None):
                win5_state = "account_unknown"

            # Rolling 7-day Usage metrics (unchanged) + optional recurring reset-cycle 7d Limit window
            win7_events = [ev for ev in quota_events if ev.timestamp >= win7_start]
            win7_tokens = sum(ev.total_tokens for ev in win7_events)
            win7_uncached = sum(ev.input_tokens + ev.cache_write_tokens + ev.output_tokens for ev in win7_events)
            win7_cr = sum(ev.cache_read_tokens for ev in win7_events)

            anchor_7d_ts: float | None = None
            if rl is not None and rl.secondary_resets_at and rl.secondary_resets_at > 0:
                anchor_7d_ts = float(rl.secondary_resets_at)
            elif sched_entry.get("7d_reset_anchor_ts"):
                anchor_7d_ts = float(sched_entry["7d_reset_anchor_ts"])
            else:
                sync7_reset = (agent_sync.get("7d") or {}).get("resets_at")
                if sync7_reset:
                    try:
                        anchor_7d_ts = float(sync7_reset)
                    except (TypeError, ValueError):
                        anchor_7d_ts = None

            win7_cycle_start: float | None = None
            cycle_reset_sec: int | None = None
            prev_cycle_eff = 0
            has_gap_7d = False
            if anchor_7d_ts is not None and anchor_7d_ts > 0.0:
                last_reset = anchor_7d_ts + math.floor((now - anchor_7d_ts) / WEEK_SECONDS) * WEEK_SECONDS
                next_reset = last_reset + WEEK_SECONDS
                win7_cycle_start = last_reset
                cycle_reset_sec = max(0, int(next_reset - now))
                win7_limit_events = [ev for ev in quota_events if last_reset <= ev.timestamp <= (now + 60.0)]
                win7_eff = sum(_effective_quota_tokens(ev) for ev in win7_limit_events)
                prev_cycle_eff = sum(
                    _effective_quota_tokens(ev)
                    for ev in quota_events
                    if (last_reset - WEEK_SECONDS) <= ev.timestamp < last_reset
                )
                if ag_multi_acct and not ag_account_unknown:
                    _, has_gap_7d = filter_events_for_account(
                        res.events,
                        acct_entry,
                        last_reset,
                        now,
                        config.antigravity_accounts,
                    )
                if claude_gpt_events:
                    cg7_eff = sum(
                        _effective_quota_tokens(ev)
                        for ev in claude_gpt_events
                        if last_reset <= ev.timestamp <= (now + 60.0)
                    )
                    ag_claude_7d_left = max(0.0, 100.0 - min(100.0, (cg7_eff / max(1, win7_budget)) * 100.0))
            else:
                win7_limit_events = win7_events
                win7_eff = sum(_effective_quota_tokens(ev) for ev in win7_events)
                if ag_multi_acct and not ag_account_unknown:
                    _, has_gap_7d = filter_events_for_account(
                        res.events,
                        acct_entry,
                        win7_start,
                        now,
                        config.antigravity_accounts,
                    )
                if claude_gpt_events:
                    cg7_eff = sum(
                        _effective_quota_tokens(ev)
                        for ev in claude_gpt_events
                        if ev.timestamp >= win7_start
                    )
                    ag_claude_7d_left = max(0.0, 100.0 - min(100.0, (cg7_eff / max(1, win7_budget)) * 100.0))

            sync7 = _eval_quota_sync(agent_sync.get("7d"), quota_events, win7_budget, now)
            win7_pct, win7_left, win7_eff_left, win7_reset, win7_state, win7_stale_age = (
                _resolve_live_or_fallback_window(
                    agent_id=res.agent_id,
                    used_percent=rl.secondary_used_percent if rl is not None else None,
                    resets_at=rl.secondary_resets_at if rl is not None else None,
                    written_at=rl_written_at,
                    source=rl_source,
                    stale_threshold_sec=CLAUDE_7D_STALE_SEC,
                    sync_val=sync7,
                    events=quota_events,
                    window_events=win7_limit_events,
                    raw_tokens=win7_tokens,
                    eff_tokens=win7_eff,
                    budget=win7_budget,
                    now=now,
                    window_sec=None if res.agent_id == "codex" and rl is not None else WEEK_SECONDS,
                    fallback_reset_sec=cycle_reset_sec,
                )
            )
            if ag_account_unknown or (has_gap_7d and sync7 is None):
                win7_state = "account_unknown"

            if res.agent_id == "antigravity" and ag_account_unknown:
                ag_account_unknown_flag = True

            if res.agent_id == "antigravity" and win7_cycle_start is not None:
                ag_prior_weeks_eff = []
                if ag_multi_acct and acct_entry is not None and not ag_account_unknown:
                    raw_ivs = acct_entry.get("intervals") or acct_entry.get("active_intervals") or []
                    iv_starts = [
                        float(iv[0])
                        for iv in raw_ivs
                        if isinstance(iv, (list, tuple)) and iv and iv[0] is not None
                    ]
                    acct_history_start: float | None = min(iv_starts) if iv_starts else None
                else:
                    acct_history_start = min((ev.timestamp for ev in quota_events), default=None)
                if acct_history_start is not None:
                    for wk_idx in (1, 2, 3):
                        w_lo = win7_cycle_start - wk_idx * WEEK_SECONDS
                        if acct_history_start > w_lo:
                            continue
                        w_hi = w_lo + WEEK_SECONDS
                        wk_sum = sum(
                            _effective_quota_tokens(ev)
                            for ev in quota_events
                            if w_lo <= ev.timestamp < w_hi
                        )
                        if wk_sum >= 50_000:
                            ag_prior_weeks_eff.append(wk_sum)

            # Per-model share of Antigravity Gemini usage for current range window
            if res.agent_id == "antigravity":
                share_source = (
                    win5_limit_events
                    if rng in ("5h", "today")
                    else (win7_limit_events if rng == "7d" else [ev for ev in quota_events if ev.timestamp >= start_ts])
                )
                by_mod_eff: dict[str, int] = {}
                for ev in share_source:
                    eff_val = _effective_quota_tokens(ev)
                    if eff_val > 0:
                        m_name = pretty_model_name(ev.model)
                        by_mod_eff[m_name] = by_mod_eff.get(m_name, 0) + eff_val
                tot_mod_eff = sum(by_mod_eff.values())
                if tot_mod_eff > 0:
                    ag_model_shares = [
                        (m_name, (toks / tot_mod_eff) * 100.0, toks)
                        for m_name, toks in sorted(by_mod_eff.items(), key=lambda kv: kv[1], reverse=True)
                    ]

            if win7_cycle_start is not None and not ag_account_unknown and (
                res.agent_id in config.quota_reset_schedule or (res.agent_id == "antigravity" and acct_entry is not None)
            ):
                shown_7d_left = win7_left if win7_state in ("live", "stale", "synced") else win7_eff_left
                self._log_rollover_cycle(
                    agent_id=res.agent_id if not active_acct_id else f"antigravity:{active_acct_id}",
                    now_ts=now,
                    last_reset_ts=win7_cycle_start,
                    next_reset_ts=win7_cycle_start + WEEK_SECONDS,
                    prev_cycle_eff=prev_cycle_eff,
                    cur_cycle_eff=win7_eff,
                    left_pct=shown_7d_left,
                )

            # Update cached last_snapshot on active Antigravity account
            if ag_multi_acct and acct_entry is not None and not ag_account_unknown:
                shown5_left = win5_left if win5_state in ("live", "stale", "synced") else win5_eff_left
                shown7_left = win7_left if win7_state in ("live", "stale", "synced") else win7_eff_left
                acct_entry["last_snapshot"] = {
                    "seen_at": now,
                    "5h_left_percent": round(float(shown5_left), 2),
                    "5h_resets_at": win5_block_end or ((now + win5_reset) if win5_reset is not None else None),
                    "5h_state": win5_state,
                    "7d_left_percent": round(float(shown7_left), 2),
                    "7d_resets_at": (win7_cycle_start + WEEK_SECONDS) if win7_cycle_start else ((now + win7_reset) if win7_reset is not None else None),
                    "7d_state": win7_state,
                }

            # Rolling 30-day and all-time windows
            win30_events = [ev for ev in quota_events if ev.timestamp >= win30_start]
            win30_tokens = sum(ev.total_tokens for ev in win30_events)
            win30_uncached = sum(ev.input_tokens + ev.cache_write_tokens + ev.output_tokens for ev in win30_events)
            win30_cr = sum(ev.cache_read_tokens for ev in win30_events)
            win30_eff = sum(_effective_quota_tokens(ev) for ev in win30_events)
            win30_eff_left = max(0.0, 100.0 - min(100.0, (win30_eff / win30_budget) * 100.0))

            all_time_eff = sum(_effective_quota_tokens(ev) for ev in quota_events)
            all_time_eff_left = max(0.0, 100.0 - min(100.0, (all_time_eff / all_time_budget) * 100.0))

            has_live_quota = (win5_state == "live" or win7_state == "live")
            if ag_account_unknown:
                win30_state = "account_unknown"
                all_time_state = "account_unknown"
            else:
                win30_state = "cli_only" if res.agent_id == "claude" else "est"
                all_time_state = win30_state

            pro_5h_left: float | None = None
            pro_5h_state = "unsynced"
            pro_5h_age: int | None = None
            pro_5h_reset: int | None = None
            pro_7d_left: float | None = None
            pro_7d_state = "unsynced"
            pro_7d_age: int | None = None
            pro_7d_reset: int | None = None
            pro_5h_hint = False
            pro_7d_hint = False
            if res.agent_id == "claude":
                pro_sync = (
                    config.quota_sync.get("claude_pro::primary")
                    or config.quota_sync.get("claude_pro")
                    or {}
                )
                pro_5h_left, pro_5h_state, pro_5h_age, pro_5h_reset = _eval_claude_pro_sync(
                    pro_sync.get("5h"), now
                )
                pro_7d_left, pro_7d_state, pro_7d_age, pro_7d_reset = _eval_claude_pro_sync(
                    pro_sync.get("7d"), now
                )
                pro_5h_hint = (
                    pro_5h_state in ("reset",)
                    or (pro_5h_state in ("synced", "stale") and (pro_5h_age or 0) >= 3 * 3600)
                )
                pro_7d_hint = (
                    pro_7d_state in ("reset",)
                    or (pro_7d_state in ("synced", "stale") and (pro_7d_age or 0) >= 3 * 3600)
                )

            # Today's usage (since local midnight)
            today_events = [ev for ev in res.events if ev.timestamp >= today_start]
            today_toks = sum(ev.total_tokens for ev in today_events)
            today_uncached = sum(ev.input_tokens + ev.cache_write_tokens + ev.output_tokens for ev in today_events)
            today_cr = sum(ev.cache_read_tokens for ev in today_events)
            today_cost = sum(
                estimate_cost(
                    ev.model,
                    ev.input_tokens,
                    ev.cache_read_tokens,
                    ev.cache_write_tokens,
                    ev.output_tokens,
                    overrides=overrides,
                    agent_id=res.agent_id,
                )
                for ev in today_events
            )

            burn_tokens = sum(ev.total_tokens for ev in res.events if ev.timestamp >= burn_start)
            burn_tpm = (burn_tokens / 15.0) if burn_tokens > 0 else 0.0

            snap = AgentSnapshot(
                agent_id=res.agent_id,
                display_name=res.display_name,
                badge=res.badge,
                accent_color=res.accent_color,
                status=res.status,
                is_active=res.is_active,
                has_logs=res.has_logs,
                turns=len(filtered),
                input_tokens=a_in,
                cache_read_tokens=a_cr,
                cache_write_tokens=a_cw,
                output_tokens=a_out,
                total_tokens=a_tot,
                estimated_cost_usd=a_cost,
                last_activity_ts=last_act,
                watched_paths=res.watched_paths,
                files_scanned=res.files_scanned,
                models=models_sorted[:6],
                recent_sessions=sessions_sorted,
                rate_limits=res.rate_limits,
                has_live_quota=has_live_quota,
                all_time_tokens=all_time_tokens,
                all_time_uncached_tokens=all_time_uncached,
                all_time_cache_read_tokens=all_time_cr,
                all_time_cost_usd=all_time_cost,
                window_5h_tokens=win5_tokens,
                window_5h_uncached_tokens=win5_uncached,
                window_5h_cache_read_tokens=win5_cr,
                window_5h_effective_tokens=win5_eff,
                window_5h_effective_left_percent=win5_eff_left,
                window_5h_budget=win5_budget,
                window_5h_percent=win5_pct,
                window_5h_left_percent=win5_left,
                window_5h_reset_sec=win5_reset,
                window_7d_tokens=win7_tokens,
                window_7d_uncached_tokens=win7_uncached,
                window_7d_cache_read_tokens=win7_cr,
                window_7d_effective_tokens=win7_eff,
                window_7d_effective_left_percent=win7_eff_left,
                window_7d_budget=win7_budget,
                window_7d_percent=win7_pct,
                window_7d_left_percent=win7_left,
                window_7d_reset_sec=win7_reset,
                window_30d_tokens=win30_tokens,
                window_30d_uncached_tokens=win30_uncached,
                window_30d_cache_read_tokens=win30_cr,
                window_30d_effective_tokens=win30_eff,
                window_30d_budget=win30_budget,
                window_30d_effective_left_percent=win30_eff_left,
                all_time_effective_tokens=all_time_eff,
                all_time_budget=all_time_budget,
                all_time_effective_left_percent=all_time_eff_left,
                window_5h_quota_state=win5_state,
                window_7d_quota_state=win7_state,
                window_30d_quota_state=win30_state,
                all_time_quota_state=all_time_state,
                window_5h_stale_age_sec=win5_stale_age,
                window_7d_stale_age_sec=win7_stale_age,
                window_7d_cycle_start_ts=win7_cycle_start,
                window_5h_block_start_ts=win5_block_start,
                window_5h_block_end_ts=win5_block_end,
                claude_pro_5h_state=pro_5h_state,
                claude_pro_5h_left_percent=pro_5h_left,
                claude_pro_5h_age_sec=pro_5h_age,
                claude_pro_5h_reset_sec=pro_5h_reset,
                claude_pro_7d_state=pro_7d_state,
                claude_pro_7d_left_percent=pro_7d_left,
                claude_pro_7d_age_sec=pro_7d_age,
                claude_pro_7d_reset_sec=pro_7d_reset,
                claude_pro_5h_sync_hint=pro_5h_hint,
                claude_pro_7d_sync_hint=pro_7d_hint,
                active_account_id=active_acct_id,
                active_account_label=active_acct_label,
                last_event_ts=res.last_event_ts or (last_act or 0.0),
                antigravity_claude_5h_left_percent=ag_claude_5h_left,
                antigravity_claude_7d_left_percent=ag_claude_7d_left,
                antigravity_model_shares=ag_model_shares,
                today_tokens=today_toks,
                today_uncached_tokens=today_uncached,
                today_cache_read_tokens=today_cr,
                today_cost_usd=today_cost,
                burn_rate_tpm=burn_tpm,
                error=res.error,
            )
            snapshots.append(snap)

            total_in += a_in
            total_cr += a_cr
            total_cw += a_cw
            total_out += a_out
            total_turns += len(filtered)
            total_cost += a_cost
            if res.is_active:
                any_active = True

        total_tokens = total_in + total_cr + total_cw + total_out
        prompt_total = total_in + total_cr + total_cw
        cache_hit = (total_cr / prompt_total) if prompt_total > 0 else 0.0
        agent_keys = [s.agent_id for s in snapshots]
        buckets = _build_buckets(rng, now, all_filtered_events, agent_keys=agent_keys)
        projects_list: list[ProjectBreakdown] = []
        for pname, pb in sorted(project_map.items(), key=lambda kv: int(kv[1]["tokens"]), reverse=True)[:8]:
            p_tok = int(pb["tokens"])
            if p_tok <= 0:
                continue
            by_ag: dict[str, int] = pb["by_agent"]
            top_ag = max(by_ag.items(), key=lambda kv: kv[1])[0] if by_ag else ""
            meta_top = PROVIDER_MAP.get(top_ag)
            projects_list.append(
                ProjectBreakdown(
                    project=pname,
                    total_tokens=p_tok,
                    estimated_cost_usd=float(pb["cost"]),
                    turns=int(pb["turns"]),
                    share_pct=(p_tok / total_tokens) * 100.0 if total_tokens > 0 else 0.0,
                    top_agent=top_ag,
                    accent_color=meta_top.accent_color if meta_top is not None else "#60A5FA",
                )
            )
        account_rows, usage_pool = self._build_account_rows_and_pool(
            config=config,
            snapshots=snapshots,
            events_by_agent=events_by_agent,
            prior_weeks_eff=ag_prior_weeks_eff,
            ag_account_unknown=ag_account_unknown_flag,
            now=now,
        )
        smart_switch_advice = compute_smart_switch_advice(account_rows)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        return AggregatedReport(
            time_range=rng,
            generated_at=now,
            scan_duration_ms=elapsed_ms,
            total_tokens=total_tokens,
            total_input_tokens=total_in,
            total_cache_read_tokens=total_cr,
            total_cache_write_tokens=total_cw,
            total_output_tokens=total_out,
            total_turns=total_turns,
            total_cost_usd=total_cost,
            cache_hit_ratio=cache_hit,
            any_active=any_active,
            daily_token_goal=config.daily_token_goal,
            agents=snapshots,
            buckets=buckets,
            projects=projects_list,
            account_rows=account_rows,
            usage_pool=usage_pool,
            smart_switch_advice=smart_switch_advice,
        )

    def _apply_row_prefs(self, row: AccountQuotaRow, config: AppConfig) -> AccountQuotaRow:
        prefs = config.provider_prefs.get(row.row_key) or {}
        if not isinstance(prefs, dict):
            return row
        if prefs.get("display_name"):
            row.display_name = str(prefs["display_name"])
        if prefs.get("short_label"):
            row.short_label = str(prefs["short_label"])[:6]
        if prefs.get("color"):
            row.accent_color = str(prefs["color"])
        if "show_in_popup" in prefs:
            row.show_in_popup = bool(prefs["show_in_popup"])
        if "show_in_pill" in prefs:
            row.show_in_pill = bool(prefs["show_in_pill"])
        if "notifications" in prefs:
            row.notifications_enabled = bool(prefs["notifications"])
        if "decimals" in prefs:
            row.decimals = bool(prefs["decimals"])
        if prefs.get("pill_mode"):
            row.pill_mode = str(prefs["pill_mode"])
        return row

    def _build_account_rows_and_pool(
        self,
        *,
        config: AppConfig,
        snapshots: list[AgentSnapshot],
        events_by_agent: dict[str, list[UsageEvent]],
        prior_weeks_eff: list[int],
        ag_account_unknown: bool,
        now: float,
    ) -> tuple[list[AccountQuotaRow], UsagePoolSummary | None]:
        """Build multi-account quota rows keyed by (provider, account) plus optional 'ALL' pool."""
        by_id = {s.agent_id: s for s in snapshots}
        rows: list[AccountQuotaRow] = []
        ag_rows_for_pool: list[AccountQuotaRow] = []

        # 1. Antigravity accounts (keyed per signed-in / seeded account)
        ag_snap = by_id.get("antigravity")
        ag_accts = config.antigravity_accounts or {}
        if ag_snap is not None or ag_accts:
            ag_events_raw = events_by_agent.get("antigravity", [])
            if ag_account_unknown:
                unk_w5 = _make_window_state(
                    window_key="5h",
                    left_percent=None,
                    used_eff=0,
                    budget=ag_snap.window_5h_budget if ag_snap else 38_000_000,
                    reset_sec=None,
                    resets_at=None,
                    window_start_ts=None,
                    duration_sec=SESSION_BLOCK_5H_SEC,
                    state="account_unknown",
                    now=now,
                    provider_for_reset_text="antigravity",
                    is_active_account=True,
                )
                unk_w7 = _make_window_state(
                    window_key="7d",
                    left_percent=None,
                    used_eff=0,
                    budget=ag_snap.window_7d_budget if ag_snap else DEFAULT_AG_7D_BUDGET,
                    reset_sec=None,
                    resets_at=None,
                    window_start_ts=None,
                    duration_sec=WEEK_SECONDS,
                    state="account_unknown",
                    now=now,
                    provider_for_reset_text="antigravity",
                    is_active_account=True,
                )
                rows.append(
                    self._apply_row_prefs(
                        AccountQuotaRow(
                            row_key="antigravity::unknown",
                            provider="antigravity",
                            account_id="unknown",
                            display_name="Antigravity",
                            short_label="AG",
                            accent_color="#5B9CF6",
                            pool_kind="gemini",
                            is_active_account=False,
                            is_primary=True,
                            is_working=False,
                            status_word="Account unknown",
                            w5h=unk_w5,
                            w7d=unk_w7,
                            unconfigured_fix="Sign in to Antigravity to attribute quota",
                        ),
                        config,
                    )
                )

            if ag_accts:
                for idx, (acct_key, acct_entry) in enumerate(ag_accts.items(), 1):
                    if not isinstance(acct_entry, dict):
                        continue
                    is_active_acct = bool(ag_snap and ag_snap.active_account_id == acct_key)
                    disp_name = str(acct_entry.get("display_name") or acct_key)
                    short_lbl = str(acct_entry.get("short_label") or f"AG{idx}")
                    col = str(acct_entry.get("color") or "#5B9CF6")
                    is_prim = bool(acct_entry.get("is_primary", idx == 1))
                    b5 = int(acct_entry.get("budget_5h") or (ag_snap.window_5h_budget if ag_snap else 38_000_000))
                    b7 = int(acct_entry.get("budget_7d") or DEFAULT_AG_7D_BUDGET)
                    prev_b7 = acct_entry.get("prev_budget_7d")
                    shrank = bool(acct_entry.get("allowance_shrank", False)) or (
                        prev_b7 is not None and int(prev_b7) > int(b7 * 1.15)
                    )

                    if is_active_acct and ag_snap is not None:
                        s5 = ag_snap.window_5h_quota_state
                        l5 = ag_snap.window_5h_left_percent if s5 in ("live", "stale", "synced") else ag_snap.window_5h_effective_left_percent
                        r5_sec = ag_snap.window_5h_reset_sec
                        r5_at = ag_snap.window_5h_block_end_ts or ((now + r5_sec) if r5_sec is not None else None)
                        w5_start = ag_snap.window_5h_block_start_ts
                        if r5_at is not None and now >= r5_at:
                            s5, l5, r5_sec = "reset", 100.0, None
                        w5_state = _make_window_state(
                            window_key="5h",
                            left_percent=None if s5 == "account_unknown" else l5,
                            used_eff=ag_snap.window_5h_effective_tokens,
                            budget=b5,
                            reset_sec=r5_sec,
                            resets_at=r5_at,
                            window_start_ts=w5_start,
                            duration_sec=SESSION_BLOCK_5H_SEC,
                            state=s5,
                            now=now,
                            provider_for_reset_text="antigravity",
                            is_active_account=True,
                        )

                        s7 = ag_snap.window_7d_quota_state
                        l7 = ag_snap.window_7d_left_percent if s7 in ("live", "stale", "synced") else ag_snap.window_7d_effective_left_percent
                        r7_sec = ag_snap.window_7d_reset_sec
                        w7_start = ag_snap.window_7d_cycle_start_ts
                        r7_at = (w7_start + WEEK_SECONDS) if w7_start else ((now + r7_sec) if r7_sec is not None else None)
                        w7_state = _make_window_state(
                            window_key="7d",
                            left_percent=None if s7 == "account_unknown" else l7,
                            used_eff=ag_snap.window_7d_effective_tokens,
                            budget=b7,
                            reset_sec=r7_sec,
                            resets_at=r7_at,
                            window_start_ts=w7_start,
                            duration_sec=WEEK_SECONDS,
                            state=s7,
                            now=now,
                            provider_for_reset_text="antigravity",
                            is_active_account=True,
                            prior_weeks_eff=prior_weeks_eff,
                        )
                        is_working = bool(ag_snap.last_event_ts > 0 and (now - ag_snap.last_event_ts) <= 60.0)
                        st_word = "Last refresh failed" if ag_snap.error else ("Account unknown" if s5 == "account_unknown" else "Connected")
                        cg_note = ""
                        if ag_snap.antigravity_claude_5h_left_percent < 99.9 or ag_snap.antigravity_claude_7d_left_percent < 99.9:
                            cg_note = (
                                f"Claude/GPT pool: {100.0 - ag_snap.antigravity_claude_5h_left_percent:.0f}% 5h"
                                f" · {100.0 - ag_snap.antigravity_claude_7d_left_percent:.0f}% 7d used"
                            )
                        acct_evs_active, _ = filter_events_for_account(
                            ag_events_raw, acct_entry, 0.0, now, ag_accts
                        )
                        gem_evs_active = [ev for ev in acct_evs_active if is_gemini_model(ev.model)]
                        spark_active = _build_daily_eff_sparkline(gem_evs_active, now, days=7)
                        runway_active, runway_sec_active = _compute_runway(gem_evs_active, w5_state, now)
                        hist30_active = _build_cycle_history(
                            gem_evs_active, b5, b7, now, 30, config.pricing_overrides, "antigravity"
                        )
                        hist_all_active = _build_cycle_history(
                            gem_evs_active, b5, b7, now, None, config.pricing_overrides, "antigravity"
                        )
                        row = AccountQuotaRow(
                            row_key=f"antigravity::{acct_key}",
                            provider="antigravity",
                            account_id=acct_key,
                            display_name=f"Antigravity · {disp_name}",
                            short_label=short_lbl,
                            accent_color=col,
                            pool_kind="gemini",
                            is_active_account=True,
                            is_primary=is_prim,
                            is_working=is_working,
                            status_word=st_word,
                            last_seen_ts=now,
                            last_event_ts=ag_snap.last_event_ts,
                            w5h=w5_state,
                            w7d=w7_state,
                            model_shares=list(ag_snap.antigravity_model_shares),
                            show_in_popup=bool(acct_entry.get("show_in_popup", True)),
                            show_in_pill=bool(acct_entry.get("show_in_pill", True)),
                            notifications_enabled=bool(acct_entry.get("notifications", True)),
                            decimals=bool(acct_entry.get("decimals", False)),
                            pill_mode=str(acct_entry.get("pill_mode") or "global"),
                            allowance_shrank=shrank,
                            error=ag_snap.error,
                            secondary_pool_note=cg_note,
                            daily_sparkline=spark_active,
                            runway_text=runway_active,
                            runway_sec=runway_sec_active,
                            history_30d=hist30_active,
                            history_all=hist_all_active,
                        )
                    else:
                        # Inactive Antigravity account (B2): last known % + reset + "seen Xh ago", or "Reset · likely 100%"
                        last_snap = acct_entry.get("last_snapshot") if isinstance(acct_entry.get("last_snapshot"), dict) else {}
                        seen_at = float(last_snap.get("seen_at") or acct_entry.get("last_seen_ts") or 0.0)
                        age_sec = max(0, int(now - seen_at)) if seen_at > 0 else None

                        acct_evs, _ = filter_events_for_account(
                            ag_events_raw, acct_entry, 0.0, seen_at or now, ag_accts
                        )
                        gem_evs = [ev for ev in acct_evs if is_gemini_model(ev.model)]

                        # 5h inactive window
                        r5_at = last_snap.get("5h_resets_at")
                        if r5_at is None and acct_entry.get("5h_reset_anchor_ts"):
                            a5 = float(acct_entry["5h_reset_anchor_ts"])
                            r5_at = a5 + SESSION_BLOCK_5H_SEC
                        else:
                            r5_at = float(r5_at) if r5_at is not None else None
                        l5 = last_snap.get("5h_left_percent")
                        eff5_in = 0
                        w5_start_in: float | None = (r5_at - SESSION_BLOCK_5H_SEC) if r5_at else None
                        if l5 is None and gem_evs:
                            a5_raw = acct_entry.get("5h_reset_anchor_ts")
                            if a5_raw is not None:
                                a5_f = float(a5_raw)
                                b_evs = [ev for ev in gem_evs if a5_f <= ev.timestamp < (a5_f + SESSION_BLOCK_5H_SEC)]
                                eff5_in = sum(_effective_quota_tokens(ev) for ev in b_evs)
                                l5 = max(0.0, 100.0 - min(100.0, (eff5_in / max(1, b5)) * 100.0))
                        if r5_at is not None and now >= r5_at:
                            s5_in, l5_val, r5_sec_in = "reset", 100.0, None
                        elif l5 is not None:
                            s5_in = "inactive"
                            l5_val = float(l5)
                            r5_sec_in = max(0, int(r5_at - now)) if r5_at is not None else None
                        else:
                            s5_in, l5_val, r5_sec_in = "unsynced", None, None

                        w5_state = _make_window_state(
                            window_key="5h",
                            left_percent=l5_val,
                            used_eff=eff5_in,
                            budget=b5,
                            reset_sec=r5_sec_in,
                            resets_at=r5_at,
                            window_start_ts=w5_start_in,
                            duration_sec=SESSION_BLOCK_5H_SEC,
                            state=s5_in,
                            now=now,
                            provider_for_reset_text="antigravity",
                            is_active_account=False,
                            age_sec=age_sec,
                        )

                        # 7d inactive window
                        r7_at = last_snap.get("7d_resets_at")
                        w7_start_in: float | None = None
                        if r7_at is None and acct_entry.get("7d_reset_anchor_ts"):
                            a7 = float(acct_entry["7d_reset_anchor_ts"])
                            ref_t = seen_at or now
                            c_start = a7 + math.floor((ref_t - a7) / WEEK_SECONDS) * WEEK_SECONDS
                            w7_start_in = c_start
                            r7_at = c_start + WEEK_SECONDS
                        elif r7_at is not None:
                            r7_at = float(r7_at)
                            w7_start_in = r7_at - WEEK_SECONDS
                        l7 = last_snap.get("7d_left_percent")
                        eff7_in = 0
                        if l7 is None and gem_evs and w7_start_in is not None:
                            eff7_in = sum(
                                _effective_quota_tokens(ev)
                                for ev in gem_evs
                                if w7_start_in <= ev.timestamp < (r7_at or now)
                            )
                            l7 = max(0.0, 100.0 - min(100.0, (eff7_in / max(1, b7)) * 100.0))
                        if r7_at is not None and now >= r7_at:
                            s7_in, l7_val, r7_sec_in = "reset", 100.0, None
                        elif l7 is not None:
                            s7_in = "inactive"
                            l7_val = float(l7)
                            r7_sec_in = max(0, int(r7_at - now)) if r7_at is not None else None
                        else:
                            s7_in, l7_val, r7_sec_in = "unsynced", None, None

                        w7_state = _make_window_state(
                            window_key="7d",
                            left_percent=l7_val,
                            used_eff=eff7_in,
                            budget=b7,
                            reset_sec=r7_sec_in,
                            resets_at=r7_at,
                            window_start_ts=w7_start_in,
                            duration_sec=WEEK_SECONDS,
                            state=s7_in,
                            now=now,
                            provider_for_reset_text="antigravity",
                            is_active_account=False,
                            age_sec=age_sec,
                        )
                        spark_inactive = _build_daily_eff_sparkline(gem_evs, now, days=7)
                        row = AccountQuotaRow(
                            row_key=f"antigravity::{acct_key}",
                            provider="antigravity",
                            account_id=acct_key,
                            display_name=f"Antigravity · {disp_name}",
                            short_label=short_lbl,
                            accent_color=col,
                            pool_kind="gemini",
                            is_active_account=False,
                            is_primary=is_prim,
                            is_working=False,
                            status_word="Connected" if (l5 is not None or l7 is not None) else "Not checked yet",
                            last_seen_ts=seen_at or None,
                            last_event_ts=0.0,
                            w5h=w5_state,
                            w7d=w7_state,
                            show_in_popup=bool(acct_entry.get("show_in_popup", True)),
                            show_in_pill=bool(acct_entry.get("show_in_pill", False)),
                            notifications_enabled=bool(acct_entry.get("notifications", True)),
                            decimals=bool(acct_entry.get("decimals", False)),
                            pill_mode=str(acct_entry.get("pill_mode") or "global"),
                            allowance_shrank=shrank,
                            daily_sparkline=spark_inactive,
                            runway_text="",
                            runway_sec=None,
                            history_30d=_build_cycle_history(
                                gem_evs, b5, b7, now, 30, config.pricing_overrides, "antigravity"
                            ),
                            history_all=_build_cycle_history(
                                gem_evs, b5, b7, now, None, config.pricing_overrides, "antigravity"
                            ),
                        )

                    self._apply_row_prefs(row, config)
                    rows.append(row)
                    ag_rows_for_pool.append(row)
            elif ag_snap is not None and not ag_account_unknown:
                # Legacy unseeded Antigravity fallback row
                s5 = ag_snap.window_5h_quota_state
                l5 = ag_snap.window_5h_left_percent if s5 in ("live", "stale", "synced") else ag_snap.window_5h_effective_left_percent
                r5_at = ag_snap.window_5h_block_end_ts or ((now + ag_snap.window_5h_reset_sec) if ag_snap.window_5h_reset_sec is not None else None)
                w5_state = _make_window_state(
                    window_key="5h",
                    left_percent=l5,
                    used_eff=ag_snap.window_5h_effective_tokens,
                    budget=ag_snap.window_5h_budget,
                    reset_sec=ag_snap.window_5h_reset_sec,
                    resets_at=r5_at,
                    window_start_ts=ag_snap.window_5h_block_start_ts,
                    duration_sec=SESSION_BLOCK_5H_SEC,
                    state=s5,
                    now=now,
                    provider_for_reset_text="antigravity",
                    is_active_account=True,
                )
                s7 = ag_snap.window_7d_quota_state
                l7 = ag_snap.window_7d_left_percent if s7 in ("live", "stale", "synced") else ag_snap.window_7d_effective_left_percent
                w7_s = ag_snap.window_7d_cycle_start_ts
                r7_at = (w7_s + WEEK_SECONDS) if w7_s else ((now + ag_snap.window_7d_reset_sec) if ag_snap.window_7d_reset_sec is not None else None)
                w7_state = _make_window_state(
                    window_key="7d",
                    left_percent=l7,
                    used_eff=ag_snap.window_7d_effective_tokens,
                    budget=ag_snap.window_7d_budget,
                    reset_sec=ag_snap.window_7d_reset_sec,
                    resets_at=r7_at,
                    window_start_ts=w7_s,
                    duration_sec=WEEK_SECONDS,
                    state=s7,
                    now=now,
                    provider_for_reset_text="antigravity",
                    is_active_account=True,
                    prior_weeks_eff=prior_weeks_eff,
                )
                row = self._apply_row_prefs(
                    AccountQuotaRow(
                        row_key="antigravity::default",
                        provider="antigravity",
                        account_id="default",
                        display_name="Antigravity",
                        short_label="AG1",
                        accent_color="#5B9CF6",
                        pool_kind="gemini",
                        is_active_account=True,
                        is_primary=True,
                        is_working=bool(ag_snap.last_event_ts > 0 and (now - ag_snap.last_event_ts) <= 60.0),
                        status_word="Connected" if ag_snap.has_logs else "Not checked yet",
                        last_seen_ts=now,
                        last_event_ts=ag_snap.last_event_ts,
                        w5h=w5_state,
                        w7d=w7_state,
                        model_shares=list(ag_snap.antigravity_model_shares),
                        daily_sparkline=_build_daily_eff_sparkline(ag_events_raw, now, days=7),
                        runway_text=_compute_runway(ag_events_raw, w5_state, now)[0],
                        runway_sec=_compute_runway(ag_events_raw, w5_state, now)[1],
                        history_30d=_build_cycle_history(
                            ag_events_raw,
                            ag_snap.window_5h_budget,
                            ag_snap.window_7d_budget,
                            now,
                            30,
                            config.pricing_overrides,
                            "antigravity",
                        ),
                        history_all=_build_cycle_history(
                            ag_events_raw,
                            ag_snap.window_5h_budget,
                            ag_snap.window_7d_budget,
                            now,
                            None,
                            config.pricing_overrides,
                            "antigravity",
                        ),
                    ),
                    config,
                )
                rows.append(row)
                ag_rows_for_pool.append(row)

        # 2. Claude Pro multi-account rows (NOT proxy)
        cp_accts = config.claude_pro_accounts or {}
        for idx, (cp_id, cp_meta) in enumerate(cp_accts.items(), 1):
            if not isinstance(cp_meta, dict):
                continue
            sync_map = (
                config.quota_sync.get(f"claude_pro::{cp_id}")
                or (config.quota_sync.get("claude_pro") if cp_id == "primary" else None)
                or {}
            )
            l5, st5, age5, r5_sec = _eval_claude_pro_sync(sync_map.get("5h"), now)
            l7, st7, age7, r7_sec = _eval_claude_pro_sync(sync_map.get("7d"), now)
            e5 = sync_map.get("5h") if isinstance(sync_map.get("5h"), dict) else {}
            e7 = sync_map.get("7d") if isinstance(sync_map.get("7d"), dict) else {}
            r5_at = float(e5["resets_at"]) if e5.get("resets_at") else None
            r7_at = float(e7["resets_at"]) if e7.get("resets_at") else None
            hint5 = st5 == "reset" or (st5 in ("synced", "stale") and (age5 or 0) >= 3 * 3600)
            hint7 = st7 == "reset" or (st7 in ("synced", "stale") and (age7 or 0) >= 3 * 3600)
            # Readings from "Sign in with Claude" refresh on their own: no "sync again" nag.
            is_live = any(e.get("source") == "live" for e in (e5, e7))
            if is_live:
                hint5 = st5 == "reset"
                hint7 = st7 == "reset"
            w5_state = _make_window_state(
                window_key="5h",
                left_percent=l5,
                used_eff=0,
                budget=100,
                reset_sec=r5_sec,
                resets_at=r5_at,
                window_start_ts=(r5_at - SESSION_BLOCK_5H_SEC) if r5_at else None,
                duration_sec=SESSION_BLOCK_5H_SEC,
                state=st5,
                now=now,
                provider_for_reset_text="claude_pro",
                is_active_account=True,
                age_sec=age5,
                sync_hint_due=hint5,
            )
            w7_state = _make_window_state(
                window_key="7d",
                left_percent=l7,
                used_eff=0,
                budget=100,
                reset_sec=r7_sec,
                resets_at=r7_at,
                window_start_ts=(r7_at - WEEK_SECONDS) if r7_at else None,
                duration_sec=WEEK_SECONDS,
                state=st7,
                now=now,
                provider_for_reset_text="claude_pro",
                is_active_account=True,
                age_sec=age7,
                sync_hint_due=hint7,
            )
            if st5 == "unsynced" and st7 == "unsynced":
                cp_status = "Not synced"
            else:
                cp_ages = [a for a in (age5, age7) if a is not None]
                if cp_ages and is_live and min(cp_ages) <= CLAUDE_PRO_LIVE_FRESH_SEC:
                    plan_lbl = str(cp_meta.get("plan") or e5.get("plan") or e7.get("plan") or "Pro").strip() or "Pro"
                    cp_status = f"Live \u00b7 {plan_lbl}"
                else:
                    cp_status = f"Synced {_format_age_short(min(cp_ages))}" if cp_ages else "Not synced"
            cp_fix = (
                "Sign in with Claude in Settings > Claude Pro (or press Ctrl+Alt+U to type it in)"
                if cp_status == "Not synced"
                else ""
            )
            # Never plot local Claude Code (proxy) CLI tokens on Claude Pro OAuth quota rows.
            cp_sparkline: list[float] = []
            cp_row = self._apply_row_prefs(
                AccountQuotaRow(
                    row_key=f"claude_pro::{cp_id}",
                    provider="claude_pro",
                    account_id=cp_id,
                    display_name=str(cp_meta.get("display_name") or "Claude Pro"),
                    short_label=str(cp_meta.get("short_label") or f"CL{idx}"),
                    accent_color=str(cp_meta.get("color") or "#D97757"),
                    pool_kind="primary",
                    is_active_account=True,
                    is_primary=bool(cp_meta.get("is_primary", idx == 1)),
                    is_working=False,
                    status_word=cp_status,
                    last_seen_ts=float(e5.get("anchored_at") or e7.get("anchored_at") or 0.0) or None,
                    w5h=w5_state,
                    w7d=w7_state,
                    show_in_popup=bool(cp_meta.get("show_in_popup", True)),
                    show_in_pill=bool(cp_meta.get("show_in_pill", True)),
                    notifications_enabled=bool(cp_meta.get("notifications", True)),
                    decimals=bool(cp_meta.get("decimals", False)),
                    pill_mode=str(cp_meta.get("pill_mode") or "global"),
                    unconfigured_fix=cp_fix,
                    daily_sparkline=cp_sparkline,
                    runway_text="",
                ),
                config,
            )
            rows.append(cp_row)

        # 3. Codex row (A4 skipped; builds cleanly when Codex rate_limits or logs exist)
        cx_snap = by_id.get("codex")
        if cx_snap is not None:
            rl = cx_snap.rate_limits
            if rl is not None and rl.primary_used_percent is not None:
                r5_at = float(rl.resets_at) if rl.resets_at else None
                if r5_at is not None and now >= r5_at:
                    cx_st5, cx_l5, cx_r5_sec = "reset", 100.0, None
                else:
                    cx_st5 = "live"
                    cx_l5 = max(0.0, 100.0 - float(rl.primary_used_percent))
                    cx_r5_sec = max(0, int(r5_at - now)) if r5_at else None
                r7_at = float(rl.secondary_resets_at) if rl.secondary_resets_at else None
                if r7_at is not None and now >= r7_at:
                    cx_st7, cx_l7, cx_r7_sec = "reset", 100.0, None
                elif rl.secondary_used_percent is not None:
                    cx_st7 = "live"
                    cx_l7 = max(0.0, 100.0 - float(rl.secondary_used_percent))
                    cx_r7_sec = max(0, int(r7_at - now)) if r7_at else None
                else:
                    cx_st7, cx_l7, cx_r7_sec = "unsynced", None, None
                cx_status = "Last refresh failed" if cx_snap.error else "Connected"
                cx_fix = ""
            elif cx_snap.has_logs:
                cx_st5 = "est"
                cx_l5 = cx_snap.window_5h_effective_left_percent
                cx_r5_sec = cx_snap.window_5h_reset_sec
                r5_at = (now + cx_r5_sec) if cx_r5_sec is not None else None
                cx_st7 = "est"
                cx_l7 = cx_snap.window_7d_effective_left_percent
                cx_r7_sec = cx_snap.window_7d_reset_sec
                r7_at = (now + cx_r7_sec) if cx_r7_sec is not None else None
                cx_status = "Connected"
                cx_fix = ""
            else:
                cx_st5, cx_l5, cx_r5_sec, r5_at = "unsynced", None, None, None
                cx_st7, cx_l7, cx_r7_sec, r7_at = "unsynced", None, None, None
                cx_status = "Not signed in"
                cx_fix = "Run codex once to create ~/.codex/sessions logs"

            cx_evs = events_by_agent.get("codex", [])
            cx_w5 = _make_window_state(
                window_key="5h",
                left_percent=cx_l5,
                used_eff=cx_snap.window_5h_effective_tokens,
                budget=cx_snap.window_5h_budget,
                reset_sec=cx_r5_sec,
                resets_at=r5_at,
                window_start_ts=(r5_at - SESSION_BLOCK_5H_SEC) if r5_at else None,
                duration_sec=SESSION_BLOCK_5H_SEC,
                state=cx_st5,
                now=now,
                provider_for_reset_text="codex",
                is_active_account=True,
            )
            cx_row = self._apply_row_prefs(
                AccountQuotaRow(
                    row_key="codex::default",
                    provider="codex",
                    account_id="default",
                    display_name="Codex",
                    short_label="CX1",
                    accent_color="#34D399",
                    pool_kind="primary",
                    is_active_account=bool(cx_snap.is_active),
                    is_primary=True,
                    is_working=bool(cx_snap.last_event_ts > 0 and (now - cx_snap.last_event_ts) <= 60.0),
                    status_word=cx_status,
                    last_seen_ts=cx_snap.last_activity_ts,
                    last_event_ts=cx_snap.last_event_ts,
                    w5h=cx_w5,
                    w7d=_make_window_state(
                        window_key="7d",
                        left_percent=cx_l7,
                        used_eff=cx_snap.window_7d_effective_tokens,
                        budget=cx_snap.window_7d_budget,
                        reset_sec=cx_r7_sec,
                        resets_at=r7_at,
                        window_start_ts=(r7_at - WEEK_SECONDS) if r7_at else None,
                        duration_sec=WEEK_SECONDS,
                        state=cx_st7,
                        now=now,
                        provider_for_reset_text="codex",
                        is_active_account=True,
                    ),
                    show_in_popup=True,
                    show_in_pill=(cx_status == "Connected"),
                    unconfigured_fix=cx_fix,
                    error=cx_snap.error,
                    daily_sparkline=_build_daily_eff_sparkline(cx_evs, now, days=7),
                    runway_text=_compute_runway(cx_evs, cx_w5, now)[0],
                    runway_sec=_compute_runway(cx_evs, cx_w5, now)[1],
                    history_30d=_build_cycle_history(
                        cx_evs, cx_snap.window_5h_budget, cx_snap.window_7d_budget, now, 30, config.pricing_overrides, "codex"
                    ),
                    history_all=_build_cycle_history(
                        cx_evs, cx_snap.window_5h_budget, cx_snap.window_7d_budget, now, None, config.pricing_overrides, "codex"
                    ),
                ),
                config,
            )
            rows.append(cx_row)

        # 4. Usage Pool ('ALL') combining selected Antigravity accounts (B5)
        pool_cfg = config.ag_usage_pool if isinstance(config.ag_usage_pool, dict) else {}
        pool_summary: UsagePoolSummary | None = None
        if ag_rows_for_pool:
            selected_keys = [
                str(k).strip().lower()
                for k in (pool_cfg.get("accounts") or [])
                if str(k).strip()
            ]
            pool_candidates = [
                r for r in ag_rows_for_pool
                if (not selected_keys or r.account_id in selected_keys)
                and r.w5h.state != "account_unknown"
                and r.w7d.state != "account_unknown"
            ]
            if pool_candidates:
                def _window_used_and_cap(w: WindowQuotaState) -> tuple[int, int]:
                    cap = max(1, int(w.budget))
                    if w.state == "reset":
                        return (0, cap)
                    if w.state in ("synced", "live", "stale") and w.used_percent is not None:
                        u_pct = max(0.0, min(100.0, float(w.used_percent)))
                        return (int(round((u_pct / 100.0) * cap)), cap)
                    if w.used_eff > 0:
                        return (min(cap, int(w.used_eff)), cap)
                    if w.used_percent is not None:
                        u_pct = max(0.0, min(100.0, float(w.used_percent)))
                        return (int(round((u_pct / 100.0) * cap)), cap)
                    return (0, cap)

                pairs_5h = [_window_used_and_cap(r.w5h) for r in pool_candidates]
                pairs_7d = [_window_used_and_cap(r.w7d) for r in pool_candidates]
                tot_5h_used = sum(u for u, _ in pairs_5h)
                tot_5h_cap = sum(c for _, c in pairs_5h)
                tot_7d_used = sum(u for u, _ in pairs_7d)
                tot_7d_cap = sum(c for _, c in pairs_7d)

                comb_5h_used = round(max(0.0, min(100.0, (tot_5h_used / max(1, tot_5h_cap)) * 100.0)), 1)
                comb_7d_used = round(max(0.0, min(100.0, (tot_7d_used / max(1, tot_7d_cap)) * 100.0)), 1)

                best_5h_idx = max(
                    range(len(pool_candidates)),
                    key=lambda i: (pairs_5h[i][1] - pairs_5h[i][0], 100.0 - (pairs_5h[i][0] / max(1, pairs_5h[i][1])) * 100.0),
                )
                best_7d_idx = max(
                    range(len(pool_candidates)),
                    key=lambda i: (pairs_7d[i][1] - pairs_7d[i][0], 100.0 - (pairs_7d[i][0] / max(1, pairs_7d[i][1])) * 100.0),
                )
                best_5h_row = pool_candidates[best_5h_idx]
                best_7d_row = pool_candidates[best_7d_idx]
                best_5h_label = best_5h_row.display_name.replace("Antigravity · ", "")
                best_7d_label = best_7d_row.display_name.replace("Antigravity · ", "")
                best_left_5h = round(max(0.0, min(100.0, ((pairs_5h[best_5h_idx][1] - pairs_5h[best_5h_idx][0]) / max(1, pairs_5h[best_5h_idx][1])) * 100.0)), 1)

                pool_enabled = bool(pool_cfg.get("enabled", False))
                pool_pill = bool(pool_cfg.get("show_in_pill", False))
                pool_summary = UsagePoolSummary(
                    enabled=pool_enabled,
                    show_in_pill=pool_pill,
                    account_keys=[r.account_id for r in pool_candidates],
                    combined_5h_used_percent=comb_5h_used,
                    combined_7d_used_percent=comb_7d_used,
                    best_account_name=best_5h_label,
                    best_account_left_percent=best_left_5h,
                    best_5h_account_name=best_5h_label,
                    best_7d_account_name=best_7d_label,
                )
                if pool_enabled:
                    pool_w5 = _make_window_state(
                        window_key="5h",
                        left_percent=100.0 - comb_5h_used,
                        used_eff=tot_5h_used,
                        budget=tot_5h_cap,
                        reset_sec=best_5h_row.w5h.reset_sec,
                        resets_at=best_5h_row.w5h.resets_at,
                        window_start_ts=best_5h_row.w5h.window_start_ts,
                        duration_sec=SESSION_BLOCK_5H_SEC,
                        state="est",
                        now=now,
                        provider_for_reset_text="antigravity",
                        is_active_account=True,
                    )
                    pool_w5.best_room_label = best_5h_label
                    pool_w7 = _make_window_state(
                        window_key="7d",
                        left_percent=100.0 - comb_7d_used,
                        used_eff=tot_7d_used,
                        budget=tot_7d_cap,
                        reset_sec=best_7d_row.w7d.reset_sec,
                        resets_at=best_7d_row.w7d.resets_at,
                        window_start_ts=best_7d_row.w7d.window_start_ts,
                        duration_sec=WEEK_SECONDS,
                        state="est",
                        now=now,
                        provider_for_reset_text="antigravity",
                        is_active_account=True,
                    )
                    pool_w7.best_room_label = best_7d_label
                    pool_spark = [
                        sum(
                            r.daily_sparkline[i]
                            for r in pool_candidates
                            if len(r.daily_sparkline) > i
                        )
                        for i in range(7)
                    ]
                    pool_h30_cands = [r.history_30d for r in pool_candidates if r.history_30d.has_local_history]
                    pool_h30 = CycleHistorySummary(
                        has_local_history=bool(pool_h30_cands),
                        daily_eff=[
                            sum(h.daily_eff[i] for h in pool_h30_cands if len(h.daily_eff) > i)
                            for i in range(30)
                        ] if pool_h30_cands else [],
                        start_label=pool_h30_cands[0].start_label if pool_h30_cands else "",
                        end_label=pool_h30_cands[0].end_label if pool_h30_cands else "",
                        active_days=max((h.active_days for h in pool_h30_cands), default=0),
                        streak_days=max((h.streak_days for h in pool_h30_cands), default=0),
                        cycles_tracked=sum(h.cycles_tracked for h in pool_h30_cands),
                        near_limit_cycles=sum(h.near_limit_cycles for h in pool_h30_cands),
                        capped_cycles=sum(h.capped_cycles for h in pool_h30_cands),
                        peak_5h_pct=max((h.peak_5h_pct for h in pool_h30_cands), default=0.0),
                        peak_7d_pct=max((h.peak_7d_pct for h in pool_h30_cands), default=0.0),
                        total_tokens=sum(h.total_tokens for h in pool_h30_cands),
                        est_api_cost_usd=round(sum(h.est_api_cost_usd for h in pool_h30_cands), 2),
                    )
                    pool_hall_cands = [r.history_all for r in pool_candidates if r.history_all.has_local_history]
                    pool_hall = CycleHistorySummary(
                        has_local_history=bool(pool_hall_cands),
                        active_days=max((h.active_days for h in pool_hall_cands), default=0),
                        streak_days=max((h.streak_days for h in pool_hall_cands), default=0),
                        cycles_tracked=sum(h.cycles_tracked for h in pool_hall_cands),
                        near_limit_cycles=sum(h.near_limit_cycles for h in pool_hall_cands),
                        capped_cycles=sum(h.capped_cycles for h in pool_hall_cands),
                        peak_5h_pct=max((h.peak_5h_pct for h in pool_hall_cands), default=0.0),
                        peak_7d_pct=max((h.peak_7d_pct for h in pool_hall_cands), default=0.0),
                        total_tokens=sum(h.total_tokens for h in pool_hall_cands),
                        est_api_cost_usd=round(sum(h.est_api_cost_usd for h in pool_hall_cands), 2),
                    )
                    pool_row = self._apply_row_prefs(
                        AccountQuotaRow(
                            row_key="antigravity::pool_all",
                            provider="antigravity",
                            account_id="pool_all",
                            display_name="Antigravity Pool",
                            short_label="ALL",
                            accent_color="#5B9CF6",
                            pool_kind="pool",
                            is_active_account=True,
                            is_primary=False,
                            is_working=any(r.is_working for r in pool_candidates),
                            status_word="Connected",
                            w5h=pool_w5,
                            w7d=pool_w7,
                            show_in_popup=True,
                            show_in_pill=pool_pill,
                            daily_sparkline=pool_spark,
                            runway_text="",
                            runway_sec=None,
                            history_30d=pool_h30,
                            history_all=pool_hall,
                        ),
                        config,
                    )
                    rows.append(pool_row)

        # 5. Apply custom order from config.provider_order (E3)
        if config.provider_order:
            order_rank = {k: i for i, k in enumerate(config.provider_order)}
            base_n = len(order_rank) + len(rows)
            rows = [
                r for _, r in sorted(
                    enumerate(rows),
                    key=lambda item: order_rank.get(item[1].row_key, base_n + item[0]),
                )
            ]

        return (rows, pool_summary)
