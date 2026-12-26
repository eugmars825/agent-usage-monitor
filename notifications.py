from __future__ import annotations

from typing import Callable

from config import AppConfig
from models import AggregatedReport


class NotificationEngine:
    """Evaluates quota thresholds, resets, underuse pacing, and capacity drops with per-window deduplication."""

    def __init__(self) -> None:
        self._fired: set[tuple[str, str, str, int]] = set()
        self._prev_resets_at: dict[tuple[str, str], float] = {}
        self._prev_state: dict[tuple[str, str], str] = {}

    def send_test(self, dispatch_fn: Callable[[str, str], object] | None) -> tuple[str, str]:
        title = "AI Usage Monitor"
        body = "Test notification: Windows quota alerts are enabled."
        if dispatch_fn is not None:
            try:
                dispatch_fn(title, body)
            except Exception:
                pass
        return (title, body)

    def evaluate(
        self,
        report: AggregatedReport | None,
        config: AppConfig,
        now_ts: float,
        dispatch_fn: Callable[[str, str], object] | None = None,
    ) -> list[tuple[str, str]]:
        """Evaluate report against alert rules and dispatch unseen notifications."""
        if not config.notifications_enabled or not report or not report.account_rows:
            return []

        thresholds: set[int] = set(int(x) for x in (config.notify_levels or []) if 1 <= int(x) <= 100)
        if config.notify_every_10pct:
            thresholds.update(range(10, 100, 10))
        sorted_levels = sorted(thresholds)

        fired_now: list[tuple[str, str]] = []

        def _emit(key: tuple[str, str, str, int], title: str, body: str) -> None:
            if key in self._fired:
                return
            self._fired.add(key)
            fired_now.append((title, body))
            if dispatch_fn is not None:
                try:
                    dispatch_fn(title, body)
                except Exception:
                    pass

        for row in report.account_rows:
            if not row.notifications_enabled or row.pool_kind == "pool":
                continue

            for win in (row.w5h, row.w7d):
                rk = (row.row_key, win.window_key)
                prev_r = self._prev_resets_at.get(rk)
                prev_st = self._prev_state.get(rk)
                bucket = int(round(win.resets_at or win.window_start_ts or 0.0))

                if config.notify_on_reset and prev_st is not None:
                    resets_advanced = (
                        prev_r is not None
                        and win.resets_at is not None
                        and win.resets_at > (prev_r + 60.0)
                    )
                    entered_reset = (prev_st != "reset" and win.state == "reset")
                    if resets_advanced or entered_reset:
                        reset_bucket = int(round(win.resets_at or now_ts // 300))
                        _emit(
                            (row.row_key, win.window_key, "reset", reset_bucket),
                            f"{row.display_name} ({win.window_key})",
                            "Provider reset detected: quota window refreshed.",
                        )

                if win.resets_at is not None:
                    self._prev_resets_at[rk] = float(win.resets_at)
                self._prev_state[rk] = str(win.state)

                if win.used_percent is not None and win.state not in (
                    "account_unknown",
                    "unsynced",
                    "reset",
                    "stale",
                    "inactive",
                ):
                    for lvl in sorted_levels:
                        if float(win.used_percent) >= float(lvl):
                            _emit(
                                (row.row_key, win.window_key, f"lvl_{lvl}", bucket),
                                f"{row.display_name} ({win.window_key})",
                                f"{win.used_percent:.0f}% used (reached {lvl}% threshold)",
                            )

            w7 = row.w7d
            bucket7 = int(round(w7.resets_at or w7.window_start_ts or 0.0))
            if (
                config.notify_weekly_unused
                and w7.elapsed_frac is not None
                and w7.elapsed_frac >= 0.70
                and w7.projected_high_pct is not None
                and w7.projected_high_pct < 35.0
                and w7.state not in ("account_unknown", "unsynced", "reset", "inactive")
            ):
                _emit(
                    (row.row_key, "7d", "weekly_unused", bucket7),
                    row.display_name,
                    f"Pacing to leave the weekly plan mostly unused (projected {w7.projected_low_pct or 0:.0f}-{w7.projected_high_pct:.0f}%).",
                )

            if config.notify_allowance_shrank and row.allowance_shrank:
                _emit(
                    (row.row_key, "7d", "allowance_shrank", bucket7),
                    row.display_name,
                    "Weekly allowance shrank compared to previous capacity.",
                )

        return fired_now
