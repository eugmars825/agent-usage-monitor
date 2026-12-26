from __future__ import annotations

import json
import os
import re
import sys
import time
import winreg
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from providers import (
    PROVIDER_MAP,
    default_budgets,
    default_enabled_ids,
    default_pinned_ids,
)

APP_NAME = "AIAgentUsageMonitor"
APP_TITLE = "AI Usage Monitor"
APP_VERSION = "2.4.0"

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "AIAgentUsageMonitor"

AGENT_IDS = tuple(PROVIDER_MAP.keys())
DEFAULT_5H_BUDGETS = default_budgets()
VALID_GLASS_BACKDROPS = ("mica", "mica_alt", "acrylic", "solid")
DEFAULT_ANTIGRAVITY_7D_RESET_ANCHOR_TS = 1796538300.0  # 2026-12-06T06:25:00Z weekly reset anchor
DEFAULT_ANTIGRAVITY_5H_RESET_ANCHOR_TS = 1796711340.0  # 2026-12-08T06:29:00Z 5h session-block boundary
VALID_QUOTA_SYNC_KEYS = set(PROVIDER_MAP.keys()) | {"claude_pro"}
_SECRET_CONFIG_KEYS = frozenset({
    "access_token",
    "refresh_token",
    "id_token",
    "client_secret",
    "oauth_token",
    "cookie",
    "api_key",
    "session_key",
    "authorization",
    "bearer_token",
})


def strip_secret_keys(entry: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of entry with any OAuth token keys removed recursively."""
    cleaned: dict[str, Any] = {}
    for k, v in entry.items():
        if str(k).lower() in _SECRET_CONFIG_KEYS:
            continue
        if isinstance(v, dict):
            cleaned[k] = strip_secret_keys(v)
        else:
            cleaned[k] = v
    return cleaned


def is_valid_quota_sync_key(key: str) -> bool:
    """Return True if key identifies a valid provider or per-account quota_sync bucket."""
    if key in VALID_QUOTA_SYNC_KEYS:
        return True
    if key.startswith("claude_pro::") and len(key) > len("claude_pro::"):
        return True
    if key.startswith("antigravity::") and len(key) > len("antigravity::"):
        return True
    return False


def default_quota_reset_schedule() -> dict[str, dict[str, float]]:
    """Default recurring quota reset anchors for Antigravity windows."""
    return {
        "antigravity": {
            "7d_reset_anchor_ts": DEFAULT_ANTIGRAVITY_7D_RESET_ANCHOR_TS,
            "5h_reset_anchor_ts": DEFAULT_ANTIGRAVITY_5H_RESET_ANCHOR_TS,
        }
    }

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _resolve_app_and_data_dirs() -> tuple[Path, Path]:
    if getattr(sys, "frozen", False):
        app_dir = Path(sys.executable).resolve().parent
        candidate = app_dir / "data"
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return app_dir, candidate
        except OSError:
            local_app = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
            return app_dir, local_app / APP_NAME
    app_dir = Path(__file__).resolve().parent
    return app_dir, app_dir / "data"


APP_DIR, DATA_DIR = _resolve_app_and_data_dirs()
CONFIG_PATH = DATA_DIR / "config.json"


@dataclass
class AppConfig:
    """User preferences persisted in data/config.json."""

    refresh_interval_sec: int = 15
    daily_token_goal: int = 5_000_000
    pinned: bool = False
    time_range: str = "5h"
    display_mode: str = "usage"  # "usage" | "limit"
    active_tab: str = "priority"  # "priority" | "usage" | "limit"
    show_taskbar_bar: bool = True
    show_floating_bubble: bool = False
    bar_only_used: bool = True
    taskbar_x_offset: int = 0
    bar_theme: str = "glass"  # "transparent" | "glass" | "color"
    glass_backdrop: str = "mica"  # "mica" | "mica_alt" | "acrylic" | "solid"
    bar_color: str = "#161B22"
    bar_opacity: float = 0.90
    enabled_providers: list[str] = field(default_factory=default_enabled_ids)
    pinned_bar_providers: list[str] = field(default_factory=default_pinned_ids)
    openwebui_url: str = ""
    openwebui_api_key: str = ""
    agent_5h_budgets: dict[str, int] = field(default_factory=default_budgets)
    extra_paths: dict[str, list[str]] = field(default_factory=dict)
    pricing_overrides: dict[str, dict[str, float]] = field(default_factory=dict)
    quota_reset_schedule: dict[str, dict[str, float]] = field(default_factory=default_quota_reset_schedule)
    quota_sync: dict[str, dict[str, Any]] = field(default_factory=dict)
    quota_budget_schema_version: int = 3
    antigravity_accounts: dict[str, dict[str, Any]] = field(default_factory=dict)
    claude_pro_accounts: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {
            "primary": {
                "display_name": "Claude Pro",
                "short_label": "CL1",
                "color": "#D97757",
                "is_primary": True,
                "show_in_popup": True,
                "show_in_pill": True,
                "notifications": True,
                "decimals": False,
                "pill_mode": "global",
            }
        }
    )
    account_cards_primary: list[str] = field(default_factory=lambda: ["5h", "7d", "models"])
    account_cards_other: list[str] = field(default_factory=lambda: ["5h", "7d"])
    ag_usage_pool: dict[str, Any] = field(
        default_factory=lambda: {"enabled": False, "accounts": [], "show_in_pill": False}
    )
    pill_fixed_width: int = 0
    pill_unit: str = "used"  # "used" | "left"
    pill_readout_mode: str = "5h_weekly"  # "5h" | "5h_pace" | "5h_time" | "weekly" | "5h_weekly"
    pill_show_tiny_labels: bool = True
    pill_monochrome_dots: bool = False
    pill_ultra_compact: bool = False
    pill_compact_style: str = "icon"  # "icon" | "dot"
    pill_compact_scope: str = "all_active"  # "all_active" | "most_pertinent"
    pill_style: str = "warm_sand"  # "warm_sand" | "blend"
    pill_size: str = "default"  # "default" | "large" | "larger" | "max"
    pill_decimals: bool = False
    pill_floating_fallback: bool = True
    pill_dock_mode: str = "taskbar"  # "taskbar" | "top" | "left" | "right" | "bubble"
    pill_bubble_pos: list[int] | None = None
    pill_edge_offset: int = 0
    pill_drag_to_bubble: bool = True
    bubble_dock_edge: str = "right"  # "right" | "left" | "top" | "free"
    popup_draggable: bool = True
    popup_drag_pos: list[int] | None = None
    provider_prefs: dict[str, dict[str, Any]] = field(default_factory=dict)
    provider_order: list[str] = field(default_factory=list)
    dismissed_accounts: list[str] = field(default_factory=list)
    hide_unconfigured_providers: bool = True
    notifications_enabled: bool = True
    notify_levels: list[int] = field(default_factory=lambda: [50, 70, 80, 90, 95])
    notify_every_10pct: bool = False
    notify_on_reset: bool = True
    notify_weekly_unused: bool = True
    notify_allowance_shrank: bool = True

    def normalize(self) -> None:
        self.refresh_interval_sec = max(5, min(300, int(self.refresh_interval_sec or 15)))
        self.daily_token_goal = max(10_000, int(self.daily_token_goal or 5_000_000))
        if self.time_range not in {"5h", "today", "7d", "30d", "all"}:
            self.time_range = "5h"
        mode_map = {
            "current": "usage",
            "usage": "usage",
            "5h_limit": "limit",
            "weekly_limit": "limit",
            "limit": "limit",
        }
        self.display_mode = mode_map.get(str(self.display_mode or "").lower(), "usage")
        tab_map = {
            "priority": "priority",
            "overview": "priority",
            "limit": "limit",
            "30d": "usage",
            "lifetime": "usage",
            "all": "usage",
            "usage": "usage",
        }
        self.active_tab = tab_map.get(str(self.active_tab or "").lower(), "priority")
        if self.active_tab in ("priority", "limit"):
            self.display_mode = "limit"
        self.show_taskbar_bar = bool(self.show_taskbar_bar)
        self.show_floating_bubble = bool(self.show_floating_bubble)
        self.bar_only_used = bool(self.bar_only_used)
        self.taskbar_x_offset = max(-1400, min(600, int(self.taskbar_x_offset or 0)))

        if self.bar_theme not in {"transparent", "glass", "color"}:
            self.bar_theme = "glass"
        gb = str(self.glass_backdrop or "mica").strip().lower()
        self.glass_backdrop = gb if gb in VALID_GLASS_BACKDROPS else "mica"
        c = str(self.bar_color or "#161B22").strip()
        self.bar_color = c if _HEX_COLOR_RE.match(c) else "#161B22"
        try:
            op = float(self.bar_opacity)
        except (TypeError, ValueError):
            op = 0.90
        self.bar_opacity = max(0.20, min(1.0, op))

        # Preserve order, filter unknown IDs, ensure at least 1 enabled provider
        en_raw = self.enabled_providers if isinstance(self.enabled_providers, list) else []
        en_clean: list[str] = []
        for pid in en_raw:
            if pid in PROVIDER_MAP and pid not in en_clean:
                en_clean.append(pid)
        if not en_clean:
            en_clean = default_enabled_ids()
        self.enabled_providers = en_clean

        pin_raw = self.pinned_bar_providers if isinstance(self.pinned_bar_providers, list) else []
        pin_clean: list[str] = []
        for pid in pin_raw:
            if pid in PROVIDER_MAP and pid not in pin_clean:
                pin_clean.append(pid)
        if not pin_clean:
            pin_clean = [pid for pid in default_pinned_ids() if pid in en_clean] or en_clean[:4]
        self.pinned_bar_providers = pin_clean[:8]

        self.openwebui_url = str(self.openwebui_url or "").strip().rstrip("/")
        self.openwebui_api_key = str(self.openwebui_api_key or "").strip()

        raw_budgets = self.agent_5h_budgets if isinstance(self.agent_5h_budgets, dict) else {}
        cleaned_budgets: dict[str, int] = {}
        for agent, meta in PROVIDER_MAP.items():
            default_b = meta.default_5h_budget
            try:
                val = int(raw_budgets.get(agent, default_b) or default_b)
            except (TypeError, ValueError):
                val = default_b
            cleaned_budgets[agent] = max(10_000, val)
        self.agent_5h_budgets = cleaned_budgets

        cleaned_paths: dict[str, list[str]] = {}
        raw_paths = self.extra_paths if isinstance(self.extra_paths, dict) else {}
        for agent, vals in raw_paths.items():
            if isinstance(vals, str):
                vals = [vals]
            items = [str(p).strip() for p in (vals or []) if str(p).strip()]
            if items:
                cleaned_paths[agent] = items
        self.extra_paths = cleaned_paths
        if not isinstance(self.pricing_overrides, dict):
            self.pricing_overrides = {}

        cleaned_sched: dict[str, dict[str, float]] = {}
        raw_sched = self.quota_reset_schedule if isinstance(self.quota_reset_schedule, dict) else {}
        for agent, entry in raw_sched.items():
            if not isinstance(entry, dict) or agent not in PROVIDER_MAP:
                continue
            clean_entry: dict[str, float] = {}
            for k, v in entry.items():
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                if fv > 0.0:
                    clean_entry[str(k)] = fv
            if clean_entry:
                cleaned_sched[agent] = clean_entry
        self.quota_reset_schedule = cleaned_sched

        cleaned_sync: dict[str, dict[str, Any]] = {}
        raw_sync = self.quota_sync if isinstance(self.quota_sync, dict) else {}
        for agent, entry in raw_sync.items():
            if isinstance(entry, dict) and is_valid_quota_sync_key(str(agent)):
                cleaned_sync[str(agent)] = strip_secret_keys(entry)
        self.quota_sync = cleaned_sync

        try:
            self.quota_budget_schema_version = max(1, int(self.quota_budget_schema_version or 3))
        except (TypeError, ValueError):
            self.quota_budget_schema_version = 3

        if not isinstance(self.antigravity_accounts, dict):
            self.antigravity_accounts = {}
        else:
            cleaned_ag_accts: dict[str, dict[str, Any]] = {}
            for ak, av in self.antigravity_accounts.items():
                if isinstance(av, dict) and str(ak).strip():
                    cleaned_ag_accts[str(ak).strip().lower()] = dict(av)
            self.antigravity_accounts = cleaned_ag_accts

        if not isinstance(self.claude_pro_accounts, dict):
            self.claude_pro_accounts = {}
        else:
            cleaned_cp: dict[str, dict[str, Any]] = {}
            for ck, cv in self.claude_pro_accounts.items():
                if isinstance(cv, dict) and str(ck).strip():
                    cleaned_cp[str(ck).strip()] = strip_secret_keys(cv)
            self.claude_pro_accounts = cleaned_cp

        self.dismissed_accounts = sorted(
            {str(x).strip().lower() for x in (self.dismissed_accounts or []) if str(x).strip()}
        )

        valid_cards = {"5h", "7d", "models"}
        self.account_cards_primary = [
            str(c) for c in (self.account_cards_primary or []) if str(c) in valid_cards
        ] or ["5h", "7d", "models"]
        self.account_cards_other = [
            str(c) for c in (self.account_cards_other or []) if str(c) in valid_cards
        ] or ["5h", "7d"]

        raw_pool = self.ag_usage_pool if isinstance(self.ag_usage_pool, dict) else {}
        self.ag_usage_pool = {
            "enabled": bool(raw_pool.get("enabled", False)),
            "accounts": [str(a).strip().lower() for a in (raw_pool.get("accounts") or []) if str(a).strip()],
            "show_in_pill": bool(raw_pool.get("show_in_pill", False)),
        }

        try:
            fw = int(self.pill_fixed_width or 0)
        except (TypeError, ValueError):
            fw = 0
        self.pill_fixed_width = 0 if fw <= 0 else max(90, min(640, fw))
        if self.pill_unit not in {"used", "left"}:
            self.pill_unit = "used"
        if self.pill_readout_mode not in {"5h", "5h_pace", "5h_time", "weekly", "5h_weekly"}:
            self.pill_readout_mode = "5h_weekly"
        self.pill_show_tiny_labels = bool(self.pill_show_tiny_labels)
        self.pill_monochrome_dots = bool(self.pill_monochrome_dots)
        self.pill_ultra_compact = bool(self.pill_ultra_compact)
        if self.pill_compact_style not in {"icon", "dot"}:
            self.pill_compact_style = "icon"
        if self.pill_compact_scope not in {"all_active", "most_pertinent"}:
            self.pill_compact_scope = "all_active"
        if self.pill_style not in {"warm_sand", "blend"}:
            self.pill_style = "warm_sand"
        if self.pill_size not in {"default", "large", "larger", "max"}:
            self.pill_size = "default"
        self.pill_decimals = bool(self.pill_decimals)
        self.pill_floating_fallback = bool(self.pill_floating_fallback)
        dock_m = str(self.pill_dock_mode or "taskbar").strip().lower()
        bde = str(self.bubble_dock_edge or "right").strip().lower()
        if dock_m in {"top", "left", "right"}:
            bde = dock_m
            dock_m = "bubble"
        elif dock_m not in {"taskbar", "bubble"}:
            dock_m = "taskbar"
        self.pill_dock_mode = dock_m
        self.bubble_dock_edge = bde if bde in {"right", "left", "top", "free"} else "right"
        self.show_floating_bubble = (self.pill_dock_mode == "bubble")
        if isinstance(self.pill_bubble_pos, (list, tuple)) and len(self.pill_bubble_pos) == 2:
            try:
                self.pill_bubble_pos = [int(self.pill_bubble_pos[0]), int(self.pill_bubble_pos[1])]
            except (TypeError, ValueError):
                self.pill_bubble_pos = None
        else:
            self.pill_bubble_pos = None
        try:
            self.pill_edge_offset = max(-2000, min(2000, int(self.pill_edge_offset or 0)))
        except (TypeError, ValueError):
            self.pill_edge_offset = 0
        self.pill_drag_to_bubble = bool(self.pill_drag_to_bubble)
        self.popup_draggable = bool(self.popup_draggable)
        if (
            isinstance(self.popup_drag_pos, (list, tuple))
            and len(self.popup_drag_pos) == 2
        ):
            try:
                self.popup_drag_pos = [int(self.popup_drag_pos[0]), int(self.popup_drag_pos[1])]
            except (TypeError, ValueError):
                self.popup_drag_pos = None
        else:
            self.popup_drag_pos = None

        if not isinstance(self.provider_prefs, dict):
            self.provider_prefs = {}
        # Heal stale per-account "5h_weekly" overrides when account config says "global"
        if self.pill_readout_mode != "5h_weekly":
            for prefix, amap in (
                ("antigravity", self.antigravity_accounts),
                ("claude_pro", self.claude_pro_accounts),
            ):
                if not isinstance(amap, dict):
                    continue
                for ak, av in amap.items():
                    if not isinstance(av, dict):
                        continue
                    rk = f"{prefix}::{ak}"
                    pref = self.provider_prefs.get(rk)
                    if (
                        isinstance(pref, dict)
                        and str(av.get("pill_mode") or "global") == "global"
                        and str(pref.get("pill_mode") or "") == "5h_weekly"
                    ):
                        pref["pill_mode"] = "global"
        self.provider_order = [str(x).strip() for x in (self.provider_order or []) if str(x).strip()]
        self.hide_unconfigured_providers = bool(self.hide_unconfigured_providers)
        self.notifications_enabled = bool(self.notifications_enabled)
        lvls: list[int] = []
        for x in self.notify_levels or []:
            try:
                iv = int(x)
                if 1 <= iv <= 100 and iv not in lvls:
                    lvls.append(iv)
            except (TypeError, ValueError):
                continue
        self.notify_levels = sorted(lvls)
        self.notify_every_10pct = bool(self.notify_every_10pct)
        self.notify_on_reset = bool(self.notify_on_reset)
        self.notify_weekly_unused = bool(self.notify_weekly_unused)
        self.notify_allowance_shrank = bool(self.notify_allowance_shrank)

    def save(self, path: Path | None = None) -> None:
        self.normalize()
        target = path if path is not None else CONFIG_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        os.replace(tmp, target)

    def save_config_section(
        self,
        section_key: str,
        value: Any,
        path: Path | None = None,
    ) -> None:
        """Persist a single top-level config key without mutating unrelated keys in config.json."""
        setattr(self, section_key, value)
        target = path if path is not None else CONFIG_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        raw: dict[str, Any] = {}
        if target.exists():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
            except Exception:
                raw = {}
        raw[section_key] = value
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    def save_quota_sync(
        self,
        key: str,
        value: dict[str, Any],
        path: Path | None = None,
    ) -> None:
        """Persist a quota_sync entry without mutating any other key in config.json."""
        if not is_valid_quota_sync_key(key):
            raise ValueError(f"Unsupported quota_sync key: {key}")
        safe_val = strip_secret_keys(value) if isinstance(value, dict) else {}
        self.quota_sync[key] = safe_val
        target = path if path is not None else CONFIG_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        raw: dict[str, Any] = {}
        if target.exists():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
            except Exception:
                raw = {}
        sync_map = raw.get("quota_sync")
        if not isinstance(sync_map, dict):
            sync_map = {}
        sync_map[key] = dict(safe_val)
        raw["quota_sync"] = sync_map
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    @classmethod
    def load(cls, path: Path | None = None) -> AppConfig:
        target = path if path is not None else CONFIG_PATH
        if target.exists():
            try:
                raw: dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
                raw_schema = int(raw.get("quota_budget_schema_version", 1) or 1)
                raw_budgets = dict(raw.get("agent_5h_budgets") or default_budgets())
                if raw_schema < 2:
                    if int(raw_budgets.get("antigravity", 0) or 0) == 80_000_000:
                        raw_budgets["antigravity"] = 38_000_000
                    if int(raw_budgets.get("claude", 0) or 0) == 3_000_000:
                        raw_budgets["claude"] = 12_000_000
                elif raw_schema < 3:
                    if int(raw_budgets.get("antigravity", 0) or 0) in (80_000_000, 35_000_000):
                        raw_budgets["antigravity"] = 38_000_000

                raw_sched_val = raw.get("quota_reset_schedule")
                if isinstance(raw_sched_val, dict):
                    raw_sched: dict[str, dict[str, float]] = {
                        k: dict(v) for k, v in raw_sched_val.items() if isinstance(v, dict)
                    }
                else:
                    raw_sched = default_quota_reset_schedule()
                if raw_schema < 3:
                    ag_sched = raw_sched.setdefault("antigravity", {})
                    ag_sched.setdefault("7d_reset_anchor_ts", DEFAULT_ANTIGRAVITY_7D_RESET_ANCHOR_TS)
                    ag_sched.setdefault("5h_reset_anchor_ts", DEFAULT_ANTIGRAVITY_5H_RESET_ANCHOR_TS)

                raw_ag_accounts = raw.get("antigravity_accounts")
                if "antigravity_accounts" not in raw or not isinstance(raw_ag_accounts, dict):
                    from accounts import default_antigravity_accounts
                    raw_ag_accounts = default_antigravity_accounts()

                raw_cp_accounts = raw.get("claude_pro_accounts")
                if "claude_pro_accounts" not in raw or not isinstance(raw_cp_accounts, dict):
                    from accounts import default_claude_pro_accounts
                    raw_cp_accounts = default_claude_pro_accounts()

                raw_dock = str(raw.get("pill_dock_mode", "taskbar") or "taskbar").strip().lower()
                raw_bedge = str(raw.get("bubble_dock_edge", "right") or "right").strip().lower()
                cfg_show_bar = bool(raw.get("show_taskbar_bar", True))
                if raw_dock in {"top", "left", "right"}:
                    cfg_dock = "bubble"
                    raw_bedge = raw_dock
                elif raw_dock == "bubble":
                    cfg_dock = "bubble"
                elif raw.get("show_floating_bubble") is True and "pill_dock_mode" not in raw:
                    cfg_dock = "bubble"
                else:
                    cfg_dock = "taskbar"
                cfg_show_bubble = (cfg_dock == "bubble")

                cfg = cls(
                    refresh_interval_sec=int(raw.get("refresh_interval_sec", 15)),
                    daily_token_goal=int(raw.get("daily_token_goal", 5_000_000)),
                    pinned=bool(raw.get("pinned", False)),
                    time_range=str(raw.get("time_range", "5h")),
                    display_mode=str(raw.get("display_mode", "usage")),
                    active_tab=str(raw.get("active_tab", "priority")),
                    show_taskbar_bar=cfg_show_bar,
                    show_floating_bubble=cfg_show_bubble,
                    bar_only_used=bool(raw.get("bar_only_used", True)),
                    taskbar_x_offset=int(raw.get("taskbar_x_offset", 0)),
                    bar_theme=str(raw.get("bar_theme", "glass")),
                    glass_backdrop=str(raw.get("glass_backdrop", "mica")),
                    bar_color=str(raw.get("bar_color", "#161B22")),
                    bar_opacity=float(raw.get("bar_opacity", 0.90)),
                    enabled_providers=raw.get("enabled_providers") or default_enabled_ids(),
                    pinned_bar_providers=raw.get("pinned_bar_providers") or default_pinned_ids(),
                    openwebui_url=str(raw.get("openwebui_url", "")),
                    openwebui_api_key=str(raw.get("openwebui_api_key", "")),
                    agent_5h_budgets=raw_budgets,
                    extra_paths=raw.get("extra_paths") or {},
                    pricing_overrides=raw.get("pricing_overrides") or {},
                    quota_reset_schedule=raw_sched,
                    quota_sync=raw.get("quota_sync") or {},
                    quota_budget_schema_version=3,
                    antigravity_accounts=raw_ag_accounts,
                    claude_pro_accounts=raw_cp_accounts,
                    account_cards_primary=raw.get("account_cards_primary") or ["5h", "7d", "models"],
                    account_cards_other=raw.get("account_cards_other") or ["5h", "7d"],
                    ag_usage_pool=raw.get("ag_usage_pool") or {"enabled": False, "accounts": [], "show_in_pill": False},
                    pill_fixed_width=int(raw.get("pill_fixed_width", 0) or 0),
                    pill_unit=str(raw.get("pill_unit", "used")),
                    pill_readout_mode=str(raw.get("pill_readout_mode", "5h_weekly")),
                    pill_show_tiny_labels=bool(raw.get("pill_show_tiny_labels", True)),
                    pill_monochrome_dots=bool(raw.get("pill_monochrome_dots", False)),
                    pill_ultra_compact=bool(raw.get("pill_ultra_compact", False)),
                    pill_compact_style=str(raw.get("pill_compact_style", "icon")),
                    pill_compact_scope=str(raw.get("pill_compact_scope", "all_active")),
                    pill_style=str(raw.get("pill_style", "warm_sand")),
                    pill_size=str(raw.get("pill_size", "default")),
                    pill_decimals=bool(raw.get("pill_decimals", False)),
                    pill_floating_fallback=bool(raw.get("pill_floating_fallback", True)),
                    pill_dock_mode=cfg_dock,
                    pill_bubble_pos=raw.get("pill_bubble_pos"),
                    pill_edge_offset=int(raw.get("pill_edge_offset", 0) or 0),
                    pill_drag_to_bubble=bool(raw.get("pill_drag_to_bubble", True)),
                    bubble_dock_edge=raw_bedge,
                    popup_draggable=bool(raw.get("popup_draggable", True)),
                    popup_drag_pos=raw.get("popup_drag_pos"),
                    provider_prefs=raw.get("provider_prefs") or {},
                    provider_order=raw.get("provider_order") or [],
                    dismissed_accounts=raw.get("dismissed_accounts") if isinstance(raw.get("dismissed_accounts"), list) else [],
                    hide_unconfigured_providers=bool(raw.get("hide_unconfigured_providers", True)),
                    notifications_enabled=bool(raw.get("notifications_enabled", True)),
                    notify_levels=raw.get("notify_levels") if isinstance(raw.get("notify_levels"), list) else [50, 70, 80, 90, 95],
                    notify_every_10pct=bool(raw.get("notify_every_10pct", False)),
                    notify_on_reset=bool(raw.get("notify_on_reset", True)),
                    notify_weekly_unused=bool(raw.get("notify_weekly_unused", True)),
                    notify_allowance_shrank=bool(raw.get("notify_allowance_shrank", True)),
                )
                cfg.normalize()
                return cfg
            except Exception:
                pass
        from accounts import default_antigravity_accounts
        cfg = cls(antigravity_accounts=default_antigravity_accounts())
        cfg.normalize()
        return cfg


_WEEKDAY_MAP = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
_CLOCK_RE = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*([ap]m)?\s*$", re.IGNORECASE)
_WEEKDAY_CLOCK_RE = re.compile(
    r"^\s*(?:next\s+)?([a-z]+)(?:\s+at|\s*,)?\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)?\s*$",
    re.IGNORECASE,
)
_REL_UNIT_RE = re.compile(r"^\s*(?:in\s+)?((?:\d+\s*[dhm]\s*)+)\s*$", re.IGNORECASE)
_REL_PART_RE = re.compile(r"(\d+)\s*([dhm])", re.IGNORECASE)


def _parse_clock_hm(hour_s: str, min_s: str | None, ampm: str | None) -> tuple[int, int] | None:
    try:
        hr = int(hour_s)
        mn = int(min_s) if min_s is not None else 0
    except ValueError:
        return None
    if mn < 0 or mn > 59:
        return None
    if ampm:
        ap = ampm.lower()
        if hr < 1 or hr > 12:
            return None
        if ap == "am":
            hr = 0 if hr == 12 else hr
        else:
            hr = 12 if hr == 12 else hr + 12
    elif hr < 0 or hr > 23:
        return None
    return (hr, mn)


def _parse_next_future_reset(
    text: str,
    now_dt: datetime,
    max_sec: int,
    label: str,
) -> tuple[str | None, float | None]:
    raw = (text or "").strip()
    if not raw:
        return (None, None)

    raw = re.sub(r"^(?:resets\s+(?:at\s+|in\s+)?|at\s+)", "", raw, flags=re.IGNORECASE).strip()
    raw = re.sub(r"\bdays?\b", "d", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\b(?:hours?|hrs?)\b", "h", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\b(?:minutes?|mins?)\b", "m", raw, flags=re.IGNORECASE)

    now_ts = now_dt.timestamp()
    target_ts: float | None = None

    m_rel = _REL_UNIT_RE.match(raw)
    if m_rel:
        total_sec = 0
        for num_s, unit in _REL_PART_RE.findall(m_rel.group(1)):
            val = int(num_s)
            u = unit.lower()
            total_sec += val * (86400 if u == "d" else (3600 if u == "h" else 60))
        if total_sec > 0:
            target_ts = now_ts + total_sec

    if target_ts is None:
        m_wk = _WEEKDAY_CLOCK_RE.match(raw)
        if m_wk and m_wk.group(1).lower() in _WEEKDAY_MAP:
            wd = _WEEKDAY_MAP[m_wk.group(1).lower()]
            hm = _parse_clock_hm(m_wk.group(2), m_wk.group(3), m_wk.group(4))
            if hm is not None:
                for offset in range(0, 8):
                    cand = (now_dt + timedelta(days=offset)).replace(
                        hour=hm[0], minute=hm[1], second=0, microsecond=0
                    )
                    if cand.weekday() == wd and cand.timestamp() > now_ts:
                        target_ts = cand.timestamp()
                        break

    if target_ts is None:
        m_clk = _CLOCK_RE.match(raw)
        if m_clk:
            hm = _parse_clock_hm(m_clk.group(1), m_clk.group(2), m_clk.group(3))
            if hm is not None:
                cand = now_dt.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
                if cand.timestamp() <= now_ts:
                    cand = cand + timedelta(days=1)
                target_ts = cand.timestamp()

    if target_ts is None:
        return (f"Invalid {label} reset time (use e.g. 7:10 AM, Fri 6:00 AM, or 4h 19m)", None)

    ahead = target_ts - now_ts
    if ahead <= 0:
        return (f"{label} reset must be in the future", None)
    if ahead > max_sec:
        if max_sec <= 5 * 3600:
            return (f"Session reset cannot be more than 5h ahead (got {ahead / 3600:.1f}h)", None)
        return (f"Weekly reset cannot be more than 7d ahead (got {ahead / 86400:.1f}d)", None)
    return (None, float(target_ts))


def parse_claude_pro_sync_inputs(
    sess_used_str: str,
    sess_reset_str: str,
    week_used_str: str,
    week_reset_str: str,
    now_ts: float | None = None,
) -> tuple[str | None, dict[str, dict[str, Any]]]:
    """Validate and parse Session (5h) & Weekly (7d) Claude Pro sync dialog inputs."""
    cur_ts = float(now_ts if now_ts is not None else time.time())
    now_dt = datetime.fromtimestamp(cur_ts)
    result: dict[str, dict[str, Any]] = {}

    specs = [
        ("5h", "Session", 5 * 3600, sess_used_str, sess_reset_str),
        ("7d", "Weekly", 7 * 86400, week_used_str, week_reset_str),
    ]
    for win_key, label, max_sec, used_raw, reset_raw in specs:
        u_s = (used_raw or "").strip().rstrip("%").strip()
        r_s = (reset_raw or "").strip()
        if not u_s and not r_s:
            continue
        if not u_s:
            return (f"Enter {label} % used (0-100)", {})
        try:
            used_val = float(u_s)
        except ValueError:
            return (f"{label} % used must be a number between 0 and 100", {})
        if used_val < 0.0 or used_val > 100.0:
            return (f"{label} % used must be between 0 and 100", {})

        err, reset_ts = _parse_next_future_reset(r_s, now_dt, max_sec, label)
        if err:
            return (err, {})

        entry: dict[str, Any] = {
            "used_percent": round(used_val, 2),
            "left_percent": round(100.0 - used_val, 2),
            "anchored_at": cur_ts,
        }
        if reset_ts is not None:
            entry["resets_at"] = reset_ts
            entry["resets_label"] = r_s
        result[win_key] = entry

    if not result:
        return ("Enter at least Session or Weekly % used", {})
    return (None, result)


parse_quota_sync_inputs = parse_claude_pro_sync_inputs


def parse_token_goal(text: str, default: int = 5_000_000) -> int:
    """Parse human-entered token goal like '5M', '2.5M', '500K', or '5000000'."""
    s = (text or "").strip().upper().replace(",", "").replace(" ", "")
    if not s:
        return default
    mult = 1.0
    if s.endswith("B"):
        mult = 1_000_000_000.0
        s = s[:-1]
    elif s.endswith("M"):
        mult = 1_000_000.0
        s = s[:-1]
    elif s.endswith("K"):
        mult = 1_000.0
        s = s[:-1]
    try:
        val = int(float(s) * mult)
        return max(10_000, val)
    except ValueError:
        return default


def format_token_goal_input(val: int) -> str:
    """Format token goal concisely for settings input."""
    if val >= 1_000_000 and val % 1_000_000 == 0:
        return f"{val // 1_000_000}M"
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M"
    if val >= 1_000 and val % 1_000 == 0:
        return f"{val // 1_000}K"
    return str(val)


def _resolve_pythonw() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return str(exe)
    candidate = exe.with_name("pythonw.exe")
    if candidate.exists():
        return str(candidate)
    return str(exe)


def is_startup_enabled() -> bool:
    """Return True if Windows HKCU Run entry is registered."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_VALUE_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_startup_enabled(enabled: bool) -> bool:
    """Enable or disable automatic startup with Windows via HKCU Run key."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_REG_PATH,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_READ,
        ) as key:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{Path(sys.executable).resolve()}"'
                else:
                    pythonw = _resolve_pythonw()
                    main_py = str((APP_DIR / "main.py").resolve())
                    cmd = f'"{pythonw}" "{main_py}"'
                winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, RUN_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
