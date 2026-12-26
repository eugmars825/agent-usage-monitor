from __future__ import annotations

import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from models import UsageEvent
from providers import PROVIDER_MAP

DEFAULT_AG_5H_BUDGET = 38_000_000
DEFAULT_AG_7D_BUDGET = 120_000_000
DEFAULT_AG_30D_BUDGET = 520_000_000

ANTIGRAVITY_PLAN_TIERS: dict[str, dict[str, Any]] = {
    "free": {"label": "Free", "budget_5h": 16_400_000, "budget_7d": 62_000_000},
    "pro": {"label": "Google AI Pro", "budget_5h": 38_000_000, "budget_7d": 120_000_000},
    "ultra": {"label": "Google AI Ultra", "budget_5h": 380_000_000, "budget_7d": 3_900_000_000},
}


def detect_antigravity_plan_tier(acct_entry: dict[str, Any] | None) -> str:
    """Infer plan tier key ('free'|'pro'|'ultra') from an account entry."""
    if not isinstance(acct_entry, dict):
        return "pro"
    raw = str(acct_entry.get("plan_tier") or "").strip().lower()
    if raw in ANTIGRAVITY_PLAN_TIERS:
        return raw
    b7 = int(acct_entry.get("budget_7d") or DEFAULT_AG_7D_BUDGET)
    b5 = int(acct_entry.get("budget_5h") or DEFAULT_AG_5H_BUDGET)
    if b7 >= 1_000_000_000 or b5 >= 150_000_000:
        return "ultra"
    if b7 <= 80_000_000 and b5 <= 22_000_000:
        return "free"
    return "pro"


def default_label_from_email(email: str) -> str:
    """Return a readable default label from an email address (local-part before @)."""
    cleaned = (email or "").strip()
    if "@" in cleaned:
        local = cleaned.split("@", 1)[0].strip()
        if local:
            return local
    return cleaned or "Account"


def is_gemini_model(model: str) -> bool:
    """Return True if a model name belongs to the Gemini quota pool."""
    return "gemini" in (model or "").lower()


def is_claude_gpt_model(model: str) -> bool:
    """Return True if a non-empty model name belongs to Antigravity's Claude/GPT pool."""
    m = (model or "").strip()
    return bool(m) and not is_gemini_model(m)


def default_antigravity_accounts() -> dict[str, dict[str, Any]]:
    """Return empty Antigravity account map; signed-in accounts are discovered automatically."""
    return {}


def default_claude_pro_accounts() -> dict[str, dict[str, Any]]:
    """Seed the primary Claude Pro manual-sync account."""
    return {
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


def _next_ag_short_label(accounts: dict[str, dict[str, Any]]) -> str:
    used = {str(v.get("short_label") or "").upper() for v in accounts.values() if isinstance(v, dict)}
    idx = 1
    while f"AG{idx}" in used:
        idx += 1
    return f"AG{idx}"


def _open_interval_owner(accounts: dict[str, dict[str, Any]]) -> str | None:
    for key, entry in accounts.items():
        if not isinstance(entry, dict):
            continue
        for pair in entry.get("intervals") or []:
            if isinstance(pair, (list, tuple)) and len(pair) >= 2 and pair[1] is None:
                return key
    return None


def reconcile_antigravity_active_account(
    accounts: dict[str, dict[str, Any]],
    active_email: str,
    now_ts: float,
    dismissed_emails: set[str] | None = None,
) -> tuple[str | None, bool]:
    """Reconcile currently signed-in Antigravity email against per-account intervals and anchors.

    Returns (resolved_account_key_or_none, mutated). Never reuses another account's anchors.
    """
    norm = (active_email or "").strip().lower()
    if not norm:
        return (None, False)

    if dismissed_emails and norm in dismissed_emails and norm not in accounts:
        return (None, False)

    mutated = False
    open_key = _open_interval_owner(accounts)

    if open_key == norm and norm in accounts:
        entry = accounts[norm]
        prev_seen = float(entry.get("last_seen_ts") or 0.0)
        if now_ts > prev_seen:
            entry["last_seen_ts"] = float(now_ts)
            mutated = True
        return (norm, mutated)

    # Close any previously active account interval at its last_seen_ts (preserving any offline gap)
    if open_key is not None and open_key in accounts:
        prev_entry = accounts[open_key]
        prev_seen = float(prev_entry.get("last_seen_ts") or now_ts)
        close_ts = min(float(now_ts), prev_seen) if prev_seen > 0.0 else float(now_ts)
        intervals = list(prev_entry.get("intervals") or [])
        for pair in intervals:
            if isinstance(pair, list) and len(pair) >= 2 and pair[1] is None:
                pair[1] = max(float(pair[0]), close_ts)
        prev_entry["intervals"] = intervals
        mutated = True

    if norm not in accounts:
        # First/sole account attributes all historical events on this machine; subsequent accounts start fresh
        is_sole = len(accounts) == 0
        accounts[norm] = {
            "display_name": default_label_from_email(norm),
            "short_label": _next_ag_short_label(accounts),
            "color": "#5B9CF6",
            "budget_5h": DEFAULT_AG_5H_BUDGET,
            "budget_7d": DEFAULT_AG_7D_BUDGET,
            "5h_reset_anchor_ts": None,
            "7d_reset_anchor_ts": None,
            "intervals": [[0.0, None]] if is_sole else [[float(now_ts), None]],
            "last_seen_ts": float(now_ts),
            "is_primary": is_sole,
            "show_in_popup": True,
            "show_in_pill": True,
            "notifications": True,
            "decimals": False,
            "pill_mode": "global",
            "last_snapshot": {},
        }
        return (norm, True)

    entry = accounts[norm]
    intervals = list(entry.get("intervals") or [])
    if not any(isinstance(p, list) and len(p) >= 2 and p[1] is None for p in intervals):
        intervals.append([float(now_ts), None])
        entry["intervals"] = intervals
        mutated = True
    prev_seen = float(entry.get("last_seen_ts") or 0.0)
    if now_ts > prev_seen:
        entry["last_seen_ts"] = float(now_ts)
        mutated = True
    return (norm, mutated)


def _ts_in_intervals(ts: float, intervals: list[Any], now_ts: float) -> bool:
    hi_cap = float(now_ts) + 60.0
    for pair in intervals or []:
        if not isinstance(pair, (list, tuple)) or len(pair) < 2:
            continue
        try:
            lo = float(pair[0])
            hi = hi_cap if pair[1] is None else float(pair[1])
        except (TypeError, ValueError):
            continue
        if lo <= ts <= hi:
            return True
    return False


def filter_events_for_account(
    events: list[UsageEvent],
    account_entry: dict[str, Any] | None,
    window_start: float,
    now_ts: float,
    all_accounts: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[UsageEvent], bool]:
    """Filter events belonging to account_entry's intervals and detect unattributed gaps in window.

    Returns (attributed_events, has_unattributed_gap).
    """
    if account_entry is None:
        return ([], True)

    acct_intervals = list(account_entry.get("intervals") or [])
    is_sole_open = (
        len(all_accounts or {}) <= 1
        and any(isinstance(p, (list, tuple)) and len(p) >= 2 and p[1] is None for p in acct_intervals)
    )
    if is_sole_open:
        matched_sole = [ev for ev in events if ev.timestamp <= (now_ts + 60.0)]
        return (matched_sole, False)

    known_intervals: list[Any] = []
    for entry in (all_accounts or {}).values():
        if isinstance(entry, dict):
            known_intervals.extend(entry.get("intervals") or [])
    if not known_intervals:
        known_intervals = acct_intervals

    matched: list[UsageEvent] = []
    has_gap = False
    for ev in events:
        if _ts_in_intervals(ev.timestamp, acct_intervals, now_ts):
            matched.append(ev)
        elif window_start <= ev.timestamp <= (now_ts + 60.0):
            if not _ts_in_intervals(ev.timestamp, known_intervals, now_ts):
                has_gap = True
    return (matched, has_gap)


def _effective_gemini_tokens(ev: UsageEvent) -> int:
    return (
        int(ev.input_tokens)
        + int(round(int(ev.cache_read_tokens) * 0.10))
        + int(round(int(ev.cache_write_tokens) * 1.25))
        + int(ev.output_tokens)
    )


def calibrate_antigravity_from_sync(
    acct_entry: dict[str, Any] | None,
    quota_events: list[UsageEvent],
    used_5h_pct: float | None,
    resets_5h_ts: float | None,
    used_7d_pct: float | None,
    resets_7d_ts: float | None,
    now_ts: float,
) -> dict[str, Any]:
    """Update Antigravity reset anchors and calibrate 5h/7d budgets from a manual sync reading."""
    out = deepcopy(acct_entry) if isinstance(acct_entry, dict) else {}
    sec_5h = 5.0 * 3600.0
    sec_7d = 7.0 * 86400.0
    hi_cap = float(now_ts) + 60.0

    gem_evs = [ev for ev in (quota_events or []) if is_gemini_model(ev.model)]

    if resets_5h_ts is not None and float(resets_5h_ts) > 0.0:
        anchor_5h = float(resets_5h_ts) - sec_5h
        out["5h_reset_anchor_ts"] = anchor_5h
    else:
        anchor_5h = float(out["5h_reset_anchor_ts"]) if out.get("5h_reset_anchor_ts") else (float(now_ts) - sec_5h)

    if resets_7d_ts is not None and float(resets_7d_ts) > 0.0:
        anchor_7d = float(resets_7d_ts)
        out["7d_reset_anchor_ts"] = anchor_7d
        start_7d = anchor_7d - sec_7d
    else:
        existing_a7 = float(out["7d_reset_anchor_ts"]) if out.get("7d_reset_anchor_ts") else None
        if existing_a7 is not None and existing_a7 > 0.0:
            import math
            start_7d = existing_a7 + math.floor((float(now_ts) - existing_a7) / sec_7d) * sec_7d
        else:
            start_7d = float(now_ts) - sec_7d

    eff_5h = sum(
        _effective_gemini_tokens(ev)
        for ev in gem_evs
        if anchor_5h <= ev.timestamp <= hi_cap
    )
    eff_7d = sum(
        _effective_gemini_tokens(ev)
        for ev in gem_evs
        if start_7d <= ev.timestamp <= hi_cap
    )

    if used_5h_pct is not None and float(used_5h_pct) >= 5.0 and eff_5h >= 500_000:
        cal_5h = int(round(eff_5h / (float(used_5h_pct) / 100.0)))
        out["budget_5h"] = max(10_000_000, min(2_000_000_000, cal_5h))
    if used_7d_pct is not None and float(used_7d_pct) >= 5.0 and eff_7d >= 500_000:
        cal_7d = int(round(eff_7d / (float(used_7d_pct) / 100.0)))
        out["budget_7d"] = max(50_000_000, min(20_000_000_000, cal_7d))

    if out.get("budget_5h") or out.get("budget_7d"):
        out["plan_tier"] = detect_antigravity_plan_tier(out)
    return out


# ---------------------------------------------------------------------------
# Read-only local provider auto-discovery (1-click Connect Hub)
# ---------------------------------------------------------------------------
_DISCOVERY_ORDER = (
    "antigravity",
    "claude",
    "codex",
    "gemini",
    "opencode",
    "ollama",
    "openwebui",
)


def _count_files_capped(path: Path, suffixes: tuple[str, ...] = (), limit: int = 200) -> int:
    """Count matching files inside a directory without reading contents (read-only, capped)."""
    if not path.exists():
        return 0
    if path.is_file():
        return 1
    count = 0
    try:
        for _root, _dirs, files in os.walk(path):
            for name in files:
                if suffixes and not name.lower().endswith(suffixes):
                    continue
                count += 1
                if count >= limit:
                    return count
    except OSError:
        return count
    return count


def _probe_candidates(
    candidates: list[tuple[Path, tuple[str, ...]]],
    label_singular: str,
    label_plural: str,
) -> tuple[bool, str, str]:
    for cand, suffixes in candidates:
        try:
            if not cand.exists():
                continue
        except OSError:
            continue
        if cand.is_file():
            return (True, str(cand), f"Found local {label_singular}")
        n = _count_files_capped(cand, suffixes=suffixes, limit=200)
        if n >= 200:
            return (True, str(cand), f"Found 200+ {label_plural}")
        if n == 1:
            return (True, str(cand), f"Found 1 {label_singular}")
        if n > 1:
            return (True, str(cand), f"Found {n} {label_plural}")
        return (True, str(cand), "Folder detected (no logs yet)")
    return (False, "", "Not detected locally")


def discover_local_providers(home_dir: Path | None = None) -> list[dict[str, Any]]:
    """Read-only discovery for supported local providers returning 1-click connect descriptors.

    Never reads browser cookies, ~/.claude/.credentials.json, or ~/.claude/settings.json.
    """
    home = Path(home_dir) if home_dir is not None else Path.home()
    use_env_dirs = home_dir is None
    local_app = (
        Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
        if use_env_dirs
        else (home / "AppData" / "Local")
    )

    specs: dict[str, tuple[list[tuple[Path, tuple[str, ...]]], str, str, str]] = {
        "antigravity": (
            [
                (home / ".gemini" / "antigravity" / "brain", (".jsonl",)),
                (home / ".gemini" / "antigravity" / "conversation_summaries.db", ()),
            ],
            "local_logs",
            "session log",
            "session logs",
        ),
        "claude": (
            [
                (home / ".claude" / "projects", (".jsonl",)),
            ],
            "oauth",
            "session log",
            "session logs",
        ),
        "codex": (
            [
                (home / ".codex" / "sessions", (".jsonl",)),
            ],
            "local_logs",
            "session log",
            "session logs",
        ),
        "gemini": (
            [
                (home / ".gemini" / "tmp", (".json", ".jsonl")),
            ],
            "local_logs",
            "chat log",
            "chat logs",
        ),
        "opencode": (
            [
                (home / ".local" / "share" / "opencode" / "opencode.db", ()),
                (local_app / "opencode" / "opencode.db", ()),
            ],
            "local_db",
            "database",
            "databases",
        ),
        "ollama": (
            [
                (local_app / "Ollama" / "db.sqlite", ()),
                (home / ".ollama", ()),
            ],
            "local_db",
            "database",
            "databases",
        ),
        "openwebui": (
            [
                (home / ".open-webui" / "webui.db", ()),
                (home / ".open-webui", ()),
                (local_app / "OpenWebUI" / "webui.db", ()),
            ],
            "local_db",
            "database",
            "databases",
        ),
    }

    descriptors: list[dict[str, Any]] = []
    for pid in _DISCOVERY_ORDER:
        meta = PROVIDER_MAP.get(pid)
        if meta is None:
            continue
        candidates, connect_mode, singular, plural = specs[pid]
        detected, matched_path, detail = _probe_candidates(candidates, singular, plural)
        descriptors.append({
            "provider_id": pid,
            "display_name": meta.display_name,
            "badge": meta.badge,
            "accent_color": meta.accent_color,
            "category": meta.category,
            "detected": detected,
            "path": matched_path or meta.default_paths_hint,
            "detail": detail,
            "connect_mode": connect_mode,
            "can_one_click": bool(detected or connect_mode == "oauth"),
        })
    return descriptors


# ---------------------------------------------------------------------------
# Reversible account removal / restore helpers (in-memory Undo snapshot)
# ---------------------------------------------------------------------------
def remove_account_with_undo(
    accounts_map: dict[str, dict[str, Any]],
    account_key: str,
) -> dict[str, Any] | None:
    """Remove account_key from accounts_map and return an in-memory snapshot for undo."""
    if not isinstance(accounts_map, dict):
        return None
    raw_key = str(account_key or "").strip()
    if not raw_key:
        return None
    key = raw_key
    if key not in accounts_map:
        lower = raw_key.lower()
        if lower in accounts_map:
            key = lower
        else:
            return None
    index = list(accounts_map.keys()).index(key)
    entry_copy = deepcopy(accounts_map.pop(key))
    return {
        "key": key,
        "entry": entry_copy,
        "index": index,
    }


def restore_account_snapshot(
    accounts_map: dict[str, dict[str, Any]],
    snapshot: dict[str, Any] | None,
) -> bool:
    """Restore a previously removed account snapshot back into accounts_map."""
    if not isinstance(accounts_map, dict) or not isinstance(snapshot, dict):
        return False
    key = str(snapshot.get("key") or "").strip()
    entry = snapshot.get("entry")
    if not key or not isinstance(entry, dict):
        return False
    if key in accounts_map:
        accounts_map[key] = deepcopy(entry)
        return True
    try:
        idx = int(snapshot.get("index", len(accounts_map)))
    except (TypeError, ValueError):
        idx = len(accounts_map)
    items = list(accounts_map.items())
    idx = max(0, min(len(items), idx))
    items.insert(idx, (key, deepcopy(entry)))
    accounts_map.clear()
    accounts_map.update(items)
    return True


# ---------------------------------------------------------------------------
# Smart Account Switch Advisor
# ---------------------------------------------------------------------------
_RUNWAY_DAY_RE = re.compile(r"(\d+(?:\.\d+)?)\s*d\b", re.IGNORECASE)
_RUNWAY_HR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*h\b", re.IGNORECASE)
_RUNWAY_MIN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*m\b", re.IGNORECASE)


def _parse_runway_minutes(runway_text: str) -> float | None:
    txt = (runway_text or "").strip().lower()
    if not txt:
        return None
    if "exhausted" in txt or "0m left" in txt:
        return 0.0
    if "<1m" in txt:
        return 0.5
    total = 0.0
    matched = False
    m_d = _RUNWAY_DAY_RE.search(txt)
    if m_d:
        total += float(m_d.group(1)) * 1440.0
        matched = True
    m_h = _RUNWAY_HR_RE.search(txt)
    if m_h:
        total += float(m_h.group(1)) * 60.0
        matched = True
    m_m = _RUNWAY_MIN_RE.search(txt)
    if m_m:
        total += float(m_m.group(1))
        matched = True
    return total if matched else None


def _row_left_pct_5h(row: Any) -> float | None:
    w5 = getattr(row, "w5h", None)
    if w5 is None:
        return None
    st = str(getattr(w5, "state", "") or "").lower()
    if st == "reset":
        return 100.0
    if st in ("account_unknown", "unsynced", "stale"):
        return None
    left = getattr(w5, "left_percent", None)
    if left is not None:
        return max(0.0, min(100.0, float(left)))
    used = getattr(w5, "used_percent", None)
    if used is not None:
        return max(0.0, min(100.0, 100.0 - float(used)))
    return None


def compute_smart_switch_advice(account_rows: list[Any]) -> dict[str, Any] | None:
    """Return switch advice dict when an active account is >=70% used or <60m runway
    and another account has significantly more room; otherwise return None.

    Shape: {source_label, runway_text, target_label, target_left_pct}.
    """
    candidates = [
        r for r in (account_rows or [])
        if str(getattr(r, "pool_kind", "") or "") != "pool"
        and str(getattr(r, "account_id", "") or "") != "pool_all"
    ]
    if len(candidates) < 2:
        return None

    stressed: list[tuple[int, float, float | None, Any, float, str]] = []
    for row in candidates:
        if not bool(getattr(row, "is_active_account", False)):
            continue
        w5 = getattr(row, "w5h", None)
        if w5 is None:
            continue
        st = str(getattr(w5, "state", "") or "").lower()
        if st in ("account_unknown", "unsynced", "stale", "inactive", "reset"):
            continue
        used_pct = getattr(w5, "used_percent", None)
        left_pct = _row_left_pct_5h(row)
        if left_pct is None:
            continue
        if used_pct is None:
            used_val = 100.0 - left_pct
        else:
            used_val = max(0.0, min(100.0, float(used_pct)))
        runway_txt = str(getattr(row, "runway_text", "") or "").strip()
        runway_min = _parse_runway_minutes(runway_txt)
        is_low_runway = runway_min is not None and runway_min < 60.0
        if used_val >= 70.0 or is_low_runway:
            priority = 0 if is_low_runway else 1
            stressed.append((priority, -used_val, runway_min, row, left_pct, runway_txt))

    if not stressed:
        return None

    stressed.sort(key=lambda item: (item[0], item[2] if item[2] is not None else 1e9, item[1]))

    for _prio, _neg_used, _rmin, source, source_left, source_runway in stressed:
        source_key = str(getattr(source, "row_key", "") or "")
        source_provider = str(getattr(source, "provider", "") or "")
        best_same: tuple[float, Any] | None = None
        best_any: tuple[float, Any] | None = None
        for target in candidates:
            target_key = str(getattr(target, "row_key", "") or "")
            if target_key == source_key:
                continue
            target_left = _row_left_pct_5h(target)
            if target_left is None:
                continue
            if (target_left - source_left) < 20.0 or target_left < 40.0:
                continue
            same_prov = str(getattr(target, "provider", "") or "") == source_provider
            if same_prov and (best_same is None or target_left > best_same[0]):
                best_same = (target_left, target)
            if best_any is None or target_left > best_any[0]:
                best_any = (target_left, target)

        chosen = best_same or best_any
        if chosen is not None:
            target_left_val, target_row = chosen
            return {
                "source_label": str(getattr(source, "display_name", "") or source_key).strip(),
                "runway_text": source_runway,
                "target_label": str(getattr(target_row, "display_name", "") or "").strip(),
                "target_left_pct": round(float(target_left_val), 1),
            }
    return None
