from __future__ import annotations

from typing import Mapping

# USD per 1,000,000 tokens: (input, cache_read, cache_write, output)
# These are reference API-equivalent rates used for cost visibility.
DEFAULT_RATES: dict[str, tuple[float, float, float, float]] = {
    # Claude models
    "claude-opus-5": (15.00, 1.50, 18.75, 75.00),
    "claude-opus-4-5": (5.00, 0.50, 6.25, 25.00),
    "claude-opus-4": (15.00, 1.50, 18.75, 75.00),
    "claude-opus": (15.00, 1.50, 18.75, 75.00),
    "claude-sonnet-4": (3.00, 0.30, 3.75, 15.00),
    "claude-sonnet": (3.00, 0.30, 3.75, 15.00),
    "claude-haiku-4": (1.00, 0.10, 1.25, 5.00),
    "claude-haiku-3-5": (0.80, 0.08, 1.00, 4.00),
    "claude-haiku": (0.80, 0.08, 1.00, 4.00),
    # Gemini / Antigravity models
    "claude-opus-5-5": (15.00, 1.50, 18.75, 75.00),
    "claude-sonnet-5-5": (3.00, 0.30, 3.75, 15.00),
    "gemini-4-hydrogen": (2.50, 0.25, 0.00, 15.00),
    "gemini-4-neon": (1.25, 0.125, 0.00, 10.00),
    "gemini-4-carbon": (1.25, 0.125, 0.00, 10.00),
    "gemini-4-argon": (0.30, 0.03, 0.00, 2.50),
    "gemini-3-pro": (1.25, 0.125, 0.00, 10.00),
    "gemini-3-flash": (0.30, 0.03, 0.00, 2.50),
    "gemini-2.5-pro": (1.25, 0.125, 0.00, 10.00),
    "gemini-2.5-flash": (0.30, 0.03, 0.00, 2.50),
    "gemini-2.0-flash": (0.10, 0.025, 0.00, 0.40),
    "gemini-pro": (1.25, 0.125, 0.00, 10.00),
    "gemini-flash": (0.30, 0.03, 0.00, 2.50),
    # OpenAI / Codex models
    "gpt-5-codex": (1.25, 0.125, 0.00, 10.00),
    "gpt-5.1-codex": (1.25, 0.125, 0.00, 10.00),
    "gpt-5.2-codex": (1.75, 0.175, 0.00, 14.00),
    "gpt-5-mini": (0.25, 0.025, 0.00, 2.00),
    "gpt-5": (1.25, 0.125, 0.00, 10.00),
    "codex-mini": (1.50, 0.375, 0.00, 6.00),
    "o4-mini": (1.10, 0.275, 0.00, 4.40),
    "o3": (2.00, 0.50, 0.00, 8.00),
    "gpt-4.1": (2.00, 0.50, 0.00, 8.00),
    "gpt-4o": (2.50, 1.25, 0.00, 10.00),
    # CodexBar Cloud LLM reference rates
    "deepseek": (0.27, 0.07, 0.00, 1.10),
    "kimi": (0.60, 0.15, 0.00, 2.50),
    "moonshot": (0.60, 0.15, 0.00, 2.50),
    "glm": (0.50, 0.10, 0.00, 2.00),
    "grok": (3.00, 0.75, 0.00, 15.00),
    "mistral": (0.40, 0.10, 0.00, 2.00),
    "qwen": (0.40, 0.10, 0.00, 1.60),
    "minimax": (0.30, 0.08, 0.00, 1.20),
}

AGENT_FALLBACK_RATES: dict[str, tuple[float, float, float, float]] = {
    "claude": (3.00, 0.30, 3.75, 15.00),
    "antigravity": (1.25, 0.125, 0.00, 10.00),
    "gemini": (1.25, 0.125, 0.00, 10.00),
    "codex": (1.25, 0.125, 0.00, 10.00),
}

_PRETTY_MODEL_MAP = {
    "gemini-4-neon-xhigh": "Gemini 4 Neon (XHigh)",
    "gemini-4-neon-high": "Gemini 4 Neon (High)",
    "gemini-4-neon-medium": "Gemini 4 Neon (Med)",
    "gemini-4-neon-low": "Gemini 4 Neon (Low)",
    "gemini-4-hydrogen-tiered-high": "Gemini 4 Hydrogen Tiered (High)",
    "gemini-4-hydrogen-xhigh": "Gemini 4 Hydrogen (XHigh)",
    "gemini-4-hydrogen-high": "Gemini 4 Hydrogen (High)",
    "gemini-4-hydrogen-medium": "Gemini 4 Hydrogen (Med)",
    "gemini-4-carbon-high": "Gemini 4 Carbon (High)",
    "gemini-4-carbon-medium": "Gemini 4 Carbon (Med)",
    "claude-opus-5-5-medium": "Claude Opus 5.5 (Med)",
}


def _resolve_rates(
    model: str,
    overrides: Mapping[str, Mapping[str, float]] | None = None,
) -> tuple[float, float, float, float]:
    m = (model or "").strip().lower()

    if overrides:
        for key, val in overrides.items():
            k = key.strip().lower()
            if k and (k == m or k in m):
                return (
                    float(val.get("input", 1.25)),
                    float(val.get("cache_read", 0.125)),
                    float(val.get("cache_write", 0.0)),
                    float(val.get("output", 10.0)),
                )

    # Longest-prefix/substring match first so specific variants win over generic ones
    for key in sorted(DEFAULT_RATES.keys(), key=len, reverse=True):
        if key in m:
            return DEFAULT_RATES[key]

    if "opus" in m:
        return DEFAULT_RATES["claude-opus"]
    if "sonnet" in m:
        return DEFAULT_RATES["claude-sonnet"]
    if "haiku" in m:
        return DEFAULT_RATES["claude-haiku"]
    if "flash" in m:
        return DEFAULT_RATES["gemini-flash"]
    if "hydrogen" in m:
        return DEFAULT_RATES["gemini-4-hydrogen"]
    if "neon" in m or "gemini" in m:
        return DEFAULT_RATES["gemini-4-neon"]
    if "codex" in m or "gpt-" in m or m.startswith("o3") or m.startswith("o4"):
        return DEFAULT_RATES["codex-mini"] if "mini" in m else DEFAULT_RATES["gpt-5"]

    return AGENT_FALLBACK_RATES["gemini"]


def _has_override(
    model: str,
    overrides: Mapping[str, Mapping[str, float]] | None,
) -> bool:
    if not overrides:
        return False
    m = (model or "").strip().lower()
    return any(k.strip().lower() in m for k in overrides if k.strip())


def estimate_cost(
    model: str,
    input_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
    output_tokens: int,
    overrides: Mapping[str, Mapping[str, float]] | None = None,
    agent_id: str = "",
) -> float:
    """Estimate API-equivalent USD cost from token counts ($0.00 for local Ollama/free models)."""
    m = (model or "").strip().lower()
    if not _has_override(m, overrides):
        if m.endswith("-free") or m.endswith(":free"):
            return 0.0
        if agent_id == "ollama":
            return 0.0
        if agent_id in ("openwebui", "opencode"):
            paid_cloud_markers = ("claude", "gpt-", "o3", "o4", "gemini-")
            if ":" in m or not any(tok in m for tok in paid_cloud_markers):
                return 0.0

    r_in, r_cr, r_cw, r_out = _resolve_rates(model, overrides=overrides)
    cost = (
        max(0, input_tokens) * r_in
        + max(0, cache_read_tokens) * r_cr
        + max(0, cache_write_tokens) * r_cw
        + max(0, output_tokens) * r_out
    ) / 1_000_000.0
    return cost


def format_tokens(n: int | float) -> str:
    """Format large token counts concisely (e.g. 12.4M, 612K, 850)."""
    val = float(max(0, n))
    if val >= 1_000_000_000:
        return f"{val / 1_000_000_000:.2f}B"
    if val >= 100_000_000:
        return f"{val / 1_000_000:.0f}M"
    if val >= 10_000_000:
        return f"{val / 1_000_000:.1f}M"
    if val >= 1_000_000:
        return f"{val / 1_000_000:.2f}M"
    if val >= 100_000:
        return f"{val / 1_000:.0f}K"
    if val >= 10_000:
        return f"{val / 1_000:.1f}K"
    if val >= 1_000:
        return f"{val / 1_000:.1f}K"
    return f"{int(val)}"


def format_cost(usd: float) -> str:
    """Format USD cost compactly."""
    if usd < 0.005:
        return "$0.00"
    if usd < 10.0:
        return f"${usd:.2f}"
    if usd < 1000.0:
        return f"${usd:.1f}"
    return f"${usd:,.0f}"


def pretty_model_name(raw: str) -> str:
    """Convert raw model identifier into a clean readable label."""
    if not raw:
        return "Unknown Model"
    low = raw.strip().lower()
    if low in _PRETTY_MODEL_MAP:
        return _PRETTY_MODEL_MAP[low]

    # Strip trailing date stamp like -20250929 or -20260101
    parts = raw.strip().split("-")
    if len(parts) > 2 and parts[-1].isdigit() and len(parts[-1]) == 8:
        parts = parts[:-1]

    # Capitalize cleanly
    cleaned: list[str] = []
    for p in parts:
        pl = p.lower()
        if pl in {"gpt", "o3", "o4"}:
            cleaned.append(pl.upper())
        elif pl == "xhigh":
            cleaned.append("(XHigh)")
        elif pl in {"high", "medium", "low"}:
            cleaned.append(f"({pl.title()})")
        elif pl.replace(".", "", 1).isdigit():
            if cleaned:
                cleaned[-1] = f"{cleaned[-1]} {p}" if not cleaned[-1][-1].isdigit() else f"{cleaned[-1]}.{p}"
            else:
                cleaned.append(p)
        else:
            cleaned.append(p.capitalize())
    return " ".join(cleaned)
