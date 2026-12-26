# Changelog

## v2.4.0 (2026-12-26)

Initial public release of **AI Agent Usage Monitor** for Windows 11.

### Highlights
- **Windows 11 Sheer Glass Surfaces**: Single surface switcher (`Acrylic`, `Mica`, `Mica Alt`, `Solid`) with curated color tints (`Obsidian`, `Warm Sand`, `Midnight`, `Frost`, `Emerald`, plus custom picker), theme-derived accent tokens, and a live `20%-100%` glass transparency slider.
- **Zero-Flash Page & Polarity Rendering**: Eliminated `WM_SETREDRAW(0)` blank-glass flashes on layered Windows 11 windows, added cached UI fonts/panel gradients/sidebar items, guarded background `Providers` refreshes when data is unchanged, and dipped foreground alpha strictly during colorkey polarity flips.
- **Dual Dockable Widgets**: Dock on the Windows 11 taskbar bar, or switch to the edge-docked side notch / draggable floating ring bubble with live `5h`/`W` ring gauges and `120Hz` coalesced dragging.
- **Live Claude Pro/Max Sync**: Browser PKCE OAuth (`claude.ai`) with multi-account support and token storage strictly inside Windows Credential Manager (`AIAgentUsageMonitor:ClaudePro*`), never written to `config.json`.
- **Antigravity Multi-Account & Tier Calibration**: Per-account usage windows and reset anchors, automatic discovery of signed-in local accounts, `Free` / `Pro` / `Ultra` plan-tier presets, and manual `Sync & calibrate...` dialog.
- **1-Click Connect Hub & Settings Search**: Dedicated Settings window (`General`, `Widgets`, `Providers`, `Order`, `Alerts`, `About`) with instant search, keyboard navigation, Undo toasts, and redacted diagnostic export.
- **Privacy-First Defaults**: Zero hardcoded personal accounts, emails, or anchors; read-only local log scanning; `~/.claude/settings.json` is never modified.
