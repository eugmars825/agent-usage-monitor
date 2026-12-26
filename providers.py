from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProviderMeta:
    """Metadata describing a supported AI agent or LLM provider."""

    agent_id: str
    display_name: str
    badge: str
    accent_color: str
    category: str  # "local-agent" | "local-llm" | "ide-agent" | "cloud-api"
    default_enabled: bool = False
    default_pinned: bool = False
    default_5h_budget: int = 5_000_000
    default_paths_hint: str = ""
    process_names: tuple[str, ...] = ()
    default_7d_budget: int | None = None
    default_30d_budget: int | None = None


PROVIDER_CATALOG: tuple[ProviderMeta, ...] = (
    # --- Core 6 Pinned by Default ---
    ProviderMeta(
        agent_id="claude",
        display_name="Claude Code",
        badge="CC",
        accent_color="#D97757",
        category="local-agent",
        default_enabled=True,
        default_pinned=True,
        default_5h_budget=12_000_000,
        default_paths_hint=r"%USERPROFILE%\.claude\projects",
        process_names=("claude",),
        default_7d_budget=75_000_000,
        default_30d_budget=325_000_000,
    ),
    ProviderMeta(
        agent_id="antigravity",
        display_name="Antigravity",
        badge="AG",
        accent_color="#5B9CF6",
        category="local-agent",
        default_enabled=True,
        default_pinned=True,
        default_5h_budget=38_000_000,
        default_paths_hint=r"%USERPROFILE%\.gemini\antigravity\brain",
        process_names=("antigravity",),
        default_7d_budget=120_000_000,
        default_30d_budget=520_000_000,
    ),
    ProviderMeta(
        agent_id="gemini",
        display_name="Gemini CLI",
        badge="GM",
        accent_color="#A78BFA",
        category="local-agent",
        default_enabled=True,
        default_pinned=True,
        default_5h_budget=5_000_000,
        default_paths_hint=r"%USERPROFILE%\.gemini\tmp",
        process_names=("gemini",),
    ),
    ProviderMeta(
        agent_id="codex",
        display_name="Codex",
        badge="CX",
        accent_color="#34D399",
        category="local-agent",
        default_enabled=True,
        default_pinned=True,
        default_5h_budget=3_000_000,
        default_paths_hint=r"%USERPROFILE%\.codex\sessions",
        process_names=("codex",),
    ),
    ProviderMeta(
        agent_id="ollama",
        display_name="Ollama",
        badge="OL",
        accent_color="#F97316",
        category="local-llm",
        default_enabled=True,
        default_pinned=True,
        default_5h_budget=2_000_000,
        default_paths_hint=r"%LOCALAPPDATA%\Ollama\db.sqlite",
        process_names=("ollama", "ollama app"),
    ),
    ProviderMeta(
        agent_id="openwebui",
        display_name="OpenWebUI",
        badge="OW",
        accent_color="#06B6D4",
        category="local-llm",
        default_enabled=True,
        default_pinned=True,
        default_5h_budget=2_000_000,
        default_paths_hint=r"%USERPROFILE%\.open-webui\webui.db",
        process_names=("open-webui", "openwebui"),
    ),
    # --- Auto-detected local agent ---
    ProviderMeta(
        agent_id="opencode",
        display_name="OpenCode",
        badge="OC",
        accent_color="#EC4899",
        category="local-agent",
        default_enabled=True,
        default_pinned=False,
        default_5h_budget=3_000_000,
        default_paths_hint=r"%USERPROFILE%\.local\share\opencode\opencode.db",
        process_names=("opencode",),
    ),
    # --- CodexBar Catalog: Coding IDEs & Agents ---
    ProviderMeta(
        agent_id="cursor",
        display_name="Cursor",
        badge="CR",
        accent_color="#38BDF8",
        category="ide-agent",
        default_5h_budget=5_000_000,
        default_paths_hint=r"%APPDATA%\Cursor",
        process_names=("cursor",),
    ),
    ProviderMeta(
        agent_id="copilot",
        display_name="GitHub Copilot",
        badge="CP",
        accent_color="#60A5FA",
        category="ide-agent",
        default_5h_budget=5_000_000,
        default_paths_hint=r"%APPDATA%\GitHub Copilot",
        process_names=(),
    ),
    ProviderMeta(
        agent_id="windsurf",
        display_name="Windsurf",
        badge="WS",
        accent_color="#2DD4BF",
        category="ide-agent",
        default_5h_budget=5_000_000,
        default_paths_hint=r"%USERPROFILE%\.codeium\windsurf",
        process_names=("windsurf",),
    ),
    ProviderMeta(
        agent_id="cline",
        display_name="Cline",
        badge="CL",
        accent_color="#818CF8",
        category="ide-agent",
        default_5h_budget=3_000_000,
        default_paths_hint=r"%APPDATA%\Code\User\globalStorage\saoudrizwan.claude-dev",
        process_names=(),
    ),
    ProviderMeta(
        agent_id="kiro",
        display_name="Kiro",
        badge="KR",
        accent_color="#C084FC",
        category="ide-agent",
        default_5h_budget=5_000_000,
        default_paths_hint=r"%USERPROFILE%\.kiro",
        process_names=("kiro",),
    ),
    ProviderMeta(
        agent_id="warp",
        display_name="Warp",
        badge="WP",
        accent_color="#0EA5E9",
        category="ide-agent",
        default_5h_budget=3_000_000,
        default_paths_hint=r"%LOCALAPPDATA%\warp",
        process_names=("warp",),
    ),
    ProviderMeta(
        agent_id="zed",
        display_name="Zed AI",
        badge="ZD",
        accent_color="#F59E0B",
        category="ide-agent",
        default_5h_budget=3_000_000,
        default_paths_hint=r"%APPDATA%\Zed",
        process_names=("zed",),
    ),
    ProviderMeta(
        agent_id="amp",
        display_name="Amp",
        badge="AM",
        accent_color="#F43F5E",
        category="ide-agent",
        default_5h_budget=3_000_000,
        default_paths_hint=r"%USERPROFILE%\.amp",
        process_names=("amp",),
    ),
    ProviderMeta(
        agent_id="factory",
        display_name="Factory Droid",
        badge="FC",
        accent_color="#FB7185",
        category="ide-agent",
        default_5h_budget=3_000_000,
        default_paths_hint=r"%USERPROFILE%\.factory",
        process_names=("droid", "factory"),
    ),
    ProviderMeta(
        agent_id="augment",
        display_name="Augment",
        badge="AU",
        accent_color="#6366F1",
        category="ide-agent",
        default_5h_budget=3_000_000,
        default_paths_hint=r"%USERPROFILE%\.augment",
        process_names=(),
    ),
    ProviderMeta(
        agent_id="jetbrains",
        display_name="JetBrains AI",
        badge="JB",
        accent_color="#FB923C",
        category="ide-agent",
        default_5h_budget=3_000_000,
        default_paths_hint=r"%APPDATA%\JetBrains",
        process_names=("idea64", "pycharm64", "webstorm64"),
    ),
    ProviderMeta(
        agent_id="devin",
        display_name="Devin",
        badge="DV",
        accent_color="#14B8A6",
        category="ide-agent",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom log folder",
        process_names=(),
    ),
    ProviderMeta(
        agent_id="trae",
        display_name="Trae",
        badge="TR",
        accent_color="#22D3EE",
        category="ide-agent",
        default_5h_budget=5_000_000,
        default_paths_hint=r"%APPDATA%\Trae",
        process_names=("trae",),
    ),
    ProviderMeta(
        agent_id="qoder",
        display_name="Qoder",
        badge="QD",
        accent_color="#38BDF8",
        category="ide-agent",
        default_5h_budget=5_000_000,
        default_paths_hint=r"%USERPROFILE%\.qoder",
        process_names=("qoder",),
    ),
    # --- CodexBar Catalog: Cloud & API LLM Providers ---
    ProviderMeta(
        agent_id="openrouter",
        display_name="OpenRouter",
        badge="OR",
        accent_color="#8B5CF6",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="deepseek",
        display_name="DeepSeek",
        badge="DS",
        accent_color="#3B82F6",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="kimi",
        display_name="Kimi / Moonshot",
        badge="KM",
        accent_color="#6366F1",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="zai",
        display_name="Z.AI / GLM",
        badge="ZA",
        accent_color="#10B981",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="minimax",
        display_name="MiniMax",
        badge="MM",
        accent_color="#F472B6",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="grok",
        display_name="xAI Grok",
        badge="GK",
        accent_color="#E5E7EB",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="groq",
        display_name="Groq",
        badge="GQ",
        accent_color="#F97316",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="mistral",
        display_name="Mistral",
        badge="MS",
        accent_color="#FB923C",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="perplexity",
        display_name="Perplexity",
        badge="PX",
        accent_color="#22D3EE",
        category="cloud-api",
        default_5h_budget=3_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="vertexai",
        display_name="Vertex AI",
        badge="VX",
        accent_color="#4285F4",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="bedrock",
        display_name="AWS Bedrock",
        badge="BR",
        accent_color="#FF9900",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="fireworks",
        display_name="Fireworks AI",
        badge="FW",
        accent_color="#A855F7",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="qwen",
        display_name="Qwen Cloud",
        badge="QW",
        accent_color="#60A5FA",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="litellm",
        display_name="LiteLLM",
        badge="LL",
        accent_color="#34D399",
        category="cloud-api",
        default_5h_budget=5_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="huggingface",
        display_name="Hugging Face",
        badge="HF",
        accent_color="#FACC15",
        category="cloud-api",
        default_5h_budget=3_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="replicate",
        display_name="Replicate",
        badge="RP",
        accent_color="#94A3B8",
        category="cloud-api",
        default_5h_budget=3_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
    ProviderMeta(
        agent_id="elevenlabs",
        display_name="ElevenLabs",
        badge="EL",
        accent_color="#E2E8F0",
        category="cloud-api",
        default_5h_budget=1_000_000,
        default_paths_hint="Custom JSONL / JSON logs",
    ),
)

PROVIDER_MAP: dict[str, ProviderMeta] = {p.agent_id: p for p in PROVIDER_CATALOG}


def get_provider(agent_id: str) -> ProviderMeta | None:
    return PROVIDER_MAP.get(agent_id)


def is_local_llm(agent_id: str) -> bool:
    meta = PROVIDER_MAP.get(agent_id)
    return meta is not None and meta.category == "local-llm"


def default_enabled_ids() -> list[str]:
    return [p.agent_id for p in PROVIDER_CATALOG if p.default_enabled]


def default_pinned_ids() -> list[str]:
    return [p.agent_id for p in PROVIDER_CATALOG if p.default_pinned]


def default_budgets() -> dict[str, int]:
    return {p.agent_id: p.default_5h_budget for p in PROVIDER_CATALOG}
