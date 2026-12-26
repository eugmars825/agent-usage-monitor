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


def parse_codex_jsonl_file(file_path: Path) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Parse a Codex rollout JSONL file using cumulative delta accounting."""
    events: list[dict[str, Any]] = []
    session_id = file_path.stem
    current_model = "gpt-5-codex"
    project = ""
    src = str(file_path)

    prev_total = 0
    prev_in = 0
    prev_cached = 0
    prev_out = 0
    last_rate_limits: dict[str, Any] | None = None

    with file_path.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if (
                '"session_meta"' not in line
                and '"turn_context"' not in line
                and '"token_count"' not in line
            ):
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not isinstance(row, dict):
                continue

            rtype = row.get("type")
            payload = row.get("payload")
            if not isinstance(payload, dict):
                continue

            if rtype == "session_meta":
                if payload.get("id"):
                    session_id = str(payload["id"])
                if payload.get("cwd"):
                    project = short_project_name(str(payload["cwd"]))
                continue

            if rtype == "turn_context":
                if payload.get("model"):
                    current_model = str(payload["model"])
                if payload.get("cwd") and not project:
                    project = short_project_name(str(payload["cwd"]))
                continue

            if rtype == "event_msg" and payload.get("type") == "token_count":
                rl = payload.get("rate_limits")
                if isinstance(rl, dict) and rl:
                    primary = rl.get("primary") or {}
                    secondary = rl.get("secondary") or {}
                    last_rate_limits = {
                        "primary_used_percent": float(primary.get("used_percent") or 0.0),
                        "secondary_used_percent": float(secondary.get("used_percent") or 0.0),
                        "resets_at": parse_iso_utc(primary.get("resets_at")) or None,
                        "secondary_resets_at": parse_iso_utc(secondary.get("resets_at")) or None,
                    }

                info = payload.get("info")
                if not isinstance(info, dict):
                    continue

                ts = parse_iso_utc(row.get("timestamp"))
                if ts <= 0:
                    continue

                total_u = info.get("total_token_usage")
                last_u = info.get("last_token_usage")

                uncached_in = 0
                cache_read = 0
                out_tok = 0

                if isinstance(total_u, dict) and total_u:
                    cur_in = int(total_u.get("input_tokens") or 0)
                    cur_cached = int(total_u.get("cached_input_tokens") or 0)
                    cur_out = int(total_u.get("output_tokens") or 0)
                    cur_total = int(
                        total_u.get("total_tokens")
                        or (cur_in + cur_out)
                    )
                    # Only emit when cumulative totals actually advance
                    if cur_total <= prev_total and cur_in <= prev_in and cur_out <= prev_out:
                        continue
                    d_in = max(0, cur_in - prev_in)
                    d_cached = max(0, cur_cached - prev_cached)
                    d_out = max(0, cur_out - prev_out)

                    uncached_in = max(0, d_in - d_cached)
                    cache_read = d_cached
                    out_tok = d_out

                    prev_total = max(prev_total, cur_total)
                    prev_in = max(prev_in, cur_in)
                    prev_cached = max(prev_cached, cur_cached)
                    prev_out = max(prev_out, cur_out)
                elif isinstance(last_u, dict) and last_u:
                    raw_in = int(last_u.get("input_tokens") or 0)
                    cache_read = int(last_u.get("cached_input_tokens") or 0)
                    uncached_in = max(0, raw_in - cache_read)
                    out_tok = int(last_u.get("output_tokens") or 0)
                else:
                    continue

                if (uncached_in + cache_read + out_tok) <= 0:
                    continue

                events.append(
                    {
                        "agent": "codex",
                        "timestamp": ts,
                        "model": current_model,
                        "input_tokens": uncached_in,
                        "cache_read_tokens": cache_read,
                        "cache_write_tokens": 0,
                        "output_tokens": out_tok,
                        "session_id": session_id,
                        "project": project,
                        "source_file": src,
                    }
                )

    return events, last_rate_limits


class CodexCollector(AgentCollector):
    agent_id = "codex"
    display_name = "Codex"
    badge = "CX"
    accent_color = "#34D399"

    def __init__(self, home_dir: Path | None = None) -> None:
        self.home_dir = home_dir or Path(os.environ.get("USERPROFILE", str(Path.home())))

    def collect(
        self,
        cache: FileEventCache,
        running_procs: set[str],
        extra_paths: list[str] | None = None,
    ) -> CollectorResult:
        codex_dir = self.home_dir / ".codex"
        sessions_dir = codex_dir / "sessions"
        archived_dir = codex_dir / "archived_sessions"
        extra_roots = [Path(p) for p in (extra_paths or []) if p]

        roots = [sessions_dir, archived_dir, *extra_roots]
        watched = [str(sessions_dir), *[str(r) for r in extra_roots]]

        files = iter_files(roots, "*.jsonl")
        events: list[UsageEvent] = []
        session_projects: dict[str, str] = {}
        latest_ts = 0.0
        latest_rl: RateLimitInfo | None = None
        latest_rl_ts = 0.0
        err_msg: str | None = None

        for f in files:
            try:
                st = f.stat()
            except OSError:
                continue
            cached = cache.get(f, st.st_mtime_ns, st.st_size)
            if cached is not None:
                ev_dicts, meta = cached
                rl_dict = meta.get("rate_limits") if isinstance(meta, dict) else None
            else:
                try:
                    ev_dicts, rl_dict = parse_codex_jsonl_file(f)
                    cache.put(
                        f,
                        st.st_mtime_ns,
                        st.st_size,
                        ev_dicts,
                        meta={"rate_limits": rl_dict} if rl_dict else {},
                    )
                except Exception as exc:
                    err_msg = str(exc)
                    continue

            file_latest = 0.0
            for d in ev_dicts:
                ev = UsageEvent.from_dict(d)
                events.append(ev)
                if ev.timestamp > latest_ts:
                    latest_ts = ev.timestamp
                if ev.timestamp > file_latest:
                    file_latest = ev.timestamp
                if ev.session_id and ev.project:
                    session_projects[ev.session_id] = ev.project

            if isinstance(rl_dict, dict) and (file_latest >= latest_rl_ts or latest_rl is None):
                latest_rl_ts = file_latest
                latest_rl = RateLimitInfo(
                    primary_used_percent=float(rl_dict.get("primary_used_percent") or 0.0),
                    secondary_used_percent=float(rl_dict.get("secondary_used_percent") or 0.0),
                    resets_at=rl_dict.get("resets_at"),
                    secondary_resets_at=rl_dict.get("secondary_resets_at"),
                )

        has_logs = len(files) > 0
        proc_running = "codex" in running_procs
        recent = latest_ts > 0 and (time.time() - latest_ts) < ACTIVE_RECENCY_SECONDS
        is_active = proc_running or recent

        if is_active:
            status = "Active"
        elif has_logs:
            status = "Idle"
        elif codex_dir.exists():
            status = "Ready (no logs)"
        else:
            status = "Not found"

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
            rate_limits=latest_rl,
            error=err_msg,
        )
