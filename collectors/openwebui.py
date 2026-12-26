from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
import urllib.request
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

_EMPTY_JSON_LITERALS = frozenset({"", '""', "''", "null", "none", "[]", "{}"})


def _extract_meaningful_text(*parts: Any) -> str:
    chunks: list[str] = []
    for raw in parts:
        if raw is None:
            continue
        s = str(raw).strip()
        if s.lower() in _EMPTY_JSON_LITERALS:
            continue
        chunks.append(s)
    return "\n".join(chunks).strip()


def _usage_tokens_from_dict(usage: dict[str, Any], info: dict[str, Any] | None = None) -> tuple[int, int, int]:
    """Extract (input_tokens, cache_read_tokens, output_tokens) honoring total_tokens."""
    inf = info or {}
    in_tok = int(
        usage.get("input_tokens")
        or usage.get("prompt_tokens")
        or inf.get("prompt_eval_count")
        or usage.get("prompt_eval_count")
        or 0
    )
    cr_tok = int(
        usage.get("cached_tokens")
        or usage.get("cache_read_input_tokens")
        or 0
    )
    out_tok = int(
        usage.get("output_tokens")
        or usage.get("completion_tokens")
        or inf.get("eval_count")
        or usage.get("eval_count")
        or 0
    )
    tot_rep = int(usage.get("total_tokens") or 0)
    known = in_tok + cr_tok + out_tok
    if tot_rep > known:
        in_tok += tot_rep - known
    return in_tok, cr_tok, out_tok


def _extract_messages_from_chat_obj(
    chat_id: str,
    title: str,
    chat_obj: dict[str, Any],
    fallback_ts: float,
    source_file: str,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    history = chat_obj.get("history")
    raw_msgs: Any = None
    if isinstance(history, dict) and history.get("messages"):
        raw_msgs = history.get("messages")
    elif chat_obj.get("messages"):
        raw_msgs = chat_obj.get("messages")

    msg_list: list[dict[str, Any]] = []
    if isinstance(raw_msgs, dict):
        msg_list = [m for m in raw_msgs.values() if isinstance(m, dict)]
        msg_list.sort(key=lambda m: parse_iso_utc(m.get("timestamp")))
    elif isinstance(raw_msgs, list):
        msg_list = [m for m in raw_msgs if isinstance(m, dict)]

    default_models = chat_obj.get("models")
    default_model = (
        str(default_models[0])
        if isinstance(default_models, list) and default_models
        else "openwebui-model"
    )

    prev_user_len = 0
    for m in msg_list:
        role = str(m.get("role") or "").lower()
        content = str(m.get("content") or "")
        if role in {"user", "system"}:
            prev_user_len += len(content)
            continue
        if role != "assistant":
            continue

        usage = m.get("usage") if isinstance(m.get("usage"), dict) else {}
        info = m.get("info") if isinstance(m.get("info"), dict) else {}

        in_tok, cr_tok, out_tok = _usage_tokens_from_dict(usage, info)

        if (in_tok + cr_tok + out_tok) == 0:
            cleaned = _extract_meaningful_text(content)
            if not cleaned:
                continue
            in_tok = max(1, prev_user_len // 4) if prev_user_len > 0 else 0
            out_tok = max(1, len(cleaned) // 4)

        prev_user_len = min(256_000, prev_user_len + len(content))
        ts = parse_iso_utc(m.get("timestamp")) or fallback_ts
        if ts <= 0:
            continue

        model = str(m.get("model") or m.get("modelName") or default_model)
        events.append(
            {
                "agent": "openwebui",
                "timestamp": ts,
                "model": model,
                "input_tokens": in_tok,
                "cache_read_tokens": cr_tok,
                "cache_write_tokens": 0,
                "output_tokens": out_tok,
                "session_id": chat_id,
                "project": title or "OpenWebUI",
                "source_file": source_file,
            }
        )
    return events


def _parse_openwebui_sqlite(db_path: Path) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Read OpenWebUI webui.db strictly read-only across normalized chat_message and legacy chat JSON."""
    events: list[dict[str, Any]] = []
    titles: dict[str, str] = {}
    if not db_path.exists():
        return events, titles

    con: sqlite3.Connection | None = None
    tables: set[str] = set()
    chat_rows: list[tuple[Any, Any, Any, Any, Any]] = []
    msg_rows: list[tuple[Any, Any, Any, Any, Any, Any, Any, Any]] = []
    try:
        uri = f"file:{db_path.as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=0.5)
        tables = {
            str(r[0])
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "chat" in tables:
            chat_rows = con.execute(
                "SELECT id, COALESCE(title, ''), chat, updated_at, created_at FROM chat"
            ).fetchall()
        if "chat_message" in tables:
            msg_rows = con.execute(
                "SELECT chat_id, role, COALESCE(model_id, ''), usage, "
                "COALESCE(content, ''), COALESCE(output, ''), created_at, updated_at "
                "FROM chat_message ORDER BY chat_id, created_at, id"
            ).fetchall()
    except Exception:
        return events, titles
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass

    src = str(db_path)
    try:
        db_mtime = db_path.stat().st_mtime
    except OSError:
        db_mtime = 0.0

    chat_objs: dict[str, tuple[str, dict[str, Any] | None, float]] = {}
    chat_default_models: dict[str, str] = {}
    for chat_id, title, chat_raw, updated_at, created_at in chat_rows:
        cid = str(chat_id or "default")
        t_clean = str(title or "").strip()
        if t_clean:
            titles[cid] = t_clean

        chat_obj: dict[str, Any] | None = None
        try:
            parsed = json.loads(chat_raw) if isinstance(chat_raw, str) else chat_raw
            if isinstance(parsed, dict):
                chat_obj = parsed
        except Exception:
            chat_obj = None

        if isinstance(chat_obj, dict):
            dm = chat_obj.get("models")
            if isinstance(dm, list) and dm:
                chat_default_models[cid] = str(dm[0])

        fb_ts = parse_iso_utc(updated_at) or parse_iso_utc(created_at) or db_mtime
        chat_objs[cid] = (t_clean, chat_obj, fb_ts)

    seen_chat_ids: set[str] = set()
    pending_user_chars: dict[str, int] = {}
    for chat_id, role, model_id, usage_raw, content, output, created_at, updated_at in msg_rows:
        cid = str(chat_id or "default")
        r = str(role or "").strip().lower()
        u_txt = _extract_meaningful_text(content)
        if r in {"user", "system"}:
            pending_user_chars[cid] = min(256_000, pending_user_chars.get(cid, 0) + len(u_txt))
            continue
        if r != "assistant":
            continue

        usage: dict[str, Any] = {}
        if usage_raw:
            try:
                u_parsed = json.loads(usage_raw) if isinstance(usage_raw, str) else usage_raw
                if isinstance(u_parsed, dict):
                    usage = u_parsed
            except Exception:
                usage = {}

        in_tok, cr_tok, out_tok = _usage_tokens_from_dict(usage)
        cleaned = _extract_meaningful_text(content, output)

        if (in_tok + cr_tok + out_tok) == 0:
            if not cleaned:
                continue
            p_chars = pending_user_chars.get(cid, 0)
            in_tok = max(1, p_chars // 4) if p_chars > 0 else 0
            out_tok = max(1, len(cleaned) // 4)

        pending_user_chars[cid] = min(256_000, pending_user_chars.get(cid, 0) + len(cleaned))
        ts = parse_iso_utc(created_at) or parse_iso_utc(updated_at) or db_mtime
        if ts <= 0:
            continue

        model = str(model_id or "").strip() or chat_default_models.get(cid, "openwebui-model")
        t_clean = titles.get(cid, "")
        events.append(
            {
                "agent": "openwebui",
                "timestamp": ts,
                "model": model,
                "input_tokens": in_tok,
                "cache_read_tokens": cr_tok,
                "cache_write_tokens": 0,
                "output_tokens": out_tok,
                "session_id": cid,
                "project": t_clean or "OpenWebUI",
                "source_file": src,
            }
        )
        seen_chat_ids.add(cid)

    for cid, (t_clean, chat_obj, fb_ts) in chat_objs.items():
        if cid in seen_chat_ids or not isinstance(chat_obj, dict):
            continue
        events.extend(_extract_messages_from_chat_obj(cid, t_clean, chat_obj, fb_ts, src))

    return events, titles


def _fetch_openwebui_api(url: str, api_key: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
    events: list[dict[str, Any]] = []
    titles: dict[str, str] = {}
    endpoint = f"{url.rstrip('/')}/api/v1/chats"
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(endpoint, headers=headers)
    with urllib.request.urlopen(req, timeout=1.5) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    if not isinstance(data, list):
        return events, titles
    for item in data:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "")
        t_clean = str(item.get("title") or "").strip()
        if cid and t_clean:
            titles[cid] = t_clean
        chat_obj = item.get("chat")
        if isinstance(chat_obj, dict):
            fb_ts = parse_iso_utc(item.get("updated_at")) or parse_iso_utc(item.get("created_at"))
            events.extend(_extract_messages_from_chat_obj(cid, t_clean, chat_obj, fb_ts, endpoint))
    return events, titles


class OpenWebUICollector(AgentCollector):
    agent_id = "openwebui"
    display_name = "OpenWebUI"
    badge = "OW"
    accent_color = "#06B6D4"

    def __init__(
        self,
        home_dir: Path | None = None,
        api_url: str = "",
        api_key: str = "",
    ) -> None:
        self._explicit_home = home_dir
        self.home_dir = home_dir or Path(os.environ.get("USERPROFILE", str(Path.home())))
        if home_dir is not None:
            self.appdata = home_dir / "AppData" / "Roaming"
            self.local_appdata = home_dir / "AppData" / "Local"
        else:
            self.appdata = Path(os.environ.get("APPDATA", str(self.home_dir / "AppData" / "Roaming")))
            self.local_appdata = Path(os.environ.get("LOCALAPPDATA", str(self.home_dir / "AppData" / "Local")))
        self.api_url = api_url.strip().rstrip("/")
        self.api_key = api_key.strip()

    def _discover_system_dbs(self) -> list[Path]:
        cands: list[Path] = []
        env_data_dir = os.environ.get("DATA_DIR", "").strip()
        if env_data_dir:
            cands.append(Path(env_data_dir) / "webui.db")

        for cmd_name in ("open-webui", "openwebui"):
            exe_str = shutil.which(cmd_name)
            if not exe_str:
                continue
            try:
                exe_p = Path(exe_str).resolve()
                venv_root = exe_p.parent.parent
                cands.append(venv_root / "Lib" / "site-packages" / "open_webui" / "data" / "webui.db")
                cands.append(venv_root / "data" / "webui.db")
                cands.extend(venv_root.glob("lib/python*/site-packages/open_webui/data/webui.db"))
            except OSError:
                pass

        for pattern_root, glob_pat in [
            (self.local_appdata / "Programs" / "Python", "Python*/Lib/site-packages/open_webui/data/webui.db"),
            (self.appdata / "Python", "Python*/site-packages/open_webui/data/webui.db"),
        ]:
            try:
                if pattern_root.is_dir():
                    cands.extend(pattern_root.glob(glob_pat))
            except OSError:
                pass

        cands.extend(
            [
                self.home_dir / ".local" / "pipx" / "venvs" / "open-webui" / "Lib" / "site-packages" / "open_webui" / "data" / "webui.db",
                self.appdata / "uv" / "tools" / "open-webui" / "Lib" / "site-packages" / "open_webui" / "data" / "webui.db",
            ]
        )
        return [p for p in cands if p.is_file()]

    def collect(
        self,
        cache: FileEventCache,
        running_procs: set[str],
        extra_paths: list[str] | None = None,
    ) -> CollectorResult:
        default_dbs = [
            self.home_dir / ".open-webui" / "webui.db",
            self.appdata / "open-webui" / "webui.db",
            self.local_appdata / "open-webui" / "webui.db",
            self.home_dir / "open-webui" / "backend" / "data" / "webui.db",
        ]
        extra_roots = [Path(p) for p in (extra_paths or []) if p]

        raw_dbs: list[Path] = [p for p in default_dbs if p.is_file()]
        if self._explicit_home is None:
            raw_dbs.extend(self._discover_system_dbs())
        if extra_roots:
            raw_dbs.extend(iter_files(extra_roots, "*.db"))
            raw_dbs.extend(iter_files(extra_roots, "*.sqlite"))

        seen_keys: set[str] = set()
        db_files: list[Path] = []
        for cand in raw_dbs:
            if not cand.is_file():
                continue
            key = os.path.normcase(os.path.abspath(str(cand)))
            if key not in seen_keys:
                seen_keys.add(key)
                db_files.append(cand)

        primary_watch = str(db_files[0]) if db_files else str(default_dbs[0])
        watched = [primary_watch, *[str(r) for r in extra_roots]]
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
                    ev_dicts, t_map = _parse_openwebui_sqlite(dbp)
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

        # Optional local HTTP API if user configured openwebui_url
        api_ok = False
        if not db_files and self.api_url:
            try:
                ev_dicts, t_map = _fetch_openwebui_api(self.api_url, self.api_key)
                titles.update(t_map)
                api_ok = True
                for d in ev_dicts:
                    ev = UsageEvent.from_dict(d)
                    events.append(ev)
                    if ev.timestamp > latest_ts:
                        latest_ts = ev.timestamp
            except Exception as exc:
                err_msg = str(exc)

        has_logs = len(db_files) > 0 or api_ok
        proc_running = "open-webui" in running_procs or "openwebui" in running_procs
        recent = latest_ts > 0 and (time.time() - latest_ts) < ACTIVE_RECENCY_SECONDS
        is_active = proc_running or recent

        if is_active:
            status = "Active"
        elif len(events) > 0:
            status = "Idle"
        elif has_logs:
            status = "Idle"
        else:
            status = "Ready (set webui.db)"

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
