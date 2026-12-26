from __future__ import annotations

import ctypes
import hashlib
import json
import os
import queue
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from datetime import datetime, timezone
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import cache as cache_mod
import config as config_mod
from accounts import default_antigravity_accounts

_TEST_PRIMARY_EMAIL = "alex@example.com"
_TEST_PRIMARY_5H_ANCHOR_TS = 1796714760.0
_TEST_PRIMARY_7D_ANCHOR_TS = 1797138180.0
_TEST_PRIMARY_5H_BUDGET = 16_400_000
_TEST_PRIMARY_7D_BUDGET = 62_000_000
_TEST_SECONDARY_KEY = "jordan"
_TEST_SECONDARY_5H_ANCHOR_TS = 1796711340.0
_TEST_SECONDARY_7D_ANCHOR_TS = 1796538300.0
_TEST_SECONDARY_5H_BUDGET = 38_000_000


def _sample_antigravity_accounts() -> dict[str, dict[str, object]]:
    return {
        _TEST_PRIMARY_EMAIL: {
            "display_name": "Alex",
            "short_label": "AG1",
            "color": "#5B9CF6",
            "budget_5h": _TEST_PRIMARY_5H_BUDGET,
            "budget_7d": _TEST_PRIMARY_7D_BUDGET,
            "5h_reset_anchor_ts": _TEST_PRIMARY_5H_ANCHOR_TS,
            "7d_reset_anchor_ts": _TEST_PRIMARY_7D_ANCHOR_TS,
            "intervals": [[_TEST_PRIMARY_5H_ANCHOR_TS, None]],
            "last_seen_ts": _TEST_PRIMARY_5H_ANCHOR_TS,
            "is_primary": True,
            "show_in_popup": True,
            "show_in_pill": True,
            "notifications": True,
            "decimals": False,
            "pill_mode": "global",
            "last_snapshot": {},
        },
        _TEST_SECONDARY_KEY: {
            "display_name": "Jordan",
            "short_label": "AG2",
            "color": "#60A5FA",
            "budget_5h": _TEST_SECONDARY_5H_BUDGET,
            "budget_7d": 120_000_000,
            "5h_reset_anchor_ts": _TEST_SECONDARY_5H_ANCHOR_TS,
            "7d_reset_anchor_ts": _TEST_SECONDARY_7D_ANCHOR_TS,
            "intervals": [[0.0, _TEST_PRIMARY_5H_ANCHOR_TS]],
            "last_seen_ts": _TEST_PRIMARY_5H_ANCHOR_TS,
            "is_primary": False,
            "show_in_popup": True,
            "show_in_pill": False,
            "notifications": True,
            "decimals": False,
            "pill_mode": "global",
            "last_snapshot": {},
        },
    }
from aggregator import UsageAggregator
from cache import FileEventCache
from collectors.antigravity import AntigravityCollector, read_antigravity_active_account
from collectors.claude import ClaudeCollector
from collectors.codex import CodexCollector
from collectors.codexbar_catalog import GenericProviderCollector
from collectors.gemini import GeminiCollector
from collectors.ollama import OllamaCollector
from collectors.opencode import OpenCodeCollector
from collectors.openwebui import OpenWebUICollector
from config import AppConfig, parse_claude_pro_sync_inputs
from icons import (
    render_circle_button,
    render_color_swatch,
    render_multi_segmented_control,
    render_opacity_slider,
    render_pill_progress,
    render_provider_icon,
    render_ring_badge,
    render_segmented_control,
    render_toggle_switch,
)
from models import AgentSnapshot, AggregatedReport
from pacing import (
    classify_dot_color,
    compute_pacing,
    compute_week_vs_usual,
    format_pace_badge,
    format_projection_text,
    format_reset_with_clock,
)
from pricing import estimate_cost, format_tokens
from providers import PROVIDER_MAP, is_local_llm
from taskbar_bar import (
    GW_OWNER,
    GWL_EXSTYLE,
    WS_EX_APPWINDOW,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    TaskbarWidgetBar,
    _detach_owner,
    _is_window_above_taskbar,
    compute_bar_width,
    compute_dock_geometry_ex,
    compute_fixed_bar_width,
    format_bar_slot_display,
    format_pill_slot_lines,
    render_taskbar_pill_image,
    render_taskbar_pill_v2,
    select_bar_snapshots,
    select_pill_slots,
)

HWND_BOTTOM = 1
from theme import RADIUS_CONTROL, RADIUS_PANEL, RADIUS_WINDOW, contrast_ratio, resolve_palette
from ui import MonitorFlyout, POPOVER_WIDTH, _TOP_TABS


class CollectorAndAggregatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._orig_data_dir = config_mod.DATA_DIR
        self._orig_config_path = config_mod.CONFIG_PATH
        self._orig_cache_path = cache_mod.CACHE_PATH
        self._real_config_bytes = (
            self._orig_config_path.read_bytes() if self._orig_config_path.exists() else None
        )
        config_mod.DATA_DIR = self.root
        config_mod.CONFIG_PATH = self.root / "test_config.json"
        cache_mod.CACHE_PATH = self.root / "test_cache.json"
        self.cache = FileEventCache(self.root / "file_cache.json")

    def tearDown(self) -> None:
        config_mod.DATA_DIR = self._orig_data_dir
        config_mod.CONFIG_PATH = self._orig_config_path
        cache_mod.CACHE_PATH = self._orig_cache_path
        after_bytes = (
            self._orig_config_path.read_bytes() if self._orig_config_path.exists() else None
        )
        self.assertEqual(
            after_bytes,
            self._real_config_bytes,
            "Unit test mutated real data/config.json",
        )
        self.tmp.cleanup()

    def test_claude_deduplication(self) -> None:
        proj_dir = self.root / ".claude" / "projects" / "C--Users-Test-ACC"
        proj_dir.mkdir(parents=True)
        f = proj_dir / "sess1.jsonl"

        rows = [
            {"type": "user", "message": {"role": "user", "content": "hi" * 200}},
            {
                "type": "assistant",
                "timestamp": "2026-12-06T12:00:00.000Z",
                "requestId": "req_1",
                "sessionId": "s1",
                "cwd": r"C:\Users\Test\ACC",
                "message": {
                    "id": "msg_1",
                    "model": "claude-opus-5-5",
                    "usage": {
                        "input_tokens": 10,
                        "cache_read_input_tokens": 500,
                        "cache_creation_input_tokens": 100,
                        "output_tokens": 20,
                    },
                },
            },
            {
                "type": "assistant",
                "timestamp": "2026-12-06T12:00:01.000Z",
                "requestId": "req_1",
                "sessionId": "s1",
                "cwd": r"C:\Users\Test\ACC",
                "message": {
                    "id": "msg_1",
                    "model": "claude-opus-5-5",
                    "usage": {
                        "input_tokens": 10,
                        "cache_read_input_tokens": 500,
                        "cache_creation_input_tokens": 100,
                        "output_tokens": 45,
                    },
                },
            },
            {
                "type": "assistant",
                "timestamp": "2026-12-06T12:00:02.000Z",
                "requestId": "req_1",
                "sessionId": "s1",
                "cwd": r"C:\Users\Test\ACC",
                "message": {
                    "id": "msg_1",
                    "model": "claude-opus-5-5",
                    "usage": {
                        "input_tokens": 10,
                        "cache_read_input_tokens": 500,
                        "cache_creation_input_tokens": 100,
                        "output_tokens": 45,
                    },
                },
            },
            {
                "type": "assistant",
                "timestamp": "2026-12-06T12:01:00.000Z",
                "requestId": "req_2",
                "sessionId": "s1",
                "cwd": r"C:\Users\Test\ACC",
                "message": {
                    "id": "msg_2",
                    "model": "claude-opus-5-5",
                    "usage": {
                        "input_tokens": 5,
                        "cache_read_input_tokens": 600,
                        "cache_creation_input_tokens": 0,
                        "output_tokens": 50,
                    },
                },
            },
        ]
        f.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

        res = ClaudeCollector(home_dir=self.root).collect(self.cache, set())
        self.assertEqual(len(res.events), 2)
        self.assertEqual(sum(e.input_tokens for e in res.events), 15)
        self.assertEqual(sum(e.cache_read_tokens for e in res.events), 1100)
        self.assertEqual(sum(e.cache_write_tokens for e in res.events), 100)
        self.assertEqual(sum(e.output_tokens for e in res.events), 95)
        self.assertEqual(res.events[0].project, "ACC")

    def test_antigravity_rewound_step_index_and_db(self) -> None:
        ag_base = self.root / ".gemini" / "antigravity"
        t_dir = ag_base / "brain" / "conv-123" / ".system_generated" / "logs"
        t_dir.mkdir(parents=True)
        tf = t_dir / "transcript.jsonl"

        rows = [
            {
                "step_index": 2,
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-06T12:56:51Z",
                "model": "gemini-4-neon-high",
                "input_tokens": 1000,
                "cache_read_tokens": 200,
                "output_tokens": 100,
            },
            {
                "step_index": 2,
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-06T13:02:11Z",
                "model": "gemini-4-neon-high",
                "input_tokens": 1500,
                "cache_read_tokens": 300,
                "output_tokens": 150,
            },
            {
                "step_index": 3,
                "type": "PLANNER_RESPONSE",
                "status": "ERROR",
                "created_at": "2026-12-06T13:03:00Z",
                "model": "gemini-4-neon-high",
                "input_tokens": 9999,
                "cache_read_tokens": 9999,
                "output_tokens": 999,
            },
        ]
        tf.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

        db = ag_base / "conversation_summaries.db"
        con = sqlite3.connect(db)
        con.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT, not_fully_idle INTEGER)"
        )
        con.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
            ("conv-123", "Build Agent Monitor", "file:///c%3A/Users/Test/ACC", 1),
        )
        con.commit()
        con.close()

        res = AntigravityCollector(home_dir=self.root).collect(self.cache, set())
        self.assertEqual(len(res.events), 2)
        self.assertEqual(sum(e.input_tokens for e in res.events), 2500)
        self.assertEqual(sum(e.cache_read_tokens for e in res.events), 500)
        self.assertEqual(sum(e.output_tokens for e in res.events), 250)
        self.assertTrue(res.is_active)
        self.assertEqual(res.session_titles.get("conv-123"), "Build Agent Monitor")
        self.assertEqual(res.events[0].project, "ACC")

    def test_gemini_session_json(self) -> None:
        chats = self.root / ".gemini" / "tmp" / "my-proj" / "chats"
        chats.mkdir(parents=True)
        sf = chats / "session-2026-12-06.json"
        payload = {
            "sessionId": "gem-1",
            "startTime": "2026-12-06T10:00:00Z",
            "messages": [
                {"type": "user", "content": "hello"},
                {
                    "type": "gemini",
                    "timestamp": "2026-12-06T10:00:05Z",
                    "model": "gemini-2.5-pro",
                    "tokens": {
                        "input": 400,
                        "cached": 1200,
                        "output": 150,
                        "thoughts": 50,
                        "total": 1800,
                    },
                },
            ],
        }
        sf.write_text(json.dumps(payload), encoding="utf-8")

        res = GeminiCollector(home_dir=self.root).collect(self.cache, set())
        self.assertEqual(len(res.events), 1)
        ev = res.events[0]
        self.assertEqual(ev.input_tokens, 400)
        self.assertEqual(ev.cache_read_tokens, 1200)
        self.assertEqual(ev.output_tokens, 200)
        self.assertEqual(ev.project, "my-proj")

    def test_codex_cumulative_delta_and_rate_limits(self) -> None:
        sdir = self.root / ".codex" / "sessions" / "2026" / "12" / "06"
        sdir.mkdir(parents=True)
        rf = sdir / "rollout-1.jsonl"

        lines = [
            {
                "timestamp": "2026-12-06T11:00:00Z",
                "type": "session_meta",
                "payload": {"id": "cx-1", "cwd": r"C:\Users\Test\Repo"},
            },
            {
                "timestamp": "2026-12-06T11:00:01Z",
                "type": "turn_context",
                "payload": {"model": "gpt-5-codex", "cwd": r"C:\Users\Test\Repo"},
            },
            {
                "timestamp": "2026-12-06T11:00:10Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 1000,
                            "cached_input_tokens": 400,
                            "output_tokens": 100,
                            "total_tokens": 1100,
                        }
                    },
                    "rate_limits": {
                        "primary": {"used_percent": 22.5, "resets_at": "2026-12-06T16:00:00Z"},
                        "secondary": {"used_percent": 8.0},
                    },
                },
            },
            {
                "timestamp": "2026-12-06T11:00:11Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 1000,
                            "cached_input_tokens": 400,
                            "output_tokens": 100,
                            "total_tokens": 1100,
                        }
                    },
                },
            },
            {
                "timestamp": "2026-12-06T11:01:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 2500,
                            "cached_input_tokens": 1200,
                            "output_tokens": 300,
                            "total_tokens": 2800,
                        }
                    },
                    "rate_limits": {
                        "primary": {"used_percent": 31.0, "resets_at": "2026-12-06T16:00:00Z"},
                        "secondary": {"used_percent": 9.5},
                    },
                },
            },
        ]
        rf.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")

        res = CodexCollector(home_dir=self.root).collect(self.cache, set())
        self.assertEqual(len(res.events), 2)
        self.assertEqual(sum(e.input_tokens for e in res.events), 1300)
        self.assertEqual(sum(e.cache_read_tokens for e in res.events), 1200)
        self.assertEqual(sum(e.output_tokens for e in res.events), 300)
        self.assertIsNotNone(res.rate_limits)
        self.assertAlmostEqual(res.rate_limits.primary_used_percent, 31.0)
        self.assertAlmostEqual(res.rate_limits.secondary_used_percent, 9.5)

    def test_ollama_sqlite_and_zero_cost(self) -> None:
        ol_dir = self.root / "AppData" / "Local" / "Ollama"
        ol_dir.mkdir(parents=True)
        db = ol_dir / "db.sqlite"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE chats (id TEXT PRIMARY KEY, title TEXT, created_at TIMESTAMP)")
        con.execute(
            "CREATE TABLE messages ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, role TEXT, "
            "content TEXT, thinking TEXT, model_name TEXT, created_at TIMESTAMP)"
        )
        con.execute("INSERT INTO chats VALUES ('c1', 'Local Llama Test', '2026-12-06 12:00:00')")
        con.execute(
            "INSERT INTO messages (chat_id, role, content, thinking, model_name, created_at) "
            "VALUES ('c1', 'user', ?, '', 'llama3.2:latest', '2026-12-06 12:00:00')",
            ("A" * 400,),
        )
        con.execute(
            "INSERT INTO messages (chat_id, role, content, thinking, model_name, created_at) "
            "VALUES ('c1', 'assistant', ?, ?, 'llama3.2:latest', '2026-12-06 12:00:05')",
            ("B" * 800, "T" * 200),
        )
        con.commit()
        con.close()

        res = OllamaCollector(home_dir=self.root).collect(self.cache, set())
        self.assertEqual(len(res.events), 1)
        self.assertEqual(res.events[0].input_tokens, 100)
        self.assertEqual(res.events[0].output_tokens, 250)
        self.assertEqual(res.session_titles.get("c1"), "Local Llama Test")
        self.assertEqual(estimate_cost("llama3.2:latest", 1_000_000, 0, 0, 1_000_000, agent_id="ollama"), 0.0)

    def test_openwebui_sqlite(self) -> None:
        ow_dir = self.root / ".open-webui"
        ow_dir.mkdir(parents=True)
        db = ow_dir / "webui.db"
        con = sqlite3.connect(db)
        con.execute(
            "CREATE TABLE chat (id TEXT PRIMARY KEY, title TEXT, chat TEXT, updated_at INTEGER, created_at INTEGER)"
        )
        chat_json = {
            "history": {
                "messages": {
                    "m1": {"id": "m1", "role": "user", "content": "Explain shaders", "timestamp": 1796560000},
                    "m2": {
                        "id": "m2",
                        "role": "assistant",
                        "model": "qwen2.5:14b",
                        "content": "Here is how...",
                        "timestamp": 1796560010,
                        "info": {"prompt_eval_count": 320, "eval_count": 180},
                    },
                    "m3": {
                        "id": "m3",
                        "role": "assistant",
                        "model": "gpt-4o",
                        "content": "Done",
                        "timestamp": 1796560020,
                        "usage": {"prompt_tokens": 500, "completion_tokens": 90, "cached_tokens": 100},
                    },
                }
            }
        }
        con.execute(
            "INSERT INTO chat VALUES ('ow-1', 'Shader Q&A', ?, 1796560020, 1796560000)",
            (json.dumps(chat_json),),
        )
        con.commit()
        con.close()

        res = OpenWebUICollector(home_dir=self.root).collect(self.cache, set())
        self.assertEqual(len(res.events), 2)
        self.assertEqual(sum(e.input_tokens for e in res.events), 820)
        self.assertEqual(sum(e.output_tokens for e in res.events), 270)
        self.assertEqual(sum(e.cache_read_tokens for e in res.events), 100)
        self.assertEqual(res.session_titles.get("ow-1"), "Shader Q&A")

    def test_openwebui_modern_chat_message_and_wal(self) -> None:
        ow_dir = self.root / ".open-webui"
        ow_dir.mkdir(parents=True)
        db = ow_dir / "webui.db"
        con = sqlite3.connect(db)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute(
            "CREATE TABLE chat (id TEXT PRIMARY KEY, title TEXT, chat TEXT, updated_at INTEGER, created_at INTEGER)"
        )
        con.execute(
            "CREATE TABLE chat_message ("
            "id TEXT PRIMARY KEY, chat_id TEXT, user_id TEXT, role TEXT, parent_id TEXT, "
            "content TEXT, output TEXT, model_id TEXT, usage TEXT, created_at INTEGER, updated_at INTEGER)"
        )
        con.execute(
            "INSERT INTO chat VALUES ('ow-mod', 'Modern Chat', ?, 1796650000, 1796640000)",
            (json.dumps({"models": ["qwen4-uncensored"]}),),
        )
        con.execute(
            "INSERT INTO chat_message VALUES ('m1', 'ow-mod', 'u1', 'user', NULL, 'hello', NULL, '', NULL, 1796649900, 1796649900)"
        )
        # Prefer input_tokens/output_tokens over prompt_tokens/completion_tokens
        con.execute(
            "INSERT INTO chat_message VALUES ('m2', 'ow-mod', 'u1', 'assistant', 'm1', 'reply', NULL, 'qwen4-uncensored:latest', ?, 1796650000, 1796650000)",
            (
                json.dumps(
                    {
                        "prompt_tokens": 500,
                        "completion_tokens": 50,
                        "input_tokens": 2000,
                        "output_tokens": 120,
                        "total_tokens": 2120,
                    }
                ),
            ),
        )
        # Empty reply with null usage must be skipped (no bogus event)
        con.execute(
            "INSERT INTO chat_message VALUES ('m3', 'ow-mod', 'u1', 'assistant', 'm1', '\"\"', 'null', 'qwen4-uncensored:latest', NULL, 1796650010, 1796650010)"
        )
        con.commit()

        # First scan reads uncheckpointed WAL cleanly via sqlite_stat_signature
        res1 = OpenWebUICollector(home_dir=self.root).collect(self.cache, set())
        self.assertEqual(len(res1.events), 1)
        self.assertEqual(res1.events[0].input_tokens, 2000)
        self.assertEqual(res1.events[0].output_tokens, 120)
        self.assertEqual(res1.events[0].model, "qwen4-uncensored:latest")
        self.assertEqual(res1.session_titles.get("ow-mod"), "Modern Chat")
        self.assertEqual(estimate_cost("qwen4-uncensored:latest", 2000, 0, 0, 120, agent_id="openwebui"), 0.0)

        # Append another WAL write without checkpointing -> signature must invalidate cache
        con.execute(
            "INSERT INTO chat_message VALUES ('m4', 'ow-mod', 'u1', 'assistant', 'm1', 'more', NULL, 'inkling-2-mini:latest', ?, 1796650100, 1796650100)",
            (json.dumps({"input_tokens": 300, "output_tokens": 40, "total_tokens": 340}),),
        )
        con.commit()
        con.close()

        res2 = OpenWebUICollector(home_dir=self.root).collect(self.cache, set())
        self.assertEqual(len(res2.events), 2)
        self.assertEqual(sum(e.total_tokens for e in res2.events), 2460)
        self.assertEqual(estimate_cost("inkling-2-mini:latest", 300, 0, 0, 40, agent_id="opencode"), 0.0)

    def test_antigravity_active_via_process(self) -> None:
        res_idle = AntigravityCollector(home_dir=self.root).collect(self.cache, set())
        self.assertFalse(res_idle.is_active)
        res_proc = AntigravityCollector(home_dir=self.root).collect(self.cache, {"antigravity"})
        self.assertTrue(res_proc.is_active)
        self.assertEqual(res_proc.status, "Active")
        self.assertTrue(is_local_llm("ollama"))
        self.assertTrue(is_local_llm("openwebui"))
        self.assertFalse(is_local_llm("antigravity"))

    def test_opencode_sqlite(self) -> None:
        oc_dir = self.root / ".local" / "share" / "opencode"
        oc_dir.mkdir(parents=True)
        db = oc_dir / "opencode.db"
        con = sqlite3.connect(db)
        con.execute(
            "CREATE TABLE session_v2 ("
            "id TEXT PRIMARY KEY, slug TEXT, title TEXT, directory TEXT, "
            "tokens_input INTEGER, tokens_output INTEGER, tokens_reasoning INTEGER, "
            "tokens_cache_read INTEGER, tokens_cache_write INTEGER, model TEXT, "
            "time_created INTEGER, time_updated INTEGER, time_busy INTEGER, time_idle INTEGER)"
        )
        con.execute(
            "INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "ses_1",
                "crisp-orchid",
                "",
                r"C:\Users\Test\OpenBot",
                14000,
                200,
                50,
                15000,
                0,
                json.dumps({"id": "deepseek-v4.1-flash-free", "providerID": "opencode"}),
                1795192457222,
                1795192737198,
                None,
                1795192737202,
            ),
        )
        con.commit()
        con.close()

        res = OpenCodeCollector(home_dir=self.root).collect(self.cache, set())
        self.assertEqual(len(res.events), 1)
        ev = res.events[0]
        self.assertEqual(ev.input_tokens, 14000)
        self.assertEqual(ev.output_tokens, 250)
        self.assertEqual(ev.cache_read_tokens, 15000)
        self.assertEqual(ev.model, "deepseek-v4.1-flash-free")
        self.assertEqual(ev.project, "OpenBot")
        self.assertEqual(res.session_titles.get("ses_1"), "crisp-orchid")

    def test_codexbar_cline_and_generic_logs(self) -> None:
        cline_dir = (
            self.root
            / "AppData"
            / "Roaming"
            / "Code"
            / "User"
            / "globalStorage"
            / "saoudrizwan.claude-dev"
            / "tasks"
            / "task_1"
        )
        cline_dir.mkdir(parents=True)
        (cline_dir / "ui_messages.json").write_text(
            json.dumps(
                [
                    {
                        "ts": 1796560000000,
                        "say": "api_req_started",
                        "text": json.dumps({"tokensIn": 600, "tokensOut": 120, "cacheReads": 400, "cacheWrites": 50}),
                    }
                ]
            ),
            encoding="utf-8",
        )
        cline_res = GenericProviderCollector(PROVIDER_MAP["cline"], home_dir=self.root).collect(self.cache, set())
        self.assertEqual(len(cline_res.events), 1)
        self.assertEqual(cline_res.events[0].input_tokens, 600)
        self.assertEqual(cline_res.events[0].cache_read_tokens, 400)

        ds_dir = self.root / "ds_logs"
        ds_dir.mkdir(parents=True)
        (ds_dir / "usage.jsonl").write_text(
            json.dumps(
                {
                    "timestamp": "2026-12-06T12:00:00Z",
                    "model": "deepseek-chat",
                    "usage": {"prompt_tokens": 900, "completion_tokens": 300},
                }
            ),
            encoding="utf-8",
        )
        ds_res = GenericProviderCollector(PROVIDER_MAP["deepseek"], home_dir=self.root).collect(
            self.cache, set(), extra_paths=[str(ds_dir)]
        )
        self.assertEqual(len(ds_res.events), 1)
        self.assertEqual(ds_res.events[0].input_tokens, 900)
        self.assertEqual(ds_res.events[0].output_tokens, 300)

    def test_file_cache_hit_invalidation_and_prune(self) -> None:
        p = self.root / "sample.jsonl"
        p.write_text("a\n", encoding="utf-8")
        st1 = p.stat()
        self.cache.put(p, st1.st_mtime_ns, st1.st_size, [{"k": 1}])
        self.cache.save()

        cache2 = FileEventCache(self.root / "file_cache.json")
        hit = cache2.get(p, st1.st_mtime_ns, st1.st_size)
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], [{"k": 1}])

        p.write_text("abcde\n", encoding="utf-8")
        st2 = p.stat()
        self.assertIsNone(cache2.get(p, st2.st_mtime_ns, st2.st_size))

        os.remove(p)
        cache2._dirty = True
        cache2.save()
        cache3 = FileEventCache(self.root / "file_cache.json")
        self.assertEqual(len(cache3._entries), 0)

    def test_aggregator_ranges_5h_and_pricing(self) -> None:
        now = datetime(2026, 12, 6, 14, 0, 0, tzinfo=timezone.utc).timestamp()
        proj = self.root / ".claude" / "projects" / "C--Users-Test-Demo"
        proj.mkdir(parents=True)
        f = proj / "s.jsonl"

        events_data = [
            ("2026-12-06T13:55:00Z", "r1", 1000, 2000, 0, 300),
            ("2026-12-06T10:30:00Z", "r2", 500, 1000, 0, 100),
            ("2026-12-03T10:00:00Z", "r3", 2000, 0, 0, 500),
            ("2026-10-20T10:00:00Z", "r4", 1000, 0, 0, 100),
        ]
        lines = [
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": ts,
                    "requestId": rid,
                    "sessionId": "sess",
                    "cwd": r"C:\Users\Test\Demo",
                    "message": {
                        "model": "claude-sonnet-4",
                        "usage": {
                            "input_tokens": i,
                            "cache_read_input_tokens": cr,
                            "cache_creation_input_tokens": cw,
                            "output_tokens": o,
                        },
                    },
                }
            )
            for ts, rid, i, cr, cw, o in events_data
        ]
        f.write_text("\n".join(lines), encoding="utf-8")

        cfg = AppConfig()
        cfg.agent_5h_budgets["claude"] = 10_000
        agg = UsageAggregator(cache=self.cache, home_dir=self.root)

        rep_5h = agg.build_report(cfg, time_range="5h", rescan=True, now_ts=now)
        self.assertEqual(len(rep_5h.buckets), 10)
        self.assertEqual(rep_5h.total_turns, 2)
        self.assertEqual(rep_5h.total_tokens, 4900)
        cc_snap = next(a for a in rep_5h.agents if a.agent_id == "claude")
        self.assertFalse(cc_snap.has_live_quota)
        self.assertEqual(cc_snap.all_time_tokens, 8500)
        self.assertEqual(cc_snap.all_time_uncached_tokens, 5500)
        self.assertEqual(cc_snap.all_time_cache_read_tokens, 3000)
        self.assertGreater(cc_snap.all_time_cost_usd, 0.0)
        self.assertEqual(cc_snap.window_5h_tokens, 4900)
        self.assertEqual(cc_snap.window_5h_uncached_tokens, 1900)
        self.assertEqual(cc_snap.window_5h_cache_read_tokens, 3000)
        self.assertEqual(cc_snap.window_5h_effective_tokens, 2200)
        self.assertAlmostEqual(cc_snap.window_5h_effective_left_percent, 78.0)
        self.assertAlmostEqual(cc_snap.window_5h_percent, 49.0)
        self.assertAlmostEqual(cc_snap.window_5h_left_percent, 51.0)
        self.assertEqual(cc_snap.window_5h_reset_sec, 5400)
        self.assertEqual(cc_snap.window_7d_tokens, 7400)
        self.assertEqual(cc_snap.window_30d_tokens, 7400)
        self.assertAlmostEqual(cc_snap.window_7d_effective_left_percent, 90.6)
        self.assertEqual(cc_snap.today_tokens, 4900)
        self.assertAlmostEqual(cc_snap.burn_rate_tpm, 3300 / 15.0)

        # Config persistence & legacy display_mode/active_tab migration
        cfg_file = self.root / "cfg.json"
        cfg.time_range = "30d"
        cfg.display_mode = "weekly_limit"
        cfg.active_tab = "all"
        cfg.save(cfg_file)
        loaded_cfg = AppConfig.load(cfg_file)
        self.assertEqual(loaded_cfg.time_range, "30d")
        self.assertEqual(loaded_cfg.display_mode, "limit")
        self.assertEqual(loaded_cfg.active_tab, "usage")

        cfg.active_tab = "limit"
        cfg.display_mode = "current"
        cfg.save(cfg_file)
        reloaded = AppConfig.load(cfg_file)
        self.assertEqual(reloaded.active_tab, "limit")
        self.assertEqual(reloaded.display_mode, "limit")

        cfg_legacy = AppConfig(display_mode="5h_limit", active_tab="priority")
        cfg_legacy.normalize()
        self.assertEqual(cfg_legacy.display_mode, "limit")

        rep_30_all = agg.build_report(cfg, time_range="30d", rescan=False, now_ts=now)
        cc_30_lim = next(a for a in rep_30_all.agents if a.agent_id == "claude")
        self.assertGreater(cc_30_lim.window_30d_budget, 0)
        self.assertEqual(cc_30_lim.window_30d_effective_tokens, cc_30_lim.window_7d_effective_tokens)
        self.assertAlmostEqual(cc_30_lim.window_30d_effective_left_percent, 100.0 - (cc_30_lim.window_30d_effective_tokens / cc_30_lim.window_30d_budget) * 100.0, places=2)

        # Codex rollout with rate_limits sets has_live_quota=True and parses resets
        cx_dir = self.root / ".codex" / "sessions" / "2026" / "12" / "06"
        cx_dir.mkdir(parents=True)
        (cx_dir / "r.jsonl").write_text(
            json.dumps(
                {
                    "timestamp": "2026-12-06T13:50:00Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {"last_token_usage": {"input_tokens": 500, "cached_input_tokens": 100, "output_tokens": 50}},
                        "rate_limits": {
                            "primary": {"used_percent": 12.0, "resets_at": "2026-12-06T16:30:00Z"},
                            "secondary": {"used_percent": 4.0, "resets_at": "2026-12-10T00:00:00Z"},
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        rep_with_cx = UsageAggregator(cache=self.cache, home_dir=self.root).build_report(cfg, time_range="5h", rescan=True, now_ts=now)
        cx_snap = next(a for a in rep_with_cx.agents if a.agent_id == "codex")
        self.assertTrue(cx_snap.has_live_quota)
        self.assertIsNotNone(cx_snap.window_7d_reset_sec)

        rep_7d = agg.build_report(cfg, time_range="7d", rescan=False, now_ts=now)
        self.assertEqual(len(rep_7d.buckets), 7)
        self.assertEqual(rep_7d.total_turns, 3)
        cc_7d = next(a for a in rep_7d.agents if a.agent_id == "claude")
        self.assertEqual(cc_7d.total_tokens, cc_7d.window_7d_tokens)
        self.assertEqual(sum(b.total_tokens for b in rep_7d.buckets), rep_7d.total_tokens)

        rep_30d = agg.build_report(cfg, time_range="30d", rescan=False, now_ts=now)
        self.assertEqual(len(rep_30d.buckets), 30)
        cc_30d = next(a for a in rep_30d.agents if a.agent_id == "claude")
        self.assertEqual(cc_30d.total_tokens, cc_30d.window_30d_tokens)
        self.assertEqual(sum(b.total_tokens for b in rep_30d.buckets), rep_30d.total_tokens)

        rep_all = agg.build_report(cfg, time_range="all", rescan=False, now_ts=now)
        self.assertGreaterEqual(len(rep_all.buckets), 1)

        cost = estimate_cost("claude-sonnet-4", 1_000_000, 0, 0, 1_000_000)
        self.assertAlmostEqual(cost, 18.0)

    def test_taskbar_pill_themes_and_dynamic_pins(self) -> None:
        pins4 = ["claude", "antigravity", "gemini", "codex"]
        pins6 = ["claude", "antigravity", "gemini", "codex", "ollama", "openwebui"]
        for theme, color in [
            ("transparent", "#161B22"),
            ("glass", "#161B22"),
            ("color", "#161B22"),
            ("color", "#F1F5F9"),
        ]:
            img4 = render_taskbar_pill_image(None, theme=theme, bar_color=color, pinned_ids=pins4)
            self.assertEqual(img4.size, (compute_bar_width(4), 36))
            self.assertEqual(img4.mode, "RGBA")

            img6 = render_taskbar_pill_image(None, theme=theme, bar_color=color, pinned_ids=pins6)
            self.assertEqual(img6.size, (compute_bar_width(6), 36))
            self.assertEqual(img6.mode, "RGBA")

    def test_taskbar_only_shows_used_providers_and_icons(self) -> None:
        snaps = [
            AgentSnapshot("claude", "Claude Code", "CC", "#D97757", "Idle", window_5h_tokens=500, today_tokens=500, window_5h_left_percent=75.0),
            AgentSnapshot("gemini", "Gemini CLI", "GM", "#A78BFA", "Ready (no logs)", window_5h_tokens=0, today_tokens=0),
            AgentSnapshot("codex", "Codex", "CX", "#34D399", "Ready (no logs)", window_5h_tokens=0, today_tokens=0),
            AgentSnapshot("ollama", "Ollama", "OL", "#F97316", "Active", is_active=True, today_tokens=1200),
        ]
        rep = AggregatedReport(time_range="5h", generated_at=100.0, scan_duration_ms=1.0, agents=snaps)
        cfg = AppConfig(bar_only_used=True, pinned_bar_providers=["claude", "gemini", "codex", "ollama"])
        shown = select_bar_snapshots(rep, cfg)
        self.assertEqual([s.agent_id for s in shown], ["ollama", "claude"])

        img_bar = render_taskbar_pill_image(rep, theme="glass", snapshots=shown)
        self.assertEqual(img_bar.size, (compute_bar_width(2), 36))

        self.assertEqual(render_ring_badge("claude", 58.0, size=34).size, (34, 34))
        self.assertEqual(render_pill_progress(18.0, width=124, height=6).size, (124, 6))
        self.assertEqual(render_segmented_control("priority", width=318, height=32).size, (318, 32))
        self.assertEqual(
            render_multi_segmented_control([("g", "General"), ("t", "Theme"), ("p", "Providers")], "t", width=302, height=28).size,
            (302, 28),
        )
        self.assertEqual(render_toggle_switch(True, width=36, height=20).size, (36, 20))
        self.assertEqual(render_color_swatch("#D6B77E", selected=True, size=26).size, (26, 26))
        self.assertEqual(render_opacity_slider(0.85, width=302, height=24).size, (302, 24))
        self.assertEqual(render_circle_button("pin", size=28, active=True).size, (28, 28))
        self.assertEqual(render_provider_icon("antigravity", size=20).size, (20, 20))

    def test_wcag_contrast_across_all_themes_and_zero_chroma_halo(self) -> None:
        self.assertEqual(RADIUS_WINDOW, 8)
        self.assertEqual(RADIUS_PANEL, 8)
        self.assertEqual(RADIUS_CONTROL, 8)

        cases = [
            ("transparent", "#1C1C1E"),
            ("transparent", "#D6B77E"),
            ("transparent", "#F1F5F9"),
            ("glass", "#1C1C1E"),
            ("glass", "#D6B77E"),
            ("glass", "#F1F5F9"),
            ("color", "#1C1C1E"),
            ("color", "#D6B77E"),
            ("color", "#0F172A"),
            ("color", "#F1F5F9"),
            ("color", "#0A2E24"),
            ("color", "#2A1620"),
            ("color", "#FFFF00"),
            ("color", "#101010"),
        ]
        for theme, color in cases:
            pal = resolve_palette(theme, color, 0.90)
            for surf in (pal.bg_root, pal.bg_elevated, pal.bg_pill):
                self.assertGreaterEqual(contrast_ratio(pal.text_primary, surf), 4.5, f"{theme}/{color} primary on {surf}")
                self.assertGreaterEqual(contrast_ratio(pal.text_secondary, surf), 4.5, f"{theme}/{color} secondary on {surf}")
                self.assertGreaterEqual(contrast_ratio(pal.text_muted, surf), 4.5, f"{theme}/{color} muted on {surf}")
                self.assertGreaterEqual(contrast_ratio(pal.accent, surf), 4.5, f"{theme}/{color} accent on {surf}")
                self.assertGreaterEqual(contrast_ratio(pal.status_warn, surf), 4.5, f"{theme}/{color} warn on {surf}")
                self.assertGreaterEqual(contrast_ratio(pal.status_crit, surf), 4.5, f"{theme}/{color} crit on {surf}")
            for bsurf in (pal.bar_bg, pal.bar_hover_bg):
                self.assertGreaterEqual(contrast_ratio(pal.bar_text_primary, bsurf), 4.5, f"bar {theme}/{color} primary")
                self.assertGreaterEqual(contrast_ratio(pal.bar_text_sub, bsurf), 4.5, f"bar {theme}/{color} sub")
                self.assertGreaterEqual(contrast_ratio(pal.bar_status_warn, bsurf), 4.5, f"bar {theme}/{color} warn")
                self.assertGreaterEqual(contrast_ratio(pal.bar_status_crit, bsurf), 4.5, f"bar {theme}/{color} crit")

        # Verify transparent mode has genuine per-pixel transparency (no opaque background box) + opaque foreground glyphs
        snaps = [
            AgentSnapshot("claude", "Claude Code", "CC", "#D97757", "Active", is_active=True, window_5h_tokens=500, today_tokens=500, window_5h_left_percent=22.0),
            AgentSnapshot("antigravity", "Antigravity", "AG", "#5B9CF6", "Idle", window_5h_tokens=500, today_tokens=500, window_5h_left_percent=75.0),
        ]
        rep = AggregatedReport(time_range="5h", generated_at=100.0, scan_duration_ms=1.0, agents=snaps)
        im = render_taskbar_pill_image(rep, theme="transparent", hovered=False, snapshots=snaps)
        px = im.load()
        transparent_interior = 0
        opaque_fg = 0
        for y in range(im.height):
            for x in range(im.width):
                _, _, _, a = px[x, y]
                if a <= 2:
                    transparent_interior += 1
                elif a >= 200:
                    opaque_fg += 1
        self.assertGreater(transparent_interior, 500)
        self.assertGreater(opaque_fg, 50)

    def test_taskbar_window_styles_and_zorder_pinning(self) -> None:
        user32 = ctypes.windll.user32
        tk_root = tk.Tk()
        tk_root.withdraw()
        cfg = AppConfig(show_taskbar_bar=True, bar_theme="transparent", bar_color="#1C1C1E", bar_opacity=0.90)

        bar = TaskbarWidgetBar(
            root=tk_root,
            config=cfg,
            on_toggle_popover=lambda: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_toggle_startup=lambda: None,
            on_hide_bar=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=bar.get_anchor_rect,
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        bar.set_ignored_top_hwnds({flyout.get_hwnd()})
        try:
            self.assertTrue(bool(bar._win_event_hook))
            bar_hwnd = bar._hwnd
            self.assertIsNotNone(bar._orig_wndproc)
            self.assertEqual(int(user32.GetWindow(bar_hwnd, GW_OWNER) or 0), 0)
            required_bar = WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST

            # WndProc subclass must block attempts to demote bar to HWND_BOTTOM
            user32.SetWindowPos(bar_hwnd, HWND_BOTTOM, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            tk_root.update()
            self.assertTrue(bool(user32.GetWindowLongW(bar_hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST))

            for theme, col in [("transparent", "#1C1C1E"), ("glass", "#1C1C1E"), ("color", "#F1F5F9")]:
                cfg.bar_theme = theme
                cfg.bar_color = col
                bar.apply_theme()
                bar.show()
                tk_root.update()
                bar_ex = user32.GetWindowLongW(bar_hwnd, GWL_EXSTYLE)
                self.assertEqual(bar_ex & required_bar, required_bar, f"bar missing flags for {theme}")
                self.assertEqual(bar_ex & WS_EX_APPWINDOW, 0, f"bar has WS_EX_APPWINDOW for {theme}")
                self.assertEqual(int(user32.GetWindow(bar_hwnd, GW_OWNER) or 0), 0)
                self.assertTrue(_is_window_above_taskbar(bar_hwnd, ignore_hwnds={flyout.get_hwnd()}))

                flyout.apply_theme(render_body=False)
                flyout.show()
                tk_root.update()
                fly_hwnd = flyout.get_hwnd()
                fly_ex = user32.GetWindowLongW(fly_hwnd, GWL_EXSTYLE)
                self.assertEqual(fly_ex & WS_EX_TOOLWINDOW, WS_EX_TOOLWINDOW, f"flyout missing toolwindow for {theme}")
                self.assertEqual(fly_ex & WS_EX_APPWINDOW, 0, f"flyout has WS_EX_APPWINDOW for {theme}")
                flyout.hide()
        finally:
            flyout.destroy()
            bar.destroy()
            self.assertIsNone(bar._win_event_hook)
            self.assertIsNone(bar._orig_wndproc)
            tk_root.destroy()

    def test_taskbar_stays_top_layer_above_raised_tray_and_app_cross_process(self) -> None:
        user32 = ctypes.windll.user32
        child_code = """
import ctypes, ctypes.wintypes, queue, sys, threading, time, tkinter as tk
u = ctypes.windll.user32
u.SetWindowPos.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.wintypes.UINT]
u.SetWindowPos.restype = ctypes.wintypes.BOOL
u.GetAncestor.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.UINT]
u.GetAncestor.restype = ctypes.wintypes.HWND
r = tk.Tk()
r.title('SIM_APP')
r.geometry('600x400+100+100')
tray = tk.Toplevel(r)
tray.title('SIM_TRAY')
tray.overrideredirect(True)
sw = r.winfo_screenwidth() or 1920
sh = r.winfo_screenheight() or 1080
tray.geometry(f'{sw}x80+0+{max(0, sh - 80)}')
tray.attributes('-topmost', True)
r.update()
app_h = u.GetAncestor(r.winfo_id(), 2) or r.winfo_id()
tray_h = u.GetAncestor(tray.winfo_id(), 2) or tray.winfo_id()
u.SetWindowPos(tray_h, -1, 0, 0, 0, 0, 0x0043)
r.update()
cmd_q = queue.Queue()
def _in():
    for line in sys.stdin:
        cmd_q.put(line.strip())
    cmd_q.put('quit')
threading.Thread(target=_in, daemon=True).start()
print(f'{tray_h} {app_h}', flush=True)
while True:
    r.update()
    try:
        cmd = cmd_q.get_nowait()
    except queue.Empty:
        time.sleep(0.015)
        continue
    if cmd == 'raise_tray':
        u.SetWindowPos(tray_h, -1, 0, 0, 0, 0, 0x0043)
        u.BringWindowToTop(tray_h)
        r.update()
        print('RAISED_TRAY', flush=True)
    elif cmd == 'focus_app':
        u.SetForegroundWindow(app_h)
        u.BringWindowToTop(app_h)
        r.update()
        print('FOCUSED_APP', flush=True)
    elif cmd == 'quit':
        break
r.destroy()
"""
        proc = subprocess.Popen(
            [sys.executable, "-c", child_code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        out_q: queue.Queue[str] = queue.Queue()

        def _read_out() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                out_q.put(line.strip())

        threading.Thread(target=_read_out, daemon=True).start()

        tk_root = tk.Tk()
        tk_root.withdraw()
        cfg = AppConfig(show_taskbar_bar=True, bar_theme="color", bar_color="#D6B77E", bar_opacity=0.85)
        bar = TaskbarWidgetBar(
            root=tk_root,
            config=cfg,
            on_toggle_popover=lambda: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_toggle_startup=lambda: None,
            on_hide_bar=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )

        try:
            def _wait_msg(timeout_s: float = 5.0) -> str:
                deadline = time.monotonic() + timeout_s
                while time.monotonic() < deadline:
                    tk_root.update()
                    try:
                        return out_q.get_nowait()
                    except queue.Empty:
                        time.sleep(0.015)
                raise TimeoutError("Timed out waiting for child tray_sim window")

            tray_hwnd, _app_hwnd = map(int, _wait_msg().split())
            bar.show()
            tk_root.update()

            self.assertEqual(int(user32.GetWindow(bar._hwnd, GW_OWNER) or 0), 0)
            self.assertTrue(_is_window_above_taskbar(bar._hwnd, tray_hwnd=tray_hwnd))

            assert proc.stdin is not None
            proc.stdin.write("raise_tray\n")
            proc.stdin.flush()
            self.assertEqual(_wait_msg(), "RAISED_TRAY")

            # After tray raises itself cross-process, ensure_on_top/loop restores bar above tray
            bar.ensure_on_top(force=False)
            tk_root.update()
            self.assertTrue(_is_window_above_taskbar(bar._hwnd, tray_hwnd=tray_hwnd))

            proc.stdin.write("focus_app\n")
            proc.stdin.flush()
            self.assertEqual(_wait_msg(), "FOCUSED_APP")
            for _ in range(4):
                tk_root.update()
                time.sleep(0.02)
            bar.ensure_on_top(force=False)
            self.assertTrue(_is_window_above_taskbar(bar._hwnd, tray_hwnd=tray_hwnd))

            for theme, col in [("transparent", "#1C1C1E"), ("glass", "#1C1C1E"), ("color", "#D6B77E")]:
                cfg.bar_theme = theme
                cfg.bar_color = col
                bar.apply_theme()
                tk_root.update()
                self.assertEqual(int(user32.GetWindow(bar._hwnd, GW_OWNER) or 0), 0)
                required_bar = WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST
                self.assertEqual(user32.GetWindowLongW(bar._hwnd, GWL_EXSTYLE) & required_bar, required_bar)
                self.assertTrue(_is_window_above_taskbar(bar._hwnd, tray_hwnd=tray_hwnd))
        finally:
            if proc.stdin:
                try:
                    proc.stdin.write("quit\n")
                    proc.stdin.flush()
                    proc.stdin.close()
                except Exception:
                    pass
            bar.destroy()
            self.assertIsNone(bar._orig_wndproc)
            tk_root.destroy()
            proc.wait(timeout=5)
            if proc.stdout:
                try:
                    proc.stdout.close()
                except Exception:
                    pass

    def test_priority_tab_active_above_pinned_without_duplicate(self) -> None:
        tk_root = tk.Tk()
        tk_root.withdraw()
        cfg = AppConfig(
            show_taskbar_bar=False,
            pinned_bar_providers=["claude", "antigravity", "ollama", "codex"],
        )
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (100, 900, 300, 936),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        try:
            # Verify unified single 2-tab bar (Limits | Usage) with control_bar always hidden
            self.assertFalse(hasattr(flyout, "mode_seg_label"))
            self.assertEqual(_TOP_TABS, [("priority", "Limits"), ("usage", "Usage")])
            self.assertEqual(flyout.control_bar.winfo_children(), [flyout.range_seg_label])

            snaps = [
                AgentSnapshot(
                    "claude",
                    "Claude Code",
                    "CC",
                    "#D97757",
                    "Idle",
                    has_live_quota=False,
                    window_5h_tokens=500,
                    window_5h_uncached_tokens=500,
                    window_5h_effective_tokens=500,
                    window_5h_budget=3_000_000,
                    window_5h_effective_left_percent=88.0,
                    window_7d_tokens=2000,
                    window_7d_effective_tokens=2000,
                    window_7d_budget=15_000_000,
                    window_7d_effective_left_percent=92.0,
                    window_30d_tokens=4500,
                    window_30d_effective_tokens=4500,
                    window_30d_budget=60_000_000,
                    window_30d_effective_left_percent=97.0,
                    all_time_tokens=8000,
                    all_time_effective_tokens=8000,
                    all_time_budget=60_000_000,
                    all_time_effective_left_percent=94.0,
                    today_tokens=500,
                    window_5h_left_percent=100.0,
                    claude_pro_5h_state="synced",
                    claude_pro_5h_left_percent=88.0,
                    claude_pro_5h_age_sec=600,
                    claude_pro_5h_reset_sec=3600,
                    claude_pro_7d_state="synced",
                    claude_pro_7d_left_percent=92.0,
                    claude_pro_7d_age_sec=600,
                    claude_pro_7d_reset_sec=86400,
                ),
                AgentSnapshot(
                    "antigravity",
                    "Antigravity",
                    "AG",
                    "#5B9CF6",
                    "Active",
                    is_active=True,
                    has_live_quota=False,
                    window_5h_tokens=5000,
                    window_5h_uncached_tokens=1000,
                    window_5h_cache_read_tokens=4000,
                    window_5h_effective_tokens=1400,
                    window_5h_budget=80_000_000,
                    window_5h_effective_left_percent=82.0,
                    window_7d_tokens=9000,
                    window_7d_uncached_tokens=3000,
                    window_7d_cache_read_tokens=6000,
                    window_7d_effective_tokens=3600,
                    window_7d_budget=400_000_000,
                    window_7d_effective_left_percent=47.0,
                    window_30d_tokens=24000,
                    window_30d_effective_tokens=12000,
                    window_30d_budget=1_600_000_000,
                    window_30d_effective_left_percent=85.0,
                    all_time_tokens=50000,
                    all_time_effective_tokens=25000,
                    all_time_budget=1_600_000_000,
                    all_time_effective_left_percent=81.0,
                    today_tokens=5000,
                    window_5h_left_percent=0.0,
                    window_7d_left_percent=0.0,
                ),
                AgentSnapshot(
                    "ollama",
                    "Ollama",
                    "OL",
                    "#F97316",
                    "Active",
                    is_active=True,
                    window_5h_tokens=0,
                    window_7d_tokens=446,
                    window_30d_tokens=13161,
                    today_tokens=0,
                    all_time_tokens=18995,
                ),
                AgentSnapshot(
                    "openwebui",
                    "OpenWebUI",
                    "OW",
                    "#06B6D4",
                    "Idle",
                    has_logs=True,
                    window_5h_tokens=0,
                    window_7d_tokens=8_444_064,
                    window_30d_tokens=10_855_807,
                    all_time_tokens=10_855_807,
                ),
                AgentSnapshot(
                    "codex",
                    "Codex",
                    "CX",
                    "#34D399",
                    "Idle",
                    has_live_quota=True,
                    window_5h_tokens=800,
                    window_7d_tokens=1200,
                    window_30d_tokens=2400,
                    window_30d_effective_tokens=2400,
                    window_30d_budget=60_000_000,
                    window_30d_effective_left_percent=96.0,
                    all_time_tokens=3200,
                    all_time_effective_tokens=3200,
                    all_time_budget=60_000_000,
                    all_time_effective_left_percent=95.0,
                    today_tokens=800,
                    window_5h_left_percent=15.0,
                    window_7d_left_percent=65.0,
                    window_5h_reset_sec=3600,
                    window_7d_reset_sec=2 * 86400,
                ),
                AgentSnapshot(
                    "gemini",
                    "Gemini CLI",
                    "GM",
                    "#A78BFA",
                    "Idle",
                    has_live_quota=True,
                    window_5h_tokens=900,
                    window_7d_tokens=2200,
                    window_30d_tokens=4400,
                    window_30d_effective_tokens=4400,
                    window_30d_budget=100_000_000,
                    window_30d_effective_left_percent=91.0,
                    all_time_tokens=6000,
                    all_time_effective_tokens=6000,
                    all_time_budget=100_000_000,
                    all_time_effective_left_percent=89.0,
                    today_tokens=900,
                    window_5h_left_percent=0.0,
                    window_7d_left_percent=12.0,
                ),
            ]
            rep = AggregatedReport(time_range="5h", generated_at=100.0, scan_duration_ms=1.0, agents=snaps)
            flyout._report = rep

            # 1. Priority tab across all 4 ranges (5h / 7d / 30d / All) + exact pill parity
            expected_tops = {"5h": ("5h Usage", "5.0K"), "7d": ("7d Usage", "9.0K"), "30d": ("30d Usage", "24.0K"), "all": ("All Usage", "50.0K")}
            ollama_expected = {"5h": "0", "7d": "446", "30d": "13.2K", "all": "19.0K"}
            ollama_snap = snaps[2]
            for rng, (exp_lbl, exp_top) in expected_tops.items():
                cfg.active_tab = "priority"
                cfg.display_mode = "usage"
                cfg.time_range = rng
                active_list, pinned_list, running_out, used_up = flyout._collect_priority_items()
                self.assertEqual([(it.snap.agent_id, it.window_label) for it in active_list], [("antigravity", exp_lbl), ("ollama", f"{rng.title() if rng == 'all' else rng} Local")])
                self.assertEqual(active_list[0].metric_top, exp_top)
                self.assertEqual(active_list[1].metric_top, ollama_expected[rng])
                self.assertEqual(format_bar_slot_display(ollama_snap, "usage", rng)[0], ollama_expected[rng])
                self.assertEqual(format_bar_slot_display(ollama_snap, "limit", rng)[0], ollama_expected[rng])
                self.assertEqual(used_up, [])
                ow_it = next(it for it in pinned_list if it.snap.agent_id == "openwebui")
                self.assertIn("Local", ow_it.window_label)
                self.assertEqual(ow_it.metric_top, format_bar_slot_display(snaps[3], "limit", rng)[0])

            # 2. Limit tab + all 4 ranges: split Claude rows (Claude Pro synced + Claude Code (proxy) raw); local LLMs stay Local
            limit_expectations = {
                "5h": ("5h Limit", "82% left", "88% left", "15% left", "15%", "82%", "88%", "500"),
                "7d": ("7d Limit", "47% left", "92% left", "65% left", "65%", "47%", "92%", "2.0K"),
                "30d": ("30d Limit", "85% left", "\u2013", "96% left", "96%", "85%", "\u2013", "4.5K"),
                "all": ("All Limit", "81% left", "\u2013", "95% left", "95%", "81%", "\u2013", "8.0K"),
            }
            for rng, (exp_lbl, ag_top, cc_top, cx_top, cx_pill, ag_pill, cc_pill, proxy_top) in limit_expectations.items():
                cfg.active_tab = "limit"
                cfg.display_mode = "limit"
                cfg.time_range = rng
                act_l, pin_l, run_l, used_l = flyout._collect_priority_items()
                self.assertEqual([(it.snap.agent_id, it.window_label) for it in act_l], [("antigravity", exp_lbl), ("ollama", f"{rng.title() if rng == 'all' else rng} Local")])
                self.assertEqual(act_l[0].metric_top, ag_top)
                self.assertEqual(act_l[1].metric_top, ollama_expected[rng])
                self.assertEqual(format_bar_slot_display(snaps[1], "limit", rng)[0], ag_pill)
                self.assertEqual(format_bar_slot_display(snaps[0], "limit", rng)[0], cc_pill)
                all_non_active = pin_l + run_l + used_l
                cc_pro = next(it for it in all_non_active if it.snap.agent_id == "claude" and it.display_name_override == "Claude Pro")
                cc_proxy = next(it for it in all_non_active if it.snap.agent_id == "claude" and it.display_name_override == "Claude Code (proxy)")
                cx_it = next(it for it in all_non_active if it.snap.agent_id == "codex")
                ow_it = next(it for it in all_non_active if it.snap.agent_id == "openwebui")
                self.assertEqual(cc_pro.window_label, exp_lbl)
                self.assertEqual(cc_pro.metric_top, cc_top)
                self.assertEqual(cc_proxy.metric_top, proxy_top)
                self.assertEqual(cc_proxy.metric_sub, "Local proxy")
                self.assertNotIn("%", cc_proxy.metric_top)
                self.assertEqual(cx_it.window_label, exp_lbl)
                self.assertEqual(cx_it.metric_top, cx_top)
                self.assertEqual(format_bar_slot_display(snaps[4], "limit", rng)[0], cx_pill)
                self.assertIn("Local", ow_it.window_label)

            # 3. Switching top tabs keeps 2-tab wireframe & display_mode in sync
            flyout._switch_main_tab("limit")
            self.assertEqual(cfg.active_tab, "priority")
            self.assertEqual(cfg.display_mode, "limit")
            flyout._switch_main_tab("30d")
            self.assertEqual(cfg.active_tab, "usage")
            self.assertEqual(cfg.display_mode, "usage")
            flyout._switch_main_tab("lifetime")
            self.assertEqual(cfg.active_tab, "usage")
            self.assertEqual(cfg.display_mode, "usage")
            flyout._switch_main_tab("usage")
            self.assertEqual(cfg.active_tab, "usage")
            self.assertEqual(cfg.display_mode, "usage")
            flyout._switch_main_tab("priority")
            self.assertEqual(cfg.active_tab, "priority")
            self.assertEqual(cfg.display_mode, "limit")

            # 4. Separate control_bar is always hidden on all tabs (inline range switcher lives inside Usage Card 1)
            for tab in ("priority", "30d", "lifetime", "usage"):
                cfg.active_tab = tab
                cfg.display_mode = "usage" if tab == "usage" else "limit"
                for r in ("5h", "7d", "30d", "all"):
                    cfg.time_range = r
                    flyout._render_body()
                    self.assertFalse(bool(flyout.control_bar.winfo_manager()))
            cfg.active_tab = "usage"
            flyout._toggle_settings()
            self.assertFalse(bool(flyout.control_bar.winfo_manager()))
            flyout._toggle_settings()
            self.assertFalse(bool(flyout.control_bar.winfo_manager()))
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_taskbar_pill_modes_and_range_selection(self) -> None:
        snaps = [
            AgentSnapshot(
                "antigravity",
                "Antigravity",
                "AG",
                "#5B9CF6",
                "Active",
                is_active=True,
                has_live_quota=False,
                window_5h_tokens=5000,
                window_5h_effective_left_percent=82.0,
                window_7d_tokens=20000,
                window_7d_effective_left_percent=47.0,
                window_30d_tokens=45000,
                window_30d_effective_left_percent=85.0,
                all_time_tokens=80000,
                all_time_effective_left_percent=81.0,
                today_tokens=5000,
            ),
            AgentSnapshot(
                "opencode",
                "OpenCode",
                "OC",
                "#EC4899",
                "Idle",
                has_logs=True,
                window_5h_tokens=0,
                window_7d_tokens=0,
                window_30d_tokens=42000,
                window_30d_effective_left_percent=98.0,
                all_time_tokens=60000,
                all_time_effective_left_percent=97.0,
                today_tokens=0,
            ),
            AgentSnapshot(
                "codex",
                "Codex",
                "CX",
                "#34D399",
                "Idle",
                has_live_quota=True,
                window_5h_tokens=800,
                window_7d_tokens=1200,
                window_30d_tokens=2400,
                window_30d_effective_left_percent=96.0,
                all_time_tokens=3200,
                all_time_effective_left_percent=95.0,
                window_5h_left_percent=82.0,
                window_7d_left_percent=40.0,
            ),
        ]
        rep = AggregatedReport(time_range="5h", generated_at=100.0, scan_duration_ms=1.0, agents=snaps)
        cfg5 = AppConfig(bar_only_used=True, time_range="5h", pinned_bar_providers=["antigravity"])
        self.assertEqual([s.agent_id for s in select_bar_snapshots(rep, cfg5)], ["antigravity", "codex"])

        cfg30 = AppConfig(bar_only_used=True, time_range="30d", pinned_bar_providers=["antigravity"])
        self.assertEqual([s.agent_id for s in select_bar_snapshots(rep, cfg30)], ["antigravity", "opencode", "codex"])

        self.assertEqual(format_bar_slot_display(snaps[0], "limit", "5h")[0], "82%")
        self.assertEqual(format_bar_slot_display(snaps[0], "limit", "7d")[0], "47%")
        self.assertEqual(format_bar_slot_display(snaps[0], "limit", "30d")[0], "85%")
        self.assertEqual(format_bar_slot_display(snaps[0], "usage", "7d")[0], "20.0K")
        self.assertEqual(format_bar_slot_display(snaps[2], "limit", "5h")[0], "82%")
        self.assertEqual(format_bar_slot_display(snaps[2], "limit", "7d")[0], "40%")
        self.assertEqual(format_bar_slot_display(snaps[2], "usage", "7d")[0], "1.2K")

        for mode in ("usage", "limit"):
            for rng in ("5h", "7d", "30d", "all"):
                img = render_taskbar_pill_image(
                    rep,
                    theme="color",
                    bar_color="#1C1C1E",
                    snapshots=snaps,
                    display_mode=mode,
                    time_range=rng,
                )
                self.assertEqual(img.mode, "RGBA")
                self.assertGreater(img.width, 100)

    def test_popup_right_edge_anchor_invariant_across_slots(self) -> None:
        tk_root = tk.Tk()
        tk_root.withdraw()
        cfg = AppConfig(active_tab="limit", display_mode="limit", time_range="5h")
        anchor_rect = [1600 - compute_bar_width(3), 1032, 1600, 1068]
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: tuple(anchor_rect),  # type: ignore[return-value]
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        try:
            xs: list[int] = []
            for slots in (2, 3, 4, 5, 6):
                bw = compute_bar_width(slots)
                anchor_rect[0] = 1600 - bw
                anchor_rect[2] = 1600
                flyout._reposition()
                flyout.win.update_idletasks()
                geom = flyout.win.geometry()
                x_pos = int(geom.split("+")[1])
                xs.append(x_pos)
            self.assertEqual(len(set(xs)), 1)
            expected_x = min(flyout._get_work_area()[2] - POPOVER_WIDTH - 10, 1600 - POPOVER_WIDTH)
            self.assertEqual(xs[0], expected_x)

            # Manual pill drag (+37px on anchor_right) moves popup correspondingly
            anchor_rect[0] = 1520 - compute_bar_width(3)
            anchor_rect[2] = 1520
            flyout._reposition()
            flyout.win.update_idletasks()
            x_drag = int(flyout.win.geometry().split("+")[1])
            self.assertEqual(x_drag, min(flyout._get_work_area()[2] - POPOVER_WIDTH - 10, 1520 - POPOVER_WIDTH))
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_antigravity_dec13_rollover_and_log(self) -> None:
        ag_dir = self.root / ".gemini" / "antigravity" / "brain" / "conv_roll" / ".system_generated" / "logs"
        ag_dir.mkdir(parents=True)
        # Previous cycle event (Dec 3) + current cycle events (Dec 7 & Dec 8, ~107.4M eff total)
        rows = [
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-03T12:00:00Z",
                "step_index": 1,
                "model": "gemini-4-hydrogen-xhigh",
                "input_tokens": 50_000_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-07T10:00:00Z",
                "step_index": 2,
                "model": "gemini-4-hydrogen-xhigh",
                "input_tokens": 60_000_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T06:00:00Z",
                "step_index": 3,
                "model": "gemini-4-hydrogen-xhigh",
                "input_tokens": 47_400_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
        ]
        (ag_dir / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

        cfg = AppConfig()
        log_path = self.root / "quota_rollover.log"
        agg = UsageAggregator(cache=self.cache, home_dir=self.root, rollover_log_path=log_path)

        t_before = datetime(2026, 12, 13, 6, 24, 0, tzinfo=timezone.utc).timestamp()
        rep_before = agg.build_report(cfg, time_range="7d", rescan=True, now_ts=t_before)
        ag_before = next(a for a in rep_before.agents if a.agent_id == "antigravity")
        self.assertEqual(ag_before.window_7d_effective_tokens, 107_400_000)
        self.assertEqual(ag_before.window_7d_budget, 120_000_000)
        self.assertAlmostEqual(ag_before.window_7d_effective_left_percent, 10.5, places=1)
        self.assertEqual(ag_before.window_7d_reset_sec, 60)
        self.assertEqual(ag_before.window_30d_budget, 520_000_000)
        self.assertAlmostEqual(ag_before.window_30d_effective_tokens, 157_400_000)
        self.assertGreater(ag_before.window_30d_effective_left_percent, 65.0)

        # Cross Dec 13 06:25 with zero new events: must roll over to 100% cleanly on schedule
        t_after = datetime(2026, 12, 13, 6, 26, 0, tzinfo=timezone.utc).timestamp()
        rep_after = agg.build_report(cfg, time_range="7d", rescan=False, now_ts=t_after)
        ag_after = next(a for a in rep_after.agents if a.agent_id == "antigravity")
        self.assertEqual(ag_after.window_7d_effective_tokens, 0)
        self.assertAlmostEqual(ag_after.window_7d_effective_left_percent, 100.0)
        expected_dec13 = datetime(2026, 12, 13, 6, 25, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(ag_after.window_7d_cycle_start_ts, expected_dec13)

        # Repeated poll in the same cycle must NOT emit duplicate rollover log lines
        agg.build_report(cfg, time_range="7d", rescan=False, now_ts=t_after + 30)
        log_lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(log_lines), 2)
        self.assertIn("last_reset=2026-12-06T06:25:00Z", log_lines[0])
        self.assertIn("last_reset=2026-12-13T06:25:00Z", log_lines[1])
        self.assertIn("cur_cycle_eff=0 | left=100.0%", log_lines[1])

    def test_claude_statusline_live_stale_expired_and_cli_only(self) -> None:
        proj = self.root / ".claude" / "projects" / "C--Users-Test-Demo"
        proj.mkdir(parents=True)
        (proj / "s.jsonl").write_text(
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": "2026-12-08T05:00:00Z",
                    "requestId": "c1",
                    "sessionId": "s1",
                    "cwd": r"C:\Users\Test\Demo",
                    "message": {
                        "model": "claude-opus-5-5",
                        "usage": {"input_tokens": 1000, "cache_read_input_tokens": 9000, "output_tokens": 500},
                    },
                }
            ),
            encoding="utf-8",
        )
        cfg = AppConfig(active_tab="limit", display_mode="limit", time_range="7d", pinned_bar_providers=["claude"])
        now_t0 = datetime(2026, 12, 8, 6, 20, 0, tzinfo=timezone.utc).timestamp()

        # 1. Never had any live reading -> Est. · CLI usage (raw token count, NOT account % left)
        agg0 = UsageAggregator(cache=self.cache, home_dir=self.root, rollover_log_path=self.root / "r.log")
        rep0 = agg0.build_report(cfg, time_range="7d", rescan=True, now_ts=now_t0)
        cc0 = next(a for a in rep0.agents if a.agent_id == "claude")
        self.assertEqual(cc0.window_7d_quota_state, "cli_only")
        self.assertFalse(cc0.has_live_quota)

        tk_root = tk.Tk()
        tk_root.withdraw()
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1200, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        try:
            flyout._report = rep0
            act, pin, run, used = flyout._collect_priority_items()
            all_cc = [it for it in (act + pin + run + used) if it.snap.agent_id == "claude"]
            cc_pro0 = next(it for it in all_cc if it.display_name_override == "Claude Pro")
            cc_proxy0 = next(it for it in all_cc if it.display_name_override == "Claude Code (proxy)")
            self.assertEqual(cc_pro0.metric_top, "\u2013")
            self.assertEqual(cc_pro0.metric_sub, "Not synced")
            self.assertEqual(cc_proxy0.metric_sub, "Local proxy")
            self.assertNotIn("%", cc_proxy0.metric_top)
            self.assertTrue(cc_proxy0.is_muted_value)

            # 2. Keep 1B code path functional (scripts/claude_statusline_sync.py + rate_limits freshness/expiry)
            sync_script = APP_ROOT / "scripts" / "claude_statusline_sync.py"
            status_out = self.root / ".claude" / "usage_monitor_rate_limits.json"
            reset_5h = now_t0 + 49 * 60
            reset_7d = datetime(2026, 12, 11, 6, 0, 0, tzinfo=timezone.utc).timestamp()
            payload = {
                "model": {"display_name": "Opus 5.5"},
                "rate_limits": {
                    "five_hour": {"used_percentage": 15.0, "resets_at": reset_5h},
                    "seven_day": {"used_percentage": 42.0, "resets_at": reset_7d},
                },
            }
            env = dict(os.environ, CLAUDE_RATE_LIMITS_OUT=str(status_out))
            cp = subprocess.run(
                [sys.executable, str(sync_script)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                env=env,
                timeout=15,
            )
            self.assertEqual(cp.returncode, 0)
            self.assertIn("5h 85%", cp.stdout)
            written = json.loads(status_out.read_text(encoding="utf-8"))
            self.assertIn("written_at", written)
            self.assertEqual(written["rate_limits"]["seven_day"]["resets_at"], reset_7d)
            written["written_at"] = now_t0
            status_out.write_text(json.dumps(written), encoding="utf-8")

            # Fresh 1B telemetry recorded on snapshot (even though Claude Pro UI relies on 1C)
            rep_live = agg0.build_report(cfg, time_range="7d", rescan=True, now_ts=now_t0 + 60)
            cc_live = next(a for a in rep_live.agents if a.agent_id == "claude")
            self.assertTrue(cc_live.has_live_quota)
            self.assertEqual(cc_live.window_7d_quota_state, "live")
            self.assertAlmostEqual(cc_live.window_7d_left_percent, 58.0)

            # Stale 1B telemetry drops has_live_quota
            rep_stale = agg0.build_report(cfg, time_range="7d", rescan=False, now_ts=now_t0 + 7 * 3600)
            cc_stale = next(a for a in rep_stale.agents if a.agent_id == "claude")
            self.assertFalse(cc_stale.has_live_quota)
            self.assertEqual(cc_stale.window_5h_quota_state, "cli_only")
            self.assertEqual(cc_stale.window_7d_quota_state, "stale")

            # Expired 1B falls back to cli_only
            rep_exp = agg0.build_report(cfg, time_range="7d", rescan=False, now_ts=reset_7d + 60)
            cc_exp = next(a for a in rep_exp.agents if a.agent_id == "claude")
            self.assertEqual(cc_exp.window_7d_quota_state, "cli_only")

            # Partial payload (only seven_day, no five_hour)
            status_out.write_text(
                json.dumps({"written_at": now_t0, "rate_limits": {"seven_day": {"used_percentage": 42.0, "resets_at": reset_7d}}}),
                encoding="utf-8",
            )
            rep_part = agg0.build_report(cfg, time_range="5h", rescan=True, now_ts=now_t0 + 60)
            cc_part = next(a for a in rep_part.agents if a.agent_id == "claude")
            self.assertEqual(cc_part.window_5h_quota_state, "cli_only")
            self.assertEqual(cc_part.window_7d_quota_state, "live")
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_optional_1c_quota_sync_override_and_auto_reset(self) -> None:
        ag_dir = self.root / ".gemini" / "antigravity" / "brain" / "c1c" / ".system_generated" / "logs"
        ag_dir.mkdir(parents=True)
        anchor_t = datetime(2026, 12, 8, 6, 20, 0, tzinfo=timezone.utc).timestamp()
        reset_t = anchor_t + 1800
        (ag_dir / "transcript.jsonl").write_text(
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-08T06:25:00Z",
                    "step_index": 1,
                    "model": "gemini-4-hydrogen-xhigh",
                    "input_tokens": 3_800_000,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                }
            ),
            encoding="utf-8",
        )
        cfg = AppConfig(
            quota_sync={
                "antigravity": {
                    "5h": {"left_percent": 37.0, "anchored_at": anchor_t, "resets_at": reset_t}
                }
            }
        )
        agg = UsageAggregator(cache=self.cache, home_dir=self.root, rollover_log_path=self.root / "r.log")
        rep1 = agg.build_report(cfg, time_range="5h", rescan=True, now_ts=anchor_t + 600)
        ag1 = next(a for a in rep1.agents if a.agent_id == "antigravity")
        self.assertEqual(ag1.window_5h_quota_state, "synced")
        # 37% minus (3.8M / 38M = 10%) = 27%
        self.assertAlmostEqual(ag1.window_5h_left_percent, 27.0, places=1)
        self.assertEqual(ag1.window_5h_reset_sec, 1200)

        # Past resets_at -> auto-expires back to Est. (100% since events are past 5h block end)
        rep2 = agg.build_report(cfg, time_range="5h", rescan=False, now_ts=reset_t + 6 * 3600)
        ag2 = next(a for a in rep2.agents if a.agent_id == "antigravity")
        self.assertEqual(ag2.window_5h_quota_state, "est")
        self.assertAlmostEqual(ag2.window_5h_effective_left_percent, 100.0)

    def test_config_v2_migration_preserves_user_prefs(self) -> None:
        v1_cfg = {
            "pinned": True,
            "bar_theme": "color",
            "bar_color": "#D6B77E",
            "bar_opacity": 0.7,
            "taskbar_x_offset": 37,
            "time_range": "7d",
            "active_tab": "limit",
            "display_mode": "limit",
            "agent_5h_budgets": {
                "antigravity": 80_000_000,
                "claude": 3_000_000,
                "gemini": 9_000_000,
            },
        }
        p = self.root / "v1_config.json"
        p.write_text(json.dumps(v1_cfg), encoding="utf-8")
        loaded = AppConfig.load(p)
        self.assertEqual(loaded.agent_5h_budgets["antigravity"], 38_000_000)
        self.assertEqual(loaded.agent_5h_budgets["claude"], 12_000_000)
        self.assertEqual(loaded.agent_5h_budgets["gemini"], 9_000_000)
        self.assertIn("antigravity", loaded.quota_reset_schedule)
        self.assertIn("5h_reset_anchor_ts", loaded.quota_reset_schedule["antigravity"])
        self.assertIn("7d_reset_anchor_ts", loaded.quota_reset_schedule["antigravity"])
        self.assertEqual(loaded.bar_color, "#D6B77E")
        self.assertEqual(loaded.taskbar_x_offset, 37)
        self.assertTrue(loaded.pinned)

        # v2 (35M) also migrates to v3 (38M) without losing custom settings
        v2_cfg = dict(v1_cfg, quota_budget_schema_version=2, agent_5h_budgets={"antigravity": 35_000_000, "claude": 12_000_000})
        p2 = self.root / "v2_config.json"
        p2.write_text(json.dumps(v2_cfg), encoding="utf-8")
        loaded2 = AppConfig.load(p2)
        self.assertEqual(loaded2.agent_5h_budgets["antigravity"], 38_000_000)
        self.assertEqual(loaded2.quota_budget_schema_version, 3)

    def test_claude_pro_sync_no_proxy_burn_stale_6h_reset_and_pill(self) -> None:
        proj = self.root / ".claude" / "projects" / "C--Users-Test-Proxy"
        proj.mkdir(parents=True)
        anch = datetime(2026, 12, 8, 6, 0, 0, tzinfo=timezone.utc).timestamp()
        reset_5h = anch + 4 * 3600
        reset_7d = datetime(2026, 12, 11, 6, 0, 0, tzinfo=timezone.utc).timestamp()

        # Huge local Claude Code (proxy) burn AFTER anchored_at: must NEVER reduce Claude Pro!
        (proj / "proxy.jsonl").write_text(
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": "2026-12-08T06:30:00Z",
                    "requestId": "px1",
                    "sessionId": "ps1",
                    "cwd": r"C:\Users\Test\Proxy",
                    "message": {
                        "model": "claude-opus-5-5",
                        "usage": {"input_tokens": 28_000_000, "cache_read_input_tokens": 0, "output_tokens": 0},
                    },
                }
            ),
            encoding="utf-8",
        )
        cfg = AppConfig(
            active_tab="limit",
            display_mode="limit",
            time_range="7d",
            pinned_bar_providers=["claude"],
            quota_sync={
                "claude_pro": {
                    "5h": {"used_percent": 38.0, "left_percent": 62.0, "anchored_at": anch, "resets_at": reset_5h},
                    "7d": {"used_percent": 46.0, "left_percent": 54.0, "anchored_at": anch, "resets_at": reset_7d},
                }
            },
        )
        agg = UsageAggregator(cache=self.cache, home_dir=self.root, rollover_log_path=self.root / "r.log")

        tk_root = tk.Tk()
        tk_root.withdraw()
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1200, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        try:
            # 1. Fresh (2h after anchor): stays 54% (7d) & 62% (5h) despite 28M proxy burn
            rep_2h = agg.build_report(cfg, time_range="7d", rescan=True, now_ts=anch + 2 * 3600)
            cc_2h = next(a for a in rep_2h.agents if a.agent_id == "claude")
            self.assertAlmostEqual(cc_2h.claude_pro_5h_left_percent, 62.0)
            self.assertAlmostEqual(cc_2h.claude_pro_7d_left_percent, 54.0)
            self.assertEqual(cc_2h.claude_pro_7d_state, "synced")
            self.assertEqual(format_bar_slot_display(cc_2h, "limit", "5h")[0], "62%")
            self.assertEqual(format_bar_slot_display(cc_2h, "limit", "7d")[0], "54%")
            self.assertEqual(format_bar_slot_display(cc_2h, "limit", "30d")[0], "\u2013")

            flyout._report = rep_2h
            act, pin, run, used = flyout._collect_priority_items()
            all_cc = [it for it in (act + pin + run + used) if it.snap.agent_id == "claude"]
            pro_2h = next(it for it in all_cc if it.display_name_override == "Claude Pro")
            prx_2h = next(it for it in all_cc if it.display_name_override == "Claude Code (proxy)")
            self.assertEqual(pro_2h.metric_top, "54% left")
            self.assertEqual(pro_2h.metric_sub, "Synced 2h ago")
            self.assertFalse(pro_2h.is_muted_value)
            self.assertEqual(prx_2h.metric_top, "28.0M")
            self.assertEqual(prx_2h.metric_sub, "Local proxy")
            self.assertNotIn("%", prx_2h.metric_top)

            # 2. Stale (>6h -> 7h ago, before Friday 7d reset): shows 54% left / Synced 7h ago (greyed) AND 5h passed resets_at -> Reset · sync again / pill "–"
            rep_7h = agg.build_report(cfg, time_range="7d", rescan=False, now_ts=anch + 7 * 3600)
            cc_7h = next(a for a in rep_7h.agents if a.agent_id == "claude")
            self.assertEqual(cc_7h.claude_pro_7d_state, "stale")
            self.assertEqual(cc_7h.claude_pro_5h_state, "reset")
            self.assertEqual(format_bar_slot_display(cc_7h, "limit", "5h")[0], "\u2013")
            self.assertEqual(format_bar_slot_display(cc_7h, "limit", "7d")[0], "54%")

            flyout._report = rep_7h
            act, pin, run, used = flyout._collect_priority_items()
            pro_7h = next(it for it in (act + pin + run + used) if it.snap.agent_id == "claude" and it.display_name_override == "Claude Pro")
            self.assertEqual(pro_7h.metric_top, "54% left")
            self.assertEqual(pro_7h.metric_sub, "Synced 7h ago")
            self.assertTrue(pro_7h.is_muted_value)

            # Verify 5h view shows "Reset · sync again" & "–" (NEVER fake 100%)
            cfg.time_range = "5h"
            act, pin, run, used = flyout._collect_priority_items()
            pro_5h_rst = next(it for it in (act + pin + run + used) if it.snap.agent_id == "claude" and it.display_name_override == "Claude Pro")
            self.assertEqual(pro_5h_rst.metric_top, "\u2013")
            self.assertEqual(pro_5h_rst.metric_sub, "Reset · sync again")
            self.assertTrue(pro_5h_rst.is_muted_value)

            # 3. Past 7d reset -> pill shows "–", popup shows Reset · sync again
            rep_wk_rst = agg.build_report(cfg, time_range="7d", rescan=False, now_ts=reset_7d + 60)
            cc_wk_rst = next(a for a in rep_wk_rst.agents if a.agent_id == "claude")
            self.assertEqual(cc_wk_rst.claude_pro_7d_state, "reset")
            self.assertEqual(format_bar_slot_display(cc_wk_rst, "limit", "7d")[0], "\u2013")
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_claude_pro_sync_dialog_validation_and_surgical_config_save(self) -> None:
        # 2026-12-08 is a Tuesday; test at 06:30 local
        now_t = datetime(2026, 12, 8, 6, 30, 0).timestamp()

        err, parsed = parse_claude_pro_sync_inputs("38", "7:10 AM", "46", "Fri 6:00 AM", now_ts=now_t)
        self.assertIsNone(err)
        self.assertAlmostEqual(parsed["5h"]["left_percent"], 62.0)
        self.assertAlmostEqual(parsed["7d"]["left_percent"], 54.0)
        self.assertEqual(parsed["5h"]["resets_at"], datetime(2026, 12, 8, 7, 10, 0).timestamp())
        self.assertEqual(parsed["7d"]["resets_at"], datetime(2026, 12, 11, 6, 0, 0).timestamp())

        # Validation errors: out of range % and reset > 5h / > 7d
        self.assertIsNotNone(parse_claude_pro_sync_inputs("-1", "7:10 AM", "", "", now_ts=now_t)[0])
        self.assertIsNotNone(parse_claude_pro_sync_inputs("101", "7:10 AM", "", "", now_ts=now_t)[0])
        self.assertIsNotNone(parse_claude_pro_sync_inputs("abc", "7:10 AM", "", "", now_ts=now_t)[0])
        # "6:00 AM" at 06:30 resolves to tomorrow 06:00 AM (23.5h ahead > 5h!) -> must reject!
        err_sess, _ = parse_claude_pro_sync_inputs("20", "6:00 AM", "", "", now_ts=now_t)
        self.assertIsNotNone(err_sess)
        self.assertIn("5h", err_sess or "")
        # "6h" relative session > 5h and "8d" weekly > 7d -> must reject
        self.assertIsNotNone(parse_claude_pro_sync_inputs("20", "6h", "", "", now_ts=now_t)[0])
        err_wk, _ = parse_claude_pro_sync_inputs("", "", "40", "8d", now_ts=now_t)
        self.assertIsNotNone(err_wk)
        self.assertIn("7d", err_wk or "")
        # Invalid string and empty form
        self.assertIsNotNone(parse_claude_pro_sync_inputs("20", "not-a-time", "", "", now_ts=now_t)[0])
        self.assertIsNotNone(parse_claude_pro_sync_inputs("", "", "", "", now_ts=now_t)[0])

        # Surgical save_quota_sync preserves all unrelated config keys untouched
        cfg_p = self.root / "surgical.json"
        orig_json = {
            "bar_theme": "color",
            "bar_color": "#D6B77E",
            "bar_opacity": 0.7,
            "taskbar_x_offset": 37,
            "custom_note": "keep_me",
        }
        cfg_p.write_text(json.dumps(orig_json, indent=2), encoding="utf-8")
        cfg = AppConfig()
        cfg.save_quota_sync("claude_pro", parsed, path=cfg_p)
        after = json.loads(cfg_p.read_text(encoding="utf-8"))
        self.assertEqual(after["bar_color"], "#D6B77E")
        self.assertEqual(after["taskbar_x_offset"], 37)
        self.assertEqual(after["custom_note"], "keep_me")
        self.assertIn("claude_pro", after["quota_sync"])

    def test_antigravity_5h_session_block_boundary_and_38m_cap(self) -> None:
        ag_dir = self.root / ".gemini" / "antigravity" / "brain" / "b5h" / ".system_generated" / "logs"
        ag_dir.mkdir(parents=True)
        # Block 1: 05:10..06:29 (22.2M eff), Block 2: 06:29..07:10 (10.92M eff)
        rows = [
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T05:10:38Z",
                "step_index": 1,
                "model": "gemini-4-hydrogen-xhigh",
                "input_tokens": 22_200_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T06:29:10Z",
                "step_index": 2,
                "model": "gemini-4-hydrogen-xhigh",
                "input_tokens": 5_000_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T07:05:00Z",
                "step_index": 3,
                "model": "gemini-4-hydrogen-xhigh",
                "input_tokens": 5_920_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
        ]
        (ag_dir / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

        cfg = AppConfig()
        agg = UsageAggregator(cache=self.cache, home_dir=self.root, rollover_log_path=self.root / "r.log")
        t_0710 = datetime(2026, 12, 8, 7, 10, 0, tzinfo=timezone.utc).timestamp()
        rep = agg.build_report(cfg, time_range="5h", rescan=True, now_ts=t_0710)
        ag = next(a for a in rep.agents if a.agent_id == "antigravity")
        # Must exclude Block 1 (22.2M) and count ONLY Block 2 (10.92M) against 38M cap
        self.assertEqual(ag.window_5h_effective_tokens, 10_920_000)
        self.assertEqual(ag.window_5h_budget, 38_000_000)
        self.assertAlmostEqual(ag.window_5h_effective_left_percent, 71.26, places=1)
        # Block starts at the observed reset anchor (06:29:00), not the first event 10s later
        self.assertEqual(ag.window_5h_reset_sec, (4 * 3600 + 19 * 60))

        # Sequential natural 5h block boundary WITHOUT anchor: [06:00, 11:00) -> gap -> new block at 11:05..16:05
        ag_dir2 = self.root / ".gemini" / "antigravity" / "brain" / "b5h_nat" / ".system_generated" / "logs"
        ag_dir2.mkdir(parents=True)
        (ag_dir2 / "transcript.jsonl").write_text(
            "\n".join(
                json.dumps(r)
                for r in [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-09T06:00:00Z",
                        "step_index": 1,
                        "model": "gemini-4-hydrogen-xhigh",
                        "input_tokens": 20_000_000,
                        "cache_read_tokens": 0,
                        "output_tokens": 0,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-09T11:05:00Z",
                        "step_index": 2,
                        "model": "gemini-4-hydrogen-xhigh",
                        "input_tokens": 5_000_000,
                        "cache_read_tokens": 0,
                        "output_tokens": 0,
                    },
                ]
            ),
            encoding="utf-8",
        )
        cfg_no_5h_anchor = AppConfig(quota_reset_schedule={})
        t_1115 = datetime(2026, 12, 9, 11, 15, 0, tzinfo=timezone.utc).timestamp()
        rep_nat = agg.build_report(cfg_no_5h_anchor, time_range="5h", rescan=True, now_ts=t_1115)
        ag_nat = next(a for a in rep_nat.agents if a.agent_id == "antigravity")
        self.assertEqual(ag_nat.window_5h_effective_tokens, 5_000_000)
        self.assertEqual(ag_nat.window_5h_reset_sec, (4 * 3600 + 50 * 60))

        # Idle past block_end (16:06) -> 100% left, no active block
        t_1606 = datetime(2026, 12, 9, 16, 6, 0, tzinfo=timezone.utc).timestamp()
        rep_idle = agg.build_report(cfg_no_5h_anchor, time_range="5h", rescan=False, now_ts=t_1606)
        ag_idle = next(a for a in rep_idle.agents if a.agent_id == "antigravity")
        self.assertEqual(ag_idle.window_5h_effective_tokens, 0)
        self.assertAlmostEqual(ag_idle.window_5h_effective_left_percent, 100.0)
        self.assertIsNone(ag_idle.window_5h_block_end_ts)
        self.assertIsNone(ag_idle.window_5h_reset_sec)

    def test_part_a_antigravity_per_account_gemini_pool_switch_and_manual_sync(self) -> None:
        app_storage = self.root / "AppData" / "Roaming" / "Antigravity" / "app_storage.json"
        app_storage.parent.mkdir(parents=True)
        app_storage.write_text(
            json.dumps({"agy.onboarding.lastLoginUsername": _TEST_PRIMARY_EMAIL}),
            encoding="utf-8",
        )
        acct_email, found = read_antigravity_active_account(home_dir=self.root)
        self.assertTrue(found)
        self.assertEqual(acct_email, _TEST_PRIMARY_EMAIL)

        # Shared conversation transcript containing pre-07:26 Jordan events + >=07:26 Alex Gemini & Claude/GPT events
        ag_dir = self.root / ".gemini" / "antigravity" / "brain" / "shared_conv" / ".system_generated" / "logs"
        ag_dir.mkdir(parents=True)
        rows = [
            # Jordan (pre-07:26) -> must NEVER mix into Alex
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T06:40:00Z",
                "step_index": 1,
                "model": "gemini-4-hydrogen-xhigh",
                "input_tokens": 30_000_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
            # Alex (>=07:26) Gemini 7.22M -> 7.22/16.4 = 44% used -> 56% left
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T07:45:00Z",
                "step_index": 2,
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 7_220_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
            # Alex Claude/GPT event -> goes to Claude/GPT pool, NOT Gemini total
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T07:50:00Z",
                "step_index": 3,
                "model": "claude-opus-5-5",
                "input_tokens": 2_000_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
        ]
        (ag_dir / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

        t_0803 = datetime(2026, 12, 8, 8, 3, 0, tzinfo=timezone.utc).timestamp()
        cfg = AppConfig(antigravity_accounts=_sample_antigravity_accounts(), quota_sync={})
        agg = UsageAggregator(
            cache=self.cache,
            home_dir=self.root,
            rollover_log_path=self.root / "r.log",
            persist_accounts=False,
        )
        rep = agg.build_report(cfg, time_range="5h", rescan=True, now_ts=t_0803)
        ag = next(a for a in rep.agents if a.agent_id == "antigravity")
        self.assertEqual(ag.active_account_id, _TEST_PRIMARY_EMAIL)
        self.assertEqual(ag.active_account_label, "Alex")
        self.assertEqual(ag.window_5h_budget, _TEST_PRIMARY_5H_BUDGET)
        self.assertEqual(ag.window_5h_effective_tokens, 7_220_000)
        self.assertAlmostEqual(ag.window_5h_effective_left_percent, 56.0, places=0)
        # 5h reset at 12:26 -> 4h 23m = 15780s
        self.assertEqual(ag.window_5h_reset_sec, 4 * 3600 + 23 * 60)
        # Q1=B: 7d counts >=07:26 Alex Gemini only against Alex's calibrated 62M weekly budget
        self.assertEqual(ag.window_7d_effective_tokens, 7_220_000)
        self.assertEqual(ag.window_7d_budget, 62_000_000)
        # Claude/GPT pool tracked separately
        self.assertLess(ag.antigravity_claude_5h_left_percent, 90.0)

        # Manual "Sync Antigravity..." subtracts local Gemini burn after anchor
        cfg.quota_sync[f"antigravity::{_TEST_PRIMARY_EMAIL}"] = {
            "5h": {"used_percent": 40.0, "left_percent": 60.0, "anchored_at": t_0803, "resets_at": _TEST_PRIMARY_5H_ANCHOR_TS + 5 * 3600}
        }
        rows.append(
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T08:10:00Z",
                "step_index": 4,
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 1_640_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            }
        )
        (ag_dir / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        rep_synced = agg.build_report(cfg, time_range="5h", rescan=True, now_ts=t_0803 + 600)
        ag_synced = next(a for a in rep_synced.agents if a.agent_id == "antigravity")
        self.assertEqual(ag_synced.window_5h_quota_state, "synced")
        # 60% - (1.64M / 16.4M = 10%) = 50%
        self.assertAlmostEqual(ag_synced.window_5h_left_percent, 50.0, places=1)

        # Switch to a new account Alice -> fresh anchor set (never reuses Alex anchors) & defaults to local-part "alice"
        app_storage.write_text(
            json.dumps({"agy.onboarding.lastLoginUsername": "alice@example.com"}),
            encoding="utf-8",
        )
        t_0900 = datetime(2026, 12, 8, 9, 0, 0, tzinfo=timezone.utc).timestamp()
        rep_alice = agg.build_report(cfg, time_range="5h", rescan=True, now_ts=t_0900)
        ag_alice = next(a for a in rep_alice.agents if a.agent_id == "antigravity")
        self.assertEqual(ag_alice.active_account_label, "alice")
        self.assertEqual(ag_alice.window_5h_budget, 38_000_000)
        self.assertIsNone(cfg.antigravity_accounts["alice@example.com"]["5h_reset_anchor_ts"])
        self.assertIsNone(cfg.antigravity_accounts["alice@example.com"]["7d_reset_anchor_ts"])
        self.assertEqual(ag_alice.window_5h_effective_tokens, 0)

        # Unknown account (signed out / missing email) -> "account_unknown" ("–"), never confident %
        app_storage.write_text(json.dumps({}), encoding="utf-8")
        rep_unk = agg.build_report(cfg, time_range="5h", rescan=True, now_ts=t_0900 + 60)
        ag_unk = next(a for a in rep_unk.agents if a.agent_id == "antigravity")
        self.assertEqual(ag_unk.window_5h_quota_state, "account_unknown")
        self.assertEqual(ag_unk.window_7d_quota_state, "account_unknown")
        self.assertEqual(format_bar_slot_display(ag_unk, "limit", "5h")[0], "\u2013")

    def test_part_a_claude_pro_sync_hint_after_3h(self) -> None:
        anch = datetime(2026, 12, 8, 6, 0, 0, tzinfo=timezone.utc).timestamp()
        cfg = AppConfig(
            quota_sync={
                "claude_pro": {
                    "5h": {"used_percent": 38.0, "left_percent": 62.0, "anchored_at": anch, "resets_at": anch + 5 * 3600}
                }
            }
        )
        agg = UsageAggregator(cache=self.cache, home_dir=self.root, rollover_log_path=self.root / "r.log")
        rep_2h = agg.build_report(cfg, time_range="5h", rescan=True, now_ts=anch + 2 * 3600)
        cc_2h = next(a for a in rep_2h.agents if a.agent_id == "claude")
        self.assertFalse(cc_2h.claude_pro_5h_sync_hint)

        rep_3h = agg.build_report(cfg, time_range="5h", rescan=False, now_ts=anch + 3 * 3600 + 10)
        cc_3h = next(a for a in rep_3h.agents if a.agent_id == "claude")
        self.assertTrue(cc_3h.claude_pro_5h_sync_hint)

    def test_part_b_multi_account_inactive_post_reset_pool_and_pacing(self) -> None:
        app_storage = self.root / "AppData" / "Roaming" / "Antigravity" / "app_storage.json"
        app_storage.parent.mkdir(parents=True)
        app_storage.write_text(
            json.dumps({"agy.onboarding.lastLoginUsername": _TEST_PRIMARY_EMAIL}),
            encoding="utf-8",
        )
        ag_dir = self.root / ".gemini" / "antigravity" / "brain" / "partb" / ".system_generated" / "logs"
        ag_dir.mkdir(parents=True)
        rows = [
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T06:40:00Z",
                "step_index": 1,
                "model": "gemini-4-hydrogen-xhigh",
                "input_tokens": 19_000_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T07:50:00Z",
                "step_index": 2,
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 7_220_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
        ]
        (ag_dir / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

        anch_cp = datetime(2026, 12, 8, 6, 0, 0, tzinfo=timezone.utc).timestamp()
        cfg = AppConfig(
            enabled_providers=["claude", "antigravity", "codex", "ollama", "openwebui"],
            antigravity_accounts=_sample_antigravity_accounts(),
            claude_pro_accounts={
                "primary": {"display_name": "Claude Personal", "short_label": "CL1", "color": "#D97757", "is_primary": True},
                "work": {"display_name": "Claude Work", "short_label": "CL2", "color": "#FB923C", "is_primary": False},
            },
            quota_sync={
                "claude_pro": {"5h": {"used_percent": 30.0, "left_percent": 70.0, "anchored_at": anch_cp, "resets_at": anch_cp + 4 * 3600}},
                "claude_pro::work": {"5h": {"used_percent": 50.0, "left_percent": 50.0, "anchored_at": anch_cp, "resets_at": anch_cp + 2 * 3600}},
            },
            ag_usage_pool={"enabled": True, "accounts": [], "show_in_pill": True},
            provider_prefs={"antigravity::jordan": {"display_name": "Jordan Custom", "short_label": "AG2"}},
        )

        # At 09:30 -> Jordan 5h reset is 11:29 (not passed yet -> "seen 2h ago"), Claude Work 5h reset is 08:00 (passed -> "Reset · sync again")
        t_0930 = datetime(2026, 12, 8, 9, 30, 0, tzinfo=timezone.utc).timestamp()
        agg = UsageAggregator(cache=self.cache, home_dir=self.root, rollover_log_path=self.root / "r.log", persist_accounts=False)
        rep = agg.build_report(cfg, time_range="5h", rescan=True, now_ts=t_0930)

        row_keys = [r.row_key for r in rep.account_rows]
        self.assertIn(f"antigravity::{_TEST_PRIMARY_EMAIL}", row_keys)
        self.assertIn("antigravity::jordan", row_keys)
        self.assertIn("antigravity::pool_all", row_keys)
        self.assertIn("claude_pro::primary", row_keys)
        self.assertIn("claude_pro::work", row_keys)
        self.assertIn("codex::default", row_keys)
        # B1: Ollama, OpenWebUI, and proxy must NEVER be in multi-account rows
        for rk in row_keys:
            self.assertNotIn("ollama", rk)
            self.assertNotIn("openwebui", rk)
            self.assertNotIn("proxy", rk)

        by_key = {r.row_key: r for r in rep.account_rows}
        alex_row = by_key[f"antigravity::{_TEST_PRIMARY_EMAIL}"]
        jor_row = by_key["antigravity::jordan"]
        cp_work = by_key["claude_pro::work"]
        pool_row = by_key["antigravity::pool_all"]

        self.assertEqual(alex_row.short_label, "AG1")
        self.assertTrue(alex_row.is_active_account)
        self.assertFalse(jor_row.is_active_account)
        self.assertEqual(jor_row.display_name, "Jordan Custom")
        self.assertEqual(jor_row.w5h.state, "inactive")
        self.assertIn("seen", jor_row.w5h.reset_display)
        cp_prim = by_key["claude_pro::primary"]
        self.assertTrue(cp_prim.status_word.startswith("Synced "))
        self.assertNotEqual(cp_prim.status_word, "Connected")
        self.assertEqual(cp_work.short_label, "CL2")
        self.assertEqual(cp_work.w5h.state, "reset")
        self.assertEqual(cp_work.w5h.reset_display, "Reset · sync again")

        # B5 Usage Pool uses summed used / summed caps across unequal budgets (not naive avg of %)
        self.assertIsNotNone(rep.usage_pool)
        self.assertTrue(rep.usage_pool.enabled)
        self.assertEqual(pool_row.short_label, "ALL")
        self.assertEqual(pool_row.display_name, "Antigravity Pool")
        self.assertAlmostEqual(rep.usage_pool.combined_5h_used_percent or 0.0, 48.2, places=1)
        self.assertEqual(pool_row.w5h.best_room_label, rep.usage_pool.best_5h_account_name)
        self.assertEqual(pool_row.w7d.best_room_label, rep.usage_pool.best_7d_account_name)

        # At 12:30 -> Jordan 5h reset (11:29) passed -> "Reset · likely 100%"
        t_1230 = datetime(2026, 12, 8, 12, 30, 0, tzinfo=timezone.utc).timestamp()
        rep_1230 = agg.build_report(cfg, time_range="5h", rescan=False, now_ts=t_1230)
        jor_1230 = next(r for r in rep_1230.account_rows if r.row_key == "antigravity::jordan")
        self.assertEqual(jor_1230.w5h.state, "reset")
        self.assertEqual(jor_1230.w5h.reset_display, "Reset · likely 100%")

        # Pacing helpers
        ef, pd, plo, phi = compute_pacing(50.0, t_0930 - 3600, t_0930 + 4 * 3600, 5 * 3600, t_0930)
        self.assertAlmostEqual(ef or 0.0, 0.2, places=2)
        self.assertAlmostEqual(pd or 0.0, 30.0, places=1)
        self.assertIsNotNone(plo)
        self.assertEqual(classify_dot_color(40.0, "est", 1.0, 50.0), "green")
        self.assertEqual(classify_dot_color(70.0, "est", 1.0, 80.0), "amber")
        self.assertEqual(classify_dot_color(90.0, "est", 10.0, 110.0), "red")
        self.assertEqual(classify_dot_color(10.0, "stale", 0.0, 20.0), "grey")
        self.assertIn("in 25m", format_reset_with_clock(25 * 60, t_0930 + 25 * 60, t_0930))
        self.assertIn("pace", format_pace_badge(14.0))
        self.assertIn("Projected", format_projection_text(plo, phi))
        self.assertIsNotNone(compute_week_vs_usual(60_000_000, 0.5, [100_000_000]))

    def test_part_c_fixed_width_pill_modes_dots_ring_compact_and_floating(self) -> None:
        from models import AccountQuotaRow, WindowQuotaState

        rows = [
            AccountQuotaRow(
                row_key="antigravity::alex@example.com",
                provider="antigravity",
                account_id="alex@example.com",
                display_name="Antigravity · Alex",
                short_label="AG1",
                accent_color="#5B9CF6",
                is_active_account=True,
                is_working=True,
                status_word="Connected",
                w5h=WindowQuotaState("5h", used_percent=44.2, left_percent=55.8, reset_sec=15780, pace_delta_pct=18.0, dot_color="amber", state="est"),
                w7d=WindowQuotaState("7d", used_percent=13.4, left_percent=86.6, reset_sec=421200, pace_delta_pct=-4.0, dot_color="green", state="est"),
            ),
            AccountQuotaRow(
                row_key="claude_pro::primary",
                provider="claude_pro",
                account_id="primary",
                display_name="Claude Pro",
                short_label="CL1",
                accent_color="#D97757",
                is_active_account=True,
                is_working=False,
                status_word="Connected",
                w5h=WindowQuotaState("5h", used_percent=88.0, left_percent=12.0, reset_sec=3600, pace_delta_pct=30.0, dot_color="red", state="synced"),
                w7d=WindowQuotaState("7d", used_percent=46.0, left_percent=54.0, reset_sec=259200, pace_delta_pct=2.0, dot_color="green", state="synced"),
            ),
            AccountQuotaRow(
                row_key="antigravity::jordan",
                provider="antigravity",
                account_id="jordan",
                display_name="Antigravity · Jordan",
                short_label="AG2",
                accent_color="#60A5FA",
                is_active_account=False,
                is_working=False,
                status_word="Connected",
                w5h=WindowQuotaState("5h", used_percent=20.0, left_percent=80.0, state="inactive", dot_color="grey"),
                w7d=WindowQuotaState("7d", used_percent=30.0, left_percent=70.0, state="inactive", dot_color="grey"),
            ),
        ]
        rep = AggregatedReport(
            time_range="5h",
            generated_at=1000.0,
            scan_duration_ms=1.0,
            agents=[
                AgentSnapshot("ollama", "Ollama", "OL", "#F97316", "Active", is_active=True, today_tokens=50000),
                AgentSnapshot("openwebui", "OpenWebUI", "OW", "#06B6D4", "Active", is_active=True, today_tokens=90000),
            ],
            account_rows=rows,
        )

        # C1 Fixed width invariant across 0, 1, 2, 3+ slots; C2 never shows Ollama/OpenWebUI or token strings
        cfg = AppConfig(bar_theme="color", bar_color="#D6B77E", bar_opacity=0.7, pill_size="default")
        w0, _ = render_taskbar_pill_v2(AggregatedReport("5h", 1.0, 1.0), cfg)
        w3, hits = render_taskbar_pill_v2(rep, cfg)
        self.assertEqual(w0[0].size if isinstance(w0, tuple) else w0.size, w3.size)
        self.assertEqual(w3.size, compute_fixed_bar_width(cfg))
        self.assertEqual(len(hits), 3)
        selected = select_pill_slots(rep, cfg)
        self.assertFalse(any(r.provider in ("ollama", "openwebui") for r in selected))

        # C3 % used vs % left, tiny 5H/W labels, decimals
        self.assertEqual(format_pill_slot_lines(rows[0], cfg)[:2], ("5H 44%", "W 13%"))
        cfg.pill_unit = "left"
        cfg.pill_decimals = True
        self.assertEqual(format_pill_slot_lines(rows[0], cfg)[:2], ("5H 55.8%", "W 86.6%"))
        cfg.pill_unit = "used"
        cfg.pill_decimals = False
        cfg.pill_show_tiny_labels = False
        self.assertEqual(format_pill_slot_lines(rows[0], cfg)[:2], ("44%", "13%"))
        cfg.pill_show_tiny_labels = True

        # C5 All 5 readout modes + per-provider override
        for mode, exp0 in [
            ("5h", "AG1"),
            ("5h_pace", "5H 44%"),
            ("5h_time", "5H 44%"),
            ("weekly", "AG1"),
            ("5h_weekly", "5H 44%"),
        ]:
            cfg.pill_readout_mode = mode
            self.assertEqual(format_pill_slot_lines(rows[0], cfg)[0], exp0)
        rows[0].pill_mode = "5h_time"
        cfg.pill_readout_mode = "5h_weekly"
        self.assertEqual(format_pill_slot_lines(rows[0], cfg)[1], "4h23")
        rows[0].pill_mode = "global"

        # C6 Ultra-compact (icon & dot, most pertinent picks Claude Pro at 88% used)
        cfg.pill_ultra_compact = True
        cfg.pill_compact_scope = "most_pertinent"
        pert = select_pill_slots(rep, cfg)
        self.assertEqual([r.row_key for r in pert], ["claude_pro::primary"])
        cfg.pill_compact_style = "dot"
        img_uc, hits_uc = render_taskbar_pill_v2(rep, cfg)
        self.assertEqual(img_uc.size, compute_fixed_bar_width(cfg))
        self.assertEqual(len(hits_uc), 1)
        cfg.pill_ultra_compact = False

        # C7 Blend style & sizes
        for sz in ("default", "large", "larger", "max"):
            cfg.pill_size = sz
            cfg.pill_style = "blend"
            im_sz, _ = render_taskbar_pill_v2(rep, cfg)
            self.assertEqual(im_sz.size, compute_fixed_bar_width(cfg))

        # C8 Floating readout fallback when taskbar is unavailable
        fx, fy, fw, fh, is_flt = compute_dock_geometry_ex(
            bar_w=272, x_offset=0, bar_h=36, allow_floating_fallback=True, tray_visible_override=False
        )
        self.assertTrue(is_flt)
        self.assertEqual((fw, fh), (272, 36))

        # C9 Click same slot twice toggles open -> close
        tk_root = tk.Tk()
        tk_root.withdraw()
        flyout = MonitorFlyout(
            root=tk_root,
            config=AppConfig(),
            get_anchor_rect=lambda: (1200, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        try:
            flyout.update_report(rep)
            self.assertFalse(flyout.is_visible())
            flyout.toggle_for_slot("claude_pro::primary")
            self.assertTrue(flyout.is_visible())
            flyout.toggle_for_slot("claude_pro::primary")
            self.assertFalse(flyout.is_visible())
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_part_d_limit_cards_elapsed_tick_overview_model_shares_and_drag(self) -> None:
        from models import AccountQuotaRow, WindowQuotaState
        from ui import format_limit_card_metrics

        # D1: elapsed tick renders distinct vertical tick column on bar
        bar_im = render_pill_progress(56.0, width=200, height=8, elapsed_frac=0.50, fill_used=True)
        self.assertEqual(bar_im.size, (200, 8))
        px = bar_im.load()
        tick_cols = [px[100, y] for y in range(8)]
        plain_cols = [px[150, y] for y in range(8)]
        self.assertNotEqual(tick_cols, plain_cols)

        t_now = datetime(2026, 12, 8, 8, 3, 0, tzinfo=timezone.utc).timestamp()
        row_ag = AccountQuotaRow(
            row_key="antigravity::alex@example.com",
            provider="antigravity",
            account_id="alex@example.com",
            display_name="Antigravity · Alex",
            short_label="AG1",
            accent_color="#5B9CF6",
            pool_kind="gemini",
            is_active_account=True,
            is_working=True,
            status_word="Connected",
            w5h=WindowQuotaState(
                "5h", used_percent=44.0, left_percent=56.0, reset_sec=15780, resets_at=t_now + 15780,
                elapsed_frac=0.123, pace_delta_pct=31.7, projected_low_pct=85.0, projected_high_pct=112.0,
                reset_display="in 4h 23m · 12:26 pm", dot_color="red", state="est",
            ),
            w7d=WindowQuotaState(
                "7d", used_percent=13.0, left_percent=87.0, reset_sec=421200, resets_at=t_now + 421200,
                elapsed_frac=0.30, pace_delta_pct=-17.0, projected_low_pct=38.0, projected_high_pct=48.0,
                week_vs_usual_pct=-12.0, reset_display="in 4d 21h · Sun 5:03 am", dot_color="green", state="est",
            ),
            model_shares=[("Gemini 4 Neon XHigh", 64.0, 4_620_000), ("Gemini 4 Hydrogen XHigh", 36.0, 2_600_000)],
        )
        row_cx_unk = AccountQuotaRow(
            row_key="codex::default",
            provider="codex",
            account_id="default",
            display_name="Codex",
            short_label="CX1",
            accent_color="#34D399",
            status_word="Not signed in",
            w5h=WindowQuotaState("5h", state="unsynced"),
            w7d=WindowQuotaState("7d", state="unsynced"),
            unconfigured_fix="Run codex once to create ~/.codex/sessions logs",
        )
        rep = AggregatedReport(
            time_range="5h",
            generated_at=t_now,
            scan_duration_ms=1.0,
            agents=[AgentSnapshot("claude", "Claude Code", "CC", "#D97757", "Active", window_5h_tokens=28_000_000)],
            account_rows=[row_ag, row_cx_unk],
        )
        cfg = AppConfig(active_tab="limit", display_mode="limit", time_range="5h", pill_unit="used")
        fmt5 = format_limit_card_metrics(row_ag, row_ag.w5h, cfg)
        self.assertEqual(fmt5["headline"], "44% used")
        self.assertIn("+32% pace", fmt5["pace"])
        self.assertIn("Projected 85\u2013100%+", fmt5["projection"])
        self.assertEqual(fmt5["week_vs_usual"], "Week vs usual: \u221212%")
        self.assertEqual(fmt5["reset"], "in 4h 23m · 12:26 pm")

        tk_root = tk.Tk()
        tk_root.withdraw()
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        try:
            # Limit tab renders cards + model shares + proxy row
            flyout.update_report(rep)
            flyout._render_body()

            def _collect_texts(w: tk.Misc) -> list[str]:
                out: list[str] = []
                for ch in w.winfo_children():
                    if isinstance(ch, tk.Label):
                        txt = str(ch.cget("text") or "")
                        if txt:
                            out.append(txt)
                    out.extend(_collect_texts(ch))
                return out

            lim_texts = " | ".join(_collect_texts(flyout.body_frame))
            self.assertIn("44% used", lim_texts)
            self.assertIn("Models:", lim_texts)
            self.assertIn("Claude Code", lim_texts)

            # D2 Overview tab shows compact 5h + 7d bars AND unconfigured fix
            cfg.active_tab = "priority"
            flyout._render_body()
            ov_texts = " | ".join(_collect_texts(flyout.body_frame))
            self.assertIn("Quota Accounts", ov_texts)
            self.assertIn("Setup Needed", ov_texts)
            self.assertIn("Run codex once", ov_texts)

            # C9 optional draggable pinned popup vs default right-edge anchor
            flyout._reposition()
            x_anchored = int(flyout.win.geometry().split("+")[1])
            cfg.pinned = True
            cfg.popup_draggable = True
            cfg.popup_drag_pos = [320, 180]
            flyout._reposition()
            x_dragged = int(flyout.win.geometry().split("+")[1])
            self.assertEqual(x_dragged, 320)
            self.assertNotEqual(x_anchored, x_dragged)
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_part_e_notifications_dedup_settings_pages_and_redacted_report(self) -> None:
        from models import AccountQuotaRow, WindowQuotaState
        from notifications import NotificationEngine
        from settings_ui import build_agent_diagnostic_report

        sent: list[tuple[str, str]] = []
        eng = NotificationEngine()
        t_r = 1796750000.0
        row = AccountQuotaRow(
            row_key="antigravity::alex@example.com",
            provider="antigravity",
            account_id="alex@example.com",
            display_name="Antigravity · Alex",
            short_label="AG1",
            accent_color="#5B9CF6",
            status_word="Connected",
            w5h=WindowQuotaState("5h", used_percent=74.0, left_percent=26.0, resets_at=t_r, state="est"),
            w7d=WindowQuotaState(
                "7d", used_percent=12.0, left_percent=88.0, resets_at=t_r + 86400,
                elapsed_frac=0.82, projected_low_pct=14.0, projected_high_pct=20.0, state="est",
            ),
            allowance_shrank=True,
            error="Failed with Bearer secret_tok_999 for alex@example.com api_key=AIzaDummy123456",
        )
        rep = AggregatedReport("5h", generated_at=t_r - 1000, scan_duration_ms=1.0, account_rows=[row])
        cfg = AppConfig(
            notifications_enabled=True,
            notify_levels=[50, 70, 80, 90, 95],
            notify_every_10pct=True,
            notify_on_reset=True,
            notify_weekly_unused=True,
            notify_allowance_shrank=True,
        )

        # First eval: fires 50%, 70%, 10/20/30/40/60%, weekly unused, allowance shrank
        fired1 = eng.evaluate(rep, cfg, t_r - 1000, sent.append)
        self.assertGreaterEqual(len(fired1), 5)
        self.assertTrue(any("mostly unused" in b for _, b in fired1))
        self.assertTrue(any("shrank" in b.lower() for _, b in fired1))

        # Second eval in SAME window: zero duplicate alerts
        fired2 = eng.evaluate(rep, cfg, t_r - 900, sent.append)
        self.assertEqual(fired2, [])

        # New reset window advances resets_at -> fires reset AND new window threshold cleanly
        row.w5h.resets_at = t_r + 5 * 3600
        fired3 = eng.evaluate(rep, cfg, t_r + 60, sent.append)
        self.assertTrue(any("reset" in b.lower() for _, b in fired3))

        # Test toast
        tt, tb = eng.send_test(sent.append)
        self.assertEqual(tt, "AI Usage Monitor")
        self.assertIn("Test notification", tb)

        # E4 Diagnostic report redacts emails, tokens, and API keys while keeping display name & states
        diag = build_agent_diagnostic_report(rep, cfg)
        self.assertNotIn("alex@example.com", diag)
        self.assertNotIn("secret_tok_999", diag)
        self.assertNotIn("AIzaDummy123456", diag)
        self.assertIn("Alex", diag)
        self.assertIn("Connected", diag)

        # E1-E4 All 5 Settings pages construct cleanly without errors
        tk_root = tk.Tk()
        tk_root.withdraw()
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
            on_send_test_notification=lambda: eng.send_test(sent.append),
        )
        try:
            flyout.update_report(rep)
            flyout._settings_open = True
            flyout._init_settings_vars()
            for tab in ("providers", "pill", "alerts", "order", "about"):
                flyout._switch_settings_tab(tab)
                flyout.win.update_idletasks()
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_prebuild_fixes_pool_week_vs_usual_claude_status_and_quit_placement(self) -> None:
        from models import AccountQuotaRow, WindowQuotaState

        app_storage = self.root / "AppData" / "Roaming" / "Antigravity" / "app_storage.json"
        app_storage.parent.mkdir(parents=True)
        app_storage.write_text(
            json.dumps({"agy.onboarding.lastLoginUsername": _TEST_PRIMARY_EMAIL}),
            encoding="utf-8",
        )
        ag_dir = self.root / ".gemini" / "antigravity" / "brain" / "fixes" / ".system_generated" / "logs"
        ag_dir.mkdir(parents=True)

        # Previous cycle week: Nov 29 05:03 -> Dec 6 05:03; current cycle started Dec 6 05:03.
        # Put prior-week event on Dec 1 for Jordan (or partial-week test) and Dec 8 current-week events.
        rows = [
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-01T10:00:00Z",
                "step_index": 1,
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 20_000_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-07T08:00:00Z",
                "step_index": 2,
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 60_000_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-08T08:00:00Z",
                "step_index": 3,
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 8_200_000,
                "cache_read_tokens": 0,
                "output_tokens": 0,
            },
        ]
        (ag_dir / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

        t_0900 = datetime(2026, 12, 8, 9, 0, 0, tzinfo=timezone.utc).timestamp()
        agg = UsageAggregator(cache=self.cache, home_dir=self.root, rollover_log_path=self.root / "r_fix.log", persist_accounts=False)

        # 1. Alex is new (active_intervals starts Dec 8 07:26) -> week_vs_usual_pct must be None,
        #    Claude Pro with no sync shows "Not synced", and synced shows "Synced Xm ago".
        cfg_new = AppConfig(
            enabled_providers=["antigravity", "claude"],
            antigravity_accounts=_sample_antigravity_accounts(),
            claude_pro_accounts={
                "primary": {"display_name": "Claude Personal", "short_label": "CL1"},
                "work": {"display_name": "Claude Work", "short_label": "CL2"},
            },
            quota_sync={
                "claude_pro": {"5h": {"used_percent": 30.0, "left_percent": 70.0, "anchored_at": t_0900 - 1500, "resets_at": t_0900 + 3600}},
            },
            ag_usage_pool={"enabled": True, "accounts": [], "show_in_pill": True},
        )
        rep_new = agg.build_report(cfg_new, time_range="7d", rescan=True, now_ts=t_0900)
        by_key = {r.row_key: r for r in rep_new.account_rows}

        alex_r = by_key[f"antigravity::{_TEST_PRIMARY_EMAIL}"]
        self.assertIsNone(alex_r.w7d.week_vs_usual_pct)
        self.assertEqual(by_key["claude_pro::primary"].status_word, "Synced 25m ago")
        self.assertEqual(by_key["claude_pro::work"].status_word, "Not synced")

        # 5h: Alex used 8.2M / 16.4M (8.2M room left), Jordan 0 / 38.0M (38.0M room left) -> Jordan best 5h
        # 7d: Alex used 8.2M / 62M (53.8M room left), Jordan 60M / 120M (60M room left) -> Jordan best 7d
        pool = by_key["antigravity::pool_all"]
        self.assertEqual(pool.display_name, "Antigravity Pool")
        self.assertEqual(pool.w5h.best_room_label, "Jordan")
        self.assertEqual(pool.w7d.best_room_label, "Jordan")
        expected_5h_pct = round((8_200_000 / (16_400_000 + 38_000_000)) * 100.0, 1)
        self.assertAlmostEqual(pool.w5h.used_percent or 0.0, expected_5h_pct, places=1)
        expected_7d_pct = round(((8_200_000 + 60_000_000) / (62_000_000 + 120_000_000)) * 100.0, 1)
        self.assertAlmostEqual(pool.w7d.used_percent or 0.0, expected_7d_pct, places=1)

        # 2. Partial previous week (started Dec 2, after w_lo Nov 29 05:03) still hides Week vs usual;
        #    full previous week (started Nov 28, <= w_lo Nov 29 05:03) populates Week vs usual.
        accts_partial = _sample_antigravity_accounts()
        accts_partial[_TEST_PRIMARY_EMAIL]["intervals"] = [
            [datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc).timestamp(), None]
        ]
        cfg_partial = AppConfig(enabled_providers=["antigravity"], antigravity_accounts=accts_partial)
        rep_partial = agg.build_report(cfg_partial, time_range="7d", rescan=False, now_ts=t_0900)
        alex_partial = next(r for r in rep_partial.account_rows if r.account_id == _TEST_PRIMARY_EMAIL)
        self.assertIsNone(alex_partial.w7d.week_vs_usual_pct)

        accts_full = _sample_antigravity_accounts()
        accts_full[_TEST_PRIMARY_EMAIL]["intervals"] = [
            [datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc).timestamp(), None]
        ]
        cfg_full = AppConfig(enabled_providers=["antigravity"], antigravity_accounts=accts_full)
        rep_full = agg.build_report(cfg_full, time_range="7d", rescan=False, now_ts=t_0900)
        alex_full = next(r for r in rep_full.account_rows if r.account_id == _TEST_PRIMARY_EMAIL)
        self.assertIsNotNone(alex_full.w7d.week_vs_usual_pct)

        # 4. Quit removed from Settings footer (Next to Done) and placed on About page & '...' menu
        def _canvas_texts(widget: tk.Widget) -> list[str]:
            found: list[str] = []
            act = getattr(widget, "_action_text", "")
            if act:
                found.append(str(act))
            if isinstance(widget, tk.Canvas):
                for item in widget.find_all():
                    if widget.type(item) == "text":
                        t = str(widget.itemcget(item, "text"))
                        if t:
                            found.append(t)
            elif isinstance(widget, tk.Label):
                t = str(widget.cget("text"))
                if t:
                    found.append(t)
            for ch in widget.winfo_children():
                found.extend(_canvas_texts(ch))
            return found

        tk_root = tk.Tk()
        tk_root.withdraw()
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg_new,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        try:
            flyout.update_report(rep_new)
            flyout._settings_open = True
            flyout._init_settings_vars()
            flyout._switch_settings_tab("providers")
            flyout.win.update_idletasks()
            prov_texts = _canvas_texts(flyout.body_frame)
            self.assertIn("Done", prov_texts)
            self.assertNotIn("Quit", prov_texts)

            flyout._switch_settings_tab("about")
            flyout.win.update_idletasks()
            about_texts = _canvas_texts(flyout.body_frame)
            self.assertIn("Quit", about_texts)
            self.assertNotIn("Quit Headroom", about_texts)
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_sync_dialog_buttons_survive_refresh_and_ux_fixes(self) -> None:
        from collectors.antigravity import parse_antigravity_transcript
        from config import parse_claude_pro_sync_inputs
        from models import AccountQuotaRow, WindowQuotaState

        # 1. CHECKPOINT rows with tokens are parsed alongside PLANNER_RESPONSE
        tr = self.root / "cp_transcript.jsonl"
        tr.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-12-08T12:34:00Z",
                            "step_index": 1,
                            "model": "gemini-4-neon-xhigh",
                            "input_tokens": 1000,
                            "cache_read_tokens": 200,
                            "output_tokens": 50,
                        }
                    ),
                    json.dumps(
                        {
                            "type": "CHECKPOINT",
                            "created_at": "2026-12-08T12:34:08Z",
                            "step_index": 2,
                            "input_tokens": 3300,
                            "cache_read_tokens": 530090,
                            "output_tokens": 3858,
                        }
                    ),
                ]
            ),
            encoding="utf-8",
        )
        evs = parse_antigravity_transcript(tr)
        self.assertEqual(len(evs), 2)

        # 2. Pasted reset strings ("Resets 7:10 AM", "Resets Fri 6:00 AM", "4 hr 10 min") parse cleanly
        now_t = datetime(2026, 12, 8, 6, 0, 0).timestamp()
        err1, parsed1 = parse_claude_pro_sync_inputs("38%", "Resets 7:10 AM", "46%", "Resets Fri 6:00 AM", now_ts=now_t)
        self.assertIsNone(err1)
        self.assertAlmostEqual(parsed1["5h"]["used_percent"], 38.0)
        self.assertIn("resets_at", parsed1["5h"])
        self.assertIn("resets_at", parsed1["7d"])

        err2, parsed2 = parse_claude_pro_sync_inputs("15", "4 hr 10 min", "", "", now_ts=now_t)
        self.assertIsNone(err2)
        self.assertAlmostEqual(parsed2["5h"]["resets_at"] - now_t, 4 * 3600 + 10 * 60, delta=2.0)

        # 3. Open Sync Claude Pro dialog, trigger background update_report() (_clear_body -> _photos.clear()),
        #    and verify Save Sync & Cancel buttons retain their PhotoImage references and images.
        cp_unsynced = AccountQuotaRow(
            row_key="claude_pro::primary",
            provider="claude_pro",
            account_id="primary",
            display_name="Claude Pro",
            short_label="CL1",
            accent_color="#D97757",
            is_active_account=True,
            is_primary=True,
            status_word="Not synced",
            w5h=WindowQuotaState("5h", state="unsynced", reset_display="Not synced", dot_color="grey"),
            w7d=WindowQuotaState("7d", state="unsynced", reset_display="Not synced", dot_color="grey"),
            unconfigured_fix="Press Ctrl+Alt+U or ... > Sync Claude Pro to copy from Claude Settings > Usage",
        )
        rep = AggregatedReport(
            time_range="5h",
            generated_at=now_t,
            scan_duration_ms=1.0,
            agents=[AgentSnapshot("claude", "Claude Code", "CC", "#D97757", "Active", is_active=True)],
            account_rows=[cp_unsynced],
        )
        cfg = AppConfig(active_tab="priority", display_mode="usage", pinned=True)

        tk_root = tk.Tk()
        tk_root.withdraw()
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        try:
            flyout.update_report(rep)
            flyout.show()
            flyout.win.update()

            # Overview Setup Needed child labels must all have <Button-1> bindings
            click_bound_labels: list[str] = []

            def _walk_labels(w: tk.Widget) -> None:
                if isinstance(w, tk.Label) and w.cget("text") and w.bind("<Button-1>"):
                    click_bound_labels.append(str(w.cget("text")))
                for ch in w.winfo_children():
                    _walk_labels(ch)

            _walk_labels(flyout.body_frame)
            self.assertIn("Claude Pro", click_bound_labels)
            self.assertTrue(any("Sync Claude Pro" in t for t in click_bound_labels))

            # Unsynced Limit tab renders clickable "Sync" chip on Claude Pro
            cfg.active_tab = "limit"
            cfg.display_mode = "limit"
            flyout._render_body()
            flyout.win.update()
            limit_labels: list[str] = []

            def _collect_limit_labels(w: tk.Widget) -> None:
                if isinstance(w, tk.Label) and w.cget("text"):
                    limit_labels.append(str(w.cget("text")))
                for ch in w.winfo_children():
                    _collect_limit_labels(ch)

            _collect_limit_labels(flyout.body_frame)
            self.assertIn("Connect", limit_labels)

            # Open Connect Hub (with manual expanded), then simulate multiple 15s refresh ticks clearing flyout._photos
            flyout._open_connect_hub(focus_provider="claude_pro", expand_manual=True)
            dlg = flyout._sync_dialog
            self.assertIsNotNone(dlg)
            assert dlg is not None
            dlg.update_idletasks()
            flyout.update_report(rep)
            flyout.update_report(rep)
            dlg.update()

            dlg_btns: dict[str, tk.Label] = {}

            def _find_btns(w: tk.Widget) -> None:
                act = getattr(w, "_action_text", "")
                if act and isinstance(w, tk.Label):
                    dlg_btns[str(act)] = w
                for ch in w.winfo_children():
                    _find_btns(ch)

            _find_btns(dlg)
            self.assertIn("Close", dlg_btns)
            self.assertIn("Save Manual Entry", dlg_btns)
            for bname in ("Close", "Save Manual Entry"):
                btn = dlg_btns[bname]
                self.assertTrue(bool(btn.cget("image")), f"{bname} lost its PhotoImage after refresh")
                self.assertIsNotNone(getattr(btn, "_photo", None))
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_audit002_claude_live_pool_discovery_and_zero_tokens_in_config(self) -> None:
        from accounts import (
            compute_smart_switch_advice,
            discover_local_providers,
            remove_account_with_undo,
            restore_account_snapshot,
        )
        from claude_live import (
            CRED_TARGET,
            ClaudeLivePool,
            MemoryCredentialStore,
            credential_target_for_account,
        )
        from models import AccountQuotaRow, WindowQuotaState

        # Separate Credential Manager targets
        self.assertEqual(credential_target_for_account("primary"), CRED_TARGET)
        self.assertEqual(credential_target_for_account(None), CRED_TARGET)
        self.assertEqual(credential_target_for_account("work"), f"{CRED_TARGET}:work")
        self.assertEqual(credential_target_for_account("acct_2"), f"{CRED_TARGET}:acct_2")

        # Multi-account pool with Undo sign-out/restore
        stores: dict[str, MemoryCredentialStore] = {}
        now_t = 1_797_000_000.0

        def _store_factory(acct_id: str) -> MemoryCredentialStore:
            s = MemoryCredentialStore()
            s.target = credential_target_for_account(acct_id)  # type: ignore[attr-defined]
            s.write(json.dumps({
                "access_token": f"AT_{acct_id}",
                "refresh_token": f"RT_{acct_id}",
                "expires_at": now_t + 3600,
                "email": f"{acct_id}@example.com",
                "plan": "Pro",
            }))
            stores[acct_id] = s
            return s

        pool = ClaudeLivePool(
            store_factory=_store_factory,
            clock=lambda: now_t,
            account_ids=["primary", "work"],
            display_names={"primary": "Claude Personal", "work": "Claude Work"},
        )
        statuses = pool.get_all_statuses()
        self.assertEqual(set(statuses.keys()), {"primary", "work"})
        self.assertTrue(statuses["primary"].signed_in)
        self.assertTrue(statuses["work"].signed_in)

        snap = pool.sign_out_account("work")
        self.assertIsNotNone(snap)
        self.assertFalse(pool.get_all_statuses()["work"].signed_in)
        self.assertIsNone(stores["work"].read())
        self.assertTrue(pool.get_all_statuses()["primary"].signed_in)

        self.assertTrue(pool.restore_signed_out_account("work", snap))
        self.assertTrue(pool.get_all_statuses()["work"].signed_in)
        self.assertIn("RT_work", stores["work"].read() or "")

        # Zero tokens persisted in config.json
        cfg_file = self.root / "secure_cfg.json"
        cfg = AppConfig()
        cfg.save_quota_sync(
            "claude_pro::work",
            {
                "5h": {"left_percent": 88.0, "anchored_at": now_t, "source": "live", "access_token": "SECRET_AT"},
                "refresh_token": "SECRET_RT",
                "cookie": "session=SECRET_CK",
                "api_key": "sk-SECRET",
            },
            path=cfg_file,
        )
        raw_cfg = cfg_file.read_text(encoding="utf-8")
        for secret in ("SECRET_AT", "SECRET_RT", "SECRET_CK", "sk-SECRET", "access_token", "refresh_token"):
            self.assertNotIn(secret, raw_cfg)

        # Read-only local provider discovery (7 providers)
        (self.root / ".claude" / "projects" / "p1").mkdir(parents=True)
        (self.root / ".claude" / "projects" / "p1" / "s.jsonl").write_text("{}\n", encoding="utf-8")
        (self.root / ".codex" / "sessions").mkdir(parents=True)
        (self.root / ".codex" / "sessions" / "r.jsonl").write_text("{}\n", encoding="utf-8")
        found = discover_local_providers(home_dir=self.root)
        by_id = {d["provider_id"]: d for d in found}
        self.assertEqual(len(found), 7)
        self.assertTrue(by_id["claude"]["detected"])
        self.assertTrue(by_id["codex"]["detected"])
        self.assertFalse(by_id["gemini"]["detected"])

        # Account remove + undo restore helper
        accts = {"a": {"display_name": "A"}, "b": {"display_name": "B"}}
        removed = remove_account_with_undo(accts, "a")
        self.assertIsNotNone(removed)
        self.assertEqual(list(accts.keys()), ["b"])
        self.assertTrue(restore_account_snapshot(accts, removed))
        self.assertEqual(list(accts.keys()), ["a", "b"])

        # Smart Switch Advisor
        healthy_rows = [
            AccountQuotaRow(
                row_key="claude_pro::primary", provider="claude_pro", account_id="primary",
                display_name="Claude Personal", short_label="CL1", accent_color="#D97757",
                is_active_account=True,
                w5h=WindowQuotaState("5h", used_percent=12.0, left_percent=88.0, state="synced", dot_color="green"),
                runway_text="~6h left",
            ),
            AccountQuotaRow(
                row_key="claude_pro::work", provider="claude_pro", account_id="work",
                display_name="Claude Work", short_label="CL2", accent_color="#FB923C",
                is_active_account=False,
                w5h=WindowQuotaState("5h", used_percent=10.0, left_percent=90.0, state="synced", dot_color="green"),
            ),
        ]
        self.assertIsNone(compute_smart_switch_advice(healthy_rows))

        tight_rows = [
            AccountQuotaRow(
                row_key="claude_pro::primary", provider="claude_pro", account_id="primary",
                display_name="Claude Personal", short_label="CL1", accent_color="#D97757",
                is_active_account=True,
                w5h=WindowQuotaState("5h", used_percent=78.0, left_percent=22.0, state="synced", dot_color="amber"),
                runway_text="~42m left",
            ),
            AccountQuotaRow(
                row_key="claude_pro::work", provider="claude_pro", account_id="work",
                display_name="Claude Work", short_label="CL2", accent_color="#FB923C",
                is_active_account=False,
                w5h=WindowQuotaState("5h", used_percent=15.0, left_percent=85.0, state="synced", dot_color="green"),
            ),
        ]
        advice = compute_smart_switch_advice(tight_rows)
        self.assertIsNotNone(advice)
        assert advice is not None
        self.assertEqual(advice["source_label"], "Claude Personal")
        self.assertEqual(advice["target_label"], "Claude Work")
        self.assertEqual(advice["runway_text"], "~42m left")
        self.assertAlmostEqual(float(advice["target_left_pct"]), 85.0, places=1)

    def test_audit002_pacing_theme_icons_and_motion(self) -> None:
        from icons import (
            INTERACTIVE_STATES,
            render_rounded_button,
            render_segmented_control_animated,
            render_sparkline,
        )
        from motion import FloatingUndoToast, SpringAnimator
        from pacing import compute_burn_runway, format_pace_tooltip, format_runway_text
        from theme import greyscale_luminance_spread

        # Pacing: 88% left (12% used) MUST NOT trigger false red
        t0 = 1_797_000_000.0
        for ef_frac in (0.05, 0.10, 0.12, 0.14):
            ef, pd, _plo, phi = compute_pacing(12.0, t0 - ef_frac * 18000, t0 + (1 - ef_frac) * 18000, 18000, t0)
            dot = classify_dot_color(12.0, "est", pd, phi, elapsed_frac=ef)
            self.assertNotEqual(dot, "red", f"False red at 12% used, elapsed={ef_frac}")
        # >85% used is red
        self.assertEqual(classify_dot_color(88.0, "est", 20.0, 110.0, elapsed_frac=0.5), "red")
        # >=15% elapsed and >=25% used with proj_high >= 100% is red
        self.assertEqual(classify_dot_color(40.0, "est", 20.0, 108.0, elapsed_frac=0.20), "red")
        # Pace tooltip
        tip = format_pace_tooltip(12.0, 0.40)
        self.assertIn("40%", tip)
        self.assertIn("12%", tip)
        # Burn runway returns None when idle
        self.assertIsNone(compute_burn_runway(5000.0, 0.0))
        self.assertIsNone(compute_burn_runway(5000.0, None))
        self.assertIsNone(format_runway_text(None))
        rw = compute_burn_runway(4200.0, 100.0)
        self.assertAlmostEqual(rw or 0.0, 2520.0, places=1)
        self.assertEqual(format_runway_text(rw), "~42m left")

        # Theme: WCAG AA contrast + greyscale hierarchy + 5 states + opaque popover alpha
        for th, col, op in [
            ("glass", "#111317", 0.70),
            ("color", "#111317", 0.50),
            ("color", "#F4F6F9", 0.70),
            ("transparent", "#1C1C1E", 0.55),
        ]:
            pal = resolve_palette(th, col, op)
            self.assertGreaterEqual(pal.popover_alpha, 0.92)
            for bg in (pal.bg_root, pal.bg_elevated, pal.bg_pill):
                self.assertGreaterEqual(contrast_ratio(pal.text_primary, bg), 4.5)
                self.assertGreaterEqual(contrast_ratio(pal.text_secondary, bg), 4.5)
                self.assertGreaterEqual(contrast_ratio(pal.text_muted, bg), 4.5)
                self.assertGreaterEqual(contrast_ratio(pal.accent, bg), 4.5)
            self.assertGreaterEqual(contrast_ratio(pal.accent_fg, pal.accent), 4.5)
            self.assertTrue(pal.bg_disabled and pal.fg_disabled and pal.accent_hover and pal.accent_pressed)
            spread = greyscale_luminance_spread(pal)
            if pal.is_light:
                self.assertGreater(spread["bg_root"], spread["text_primary"])
                self.assertGreater(spread["text_muted"], spread["text_primary"])
            else:
                self.assertLess(spread["bg_root"], spread["text_primary"])
                self.assertLess(spread["bg_root"], spread["bg_elevated"])
                self.assertLess(spread["text_muted"], spread["text_primary"])

        # Icons: 5 states + animated segmented control + sparkline
        pal_d = resolve_palette("glass", "#111317", 0.95)
        for st in INTERACTIVE_STATES:
            im = render_rounded_button("Test", 72, 26, pal_d.accent, pal_d.accent_fg, state=st, palette=pal_d)
            self.assertEqual(im.size, (72, 26))
        seg = render_segmented_control_animated([("a", "A"), ("b", "B"), ("c", "C")], 0.5, 210, 30, palette=pal_d)
        self.assertEqual(seg.size, (210, 30))
        spk = render_sparkline([10, 22, 18, 35, 28, 42, 31], 64, 18, palette=pal_d)
        self.assertEqual(spk.size, (64, 18))

        # Motion: SpringAnimator deterministic headless settle
        sp = SpringAnimator(None, initial=0.0, stiffness=450.0, damping=36.0, mass=0.8)
        sp.animate_to(1.0)
        for _ in range(120):
            sp.step(1 / 60.0)
        self.assertTrue(sp.is_settled())
        self.assertAlmostEqual(sp.value, 1.0, places=2)
        sp.destroy()

        # Motion: FloatingUndoToast show + Undo callback + dismiss
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            undone: list[bool] = []
            toast = FloatingUndoToast(tk_root, palette=pal_d, width=300)
            toast.show("Signed out", lambda: undone.append(True), duration_ms=5000)
            self.assertTrue(toast.is_visible)
            toast.undo()
            self.assertEqual(undone, [True])
            self.assertFalse(toast.is_visible)
            toast.destroy()
        finally:
            tk_root.destroy()

    def test_audit002_footer_bar_no_more_menu_connect_hub_and_settings_search(self) -> None:
        from settings_window import SettingsActions, SettingsWindow, filter_settings_pages

        # Zero _open_more_menu / _more_menu anywhere in ui.py
        ui_src = (APP_ROOT / "ui.py").read_text(encoding="utf-8")
        self.assertNotIn("_open_more_menu", ui_src)
        self.assertNotIn("_more_menu", ui_src)

        # Settings search filtering (provider-neutral: Claude OAuth lives inside Providers)
        self.assertGreaterEqual(len(filter_settings_pages("oauth")), 1)
        self.assertEqual(filter_settings_pages("oauth")[0][0], "providers")
        self.assertTrue(any(p[0] == "pill" for p in filter_settings_pages("opacity")))
        self.assertEqual(filter_settings_pages("zzzz_no_such_setting_xyz"), [])

        # Live 1-click footer bar + SettingsWindow search bar render
        tk_root = tk.Tk()
        tk_root.withdraw()
        cfg = AppConfig(bar_theme="glass", bar_color="#111317", bar_opacity=0.70)
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        sw = SettingsWindow(
            root=tk_root,
            flyout=flyout,
            actions=SettingsActions(
                select_theme=lambda _t, _c: None,
                select_display_mode=lambda _m: None,
                select_range=lambda _r: None,
                toggle_bar=lambda: None,
                get_bar_visible=lambda: True,
                toggle_pin=lambda: None,
                get_pinned=lambda: False,
                toggle_startup=lambda: None,
                get_startup=lambda: False,
                open_data_dir=lambda: None,
                claude_sign_in=lambda *a, **k: "primary",
                claude_sign_out=lambda *a, **k: None,
                claude_refresh=lambda *a, **k: None,
                get_claude_status=lambda: None,
                get_claude_statuses=lambda: {},
                claude_restore=lambda *a, **k: False,
            ),
        )
        try:
            self.assertEqual(set(flyout._footer_btns.keys()), {"connect", "refresh", "pin", "settings"})
            self.assertGreaterEqual(flyout._palette.popover_alpha, 0.92)
            self.assertEqual(sw.page, "general")
            sw.open("claude")
            self.assertEqual(sw.page, "providers")
            sw.win.update_idletasks()  # type: ignore[union-attr]
            self.assertIsNotNone(sw._search_entry)
            sw._search_var.set("opacity")
            sw.win.update_idletasks()  # type: ignore[union-attr]
            sw._search_var.set("zzzz_nonexistent")
            sw.win.update_idletasks()  # type: ignore[union-attr]
        finally:
            sw.close()
            flyout.destroy()
            tk_root.destroy()

    def test_settings_sidebar_click_switches_pages(self) -> None:
        from settings_window import PAGES, SettingsActions, SettingsWindow

        tk_root = tk.Tk()
        tk_root.withdraw()
        cfg = AppConfig(bar_theme="color", bar_color="#1C1C1E", bar_opacity=1.0)
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        sw = SettingsWindow(
            root=tk_root,
            flyout=flyout,
            actions=SettingsActions(
                select_theme=lambda _t, _c: None,
                select_display_mode=lambda _m: None,
                select_range=lambda _r: None,
                toggle_bar=lambda: None,
                get_bar_visible=lambda: True,
                toggle_pin=lambda: None,
                get_pinned=lambda: False,
                toggle_startup=lambda: None,
                get_startup=lambda: False,
                open_data_dir=lambda: None,
                claude_sign_in=lambda *a, **k: "primary",
                claude_sign_out=lambda *a, **k: None,
                claude_refresh=lambda *a, **k: None,
                get_claude_status=lambda: None,
                get_claude_statuses=lambda: {},
                claude_restore=lambda *a, **k: False,
            ),
        )
        try:
            sw.open()
            self.assertEqual(sw.page, "general")
            sw.win.update()  # type: ignore[union-attr]
            for target_key, target_label, _sub in PAGES:
                if target_key == "general":
                    continue
                nav = sw._nav_list_frame
                self.assertIsNotNone(nav)
                assert nav is not None
                target_btn = next(
                    (
                        c for c in nav.winfo_children()
                        if isinstance(c, tk.Label) and getattr(c, "_action_text", None) == target_label
                    ),
                    None,
                )
                self.assertIsNotNone(target_btn, f"Missing sidebar pill for {target_label}")
                assert target_btn is not None
                # Ensure <ButtonPress-1> does not swallow <ButtonRelease-1> on the rounded pill
                target_btn.event_generate("<ButtonPress-1>", x=10, y=10)
                target_btn.event_generate("<ButtonRelease-1>", x=10, y=10)
                sw.win.update()  # type: ignore[union-attr]
                self.assertEqual(sw.page, target_key, f"Clicking sidebar pill did not switch to {target_key}")

                # Switch back via clicking General pill
                nav2 = sw._nav_list_frame
                assert nav2 is not None
                gen_btn = next(
                    (
                        c for c in nav2.winfo_children()
                        if isinstance(c, tk.Label) and getattr(c, "_action_text", None) == "General"
                    ),
                    None,
                )
                assert gen_btn is not None
                gen_btn.event_generate("<ButtonPress-1>", x=10, y=10)
                gen_btn.event_generate("<ButtonRelease-1>", x=10, y=10)
                sw.win.update()  # type: ignore[union-attr]
                self.assertEqual(sw.page, "general", f"Clicking General pill did not switch back from {target_key}")
        finally:
            sw.close()
            flyout.destroy()
            tk_root.destroy()

    def test_settings_undo_toast_survives_rerender(self) -> None:
        from settings_window import SettingsActions, SettingsWindow

        tk_root = tk.Tk()
        tk_root.withdraw()
        cfg = AppConfig(bar_theme="color", bar_color="#1C1C1E", bar_opacity=1.0)
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        sw = SettingsWindow(
            root=tk_root,
            flyout=flyout,
            actions=SettingsActions(
                select_theme=lambda _t, _c: None,
                select_display_mode=lambda _m: None,
                select_range=lambda _r: None,
                toggle_bar=lambda: None,
                get_bar_visible=lambda: True,
                toggle_pin=lambda: None,
                get_pinned=lambda: False,
                toggle_startup=lambda: None,
                get_startup=lambda: False,
                open_data_dir=lambda: None,
                claude_sign_in=lambda *a, **k: "primary",
                claude_sign_out=lambda *a, **k: None,
                claude_refresh=lambda *a, **k: None,
                get_claude_status=lambda: None,
                get_claude_statuses=lambda: {},
                claude_restore=lambda *a, **k: False,
            ),
        )
        try:
            sw.open("claude")
            undone: list[bool] = []
            sw.show_undo_toast("Removed Claude Pro", on_undo=lambda: undone.append(True), duration_ms=5000)
            self.assertIsNotNone(sw._undo_toast)
            assert sw._undo_toast is not None
            self.assertTrue(sw._undo_toast.is_visible)
            # Re-render simulates schedule_render() firing 10ms later
            sw.render()
            sw.win.update_idletasks()  # type: ignore[union-attr]
            self.assertIsNotNone(sw._undo_toast)
            assert sw._undo_toast is not None
            self.assertTrue(sw._undo_toast.is_visible)
            sw._undo_toast.undo()
            self.assertEqual(undone, [True])
            self.assertIsNone(sw._active_toast)
        finally:
            sw.close()
            flyout.destroy()
            tk_root.destroy()

    def test_remove_account_persists_and_blocks_readd_until_undo(self) -> None:
        from accounts import reconcile_antigravity_active_account, remove_account_with_undo, restore_account_snapshot

        cfg_file = self.root / "dismiss_cfg.json"
        cfg = AppConfig(
            antigravity_accounts={"alex@example.com": {"display_name": "Alex", "intervals": [[100.0, None]]}},
            claude_pro_accounts={"primary": {"display_name": "Claude Pro"}},
        )
        snap_ag = remove_account_with_undo(cfg.antigravity_accounts, "alex@example.com")
        self.assertIsNotNone(snap_ag)
        cfg.dismissed_accounts = ["antigravity::alex@example.com"]
        remove_account_with_undo(cfg.claude_pro_accounts, "primary")
        cfg.save(path=cfg_file)

        # Reload preserves explicit empty maps (no ghost re-seeding!)
        reloaded = AppConfig.load(path=cfg_file)
        self.assertEqual(reloaded.antigravity_accounts, {})
        self.assertEqual(reloaded.claude_pro_accounts, {})
        self.assertEqual(reloaded.dismissed_accounts, ["antigravity::alex@example.com"])

        # reconcile_antigravity_active_account respects dismissed_emails
        dismissed_set = {k.split("::", 1)[1] for k in reloaded.dismissed_accounts if k.startswith("antigravity::")}
        resolved, mutated = reconcile_antigravity_active_account(
            reloaded.antigravity_accounts,
            "alex@example.com",
            200.0,
            dismissed_emails=dismissed_set,
        )
        self.assertIsNone(resolved)
        self.assertFalse(mutated)
        self.assertEqual(reloaded.antigravity_accounts, {})

        # Restoring removes dismissal and restores entry
        self.assertTrue(restore_account_snapshot(reloaded.antigravity_accounts, snap_ag))
        reloaded.dismissed_accounts = []
        resolved2, _ = reconcile_antigravity_active_account(
            reloaded.antigravity_accounts,
            "alex@example.com",
            200.0,
            dismissed_emails=set(),
        )
        self.assertEqual(resolved2, "alex@example.com")

    def test_zero_flash_persistent_settings_shell_and_animated_controls(self) -> None:
        from icons import render_toggle_switch_animated
        from motion import win32_freeze_redraw
        from settings_window import PAGES, SettingsActions, SettingsWindow

        # Animated toggle produces valid distinct frames across 0.0 -> 0.5 -> 1.0
        pal = resolve_palette("color", "#1C1C1E", 1.0)
        f0 = render_toggle_switch_animated(0.0, palette=pal)
        f5 = render_toggle_switch_animated(0.5, palette=pal)
        f1 = render_toggle_switch_animated(1.0, palette=pal)
        for im in (f0, f5, f1):
            self.assertEqual(im.size, (36, 20))
            self.assertEqual(im.mode, "RGBA")
        self.assertNotEqual(f0.tobytes(), f5.tobytes())
        self.assertNotEqual(f5.tobytes(), f1.tobytes())
        self.assertNotEqual(f0.tobytes(), f1.tobytes())

        tk_root = tk.Tk()
        tk_root.withdraw()
        # Re-entrant win32_freeze_redraw is safe on None and withdrawn windows
        with win32_freeze_redraw(None):
            with win32_freeze_redraw(tk_root):
                self.assertTrue(bool(tk_root.winfo_exists()))

        cfg = AppConfig(bar_theme="color", bar_color="#1C1C1E", bar_opacity=1.0)
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        sw = SettingsWindow(
            root=tk_root,
            flyout=flyout,
            actions=SettingsActions(
                select_theme=lambda _t, _c: None,
                select_display_mode=lambda _m: None,
                select_range=lambda _r: None,
                toggle_bar=lambda: None,
                get_bar_visible=lambda: True,
                toggle_pin=lambda: None,
                get_pinned=lambda: False,
                toggle_startup=lambda: None,
                get_startup=lambda: False,
                open_data_dir=lambda: None,
                claude_sign_in=lambda *a, **k: "primary",
                claude_sign_out=lambda *a, **k: None,
                claude_refresh=lambda *a, **k: None,
                get_claude_status=lambda: None,
                get_claude_statuses=lambda: {},
                claude_restore=lambda *a, **k: False,
            ),
        )
        try:
            self.assertEqual(sw.page, "general")
            sw.open("claude")
            self.assertEqual(sw.page, "providers")
            sw.win.update_idletasks()  # type: ignore[union-attr]
            sidebar_id = sw._sidebar
            nav_id = sw._nav_list_frame
            search_id = sw._search_entry
            canvas_id = sw._canvas
            toast_id = sw._undo_toast
            self.assertIsNotNone(sidebar_id)
            self.assertIsNotNone(nav_id)
            self.assertIsNotNone(search_id)
            self.assertIsNotNone(canvas_id)
            self.assertIsNotNone(toast_id)

            # Switching across every page preserves the exact same shell widgets (zero rebuild flash)
            for key, _lbl, _sub in PAGES:
                sw._switch(key)
                sw.win.update_idletasks()  # type: ignore[union-attr]
                self.assertIs(sw._sidebar, sidebar_id)
                self.assertIs(sw._nav_list_frame, nav_id)
                self.assertIs(sw._search_entry, search_id)
                self.assertIs(sw._canvas, canvas_id)
                self.assertIs(sw._undo_toast, toast_id)

            # Same-page render() also keeps shell widgets identical
            sw.render()
            sw.win.update_idletasks()  # type: ignore[union-attr]
            self.assertIs(sw._sidebar, sidebar_id)
            self.assertIs(sw._undo_toast, toast_id)

            # Flyout show/render/hide(immediate=True) keeps right-edge anchor cleanly
            flyout.show()
            flyout.win.update_idletasks()
            flyout._pending_body_animate = True
            flyout._render_body()
            flyout.win.update_idletasks()
            self.assertEqual(flyout.win.winfo_x() + flyout.win.winfo_width(), 1600)
            flyout.hide(immediate=True)
            self.assertFalse(flyout.is_visible())
        finally:
            sw.close()
            flyout.destroy()
            tk_root.destroy()

    def test_limit_tabs_5h_7d_30d_all_cardless_and_data_fixes(self) -> None:
        from collectors import CollectorResult
        from icons import render_bar_strip, render_sparkline
        from models import AccountQuotaRow, CycleHistorySummary, UsageEvent, WindowQuotaState
        from pacing import format_projection_in_unit, format_week_vs_usual, shorten_model_name

        # Pacing formatting fixes
        self.assertEqual(format_week_vs_usual(-12.0), "Week vs usual: \u221212%")
        self.assertEqual(format_week_vs_usual(727.0), "Week vs usual: 8.3x")
        self.assertEqual(format_projection_in_unit(20.8, 26.8, unit="left"), "Projected 73\u201379% left by reset")
        self.assertEqual(shorten_model_name("Gemini 4 Hydrogen (XHigh)"), "Hydro")
        self.assertEqual(shorten_model_name("Gemini 4 Neon (XHigh)"), "Neon")
        self.assertEqual(shorten_model_name("Gemini 4 Helium (High)"), "Helium")

        # Bar strip + flat sparkline noise floor
        pal = resolve_palette("color", "#F4F6F9", 1.0)
        strip = render_bar_strip([0.0] * 25 + [10.0, 40.0, 20.0, 0.0, 60.0], width=292, height=26, palette=pal, accent_color="#5B9CF6")
        self.assertEqual(strip.size, (292, 26))
        self.assertEqual(strip.mode, "RGBA")
        flat_sp = render_sparkline([100.0, 0.0], width=72, height=16, palette=pal, accent_color="#34D399", min_scale=100_000.0)
        zero_sp = render_sparkline([0.0, 0.0], width=72, height=16, palette=pal, accent_color="#34D399", min_scale=100_000.0)
        self.assertEqual(flat_sp.tobytes(), zero_sp.tobytes())

        # Aggregator never leaks local Claude Code proxy tokens into Claude Pro sparkline
        t_now = 1_798_200_000.0
        agg = UsageAggregator()
        agg._events_by_agent = {
            "claude": [
                UsageEvent(
                    agent="claude",
                    session_id="cc1",
                    timestamp=t_now - 3600.0,
                    model="claude-sonnet-4-5",
                    input_tokens=500_000,
                    output_tokens=200_000,
                )
            ]
        }
        agg._results_by_agent = {
            "claude": CollectorResult(
                agent_id="claude",
                display_name="Claude Code",
                badge="CC",
                accent_color="#D97757",
                events=agg._events_by_agent["claude"],
                has_logs=True,
            )
        }
        rep_cp = agg.build_report(AppConfig(enabled_providers=["claude"]), time_range="7d", rescan=False, now_ts=t_now)
        cp_row = next(r for r in rep_cp.account_rows if r.provider == "claude_pro")
        self.assertEqual(cp_row.daily_sparkline, [])
        self.assertFalse(cp_row.history_30d.has_local_history)

        # UI: 5h (no Week vs usual, shortened Models, idle Codex collapsed), 30d (bar strip + KPIs), All (2x2 scorecard)
        row_ag = AccountQuotaRow(
            row_key="antigravity::alex",
            provider="antigravity",
            account_id="alex",
            display_name="Antigravity · Alex",
            short_label="AG1",
            accent_color="#5B9CF6",
            pool_kind="gemini",
            is_active_account=True,
            status_word="Connected",
            w5h=WindowQuotaState(
                "5h", used_percent=9.0, left_percent=91.0, reset_sec=11160, resets_at=t_now + 11160,
                elapsed_frac=0.38, pace_delta_pct=-28.8, projected_low_pct=20.8, projected_high_pct=26.8,
                reset_display="in 3h 6m · 3:52 am", dot_color="green", state="est",
            ),
            w7d=WindowQuotaState(
                "7d", used_percent=26.0, left_percent=74.0, reset_sec=367200, resets_at=t_now + 367200,
                elapsed_frac=0.40, pace_delta_pct=-14.0, projected_low_pct=60.0, projected_high_pct=70.0,
                week_vs_usual_pct=727.0, reset_display="in 4d 6h · Sun 5:03 am", dot_color="green", state="est",
            ),
            model_shares=[("Gemini 4 Hydrogen (XHigh)", 45.0, 4500), ("Gemini 4 Neon (XHigh)", 32.0, 3200), ("Gemini 4 Helium (High)", 7.0, 700)],
            daily_sparkline=[0.0, 200_000.0, 500_000.0, 300_000.0, 800_000.0, 400_000.0, 600_000.0],
            runway_text="~2h 57m left at current burn",
            runway_sec=10620.0,
            history_30d=CycleHistorySummary(
                has_local_history=True,
                daily_eff=[0.0] * 25 + [10.0, 25.0, 15.0, 0.0, 40.0],
                start_label="11/27",
                end_label="12/26",
                active_days=14,
                streak_days=3,
                cycles_tracked=12,
                near_limit_cycles=1,
                peak_5h_pct=92.0,
                total_tokens=143_000_000,
                est_api_cost_usd=185.0,
            ),
            history_all=CycleHistorySummary(
                has_local_history=True,
                active_days=40,
                cycles_tracked=64,
                near_limit_cycles=3,
                peak_5h_pct=98.0,
                total_tokens=618_000_000,
                est_api_cost_usd=412.0,
            ),
        )
        row_cp = AccountQuotaRow(
            row_key="claude_pro::primary",
            provider="claude_pro",
            account_id="primary",
            display_name="Claude Pro",
            short_label="CL1",
            accent_color="#D97757",
            status_word="Live · Pro",
            w5h=WindowQuotaState("5h", used_percent=0.0, left_percent=100.0, reset_sec=15840, reset_display="in 4h 24m · 5:10 am", dot_color="green", state="live"),
            w7d=WindowQuotaState("7d", used_percent=12.0, left_percent=88.0, reset_sec=250000, reset_display="in 2d 21h · Tue 2:00 pm", dot_color="green", state="live"),
        )
        row_cx_idle = AccountQuotaRow(
            row_key="codex::default",
            provider="codex",
            account_id="default",
            display_name="Codex",
            short_label="CX1",
            accent_color="#34D399",
            status_word="Connected",
            w5h=WindowQuotaState("5h", used_percent=0.0, left_percent=100.0, dot_color="green", state="est"),
            w7d=WindowQuotaState("7d", used_percent=0.0, left_percent=100.0, dot_color="green", state="est"),
        )
        rep_ui = AggregatedReport(
            time_range="5h",
            generated_at=t_now,
            scan_duration_ms=1.0,
            agents=[AgentSnapshot("claude", "Claude Code", "CC", "#D97757", "Active", window_5h_tokens=2_400_000, window_30d_tokens=143_000_000)],
            account_rows=[row_ag, row_cp, row_cx_idle],
        )
        cfg = AppConfig(active_tab="limit", display_mode="limit", time_range="5h", pill_unit="left")
        tk_root = tk.Tk()
        tk_root.withdraw()
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda _r: None,
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )

        def _texts(w: tk.Misc) -> str:
            out: list[str] = []
            for ch in w.winfo_children():
                if isinstance(ch, tk.Label):
                    t = str(ch.cget("text") or "")
                    if t:
                        out.append(t)
                out.append(_texts(ch))
            return " | ".join(x for x in out if x)

        try:
            flyout.update_report(rep_ui)
            # 5h tab
            flyout._render_body()
            t5 = _texts(flyout.body_frame)
            self.assertIn("91% left", t5)
            self.assertIn("Models: Hydro 45% · Neon 32% · Helium 7%", t5)
            self.assertNotIn("Week vs usual", t5)
            self.assertNotIn("~2h 57m", t5)
            self.assertIn("100% left · idle", t5)

            # 7d tab
            cfg.time_range = "7d"
            flyout._render_body()
            t7 = _texts(flyout.body_frame)
            self.assertIn("74% left", t7)
            self.assertIn("7d trend", t7)
            self.assertIn("Week vs usual: 8.3x", t7)

            # 30d tab
            cfg.time_range = "30d"
            flyout._render_body()
            t30 = _texts(flyout.body_frame)
            self.assertIn("14d active · 12 cycles · 1 >=80% · Peak 92%", t30)
            self.assertIn("11/27", t30)
            self.assertIn("12/26", t30)
            self.assertIn("No 30d cap", t30)
            self.assertNotIn("in 3h 6m", t30)

            # All tab
            cfg.time_range = "all"
            flyout._render_body()
            tall = _texts(flyout.body_frame)
            self.assertIn("Cycles", tall)
            self.assertIn("64", tall)
            self.assertIn("Hit >=80%", tall)
            self.assertIn("Peak 5h", tall)
            self.assertIn("98%", tall)
            self.assertIn("No lifetime cap", tall)
            self.assertNotIn("in 3h 6m", tall)

            # Overview tab (side-by-side 5h + 7d meters)
            cfg.active_tab = "priority"
            flyout._render_body()
            tov = _texts(flyout.body_frame)
            self.assertIn("Quota Accounts", tov)
            self.assertIn("91% left", tov)
            self.assertIn("74% left", tov)
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_popover_geometry_and_top_bar_never_clipped_across_tabs(self) -> None:
        from models import AccountQuotaRow, CycleHistorySummary, WindowQuotaState

        tk_root = tk.Tk()
        tk_root.withdraw()
        cfg = AppConfig(bar_theme="color", bar_color="#1C1C1E", bar_opacity=1.0, active_tab="priority", time_range="5h")
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda r: setattr(cfg, "time_range", r),
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        ag_row = AccountQuotaRow(
            row_key="antigravity::alex",
            provider="antigravity",
            account_id="alex",
            display_name="Antigravity · Alex",
            short_label="AG1",
            accent_color="#5B9CF6",
            status_word="Live",
            is_primary=True,
            is_active_account=True,
            pool_kind="gemini",
            w5h=WindowQuotaState(window_key="5h", left_percent=82.0, used_percent=18.0, dot_color="green", state="live", reset_display="in 3h · 4:00 am"),
            w7d=WindowQuotaState(window_key="7d", left_percent=65.0, used_percent=35.0, dot_color="green", state="live", reset_display="in 4d · Sun 5:00 am"),
            history_30d=CycleHistorySummary(has_local_history=True, total_tokens=12_000_000, active_days=5, cycles_tracked=1, near_limit_cycles=0, peak_5h_pct=42.0, daily_eff=[0.0] * 25 + [10.0, 20.0, 30.0, 40.0, 50.0], start_label="11/27", end_label="12/26"),
            history_all=CycleHistorySummary(has_local_history=True, total_tokens=50_000_000, active_days=12, cycles_tracked=1, near_limit_cycles=0, peak_5h_pct=70.0),
        )
        cl_row = AccountQuotaRow(
            row_key="claude_pro::primary",
            provider="claude_pro",
            account_id="primary",
            display_name="Claude Pro",
            short_label="CL1",
            accent_color="#D97757",
            status_word="Not synced",
            is_primary=False,
            is_active_account=False,
            w5h=WindowQuotaState(window_key="5h", dot_color="grey", state="unsynced"),
            w7d=WindowQuotaState(window_key="7d", dot_color="grey", state="unsynced"),
            unconfigured_fix="Connect Claude Pro",
        )
        rep = AggregatedReport(
            generated_at=time.time(),
            time_range="5h",
            scan_duration_ms=5.0,
            total_tokens=1000,
            total_cost_usd=0.1,
            any_active=True,
            agents=[],
            account_rows=[ag_row, cl_row],
        )

        try:
            flyout.update_report(rep)
            flyout.show()
            flyout.win.update()

            steps = [
                ("priority", "5h"),
                ("30d", "30d"),
                ("lifetime", "all"),
                ("usage", "5h"),
                ("usage", "7d"),
                ("priority", "5h"),
            ]
            for tab, rng in steps:
                cfg.active_tab = tab
                cfg.time_range = rng
                flyout._render_body()
                flyout.win.update()
                self.assertTrue(bool(flyout.top_bar.winfo_ismapped()), f"top_bar unmapped on {tab}/{rng}")
                self.assertGreaterEqual(flyout.seg_label.winfo_height(), 30, f"seg_label clipped on {tab}/{rng}")
                self.assertFalse(bool(flyout.control_bar.winfo_ismapped()), f"control_bar visible on {tab}/{rng}")
                scroll_bottom = flyout.scroll_container.winfo_y() + flyout.scroll_container.winfo_height()
                self.assertLessEqual(scroll_bottom, flyout.footer.winfo_y() + 1, f"footer overlapped on {tab}/{rng}")
                self.assertIsNotNone(flyout._last_geometry_tuple)
                assert flyout._last_geometry_tuple is not None
                self.assertEqual(
                    flyout.win.winfo_height(),
                    flyout._last_geometry_tuple[1],
                    f"win height mismatch on {tab}/{rng}: {flyout.win.winfo_height()} != {flyout._last_geometry_tuple[1]}",
                )
        finally:
            flyout.destroy()
            tk_root.destroy()

    def test_every_interactive_button_all_surfaces(self) -> None:
        from unittest.mock import patch
        from models import AccountQuotaRow, CycleHistorySummary, WindowQuotaState
        from motion import FloatingUndoToast, win32_freeze_redraw
        from settings_window import SettingsActions, SettingsWindow
        from taskbar_bar import TaskbarWidgetBar

        # 1. win32_freeze_redraw propagates original exception (never RuntimeError)
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            with self.assertRaises(ValueError):
                with win32_freeze_redraw(tk_root):
                    raise ValueError("boom")

            # 2. FloatingUndoToast drag-off guard (use mapped Toplevel for real Tk events)
            toast_win = tk.Toplevel(tk_root)
            toast_win.geometry("360x120+40+40")
            toast_win.update()
            toast = FloatingUndoToast(toast_win)
            fired: list[int] = []
            toast.show("Test undo", on_undo=lambda: fired.append(1))
            toast_win.update()
            toast.undo_btn.event_generate("<ButtonPress-1>", x=10, y=10)
            toast.undo_btn.event_generate("<Leave>")
            toast.undo_btn.event_generate("<ButtonRelease-1>", x=10, y=10)
            toast_win.update()
            self.assertEqual(fired, [], "Drag-off on Undo button must not trigger undo()")
            toast.undo_btn.event_generate("<ButtonPress-1>", x=10, y=10)
            toast.undo_btn.event_generate("<ButtonRelease-1>", x=10, y=10)
            toast_win.update()
            self.assertEqual(fired, [1], "Click inside Undo button must trigger undo()")
            toast.destroy()
            toast_win.destroy()

            # 3. Taskbar bar_pos_snapshot / restore_bar_position uses taskbar_x_offset
            from main import UsageMonitorApp

            class _FakeBar:
                def __init__(self) -> None:
                    self.applied = 0

                def _apply_geometry(self) -> None:
                    self.applied += 1

            class _FakeFly:
                def is_visible(self) -> bool:
                    return False

                def _reposition(self) -> None:
                    pass

            dummy_app = UsageMonitorApp.__new__(UsageMonitorApp)
            dummy_app.config = AppConfig(taskbar_x_offset=-240, popup_drag_pos=[100, 200])
            dummy_app.bar = _FakeBar()  # type: ignore[assignment]
            dummy_app.flyout = _FakeFly()  # type: ignore[assignment]
            snap = dummy_app.bar_pos_snapshot()
            self.assertEqual(snap.get("taskbar_x_offset"), -240)
            dummy_app.config.taskbar_x_offset = 0
            dummy_app.config.popup_drag_pos = None
            dummy_app.restore_bar_position(snap)
            self.assertEqual(dummy_app.config.taskbar_x_offset, -240)
            self.assertEqual(dummy_app.config.popup_drag_pos, [100, 200])
            self.assertEqual(dummy_app.bar.applied, 1)

            # 4. Popover 1 cycle singularization + untruncated Antigravity · Alex + drag-off guard on Setup Needed
            cfg = AppConfig(
                bar_theme="color",
                bar_color="#1C1C1E",
                bar_opacity=1.0,
                active_tab="limit",
                time_range="30d",
                claude_pro_accounts={},
            )
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
                on_range_change=lambda r: setattr(cfg, "time_range", r),
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: setattr(cfg, "taskbar_x_offset", 0),
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            ag_row = AccountQuotaRow(
                row_key="antigravity::alex",
                provider="antigravity",
                account_id="alex",
                display_name="Antigravity · Alex",
                short_label="AG1",
                accent_color="#5B9CF6",
                status_word="Live",
                is_primary=True,
                is_active_account=True,
                pool_kind="gemini",
                w5h=WindowQuotaState(window_key="5h", left_percent=82.0, used_percent=18.0, dot_color="green", state="live", reset_display="in 3h · 4:00 am"),
                w7d=WindowQuotaState(window_key="7d", left_percent=65.0, used_percent=35.0, dot_color="green", state="live", reset_display="in 4d · Sun 5:00 am"),
                history_30d=CycleHistorySummary(has_local_history=True, total_tokens=1_000_000, active_days=3, cycles_tracked=1, near_limit_cycles=0, peak_5h_pct=40.0, daily_eff=[0.0] * 29 + [100.0], start_label="11/27", end_label="12/26"),
            )
            rep = AggregatedReport(
                generated_at=time.time(),
                time_range="30d",
                scan_duration_ms=5.0,
                total_tokens=1000,
                total_cost_usd=0.0,
                any_active=True,
                agents=[],
                account_rows=[ag_row],
            )

            def _collect_texts(w: tk.Widget) -> list[str]:
                out: list[str] = []
                try:
                    if isinstance(w, tk.Label):
                        out.append(str(w.cget("text")))
                except Exception:
                    pass
                for ch in w.winfo_children():
                    out.extend(_collect_texts(ch))
                return out

            sw = SettingsWindow(
                root=tk_root,
                flyout=flyout,
                actions=SettingsActions(
                    select_theme=lambda _t, _c: None,
                    select_display_mode=lambda _m: None,
                    select_range=lambda _r: None,
                    toggle_bar=lambda: None,
                    get_bar_visible=lambda: True,
                    toggle_pin=lambda: None,
                    get_pinned=lambda: False,
                    toggle_startup=lambda: None,
                    get_startup=lambda: False,
                    open_data_dir=lambda: None,
                    claude_sign_in=lambda *a, **k: "primary",
                    claude_sign_out=lambda *a, **k: None,
                    claude_refresh=lambda *a, **k: None,
                    get_claude_status=lambda: None,
                    get_claude_statuses=lambda: {},
                    claude_restore=lambda *a, **k: False,
                ),
            )
            try:
                flyout.update_report(rep)
                flyout._render_body()
                joined = " | ".join(_collect_texts(flyout.body_frame))
                self.assertIn("1 cycle", joined)
                self.assertNotIn("1 cycles", joined)
                self.assertIn("Antigravity · Alex", joined)

                # SettingsWindow search trace_add reacts to programmatic StringVar.set()
                sw.open("claude")
                sw.win.update_idletasks()  # type: ignore[union-attr]
                sw._search_is_placeholder = False
                sw._search_var.set("opacity")
                sw.win.update_idletasks()  # type: ignore[union-attr]
                self.assertEqual(list(sw._nav_rows.keys()), ["pill"])

                # Reset Taskbar Bar Position inside SettingsWindow shows Undo toast on sw._undo_toast (not hidden popover)
                sw._switch("pill")
                sw._host._reset_bar_pos_with_undo()  # type: ignore[union-attr]
                self.assertIsNotNone(sw._undo_toast)
                assert sw._undo_toast is not None
                self.assertTrue(sw._undo_toast.is_visible)
                self.assertFalse(flyout._undo_toast.is_visible)

                # Connect Hub standalone remove honors toast_cb (no double toast on popover)
                hub_toasts: list[str] = []
                cfg.antigravity_accounts = {"alex": {"display_name": "Alex"}}
                ok_rem = flyout._remove_quota_account_with_undo(
                    "antigravity",
                    "alex",
                    display_name="Alex",
                    toast_cb=lambda msg, _u: hub_toasts.append(msg),
                )
                self.assertTrue(ok_rem)
                self.assertEqual(hub_toasts, ["Removed Alex"])
                self.assertFalse(flyout._undo_toast.is_visible)

                # Connect Hub opens cleanly with mocked discover_local_providers (never blocks on os.walk)
                with patch("ui.discover_local_providers", return_value=[]):
                    flyout._open_connect_hub(focus_provider="claude_pro", expand_manual=True)
                    self.assertIsNotNone(flyout._sync_dialog)
                    flyout._sync_dialog.destroy()  # type: ignore[union-attr]
                    flyout._sync_dialog = None
            finally:
                sw.close()
                flyout.destroy()
        finally:
            tk_root.destroy()

    def test_real_glass_backdrop_config_palette_and_dropdown(self) -> None:
        from icons import render_color_swatch, render_dropdown_trigger
        from motion import FluentDropdown, apply_win11_backdrop
        from theme import GLASS_KEY

        self.assertEqual(GLASS_KEY, "#010203")

        # 1. Config persistence & normalization of glass_backdrop
        cfg_file = self.root / "glass_cfg.json"
        for mat in ("mica", "mica_alt", "acrylic", "solid"):
            cfg = AppConfig(bar_theme="glass", glass_backdrop=mat, bar_color="#1C1C1E")
            cfg.save(path=cfg_file)
            loaded = AppConfig.load(path=cfg_file)
            self.assertEqual(loaded.glass_backdrop, mat)
        bad_cfg = AppConfig(glass_backdrop="bogus_blur")
        bad_cfg.normalize()
        self.assertEqual(bad_cfg.glass_backdrop, "mica")

        # 2. WCAG AA >= 4.5:1 across all 4 backdrops in light & dark modes
        for mat in ("mica", "mica_alt", "acrylic", "solid"):
            for col in ("#1C1C1E", "#0F172A", "#D6B77E", "#F1F5F9"):
                pal = resolve_palette("glass", col, 0.90, glass_backdrop=mat)
                self.assertEqual(pal.glass_backdrop, mat)
                for surf in (pal.bg_root, pal.bg_elevated, pal.bg_pill):
                    self.assertGreaterEqual(contrast_ratio(pal.text_primary, surf), 4.5)
                    self.assertGreaterEqual(contrast_ratio(pal.text_secondary, surf), 4.5)
                    self.assertGreaterEqual(contrast_ratio(pal.text_muted, surf), 4.5)
                self.assertGreaterEqual(contrast_ratio(pal.accent_fg, pal.accent), 4.5)

        # 3. Unselected Frost swatch draws a visible border on light surface
        light_pal = resolve_palette("glass", "#F1F5F9", 0.95, glass_backdrop="mica")
        frost_im = render_color_swatch("#F1F5F9", selected=False, size=22, palette=light_pal)
        px_edge = frost_im.getpixel((1, 11))
        px_mid = frost_im.getpixel((11, 11))
        self.assertNotEqual(px_edge[:3], px_mid[:3], "Unselected Frost swatch must have a visible border")

        # 4. Trigger renders distinct images for all 5 states
        imgs = [render_dropdown_trigger("Mica", width=180, height=28, palette=light_pal, state=st) for st in ("default", "hover", "pressed", "focused", "disabled")]
        for im in imgs:
            self.assertEqual(im.size, (180, 28))
        self.assertNotEqual(imgs[0].tobytes(), imgs[1].tobytes())
        self.assertNotEqual(imgs[0].tobytes(), imgs[3].tobytes())
        self.assertNotEqual(imgs[0].tobytes(), imgs[4].tobytes())

        # 5. apply_win11_backdrop works on both framed & popup windows + FluentDropdown keyboard flow
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            framed = tk.Toplevel(tk_root)
            framed.geometry("320x200+50+50")
            framed.update()
            popup = tk.Toplevel(tk_root)
            popup.overrideredirect(True)
            popup.geometry("260x180+400+50")
            popup.update()
            for mat in ("mica", "mica_alt", "acrylic", "solid"):
                want_dark_key = "" if mat == "solid" else "#010203"
                want_light_key = "" if mat == "solid" else "#f2eef3"
                self.assertTrue(apply_win11_backdrop(framed, mat, is_light=False, solid_bg="#111317", is_popup=False), f"framed {mat} failed")
                self.assertEqual(str(framed.wm_attributes("-transparentcolor") or "").lower(), want_dark_key, f"framed {mat} transparentcolor mismatch")
                self.assertTrue(apply_win11_backdrop(popup, mat, is_light=True, solid_bg="#F5F7FA", is_popup=True), f"popup {mat} failed")
                self.assertEqual(str(popup.wm_attributes("-transparentcolor") or "").lower(), want_light_key, f"popup {mat} transparentcolor mismatch")

            picked: list[str] = []
            dd = FluentDropdown(
                framed,
                [("mica", "Mica", "Desktop tint"), ("mica_alt", "Mica Alt", "Tabbed tint"), ("acrylic", "Acrylic", "Frosted blur"), ("solid", "Solid", "Opaque")],
                value="mica",
                on_change=lambda v: picked.append(v),
                palette=light_pal,
                width=200,
                height=28,
            )
            dd.pack(anchor="w")
            framed.update()
            dd.open_popup()
            self.assertTrue(dd.is_open)
            assert dd._popup is not None
            dd._move_highlight(1)
            dd._select_highlighted()
            self.assertFalse(dd.is_open)
            self.assertEqual(dd.value, "mica_alt")
            self.assertEqual(picked, ["mica_alt"])
            dd.open_popup()
            self.assertTrue(dd.is_open)
            dd.close_popup()
            self.assertFalse(dd.is_open)
            dd.destroy()
            popup.destroy()
            framed.destroy()
        finally:
            tk_root.destroy()

    def test_settings_alignment_scrollregion_hover_and_5h_global_pill_mode(self) -> None:
        from models import AccountQuotaRow, WindowQuotaState
        from settings_window import SettingsActions, SettingsWindow

        # 1. Config.normalize heals stale provider_prefs["pill_mode"] == "5h_weekly"
        cfg = AppConfig(
            bar_theme="glass",
            glass_backdrop="mica",
            bar_color="#F1F5F9",
            pill_readout_mode="5h",
            antigravity_accounts={"alex": {"display_name": "Alex", "pill_mode": "global"}},
            provider_prefs={"antigravity::alex": {"pill_mode": "5h_weekly"}},
        )
        cfg.normalize()
        self.assertEqual(cfg.provider_prefs["antigravity::alex"]["pill_mode"], "global")

        # 2. Global readout mode "5h" renders 5h-only (no W line) on ALL pill slots
        ag = AccountQuotaRow(
            row_key="antigravity::alex", provider="antigravity", account_id="alex",
            display_name="Antigravity · Alex", short_label="AG1", accent_color="#5B9CF6",
            status_word="Live", is_primary=True, is_active_account=True, pill_mode="global",
            w5h=WindowQuotaState(window_key="5h", left_percent=80.0, used_percent=20.0, dot_color="green", state="live"),
            w7d=WindowQuotaState(window_key="7d", left_percent=60.0, used_percent=40.0, dot_color="green", state="live"),
        )
        cl = AccountQuotaRow(
            row_key="claude_pro::primary", provider="claude_pro", account_id="primary",
            display_name="Claude Pro", short_label="CL1", accent_color="#D97757",
            status_word="Live", is_primary=False, is_active_account=True, pill_mode="global",
            w5h=WindowQuotaState(window_key="5h", left_percent=90.0, used_percent=10.0, dot_color="green", state="live"),
            w7d=WindowQuotaState(window_key="7d", left_percent=70.0, used_percent=30.0, dot_color="green", state="live"),
        )
        for r in (ag, cl):
            top, bot, _dot = format_pill_slot_lines(r, cfg)
            self.assertEqual(top, r.short_label)
            self.assertIn("5H", bot)
            self.assertNotIn("W ", bot)

        # 3. scrollregion[1] == 0, single-hover sidebar invariant, flush-left controls, and swatch preserves glass
        tk_root = tk.Tk()
        tk_root.withdraw()
        flyout = MonitorFlyout(
            root=tk_root,
            config=cfg,
            get_anchor_rect=lambda: (1328, 1032, 1600, 1068),
            on_range_change=lambda r: setattr(cfg, "time_range", r),
            on_refresh=lambda: None,
            on_toggle_pin=lambda: None,
            on_save_settings=lambda _c, _s: None,
            on_reset_bar_pos=lambda: None,
            on_quit=lambda: None,
            get_startup_state=lambda: False,
        )
        rep = AggregatedReport(
            generated_at=time.time(), time_range="5h", scan_duration_ms=4.0,
            total_tokens=1000, total_cost_usd=0.0, any_active=True, agents=[], account_rows=[ag, cl],
        )
        sw = SettingsWindow(
            root=tk_root,
            flyout=flyout,
            actions=SettingsActions(
                select_theme=lambda t, c: (setattr(cfg, "bar_theme", t), c and setattr(cfg, "bar_color", c), flyout.apply_theme(render_body=True)),
                select_backdrop=lambda b: (setattr(cfg, "glass_backdrop", b), setattr(cfg, "bar_theme", "color" if b == "solid" else "glass"), flyout.apply_theme(render_body=True)),
                select_display_mode=lambda _m: None,
                select_range=lambda _r: None,
                toggle_bar=lambda: None,
                get_bar_visible=lambda: True,
                toggle_pin=lambda: None,
                get_pinned=lambda: False,
                toggle_startup=lambda: None,
                get_startup=lambda: False,
                open_data_dir=lambda: None,
                claude_sign_in=lambda *a, **k: "primary",
                claude_sign_out=lambda *a, **k: None,
                claude_refresh=lambda *a, **k: None,
                get_claude_status=lambda: None,
                get_claude_statuses=lambda: {},
                claude_restore=lambda *a, **k: False,
            ),
        )
        try:
            flyout.update_report(rep)
            flyout.show()
            flyout.win.update()
            for tab in ("priority", "limit", "usage"):
                cfg.active_tab = tab
                flyout._render_body()
                flyout.win.update()
                sr = str(flyout.canvas.cget("scrollregion")).split()
                if len(sr) == 4:
                    self.assertEqual(int(float(sr[1])), 0, f"Popover scrollregion y0 != 0 on {tab}: {sr}")

            sw.open("general")
            sw.win.update()  # type: ignore[union-attr]
            # Single-hover invariant across sidebar rows
            gen_row = sw._nav_rows["general"]["row"]
            about_row = sw._nav_rows["about"]["row"]
            gen_row.event_generate("<Enter>")
            sw.win.update_idletasks()  # type: ignore[union-attr]
            self.assertEqual(sw._hovered_nav_key, "general")
            about_row.event_generate("<Enter>")
            sw.win.update_idletasks()  # type: ignore[union-attr]
            self.assertEqual(sw._hovered_nav_key, "about")
            about_row.event_generate("<Leave>", x=-50, y=-50)
            sw.win.update_idletasks()  # type: ignore[union-attr]
            self.assertIsNone(sw._hovered_nav_key)

            # Flush-left controls + scrollregion y0 == 0 across General, Taskbar pill, Providers
            for page_key in ("general", "pill", "providers"):
                sw._switch(page_key)
                sw.win.update()  # type: ignore[union-attr]
                assert sw._canvas is not None and sw._page_inner is not None
                sr = str(sw._canvas.cget("scrollregion")).split()
                if len(sr) == 4:
                    self.assertEqual(int(float(sr[1])), 0, f"Settings scrollregion y0 != 0 on {page_key}: {sr}")
                for ch in sw._page_inner.winfo_children():
                    self.assertLessEqual(ch.winfo_x(), 2, f"Control container not flush-left on {page_key}")

            # Swatch click on Taskbar pill preserves bar_theme == "glass"
            sw._switch("pill")
            sw.win.update()  # type: ignore[union-attr]
            flyout._pick_theme_swatch("#D6B77E")
            self.assertEqual(cfg.bar_theme, "glass")
            self.assertEqual(cfg.bar_color, "#D6B77E")
        finally:
            sw.close()
            flyout.destroy()
            tk_root.destroy()

    def test_unified_headroom_style_wcag_nontext_and_reduced_motion(self) -> None:
        from config import APP_TITLE
        from motion import FluentDropdown, SpringAnimator, animate_fade_slide, animate_window_alpha, set_reduced_motion_override
        from theme import GLASS_KEY, LIGHT_GLASS_KEY, glass_key_for, parse_hex_rgb, set_high_contrast_override

        # 1. Dual-polarity glass keys & unified Headroom brand
        self.assertEqual(GLASS_KEY, "#010203")
        self.assertEqual(LIGHT_GLASS_KEY, "#F2EEF3")
        self.assertEqual(glass_key_for(False), GLASS_KEY)
        self.assertEqual(glass_key_for(True), LIGHT_GLASS_KEY)
        self.assertEqual(APP_TITLE, "AI Usage Monitor")

        # 2. WCAG 1.4.11 non-text contrast: border_control >= 3.0:1 across Light/Dark & all glass modes
        for mat in ("mica", "mica_alt", "acrylic", "solid"):
            for col in ("#1C1C1E", "#0F172A", "#D6B77E", "#F1F5F9"):
                pal = resolve_palette("glass", col, 0.90, glass_backdrop=mat)
                if pal.is_light:
                    self.assertNotEqual(pal.bg_root.upper(), LIGHT_GLASS_KEY.upper())
                for surf in (pal.bg_root, pal.bg_elevated, pal.bg_pill, pal.bg_input):
                    self.assertGreaterEqual(
                        contrast_ratio(pal.border_control, surf),
                        3.0,
                        f"border_control failed 3:1 on {mat}/{col}/{surf}",
                    )

        # 3. High Contrast mode forces solid backdrop & >= 4.5:1 border_control
        set_high_contrast_override(True)
        try:
            hc_pal = resolve_palette("glass", "#F1F5F9", 0.90, glass_backdrop="acrylic")
            self.assertEqual(hc_pal.glass_backdrop, "solid")
            self.assertGreaterEqual(contrast_ratio(hc_pal.border_control, hc_pal.bg_elevated), 4.5)
        finally:
            set_high_contrast_override(None)

        # 4. prefers_reduced_motion() snaps SpringAnimator, animate_fade_slide, animate_window_alpha immediately
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            set_reduced_motion_override(True)
            sp_done: list[float] = []
            sp = SpringAnimator(tk_root, initial=0.0, on_update=lambda v: sp_done.append(v))
            sp.animate_to(1.0)
            self.assertEqual(sp.value, 1.0)
            self.assertEqual(sp_done[-1], 1.0)
            sp.destroy()

            lbl = tk.Label(tk_root, text="err")
            fs_done: list[tuple[float, int]] = []
            animate_fade_slide(lbl, mode="in", on_frame=lambda p, dy: fs_done.append((p, dy)))
            self.assertEqual(fs_done[-1], (1.0, 0))

            tw = tk.Toplevel(tk_root)
            tw.overrideredirect(True)
            tw.geometry("120x80+20+20")
            tw.update()
            alpha_done: list[bool] = []
            animate_window_alpha(tw, 0.0, 1.0, on_complete=lambda: alpha_done.append(True))
            self.assertEqual(alpha_done, [True])
            self.assertEqual(float(tw.attributes("-alpha")), 1.0)

            # 5. FluentDropdown same-tick keyboard reopen after <Return>
            light_pal = resolve_palette("glass", "#F1F5F9", 0.95, glass_backdrop="mica")
            picked: list[str] = []
            dd = FluentDropdown(
                tw,
                [("mica", "Mica", "Desktop"), ("acrylic", "Acrylic", "Frost")],
                value="mica",
                on_change=lambda v: picked.append(v),
                palette=light_pal,
                width=160,
                height=28,
            )
            dd.pack()
            tw.update()
            dd.open_popup()
            self.assertTrue(dd.is_open)
            dd._move_highlight(1)
            dd._select_highlighted()
            self.assertFalse(dd.is_open)
            self.assertEqual(picked, ["acrylic"])
            dd.open_popup()
            self.assertTrue(dd.is_open)
            dd.close_popup(restore_focus=True)
            self.assertFalse(dd.is_open)
            dd.destroy()
            tw.destroy()
        finally:
            set_reduced_motion_override(None)
            tk_root.destroy()

    def test_keyboard_controls_error_states_and_upgrades_10_to_12(self) -> None:
        from claude_live import ClaudeLiveStatus
        from settings_ui import build_privacy_receipt, redact_sensitive_text
        from settings_window import SettingsActions, SettingsWindow
        from ui import format_cache_warmth, format_handoff_brief

        # Upgrade #10: Prompt-Cache Warmth Timer (<300s shown, >=300s or absent hidden)
        now = 10_000.0
        self.assertEqual(format_cache_warmth(0.0, now=now), "")
        self.assertEqual(format_cache_warmth(now - 301.0, now=now), "")
        warm = format_cache_warmth(now - 80.0, now=now)
        self.assertIn("Cache warm", warm)
        self.assertIn("3m 40s", warm)

        # Upgrade #11: Smart Switch handoff brief redacts secrets and emails
        advice = {
            "source_label": "CL1 user@example.com",
            "target_label": "CL2 sk-secretkey1234567890",
            "runway_text": "out in 18m",
            "target_left_pct": 84.0,
        }
        brief = format_handoff_brief(advice, None)
        self.assertIn("AI Usage Monitor Handoff Brief", brief)
        self.assertNotIn("user@example.com", brief)
        self.assertNotIn("sk-secretkey1234567890", brief)
        self.assertIn("84% left", brief)
        self.assertEqual(redact_sensitive_text("token=abc123"), "[redacted]")

        # Upgrade #12: Live Privacy & Credential Receipt detects 0 secrets in clean config JSON
        clean_cfg = self.root / "clean_cfg.json"
        cfg = AppConfig(bar_theme="glass", bar_color="#1C1C1E")
        cfg.save(path=clean_cfg)
        receipt = dict(build_privacy_receipt(cfg, config_path=clean_cfg))
        self.assertEqual(receipt["data/config.json"], "0 secrets stored")
        self.assertEqual(receipt["~/.claude/settings.json"], "Read-only (never modified)")
        self.assertEqual(receipt["Cookies & .credentials.json"], "Never read")
        self.assertIn("Credential Manager", receipt)

        # Non-color-only Claude Pro error header + keyboard operability on Settings controls
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (900, 1000, 1180, 1036),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            err_status = ClaudeLiveStatus(
                account_id="primary",
                display_name="Claude Primary",
                signed_in=True,
                email="test@example.com",
                last_error="Claude returned HTTP 429: rate limited",
            )
            sw = SettingsWindow(
                root=tk_root,
                flyout=flyout,
                actions=SettingsActions(
                    select_theme=lambda _t, _c: None,
                    select_display_mode=lambda _m: None,
                    select_range=lambda _r: None,
                    toggle_bar=lambda: None,
                    get_bar_visible=lambda: True,
                    toggle_pin=lambda: None,
                    get_pinned=lambda: False,
                    toggle_startup=lambda: None,
                    get_startup=lambda: False,
                    open_data_dir=lambda: None,
                    claude_sign_in=lambda *_a: None,
                    claude_sign_out=lambda *_a: None,
                    claude_refresh=lambda *_a: None,
                    get_claude_status=lambda: err_status,
                    get_claude_statuses=lambda: {"primary": err_status},
                    claude_restore=lambda *_a: False,
                ),
            )
            sw.open("claude")
            sw.win.update()  # type: ignore[union-attr]

            def _all_texts(w: tk.Misc) -> list[str]:
                out: list[str] = []
                for ch in w.winfo_children():
                    if isinstance(ch, tk.Label):
                        out.append(str(ch.cget("text")))
                    out.extend(_all_texts(ch))
                return out

            texts = " | ".join(_all_texts(sw.win))  # type: ignore[arg-type]
            self.assertIn("Sync error · test@example.com", texts)
            self.assertNotIn("Connected to test@example.com", texts)
            assert sw._search_clear_btn is not None
            self.assertEqual(int(sw._search_clear_btn.cget("takefocus")), 0)
            self.assertEqual(int(sw._search_clear_btn.cget("highlightthickness")), 0)
            sw._search_is_placeholder = False
            sw._search_var.set("mica")
            sw.win.update()  # type: ignore[union-attr]
            self.assertEqual(int(sw._search_clear_btn.cget("takefocus")), 1)
            self.assertEqual(int(sw._search_clear_btn.cget("highlightthickness")), 1)
            sw._search_var.set("")
            sw.win.update()  # type: ignore[union-attr]
            self.assertEqual(int(sw._search_clear_btn.cget("takefocus")), 0)

            # Verify Taskbar pill page exposes takefocus=1 swatches & slider
            sw._switch("pill")
            sw.win.update()  # type: ignore[union-attr]

            def _find_focusables(w: tk.Misc) -> list[tk.Label]:
                res: list[tk.Label] = []
                for ch in w.winfo_children():
                    if isinstance(ch, tk.Label) and str(ch.cget("takefocus")) == "1":
                        res.append(ch)
                    res.extend(_find_focusables(ch))
                return res

            focus_lbls = _find_focusables(sw._page_inner)  # type: ignore[arg-type]
            self.assertGreaterEqual(len(focus_lbls), 6, "Expected 5 swatches + opacity slider to be keyboard focusable")

            # Verify About page displays PRIVACY & STORAGE receipt
            sw._switch("about")
            sw.win.update()  # type: ignore[union-attr]
            about_texts = " | ".join(_all_texts(sw._page_inner))  # type: ignore[arg-type]
            self.assertIn("AI Usage Monitor", about_texts)
            self.assertNotIn("Headroom", about_texts)
            self.assertNotIn("headroom", about_texts.lower())
            self.assertIn("PRIVACY & STORAGE", about_texts)
            self.assertIn("0 secrets stored", about_texts)

            sw.close()
            flyout.destroy()
        finally:
            tk_root.destroy()

    def test_zero_tofu_single_tab_single_surface_zero_black_corners(self) -> None:
        from icons import finalize_for_surface, render_nav_icon, render_rounded_panel_bg
        from models import AccountQuotaRow, WindowQuotaState
        from motion import FluentDropdown
        from settings_window import PAGE_KEYS, SettingsActions, SettingsWindow
        from theme import GLASS_KEY, LIGHT_GLASS_KEY, glass_key_for, parse_hex_rgb

        # (a) Zero tofu Unicode glyphs in UI/Settings/motion source files
        tofu_chars = set("\u2713\u2733\u2699\u25ad\u25c9\u266a\u2195\u24d8\u2315\u25b8\u25be")
        repo_root = Path(__file__).resolve().parent.parent
        for fname in ("settings_window.py", "settings_ui.py", "motion.py", "ui.py"):
            src = (repo_root / fname).read_text(encoding="utf-8")
            bad = [c for c in tofu_chars if c in src]
            self.assertEqual(bad, [], f"Tofu glyph(s) found in {fname}: {bad}")

        # (b) All 12 vector nav icons render valid non-empty RGBA images
        icon_kinds = (
            "claude", "general", "pill", "providers", "alerts", "order",
            "about", "search", "close", "check", "chevron_right", "chevron_down",
        )
        for kind in icon_kinds:
            im = render_nav_icon(kind, size=16, color="#E2E8F0")
            self.assertEqual(im.size, (16, 16))
            self.assertGreater(max(px[3] for px in im.get_flattened_data()), 128, f"Empty icon: {kind}")

        # (c) finalize_for_surface on Dark (#010203) & Light (#EFEFF2) glass keys
        for key_col, fill_col, border_col in (
            (GLASS_KEY, "#181B21", "#3A414E"),
            (LIGHT_GLASS_KEY, "#FFFFFF", "#94A3B8"),
        ):
            panel = render_rounded_panel_bg(120, 48, fill=fill_col, border=border_col, radius=8, surface_bg=key_col)
            pixels = list(panel.get_flattened_data())
            alphas = {px[3] for px in pixels}
            self.assertTrue(alphas.issubset({0, 255}), f"Non-binary alpha on {key_col}: {alphas}")
            for cx, cy in ((0, 0), (119, 0), (0, 47), (119, 47)):
                self.assertEqual(panel.getpixel((cx, cy))[3], 0, f"Corner not transparent on {key_col}")
            near_black_opaque = [
                px for px in pixels
                if px[3] == 255 and px[0] < 12 and px[1] < 12 and px[2] < 12
            ]
            self.assertEqual(near_black_opaque, [], f"Near-black opaque corner bleed on {key_col}")

        # Sanity: finalize_for_surface is a no-op for solid surfaces
        solid_im = render_rounded_panel_bg(24, 24, fill="#181B21", border="#3A414E", radius=6, surface_bg="#111317")
        self.assertEqual(finalize_for_surface(solid_im, "#111317"), solid_im)

        # (d)-(f) Full SettingsWindow + Popover UI invariants
        cfg = AppConfig(bar_theme="glass", glass_backdrop="mica", bar_color="#1C1C1E", active_tab="priority")
        ag0 = AccountQuotaRow(
            row_key="antigravity::primary",
            provider="antigravity",
            account_id="primary",
            display_name="Antigravity · Primary",
            short_label="AG1",
            accent_color="#5B9CF6",
            pool_kind="gemini",
            is_active_account=True,
            is_primary=True,
            status_word="Connected",
            w5h=WindowQuotaState(window_key="5h", used_percent=100.0, left_percent=0.0, state="live", dot_color="red"),
            w7d=WindowQuotaState(window_key="7d", used_percent=None, left_percent=None, state="unsynced", dot_color="grey"),
        )
        cl_ok = AccountQuotaRow(
            row_key="claude_pro::primary",
            provider="claude_pro",
            account_id="primary",
            display_name="Claude Pro",
            short_label="CL1",
            accent_color="#D97757",
            pool_kind="primary",
            is_active_account=True,
            is_primary=True,
            status_word="Live · Max",
            w5h=WindowQuotaState(window_key="5h", used_percent=6.0, left_percent=94.0, state="live", dot_color="green"),
            w7d=WindowQuotaState(window_key="7d", used_percent=10.0, left_percent=90.0, state="live", dot_color="green"),
        )
        rep = AggregatedReport(
            generated_at=time.time(),
            time_range="5h",
            scan_duration_ms=2.0,
            total_tokens=0,
            total_cost_usd=0.0,
            any_active=True,
            agents=[],
            account_rows=[ag0, cl_ok],
        )

        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (900, 1000, 1200, 1036),
                on_range_change=lambda r: setattr(cfg, "time_range", r),
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            sw = SettingsWindow(
                root=tk_root,
                flyout=flyout,
                actions=SettingsActions(
                    select_theme=lambda t, c: (setattr(cfg, "bar_theme", t), c and setattr(cfg, "bar_color", c), flyout.apply_theme(render_body=True)),
                    select_backdrop=lambda b: (setattr(cfg, "glass_backdrop", b), setattr(cfg, "bar_theme", "color" if b == "solid" else "glass"), flyout.apply_theme(render_body=True)),
                    select_display_mode=lambda _m: None,
                    select_range=lambda _r: None,
                    toggle_bar=lambda: None,
                    get_bar_visible=lambda: True,
                    toggle_pin=lambda: None,
                    get_pinned=lambda: False,
                    toggle_startup=lambda: None,
                    get_startup=lambda: False,
                    open_data_dir=lambda: None,
                    claude_sign_in=lambda *_a: None,
                    claude_sign_out=lambda *_a: None,
                    claude_refresh=lambda *_a: None,
                    get_claude_status=lambda: None,
                    get_claude_statuses=lambda: {},
                    claude_restore=lambda *_a: False,
                ),
            )
            try:
                flyout.update_report(rep)
                # (f) Healthy Claude Pro bar uses emerald status_healthy (never warning orange)
                self.assertEqual(flyout._bar_color_for_row(cl_ok, "green", "94%"), flyout._palette.status_healthy)
                # Popover control_bar is always hidden in 2-tab wireframe
                for tab in ("priority", "30d", "lifetime", "usage"):
                    cfg.active_tab = tab
                    flyout._render_body()
                    self.assertFalse(bool(flyout.control_bar.winfo_manager()))

                # AG1 0% shows non-color-only "Limit reached" + "Sync" chip on 5h & 7d
                cfg.active_tab = "priority"
                flyout._render_body()
                def _walk_texts(w: tk.Misc) -> list[str]:
                    res: list[str] = []
                    for ch in w.winfo_children():
                        if isinstance(ch, tk.Label):
                            res.append(str(ch.cget("text") or getattr(ch, "_action_text", "")))
                        res.extend(_walk_texts(ch))
                    return res
                p_texts = _walk_texts(flyout.body_frame)
                self.assertIn("Limit reached", p_texts)
                self.assertIn("Sync", p_texts)

                # Unknown "-" progress bar renders empty muted track (never 100% filled)
                empty_bar = render_pill_progress(0.0, width=100, height=6, palette=flyout._palette, fill_used=False)
                mid_px = empty_bar.getpixel((50, 3))
                self.assertEqual(mid_px[:3], parse_hex_rgb(flyout._palette.border_outer), "Unknown '-' bar must render empty track")

                # (d)-(e) SettingsWindow full-window glass, carded nav, General single dropdown, Pill no duplicate dropdown
                def _count_dropdowns(w: tk.Misc) -> int:
                    cnt = 0
                    for ch in w.winfo_children():
                        if isinstance(ch, tk.Label) and str(ch.cget("takefocus")) == "1":
                            b = ch.bind("<Down>")
                            if b:
                                cnt += 1
                        cnt += _count_dropdowns(ch)
                    return cnt

                sw.open("general")
                sw.win.update()  # type: ignore[union-attr]
                key_dark = glass_key_for(False).upper()
                assert sw._sidebar is not None and sw._main is not None and sw._nav_list_frame is not None
                self.assertEqual(str(sw._sidebar.cget("bg")).upper(), key_dark)
                self.assertEqual(str(sw._main.cget("bg")).upper(), key_dark)
                self.assertEqual(str(sw._nav_list_frame.cget("bg")).upper(), key_dark)
                gen_texts = _walk_texts(sw._page_inner)  # type: ignore[arg-type]
                self.assertIn("WINDOW SURFACE", gen_texts)
                self.assertIn("COLOR TINT", gen_texts)
                self.assertNotIn("APP THEME", [t.upper() for t in gen_texts])
                self.assertNotIn("TRANSPARENT", [t.upper() for t in gen_texts])
                self.assertEqual(_count_dropdowns(sw._page_inner), 1)  # type: ignore[arg-type]
                # Single theme/surface switcher lives strictly in General (no duplicate in sidebar footer)
                self.assertIsNone(sw._footer_surface_dd)
                self.assertIsNone(sw._footer_polarity_lbl)

                # Swatch click preserves bar_theme == "glass"
                flyout._pick_theme_swatch("#F1F5F9")
                self.assertEqual(cfg.bar_theme, "glass")
                self.assertEqual(cfg.bar_color, "#F1F5F9")

                # All 6 provider-neutral pages render flush-left with scrollregion y0 == 0
                self.assertEqual(PAGE_KEYS, ["general", "pill", "providers", "alerts", "order", "about"])
                for pk in PAGE_KEYS:
                    sw._switch(pk)
                    sw.win.update()  # type: ignore[union-attr]
                    assert sw._canvas is not None and sw._page_inner is not None
                    sr = str(sw._canvas.cget("scrollregion")).split()
                    if len(sr) == 4:
                        self.assertEqual(int(float(sr[1])), 0, f"scrollregion y0 != 0 on {pk}: {sr}")
                    for ch in sw._page_inner.winfo_children():
                        self.assertLessEqual(ch.winfo_x(), 2, f"Not flush-left on {pk}")
                    if pk == "pill":
                        pill_texts = _walk_texts(sw._page_inner)
                        self.assertNotIn("GLASS MATERIAL", [t.upper() for t in pill_texts])
                        self.assertIn("WIDGET STYLE", [t.upper() for t in pill_texts])
                        self.assertEqual(_count_dropdowns(sw._page_inner), 0)
            finally:
                sw.close()
                flyout.destroy()
        finally:
            tk_root.destroy()

    def test_true_glass_cards_backdrop_plate_and_zero_passthrough(self) -> None:
        from icons import render_circle_button, render_rounded_button, render_rounded_panel_bg, render_segmented_control_animated
        from models import AccountQuotaRow, WindowQuotaState
        from motion import GlassBackdropPlate
        from theme import GLASS_KEY, LIGHT_GLASS_KEY, glass_key_for

        # (2) Glass card interior is transparent alpha==0 with opaque hairline border & near_black==0
        for key_col, border_col in ((GLASS_KEY, "#434750"), (LIGHT_GLASS_KEY, "#94A3B8")):
            panel = render_rounded_panel_bg(120, 48, fill=key_col, border=border_col, radius=8, surface_bg=key_col)
            self.assertEqual(panel.getpixel((60, 24))[3], 0, f"Card interior not transparent for {key_col}")
            self.assertEqual(panel.getpixel((0, 0))[3], 0, f"Corner not transparent for {key_col}")
            self.assertEqual(panel.getpixel((60, 0))[3], 255, f"Top hairline border missing for {key_col}")
            near_black = [px for px in panel.get_flattened_data() if px[3] == 255 and px[0] < 12 and px[1] < 12 and px[2] < 12]
            self.assertEqual(near_black, [], f"Near-black opaque fringe on {key_col}")

        # (3) Glass segmented control has transparent idle track + opaque active pill + near_black==0
        pal_d = resolve_palette("glass", "#1C1C1E", 0.90, glass_backdrop="acrylic")
        seg = render_segmented_control_animated(
            [("a", "5h & 7d"), ("b", "30d"), ("c", "All"), ("d", "Usage")],
            pill_pos_float=0.0,
            width=324,
            height=32,
            palette=pal_d,
            outer_fill=GLASS_KEY,
            surface_bg=GLASS_KEY,
        )
        # Far-right idle cell interior (away from text "Usage") stays transparent
        self.assertEqual(seg.getpixel((310, 8))[3], 0, "Idle segmented track should be transparent on glass")
        # Active pill area (first segment, above label baseline) is opaque
        self.assertEqual(seg.getpixel((18, 6))[3], 255, "Active frosted pill should be opaque")

        # (3b) Glass footer icon buttons & secondary action buttons: transparent at rest, frosted on hover, cobalt stays solid
        cbtn_idle = render_circle_button("connect", 28, active=False, hovered=False, palette=pal_d, surface_bg=GLASS_KEY)
        self.assertEqual(cbtn_idle.getpixel((5, 5))[3], 0, "Glass footer button interior should be transparent at rest")
        self.assertEqual(sorted({px[3] for px in cbtn_idle.get_flattened_data()}), [0, 255])
        nb_cbtn = [px for px in cbtn_idle.get_flattened_data() if px[3] == 255 and px[0] < 12 and px[1] < 12 and px[2] < 12]
        self.assertEqual(nb_cbtn, [], "Near-black opaque fringe on glass footer button")
        cbtn_hov = render_circle_button("connect", 28, active=False, hovered=True, palette=pal_d, surface_bg=GLASS_KEY)
        self.assertEqual(cbtn_hov.getpixel((5, 5))[3], 255, "Glass footer button should frost opaque on hover")
        cbtn_gear = render_circle_button("settings", 28, active=False, hovered=False, palette=pal_d, surface_bg=GLASS_KEY)
        self.assertEqual(cbtn_gear.getpixel((14, 14))[3], 0, "Glass settings gear hole should be transparent")

        rbtn_idle = render_rounded_button("Sync", 46, 20, pal_d.bg_pill, pal_d.accent, border=pal_d.border_outer, palette=pal_d, surface_bg=GLASS_KEY)
        self.assertEqual(rbtn_idle.getpixel((6, 4))[3], 0, "Secondary glass button interior should be transparent at rest")
        rbtn_hov = render_rounded_button("Sync", 46, 20, pal_d.bg_pill, pal_d.accent, border=pal_d.border_outer, state="hover", palette=pal_d, surface_bg=GLASS_KEY)
        self.assertEqual(rbtn_hov.getpixel((6, 4))[3], 255, "Secondary glass button should frost opaque on hover")
        rbtn_cta = render_rounded_button("Save", 46, 20, pal_d.accent, pal_d.accent_fg, palette=pal_d, surface_bg=GLASS_KEY)
        self.assertEqual(rbtn_cta.getpixel((6, 4))[3], 255, "Primary cobalt CTA should stay solid opaque")

        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            # (1) GlassBackdropPlate applies mica/mica_alt/acrylic without -transparentcolor & hides in solid
            plate = GlassBackdropPlate(tk_root)
            try:
                for mat in ("mica", "mica_alt", "acrylic"):
                    self.assertTrue(plate.apply(mat, is_light=False, tint_hex="#1C1C1E", opacity=0.90))
                    assert plate.win is not None
                    self.assertEqual(str(plate.win.wm_attributes("-transparentcolor") or ""), "")
                self.assertFalse(plate.apply("solid", is_light=False, tint_hex="#1C1C1E", opacity=0.90))
            finally:
                plate.destroy()

            # (4) Live MonitorFlyout in Dark & Light Acrylic + click forwarding + hide/destroy cleanup
            cfg = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#1C1C1E", active_tab="priority")
            ag = AccountQuotaRow(
                row_key="antigravity::primary",
                provider="antigravity",
                account_id="primary",
                display_name="Antigravity · Primary",
                short_label="AG1",
                accent_color="#5B9CF6",
                pool_kind="gemini",
                is_active_account=True,
                is_primary=True,
                status_word="Connected",
                w5h=WindowQuotaState(window_key="5h", used_percent=20.0, left_percent=80.0, state="live", dot_color="green"),
                w7d=WindowQuotaState(window_key="7d", used_percent=10.0, left_percent=90.0, state="live", dot_color="green"),
            )
            rep = AggregatedReport(
                generated_at=time.time(),
                time_range="5h",
                scan_duration_ms=2.0,
                total_tokens=0,
                total_cost_usd=0.0,
                any_active=True,
                agents=[],
                account_rows=[ag],
            )
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (900, 1000, 1220, 1036),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            try:
                flyout.update_report(rep)
                self.assertEqual(flyout._card_surface_bg(flyout._palette), glass_key_for(False))
                flyout.show()
                flyout.win.update()
                self.assertGreater(flyout.get_backdrop_hwnd(), 0)
                assert flyout._backdrop_plate.win is not None
                self.assertTrue(bool(flyout._backdrop_plate.win.winfo_viewable()))

                # ensure_on_top() must never destroy the companion backdrop plate
                cfg.pinned = True
                flyout.ensure_on_top()
                self.assertGreater(flyout.get_backdrop_hwnd(), 0)
                self.assertIsNotNone(flyout._backdrop_plate.win)
                cfg.pinned = False

                # Click forwarding fires callback over registered target bbox and footer/body glass buttons
                fired: list[bool] = []
                dummy_row = tk.Frame(flyout.body_frame, bg=glass_key_for(False), width=120, height=30)
                dummy_row.pack()
                flyout.win.update()
                flyout._glass_click_targets.append((dummy_row, lambda: fired.append(True)))
                rx = dummy_row.winfo_rootx() + 10
                ry = dummy_row.winfo_rooty() + 10
                flyout._on_plate_click(rx, ry)
                self.assertEqual(fired, [True])

                btn_fired: list[str] = []
                hover_states: list[bool] = []
                gbtn = tk.Label(flyout.body_frame, bg=glass_key_for(False), width=10, height=2)
                gbtn.pack()
                flyout.win.update()
                flyout._glass_btn_targets.append((gbtn, lambda: btn_fired.append("body"), lambda v: hover_states.append(v)))
                gx = gbtn.winfo_rootx() + 4
                gy = gbtn.winfo_rooty() + 4
                flyout._on_plate_motion(gx, gy)
                self.assertEqual(hover_states[-1], True)
                flyout._on_plate_click(gx, gy)
                self.assertEqual(btn_fired, ["body"])

                orig_conn = flyout._footer_btn_cmds["connect"]
                flyout._footer_btn_cmds["connect"] = lambda: btn_fired.append("footer")
                try:
                    fb = flyout._footer_btns["connect"]
                    fx = fb.winfo_rootx() + 6
                    fy = fb.winfo_rooty() + 6
                    flyout._on_plate_motion(fx, fy)
                    self.assertTrue(flyout._footer_btn_state["connect"]["hover"])
                    flyout._on_plate_click(fx, fy)
                    self.assertEqual(btn_fired, ["body", "footer"])
                    flyout._on_plate_motion(0, 0)
                    self.assertFalse(flyout._footer_btn_state["connect"]["hover"])
                finally:
                    flyout._footer_btn_cmds["connect"] = orig_conn

                # Win32 WindowFromPoint inside Quota Accounts card hits flyout or plate (never desktop behind)
                if sys.platform == "win32":
                    import ctypes
                    import ctypes.wintypes
                    import os
                    pt = ctypes.wintypes.POINT(
                        flyout.win.winfo_rootx() + 160,
                        flyout.win.winfo_rooty() + 140,
                    )
                    hit = int(ctypes.windll.user32.WindowFromPoint(pt))
                    pid = ctypes.wintypes.DWORD(0)
                    ctypes.windll.user32.GetWindowThreadProcessId(hit, ctypes.byref(pid))
                    self.assertEqual(pid.value, os.getpid(), f"Glass card leaked click-through (hit pid={pid.value})")

                # Switch to Light Acrylic
                cfg.bar_color = "#F1F5F9"
                flyout.apply_theme(render_body=True)
                flyout.win.update()
                self.assertEqual(flyout._card_surface_bg(flyout._palette), glass_key_for(True))

                # hide() hides backdrop plate cleanly
                flyout.hide(immediate=True)
                self.assertFalse(bool(flyout._backdrop_plate.win.winfo_viewable()))
            finally:
                flyout.destroy()
                self.assertIsNone(flyout._backdrop_plate.win)
        finally:
            tk_root.destroy()

    def test_two_tab_wireframe_usage_trend_chart_and_projects_breakdown(self) -> None:
        from collectors.base import CollectorResult
        from icons import render_usage_trend_chart
        from models import TimeBucket, UsageEvent
        from theme import GLASS_KEY, LIGHT_GLASS_KEY

        now = 1_796_712_000.0
        evs_claude = [
            UsageEvent("claude", now - 1800, "claude-sonnet-4", input_tokens=4000, output_tokens=1000, session_id="s1", project="alpha-app"),
            UsageEvent("claude", now - 1200, "claude-sonnet-4", input_tokens=3000, output_tokens=1000, session_id="s2", project=""),
            UsageEvent("claude", now - 3 * 86400, "claude-sonnet-4", input_tokens=8000, output_tokens=2000, session_id="s3", project="beta-lib"),
            UsageEvent("claude", now - 12 * 86400, "claude-sonnet-4", input_tokens=10000, output_tokens=2000, session_id="s4", project="gamma-svc"),
            UsageEvent("claude", now - 45 * 86400, "claude-sonnet-4", input_tokens=20000, output_tokens=5000, session_id="s5", project="delta-old"),
        ]
        evs_codex = [
            UsageEvent("codex", now - 900, "o4-mini", input_tokens=2000, output_tokens=500, session_id="c1", project="alpha-app"),
        ]

        class _StubCol:
            def __init__(self, aid: str, dname: str, evs: list[UsageEvent]) -> None:
                self.agent_id = aid
                self._res = CollectorResult(
                    agent_id=aid,
                    display_name=dname,
                    badge=aid[:2].upper(),
                    accent_color="#D97757" if aid == "claude" else "#10A37F",
                    status="Active",
                    is_active=True,
                    has_logs=True,
                    events=evs,
                )

            def collect(self, _cache, _procs, extra_paths=None):
                return self._res

        cfg = AppConfig(enabled_providers=["claude", "codex"], active_tab="usage", time_range="5h")
        agg = UsageAggregator(
            cache=FileEventCache(self.root / "t22_cache.json"),
            collectors=[_StubCol("claude", "Claude Code", evs_claude), _StubCol("codex", "Codex", evs_codex)],
            persist_accounts=False,
        )

        # (a) AggregatedReport.projects accuracy across 5h/7d/30d/all
        r5 = agg.build_report(cfg, time_range="5h", rescan=True, now_ts=now)
        self.assertEqual([p.project for p in r5.projects], ["alpha-app", "Claude Code"])
        self.assertEqual(r5.projects[0].total_tokens, 7500)
        self.assertAlmostEqual(r5.projects[0].share_pct, 7500 / 11500 * 100.0, places=2)
        self.assertEqual(r5.projects[0].top_agent, "claude")
        self.assertEqual(r5.projects[1].total_tokens, 4000)

        r7 = agg.build_report(cfg, time_range="7d", rescan=False, now_ts=now)
        self.assertIn("beta-lib", [p.project for p in r7.projects])
        self.assertNotIn("gamma-svc", [p.project for p in r7.projects])

        r30 = agg.build_report(cfg, time_range="30d", rescan=False, now_ts=now)
        self.assertIn("gamma-svc", [p.project for p in r30.projects])
        self.assertNotIn("delta-old", [p.project for p in r30.projects])

        rall = agg.build_report(cfg, time_range="all", rescan=False, now_ts=now)
        self.assertIn("delta-old", [p.project for p in rall.projects])
        self.assertEqual(rall.projects[0].project, "delta-old")

        # (b) render_usage_trend_chart across 10, 7, 30, 12, and 0 buckets on Dark & Light Glass
        pal_d = resolve_palette("glass", "#1C1C1E", 0.90, glass_backdrop="acrylic")
        pal_l = resolve_palette("glass", "#F1F5F9", 0.90, glass_backdrop="acrylic")
        for key_col, pal in ((GLASS_KEY, pal_d), (LIGHT_GLASS_KEY, pal_l)):
            for n_b in (10, 7, 30, 12, 0):
                bks = [TimeBucket(label=f"B{i}", start_ts=now + i, end_ts=now + i + 1, by_agent={"claude": (i + 1) * 500}) for i in range(n_b)]
                im = render_usage_trend_chart(bks, width=292, height=78, palette=pal, surface_bg=key_col)
                self.assertEqual(im.size, (292, 78))
                self.assertEqual(sorted({px[3] for px in im.get_flattened_data()}), [0, 255])
                corners = [im.getpixel((0, 0))[3], im.getpixel((291, 0))[3], im.getpixel((0, 77))[3], im.getpixel((291, 77))[3]]
                self.assertEqual(corners, [0, 0, 0, 0])
                near_black = [px for px in im.get_flattened_data() if px[3] == 255 and px[0] < 12 and px[1] < 12 and px[2] < 12]
                self.assertEqual(near_black, [], f"Near-black fringe on trend chart ({n_b} buckets, {key_col})")

        # (c) Usage tab renders hero total, inline 5h|7d|30d|All switcher, trend chart, Projects card, collapsible Providers & Models, and footer on both tabs
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            def _on_rng(new_r: str) -> None:
                cfg.time_range = new_r
                flyout.update_report(agg.build_report(cfg, time_range=new_r, rescan=False, now_ts=now))

            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (900, 1000, 1220, 1036),
                on_range_change=_on_rng,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            try:
                flyout.update_report(r5)

                def _walk_texts(w: tk.Misc) -> list[str]:
                    out: list[str] = []
                    for ch in w.winfo_children():
                        if isinstance(ch, tk.Label):
                            txt = str(ch.cget("text") or getattr(ch, "_action_text", ""))
                            if txt:
                                out.append(txt)
                        out.extend(_walk_texts(ch))
                    return out

                u_texts = _walk_texts(flyout.body_frame)
                self.assertIn("11.5K", u_texts)
                self.assertIn("Projects", u_texts)
                self.assertIn("alpha-app", u_texts)
                self.assertIn("Providers & Models (2)", u_texts)
                self.assertIsNotNone(flyout._inline_range_label)
                self.assertFalse(bool(flyout.control_bar.winfo_manager()))
                self.assertTrue(bool(flyout.footer.winfo_manager()))

                # Inline range switcher updates config.time_range & hero total
                flyout._select_range("all")
                self.assertEqual(cfg.time_range, "all")
                u_texts_all = _walk_texts(flyout.body_frame)
                self.assertIn("delta-old", u_texts_all)
                self.assertNotIn("11.5K", u_texts_all)

                # Expand Providers & Models disclosure reveals provider sections
                flyout._toggle_usage_providers()
                self.assertTrue(flyout._show_usage_providers)
                u_texts_exp = _walk_texts(flyout.body_frame)
                self.assertIn("Claude Code", u_texts_exp)

                # Limits tab keeps footer intact and control_bar hidden
                flyout._switch_main_tab("priority")
                self.assertEqual(cfg.active_tab, "priority")
                self.assertFalse(bool(flyout.control_bar.winfo_manager()))
                self.assertTrue(bool(flyout.footer.winfo_manager()))
            finally:
                flyout.destroy()
        finally:
            tk_root.destroy()

    def test_popover_max_height_cap_and_scroll_preserves_position(self) -> None:
        from ui import POPOVER_MAX_HEIGHT

        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            cfg = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#1C1C1E", active_tab="usage", time_range="7d")
            snaps = [
                AgentSnapshot(
                    f"ag{i}",
                    f"Provider {i}",
                    f"P{i}",
                    "#60A5FA",
                    "Active",
                    is_active=True,
                    has_logs=True,
                    total_tokens=10000 * (i + 1),
                    window_7d_tokens=10000 * (i + 1),
                    all_time_tokens=10000 * (i + 1),
                )
                for i in range(6)
            ]
            rep = AggregatedReport(
                time_range="7d",
                generated_at=time.time(),
                scan_duration_ms=2.0,
                total_tokens=210000,
                total_cost_usd=1.25,
                any_active=True,
                agents=snaps,
            )
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (900, 1000, 1220, 1036),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            try:
                flyout.update_report(rep)
                flyout.show()
                flyout.win.update()
                flyout._toggle_usage_providers()
                flyout.win.update()
                assert flyout._last_geometry_tuple is not None
                self.assertLessEqual(flyout._last_geometry_tuple[1], POPOVER_MAX_HEIGHT)
                self.assertLessEqual(flyout.win.winfo_height(), POPOVER_MAX_HEIGHT + 2)
                self.assertIsNotNone(flyout.sb_canvas)

                # Scroll down and verify update_report preserves scroll offset without jumping to 0.0
                flyout.canvas.yview_moveto(0.35)
                before_y = float(flyout.canvas.yview()[0])
                self.assertGreater(before_y, 0.05)
                flyout.update_report(rep)
                flyout.win.update()
                after_y = float(flyout.canvas.yview()[0])
                self.assertAlmostEqual(after_y, before_y, delta=0.05)
            finally:
                flyout.destroy()
        finally:
            tk_root.destroy()

    def test_settings_window_frameless_and_dark_to_light_zero_black_boxes(self) -> None:
        from settings_window import SettingsActions, SettingsWindow
        from theme import GLASS_KEY, LIGHT_GLASS_KEY

        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            cfg = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#1C1C1E", bar_opacity=0.90)
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (900, 1000, 1220, 1036),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            sw = SettingsWindow(
                root=tk_root,
                flyout=flyout,
                actions=SettingsActions(
                    select_theme=lambda _t, _c: None,
                    select_display_mode=lambda _m: None,
                    select_range=lambda _r: None,
                    toggle_bar=lambda: None,
                    get_bar_visible=lambda: True,
                    toggle_pin=lambda: None,
                    get_pinned=lambda: False,
                    toggle_startup=lambda: None,
                    get_startup=lambda: False,
                    open_data_dir=lambda: None,
                    claude_sign_in=lambda *a, **k: "primary",
                    claude_sign_out=lambda *a, **k: None,
                    claude_refresh=lambda *a, **k: None,
                    get_claude_status=lambda: None,
                    get_claude_statuses=lambda: {},
                    claude_restore=lambda *a, **k: False,
                ),
            )
            try:
                sw.open()
                assert sw.win is not None
                sw.win.update()
                self.assertTrue(bool(sw.win.wm_overrideredirect()))
                self.assertIsNotNone(sw._close_btn)
                self.assertIsNotNone(sw._outer_frame)
                self.assertIsNotNone(sw._search_panel_wrap)
                self.assertIsNone(getattr(sw, "_nav_panel_wrap", None))
                self.assertEqual(str(sw.win.wm_attributes("-transparentcolor") or "").lower(), GLASS_KEY.lower())
                self.assertIsNotNone(sw._backdrop_plate)

                # Switch Dark Glass -> Light Glass -> Solid -> Dark Glass
                for theme, mat, col, want_key in (
                    ("glass", "acrylic", "#F1F5F9", LIGHT_GLASS_KEY.lower()),
                    ("color", "solid", "#F1F5F9", ""),
                    ("glass", "acrylic", "#1C1C1E", GLASS_KEY.lower()),
                ):
                    cfg.bar_theme = theme
                    cfg.glass_backdrop = mat
                    cfg.bar_color = col
                    flyout.apply_theme(render_body=False)
                    sw.render()
                    sw.win.update()
                    self.assertEqual(str(sw.win.wm_attributes("-transparentcolor") or "").lower(), want_key)
                    assert sw._search_wrap is not None and sw._nav_list_frame is not None and sw._outer_frame is not None
                    from theme import glass_key_for
                    self.assertEqual(str(sw._search_wrap.cget("bg")).upper(), flyout._palette.bg_input.upper())
                    want_nav_bg = (
                        glass_key_for(bool(flyout._palette.is_light)).upper()
                        if flyout._palette.is_real_glass
                        else flyout._palette.bg_root.upper()
                    )
                    self.assertEqual(str(sw._nav_list_frame.cget("bg")).upper(), want_nav_bg)
                    self.assertEqual(str(sw._outer_frame.cget("bg")).upper(), flyout._palette.border_outer.upper())
                    self.assertNotIn(str(sw._search_wrap.cget("bg")).upper(), (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper()))
                    if not flyout._palette.is_real_glass:
                        self.assertNotIn(str(sw._nav_list_frame.cget("bg")).upper(), (GLASS_KEY.upper(), LIGHT_GLASS_KEY.upper()))
            finally:
                sw.close()
                self.assertIsNone(sw._backdrop_plate)
                flyout.destroy()
        finally:
            tk_root.destroy()

    def test_connect_hub_frameless_lockstep_and_no_overflow(self) -> None:
        from models import AccountQuotaRow, WindowQuotaState

        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            cfg = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#1C1C1E", active_tab="priority")
            ag = AccountQuotaRow(
                row_key="antigravity::very.long.account.name@example.com",
                provider="antigravity",
                account_id="very.long.account.name@example.com",
                display_name="Antigravity · very.long.account.name@example.com",
                short_label="AG1",
                accent_color="#5B9CF6",
                pool_kind="gemini",
                is_active_account=True,
                is_primary=True,
                status_word="Connected",
                w5h=WindowQuotaState(window_key="5h", used_percent=10.0, left_percent=90.0, state="live", dot_color="green"),
                w7d=WindowQuotaState(window_key="7d", used_percent=20.0, left_percent=80.0, state="live", dot_color="green"),
            )
            rep = AggregatedReport(
                time_range="5h",
                generated_at=time.time(),
                scan_duration_ms=1.0,
                any_active=True,
                account_rows=[ag],
            )
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (900, 1000, 1220, 1036),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            try:
                flyout.update_report(rep)
                flyout.show()
                flyout._open_connect_hub()
                dlg = flyout._sync_dialog
                self.assertIsNotNone(dlg)
                assert dlg is not None
                dlg.update()
                self.assertTrue(bool(dlg.wm_overrideredirect()))
                self.assertGreaterEqual(dlg.winfo_width(), 408)
                dlg.focus_force()
                dlg.event_generate("<Escape>")
                dlg.update()
                if flyout._sync_dialog is not None:
                    # Headless focus fallback: verify WM_DELETE_WINDOW closes cleanly
                    dlg.tk.call(dlg.protocol("WM_DELETE_WINDOW"))
                self.assertIsNone(flyout._sync_dialog)
            finally:
                flyout.destroy()
        finally:
            tk_root.destroy()

    def test_glass_backdrop_plate_wndproc_lockstep_and_smooth_frost(self) -> None:
        from icons import render_rounded_panel_bg
        from motion import GlassBackdropPlate, _acrylic_gradient_color
        from theme import GLASS_KEY, LIGHT_GLASS_KEY

        # Monotonic Smooth frost order (Acrylic < Mica < Mica Alt) for Dark & Light, Light alpha >= 0xC4
        for is_light in (False, True):
            a_ac = (_acrylic_gradient_color("#F6F3EE" if is_light else "#1C1C1E", is_light, 0.90, "acrylic") >> 24) & 0xFF
            a_mi = (_acrylic_gradient_color("#F6F3EE" if is_light else "#1C1C1E", is_light, 0.90, "mica") >> 24) & 0xFF
            a_ma = (_acrylic_gradient_color("#F6F3EE" if is_light else "#1C1C1E", is_light, 0.90, "mica_alt") >> 24) & 0xFF
            self.assertLess(a_ac, a_mi, f"acrylic >= mica for is_light={is_light}")
            self.assertLess(a_mi, a_ma, f"mica >= mica_alt for is_light={is_light}")
            if is_light:
                self.assertGreaterEqual(a_ac, 0xC4)

        # Specular rim panel renders with zero near-black corners and clean binary alpha
        pal_d = resolve_palette("glass", "#1C1C1E", 0.90, glass_backdrop="acrylic")
        pal_l = resolve_palette("glass", "#F1F5F9", 0.90, glass_backdrop="acrylic")
        for key_col, pal in ((GLASS_KEY, pal_d), (LIGHT_GLASS_KEY, pal_l)):
            rim_im = render_rounded_panel_bg(120, 48, fill=key_col, border=pal.border_outer, radius=8, surface_bg=key_col, palette=pal)
            self.assertEqual([rim_im.getpixel((0, 0))[3], rim_im.getpixel((119, 0))[3], rim_im.getpixel((0, 47))[3], rim_im.getpixel((119, 47))[3]], [0, 0, 0, 0])
            self.assertEqual(rim_im.getpixel((60, 0))[3], 255)
            # Top rim pixel is brighter than bottom rim pixel
            top_l = sum(rim_im.getpixel((60, 0))[:3])
            bot_l = sum(rim_im.getpixel((60, 47))[:3])
            self.assertGreater(top_l, bot_l, f"Expected specular top rim > bottom rim on {key_col}")
            near_black = [px for px in rim_im.get_flattened_data() if px[3] == 255 and px[0] < 12 and px[1] < 12 and px[2] < 12]
            self.assertEqual(near_black, [])

        # 64-bit safe WndProc attach/detach, 0px move lockstep, hide on withdraw, restores WndProc
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            front = tk.Toplevel(tk_root)
            front.overrideredirect(True)
            front.geometry("200x140+120+120")
            front.update()
            plate = GlassBackdropPlate(tk_root)
            try:
                self.assertTrue(plate.apply("acrylic", is_light=False, tint_hex="#1C1C1E", opacity=0.90))
                self.assertTrue(plate.attach(front))
                plate.sync(front, 120, 120, 200, 140, visible=True)
                front.update()
                if sys.platform == "win32":
                    import ctypes
                    import ctypes.wintypes
                    user32 = ctypes.windll.user32
                    fh = int(user32.GetAncestor(int(front.winfo_id()), 2) or int(front.winfo_id()))
                    ph = plate.get_hwnd()
                    self.assertGreater(ph, 0)
                    user32.SetWindowPos(ctypes.wintypes.HWND(fh), 0, 210, 180, 0, 0, 0x0001 | 0x0004 | 0x0010)
                    rc_f, rc_p = ctypes.wintypes.RECT(), ctypes.wintypes.RECT()
                    user32.GetWindowRect(ctypes.wintypes.HWND(fh), ctypes.byref(rc_f))
                    user32.GetWindowRect(ctypes.wintypes.HWND(ph), ctypes.byref(rc_p))
                    self.assertEqual((rc_f.left, rc_f.top, rc_f.right, rc_f.bottom), (rc_p.left, rc_p.top, rc_p.right, rc_p.bottom))
                    front.withdraw()
                    front.update()
                    self.assertFalse(bool(user32.IsWindowVisible(ctypes.wintypes.HWND(ph))))
                plate.detach()
                self.assertEqual(plate._attached_hwnd, 0)
                self.assertIsNone(plate._wndproc_cb)
            finally:
                plate.destroy()
                front.destroy()
        finally:
            tk_root.destroy()

    def test_glass_design_tokens_all_8_modes_and_wcag_aa(self) -> None:
        from motion import _acrylic_gradient_color
        from theme import (
            RADIUS_CONTROL,
            RADIUS_LG,
            RADIUS_MD,
            RADIUS_PANEL,
            RADIUS_PILL,
            RADIUS_SM,
            RADIUS_XL,
            RADIUS_XS,
            contrast_ratio,
            resolve_palette,
        )

        self.assertEqual(
            (RADIUS_XS, RADIUS_SM, RADIUS_MD, RADIUS_LG, RADIUS_XL, RADIUS_PILL, RADIUS_CONTROL, RADIUS_PANEL),
            (8, 8, 8, 8, 8, 999, 8, 8),
        )

        for is_light, tint in ((False, "#1C1C1E"), (True, "#F1F5F9")):
            alphas: dict[str, int] = {}
            for mat in ("acrylic", "mica", "mica_alt", "solid"):
                bar_theme = "color" if mat == "solid" else "glass"
                pal = resolve_palette(bar_theme, tint, 0.90, glass_backdrop=mat)
                self.assertEqual(pal.is_light, is_light)
                want_real = mat != "solid"
                self.assertEqual(pal.is_real_glass, want_real, f"{mat} is_light={is_light}")
                if want_real:
                    self.assertTrue(pal.glass_edge_highlight)
                    gc = _acrylic_gradient_color(tint, is_light, 0.90, mode=mat)
                    alphas[mat] = (gc >> 24) & 0xFF
                    if not is_light:
                        r = gc & 0xFF
                        g = (gc >> 8) & 0xFF
                        b = (gc >> 16) & 0xFF
                        self.assertLessEqual(abs(b - r), 6, f"Dark {mat} should be achromatic neutral: {(r, g, b)}")
                        self.assertLessEqual(abs(g - r), 6, f"Dark {mat} should be achromatic neutral: {(r, g, b)}")
                else:
                    self.assertEqual(pal.glass_edge_highlight, "")

                self.assertTrue(pal.action_glass_bg)
                self.assertTrue(pal.action_glass_fg)
                self.assertTrue(pal.action_glass_border)
                self.assertTrue(pal.action_glass_thumb_bg)
                self.assertGreaterEqual(contrast_ratio(pal.text_primary, pal.bg_root), 4.5, f"text_primary {mat} {tint}")
                self.assertGreaterEqual(contrast_ratio(pal.text_secondary, pal.bg_root), 4.5, f"text_secondary {mat} {tint}")
                self.assertGreaterEqual(
                    contrast_ratio(pal.action_glass_fg, pal.action_glass_bg),
                    4.5,
                    f"action_glass_fg {mat} {tint}",
                )
                self.assertGreaterEqual(
                    contrast_ratio(pal.action_glass_border, pal.bg_root),
                    3.0,
                    f"action_glass_border {mat} {tint}",
                )

            self.assertLess(alphas["acrylic"], alphas["mica"])
            self.assertLess(alphas["mica"], alphas["mica_alt"])

    def test_sidebar_nav_buttons_rounded_no_90deg_and_56px_header(self) -> None:
        from icons import render_glass_text, render_sidebar_nav_item
        from settings_window import SettingsActions, SettingsWindow
        from theme import glass_key_for, resolve_palette

        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            cfg = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#1C1C1E")
            rep = AggregatedReport(time_range="5h", generated_at=1.0, scan_duration_ms=1.0, agents=[])
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (900, 1000, 1220, 1036),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            flyout.update_report(rep)
            sw = SettingsWindow(
                root=tk_root,
                flyout=flyout,
                actions=SettingsActions(
                    select_theme=lambda _t, _c: None,
                    select_display_mode=lambda _m: None,
                    select_range=lambda _r: None,
                    toggle_bar=lambda: None,
                    get_bar_visible=lambda: True,
                    toggle_pin=lambda: None,
                    get_pinned=lambda: False,
                    toggle_startup=lambda: None,
                    get_startup=lambda: False,
                    open_data_dir=lambda: None,
                    claude_sign_in=lambda *a, **k: "primary",
                    claude_sign_out=lambda *a, **k: None,
                    claude_refresh=lambda *a, **k: None,
                    get_claude_status=lambda: None,
                    get_claude_statuses=lambda: {},
                    claude_restore=lambda *a, **k: False,
                ),
            )
            try:
                sw.open("general")
                assert sw.win is not None
                sw.win.update()
                for tint, is_light in (("#1C1C1E", False), ("#D6B77E", True)):
                    cfg.bar_theme = "glass"
                    cfg.glass_backdrop = "acrylic"
                    cfg.bar_color = tint
                    flyout.apply_theme(render_body=False)
                    sw.render()
                    sw.win.update()
                    pal = resolve_palette("glass", tint, 0.90, glass_backdrop="acrylic")
                    key = glass_key_for(is_light)

                    # Zero 90-degree outer box wrapping sidebar nav list
                    self.assertIsNone(getattr(sw, "_nav_panel_wrap", None))
                    assert sw._nav_list_frame is not None
                    self.assertEqual(str(sw._nav_list_frame.cget("bg")).upper(), key.upper())

                    # Flush 56px drag headers across sidebar and main topbar
                    assert sw._side_head is not None and sw._hdr is not None and sw._close_btn is not None
                    self.assertEqual(sw._side_head.winfo_height(), 56)
                    self.assertEqual(sw._hdr.winfo_height(), 56)
                    self.assertIsNotNone(sw._hdr_title_photo)

                    # 2x-supersampled 8px-rounded nav item has transparent corners
                    nav_im = render_sidebar_nav_item(
                        "general", "General", width=176, height=34,
                        active=True, palette=pal, surface_bg=key,
                    )
                    self.assertEqual(nav_im.size, (176, 34))
                    for cx, cy in ((0, 0), (175, 0), (0, 33), (175, 33)):
                        self.assertEqual(nav_im.getpixel((cx, cy))[3], 0, f"Corner {(cx, cy)} not rounded on {tint}")
                    self.assertEqual(nav_im.getpixel((88, 17))[3], 255)

                    # Pillow grayscale-AA glass header text produces opaque glyph pixels
                    hdr_im = render_glass_text("Settings", font_size=14, bold=True, color=pal.text_primary, surface_bg=key)
                    self.assertTrue(any(px[3] > 200 for px in hdr_im.get_flattened_data()))
                    # Ensure no visible "Headroom" label anywhere in SettingsWindow shell or title
                    self.assertNotIn("headroom", str(sw.win.title()).lower())
                    self.assertIsNone(sw._footer_surface_dd)
                    self.assertIsNone(sw._footer_polarity_lbl)
                    self.assertEqual(getattr(sw._side_title, "_action_text", ""), "Settings")
            finally:
                sw.close()
                flyout.destroy()
        finally:
            tk_root.destroy()

    def test_blue_glass_buttons_toggles_and_dropdown_rounded_options(self) -> None:
        from icons import (
            render_dropdown_option,
            render_rounded_button,
            render_status_badge,
            render_toggle_switch_animated,
        )
        from theme import glass_key_for, resolve_palette

        for is_light, tint in ((False, "#1C1C1E"), (True, "#F1F5F9")):
            pal = resolve_palette("glass", tint, 0.90, glass_backdrop="acrylic")
            key = glass_key_for(is_light)
            pop_bg = "#FAFAFC" if is_light else "#18181D"

            btn_im = render_rounded_button(
                "Sign in", width=140, height=32, fill=pal.accent, fg=pal.accent_fg,
                palette=pal, surface_bg=key,
            )
            self.assertEqual(btn_im.size, (140, 32))
            for cx, cy in ((0, 0), (139, 0), (0, 31), (139, 31)):
                self.assertEqual(btn_im.getpixel((cx, cy))[3], 0, f"Button corner {(cx, cy)} not rounded")
            self.assertEqual(btn_im.getpixel((70, 2))[3], 255)

            tog_im = render_toggle_switch_animated(
                1.0, width=38, height=20, palette=pal, surface_bg=key,
            )
            self.assertEqual(tog_im.size, (38, 20))
            for cx, cy in ((0, 0), (37, 0), (0, 19), (37, 19)):
                self.assertEqual(tog_im.getpixel((cx, cy))[3], 0, f"Toggle corner {(cx, cy)} not rounded")
            self.assertEqual(tog_im.getpixel((10, 10))[3], 255)

            opt_im = render_dropdown_option(
                "Acrylic", subtitle="Frosted live glass", width=220, height=34,
                selected=True, highlighted=True, palette=pal, surface_bg=pop_bg,
            )
            self.assertEqual(opt_im.size, (220, 34))
            for cx, cy in ((0, 0), (219, 0), (0, 33), (219, 33)):
                self.assertEqual(opt_im.getpixel((cx, cy))[3], 0, f"Dropdown option corner {(cx, cy)} not rounded")
            self.assertEqual(opt_im.getpixel((110, 17))[3], 255)

            badge_im = render_status_badge("Limit reached", tone="error", height=20, palette=pal, surface_bg=key)
            self.assertEqual(badge_im.height, 20)
            for cx, cy in ((0, 0), (badge_im.width - 1, 0), (0, 19), (badge_im.width - 1, 19)):
                self.assertEqual(badge_im.getpixel((cx, cy))[3], 0, f"Badge corner {(cx, cy)} not rounded")

    def test_smooth_rounded_corners_zero_lanczos_halo_and_idle_nav_clean(self) -> None:
        from icons import (
            render_circle_button,
            render_color_swatch,
            render_dropdown_trigger,
            render_rounded_button,
            render_sidebar_nav_item,
        )
        from theme import glass_key_for, resolve_palette

        for is_light, tint in ((False, "#1C1C1E"), (True, "#D6B77E"), (True, "#F1F5F9")):
            pal = resolve_palette("glass", tint, 0.90, glass_backdrop="acrylic")
            key = glass_key_for(is_light)

            # Idle sidebar nav item has zero border/fill pixels along top & bottom edges (no ghost box)
            nav_idle = render_sidebar_nav_item(
                "general", "General", width=176, height=34,
                active=False, hovered=False, pressed=False, focused=False,
                palette=pal, surface_bg=key,
            )
            self.assertEqual(nav_idle.size, (176, 34))
            for x in range(176):
                self.assertEqual(nav_idle.getpixel((x, 1))[3], 0, f"Idle nav top ghost pixel at x={x} on {tint}")
                self.assertEqual(nav_idle.getpixel((x, 32))[3], 0, f"Idle nav bot ghost pixel at x={x} on {tint}")

            # 4x BOX-downsampled button & dropdown trigger have smooth transparent corners
            btn = render_rounded_button(
                "Custom...", width=84, height=26, fill=pal.bg_pill, fg=pal.text_primary,
                palette=pal, surface_bg=key,
            )
            for cx, cy in ((0, 0), (83, 0), (0, 25), (83, 25)):
                self.assertEqual(btn.getpixel((cx, cy))[3], 0)
            trig = render_dropdown_trigger("Acrylic", width=220, height=30, palette=pal, surface_bg=key)
            for cx, cy in ((0, 0), (219, 0), (0, 29), (219, 29)):
                self.assertEqual(trig.getpixel((cx, cy))[3], 0)
            circ = render_circle_button("close", size=28, palette=pal, surface_bg=key)
            for cx, cy in ((0, 0), (27, 0), (0, 27), (27, 27)):
                self.assertEqual(circ.getpixel((cx, cy))[3], 0)
            sw = render_color_swatch("#D6B77E", selected=True, size=26, palette=pal, surface_bg=key)
            self.assertEqual(sw.getpixel((1, 13))[3], 255)

            # Warm Sand light surfaces are harmonized with tint (not sterile grey #E8EAEF)
            if tint == "#D6B77E":
                self.assertNotEqual(pal.bg_pill.upper(), "#E7E9EE")
                self.assertNotEqual(pal.bg_pill.upper(), "#E8EAEF")
                self.assertNotEqual(pal.border_outer.upper(), "#D3D7DF")

    def test_taskbar_pill_and_bubble_always_follow_active_theme(self) -> None:
        from models import AccountQuotaRow, WindowQuotaState
        from taskbar_bar import (
            render_floating_bubble_image,
            render_taskbar_pill_v2,
            render_vertical_pill_v2,
        )
        from theme import parse_hex_rgb, resolve_palette

        row = AccountQuotaRow(
            row_key="antigravity::demo@example.com",
            provider="antigravity",
            account_id="demo@example.com",
            display_name="Antigravity",
            short_label="AG1",
            accent_color="#5B9CF6",
            pool_kind="gemini",
            is_active_account=True,
            is_primary=True,
            status_word="Connected",
            w5h=WindowQuotaState(window_key="5h", used_percent=42.0, left_percent=58.0, state="live", dot_color="green"),
            w7d=WindowQuotaState(window_key="7d", used_percent=20.0, left_percent=80.0, state="live", dot_color="green"),
        )
        # Even in "blend" style, Warm Sand theme tint drives the rendered pill background
        cfg_warm = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#D6B77E", bar_opacity=0.90, pill_style="blend")
        cfg_dark = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#1C1C1E", bar_opacity=0.90, pill_style="blend")
        im_warm, _ = render_taskbar_pill_v2(None, cfg_warm, slots_override=[row])
        im_dark, _ = render_taskbar_pill_v2(None, cfg_dark, slots_override=[row])
        # Interior sample near top center avoids text glyphs
        pw = im_warm.getpixel((im_warm.width // 2, 4))
        pd = im_dark.getpixel((im_dark.width // 2, 4))
        self.assertGreater(sum(pw[:3]), sum(pd[:3]) + 150, f"Blend pill ignored theme: warm={pw} dark={pd}")
        self.assertGreaterEqual(pw[3], 120)

        # Floating bubble & vertical pill both follow active theme polarity and render cleanly
        bub_warm = render_floating_bubble_image(None, cfg_warm, slots_override=[row])
        bub_dark = render_floating_bubble_image(None, cfg_dark, slots_override=[row])
        self.assertEqual(bub_warm.size, bub_dark.size)
        self.assertEqual(bub_warm.getpixel((0, 0))[3], 0)
        self.assertGreater(bub_warm.getpixel((bub_warm.width // 2, bub_warm.height // 2))[3], 200)
        vert_im, v_rects = render_vertical_pill_v2(None, cfg_warm, slots_override=[row])
        self.assertEqual(len(v_rects), 1)
        self.assertEqual(vert_im.getpixel((0, 0))[3], 0)
        pal_w = resolve_palette("glass", "#D6B77E", 0.90, glass_backdrop="acrylic")
        r, _g, b = parse_hex_rgb(pal_w.bar_bg)
        self.assertGreater(r, b)

    def test_usage_mousewheel_real_win32_scrolls_focused_and_unfocused(self) -> None:
        from types import SimpleNamespace
        from models import TimeBucket

        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            cfg = AppConfig(bar_theme="color", bar_color="#1C1C1E", bar_opacity=1.0, active_tab="usage", time_range="5h")
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (900, 1000, 1220, 1036),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            try:
                snaps = [
                    AgentSnapshot(
                        f"p{i}", f"Provider {i}", f"P{i}", "#5B9CF6", "Active",
                        is_active=True, has_logs=True, window_5h_tokens=1_000_000,
                        window_7d_tokens=5_000_000, total_tokens=10_000_000,
                    )
                    for i in range(6)
                ]
                rep = AggregatedReport(
                    time_range="5h", generated_at=1.0, scan_duration_ms=1.0,
                    agents=snaps,
                    buckets=[TimeBucket(label="Now", start_ts=0.0, end_ts=3600.0, by_agent={"p0": 1_000_000})],
                )
                flyout._show_usage_providers = True
                flyout.update_report(rep)
                flyout.show()
                flyout.win.update()

                # Windows sends event.num == "??" on MouseWheel; must NOT throw ValueError or be swallowed
                flyout.canvas.yview_moveto(0.0)
                y0 = float(flyout.canvas.yview()[0])
                rx = flyout.win.winfo_rootx() + 80
                ry = flyout.win.winfo_rooty() + 180
                ev = SimpleNamespace(num="??", delta=-120, time=101, serial=1, x_root=rx, y_root=ry, widget=flyout.canvas)
                flyout._on_mousewheel(ev)  # type: ignore[arg-type]
                y1 = float(flyout.canvas.yview()[0])
                self.assertGreater(y1, y0, f"MouseWheel with num='??' failed to scroll: y0={y0} y1={y1}")

                # Win32 WM_MOUSEWHEEL path scrolls even without Tk event focus
                flyout._on_wheel_win32(-120, rx, ry, 2500)
                y2 = float(flyout.canvas.yview()[0])
                self.assertGreater(y2, y1, f"Win32 wheel callback failed to scroll: y1={y1} y2={y2}")
            finally:
                flyout.destroy()
        finally:
            tk_root.destroy()

    def test_any_side_dock_modes_drag_to_bubble_snap_back_and_popover_anchoring(self) -> None:
        from taskbar_bar import compute_widget_geometry

        cfg = AppConfig()
        self.assertEqual(cfg.pill_dock_mode, "taskbar")
        self.assertTrue(cfg.pill_drag_to_bubble)
        cfg.pill_dock_mode = "invalid_edge"
        cfg.normalize()
        self.assertEqual(cfg.pill_dock_mode, "taskbar")

        for mode in ("taskbar", "top", "left", "right", "bubble"):
            cfg.pill_dock_mode = mode
            x, y, w, h, is_flt = compute_widget_geometry(cfg, 220, 36, slots_count=2)
            self.assertGreater(w, 0)
            self.assertGreater(h, 0)
            if mode == "bubble":
                self.assertEqual(w, h)
                self.assertTrue(is_flt)
            elif mode in ("left", "right"):
                self.assertGreater(h, w)
                self.assertTrue(is_flt)
            elif mode == "top":
                self.assertGreater(w, h)
                self.assertTrue(is_flt)

        # Popover smart anchoring adapts to top/left/right/bubble
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            anchor = [0, 0, 220, 36]
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: tuple(anchor),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            try:
                flyout.update_report(AggregatedReport(time_range="5h", generated_at=1.0, scan_duration_ms=1.0, agents=[]))
                cfg.pill_dock_mode = "top"
                anchor[:] = [800, 8, 1020, 44]
                flyout._reposition()
                assert flyout._last_geometry_tuple is not None
                self.assertGreaterEqual(flyout._last_geometry_tuple[3], 44, "Top dock should open popover below pill")

                cfg.pill_dock_mode = "left"
                anchor[:] = [8, 300, 72, 430]
                flyout._reposition()
                assert flyout._last_geometry_tuple is not None
                self.assertGreaterEqual(flyout._last_geometry_tuple[2], 72, "Left dock should open popover to the right")

                cfg.pill_dock_mode = "right"
                anchor[:] = [1848, 300, 1912, 430]
                flyout._reposition()
                assert flyout._last_geometry_tuple is not None
                self.assertLessEqual(flyout._last_geometry_tuple[2] + POPOVER_WIDTH, 1848, "Right dock should open popover to the left")
            finally:
                flyout.destroy()
        finally:
            tk_root.destroy()

    def test_single_widget_on_off_and_one_click_two_mode_switch(self) -> None:
        import json
        import pathlib
        from settings_window import SettingsActions, SettingsWindow
        from taskbar_bar import TaskbarWidgetBar

        # 1. Mutual exclusion: show_floating_bubble strictly equals (pill_dock_mode == "bubble")
        for dm, want_bub in (("taskbar", False), ("bubble", True)):
            p = self.root / f"cfg_single_{dm}.json"
            c = AppConfig(show_taskbar_bar=True, pill_dock_mode=dm, bubble_dock_edge="left")
            c.save(path=p)
            loaded = AppConfig.load(path=p)
            self.assertEqual(loaded.pill_dock_mode, dm)
            self.assertEqual(loaded.show_floating_bubble, want_bub)
            self.assertTrue(loaded.show_taskbar_bar)

        # 2. Legacy "left"|"right"|"top" migrates to pill_dock_mode="bubble" + bubble_dock_edge
        for old_edge in ("left", "right", "top"):
            leg_p = self.root / f"cfg_leg_{old_edge}.json"
            leg_p.write_text(json.dumps({"pill_dock_mode": old_edge, "show_taskbar_bar": True}), encoding="utf-8")
            leg = AppConfig.load(path=leg_p)
            self.assertEqual(leg.pill_dock_mode, "bubble")
            self.assertEqual(leg.bubble_dock_edge, old_edge)
            self.assertTrue(leg.show_floating_bubble)

        # 3. Single TaskbarWidgetBar switches cleanly between "taskbar" and "bubble"
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            cfg = AppConfig(bar_theme="glass", bar_color="#1C1C1E", show_taskbar_bar=True, pill_dock_mode="taskbar")
            bar = TaskbarWidgetBar(
                root=tk_root, config=cfg, role=None,
                on_toggle_popover=lambda: None, on_refresh=lambda: None, on_toggle_pin=lambda: None,
                on_toggle_startup=lambda: None, on_hide_bar=lambda: None, on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            try:
                self.assertEqual(bar._effective_dock_mode(), "taskbar")
                cfg.pill_dock_mode = "bubble"
                cfg.bubble_dock_edge = "right"
                cfg.normalize()
                self.assertEqual(bar._effective_dock_mode(), "bubble")
                bar._apply_geometry()
                self.assertGreater(bar._last_geom[3], bar._last_geom[2])

                # SettingsWindow shows strictly ONE "Show widget" toggle in General & Widgets
                flyout = MonitorFlyout(
                    root=tk_root, config=cfg,
                    get_anchor_rect=bar.get_anchor_rect,
                    get_anchor_mode=bar._effective_dock_mode,
                    on_range_change=lambda _r: None, on_refresh=lambda: None, on_toggle_pin=lambda: None,
                    on_save_settings=lambda _c, _s: None, on_reset_bar_pos=lambda: None, on_quit=lambda: None,
                    get_startup_state=lambda: False,
                )
                sw = SettingsWindow(
                    root=tk_root, flyout=flyout,
                    actions=SettingsActions(
                        select_theme=lambda _t, _c: None, select_display_mode=lambda _m: None,
                        select_range=lambda _r: None, toggle_bar=lambda: None, get_bar_visible=bar.is_visible,
                        toggle_pin=lambda: None, get_pinned=lambda: False, toggle_startup=lambda: None,
                        get_startup=lambda: False, open_data_dir=lambda: None,
                        claude_sign_in=lambda *a, **k: "primary", claude_sign_out=lambda *a, **k: None,
                        claude_refresh=lambda *a, **k: None, get_claude_status=lambda: None,
                        get_claude_statuses=lambda: {}, claude_restore=lambda *a, **k: False,
                    ),
                )
                try:
                    def _texts(w: tk.Misc) -> list[str]:
                        out: list[str] = []
                        for ch in w.winfo_children():
                            if isinstance(ch, tk.Label):
                                out.append(str(ch.cget("text")))
                            out.extend(_texts(ch))
                        return out

                    sw.open("general")
                    sw.win.update()  # type: ignore[union-attr]
                    gt = _texts(sw._page_inner)  # type: ignore[arg-type]
                    self.assertIn("Show widget", gt)
                    self.assertNotIn("Show floating bubble", gt)

                    sw._switch("pill")
                    sw.win.update()  # type: ignore[union-attr]
                    pt = _texts(sw._page_inner)  # type: ignore[arg-type]
                    self.assertIn("DISPLAY MODE", pt)
                    self.assertIn("Show widget", pt)
                    self.assertIn("Side / Bubble dock", pt)
                    self.assertNotIn("Floating Bubble", pt)
                    # Assert zero user-visible "taskbar pill" strings across ALL Settings pages & titles
                    from settings_window import PAGES
                    for _pk, _lbl, _sub in PAGES:
                        self.assertNotIn("taskbar pill", _lbl.lower())
                        self.assertNotIn("taskbar pill", _sub.lower())
                    for p_key in ("general", "pill", "providers", "order", "about"):
                        sw._switch(p_key)
                        sw.win.update()  # type: ignore[union-attr]
                        joined = " ".join(_texts(sw._page_inner)).lower()  # type: ignore[arg-type]
                        self.assertNotIn("taskbar pill", joined, f"Found 'taskbar pill' on {p_key}")
                finally:
                    sw.close()
                    flyout.destroy()
            finally:
                bar.destroy()
        finally:
            tk_root.destroy()

        # 4. Zero outer_fill=cbg left in settings_ui.py
        src = pathlib.Path(__file__).resolve().parent.parent.joinpath("settings_ui.py").read_text(encoding="utf-8")
        self.assertNotIn("outer_fill=cbg", src)

    def test_solid_to_glass_switch_restores_backdrop_plate_alpha_one(self) -> None:
        from settings_window import SettingsActions, SettingsWindow

        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            cfg = AppConfig(bar_theme="color", glass_backdrop="solid", bar_color="#D6B77E", bar_opacity=0.90)
            flyout = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (900, 1000, 1220, 1036),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            sw = SettingsWindow(
                root=tk_root,
                flyout=flyout,
                actions=SettingsActions(
                    select_theme=lambda _t, _c: None, select_display_mode=lambda _m: None,
                    select_range=lambda _r: None, toggle_bar=lambda: None, get_bar_visible=lambda: True,
                    toggle_pin=lambda: None, get_pinned=lambda: False, toggle_startup=lambda: None,
                    get_startup=lambda: False, open_data_dir=lambda: None,
                    claude_sign_in=lambda *a, **k: "primary", claude_sign_out=lambda *a, **k: None,
                    claude_refresh=lambda *a, **k: None, get_claude_status=lambda: None,
                    get_claude_statuses=lambda: {}, claude_restore=lambda *a, **k: False,
                ),
            )
            try:
                sw.open("general")
                assert sw.win is not None and sw._backdrop_plate is not None and sw._backdrop_plate.win is not None
                sw.win.update()
                # Switch Solid -> Acrylic: backdrop plate MUST become active with alpha == 1.0
                cfg.bar_theme = "glass"
                cfg.glass_backdrop = "acrylic"
                flyout.apply_theme(render_body=False)
                sw.render()
                sw.win.update()
                self.assertTrue(sw._backdrop_plate._active)
                self.assertGreaterEqual(float(sw._backdrop_plate.win.attributes("-alpha")), 0.99)
            finally:
                sw.close()
                flyout.destroy()
        finally:
            tk_root.destroy()

    def test_ring_capsule_edge_notch_and_magnetic_snap(self) -> None:
        from types import SimpleNamespace
        from models import AccountQuotaRow, WindowQuotaState
        from taskbar_bar import (
            TaskbarWidgetBar,
            _get_work_area,
            compute_bubble_capsule_geometry,
            render_ring_capsule_v2,
        )

        rows = [
            AccountQuotaRow(
                row_key="antigravity::one@example.com", provider="antigravity",
                account_id="one@example.com", display_name="AG1", short_label="AG1",
                accent_color="#5B9CF6", pool_kind="gemini", is_active_account=True, is_primary=True,
                status_word="Connected",
                w5h=WindowQuotaState(window_key="5h", used_percent=35.0, left_percent=65.0, state="live", dot_color="green"),
                w7d=WindowQuotaState(window_key="7d", used_percent=50.0, left_percent=50.0, state="live", dot_color="green"),
            ),
            AccountQuotaRow(
                row_key="claude_pro::primary", provider="claude_pro",
                account_id="primary", display_name="CL1", short_label="CL1",
                accent_color="#D97757", pool_kind="claude", is_active_account=True, is_primary=False,
                status_word="Connected",
                w5h=WindowQuotaState(window_key="5h", used_percent=82.0, left_percent=18.0, state="live", dot_color="amber"),
                w7d=WindowQuotaState(window_key="7d", used_percent=40.0, left_percent=60.0, state="live", dot_color="green"),
            ),
        ]
        cfg = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#1C1C1E", show_floating_bubble=True)
        cfg.save = lambda *a, **k: None  # type: ignore[method-assign]
        for edge in ("right", "left", "top", "free"):
            cfg.bubble_dock_edge = edge
            gx, gy, gw, gh = compute_bubble_capsule_geometry(cfg, slots_count=2)
            im, rects = render_ring_capsule_v2(None, cfg, dock_edge=edge, slots_override=rows)
            self.assertEqual(im.size, (gw, gh))
            self.assertEqual(len(rects), 2)
            if edge == "right":
                self.assertEqual(im.getpixel((0, 0))[3], 0)
                self.assertGreater(im.getpixel((gw - 1, gh // 2))[3], 200)
            elif edge == "left":
                self.assertEqual(im.getpixel((gw - 1, 0))[3], 0)
                self.assertGreater(im.getpixel((0, gh // 2))[3], 200)
            elif edge == "top":
                self.assertGreater(gw, gh)
                self.assertGreater(im.getpixel((gw // 2, 0))[3], 200)
            else:
                self.assertEqual(im.getpixel((0, 0))[3], 0)

        # Drag magnetic snap checks on TaskbarWidgetBar(role="bubble")
        wl, wt, wr, wb = _get_work_area()
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            bub = TaskbarWidgetBar(
                root=tk_root, config=cfg, role="bubble",
                on_toggle_popover=lambda: None, on_refresh=lambda: None, on_toggle_pin=lambda: None,
                on_toggle_startup=lambda: None, on_hide_bar=lambda: None, on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            try:
                cfg.show_taskbar_bar = True
                # Simulate release near left edge -> snaps to "left"
                bub._drag_active = True
                bub._drag_moved = True
                bub._last_geom = (wl + 10, wt + 200, 58, 106)
                bub._on_release(SimpleNamespace(x=10, y=10))  # type: ignore[arg-type]
                self.assertEqual(cfg.bubble_dock_edge, "left")

                # Simulate release near right edge -> snaps to "right"
                bub._drag_active = True
                bub._drag_moved = True
                bub._last_geom = (wr - 64, wt + 200, 58, 106)
                bub._on_release(SimpleNamespace(x=10, y=10))  # type: ignore[arg-type]
                self.assertEqual(cfg.bubble_dock_edge, "right")

                # Simulate release near center -> stays "free"
                bub._drag_active = True
                bub._drag_moved = True
                bub._last_geom = ((wl + wr) // 2, (wt + wb) // 2, 58, 78)
                bub._on_release(SimpleNamespace(x=10, y=10))  # type: ignore[arg-type]
                self.assertEqual(cfg.bubble_dock_edge, "free")
            finally:
                bub.destroy()
        finally:
            tk_root.destroy()

    def test_t041_unified_radius_opacity_icons_drag_and_antigravity_calibration(self) -> None:
        import inspect
        from types import SimpleNamespace
        import motion as motion_mod
        from accounts import (
            ANTIGRAVITY_PLAN_TIERS,
            calibrate_antigravity_from_sync,
            filter_events_for_account,
            reconcile_antigravity_active_account,
        )
        from config import AppConfig
        from icons import render_opacity_slider, render_provider_icon, render_status_badge
        from models import AccountQuotaRow, UsageEvent, WindowQuotaState
        from taskbar_bar import compute_bubble_capsule_geometry, render_ring_capsule_v2
        from theme import (
            RADIUS_CONTROL,
            RADIUS_LG,
            RADIUS_MD,
            RADIUS_PANEL,
            RADIUS_SM,
            RADIUS_UNIFIED,
            RADIUS_WINDOW,
            RADIUS_XL,
            RADIUS_XS,
        )

        # 1. Unified 8px corner radius across constants and status badge
        for val in (RADIUS_UNIFIED, RADIUS_XS, RADIUS_SM, RADIUS_MD, RADIUS_LG, RADIUS_XL, RADIUS_WINDOW, RADIUS_PANEL, RADIUS_CONTROL):
            self.assertEqual(val, 8)
        badge = render_status_badge("Live", tone="success", height=20)
        self.assertGreater(badge.width, 20)
        self.assertEqual(badge.height, 20)

        # 2. Opacity 0.20..1.00 monotonicity in WCA gradient, slider, and ring capsule
        cfg_lo = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#1C1C1E", bar_opacity=0.25)
        cfg_hi = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#1C1C1E", bar_opacity=0.90)
        self.assertAlmostEqual(cfg_lo.bar_opacity, 0.25, places=2)
        for is_light in (False, True):
            for op in (0.20, 0.50, 0.90, 1.00):
                a_ac = (motion_mod._acrylic_gradient_color("#1C1C1E", is_light, op, "acrylic") >> 24) & 0xFF
                a_mi = (motion_mod._acrylic_gradient_color("#1C1C1E", is_light, op, "mica") >> 24) & 0xFF
                a_ma = (motion_mod._acrylic_gradient_color("#1C1C1E", is_light, op, "mica_alt") >> 24) & 0xFF
                self.assertTrue(a_ac < a_mi < a_ma, f"is_light={is_light} op={op}: {a_ac}, {a_mi}, {a_ma}")
            a_20 = (motion_mod._acrylic_gradient_color("#1C1C1E", is_light, 0.20, "acrylic") >> 24) & 0xFF
            a_90 = (motion_mod._acrylic_gradient_color("#1C1C1E", is_light, 0.90, "acrylic") >> 24) & 0xFF
            self.assertLess(a_20, a_90)
        sl_lo = render_opacity_slider(0.20, width=220, height=22)
        sl_hi = render_opacity_slider(1.00, width=220, height=22)
        self.assertNotEqual(sl_lo.tobytes(), sl_hi.tobytes())
        row = AccountQuotaRow(
            row_key="antigravity::test@example.com",
            provider="antigravity",
            account_id="test@example.com",
            display_name="Test",
            short_label="AG1",
            accent_color="#5B9CF6",
            w5h=WindowQuotaState(window_key="5h", left_percent=62.0, used_percent=38.0, dot_color="green"),
            w7d=WindowQuotaState(window_key="7d", left_percent=70.0, used_percent=30.0, dot_color="green"),
        )
        cap_lo, _ = render_ring_capsule_v2(None, cfg_lo, dock_edge="free", slots_override=[row])
        cap_hi, _ = render_ring_capsule_v2(None, cfg_hi, dock_edge="free", slots_override=[row])
        cx, cy = cap_lo.width // 2, cap_lo.height - 6
        self.assertLess(cap_lo.getpixel((cx, cy))[3], cap_hi.getpixel((cx, cy))[3])
        _gx, _gy, nw, nh = compute_bubble_capsule_geometry(cfg_lo, slots_count=1, dock_edge_override="right")
        self.assertEqual(nw, 58)
        self.assertGreater(nh, 80)

        # 3. Zero _RDW_ERASE in win32_freeze_redraw and apply_win11_backdrop
        self.assertNotIn("_RDW_ERASE", inspect.getsource(motion_mod.win32_freeze_redraw))
        self.assertNotIn("_RDW_ERASE", inspect.getsource(motion_mod.apply_win11_backdrop))

        # 4. Popover drag enabled even when pinned=False and popup_draggable=False
        from ui import MonitorFlyout
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            dcfg = AppConfig(pinned=False, popup_draggable=False, bar_theme="color", bar_color="#1C1C1E", bar_opacity=1.0)
            fly = MonitorFlyout(
                root=tk_root,
                config=dcfg,
                get_anchor_rect=lambda: (1000, 1000, 1200, 1040),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            try:
                fly._on_top_drag_press(SimpleNamespace(x_root=500, y_root=500))  # type: ignore[arg-type]
                self.assertTrue(fly._pop_drag_active)
                fly._on_top_drag_release(SimpleNamespace(x_root=500, y_root=500))  # type: ignore[arg-type]
                self.assertFalse(fly._pop_drag_active)
            finally:
                fly.destroy()
        finally:
            tk_root.destroy()

        # 5. High-craft distinct provider icons at 16px and 32px
        for sz in (16, 32):
            blobs: dict[str, bytes] = {}
            for pid in ("antigravity", "claude", "codex", "gemini"):
                im = render_provider_icon(pid, size=sz, color="#FFFFFF")
                self.assertEqual(im.size, (sz, sz))
                alpha_vals = list(im.getchannel("A").getdata())
                self.assertGreater(sum(1 for a in alpha_vals if a > 0), 10, f"{pid}@{sz} empty")
                blobs[pid] = im.tobytes()
            self.assertEqual(len(set(blobs.values())), 4, f"Duplicate silhouettes at {sz}px")

        # 6. Antigravity single-account attribution and Ultra calibration
        self.assertEqual(ANTIGRAVITY_PLAN_TIERS["ultra"]["budget_7d"], 3_900_000_000)
        sole_accts: dict[str, dict[str, object]] = {}
        now_ts = 1_797_000_000.0
        key, mutated = reconcile_antigravity_active_account(sole_accts, "solo@example.com", now_ts)
        self.assertTrue(mutated)
        self.assertEqual(key, "solo@example.com")
        self.assertEqual(sole_accts["solo@example.com"]["intervals"], [[0.0, None]])
        hist_ev = UsageEvent(
            agent="antigravity",
            timestamp=now_ts - 86400.0,
            model="gemini-2.5-pro",
            input_tokens=19_000_000,
            output_tokens=1_000_000,
        )
        matched, has_gap = filter_events_for_account(
            [hist_ev], sole_accts["solo@example.com"], now_ts - 7 * 86400.0, now_ts, sole_accts
        )
        self.assertEqual(len(matched), 1)
        self.assertFalse(has_gap)
        # Ultra calibration derives realistic caps & anchors
        ultra_ev_5h = UsageEvent(
            agent="antigravity",
            timestamp=now_ts - 3600.0,
            model="gemini-2.5-pro",
            input_tokens=36_000_000,
            output_tokens=2_000_000,
        )
        ultra_ev_7d = UsageEvent(
            agent="antigravity",
            timestamp=now_ts - 2 * 86400.0,
            model="gemini-2.5-pro",
            input_tokens=340_000_000,
            output_tokens=12_000_000,
        )
        cal = calibrate_antigravity_from_sync(
            dict(sole_accts["solo@example.com"]),
            [ultra_ev_5h, ultra_ev_7d],
            used_5h_pct=10.0,
            resets_5h_ts=now_ts + 4 * 3600.0,
            used_7d_pct=10.0,
            resets_7d_ts=now_ts + 5 * 86400.0,
            now_ts=now_ts,
        )
        self.assertEqual(cal["5h_reset_anchor_ts"], (now_ts + 4 * 3600.0) - 5 * 3600.0)
        self.assertEqual(cal["7d_reset_anchor_ts"], now_ts + 5 * 86400.0)
        self.assertEqual(cal["budget_5h"], 380_000_000)
        self.assertEqual(cal["budget_7d"], 3_900_000_000)
        self.assertEqual(cal["plan_tier"], "ultra")

    def test_t043_glass_drag_theme_accent_curvy_notch_and_light_readability(self) -> None:
        from config import AppConfig
        from models import AccountQuotaRow, WindowQuotaState
        from motion import GlassBackdropPlate, _acrylic_gradient_color, create_frameless_drag_handlers
        from taskbar_bar import NOTCH_FLARE_RADIUS, NOTCH_OUTER_RADIUS, render_ring_capsule_v2
        from theme import contrast_ratio, parse_hex_rgb, resolve_palette

        # 1. GlassBackdropPlate drag forwarding & create_frameless_drag_handlers
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            plate = GlassBackdropPlate(tk_root)
            calls: list[tuple[str, int, int]] = []
            try:
                plate.bind_forwarding(
                    on_drag_press=lambda x, y: calls.append(("press", x, y)),
                    on_drag_motion=lambda x, y: calls.append(("motion", x, y)),
                    on_drag_release=lambda x, y: calls.append(("release", x, y)),
                )
                self.assertTrue(bool(plate.win.bind("<ButtonPress-1>")))
                self.assertTrue(bool(plate.win.bind("<B1-Motion>")))
                self.assertTrue(bool(plate.win.bind("<ButtonRelease-1>")))
            finally:
                plate.destroy()

            drag_win = tk.Toplevel(tk_root)
            drag_win.overrideredirect(True)
            drag_win.geometry("260x180+120+120")
            drag_win.update_idletasks()
            try:
                moved_to: list[tuple[int, int]] = []
                p_fn, m_fn, r_fn = create_frameless_drag_handlers(drag_win, on_moved=lambda x, y: moved_to.append((x, y)))
                p_fn(140, 140)
                m_fn(220, 200)
                r_fn(220, 200)
                self.assertTrue(moved_to, "create_frameless_drag_handlers did not move window")
                self.assertGreater(moved_to[-1][0], 120)
                self.assertGreater(moved_to[-1][1], 120)
            finally:
                drag_win.destroy()
        finally:
            tk_root.destroy()

        # 2. Theme-following interactive accents & 6-swatch x 4-surface WCAG AA contrast
        warm_pal = resolve_palette("glass", "#D6B77E", 0.47, glass_backdrop="acrylic")
        wr, _wg, wb = parse_hex_rgb(warm_pal.accent)
        wcr, _wcg, wcb = parse_hex_rgb(warm_pal.action_glass_control_border)
        self.assertGreater(wr, wb, f"Warm Sand accent should be warm bronze, got {warm_pal.accent}")
        self.assertGreater(wcr, wcb, f"Warm Sand control border should be warm bronze, got {warm_pal.action_glass_control_border}")

        em_pal = resolve_palette("glass", "#0A2E24", 0.80, glass_backdrop="acrylic")
        er, eg, eb = parse_hex_rgb(em_pal.accent)
        self.assertGreater(eg, eb, f"Emerald accent should be green, got {em_pal.accent}")
        self.assertGreater(eg, er, f"Emerald accent should be green, got {em_pal.accent}")

        obs_pal = resolve_palette("glass", "#1C1C1E", 0.80, glass_backdrop="acrylic")
        or_, _og, ob = parse_hex_rgb(obs_pal.accent)
        self.assertGreater(ob, or_, f"Obsidian neutral should keep cobalt blue, got {obs_pal.accent}")

        swatches = ("#1C1C1E", "#D6B77E", "#0F172A", "#F1F5F9", "#0A2E24", "#2A1620")
        for sw in swatches:
            for mat in ("acrylic", "mica", "mica_alt", "solid"):
                bt = "color" if mat == "solid" else "glass"
                pal = resolve_palette(bt, sw, 0.80, glass_backdrop=mat)
                for surf in (pal.bg_root, pal.bg_elevated, pal.bg_pill):
                    self.assertGreaterEqual(contrast_ratio(pal.text_primary, surf), 4.5, f"{sw}/{mat} text_primary")
                    self.assertGreaterEqual(contrast_ratio(pal.text_secondary, surf), 4.5, f"{sw}/{mat} text_secondary")
                    self.assertGreaterEqual(contrast_ratio(pal.text_muted, surf), 4.5, f"{sw}/{mat} text_muted")
                    self.assertGreaterEqual(contrast_ratio(pal.action_glass_border, surf), 3.0, f"{sw}/{mat} action_glass_border")
                self.assertGreaterEqual(
                    contrast_ratio(pal.action_glass_fg, pal.action_glass_bg),
                    5.0,
                    f"{sw}/{mat} action_glass_fg/bg",
                )

        # 3. Curvier sweeping edge notch & smooth stadium floating capsule
        self.assertEqual(NOTCH_OUTER_RADIUS, 24)
        self.assertEqual(NOTCH_FLARE_RADIUS, 18)
        row = AccountQuotaRow(
            row_key="antigravity::test@example.com",
            provider="antigravity",
            account_id="test@example.com",
            display_name="Test",
            short_label="AG1",
            accent_color="#5B9CF6",
            w5h=WindowQuotaState(window_key="5h", left_percent=62.0, used_percent=38.0, dot_color="green"),
            w7d=WindowQuotaState(window_key="7d", left_percent=70.0, used_percent=30.0, dot_color="green"),
        )
        cfg_n = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#D6B77E", bar_opacity=0.25)
        cfg_hi = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#D6B77E", bar_opacity=0.90)
        notch_im, _ = render_ring_capsule_v2(None, cfg_n, dock_edge="right", slots_override=[row])
        float_im, _ = render_ring_capsule_v2(None, cfg_n, dock_edge="free", slots_override=[row])
        float_hi, _ = render_ring_capsule_v2(None, cfg_hi, dock_edge="free", slots_override=[row])
        self.assertGreater(notch_im.height, float_im.height)
        self.assertEqual(float_im.getpixel((0, 0))[3], 0)
        self.assertLess(
            float_im.getpixel((float_im.width // 2, float_im.height - 6))[3],
            float_hi.getpixel((float_hi.width // 2, float_hi.height - 6))[3],
        )

        # 4. Crisp Light Glass readability & raised veil floor
        for surf in (warm_pal.bg_root, warm_pal.bg_elevated, warm_pal.bg_pill):
            self.assertGreaterEqual(contrast_ratio(warm_pal.text_muted, surf), 7.0)
        a_20 = (_acrylic_gradient_color("#D6B77E", True, 0.20, "acrylic") >> 24) & 0xFF
        a_100 = (_acrylic_gradient_color("#D6B77E", True, 1.00, "acrylic") >> 24) & 0xFF
        self.assertGreaterEqual(a_20, 0x72)
        self.assertEqual(a_100, 0xE6)
        self.assertLess(a_20, a_100)

    def test_t045_segmented_no_clip_and_smooth_glass_drag(self) -> None:
        import settings_window as sw_mod
        from icons import render_segmented_control_animated
        from motion import GlassBackdropPlate, create_frameless_drag_handlers
        from theme import parse_hex_rgb, resolve_palette

        # 1. SEG_W fits strictly inside card interior (PAGE_W - 8 - 2 * CARD_PAD_X = 384)
        card_inner = (sw_mod.PAGE_W - 8) - 2 * sw_mod.CARD_PAD_X
        self.assertLessEqual(sw_mod.SEG_W, card_inner)

        # 2. All 4 border midpoints of segmented control are opaque and distinct from bg_pill
        pal = resolve_palette("glass", "#D6B77E", 0.70, glass_backdrop="acrylic")
        seg_im = render_segmented_control_animated(
            [("taskbar", "Taskbar Bar"), ("bubble", "Side / Bubble")],
            0.0,
            width=sw_mod.SEG_W,
            height=28,
            palette=pal,
            outer_fill=None,
        )
        w, h = seg_im.size
        pill_rgb = parse_hex_rgb(pal.bg_pill)
        for label, pt in (
            ("left", (0, h // 2)),
            ("right", (w - 1, h // 2)),
            ("top", (w // 2, 0)),
            ("bottom", (w // 2, h - 1)),
        ):
            r, g, b, a = seg_im.getpixel(pt)
            self.assertEqual(a, 255, f"{label} edge alpha={a}")
            self.assertNotEqual((r, g, b), pill_rgb, f"{label} edge matches bg_pill")

        # 3 & 4. begin_drag / end_drag toggles _dragging_fast & moves win + plate atomically
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            front = tk.Toplevel(tk_root)
            front.overrideredirect(True)
            front.geometry("320x200+140+140")
            front.update_idletasks()
            plate = GlassBackdropPlate(tk_root)
            try:
                plate.apply("acrylic", True, "#D6B77E", 0.70)
                plate.attach(front)
                plate.sync(front, 140, 140, 320, 200, visible=True, topmost=False)
                front.deiconify()
                front.update_idletasks()
                plate.begin_drag()
                self.assertTrue(plate._dragging_fast)
                plate.end_drag()
                self.assertFalse(plate._dragging_fast)

                moved: list[tuple[int, int]] = []
                p_fn, m_fn, r_fn = create_frameless_drag_handlers(
                    front,
                    on_moved=lambda x, y: moved.append((x, y)),
                    plate=plate,
                )
                p_fn(180, 180)
                self.assertFalse(plate._dragging_fast)
                m_fn(260, 230)
                self.assertTrue(plate._dragging_fast)
                r_fn(260, 230)
                self.assertFalse(plate._dragging_fast)
                self.assertTrue(moved)
                self.assertGreater(moved[-1][0], 140)
                self.assertGreater(moved[-1][1], 140)
            finally:
                plate.destroy()
                front.destroy()
        finally:
            tk_root.destroy()

    def test_t047_atomic_theme_switch_and_click_never_drops_blur(self) -> None:
        import inspect
        import motion as motion_mod
        import settings_window as sw_mod
        from theme import contrast_ratio, resolve_palette

        # 1. Stationary click & body click do NOT start drag; header drag keeps real Acrylic (never state 2/3)
        bd_src = inspect.getsource(motion_mod.GlassBackdropPlate.begin_drag)
        self.assertNotIn("_ACCENT_ENABLE_BLURBEHIND", bd_src)
        self.assertNotIn("_ACCENT_ENABLE_TRANSPARENTGRADIENT", bd_src)
        self.assertIn("_FREEZE_DEPTH", inspect.getsource(motion_mod.apply_win11_backdrop))
        render_src = inspect.getsource(sw_mod.SettingsWindow.render)
        self.assertNotIn("win32_freeze_redraw(self.win)", render_src)

        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            front = tk.Toplevel(tk_root)
            front.overrideredirect(True)
            front.geometry("420x360+160+160")
            front.update_idletasks()
            plate = motion_mod.GlassBackdropPlate(tk_root)
            try:
                plate.apply("acrylic", True, "#D6B77E", 0.42)
                plate.attach(front)
                plate.sync(front, 160, 160, 420, 360, visible=True, topmost=False)
                front.deiconify()
                front.update_idletasks()

                def _in_hdr_or_foot(_xr: int, yr: int) -> bool:
                    y_rel = int(yr) - int(front.winfo_rooty())
                    return y_rel <= 58 or y_rel >= (360 - 54)

                moved: list[tuple[int, int]] = []
                p_fn, m_fn, r_fn = motion_mod.create_frameless_drag_handlers(
                    front,
                    on_moved=lambda x, y: moved.append((x, y)),
                    plate=plate,
                    can_start=_in_hdr_or_foot,
                )
                # Stationary click in header keeps blur intact
                p_fn(220, 180)
                self.assertFalse(plate._dragging_fast)
                m_fn(222, 182)
                self.assertFalse(plate._dragging_fast)
                r_fn(222, 182)
                self.assertFalse(moved)

                # Body click (y_rel=200) does NOT start drag
                p_fn(220, 360)
                m_fn(300, 400)
                r_fn(300, 400)
                self.assertFalse(plate._dragging_fast)
                self.assertFalse(moved)

                # Header drag >4px engages fast-drag tracking while keeping real Acrylic (state 4) active
                p_fn(220, 180)
                self.assertFalse(plate._dragging_fast)
                m_fn(290, 220)
                self.assertTrue(plate._dragging_fast)
                self.assertTrue(moved)
                r_fn(290, 220)
                self.assertFalse(plate._dragging_fast)
            finally:
                plate.destroy()
                front.destroy()
        finally:
            tk_root.destroy()

        # 2. Luminous Light Acrylic alpha floors & deep ink contrast
        a_20 = (motion_mod._acrylic_gradient_color("#D6B77E", True, 0.20, "acrylic") >> 24) & 0xFF
        a_42 = (motion_mod._acrylic_gradient_color("#D6B77E", True, 0.42, "acrylic") >> 24) & 0xFF
        a_100 = (motion_mod._acrylic_gradient_color("#D6B77E", True, 1.00, "acrylic") >> 24) & 0xFF
        self.assertEqual(a_20, 0x72)
        self.assertLessEqual(a_42, 0x96)
        self.assertEqual(a_100, 0xE6)
        warm_pal = resolve_palette("glass", "#D6B77E", 0.42, glass_backdrop="acrylic")
        for surf in (warm_pal.bg_root, warm_pal.bg_elevated, warm_pal.bg_pill):
            self.assertGreaterEqual(contrast_ratio(warm_pal.text_muted, surf), 7.0)
            self.assertGreaterEqual(contrast_ratio(warm_pal.text_secondary, surf), 8.0)
            self.assertGreaterEqual(contrast_ratio(warm_pal.text_primary, surf), 10.0)

    def test_t049_zero_blank_flash_on_page_switch_and_zero_key_flash_on_polarity(self) -> None:
        import ctypes
        import inspect
        import icons as icons_mod
        import motion as motion_mod
        import settings_window as sw_mod
        from config import AppConfig
        from ui import MonitorFlyout

        # 1. win32_freeze_redraw never clears WS_VISIBLE on Toplevel or children of colorkey glass Toplevel
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            top = tk.Toplevel(tk_root)
            top.overrideredirect(True)
            top.geometry("240x160+120+120")
            top.configure(bg="#F2EEF3")
            top.wm_attributes("-transparentcolor", "#F2EEF3")
            child = tk.Frame(top, bg="#FFFFFF", width=100, height=60)
            child.pack()
            top.deiconify()
            top.update()
            top_hwnd = int(ctypes.windll.user32.GetAncestor(int(top.winfo_id()), 2) or int(top.winfo_id()))
            ch_hwnd = int(child.winfo_id())
            self.assertTrue(bool(ctypes.windll.user32.IsWindowVisible(top_hwnd)))
            self.assertTrue(bool(ctypes.windll.user32.IsWindowVisible(ch_hwnd)))
            try:
                with motion_mod.win32_freeze_redraw(top):
                    self.assertTrue(bool(ctypes.windll.user32.IsWindowVisible(top_hwnd)))
                with motion_mod.win32_freeze_redraw(child):
                    self.assertTrue(bool(ctypes.windll.user32.IsWindowVisible(ch_hwnd)))
            finally:
                top.destroy()
        finally:
            tk_root.destroy()

        # 2. Neither SettingsWindow.render nor MonitorFlyout.apply_theme calls win32_freeze_redraw(self.win)
        self.assertNotIn("win32_freeze_redraw(self.win)", inspect.getsource(sw_mod.SettingsWindow.render))
        self.assertNotIn("win32_freeze_redraw(self.win)", inspect.getsource(MonitorFlyout.apply_theme))

        # 3. Caches active in icons.py
        self.assertTrue(hasattr(icons_mod.load_ui_font, "cache_info"))
        icons_mod._PANEL_BG_CACHE.clear()
        icons_mod._SIDEBAR_NAV_CACHE.clear()
        pal = resolve_palette("glass", "#D6B77E", 0.42, glass_backdrop="acrylic")
        p1 = icons_mod.render_rounded_panel_bg(120, 60, "#FFFFFF", pal.border_outer, radius=8, surface_bg="#F2EEF3", palette=pal)
        self.assertEqual(len(icons_mod._PANEL_BG_CACHE), 1)
        p2 = icons_mod.render_rounded_panel_bg(120, 60, "#FFFFFF", pal.border_outer, radius=8, surface_bg="#F2EEF3", palette=pal)
        self.assertEqual(p1.tobytes(), p2.tobytes())
        self.assertEqual(len(icons_mod._PANEL_BG_CACHE), 1)
        n1 = icons_mod.render_sidebar_nav_item("general", "General", active=True, palette=pal, surface_bg="#F2EEF3")
        self.assertEqual(len(icons_mod._SIDEBAR_NAV_CACHE), 1)
        n2 = icons_mod.render_sidebar_nav_item("general", "General", active=True, palette=pal, surface_bg="#F2EEF3")
        self.assertEqual(n1.tobytes(), n2.tobytes())
        self.assertEqual(len(icons_mod._SIDEBAR_NAV_CACHE), 1)

        # 4. SettingsWindow live page switch keeps IsWindowVisible True & alpha == 1.0 + skips unchanged Providers poll
        tk_root = tk.Tk()
        tk_root.withdraw()
        try:
            cfg = AppConfig(bar_theme="glass", glass_backdrop="acrylic", bar_color="#D6B77E", bar_opacity=0.42)
            fly = MonitorFlyout(
                root=tk_root,
                config=cfg,
                get_anchor_rect=lambda: (1000, 1000, 1200, 1040),
                on_range_change=lambda _r: None,
                on_refresh=lambda: None,
                on_toggle_pin=lambda: None,
                on_save_settings=lambda _c, _s: None,
                on_reset_bar_pos=lambda: None,
                on_quit=lambda: None,
                get_startup_state=lambda: False,
            )
            acts = sw_mod.SettingsActions(
                select_theme=lambda _t, _c: None,
                select_display_mode=lambda _m: None,
                select_range=lambda _r: None,
                toggle_bar=lambda: None,
                get_bar_visible=lambda: True,
                toggle_pin=lambda: None,
                get_pinned=lambda: False,
                toggle_startup=lambda: None,
                get_startup=lambda: False,
                open_data_dir=lambda: None,
                claude_sign_in=lambda *a, **kw: None,
                claude_sign_out=lambda *a, **kw: None,
                claude_refresh=lambda *a, **kw: None,
                get_claude_status=lambda: None,
            )
            sw = sw_mod.SettingsWindow(root=tk_root, flyout=fly, actions=acts)
            try:
                sw.open("general")
                tk_root.update()
                assert sw.win is not None
                sw_hwnd = int(ctypes.windll.user32.GetAncestor(int(sw.win.winfo_id()), 2) or int(sw.win.winfo_id()))
                orig_rp = sw._render_page
                mid_checks: list[tuple[bool, float]] = []

                def _spied_rp(box: tk.Frame, p: object) -> None:
                    mid_checks.append((
                        bool(ctypes.windll.user32.IsWindowVisible(sw_hwnd)),
                        float(sw.win.attributes("-alpha")),
                    ))
                    orig_rp(box, p)

                sw._render_page = _spied_rp  # type: ignore[method-assign]
                for target_page in ("pill", "providers"):
                    sw._switch(target_page)
                    self.assertTrue(bool(ctypes.windll.user32.IsWindowVisible(sw_hwnd)))
                    self.assertGreaterEqual(float(sw.win.attributes("-alpha")), 0.99)
                self.assertTrue(mid_checks)
                for vis, alpha in mid_checks:
                    self.assertTrue(vis)
                    self.assertGreaterEqual(alpha, 0.99)

                # Unchanged Providers data skips schedule_render()
                sw._render_job = None
                sw.notify_data_changed()
                self.assertIsNone(sw._render_job)
            finally:
                sw.close(animate=False)
                fly.destroy()
        finally:
            tk_root.destroy()

    def test_release_privacy_clean_defaults(self) -> None:
        self.assertEqual(default_antigravity_accounts(), {})
        forbidden = (
            "w51893812",
            "iyvcgnzdwmot88",
            "egg soft",
            "weselan",
            "c:\\users\\eugene",
        )
        skip_parts = {"tests", "build", "dist", ".neon-crew", "anti-slop", "__pycache__"}
        py_files: list[Path] = []
        for p in APP_ROOT.rglob("*.py"):
            rel_parts = set(p.relative_to(APP_ROOT).parts)
            if rel_parts & skip_parts or any(part.startswith("_backup_") for part in rel_parts):
                continue
            py_files.append(p)
        self.assertTrue(py_files)
        for p in py_files:
            low = p.read_text(encoding="utf-8", errors="ignore").lower()
            for needle in forbidden:
                self.assertNotIn(needle, low, f"Personal string {needle!r} found in {p}")


if __name__ == "__main__":
    unittest.main()
