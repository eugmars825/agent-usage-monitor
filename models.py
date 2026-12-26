from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class UsageEvent:
    """Single normalized LLM API turn / token-accounting event."""

    agent: str  # "claude" | "antigravity" | "gemini" | "codex"
    timestamp: float  # Unix epoch seconds (UTC)
    model: str
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    session_id: str = ""
    project: str = ""
    source_file: str = ""

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
            + self.output_tokens
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UsageEvent:
        return cls(
            agent=str(data.get("agent", "")),
            timestamp=float(data.get("timestamp", 0.0)),
            model=str(data.get("model", "unknown")),
            input_tokens=int(data.get("input_tokens", 0)),
            cache_read_tokens=int(data.get("cache_read_tokens", 0)),
            cache_write_tokens=int(data.get("cache_write_tokens", 0)),
            output_tokens=int(data.get("output_tokens", 0)),
            session_id=str(data.get("session_id", "")),
            project=str(data.get("project", "")),
            source_file=str(data.get("source_file", "")),
        )


@dataclass(slots=True)
class RateLimitInfo:
    """Optional rate-limit telemetry (Codex rollouts or Claude statusLine)."""

    primary_used_percent: float | None = None
    secondary_used_percent: float | None = None
    primary_label: str = "5h Window"
    secondary_label: str = "Weekly"
    resets_at: float | None = None
    secondary_resets_at: float | None = None
    written_at: float | None = None
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ModelBreakdown:
    """Aggregated token and cost summary for a single model."""

    model: str
    display_name: str
    turns: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SessionSummary:
    """Summary of a single conversation or coding session."""

    session_id: str
    title: str
    project: str
    last_timestamp: float
    turns: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    is_active: bool = False
    model: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AgentSnapshot:
    """Aggregated metrics and live state for one AI agent."""

    agent_id: str
    display_name: str
    badge: str
    accent_color: str
    status: str  # "Active" | "Idle" | "Ready (no logs)" | "Not found"
    is_active: bool = False
    has_logs: bool = False
    turns: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    last_activity_ts: float | None = None
    watched_paths: list[str] = field(default_factory=list)
    files_scanned: int = 0
    models: list[ModelBreakdown] = field(default_factory=list)
    recent_sessions: list[SessionSummary] = field(default_factory=list)
    rate_limits: RateLimitInfo | None = None
    has_live_quota: bool = False
    all_time_tokens: int = 0
    all_time_uncached_tokens: int = 0
    all_time_cache_read_tokens: int = 0
    all_time_cost_usd: float = 0.0
    window_5h_tokens: int = 0
    window_5h_uncached_tokens: int = 0
    window_5h_cache_read_tokens: int = 0
    window_5h_effective_tokens: int = 0
    window_5h_effective_left_percent: float = 100.0
    window_5h_budget: int = 5_000_000
    window_5h_percent: float = 0.0
    window_5h_left_percent: float = 100.0
    window_5h_reset_sec: int | None = None
    window_7d_tokens: int = 0
    window_7d_uncached_tokens: int = 0
    window_7d_cache_read_tokens: int = 0
    window_7d_effective_tokens: int = 0
    window_7d_effective_left_percent: float = 100.0
    window_7d_budget: int = 25_000_000
    window_7d_percent: float = 0.0
    window_7d_left_percent: float = 100.0
    window_7d_reset_sec: int | None = None
    window_30d_tokens: int = 0
    window_30d_uncached_tokens: int = 0
    window_30d_cache_read_tokens: int = 0
    window_30d_effective_tokens: int = 0
    window_30d_budget: int = 100_000_000
    window_30d_effective_left_percent: float = 100.0
    all_time_effective_tokens: int = 0
    all_time_budget: int = 100_000_000
    all_time_effective_left_percent: float = 100.0
    window_5h_quota_state: str = "est"  # "live" | "stale" | "synced" | "est" | "cli_only"
    window_7d_quota_state: str = "est"  # "live" | "stale" | "synced" | "est" | "cli_only"
    window_30d_quota_state: str = "est"  # "est" | "cli_only"
    all_time_quota_state: str = "est"  # "est" | "cli_only"
    window_5h_stale_age_sec: int | None = None
    window_7d_stale_age_sec: int | None = None
    window_7d_cycle_start_ts: float | None = None
    window_5h_block_start_ts: float | None = None
    window_5h_block_end_ts: float | None = None
    claude_pro_5h_state: str = "unsynced"  # "synced" | "stale" | "reset" | "unsynced"
    claude_pro_5h_left_percent: float | None = None
    claude_pro_5h_age_sec: int | None = None
    claude_pro_5h_reset_sec: int | None = None
    claude_pro_7d_state: str = "unsynced"  # "synced" | "stale" | "reset" | "unsynced"
    claude_pro_7d_left_percent: float | None = None
    claude_pro_7d_age_sec: int | None = None
    claude_pro_7d_reset_sec: int | None = None
    claude_pro_5h_sync_hint: bool = False
    claude_pro_7d_sync_hint: bool = False
    active_account_id: str = ""
    active_account_label: str = ""
    last_event_ts: float = 0.0
    antigravity_claude_5h_left_percent: float = 100.0
    antigravity_claude_7d_left_percent: float = 100.0
    antigravity_model_shares: list[tuple[str, float, int]] = field(default_factory=list)
    today_tokens: int = 0
    today_uncached_tokens: int = 0
    today_cache_read_tokens: int = 0
    today_cost_usd: float = 0.0
    burn_rate_tpm: float = 0.0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "display_name": self.display_name,
            "badge": self.badge,
            "accent_color": self.accent_color,
            "status": self.status,
            "is_active": self.is_active,
            "has_logs": self.has_logs,
            "turns": self.turns,
            "input_tokens": self.input_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "estimated_cost_usd": round(self.estimated_cost_usd, 6),
            "last_activity_ts": self.last_activity_ts,
            "watched_paths": self.watched_paths,
            "files_scanned": self.files_scanned,
            "models": [m.to_dict() for m in self.models],
            "recent_sessions": [s.to_dict() for s in self.recent_sessions],
            "rate_limits": self.rate_limits.to_dict() if self.rate_limits else None,
            "has_live_quota": self.has_live_quota,
            "all_time_tokens": self.all_time_tokens,
            "all_time_uncached_tokens": self.all_time_uncached_tokens,
            "all_time_cache_read_tokens": self.all_time_cache_read_tokens,
            "all_time_cost_usd": round(self.all_time_cost_usd, 6),
            "window_5h_tokens": self.window_5h_tokens,
            "window_5h_uncached_tokens": self.window_5h_uncached_tokens,
            "window_5h_cache_read_tokens": self.window_5h_cache_read_tokens,
            "window_5h_effective_tokens": self.window_5h_effective_tokens,
            "window_5h_effective_left_percent": round(self.window_5h_effective_left_percent, 2),
            "window_5h_budget": self.window_5h_budget,
            "window_5h_percent": round(self.window_5h_percent, 2),
            "window_5h_left_percent": round(self.window_5h_left_percent, 2),
            "window_5h_reset_sec": self.window_5h_reset_sec,
            "window_7d_tokens": self.window_7d_tokens,
            "window_7d_uncached_tokens": self.window_7d_uncached_tokens,
            "window_7d_cache_read_tokens": self.window_7d_cache_read_tokens,
            "window_7d_effective_tokens": self.window_7d_effective_tokens,
            "window_7d_effective_left_percent": round(self.window_7d_effective_left_percent, 2),
            "window_7d_budget": self.window_7d_budget,
            "window_7d_percent": round(self.window_7d_percent, 2),
            "window_7d_left_percent": round(self.window_7d_left_percent, 2),
            "window_7d_reset_sec": self.window_7d_reset_sec,
            "window_30d_tokens": self.window_30d_tokens,
            "window_30d_uncached_tokens": self.window_30d_uncached_tokens,
            "window_30d_cache_read_tokens": self.window_30d_cache_read_tokens,
            "window_30d_effective_tokens": self.window_30d_effective_tokens,
            "window_30d_budget": self.window_30d_budget,
            "window_30d_effective_left_percent": round(self.window_30d_effective_left_percent, 2),
            "all_time_effective_tokens": self.all_time_effective_tokens,
            "all_time_budget": self.all_time_budget,
            "all_time_effective_left_percent": round(self.all_time_effective_left_percent, 2),
            "window_5h_quota_state": self.window_5h_quota_state,
            "window_7d_quota_state": self.window_7d_quota_state,
            "window_30d_quota_state": self.window_30d_quota_state,
            "all_time_quota_state": self.all_time_quota_state,
            "window_5h_stale_age_sec": self.window_5h_stale_age_sec,
            "window_7d_stale_age_sec": self.window_7d_stale_age_sec,
            "window_7d_cycle_start_ts": self.window_7d_cycle_start_ts,
            "window_5h_block_start_ts": self.window_5h_block_start_ts,
            "window_5h_block_end_ts": self.window_5h_block_end_ts,
            "claude_pro_5h_state": self.claude_pro_5h_state,
            "claude_pro_5h_left_percent": self.claude_pro_5h_left_percent,
            "claude_pro_5h_age_sec": self.claude_pro_5h_age_sec,
            "claude_pro_5h_reset_sec": self.claude_pro_5h_reset_sec,
            "claude_pro_7d_state": self.claude_pro_7d_state,
            "claude_pro_7d_left_percent": self.claude_pro_7d_left_percent,
            "claude_pro_7d_age_sec": self.claude_pro_7d_age_sec,
            "claude_pro_7d_reset_sec": self.claude_pro_7d_reset_sec,
            "claude_pro_5h_sync_hint": self.claude_pro_5h_sync_hint,
            "claude_pro_7d_sync_hint": self.claude_pro_7d_sync_hint,
            "active_account_id": self.active_account_id,
            "active_account_label": self.active_account_label,
            "last_event_ts": self.last_event_ts,
            "antigravity_claude_5h_left_percent": round(self.antigravity_claude_5h_left_percent, 2),
            "antigravity_claude_7d_left_percent": round(self.antigravity_claude_7d_left_percent, 2),
            "antigravity_model_shares": [
                {"model": m, "share_pct": round(pct, 1), "eff_tokens": int(tok)}
                for m, pct, tok in self.antigravity_model_shares
            ],
            "today_tokens": self.today_tokens,
            "today_uncached_tokens": self.today_uncached_tokens,
            "today_cache_read_tokens": self.today_cache_read_tokens,
            "today_cost_usd": round(self.today_cost_usd, 6),
            "burn_rate_tpm": round(self.burn_rate_tpm, 1),
            "error": self.error,
        }


def snapshot_range_metrics(snap: AgentSnapshot, time_range: str) -> tuple[int, int, int, str]:
    """Return (total_tokens, uncached_tokens, cache_read_tokens, short_label) for a time range."""
    rng = (time_range or "5h").lower()
    if rng == "5h":
        return (
            snap.window_5h_tokens,
            snap.window_5h_uncached_tokens,
            snap.window_5h_cache_read_tokens,
            "5h",
        )
    if rng == "7d":
        return (
            snap.window_7d_tokens,
            snap.window_7d_uncached_tokens,
            snap.window_7d_cache_read_tokens,
            "7d",
        )
    if rng == "30d":
        return (
            snap.window_30d_tokens,
            snap.window_30d_uncached_tokens,
            snap.window_30d_cache_read_tokens,
            "30d",
        )
    if rng == "today":
        return (
            snap.today_tokens,
            snap.today_uncached_tokens,
            snap.today_cache_read_tokens,
            "Today",
        )
    return (
        snap.all_time_tokens or snap.total_tokens,
        snap.all_time_uncached_tokens,
        snap.all_time_cache_read_tokens,
        "All",
    )


def _resolve_window_quota_state(raw_state: str, has_live_quota: bool) -> str:
    state = (raw_state or "est").lower()
    if has_live_quota and state == "est":
        return "live"
    return state


def snapshot_claude_pro_limit(
    snap: AgentSnapshot,
    time_range: str,
) -> tuple[float | None, str, int | None, int | None]:
    """Return (left_percent, state, age_sec, reset_sec) for split Claude Pro quota."""
    rng = (time_range or "5h").lower()
    if rng in ("5h", "today"):
        return (
            snap.claude_pro_5h_left_percent,
            (snap.claude_pro_5h_state or "unsynced").lower(),
            snap.claude_pro_5h_age_sec,
            snap.claude_pro_5h_reset_sec,
        )
    if rng == "7d":
        return (
            snap.claude_pro_7d_left_percent,
            (snap.claude_pro_7d_state or "unsynced").lower(),
            snap.claude_pro_7d_age_sec,
            snap.claude_pro_7d_reset_sec,
        )
    return (None, "unsupported", None, None)


def snapshot_limit_detail(
    snap: AgentSnapshot,
    time_range: str,
) -> tuple[float, int, int, int, int | None, str, int | None, str]:
    """Return (left_percent, used_eff, budget, raw_tokens, reset_sec, quota_state, stale_age_sec, short_label)."""
    rng = (time_range or "5h").lower()
    if rng in ("5h", "today"):
        state = _resolve_window_quota_state(snap.window_5h_quota_state, snap.has_live_quota)
        pct = snap.window_5h_left_percent if state in ("live", "stale", "synced") else snap.window_5h_effective_left_percent
        reset_sec = snap.window_5h_reset_sec if state in ("live", "synced") else None
        return (
            float(pct),
            int(snap.window_5h_effective_tokens),
            int(snap.window_5h_budget),
            int(snap.window_5h_tokens),
            reset_sec,
            state,
            snap.window_5h_stale_age_sec if state == "stale" else None,
            "5h",
        )
    if rng == "7d":
        state = _resolve_window_quota_state(snap.window_7d_quota_state, snap.has_live_quota)
        pct = snap.window_7d_left_percent if state in ("live", "stale", "synced") else snap.window_7d_effective_left_percent
        reset_sec = snap.window_7d_reset_sec if state in ("live", "synced") else None
        return (
            float(pct),
            int(snap.window_7d_effective_tokens),
            int(snap.window_7d_budget),
            int(snap.window_7d_tokens),
            reset_sec,
            state,
            snap.window_7d_stale_age_sec if state == "stale" else None,
            "7d",
        )
    if rng == "30d":
        state = (snap.window_30d_quota_state or "est").lower()
        return (
            float(snap.window_30d_effective_left_percent),
            int(snap.window_30d_effective_tokens),
            int(snap.window_30d_budget),
            int(snap.window_30d_tokens),
            None,
            state,
            None,
            "30d",
        )
    state = (snap.all_time_quota_state or "est").lower()
    return (
        float(snap.all_time_effective_left_percent),
        int(snap.all_time_effective_tokens),
        int(snap.all_time_budget),
        int(snap.all_time_tokens or snap.total_tokens),
        None,
        state,
        None,
        "All",
    )


def snapshot_limit_metrics(
    snap: AgentSnapshot,
    time_range: str,
) -> tuple[float, int, int, int, int | None, bool, str]:
    """Return (left_percent, used_effective_tokens, budget, raw_tokens, reset_sec, is_live, short_label)."""
    pct, used_eff, budget, raw_toks, reset_sec, state, _age, short_label = snapshot_limit_detail(snap, time_range)
    return (
        pct,
        used_eff,
        budget,
        raw_toks,
        reset_sec,
        state == "live",
        short_label,
    )


@dataclass(slots=True)
class TimeBucket:
    """Time-series stacked bucket across agents."""

    label: str
    start_ts: float
    end_ts: float
    by_agent: dict[str, int] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return sum(self.by_agent.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "total_tokens": self.total_tokens,
            "by_agent": dict(self.by_agent),
        }


@dataclass(slots=True)
class WindowQuotaState:
    """Normalized quota & pacing telemetry for a 5h or 7d window."""

    window_key: str  # "5h" | "7d"
    used_percent: float | None = None
    left_percent: float | None = None
    used_eff: int = 0
    budget: int = 0
    reset_sec: int | None = None
    resets_at: float | None = None
    window_start_ts: float | None = None
    window_duration_sec: float = 18000.0
    state: str = "est"  # "live" | "synced" | "est" | "stale" | "reset" | "account_unknown" | "unsynced" | "inactive"
    age_sec: int | None = None
    sync_hint_due: bool = False
    elapsed_frac: float | None = None
    pace_delta_pct: float | None = None
    projected_low_pct: float | None = None
    projected_high_pct: float | None = None
    week_vs_usual_pct: float | None = None
    reset_display: str = ""
    dot_color: str = "grey"  # "green" | "amber" | "red" | "grey"
    best_room_label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CycleHistorySummary:
    """Real local 30d or lifetime quota-cycle history (zero fabricated caps)."""

    has_local_history: bool = False
    daily_eff: list[float] = field(default_factory=list)
    start_label: str = ""
    end_label: str = ""
    active_days: int = 0
    streak_days: int = 0
    cycles_tracked: int = 0
    near_limit_cycles: int = 0
    capped_cycles: int = 0
    peak_5h_pct: float = 0.0
    peak_7d_pct: float = 0.0
    total_tokens: int = 0
    est_api_cost_usd: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AccountQuotaRow:
    """Multi-account quota row keyed by (provider, account)."""

    row_key: str  # e.g. "antigravity::alex@example.com" | "claude_pro::primary" | "codex::default"
    provider: str
    account_id: str
    display_name: str
    short_label: str
    accent_color: str
    pool_kind: str = "primary"  # "gemini" | "claude_gpt" | "primary" | "pool"
    is_active_account: bool = True
    is_primary: bool = True
    is_working: bool = False
    status_word: str = "Not checked yet"
    last_seen_ts: float | None = None
    last_event_ts: float = 0.0
    w5h: WindowQuotaState = field(default_factory=lambda: WindowQuotaState(window_key="5h"))
    w7d: WindowQuotaState = field(default_factory=lambda: WindowQuotaState(window_key="7d", window_duration_sec=604800.0))
    model_shares: list[tuple[str, float, int]] = field(default_factory=list)
    show_in_popup: bool = True
    show_in_pill: bool = True
    notifications_enabled: bool = True
    decimals: bool = False
    pill_mode: str = "global"
    unconfigured_fix: str = ""
    allowance_shrank: bool = False
    error: str | None = None
    secondary_pool_note: str = ""
    daily_sparkline: list[float] = field(default_factory=list)
    runway_text: str = ""
    runway_sec: float | None = None
    history_30d: CycleHistorySummary = field(default_factory=CycleHistorySummary)
    history_all: CycleHistorySummary = field(default_factory=CycleHistorySummary)

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_key": self.row_key,
            "provider": self.provider,
            "account_id": self.account_id,
            "display_name": self.display_name,
            "short_label": self.short_label,
            "accent_color": self.accent_color,
            "pool_kind": self.pool_kind,
            "is_active_account": self.is_active_account,
            "is_primary": self.is_primary,
            "is_working": self.is_working,
            "status_word": self.status_word,
            "last_seen_ts": self.last_seen_ts,
            "last_event_ts": self.last_event_ts,
            "w5h": self.w5h.to_dict(),
            "w7d": self.w7d.to_dict(),
            "model_shares": [
                {"model": m, "share_pct": round(p, 1), "eff_tokens": int(t)}
                for m, p, t in self.model_shares
            ],
            "show_in_popup": self.show_in_popup,
            "show_in_pill": self.show_in_pill,
            "notifications_enabled": self.notifications_enabled,
            "decimals": self.decimals,
            "pill_mode": self.pill_mode,
            "unconfigured_fix": self.unconfigured_fix,
            "allowance_shrank": self.allowance_shrank,
            "error": self.error,
            "secondary_pool_note": self.secondary_pool_note,
            "daily_sparkline": list(self.daily_sparkline),
            "runway_text": self.runway_text,
            "runway_sec": self.runway_sec,
            "history_30d": self.history_30d.to_dict(),
            "history_all": self.history_all.to_dict(),
        }


@dataclass(slots=True)
class UsagePoolSummary:
    """Combined Antigravity account pool ('ALL') summary."""

    enabled: bool = False
    show_in_pill: bool = False
    account_keys: list[str] = field(default_factory=list)
    combined_5h_used_percent: float | None = None
    combined_7d_used_percent: float | None = None
    best_account_name: str = ""
    best_account_left_percent: float | None = None
    best_5h_account_name: str = ""
    best_7d_account_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ProjectBreakdown:
    """Aggregated token and cost breakdown for a single project."""

    project: str
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    turns: int = 0
    share_pct: float = 0.0
    top_agent: str = ""
    accent_color: str = "#60A5FA"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AggregatedReport:
    """Complete snapshot consumed by the tray icon, UI flyout, and JSON export."""

    time_range: str  # "today" | "7d" | "30d" | "all"
    generated_at: float
    scan_duration_ms: float
    total_tokens: int = 0
    total_input_tokens: int = 0
    total_cache_read_tokens: int = 0
    total_cache_write_tokens: int = 0
    total_output_tokens: int = 0
    total_turns: int = 0
    total_cost_usd: float = 0.0
    cache_hit_ratio: float = 0.0
    any_active: bool = False
    daily_token_goal: int = 5_000_000
    agents: list[AgentSnapshot] = field(default_factory=list)
    buckets: list[TimeBucket] = field(default_factory=list)
    projects: list[ProjectBreakdown] = field(default_factory=list)
    account_rows: list[AccountQuotaRow] = field(default_factory=list)
    usage_pool: UsagePoolSummary | None = None
    smart_switch_advice: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "time_range": self.time_range,
            "generated_at": self.generated_at,
            "scan_duration_ms": round(self.scan_duration_ms, 2),
            "total_tokens": self.total_tokens,
            "total_input_tokens": self.total_input_tokens,
            "total_cache_read_tokens": self.total_cache_read_tokens,
            "total_cache_write_tokens": self.total_cache_write_tokens,
            "total_output_tokens": self.total_output_tokens,
            "total_turns": self.total_turns,
            "total_cost_usd": round(self.total_cost_usd, 6),
            "cache_hit_ratio": round(self.cache_hit_ratio, 4),
            "any_active": self.any_active,
            "daily_token_goal": self.daily_token_goal,
            "agents": [a.to_dict() for a in self.agents],
            "buckets": [b.to_dict() for b in self.buckets],
            "projects": [p.to_dict() for p in self.projects],
            "account_rows": [r.to_dict() for r in self.account_rows],
            "usage_pool": self.usage_pool.to_dict() if self.usage_pool else None,
            "smart_switch_advice": dict(self.smart_switch_advice) if self.smart_switch_advice else None,
        }
