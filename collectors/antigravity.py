from __future__ import annotations

import json
import os
import sqlite3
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


def _conversation_id_from_path(file_path: Path) -> str:
    # Expected: .../brain/<conversation_id>/.system_generated/logs/transcript.jsonl
    parts = file_path.parts
    for i, part in enumerate(parts):
        if part == ".system_generated" and i > 0:
            return parts[i - 1]
    return file_path.parent.name


def parse_antigravity_transcript(file_path: Path) -> list[dict[str, Any]]:
    """Parse an Antigravity transcript.jsonl file, deduplicating by (created_at, step_index)."""
    deduped: dict[tuple[str, str], dict[str, Any]] = {}
    conv_id = _conversation_id_from_path(file_path)
    src = str(file_path)

    with file_path.open("r", encoding="utf-8", errors="ignore") as fh:
        for idx, line in enumerate(fh):
            if '"PLANNER_RESPONSE"' not in line and '"input_tokens"' not in line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            # CHECKPOINT rows (conversation summaries) also consume model quota.
            if row.get("type") not in ("PLANNER_RESPONSE", "CHECKPOINT"):
                continue
            if str(row.get("status") or "").upper() == "ERROR":
                continue

            in_raw = row.get("input_tokens")
            out_raw = row.get("output_tokens")
            cr_raw = row.get("cache_read_tokens")
            if in_raw is None and out_raw is None and cr_raw is None:
                continue

            created_str = str(row.get("created_at") or "")
            ts = parse_iso_utc(created_str)
            if ts <= 0:
                continue

            step_idx = row.get("step_index")
            dedup_key = (created_str, str(step_idx if step_idx is not None else idx))
            model = str(row.get("model") or "gemini-4-neon")

            deduped[dedup_key] = {
                "agent": "antigravity",
                "timestamp": ts,
                "model": model,
                "input_tokens": int(in_raw or 0),
                "cache_read_tokens": int(cr_raw or 0),
                "cache_write_tokens": 0,
                "output_tokens": int(out_raw or 0),
                "session_id": conv_id,
                "project": "",
                "source_file": src,
            }

    return list(deduped.values())


def _read_conversation_summaries(
    db_path: Path,
) -> tuple[dict[str, str], dict[str, str], set[str]]:
    """Read conversation titles, workspace projects, and active state strictly read-only."""
    titles: dict[str, str] = {}
    projects: dict[str, str] = {}
    active: set[str] = set()
    if not db_path.exists():
        return titles, projects, active

    con: sqlite3.Connection | None = None
    try:
        uri = f"file:{db_path.as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=0.5)
        cur = con.cursor()
        rows = cur.execute(
            "SELECT conversation_id, title, workspace_uris, not_fully_idle "
            "FROM conversation_summaries"
        ).fetchall()
        for conv_id, title, workspace_uris, not_fully_idle in rows:
            cid = str(conv_id or "")
            if not cid:
                continue
            if title:
                titles[cid] = str(title).strip()
            if workspace_uris:
                proj = short_project_name(str(workspace_uris))
                if proj:
                    projects[cid] = proj
            if bool(not_fully_idle):
                active.add(cid)
    except Exception:
        # Never block or fail if Antigravity holds a WAL lock
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return titles, projects, active


def read_antigravity_active_account(
    app_storage_path: Path | None = None,
    home_dir: Path | None = None,
) -> tuple[str, bool]:
    """Read signed-in Antigravity email from plain non-credential app_storage.json."""
    if app_storage_path is not None:
        cand = Path(app_storage_path)
    elif home_dir is not None:
        cand = Path(home_dir) / "AppData" / "Roaming" / "Antigravity" / "app_storage.json"
    else:
        appdata = os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))
        cand = Path(appdata) / "Antigravity" / "app_storage.json"

    if not cand.is_file():
        return ("", False)
    try:
        data = json.loads(cand.read_text(encoding="utf-8", errors="ignore"))
        if isinstance(data, dict):
            username = str(data.get("agy.onboarding.lastLoginUsername") or "").strip().lower()
            return (username, True)
    except Exception:
        pass
    return ("", True)


class AntigravityCollector(AgentCollector):
    agent_id = "antigravity"
    display_name = "Antigravity"
    badge = "AG"
    accent_color = "#5B9CF6"

    def __init__(
        self,
        home_dir: Path | None = None,
        app_storage_path: Path | None = None,
    ) -> None:
        self._custom_home = home_dir is not None
        self.home_dir = home_dir or Path(os.environ.get("USERPROFILE", str(Path.home())))
        self.app_storage_path = app_storage_path

    def collect(
        self,
        cache: FileEventCache,
        running_procs: set[str],
        extra_paths: list[str] | None = None,
    ) -> CollectorResult:
        base_dir = self.home_dir / ".gemini" / "antigravity"
        brain_root = base_dir / "brain"
        db_path = base_dir / "conversation_summaries.db"

        extra_roots = [Path(p) for p in (extra_paths or []) if p]
        roots = [brain_root] + extra_roots
        watched = [str(r) for r in roots]

        files: list[Path] = []
        if brain_root.is_dir():
            try:
                for conv_dir in brain_root.iterdir():
                    if conv_dir.is_dir():
                        cand = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
                        if cand.is_file():
                            files.append(cand)
            except OSError:
                pass
        if extra_roots:
            files.extend(iter_files(extra_roots, "transcript.jsonl"))
        titles, projects, active_sessions = _read_conversation_summaries(db_path)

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
                    ev_dicts = parse_antigravity_transcript(f)
                    cache.put(f, st.st_mtime_ns, st.st_size, ev_dicts)
                except Exception as exc:
                    err_msg = str(exc)
                    continue

            for d in ev_dicts:
                ev = UsageEvent.from_dict(d)
                if not ev.project and ev.session_id in projects:
                    ev.project = projects[ev.session_id]
                events.append(ev)
                if ev.timestamp > latest_ts:
                    latest_ts = ev.timestamp

        has_logs = len(files) > 0
        acct_email, _storage_found = read_antigravity_active_account(
            app_storage_path=self.app_storage_path,
            home_dir=self.home_dir if self._custom_home else None,
        )
        proc_running = "antigravity" in running_procs
        recent = latest_ts > 0 and (time.time() - latest_ts) < ACTIVE_RECENCY_SECONDS
        is_active = proc_running or bool(active_sessions) or recent

        if is_active:
            status = "Active"
        elif has_logs:
            status = "Idle"
        elif base_dir.exists():
            status = "Ready (no logs)"
        else:
            status = "Not found"

        return CollectorResult(
            agent_id=self.agent_id,
            display_name=self.display_name,
            badge=self.badge,
            accent_color=self.accent_color,
            events=events,
            session_titles=titles,
            session_projects=projects,
            active_sessions=active_sessions,
            watched_paths=watched,
            files_scanned=len(files),
            is_active=is_active,
            has_logs=has_logs,
            status=status,
            error=err_msg,
            active_account_email=acct_email,
            last_event_ts=latest_ts,
        )
