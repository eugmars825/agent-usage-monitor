from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from cache import FileEventCache
from collectors.base import (
    ACTIVE_RECENCY_SECONDS,
    AgentCollector,
    CollectorResult,
    iter_files,
    parse_iso_utc,
    short_project_name,
)
from models import RateLimitInfo, UsageEvent


def _parse_reset_ts(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        if num <= 0:
            return None
        return (num / 1000.0) if num > 1e12 else num
    ts = parse_iso_utc(str(val))
    return ts if ts > 0 else None


def load_claude_statusline_rate_limits(home_dir: Path) -> RateLimitInfo | None:
    """Read official Claude Code statusLine rate_limits telemetry if present."""
    status_path = home_dir / ".claude" / "usage_monitor_rate_limits.json"
    if not status_path.exists():
        return None
    try:
        raw = json.loads(status_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None

    rl = raw.get("rate_limits") if isinstance(raw.get("rate_limits"), dict) else raw
    five_h = rl.get("five_hour")
    seven_d = rl.get("seven_day")

    p_pct: float | None = None
    p_reset: float | None = None
    if isinstance(five_h, dict) and five_h.get("used_percentage") is not None:
        try:
            p_pct = max(0.0, min(100.0, float(five_h["used_percentage"])))
            p_reset = _parse_reset_ts(five_h.get("resets_at"))
        except (TypeError, ValueError):
            p_pct = None

    s_pct: float | None = None
    s_reset: float | None = None
    if isinstance(seven_d, dict) and seven_d.get("used_percentage") is not None:
        try:
            s_pct = max(0.0, min(100.0, float(seven_d["used_percentage"])))
            s_reset = _parse_reset_ts(seven_d.get("resets_at"))
        except (TypeError, ValueError):
            s_pct = None

    if p_pct is None and s_pct is None:
        return None

    written_at: float | None = None
    if raw.get("written_at") is not None:
        try:
            w_num = float(raw["written_at"])
            if w_num > 0:
                written_at = (w_num / 1000.0) if w_num > 1e12 else w_num
        except (TypeError, ValueError):
            written_at = None
    if written_at is None:
        try:
            written_at = float(status_path.stat().st_mtime)
        except OSError:
            written_at = None

    return RateLimitInfo(
        primary_used_percent=p_pct,
        secondary_used_percent=s_pct,
        primary_label="5h Window",
        secondary_label="Weekly",
        resets_at=p_reset,
        secondary_resets_at=s_reset,
        written_at=written_at,
        source="claude_statusline",
    )


def _project_from_claude_dir(file_path: Path) -> str:
    parent_name = file_path.parent.name
    # Claude encodes C:\Users\alice\Projects\demo -> C--Users-alice-Projects-demo
    if "--" in parent_name:
        tail = parent_name.split("--")[-1]
        parts = [p for p in tail.split("-") if p]
        if parts:
            return parts[-1]
    return parent_name


def parse_claude_jsonl_file(file_path: Path) -> list[dict[str, Any]]:
    """Parse a Claude Code session JSONL file with streaming-row deduplication."""
    deduped: dict[str, dict[str, Any]] = {}
    fallback_proj = _project_from_claude_dir(file_path)
    src = str(file_path)

    with file_path.open("r", encoding="utf-8", errors="ignore") as fh:
        for idx, line in enumerate(fh):
            # Fast raw pre-filter avoids parsing huge user/tool-output lines
            if '"usage"' not in line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if row.get("type") != "assistant":
                continue
            msg = row.get("message")
            if not isinstance(msg, dict):
                continue
            usage = msg.get("usage")
            if not isinstance(usage, dict):
                continue

            ts = parse_iso_utc(row.get("timestamp"))
            if ts <= 0:
                continue

            req_key = row.get("requestId") or msg.get("id") or f"line:{idx}"
            model = str(msg.get("model") or "claude-sonnet")
            session_id = str(row.get("sessionId") or file_path.stem)
            cwd = str(row.get("cwd") or "")
            proj = short_project_name(cwd) or fallback_proj

            in_tok = int(usage.get("input_tokens") or 0)
            cr_tok = int(usage.get("cache_read_input_tokens") or 0)
            cw_tok = int(usage.get("cache_creation_input_tokens") or 0)
            out_tok = int(usage.get("output_tokens") or 0)

            deduped[str(req_key)] = {
                "agent": "claude",
                "timestamp": ts,
                "model": model,
                "input_tokens": in_tok,
                "cache_read_tokens": cr_tok,
                "cache_write_tokens": cw_tok,
                "output_tokens": out_tok,
                "session_id": session_id,
                "project": proj,
                "source_file": src,
            }

    return list(deduped.values())


class ClaudeCollector(AgentCollector):
    agent_id = "claude"
    display_name = "Claude Code"
    badge = "CC"
    accent_color = "#D97757"

    def __init__(self, home_dir: Path | None = None) -> None:
        self.home_dir = home_dir or Path(os.environ.get("USERPROFILE", str(Path.home())))

    def collect(
        self,
        cache: FileEventCache,
        running_procs: set[str],
        extra_paths: list[str] | None = None,
    ) -> CollectorResult:
        default_root = self.home_dir / ".claude" / "projects"
        roots = [default_root] + [Path(p) for p in (extra_paths or []) if p]
        watched = [str(r) for r in roots]

        files = iter_files(roots, "*.jsonl")
        events: list[UsageEvent] = []
        session_projects: dict[str, str] = {}
        latest_ts = 0.0
        err_msg: str | None = None

        for f in files:
            try:
                st = f.stat()
            except OSError:
                continue
            cached = cache.get(f, st.st_mtime_ns, st.st_size)
            if cached is not None:
                ev_dicts, _ = cached
            else:
                try:
                    ev_dicts = parse_claude_jsonl_file(f)
                    cache.put(f, st.st_mtime_ns, st.st_size, ev_dicts)
                except Exception as exc:
                    err_msg = str(exc)
                    continue

            for d in ev_dicts:
                ev = UsageEvent.from_dict(d)
                events.append(ev)
                if ev.timestamp > latest_ts:
                    latest_ts = ev.timestamp
                if ev.session_id and ev.project:
                    session_projects[ev.session_id] = ev.project

        has_logs = len(files) > 0
        proc_running = "claude" in running_procs
        recent = latest_ts > 0 and (time.time() - latest_ts) < ACTIVE_RECENCY_SECONDS
        is_active = proc_running or recent

        if is_active:
            status = "Active"
        elif has_logs:
            status = "Idle"
        elif (self.home_dir / ".claude").exists():
            status = "Ready (no logs)"
        else:
            status = "Not found"

        rate_limits = load_claude_statusline_rate_limits(self.home_dir)

        return CollectorResult(
            agent_id=self.agent_id,
            display_name=self.display_name,
            badge=self.badge,
            accent_color=self.accent_color,
            events=events,
            session_projects=session_projects,
            watched_paths=watched,
            files_scanned=len(files),
            is_active=is_active,
            has_logs=has_logs,
            status=status,
            rate_limits=rate_limits,
            error=err_msg,
        )
