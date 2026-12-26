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
from providers import ProviderMeta


def _default_provider_dirs(
    agent_id: str,
    home_dir: Path,
    appdata: Path,
    local_appdata: Path,
) -> list[Path]:
    mapping: dict[str, list[Path]] = {
        "cline": [
            appdata / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev" / "tasks",
        ],
        "cursor": [appdata / "Cursor", home_dir / ".cursor"],
        "copilot": [appdata / "GitHub Copilot", local_appdata / "github-copilot"],
        "windsurf": [home_dir / ".codeium" / "windsurf", appdata / "Windsurf"],
        "kiro": [home_dir / ".kiro", appdata / "Kiro"],
        "warp": [local_appdata / "warp", appdata / "Warp"],
        "zed": [appdata / "Zed", local_appdata / "Zed"],
        "amp": [home_dir / ".amp"],
        "factory": [home_dir / ".factory"],
        "augment": [home_dir / ".augment"],
        "jetbrains": [appdata / "JetBrains"],
        "trae": [appdata / "Trae", home_dir / ".trae"],
        "qoder": [home_dir / ".qoder"],
    }
    return mapping.get(agent_id, [])


def _parse_cline_ui_messages(file_path: Path, agent_id: str) -> list[dict[str, Any]]:
    """Parse Cline tasks/<taskId>/ui_messages.json api_req_started records."""
    raw = json.loads(file_path.read_text(encoding="utf-8", errors="ignore"))
    if not isinstance(raw, list):
        return []

    session_id = file_path.parent.name
    src = str(file_path)
    events: list[dict[str, Any]] = []

    for row in raw:
        if not isinstance(row, dict) or row.get("say") != "api_req_started":
            continue
        txt = row.get("text")
        if not isinstance(txt, str) or "tokensIn" not in txt:
            continue
        try:
            payload = json.loads(txt)
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue

        in_tok = int(payload.get("tokensIn") or 0)
        out_tok = int(payload.get("tokensOut") or 0)
        cr_tok = int(payload.get("cacheReads") or 0)
        cw_tok = int(payload.get("cacheWrites") or 0)
        if (in_tok + out_tok + cr_tok + cw_tok) <= 0:
            continue

        ts = parse_iso_utc(row.get("ts"))
        if ts <= 0:
            ts = file_path.stat().st_mtime
        model = str(payload.get("model") or payload.get("apiModelId") or "cline-model")

        events.append(
            {
                "agent": agent_id,
                "timestamp": ts,
                "model": model,
                "input_tokens": in_tok,
                "cache_read_tokens": cr_tok,
                "cache_write_tokens": cw_tok,
                "output_tokens": out_tok,
                "session_id": session_id,
                "project": "Cline",
                "source_file": src,
            }
        )
    return events


def _extract_generic_usage_dict(
    row: dict[str, Any],
    agent_id: str,
    default_session: str,
    fallback_ts: float,
    source_file: str,
) -> dict[str, Any] | None:
    usage = (
        row.get("usage")
        or row.get("tokens")
        or (row.get("message") or {}).get("usage")
        if isinstance(row.get("message"), dict)
        else row.get("usage") or row.get("tokens")
    )
    if not isinstance(usage, dict):
        usage = row

    in_tok = int(
        usage.get("input_tokens")
        or usage.get("prompt_tokens")
        or usage.get("tokensIn")
        or usage.get("input")
        or 0
    )
    cr_tok = int(
        usage.get("cache_read_input_tokens")
        or usage.get("cached_tokens")
        or usage.get("cacheReads")
        or usage.get("cached")
        or 0
    )
    cw_tok = int(
        usage.get("cache_creation_input_tokens")
        or usage.get("cacheWrites")
        or 0
    )
    out_tok = int(
        usage.get("output_tokens")
        or usage.get("completion_tokens")
        or usage.get("tokensOut")
        or usage.get("output")
        or 0
    )
    if (in_tok + cr_tok + cw_tok + out_tok) <= 0:
        return None

    ts = parse_iso_utc(
        row.get("timestamp") or row.get("created_at") or row.get("ts")
    ) or fallback_ts
    if ts <= 0:
        return None

    model = str(
        row.get("model")
        or (row.get("message") or {}).get("model")
        or f"{agent_id}-model"
    )
    session_id = str(row.get("sessionId") or row.get("session_id") or default_session)
    proj = short_project_name(str(row.get("cwd") or row.get("project") or ""))

    return {
        "agent": agent_id,
        "timestamp": ts,
        "model": model,
        "input_tokens": in_tok,
        "cache_read_tokens": cr_tok,
        "cache_write_tokens": cw_tok,
        "output_tokens": out_tok,
        "session_id": session_id,
        "project": proj,
        "source_file": source_file,
    }


def _parse_generic_log_file(file_path: Path, agent_id: str) -> list[dict[str, Any]]:
    src = str(file_path)
    fallback_ts = file_path.stat().st_mtime
    events: list[dict[str, Any]] = []

    if file_path.suffix.lower() == ".json":
        try:
            data = json.loads(file_path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            return []
        rows = data if isinstance(data, list) else (data.get("events") or data.get("messages") or [data] if isinstance(data, dict) else [])
        for r in rows:
            if isinstance(r, dict):
                ev = _extract_generic_usage_dict(r, agent_id, file_path.stem, fallback_ts, src)
                if ev:
                    events.append(ev)
        return events

    with file_path.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if (
                "input_tokens" not in line
                and "prompt_tokens" not in line
                and "tokensIn" not in line
                and '"tokens"' not in line
            ):
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if isinstance(row, dict):
                ev = _extract_generic_usage_dict(row, agent_id, file_path.stem, fallback_ts, src)
                if ev:
                    events.append(ev)
    return events


class GenericProviderCollector(AgentCollector):
    """CodexBar-compatible collector for IDE agents and Cloud/API LLM providers."""

    def __init__(self, meta: ProviderMeta, home_dir: Path | None = None) -> None:
        self.meta = meta
        self.agent_id = meta.agent_id
        self.display_name = meta.display_name
        self.badge = meta.badge
        self.accent_color = meta.accent_color

        self.home_dir = home_dir or Path(os.environ.get("USERPROFILE", str(Path.home())))
        if home_dir is not None:
            self.appdata = home_dir / "AppData" / "Roaming"
            self.local_appdata = home_dir / "AppData" / "Local"
        else:
            self.appdata = Path(os.environ.get("APPDATA", str(self.home_dir / "AppData" / "Roaming")))
            self.local_appdata = Path(os.environ.get("LOCALAPPDATA", str(self.home_dir / "AppData" / "Local")))

    def collect(
        self,
        cache: FileEventCache,
        running_procs: set[str],
        extra_paths: list[str] | None = None,
    ) -> CollectorResult:
        default_dirs = _default_provider_dirs(
            self.agent_id, self.home_dir, self.appdata, self.local_appdata
        )
        extra_roots = [Path(p) for p in (extra_paths or []) if p]

        files: list[Path] = []
        if self.agent_id == "cline":
            files.extend(iter_files(default_dirs + extra_roots, "ui_messages.json"))
        if extra_roots:
            files.extend(iter_files(extra_roots, "*.jsonl"))
            for jf in iter_files(extra_roots, "*.json"):
                if jf not in files:
                    files.append(jf)

        watched = [str(p) for p in (default_dirs[:1] + extra_roots)]
        if not watched:
            watched = [self.meta.default_paths_hint]

        events: list[UsageEvent] = []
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
                    if self.agent_id == "cline" and f.name == "ui_messages.json":
                        ev_dicts = _parse_cline_ui_messages(f, self.agent_id)
                    else:
                        ev_dicts = _parse_generic_log_file(f, self.agent_id)
                    cache.put(f, st.st_mtime_ns, st.st_size, ev_dicts)
                except Exception as exc:
                    err_msg = str(exc)
                    continue

            for d in ev_dicts:
                ev = UsageEvent.from_dict(d)
                events.append(ev)
                if ev.timestamp > latest_ts:
                    latest_ts = ev.timestamp

        dir_exists = any(d.exists() for d in default_dirs)
        has_logs = len(files) > 0
        proc_running = any(p in running_procs for p in self.meta.process_names)
        recent = latest_ts > 0 and (time.time() - latest_ts) < ACTIVE_RECENCY_SECONDS
        is_active = proc_running or recent

        if is_active:
            status = "Active"
        elif len(events) > 0 or has_logs:
            status = "Idle"
        elif dir_exists:
            status = "Ready (no logs)"
        elif self.meta.category == "cloud-api":
            status = "Ready (add path)"
        else:
            status = "Not found"

        return CollectorResult(
            agent_id=self.agent_id,
            display_name=self.display_name,
            badge=self.badge,
            accent_color=self.accent_color,
            events=events,
            watched_paths=watched,
            files_scanned=len(files),
            is_active=is_active,
            has_logs=has_logs,
            status=status,
            error=err_msg,
        )
