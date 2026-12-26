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
    sqlite_stat_signature,
)
from models import UsageEvent


def _parse_opencode_sqlite(
    db_path: Path,
) -> tuple[list[dict[str, Any]], dict[str, str], list[str]]:
    """Read OpenCode opencode.db strictly read-only from session_v2."""
    events: list[dict[str, Any]] = []
    titles: dict[str, str] = {}
    active_ids: list[str] = []
    if not db_path.exists():
        return events, titles, active_ids

    con: sqlite3.Connection | None = None
    try:
        uri = f"file:{db_path.as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=0.5)
        rows = con.execute(
            "SELECT id, COALESCE(slug, ''), COALESCE(title, ''), COALESCE(directory, ''), "
            "COALESCE(tokens_input, 0), COALESCE(tokens_output, 0), "
            "COALESCE(tokens_reasoning, 0), COALESCE(tokens_cache_read, 0), "
            "COALESCE(tokens_cache_write, 0), COALESCE(model, ''), "
            "time_created, time_updated, time_busy, time_idle "
            "FROM session_v2"
        ).fetchall()
    except Exception:
        return events, titles, active_ids
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass

    src = str(db_path)
    now = time.time()
    for (
        sid,
        slug,
        title,
        directory,
        t_in,
        t_out,
        t_reas,
        t_cr,
        t_cw,
        model_raw,
        t_created,
        t_updated,
        t_busy,
        t_idle,
    ) in rows:
        session_id = str(sid or "default")
        clean_title = str(title or "").strip() or str(slug or "").strip() or session_id[:12]
        titles[session_id] = clean_title
        proj = short_project_name(str(directory or ""))

        model_name = "opencode-model"
        if model_raw:
            try:
                m_obj = json.loads(model_raw) if isinstance(model_raw, str) else model_raw
                if isinstance(m_obj, dict) and m_obj.get("id"):
                    model_name = str(m_obj["id"])
                elif isinstance(m_obj, str):
                    model_name = m_obj
            except Exception:
                model_name = str(model_raw)

        ts = parse_iso_utc(t_updated) or parse_iso_utc(t_created)
        if ts <= 0:
            ts = db_path.stat().st_mtime

        busy_ts = parse_iso_utc(t_busy)
        idle_ts = parse_iso_utc(t_idle)
        if busy_ts > 0 and (idle_ts <= 0 or busy_ts > idle_ts) and (now - busy_ts) < 300:
            active_ids.append(session_id)

        in_tok = int(t_in or 0)
        cr_tok = int(t_cr or 0)
        cw_tok = int(t_cw or 0)
        out_tok = int(t_out or 0) + int(t_reas or 0)
        if (in_tok + cr_tok + cw_tok + out_tok) <= 0:
            continue

        events.append(
            {
                "agent": "opencode",
                "timestamp": ts,
                "model": model_name,
                "input_tokens": in_tok,
                "cache_read_tokens": cr_tok,
                "cache_write_tokens": cw_tok,
                "output_tokens": out_tok,
                "session_id": session_id,
                "project": proj,
                "source_file": src,
            }
        )

    return events, titles, active_ids


class OpenCodeCollector(AgentCollector):
    agent_id = "opencode"
    display_name = "OpenCode"
    badge = "OC"
    accent_color = "#EC4899"

    def __init__(self, home_dir: Path | None = None) -> None:
        self.home_dir = home_dir or Path(os.environ.get("USERPROFILE", str(Path.home())))

    def collect(
        self,
        cache: FileEventCache,
        running_procs: set[str],
        extra_paths: list[str] | None = None,
    ) -> CollectorResult:
        default_db = self.home_dir / ".local" / "share" / "opencode" / "opencode.db"
        extra_roots = [Path(p) for p in (extra_paths or []) if p]

        db_files: list[Path] = [default_db] if default_db.is_file() else []
        if extra_roots:
            for cand in iter_files(extra_roots, "*.db"):
                if cand not in db_files:
                    db_files.append(cand)

        watched = [str(default_db), *[str(r) for r in extra_roots]]
        events: list[UsageEvent] = []
        titles: dict[str, str] = {}
        active_sessions: set[str] = set()
        latest_ts = 0.0
        err_msg: str | None = None

        for dbp in db_files:
            try:
                sig_mtime, sig_size = sqlite_stat_signature(dbp)
            except OSError:
                continue
            cached = cache.get(dbp, sig_mtime, sig_size)
            if cached is not None:
                ev_dicts, meta = cached
                if isinstance(meta, dict):
                    if isinstance(meta.get("titles"), dict):
                        titles.update({str(k): str(v) for k, v in meta["titles"].items()})
                    if isinstance(meta.get("active_ids"), list):
                        active_sessions.update(str(x) for x in meta["active_ids"])
            else:
                try:
                    ev_dicts, t_map, act_ids = _parse_opencode_sqlite(dbp)
                    titles.update(t_map)
                    active_sessions.update(act_ids)
                    cache.put(
                        dbp,
                        sig_mtime,
                        sig_size,
                        ev_dicts,
                        meta={"titles": t_map, "active_ids": act_ids},
                    )
                except Exception as exc:
                    err_msg = str(exc)
                    continue

            for d in ev_dicts:
                ev = UsageEvent.from_dict(d)
                events.append(ev)
                if ev.timestamp > latest_ts:
                    latest_ts = ev.timestamp

        has_logs = len(db_files) > 0
        proc_running = "opencode" in running_procs
        recent = latest_ts > 0 and (time.time() - latest_ts) < ACTIVE_RECENCY_SECONDS
        is_active = proc_running or bool(active_sessions) or recent

        if is_active:
            status = "Active"
        elif len(events) > 0 or has_logs:
            status = "Idle"
        elif (self.home_dir / ".config" / "opencode").exists():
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
            active_sessions=active_sessions,
            watched_paths=watched,
            files_scanned=len(db_files),
            is_active=is_active,
            has_logs=has_logs,
            status=status,
            error=err_msg,
        )
