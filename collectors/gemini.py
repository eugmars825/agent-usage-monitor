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
from models import UsageEvent


def parse_gemini_session_json(file_path: Path) -> list[dict[str, Any]]:
    """Parse a Gemini CLI chat session-*.json file."""
    data = json.loads(file_path.read_text(encoding="utf-8", errors="ignore"))
    if not isinstance(data, dict):
        return []
    session_id = str(data.get("sessionId") or file_path.stem)
    default_ts = parse_iso_utc(data.get("startTime"))
    proj = short_project_name(str(data.get("cwd") or data.get("projectRoot") or ""))
    if not proj:
        # Often ~/.gemini/tmp/<project_hash_or_name>/chats/session-*.json
        if file_path.parent.name == "chats" and file_path.parent.parent.name != "tmp":
            proj = file_path.parent.parent.name
    src = str(file_path)

    events: list[dict[str, Any]] = []
    messages = data.get("messages")
    if not isinstance(messages, list):
        return events

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        tokens = msg.get("tokens")
        if not isinstance(tokens, dict):
            continue
        in_tok = int(tokens.get("input") or 0)
        cr_tok = int(tokens.get("cached") or 0)
        out_tok = int(tokens.get("output") or 0) + int(tokens.get("thoughts") or 0)
        if (in_tok + cr_tok + out_tok) <= 0:
            continue

        ts = parse_iso_utc(msg.get("timestamp")) or default_ts
        if ts <= 0:
            continue
        model = str(msg.get("model") or "gemini-2.5-pro")

        events.append(
            {
                "agent": "gemini",
                "timestamp": ts,
                "model": model,
                "input_tokens": in_tok,
                "cache_read_tokens": cr_tok,
                "cache_write_tokens": 0,
                "output_tokens": out_tok,
                "session_id": session_id,
                "project": proj,
                "source_file": src,
            }
        )

    return events


def parse_gemini_telemetry_file(file_path: Path) -> list[dict[str, Any]]:
    """Parse Gemini CLI telemetry JSONL or telemetry.log entries if present."""
    events: list[dict[str, Any]] = []
    src = str(file_path)

    with file_path.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if (
                '"input_tokens"' not in line
                and '"input_token_count"' not in line
                and '"tokens"' not in line
                and '"usageMetadata"' not in line
            ):
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not isinstance(row, dict):
                continue

            attrs = row.get("attributes") if isinstance(row.get("attributes"), dict) else row
            usage = (
                attrs.get("tokens")
                or attrs.get("usageMetadata")
                or attrs
            )
            if not isinstance(usage, dict):
                continue

            in_tok = int(
                usage.get("input")
                or usage.get("input_tokens")
                or usage.get("input_token_count")
                or usage.get("promptTokenCount")
                or 0
            )
            cr_tok = int(
                usage.get("cached")
                or usage.get("cache_read_tokens")
                or usage.get("cached_content_token_count")
                or usage.get("cachedContentTokenCount")
                or 0
            )
            out_tok = int(
                usage.get("output")
                or usage.get("output_tokens")
                or usage.get("output_token_count")
                or usage.get("candidatesTokenCount")
                or 0
            ) + int(usage.get("thoughts") or usage.get("thoughts_token_count") or 0)

            if (in_tok + cr_tok + out_tok) <= 0:
                continue

            ts = parse_iso_utc(row.get("timestamp") or attrs.get("timestamp"))
            if ts <= 0:
                continue

            events.append(
                {
                    "agent": "gemini",
                    "timestamp": ts,
                    "model": str(attrs.get("model") or row.get("model") or "gemini-2.5-pro"),
                    "input_tokens": in_tok,
                    "cache_read_tokens": cr_tok,
                    "cache_write_tokens": 0,
                    "output_tokens": out_tok,
                    "session_id": str(attrs.get("session.id") or attrs.get("sessionId") or file_path.stem),
                    "project": short_project_name(str(attrs.get("cwd") or "")),
                    "source_file": src,
                }
            )

    return events


class GeminiCollector(AgentCollector):
    agent_id = "gemini"
    display_name = "Gemini CLI"
    badge = "GM"
    accent_color = "#A78BFA"

    def __init__(self, home_dir: Path | None = None) -> None:
        self.home_dir = home_dir or Path(os.environ.get("USERPROFILE", str(Path.home())))

    def collect(
        self,
        cache: FileEventCache,
        running_procs: set[str],
        extra_paths: list[str] | None = None,
    ) -> CollectorResult:
        gemini_dir = self.home_dir / ".gemini"
        tmp_dir = gemini_dir / "tmp"
        telemetry_log = gemini_dir / "telemetry.log"
        telemetry_dir = gemini_dir / "telemetry"

        extra_roots = [Path(p) for p in (extra_paths or []) if p]
        watched = [str(tmp_dir), str(telemetry_log), *[str(r) for r in extra_roots]]

        session_files = iter_files([tmp_dir, *extra_roots], "session-*.json")
        telemetry_files = iter_files([telemetry_log, telemetry_dir, *extra_roots], "*.jsonl")
        if telemetry_log.exists() and telemetry_log.is_file():
            if telemetry_log not in telemetry_files:
                telemetry_files.append(telemetry_log)

        all_files = session_files + telemetry_files
        events: list[UsageEvent] = []
        session_projects: dict[str, str] = {}
        latest_ts = 0.0
        err_msg: str | None = None

        for f in all_files:
            try:
                st = f.stat()
            except OSError:
                continue
            cached = cache.get(f, st.st_mtime_ns, st.st_size)
            if cached is not None:
                ev_dicts, _ = cached
            else:
                try:
                    if f.suffix.lower() == ".json":
                        ev_dicts = parse_gemini_session_json(f)
                    else:
                        ev_dicts = parse_gemini_telemetry_file(f)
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

        has_logs = len(all_files) > 0
        proc_running = "gemini" in running_procs
        recent = latest_ts > 0 and (time.time() - latest_ts) < ACTIVE_RECENCY_SECONDS
        is_active = proc_running or recent

        if is_active:
            status = "Active"
        elif has_logs:
            status = "Idle"
        elif gemini_dir.exists():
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
            files_scanned=len(all_files),
            is_active=is_active,
            has_logs=has_logs,
            status=status,
            error=err_msg,
        )
