from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import threading
import tkinter as tk
from copy import deepcopy
from pathlib import Path

import win32api
import win32event
import winerror

APP_ROOT = Path(__file__).resolve().parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from accounts import remove_account_with_undo, restore_account_snapshot
from aggregator import UsageAggregator
from claude_live import (
    PRIMARY_ACCOUNT_ID,
    SYNC_KEY as CLAUDE_SYNC_KEY,
    ClaudeLivePool,
    normalize_account_id,
    sync_key_for_account,
    usage_to_quota_sync,
)
from config import DATA_DIR, AppConfig, is_startup_enabled, set_startup_enabled
from models import AggregatedReport
from notifications import NotificationEngine
from settings_window import SettingsActions, SettingsWindow
from taskbar_bar import TaskbarWidgetBar
from tray import SystemTrayController, signal_existing_instance
from ui import MonitorFlyout

MUTEX_NAME = "AIAgentUsageMonitor_SingleInstance_v1"


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class UsageMonitorApp:
    """Coordinates the collector aggregator, Windows 11 taskbar bar, tray icon, and popover."""

    def __init__(self, show_on_start: bool = False, diag_bar: bool = False) -> None:
        self.config = AppConfig.load()
        self.aggregator = UsageAggregator()
        self.notifier = NotificationEngine()

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("AI Usage Monitor")

        self._scan_lock = threading.Lock()
        self._scan_in_flight = False
        self._refresh_job: str | None = None
        self._closing = False

        initial_report = self.aggregator.build_report(self.config, rescan=True)

        self._last_anchor_source: str = "bar"
        self.bar = TaskbarWidgetBar(
            root=self.root,
            config=self.config,
            on_toggle_popover=self._toggle_popover_from_bar,
            on_refresh=self.manual_refresh,
            on_toggle_pin=self.toggle_pin,
            on_toggle_startup=self.toggle_startup,
            on_hide_bar=self.toggle_bar_visibility,
            on_quit=self.quit,
            get_startup_state=is_startup_enabled,
            on_theme_changed=self.on_bar_theme_changed,
            on_toggle_only_used=self.toggle_bar_only_used,
            on_external_activity=self._on_external_activity,
            on_select_range=self.on_range_change,
            on_select_display_mode=self.on_display_mode_change,
            on_click_slot=self.on_click_pill_slot,
            on_open_settings=self.open_settings,
            get_claude_menu=self._claude_menu_state,
            on_claude_click=self._on_claude_menu_click,
            on_position_changed=lambda: self.flyout._reposition() if self.flyout.is_visible() else None,
            role=None,
            on_toggle_bar=self.toggle_bar_visibility,
            on_toggle_bubble=self.switch_widget_display_mode,
            get_bar_visible=lambda: bool(self.bar.is_visible()),
            get_bubble_visible=lambda: (str(self.config.pill_dock_mode or "taskbar") == "bubble"),
        )

        self.flyout = MonitorFlyout(
            root=self.root,
            config=self.config,
            get_anchor_rect=self._get_active_anchor_rect,
            get_anchor_mode=self._get_active_anchor_mode,
            on_range_change=self.on_range_change,
            on_refresh=self.manual_refresh,
            on_toggle_pin=self.toggle_pin,
            on_save_settings=self.on_save_settings,
            on_reset_bar_pos=self.reset_bar_position,
            on_quit=self.quit,
            get_startup_state=is_startup_enabled,
            on_theme_preview=self.on_theme_preview,
            on_visibility_changed=lambda _vis: self.root.after(40, self._reassert_widgets),
            on_display_mode_change=self.on_display_mode_change,
            on_send_test_notification=lambda: self.notifier.send_test(self.tray.show_toast),
        )
        base_ignored = {h for h in (self.flyout.get_hwnd(), self.flyout.get_backdrop_hwnd()) if h}
        self.bar.set_ignored_top_hwnds(base_ignored)
        self.flyout._on_open_settings = self.open_settings
        self.flyout._on_opacity_preview = self.on_opacity_preview
        self.flyout._get_antigravity_events = self._get_antigravity_events

        # Live Claude Pro multi-account OAuth pool ("Sign in with Claude" in Connect Hub & Settings)
        cp_accts = self.config.claude_pro_accounts if isinstance(self.config.claude_pro_accounts, dict) else {}
        acct_ids: list[str] = []
        disp_names: dict[str, str] = {}
        for aid, meta in cp_accts.items():
            nid = normalize_account_id(aid)
            if nid not in acct_ids:
                acct_ids.append(nid)
            if isinstance(meta, dict) and meta.get("display_name"):
                disp_names[nid] = str(meta["display_name"])

        self.claude_pool = ClaudeLivePool(
            on_usage=lambda aid, usage, ts: self._dispatch(lambda a=aid, u=usage, t=ts: self._on_claude_usage(u, t, account_id=a)),
            on_status=lambda aid, _st: self._dispatch(lambda a=aid: self._on_claude_status(a)),
            account_ids=acct_ids,
            display_names=disp_names,
        )
        self.claude = self.claude_pool.get_client(PRIMARY_ACCOUNT_ID)

        self.flyout._connect_callbacks = {
            "sign_in": self.claude_sign_in,
            "sign_out": self.claude_sign_out_with_undo,
            "restore": self.claude_restore_account,
            "refresh": self.claude_refresh_account,
            "cancel_sign_in": self.claude_cancel_sign_in,
            "reopen_browser": self.claude_reopen_browser,
            "remove_account": self.remove_quota_account_with_undo,
            "restore_account": self.restore_quota_account,
            "get_statuses": self.claude_pool.get_all_statuses,
            "get_bar_pos": self.bar_pos_snapshot,
            "restore_bar_pos": self.restore_bar_position,
        }

        self.settings_win = SettingsWindow(
            root=self.root,
            flyout=self.flyout,
            actions=SettingsActions(
                select_theme=self.on_select_theme,
                select_backdrop=self.on_select_backdrop,
                preview_opacity=self.on_opacity_preview,
                select_display_mode=self.on_display_mode_change,
                select_range=self.on_range_change,
                toggle_bar=self.toggle_bar_visibility,
                get_bar_visible=self.bar.is_visible,
                toggle_bubble=self.switch_widget_display_mode,
                get_bubble_visible=lambda: (str(self.config.pill_dock_mode or "taskbar") == "bubble"),
                toggle_pin=self.toggle_pin,
                get_pinned=lambda: bool(self.config.pinned),
                toggle_startup=self.toggle_startup,
                get_startup=is_startup_enabled,
                open_data_dir=self.open_data_dir,
                claude_sign_in=self.claude_sign_in,
                claude_sign_out=self.claude_sign_out_with_undo,
                claude_refresh=self.claude_refresh_account,
                get_claude_status=lambda: self.claude_pool.get_all_statuses().get(PRIMARY_ACCOUNT_ID),
                get_claude_statuses=self.claude_pool.get_all_statuses,
                claude_restore=self.claude_restore_account,
                claude_cancel_sign_in=self.claude_cancel_sign_in,
                claude_reopen_browser=self.claude_reopen_browser,
                remove_account=self.remove_quota_account_with_undo,
                restore_account=self.restore_quota_account,
            ),
            icon_path=str(DATA_DIR / "tray_icon.ico"),
        )

        self.tray = SystemTrayController(
            on_toggle=lambda: self._dispatch(self.toggle_popover),
            on_show=lambda: self._dispatch(self.show_popover),
            on_refresh=lambda: self._dispatch(self.manual_refresh),
            on_toggle_pin=lambda: self._dispatch(self.toggle_pin),
            on_toggle_startup=lambda: self._dispatch(self.toggle_startup),
            on_open_data_dir=lambda: self._dispatch(self.open_data_dir),
            on_quit=lambda: self._dispatch(self.quit),
            get_pin_state=lambda: self.config.pinned,
            get_startup_state=is_startup_enabled,
            on_toggle_bar=lambda: self._dispatch(self.toggle_bar_visibility),
            on_reset_bar_pos=lambda: self._dispatch(self.reset_bar_position),
            get_bar_visible=self.bar.is_visible,
            on_toggle_bubble=lambda: self._dispatch(self.switch_widget_display_mode),
            get_bubble_visible=lambda: (str(self.config.pill_dock_mode or "taskbar") == "bubble"),
            on_select_theme=lambda t, c: self._dispatch(lambda t=t, c=c: self.on_select_theme(t, c)),
            get_theme_state=lambda: (self.config.bar_theme, self.config.bar_color),
            on_select_range=lambda r: self._dispatch(lambda r=r: self.on_range_change(r)),
            get_range_state=lambda: self.config.time_range,
            on_select_display_mode=lambda m: self._dispatch(lambda m=m: self.on_display_mode_change(m)),
            get_display_mode_state=lambda: self.config.display_mode,
            on_hotkey_sync=lambda: self._dispatch(self.open_claude_pro_sync),
            on_open_settings=lambda: self._dispatch(self.open_settings),
            get_claude_menu=self._claude_menu_state,
            on_claude_click=lambda: self._dispatch(self._on_claude_menu_click),
        )

        self._apply_report(initial_report)
        self.tray.start(initial_report=initial_report)
        self.claude_pool.start()

        if show_on_start:
            self.root.after(120, self.show_popover)

        if diag_bar:
            self.root.after(200, lambda: self._write_bar_diag("startup"))
            self.root.after(1400, lambda: self._write_bar_diag("after_1200ms"))

        self._schedule_next_refresh()

    def _reassert_widgets(self) -> None:
        if self._closing:
            return
        self.bar.ensure_on_top(force=True)

    def _on_external_activity(self) -> None:
        if self._closing:
            return
        self.flyout.ensure_on_top()
        self.bar.ensure_on_top(force=False)

    def _write_bar_diag(self, phase: str) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            diag_path = DATA_DIR / "bar_diag.json"
            existing: dict[str, object] = {}
            if diag_path.exists():
                try:
                    loaded = json.loads(diag_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except Exception:
                    existing = {}
            existing[phase] = self.bar.get_bar_diagnostics()
            diag_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _dispatch(self, fn) -> None:
        if not self._closing:
            try:
                self.root.after(0, fn)
            except Exception:
                pass

    def _apply_report(self, report: AggregatedReport) -> None:
        if self._closing:
            return
        self.bar.update_report(report)
        self.flyout.update_report(report)
        self.tray.update_report(report)
        self.notifier.evaluate(report, self.config, report.generated_at, self.tray.show_toast)

    def _schedule_next_refresh(self) -> None:
        if self._closing:
            return
        if self._refresh_job is not None:
            try:
                self.root.after_cancel(self._refresh_job)
            except Exception:
                pass
        delay_ms = max(5, self.config.refresh_interval_sec) * 1000
        self._refresh_job = self.root.after(delay_ms, self._periodic_refresh)

    def _periodic_refresh(self) -> None:
        self._refresh_job = None
        self.trigger_refresh(rescan=True)
        self._schedule_next_refresh()

    def trigger_refresh(self, rescan: bool = True) -> None:
        if self._closing:
            return
        with self._scan_lock:
            if self._scan_in_flight:
                return
            self._scan_in_flight = True

        self.flyout.set_loading(True)

        def _worker() -> None:
            try:
                report = self.aggregator.build_report(self.config, rescan=rescan)
                self._dispatch(lambda r=report: self._apply_report(r))
            finally:
                with self._scan_lock:
                    self._scan_in_flight = False
                self._dispatch(lambda: self.flyout.set_loading(False))

        threading.Thread(target=_worker, name="UsageScanThread", daemon=True).start()

    def on_range_change(self, new_range: str) -> None:
        self.config.time_range = new_range
        self.config.save()
        report = self.aggregator.build_report(self.config, time_range=new_range, rescan=False)
        self._apply_report(report)

    def on_display_mode_change(self, new_mode: str) -> None:
        norm = "limit" if new_mode in ("limit", "5h_limit", "weekly_limit") else "usage"
        self.config.display_mode = norm
        if norm == "limit":
            self.config.active_tab = "priority"
        else:
            self.config.active_tab = "usage"
        self.config.save()
        self.bar._apply_geometry()
        self.bar._render_image()
        self.flyout._render_segmented_header()
        self.flyout._render_control_bars()
        if not self.flyout._settings_open:
            self.flyout._render_body()

    def _get_antigravity_events(self) -> list:
        for res in getattr(self.aggregator, "_last_results", None) or []:
            if getattr(res, "agent_id", "") == "antigravity":
                return list(getattr(res, "events", None) or [])
        return []

    def on_opacity_preview(self, opacity: float, commit: bool = False) -> None:
        """Update glass and widget opacity live at 60fps without rebuilding widgets or flashing."""
        op = max(0.20, min(1.0, float(opacity)))
        self.config.bar_opacity = op
        if commit:
            self.config.save()
        if hasattr(self.bar, "update_opacity_live"):
            self.bar.update_opacity_live(op)
        else:
            self.bar.apply_theme()
        if hasattr(self.flyout, "update_opacity_live"):
            self.flyout.update_opacity_live(op)
        if self.settings_win.is_open() and hasattr(self.settings_win, "update_opacity_live"):
            self.settings_win.update_opacity_live(op)

    def on_theme_preview(self, theme: str, color: str, opacity: float) -> None:
        self.config.bar_theme = theme
        self.config.bar_color = color
        self.config.bar_opacity = opacity
        self.config.save()
        self.bar.apply_theme()
        if self.settings_win.is_open():
            self.settings_win.schedule_render()

    def on_select_backdrop(self, backdrop: str) -> None:
        gb = str(backdrop or "mica").strip().lower()
        if gb not in {"mica", "mica_alt", "acrylic", "solid"}:
            gb = "mica"
        self.config.glass_backdrop = gb
        self.config.bar_theme = "color" if gb == "solid" else "glass"
        self.config.save()
        self.bar.apply_theme()
        self.flyout.apply_theme(render_body=True)
        if self.settings_win.is_open():
            self.settings_win.schedule_render()

    def on_select_theme(self, theme: str, color: str | None) -> None:
        self.config.bar_theme = theme
        if color is not None:
            self.config.bar_color = color
        self.config.save()
        self.bar.apply_theme()
        self.flyout.apply_theme(render_body=True)
        if self.flyout.is_visible() and self.flyout._settings_open:
            self.flyout._init_settings_vars()
            self.flyout._render_body()
        if self.settings_win.is_open():
            self.settings_win.schedule_render()

    def on_bar_theme_changed(self) -> None:
        self.bar.apply_theme()
        self.flyout.apply_theme(render_body=True)
        if self.flyout.is_visible() and self.flyout._settings_open:
            self.flyout._init_settings_vars()
            self.flyout._render_body()
        if self.settings_win.is_open():
            self.settings_win.schedule_render()

    def _get_active_anchor_rect(self) -> tuple[int, int, int, int]:
        return self.bar.get_anchor_rect()

    def _get_active_anchor_mode(self) -> str:
        return self.bar._effective_dock_mode()

    def _toggle_popover_from_bar(self) -> None:
        self._last_anchor_source = "bar"
        self.flyout.toggle()

    def switch_widget_display_mode(self, mode: str | None = None) -> None:
        cur = str(getattr(self.config, "pill_dock_mode", "taskbar") or "taskbar").strip().lower()
        if mode is None:
            target = "taskbar" if cur == "bubble" else "bubble"
        else:
            target = "bubble" if str(mode).strip().lower() == "bubble" else "taskbar"
        self.config.pill_dock_mode = target
        self.config.show_floating_bubble = (target == "bubble")
        self.config.show_taskbar_bar = True
        self.config.save()
        self.bar.apply_theme()
        self.bar.set_visible(True)
        if self.flyout.is_visible():
            self.flyout._reposition()
        if self.settings_win.is_open():
            self.settings_win.schedule_render()

    def toggle_popover(self) -> None:
        self.flyout.toggle()

    def on_click_pill_slot(self, row_key: str) -> None:
        self._last_anchor_source = "bar"
        self.flyout.toggle_for_slot(row_key)

    def show_popover(self) -> None:
        self.flyout.show()

    def open_claude_pro_sync(self) -> None:
        if self._closing:
            return
        self.flyout.show()
        self.flyout._open_connect_hub(focus_provider="claude_pro")

    # Settings window
    def open_settings(self, page: str = "") -> None:
        if self._closing:
            return
        if self.flyout.is_visible() and not self.config.pinned:
            self.flyout.hide(immediate=True)
        self.settings_win.open(page or None)

    # Live Claude Pro (multi-account OAuth pool)
    def manual_refresh(self) -> None:
        """Refresh requested by you (menu / popover): re-read Claude Pro pool off-thread."""
        def _poll_bg() -> None:
            try:
                self.claude_pool.poll_all()
            except Exception:
                pass
            self._dispatch(lambda: (self.flyout.notify_connect_changed(), self.settings_win.notify_data_changed()))

        threading.Thread(target=_poll_bg, name="ClaudePollThread", daemon=True).start()
        self.trigger_refresh(rescan=True)

    def _on_claude_usage(self, usage: dict, ts: float, account_id: str = PRIMARY_ACCOUNT_ID) -> None:
        if self._closing:
            return
        nid = normalize_account_id(account_id)
        skey = sync_key_for_account(nid)
        existing = self.config.quota_sync.get(skey)
        st = self.claude_pool.get_all_statuses().get(nid)
        plan = st.plan if st is not None else ""
        entry = usage_to_quota_sync(usage, ts, existing=existing if isinstance(existing, dict) else None, plan=plan)
        try:
            self.config.save_quota_sync(skey, entry)
        except Exception:
            return
        report = self.aggregator.build_report(self.config, rescan=False)
        self._apply_report(report)
        self.flyout.notify_connect_changed()
        self.settings_win.notify_data_changed()

    def _on_claude_status(self, _account_id: str = PRIMARY_ACCOUNT_ID) -> None:
        if not self._closing:
            self.flyout.notify_connect_changed()
            self.settings_win.notify_data_changed()

    def claude_sign_in(
        self,
        account_id: str | None = None,
        display_name: str = "",
        browser_exe: str | None = None,
    ) -> str:
        clean_name = str(display_name or "").strip()
        if account_id is None:
            nid = self.claude_pool.sign_in_account(account_id=None, display_name=clean_name, browser_exe=browser_exe)
        else:
            nid = normalize_account_id(account_id)
            if nid not in (self.config.claude_pro_accounts or {}):
                self._register_claude_account_in_config(nid, clean_name or ("Claude Pro" if nid == PRIMARY_ACCOUNT_ID else f"Claude {nid}"))
            elif clean_name:
                existing_meta = self.config.claude_pro_accounts.get(nid)
                st_existing = self.claude_pool.get_all_statuses().get(nid)
                if isinstance(existing_meta, dict) and not (st_existing and st_existing.signed_in):
                    cp_copy = dict(self.config.claude_pro_accounts)
                    updated_meta = dict(existing_meta)
                    updated_meta["display_name"] = clean_name
                    cp_copy[nid] = updated_meta
                    try:
                        self.config.save_config_section("claude_pro_accounts", cp_copy)
                    except Exception:
                        pass
            nid = self.claude_pool.sign_in_account(account_id=nid, display_name=clean_name, browser_exe=browser_exe)
        if nid not in (self.config.claude_pro_accounts or {}):
            self._register_claude_account_in_config(nid, clean_name or ("Claude Pro" if nid == PRIMARY_ACCOUNT_ID else f"Claude {nid}"))
        dismiss_key = f"claude_pro::{nid}".lower()
        if dismiss_key in (self.config.dismissed_accounts or []):
            self.config.dismissed_accounts = [x for x in self.config.dismissed_accounts if x != dismiss_key]
            try:
                self.config.save_config_section("dismissed_accounts", list(self.config.dismissed_accounts))
            except Exception:
                pass
        self.flyout.notify_connect_changed()
        self.settings_win.notify_data_changed()
        return nid

    def claude_cancel_sign_in(self, account_id: str = PRIMARY_ACCOUNT_ID) -> None:
        self.claude_pool.cancel_sign_in_account(normalize_account_id(account_id))
        self.flyout.notify_connect_changed()
        self.settings_win.notify_data_changed()

    def claude_reopen_browser(self, account_id: str = PRIMARY_ACCOUNT_ID, browser_exe: str | None = None) -> None:
        self.claude_pool.reopen_sign_in_account(normalize_account_id(account_id), browser_exe=browser_exe)
        self.flyout.notify_connect_changed()
        self.settings_win.notify_data_changed()

    def remove_quota_account_with_undo(self, provider: str, account_id: str) -> dict | None:
        prov = str(provider or "").strip().lower()
        if prov == "claude_pro":
            nid = normalize_account_id(account_id)
            row_key = f"claude_pro::{nid}"
            pool_snap = self.claude_pool.remove_account(nid)
            acct_snap = remove_account_with_undo(self.config.claude_pro_accounts, nid)
            if pool_snap is None and acct_snap is None:
                return None
            pref_snap = deepcopy(self.config.provider_prefs.pop(row_key, None))
            order_snap = list(self.config.provider_order)
            sync_snap = deepcopy(self.config.quota_sync.pop(row_key, None))
            legacy_sync_snap = deepcopy(self.config.quota_sync.pop("claude_pro", None)) if nid == PRIMARY_ACCOUNT_ID else None
            self.config.provider_order = [k for k in self.config.provider_order if k != row_key]
            try:
                self.config.save()
            except Exception:
                pass
            self.trigger_refresh(rescan=False)
            self.flyout.notify_connect_changed()
            self.settings_win.notify_data_changed()
            return {
                "provider": "claude_pro",
                "account_id": nid,
                "row_key": row_key,
                "pool_snapshot": pool_snap,
                "acct_snapshot": acct_snap,
                "pref_snapshot": pref_snap,
                "order_snapshot": order_snap,
                "sync_snapshot": sync_snap,
                "legacy_sync_snapshot": legacy_sync_snap,
            }

        if prov == "antigravity":
            key = str(account_id or "").strip().lower()
            row_key = f"antigravity::{key}"
            acct_snap = remove_account_with_undo(self.config.antigravity_accounts, key)
            if acct_snap is None:
                return None
            pref_snap = deepcopy(self.config.provider_prefs.pop(row_key, None))
            order_snap = list(self.config.provider_order)
            sync_snap = deepcopy(self.config.quota_sync.pop(row_key, None))
            pool_accts_snap = list(self.config.ag_usage_pool.get("accounts") or [])
            self.config.provider_order = [k for k in self.config.provider_order if k != row_key]
            self.config.ag_usage_pool["accounts"] = [a for a in pool_accts_snap if str(a).strip().lower() != key]
            if row_key not in self.config.dismissed_accounts:
                self.config.dismissed_accounts = sorted({*self.config.dismissed_accounts, row_key})
            try:
                self.config.save()
            except Exception:
                pass
            self.trigger_refresh(rescan=False)
            self.flyout.notify_connect_changed()
            self.settings_win.notify_data_changed()
            return {
                "provider": "antigravity",
                "account_id": key,
                "row_key": row_key,
                "acct_snapshot": acct_snap,
                "pref_snapshot": pref_snap,
                "order_snapshot": order_snap,
                "sync_snapshot": sync_snap,
                "pool_accts_snapshot": pool_accts_snap,
            }
        return None

    def restore_quota_account(self, snapshot: dict | None) -> bool:
        if not isinstance(snapshot, dict):
            return False
        prov = str(snapshot.get("provider") or "").strip().lower()
        row_key = str(snapshot.get("row_key") or "").strip()
        if prov == "claude_pro":
            nid = normalize_account_id(snapshot.get("account_id"))
            acct_snap = snapshot.get("acct_snapshot")
            if acct_snap is not None:
                restore_account_snapshot(self.config.claude_pro_accounts, acct_snap)
            if snapshot.get("pref_snapshot") is not None:
                self.config.provider_prefs[row_key] = deepcopy(snapshot["pref_snapshot"])
            if isinstance(snapshot.get("order_snapshot"), list):
                self.config.provider_order = list(snapshot["order_snapshot"])
            if snapshot.get("sync_snapshot") is not None:
                self.config.quota_sync[row_key] = deepcopy(snapshot["sync_snapshot"])
            if nid == PRIMARY_ACCOUNT_ID and snapshot.get("legacy_sync_snapshot") is not None:
                self.config.quota_sync["claude_pro"] = deepcopy(snapshot["legacy_sync_snapshot"])
            pool_snap = snapshot.get("pool_snapshot")
            if pool_snap is not None:
                self.claude_pool.restore_removed_account(nid, pool_snap)
            try:
                self.config.save()
            except Exception:
                pass
            self.trigger_refresh(rescan=False)
            self.flyout.notify_connect_changed()
            self.settings_win.notify_data_changed()
            return True

        if prov == "antigravity":
            acct_snap = snapshot.get("acct_snapshot")
            if acct_snap is not None:
                restore_account_snapshot(self.config.antigravity_accounts, acct_snap)
            if snapshot.get("pref_snapshot") is not None:
                self.config.provider_prefs[row_key] = deepcopy(snapshot["pref_snapshot"])
            if isinstance(snapshot.get("order_snapshot"), list):
                self.config.provider_order = list(snapshot["order_snapshot"])
            if snapshot.get("sync_snapshot") is not None:
                self.config.quota_sync[row_key] = deepcopy(snapshot["sync_snapshot"])
            if isinstance(snapshot.get("pool_accts_snapshot"), list):
                self.config.ag_usage_pool["accounts"] = list(snapshot["pool_accts_snapshot"])
            self.config.dismissed_accounts = [k for k in self.config.dismissed_accounts if k != row_key.lower()]
            try:
                self.config.save()
            except Exception:
                pass
            self.trigger_refresh(rescan=False)
            self.flyout.notify_connect_changed()
            self.settings_win.notify_data_changed()
            return True
        return False

    def _register_claude_account_in_config(self, account_id: str, display_name: str) -> None:
        cp_copy = dict(self.config.claude_pro_accounts or {})
        used_labels = {
            str(v.get("short_label") or "").upper()
            for v in cp_copy.values()
            if isinstance(v, dict)
        }
        cl_idx = 1
        while f"CL{cl_idx}" in used_labels:
            cl_idx += 1
        cp_copy[account_id] = {
            "display_name": display_name,
            "short_label": f"CL{cl_idx}",
            "color": "#D97757",
            "is_primary": (account_id == PRIMARY_ACCOUNT_ID),
            "show_in_popup": True,
            "show_in_pill": True,
            "notifications": True,
            "decimals": False,
            "pill_mode": "global",
        }
        try:
            self.config.save_config_section("claude_pro_accounts", cp_copy)
        except Exception:
            pass

    def claude_refresh_account(self, account_id: str | None = None) -> None:
        if account_id:
            self.claude_pool.refresh_account(normalize_account_id(account_id), force=True)
        else:
            self.claude_pool.poll_all()
        self.flyout.notify_connect_changed()
        self.settings_win.notify_data_changed()

    def claude_sign_out_with_undo(self, account_id: str = PRIMARY_ACCOUNT_ID) -> dict | None:
        nid = normalize_account_id(account_id)
        pool_snap = self.claude_pool.sign_out_account(nid)
        skey = sync_key_for_account(nid)
        prior_sync = self.config.quota_sync.get(skey)
        prior_sync_copy = json.loads(json.dumps(prior_sync)) if isinstance(prior_sync, dict) else None
        if isinstance(prior_sync, dict):
            cleaned = {
                k: ({kk: vv for kk, vv in v.items() if kk != "source"} if isinstance(v, dict) else v)
                for k, v in prior_sync.items()
            }
            try:
                self.config.save_quota_sync(skey, cleaned)
                if nid == PRIMARY_ACCOUNT_ID:
                    self.config.save_quota_sync("claude_pro::primary", cleaned)
            except Exception:
                pass
        self.trigger_refresh(rescan=False)
        self.flyout.notify_connect_changed()
        self.settings_win.notify_data_changed()
        return {"account_id": nid, "pool_snapshot": pool_snap, "quota_sync": prior_sync_copy}

    def claude_sign_out(self) -> None:
        self.claude_sign_out_with_undo(PRIMARY_ACCOUNT_ID)

    def claude_restore_account(self, account_id: str, undo_snapshot: dict | None) -> bool:
        if not isinstance(undo_snapshot, dict):
            return False
        nid = normalize_account_id(account_id)
        ok = self.claude_pool.restore_signed_out_account(nid, undo_snapshot.get("pool_snapshot"))
        prior_sync = undo_snapshot.get("quota_sync")
        if isinstance(prior_sync, dict):
            skey = sync_key_for_account(nid)
            try:
                self.config.save_quota_sync(skey, prior_sync)
                if nid == PRIMARY_ACCOUNT_ID:
                    self.config.save_quota_sync("claude_pro::primary", prior_sync)
            except Exception:
                pass
        self.trigger_refresh(rescan=False)
        self.flyout.notify_connect_changed()
        self.settings_win.notify_data_changed()
        return ok

    def _claude_menu_state(self) -> tuple[str, bool]:
        statuses = self.claude_pool.get_all_statuses()
        st = statuses.get(PRIMARY_ACCOUNT_ID) or (self.claude.status if self.claude else None)
        if st is None:
            return ("Sign in with Claude...", False)
        return st.short_line(), bool(st.signed_in)

    def _on_claude_menu_click(self) -> None:
        statuses = self.claude_pool.get_all_statuses()
        st = statuses.get(PRIMARY_ACCOUNT_ID)
        if st is not None and not st.signed_in and not st.signing_in and PRIMARY_ACCOUNT_ID in (self.config.claude_pro_accounts or {}):
            self.claude_sign_in(PRIMARY_ACCOUNT_ID)
        self.open_settings("providers")

    def toggle_pin(self) -> None:
        self.config.pinned = not self.config.pinned
        self.config.save()
        self.flyout._sync_pin_button()

    def toggle_startup(self) -> None:
        set_startup_enabled(not is_startup_enabled())

    def toggle_bar_visibility(self) -> None:
        self.bar.set_visible(not self.bar.is_visible())
        if self.settings_win.is_open():
            self.settings_win.schedule_render()

    def toggle_bubble_visibility(self) -> None:
        self.switch_widget_display_mode()

    def toggle_bar_only_used(self) -> None:
        self.config.bar_only_used = not self.config.bar_only_used
        self.config.save()
        self.bar._apply_geometry()
        self.bar._render_image()
        if self.flyout.is_visible() and self.flyout._settings_open:
            self.flyout._init_settings_vars()
            self.flyout._render_body()

    def bar_pos_snapshot(self) -> dict[str, object]:
        return {
            "show_taskbar_bar": bool(getattr(self.config, "show_taskbar_bar", True)),
            "show_floating_bubble": bool(getattr(self.config, "show_floating_bubble", False)),
            "pill_dock_mode": str(getattr(self.config, "pill_dock_mode", "taskbar") or "taskbar"),
            "bubble_dock_edge": str(getattr(self.config, "bubble_dock_edge", "right") or "right"),
            "pill_bubble_pos": list(self.config.pill_bubble_pos) if isinstance(getattr(self.config, "pill_bubble_pos", None), (list, tuple)) else None,
            "pill_edge_offset": int(getattr(self.config, "pill_edge_offset", 0) or 0),
            "taskbar_x_offset": int(getattr(self.config, "taskbar_x_offset", 0) or 0),
            "popup_drag_pos": list(self.config.popup_drag_pos) if isinstance(self.config.popup_drag_pos, (list, tuple)) else None,
        }

    def restore_bar_position(self, snapshot: dict[str, object]) -> None:
        if not isinstance(snapshot, dict):
            return
        if "show_taskbar_bar" in snapshot:
            self.config.show_taskbar_bar = bool(snapshot["show_taskbar_bar"])
        if "show_floating_bubble" in snapshot:
            self.config.show_floating_bubble = bool(snapshot["show_floating_bubble"])
        if "pill_dock_mode" in snapshot and hasattr(self.config, "pill_dock_mode"):
            dm = str(snapshot["pill_dock_mode"] or "taskbar").strip().lower()
            if dm in {"taskbar", "top", "left", "right", "bubble"}:
                self.config.pill_dock_mode = dm
        if "bubble_dock_edge" in snapshot and hasattr(self.config, "bubble_dock_edge"):
            be = str(snapshot["bubble_dock_edge"] or "right").strip().lower()
            if be in {"right", "left", "top", "free"}:
                self.config.bubble_dock_edge = be
        if "pill_bubble_pos" in snapshot and hasattr(self.config, "pill_bubble_pos"):
            bp = snapshot["pill_bubble_pos"]
            self.config.pill_bubble_pos = list(bp) if isinstance(bp, (list, tuple)) and len(bp) == 2 else None
        if "pill_edge_offset" in snapshot and hasattr(self.config, "pill_edge_offset"):
            try:
                self.config.pill_edge_offset = int(snapshot["pill_edge_offset"])  # type: ignore[arg-type]
            except (TypeError, ValueError):
                pass
        if "taskbar_x_offset" in snapshot and hasattr(self.config, "taskbar_x_offset"):
            try:
                self.config.taskbar_x_offset = int(snapshot["taskbar_x_offset"])  # type: ignore[arg-type]
            except (TypeError, ValueError):
                pass
        if "popup_drag_pos" in snapshot and hasattr(self.config, "popup_drag_pos"):
            val = snapshot["popup_drag_pos"]
            self.config.popup_drag_pos = list(val) if isinstance(val, (list, tuple)) else None
        try:
            self.config.save()
        except Exception:
            pass
        self.bar._apply_geometry()
        if hasattr(self.bar, "_render_image"):
            self.bar._render_image()
        if hasattr(self.bar, "set_visible"):
            self.bar.set_visible(bool(self.config.show_taskbar_bar))
        if self.flyout.is_visible():
            self.flyout._reposition()

    def reset_bar_position(self) -> None:
        self.config.bubble_dock_edge = "right"
        self.bar.reset_position()
        if self.flyout.is_visible():
            self.flyout._reposition()

    def on_save_settings(self, updated_cfg: AppConfig, startup_wanted: bool) -> None:
        self.config = updated_cfg
        set_startup_enabled(startup_wanted)
        self.bar.apply_theme()
        self.bar.set_visible(self.config.show_taskbar_bar)
        self._schedule_next_refresh()
        self.trigger_refresh(rescan=True)

    def open_data_dir(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(DATA_DIR))
        except Exception:
            pass

    def quit(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            self.claude_pool.stop()
        except Exception:
            pass
        try:
            if self.settings_win.is_open() and self.settings_win.win is not None:
                self.settings_win.win.destroy()
        except Exception:
            pass
        if self._refresh_job is not None:
            try:
                self.root.after_cancel(self._refresh_job)
            except Exception:
                pass
        try:
            self.tray.stop()
        except Exception:
            pass
        try:
            self.flyout.destroy()
        except Exception:
            pass
        try:
            self.bar.destroy()
        except Exception:
            pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()


def run_once_json(time_range: str | None = None, output_json: str | None = None) -> int:
    cfg = AppConfig.load()
    if time_range:
        cfg.time_range = time_range
    agg = UsageAggregator()
    report = agg.build_report(cfg, time_range=cfg.time_range, rescan=True)
    text = json.dumps(report.to_dict(), indent=2)
    if output_json:
        out_p = Path(output_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI quota monitor for Windows Taskbar")
    parser.add_argument("--show", action="store_true", help="Open popover window immediately")
    parser.add_argument(
        "--once-json",
        action="store_true",
        help="Scan all agent logs once, output JSON report, and exit",
    )
    parser.add_argument(
        "--output-json",
        default=None,
        help="Write JSON output to file instead of stdout (useful for windowed .exe verification)",
    )
    parser.add_argument(
        "--range",
        choices=["5h", "today", "7d", "30d", "all"],
        default=None,
        help="Time range used with --once-json",
    )
    parser.add_argument(
        "--diag-bar",
        action="store_true",
        help="Write taskbar z-order diagnostics to data/bar_diag.json",
    )
    args = parser.parse_args(argv)

    if args.once_json:
        return run_once_json(args.range, args.output_json)

    _enable_dpi_awareness()

    mutex = win32event.CreateMutex(None, False, MUTEX_NAME)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        signal_existing_instance()
        try:
            win32api.CloseHandle(mutex)
        except Exception:
            pass
        return 0

    try:
        app = UsageMonitorApp(show_on_start=args.show, diag_bar=args.diag_bar)
        app.run()
    finally:
        try:
            win32api.CloseHandle(mutex)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
