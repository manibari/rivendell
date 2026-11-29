"""Token usage from Codex CLI session rollouts.

Codex (ChatGPT subscription) writes one JSONL per session under
~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl. Unlike Claude Code it does not
log per-request usage; it emits `token_count` events carrying a CUMULATIVE
`total_token_usage`, so per-request usage is the delta between consecutive
events. The output shape is identical to tokens._parse_jsonl_granular so the
same cache, merge and date filter apply to both sources.

Added 2026-09-26 (Peter): the /tokens page counted Claude Code only, and the
ask was one combined total with Codex models listed alongside Claude models.
Codex is subscription-billed; the cost shown is the OpenAI API list-price
equivalent (what the same tokens would cost on the API), flagged
`billing: subscription` so the UI can say it is not the actual bill.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

CODEX_HOME = Path.home() / ".codex"
CODEX_SESSION_DIRS = (CODEX_HOME / "sessions", CODEX_HOME / "archived_sessions")

# Models that come through Codex. Anything matching is subscription-billed.
CODEX_MODEL_PREFIXES = ("gpt-", "o1", "o3", "o4", "codex")

# response_item payload types that are tool invocations
_TOOL_CALL_TYPES = {"function_call", "custom_tool_call", "local_shell_call", "web_search_call"}

_USAGE_KEYS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
               "output_tokens", "total_tokens")


UNKNOWN_CODEX_MODEL = "codex-unknown-model"

# OpenAI list prices per 1M tokens, short-context tier (<272K), from
# developers.openai.com/api/docs/pricing as of 2026-09-26. Long-context
# requests bill ~2x but the rollout log carries no per-request context length,
# so the estimate is a floor. A model missing here costs 0, never a default.
OPENAI_PRICING: dict[str, dict[str, float]] = {
    "gpt-6-astra":  {"input": 10.0, "output": 50.0, "cache_read": 1.0,  "cache_create": 12.5},
    "gpt-6-sol":    {"input": 2.0,  "output": 10.0, "cache_read": 0.2,  "cache_create": 2.5},
    "gpt-5.6-sol":  {"input": 4.0,  "output": 20.0, "cache_read": 0.4,  "cache_create": 5.0},
    "gpt-5.6-luna": {"input": 0.2,  "output": 1.2,  "cache_read": 0.02, "cache_create": 0.25},
    "gpt-5.5":      {"input": 5.0,  "output": 30.0, "cache_read": 0.5,  "cache_create": 6.25},
    "gpt-5.3-codex": {"input": 1.75, "output": 14.0, "cache_read": 0.175, "cache_create": 2.1875},
}


def estimate_codex_cost(model: str, input_t: int, output_t: int,
                        cache_read: int, cache_create: int) -> float:
    """API-equivalent USD for a Codex model; 0 when the model is not priced."""
    p = OPENAI_PRICING.get(model)
    if not p:
        return 0.0
    return (
        input_t * p["input"] / 1_000_000
        + output_t * p["output"] / 1_000_000
        + cache_read * p["cache_read"] / 1_000_000
        + cache_create * p["cache_create"] / 1_000_000
    )


def _provenance_model(session_meta: dict) -> str:
    """Pre-0.150 rollouts (2026-08) name the model only under
    base_instructions.provenance, not on session_meta / turn_context."""
    base = session_meta.get("base_instructions")
    if isinstance(base, dict):
        prov = base.get("provenance")
        if isinstance(prov, dict):
            return prov.get("model") or ""
    return ""


def is_codex_model(model: str) -> bool:
    return model.startswith(CODEX_MODEL_PREFIXES)


def iter_codex_sessions() -> list[Path]:
    files: list[Path] = []
    for root in CODEX_SESSION_DIRS:
        if root.is_dir():
            files.extend(root.rglob("*.jsonl"))
    return files


def _usage_delta(prev: dict, cur: dict) -> dict:
    """Difference of two cumulative usage dicts, never negative (a counter
    reset after compaction would otherwise subtract)."""
    return {k: max(0, (cur.get(k) or 0) - (prev.get(k) or 0)) for k in _USAGE_KEYS}


def parse_codex_session(path: Path, fallback_project: str,
                        cwd_to_project: Callable[[str], str]) -> dict:
    """Parse a rollout with the incremental parser's stateful line logic."""
    from monitoring.usage.usage_ingest import aggregate_file
    return aggregate_file(path, "codex", fallback_project, cwd_to_project)
