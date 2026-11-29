"""Live development board API."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

from fastapi import APIRouter

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "platform" / "monitoring"))
from live import build_board  # noqa: E402

router = APIRouter()
_cache: dict = {}
_lock = threading.Lock()


@router.get("/api/live", tags=["Overview"])
def api_live() -> dict:
    with _lock:
        now = time.monotonic()
        if now >= _cache.get("until", 0):
            _cache["value"] = build_board()
            _cache["until"] = now + 5
        return _cache["value"]
