"""Gemini usage written locally by Codex CLI and the company gateway."""

from __future__ import annotations

import os
from pathlib import Path

GEMINI_HOME = Path.home() / ".codex-gemini"
GEMINI_SESSION_DIR = GEMINI_HOME / "sessions"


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
