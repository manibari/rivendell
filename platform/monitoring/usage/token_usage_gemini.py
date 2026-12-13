"""Read Gemini usage and estimate the company gateway list-price cost."""

from __future__ import annotations

import os
from pathlib import Path

GEMINI_HOME = Path.home() / ".codex-gemini"
GEMINI_SESSION_DIR = GEMINI_HOME / "sessions"

# USD per million tokens from the company gateway LiteLLM model info,
# GET https://gpt-gateway.chimes.ai/v1/model/info, read on 2026-12-14.
# The list has no cache-write price, so cache creation uses the input price.
GATEWAY_PRICING: dict[str, dict[str, float]] = {
    "gemini-4-neon": {"input": 3.0, "cache_read": 0.15, "output": 15.0},
    "gemini-4-argon": {"input": 2.0, "cache_read": 0.10, "output": 10.0},
    "gemini-4-hydrogen": {"input": 1.5, "cache_read": 0.075, "output": 7.5},
    "gemini-3.8-flash": {"input": 0.75, "cache_read": 0.075, "output": 3.75},
}


def estimate_gemini_cost(model: str, input_t: int, output_t: int,
                         cache_read: int, cache_create: int) -> float:
    """Return gateway list-price USD, or 0 for a model without a price."""
    price = GATEWAY_PRICING.get(model.strip())
    if not price:
        return 0.0
    return (
        input_t * price["input"] / 1_000_000
        + output_t * price["output"] / 1_000_000
        + cache_read * price["cache_read"] / 1_000_000
        + cache_create * price["input"] / 1_000_000
    )


def is_gemini_model(model: str) -> bool:
    return "gemini" in (model or "").lower()


def iter_gemini_sessions() -> list[Path]:
    if not GEMINI_SESSION_DIR.is_dir():
        return []
    return list(GEMINI_SESSION_DIR.rglob("rollout-*.jsonl"))


def gateway_log_path() -> Path:
    return Path(os.environ.get("GEMINI_GATEWAY_LOG", str(GEMINI_HOME / "gateway-calls.jsonl")))


def parse_gateway_calls(path: Path, _fallback_project: str) -> dict:
    """Group gateway calls using the shared incremental line parser."""
    from monitoring.usage.usage_ingest import aggregate_file
    return aggregate_file(path, "gateway", "token-waste-watch", lambda cwd: "")
