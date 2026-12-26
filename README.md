<div align="center">
  <img src="docs/icon.svg" alt="AI Agent Usage Monitor" width="96" height="96" />
  <h1>AI Agent Usage Monitor</h1>
  <p>Windows 11 sheer-glass taskbar bar, side-edge notch, floating capsule, and tray monitor for AI coding agent usage and quota limits.</p>
  <p>
    <a href="https://github.com/eugmars825/agent-usage-monitor/releases/tag/v2.4.0"><img src="https://img.shields.io/badge/Release-v2.4.0-5AA6E8.svg" alt="Release v2.4.0" /></a>
    <a href="https://eugmars825.github.io/agent-usage-monitor/"><img src="https://img.shields.io/badge/Website-Live_Showcase-11141a.svg" alt="Website" /></a>
    <img src="https://img.shields.io/badge/Tests-90%2F90_passing-22C55E.svg" alt="Tests 90/90 passing" />
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-4b5563.svg" alt="License: MIT" /></a>
  </p>
</div>

## Screenshots

<p align="center">
  <img src="docs/screenshots/01-popover-limits-dark.png" alt="Limits Popover in Obsidian Dark Acrylic" width="420" />
  <br />
  <sub><strong>01 · Limits Popover (Obsidian Dark Acrylic)</strong>: Real-time 5h and 7d quota bars per account with elapsed-time pace ticks, Gemini model shares, and a separate Claude Code local proxy row.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/02-popover-usage-light.png" alt="Usage Popover in Warm Sand Light Acrylic" width="420" />
  <br />
  <sub><strong>02 · Usage Popover (Warm Sand Light Acrylic)</strong>: 7-day token spend, smooth trend chart, provider share dots, and top project breakdown with high-contrast dark ink.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/05-widgets-showcase.png" alt="Dockable Widget Modes" width="920" />
  <br />
  <sub><strong>03 · Dockable Widget Modes</strong>: One live widget engine across the Windows 11 taskbar bar (Obsidian Acrylic), curved right-edge notch (Warm Sand Acrylic), and draggable floating capsule.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/03-settings-general-light.png" alt="Settings General in Warm Sand Light Acrylic" width="720" />
  <br />
  <sub><strong>04 · Settings General (Warm Sand Light Acrylic)</strong>: Unified Window Surface switcher (<code>Acrylic</code> / <code>Mica</code> / <code>Mica Alt</code> / <code>Solid</code>), 5 tint swatches, live 42% transparency slider, and instant search.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/04-settings-providers-dark.png" alt="Settings Providers in Obsidian Dark Acrylic" width="720" />
  <br />
  <sub><strong>05 · Settings Providers (Obsidian Dark Acrylic)</strong>: Per-account tabs (<code>AG1</code>, <code>CL1</code>, <code>CX1</code>) with live widget preview, readout mode overrides, and <code>Free</code> / <code>Pro</code> / <code>Ultra</code> tier calibration.</sub>
</p>

<details>
<summary><strong>More views (06-10): Glass tints, Widgets, Alerts, Order &amp; Connect Hub</strong></summary>

<p align="center">
  <img src="docs/screenshots/06-glass-tints-showcase.png" alt="Midnight Acrylic, Frost Mica 30d Usage, and Emerald Acrylic popovers" width="920" />
  <br />
  <sub><strong>06 · Glass Tints &amp; Surfaces (Midnight · Frost · Emerald)</strong>: Live Windows 11 Acrylic and Mica popovers showing automatic contrast adaptation across dark and light tints, including the 30-day usage chart.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/07-settings-widgets-frost.png" alt="Settings Widgets in Frost Light Acrylic" width="720" />
  <br />
  <sub><strong>07 · Settings Widgets (Frost Light Acrylic)</strong>: One-click switch between Taskbar Bar and Side / Bubble, edge dock selector (<code>Right</code>, <code>Left</code>, <code>Top</code>, <code>Floating</code>), style toggle, and widget opacity slider.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/08-settings-alerts-emerald.png" alt="Settings Alerts in Emerald Dark Acrylic" width="720" />
  <br />
  <sub><strong>08 · Settings Alerts (Emerald Dark Acrylic)</strong>: Selectable quota thresholds (<code>50%</code>, <code>70%</code>, <code>80%</code>, <code>90%</code>, <code>95%</code>), reset and weekly pacing notifications, and an instant <code>Send test</code> toast button.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/09-settings-order-midnight.png" alt="Settings Order and Visibility in Midnight Dark Acrylic" width="720" />
  <br />
  <sub><strong>09 · Settings Order &amp; Visibility (Midnight Dark Acrylic)</strong>: Reorder provider rows, pick per-account colors, toggle popup and widget visibility, and hide unconfigured tools.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/10-connect-hub-obsidian.png" alt="1-Click Connect Hub in Obsidian Dark Acrylic" width="446" />
  <br />
  <sub><strong>10 · 1-Click Connect Hub (Obsidian Dark Acrylic)</strong>: Browser PKCE OAuth for Claude Pro/Max, auto-detected Antigravity accounts, local CLI discovery, and collapsible manual calibration.</sub>
</p>

</details>

## Highlights

| # | Capability | Details |
| :--- | :--- | :--- |
| `01` | **Windows 11 Sheer Glass** | Single surface switcher (`Acrylic`, `Mica`, `Mica Alt`, `Solid`), 5 curated tints + custom color picker, and a live `20%-100%` transparency slider. |
| `02` | **Zero-Flash Architecture** | Skips `WM_SETREDRAW(0)` on layered colorkey windows, caches fonts/panels/sidebar items, keeps Acrylic blur active during `120Hz` drags, and dips alpha strictly on polarity flips. |
| `03` | **Supported Providers** | Antigravity, Claude Pro / Max (live browser PKCE OAuth), Claude Code (local proxy token tracking), Gemini CLI, Codex, Ollama, OpenWebUI, OpenCode, and 30+ CodexBar catalog tools. |

## Quick Start

### Option 1: Standalone Executable (Windows 11)
1. Download `AIAgentUsageMonitor.exe` and `SHA256SUMS.txt` from the [v2.4.0 Release](https://github.com/eugmars825/agent-usage-monitor/releases/tag/v2.4.0).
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

## Build & Test

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
python -B -X utf8 build_exe.py
```

`build_exe.py` regenerates the 4x-supersampled rounded-corner icon (`assets/app_icon.ico` and `docs/icon.png`) and writes `AIAgentUsageMonitor.exe` (`%TEMP%\AIAgentUsageMonitor_build` holds build scratch files).

## Privacy & Security

- **0 secrets in `config.json`**: `data/config.json` stores UI preferences, budgets, and non-secret sync timestamps only.
- **Windows Credential Manager**: Claude OAuth tokens are stored exclusively under `AIAgentUsageMonitor:ClaudePro*` and renewed automatically; **Sign out** deletes them.
- **Read-only local scanning**: Local agent logs are read strictly read-only. `~/.claude/settings.json` is never modified.
- **Clean open-source defaults**: Zero personal emails, account names, or anchors are shipped in code. Accounts are discovered automatically on first run.
- **Optional Claude Code statusLine helper**: `scripts/claude_statusline_sync.py` is included if you want to opt into writing Claude Code `rate_limits` to `%USERPROFILE%\.claude\usage_monitor_rate_limits.json`.

## FAQ

<details>
<summary><strong>How are Claude Pro limits kept separate from Claude Code proxy usage?</strong></summary>
<p>Local CLI and proxy token counts stay under a dedicated <strong>Proxy &amp; Local</strong> row and never subtract from your Claude Pro or Max percentage. Account quotas come from Claude browser PKCE OAuth or manual entry (<code>Ctrl+Alt+U</code>).</p>
</details>

<details>
<summary><strong>How do I verify the v2.4.0 EXE checksum?</strong></summary>
<p>Run <code>Get-FileHash AIAgentUsageMonitor.exe -Algorithm SHA256</code> in PowerShell and verify it matches <code>87c85f3995947370d72ae84a27d77fc23fe79edba9d06ef759f936f2dfdb24bc</code> in <code>SHA256SUMS.txt</code>.</p>
</details>

<details>
<summary><strong>Does Antigravity tracking probe private endpoints or cookies?</strong></summary>
<p>No. Usage is computed read-only from local transcripts per account with selectable <code>Free</code>, <code>Pro</code>, and <code>Ultra</code> plan-tier budgets and an optional manual <code>Sync &amp; calibrate...</code> dialog.</p>
</details>

## License

MIT License. See [LICENSE](LICENSE).
