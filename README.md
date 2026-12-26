# AI Agent Usage Monitor

A Windows 11 sheer-glass taskbar bar, side-edge notch, floating ring bubble, and system tray monitor for AI coding agent usage and quota limits.

## Supported Providers

- **Antigravity** (per-account local transcript tracking, `Free` / `Pro` / `Ultra` plan-tier calibration, manual sync calibration)
- **Claude Pro / Max** (live 5-hour and weekly quota via browser PKCE OAuth stored in Windows Credential Manager, multi-account)
- **Claude Code** (local CLI / proxy token tracking, kept separate from Claude Pro quota)
- **Gemini CLI**, **Codex**, **Ollama**, **OpenWebUI**, **OpenCode**, and 30+ **CodexBar** catalog tools

## Features

- **Windows 11 Sheer Glass UI**: Switch between `Acrylic`, `Mica`, `Mica Alt`, and `Solid` surfaces with a single dropdown, five tint presets (`Obsidian`, `Warm Sand`, `Midnight`, `Frost`, `Emerald`) plus custom color picking, and a live `20%-100%` glass transparency slider.
- **Flexible Widgets**: Choose between a docked taskbar bar, an edge-docked side notch (`Left` / `Right` / `Top`), or a draggable floating glass ring bubble. Keep real Acrylic blur active during `120Hz` drags with zero blank flashes.
- **Per-Account Quota Pacing**: Track `5h` and `7d` usage windows independently per account with elapsed-time markers, pace badges, reset countdowns, and an optional combined Antigravity pool (`ALL`).
- **1-Click Connect Hub**: Connect Claude Pro/Max accounts via browser OAuth, calibrate Antigravity tiers or sync readings manually (`Ctrl+Alt+U`), and manage accounts with Undo toasts.
- **Settings Window**: Searchable standalone Settings window with `General`, `Widgets`, `Providers`, `Order`, `Alerts`, and `About` pages, plus redacted agent diagnostics export.
- **Zero-Flash Architecture**: Avoids `WM_SETREDRAW(0)` blanking on layered Win11 colorkey windows, caches rendered fonts/panels/sidebar items, and skips redundant background `Providers` rebuilds.

## Quick Start

### Option 1: Standalone Executable (Windows 11)
1. Download `AIAgentUsageMonitor.exe` (and optional `SHA256SUMS.txt`) from the [Releases](../../releases) page.
2. Run `AIAgentUsageMonitor.exe`. The widget appears on the taskbar or screen edge with a system tray icon.

### Option 2: Run from Source (Python 3.12+)
```powershell
pip install -r requirements.txt
python main.py --show
```

For silent startup without a console window, double-click `launch_tray.vbs`.

To emit a one-shot JSON snapshot:
```powershell
python main.py --once-json --range all
```

## Build Standalone EXE

```powershell
pip install -r requirements.txt pyinstaller
python -B -X utf8 build_exe.py
```

The built binary is written to `AIAgentUsageMonitor.exe` (build scratch files go to `%TEMP%\AIAgentUsageMonitor_build`).

## Run Tests

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

## Privacy & Security

- **No secrets in `config.json`**: `data/config.json` stores UI preferences, budgets, and non-secret sync timestamps only.
- **Windows Credential Manager**: Claude OAuth tokens are stored exclusively under `AIAgentUsageMonitor:ClaudePro*` and renewed automatically; **Sign out** deletes them.
- **Read-only local scanning**: Local agent logs are read strictly read-only. `~/.claude/settings.json` is never modified.
- **Clean open-source defaults**: No personal emails, account names, or anchors are shipped in code. Accounts are discovered automatically on first run.
- **Optional Claude Code statusLine helper**: `scripts/claude_statusline_sync.py` is provided if you want to opt into writing Claude Code `rate_limits` to `%USERPROFILE%\.claude\usage_monitor_rate_limits.json` manually.

## License

MIT License. See [LICENSE](LICENSE).
