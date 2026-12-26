from __future__ import annotations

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
    sqlite_stat_signature,
)
from models import UsageEvent


def _resolve_local_appdata(home_dir: Path | None) -> Path:
    if home_dir is not None:
        return home_dir / "AppData" / "Local"
    raw = os.environ.get("LOCALAPPDATA")
    if raw:
        return Path(raw)
    return Path.home() / "AppData" / "Local"


def _parse_ollama_sqlite(db_path: Path) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Read Ollama db.sqlite strictly read-only and pair user prompts with assistant replies."""
    events: list[dict[str, Any]] = []
    titles: dict[str, str] = {}
    if not db_path.exists():
        return events, titles

    con: sqlite3.Connection | None = None
    try:
        uri = f"file:{db_path.as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=0.5)
        rows = con.execute(
            "SELECT m.chat_id, COALESCE(c.title, ''), m.role, "
            "COALESCE(m.content, ''), COALESCE(m.thinking, ''), "
            "COALESCE(m.model_name, ''), m.created_at "
            "FROM messages m "
            "LEFT JOIN chats c ON c.id = m.chat_id "
            "ORDER BY m.chat_id, m.id"
        ).fetchall()
    except Exception:
        return events, titles
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass

    pending_prompt_chars: dict[str, int] = {}
    src = str(db_path)

    for chat_id, title, role, content, thinking, model_name, created_at in rows:
        cid = str(chat_id or "default")
        if title and cid not in titles:
            titles[cid] = str(title).strip()

        r = str(role or "").strip().lower()
        body = str(content or "")
        think = str(thinking or "")

        if r in {"user", "system"}:
            pending_prompt_chars[cid] = pending_prompt_chars.get(cid, 0) + len(body)
            continue

        if r == "assistant":
            prompt_chars = pending_prompt_chars.get(cid, 0)
            in_tok = max(1, prompt_chars // 4) if prompt_chars > 0 else 0
            out_chars = len(body) + len(think)
            out_tok = max(1, out_chars // 4) if out_chars > 0 else 1
            # Carry response length as context for next turn
            pending_prompt_chars[cid] = min(256_000, prompt_chars + len(body))

            ts = parse_iso_utc(created_at)
            if ts <= 0:
                ts = db_path.stat().st_mtime

            events.append(
                {
                    "agent": "ollama",
                    "timestamp": ts,
                    "model": str(model_name or "ollama-local"),
                    "input_tokens": in_tok,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": out_tok,
                    "session_id": cid,
                    "project": "Ollama Desktop",
                    "source_file": src,
                }
            )

    return events, titles


def _count_ollama_manifests(manifests_dir: Path) -> int:
    if not manifests_dir.is_dir():
        return 0
    try:
        return sum(1 for p in manifests_dir.rglob("*") if p.is_file())
    except OSError:
        return 0


class OllamaCollector(AgentCollector):
    agent_id = "ollama"
    display_name = "Ollama"
    badge = "OL"
    accent_color = "#F97316"

    def __init__(self, home_dir: Path | None = None) -> None:
        self._explicit_home = home_dir
        self.home_dir = home_dir or Path(os.environ.get("USERPROFILE", str(Path.home())))
        self.local_appdata = _resolve_local_appdata(home_dir)

    def collect(
        self,
        cache: FileEventCache,
        running_procs: set[str],
        extra_paths: list[str] | None = None,
    ) -> CollectorResult:
        default_db = self.local_appdata / "Ollama" / "db.sqlite"
        manifests_dir = self.home_dir / ".ollama" / "models" / "manifests"
        extra_roots = [Path(p) for p in (extra_paths or []) if p]

        db_files: list[Path] = []
        if default_db.is_file():
            db_files.append(default_db)
        if extra_roots:
            db_files.extend(iter_files(extra_roots, "*.sqlite"))
            db_files.extend(iter_files(extra_roots, "*.db"))

        watched = [str(default_db), *[str(r) for r in extra_roots]]
        events: list[UsageEvent] = []
        titles: dict[str, str] = {}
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
                t_map = meta.get("titles") if isinstance(meta, dict) else None
                if isinstance(t_map, dict):
                    titles.update({str(k): str(v) for k, v in t_map.items()})
            else:
                try:
                    ev_dicts, t_map = _parse_ollama_sqlite(dbp)
                    titles.update(t_map)
                    cache.put(dbp, sig_mtime, sig_size, ev_dicts, meta={"titles": t_map})
                except Exception as exc:
                    err_msg = str(exc)
                    continue

            for d in ev_dicts:
                ev = UsageEvent.from_dict(d)
                events.append(ev)
                if ev.timestamp > latest_ts:
                    latest_ts = ev.timestamp

        model_count = _count_ollama_manifests(manifests_dir)
        has_logs = len(events) > 0 or len(db_files) > 0
        proc_running = "ollama" in running_procs or "ollama app" in running_procs
        recent = latest_ts > 0 and (time.time() - latest_ts) < ACTIVE_RECENCY_SECONDS
        is_active = proc_running or recent

        if is_active:
            status = "Active"
        elif len(events) > 0:
            status = "Idle"
        elif model_count > 0:
            status = f"Ready ({model_count} models)"
        elif (self.local_appdata / "Ollama").exists() or (self.home_dir / ".ollama").exists():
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
            watched_paths=watched,
            files_scanned=len(db_files),
            is_active=is_active,
            has_logs=has_logs,
            status=status,
            error=err_msg,
        )
