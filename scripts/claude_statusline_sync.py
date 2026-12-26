"""Official Claude Code statusLine helper for AI Agent Usage Monitor.

Reads Claude Code's statusLine JSON payload from stdin, writes rate_limits
(five_hour and seven_day) atomically with a written_at timestamp to
%USERPROFILE%\\.claude\\usage_monitor_rate_limits.json, and prints a concise
status line for Claude Code without ever blocking or failing.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any


def _default_output_path() -> Path:
    override = os.environ.get("CLAUDE_RATE_LIMITS_OUT", "").strip()
    if override:
        return Path(override)
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    return home / ".claude" / "usage_monitor_rate_limits.json"


def _extract_window(win: Any) -> dict[str, Any] | None:
    if not isinstance(win, dict):
        return None
    raw_pct = win.get("used_percentage")
    if raw_pct is None:
        return None
    try:
        pct = float(raw_pct)
    except (TypeError, ValueError):
        return None
    out: dict[str, Any] = {"used_percentage": max(0.0, min(100.0, pct))}
    if "resets_at" in win and win.get("resets_at") is not None:
        out["resets_at"] = win.get("resets_at")
    return out


def sync_payload(payload: dict[str, Any], out_path: Path | None = None, now_ts: float | None = None) -> str:
    rl_in = payload.get("rate_limits")
    parts: list[str] = []
    out_rl: dict[str, dict[str, Any]] = {}

    if isinstance(rl_in, dict):
        five_h = _extract_window(rl_in.get("five_hour"))
        if five_h is not None:
            out_rl["five_hour"] = five_h
            parts.append(f"5h {100.0 - five_h['used_percentage']:.0f}%")

        seven_d = _extract_window(rl_in.get("seven_day"))
        if seven_d is not None:
            out_rl["seven_day"] = seven_d
            parts.append(f"7d {100.0 - seven_d['used_percentage']:.0f}%")

    if out_rl:
        target = out_path or _default_output_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "written_at": float(now_ts if now_ts is not None else time.time()),
            "rate_limits": out_rl,
        }
        tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    if parts:
        return " | ".join(parts)

    model = payload.get("model")
    if isinstance(model, dict) and model.get("display_name"):
        return str(model["display_name"])
    return "Claude Code"


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw and raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except Exception:
        payload = {}

    try:
        line = sync_payload(payload)
    except Exception:
        line = "Claude Code"

    if line:
        sys.stdout.write(line)
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
