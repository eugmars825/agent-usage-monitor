from __future__ import annotations

from pathlib import Path

from collectors.antigravity import AntigravityCollector
from collectors.base import AgentCollector, CollectorResult
from collectors.claude import ClaudeCollector
from collectors.codex import CodexCollector
from collectors.codexbar_catalog import GenericProviderCollector
from collectors.gemini import GeminiCollector
from collectors.ollama import OllamaCollector
from collectors.opencode import OpenCodeCollector
from collectors.openwebui import OpenWebUICollector
from providers import PROVIDER_MAP


def build_collector(
    agent_id: str,
    home_dir: Path | None = None,
    openwebui_url: str = "",
    openwebui_api_key: str = "",
) -> AgentCollector | None:
    """Instantiate the appropriate collector for any catalog provider ID."""
    if agent_id == "claude":
        return ClaudeCollector(home_dir=home_dir)
    if agent_id == "antigravity":
        return AntigravityCollector(home_dir=home_dir)
    if agent_id == "gemini":
        return GeminiCollector(home_dir=home_dir)
    if agent_id == "codex":
        return CodexCollector(home_dir=home_dir)
    if agent_id == "ollama":
        return OllamaCollector(home_dir=home_dir)
    if agent_id == "openwebui":
        return OpenWebUICollector(
            home_dir=home_dir,
            api_url=openwebui_url,
            api_key=openwebui_api_key,
        )
    if agent_id == "opencode":
        return OpenCodeCollector(home_dir=home_dir)
    meta = PROVIDER_MAP.get(agent_id)
    if meta is not None:
        return GenericProviderCollector(meta=meta, home_dir=home_dir)
    return None


__all__ = [
    "AgentCollector",
    "CollectorResult",
    "ClaudeCollector",
    "AntigravityCollector",
    "GeminiCollector",
    "CodexCollector",
    "OllamaCollector",
    "OpenWebUICollector",
    "OpenCodeCollector",
    "GenericProviderCollector",
    "build_collector",
]
