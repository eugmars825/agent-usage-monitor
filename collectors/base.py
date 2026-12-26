from __future__ import annotations

import os
import urllib.parse
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import psutil

from cache import FileEventCache
from models import RateLimitInfo, UsageEvent

ACTIVE_RECENCY_SECONDS = 180.0


@dataclass
class CollectorResult:
    """Raw events and metadata returned by a single agent collector."""

    agent_id: str
    display_name: str
    badge: str
    accent_color: str
    events: list[UsageEvent] = field(default_factory=list)
    session_titles: dict[str, str] = field(default_factory=dict)
    session_projects: dict[str, str] = field(default_factory=dict)
    active_sessions: set[str] = field(default_factory=set)
    watched_paths: list[str] = field(default_factory=list)
    files_scanned: int = 0
    is_active: bool = False
    has_logs: bool = False
    status: str = "Ready (no logs)"
    rate_limits: RateLimitInfo | None = None
    error: str | None = None
    active_account_email: str = ""
    last_event_ts: float = 0.0


def parse_iso_utc(value: str | float | int | None) -> float:
    """Parse ISO-8601 timestamp or epoch number into UTC Unix seconds."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        num = float(value)
        if num > 1e12:  # milliseconds
            num /= 1000.0
        return num
    s = str(value).strip()
    if not s:
        return 0.0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def get_running_process_names() -> set[str]:
    """Snapshot running process names once per refresh cycle."""
    names: set[str] = set()
    try:
        for proc in psutil.process_iter(["name"]):
            name = (proc.info.get("name") or "").strip().lower()
            if name:
                names.add(name)
                if name.endswith(".exe"):
                    names.add(name[:-4])
    except Exception:
        pass
    return names


def short_project_name(raw: str) -> str:
    """Extract a readable leaf project name from a filesystem path or file URI."""
    if not raw:
        return ""
    s = raw.strip()
    if s.startswith("["):
        # Sometimes JSON-encoded array of URIs
        try:
            import json
            arr = json.loads(s)
            if isinstance(arr, list) and arr:
                s = str(arr[0])
        except Exception:
            pass
    if s.startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        s = urllib.parse.unquote(parsed.path or "")
        if len(s) >= 3 and s[0] == "/" and s[2] == ":":
            s = s[1:]
    s = s.rstrip("/\\")
    if not s:
        return ""
    leaf = os.path.basename(s.replace("\\", os.sep).replace("/", os.sep))
    return leaf or s


def sqlite_stat_signature(db_path: Path) -> tuple[int, int]:
    """Combine main SQLite file and companion -wal file stats for cache invalidation."""
    st = db_path.stat()
    mtime_ns = st.st_mtime_ns
    size = st.st_size
    wal_path = Path(f"{db_path}-wal")
    try:
        if wal_path.is_file():
            wst = wal_path.stat()
            mtime_ns = max(mtime_ns, wst.st_mtime_ns)
            size += wst.st_size
    except OSError:
        pass
    return mtime_ns, size


def iter_files(roots: Iterable[Path], pattern: str) -> list[Path]:
    """Collect matching files from existing directory roots or direct file paths."""
    seen: set[str] = set()
    out: list[Path] = []
    for root in roots:
        try:
            if not root.exists():
                continue
            if root.is_file():
                key = os.path.normcase(os.path.abspath(str(root)))
                if key not in seen:
                    seen.add(key)
                    out.append(root)
            elif root.is_dir():
                for p in root.rglob(pattern):
                    if p.is_file():
                        key = os.path.normcase(os.path.abspath(str(p)))
                        if key not in seen:
                            seen.add(key)
                            out.append(p)
        except OSError:
            continue
    return out


class AgentCollector(ABC):
    """Base interface implemented by every AI agent usage collector."""

    agent_id: str
    display_name: str
    badge: str
    accent_color: str

    @abstractmethod
    def collect(
        self,
        cache: FileEventCache,
        running_procs: set[str],
        extra_paths: list[str] | None = None,
    ) -> CollectorResult:
        """Scan local logs and return normalized events and agent state."""
