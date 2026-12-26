from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from config import DATA_DIR

CACHE_PATH = DATA_DIR / "file_cache.json"
CACHE_VERSION = 1


def _norm_key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


class FileEventCache:
    """Persistent mtime_ns + size cache so unchanged log files are never re-parsed."""

    def __init__(self, path: Path = CACHE_PATH) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("version") == CACHE_VERSION:
                entries = raw.get("entries")
                if isinstance(entries, dict):
                    self._entries = entries
        except Exception:
            self._entries = {}

    def get(
        self,
        file_path: Path | str,
        mtime_ns: int,
        size: int,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
        key = _norm_key(file_path)
        with self._lock:
            entry = self._entries.get(key)
            if not isinstance(entry, dict):
                return None
            if entry.get("mtime_ns") == mtime_ns and entry.get("size") == size:
                events = entry.get("events")
                meta = entry.get("meta")
                if isinstance(events, list):
                    return events, meta if isinstance(meta, dict) else {}
            return None

    def put(
        self,
        file_path: Path | str,
        mtime_ns: int,
        size: int,
        events: list[dict[str, Any]],
        meta: dict[str, Any] | None = None,
    ) -> None:
        key = _norm_key(file_path)
        with self._lock:
            self._entries[key] = {
                "mtime_ns": mtime_ns,
                "size": size,
                "events": events,
                "meta": meta or {},
            }
            self._dirty = True

    def save(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            # Prune deleted files before writing
            stale = [k for k in self._entries if not os.path.exists(k)]
            for k in stale:
                del self._entries[k]
            payload = {
                "version": CACHE_VERSION,
                "entries": self._entries,
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self.path)
            self._dirty = False
