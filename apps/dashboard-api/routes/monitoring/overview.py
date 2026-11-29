"""Aggregate platform health from periodically refreshed checks."""
from __future__ import annotations

import json
import os
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from lib.db import get_probes

router = APIRouter()
_CHECKS = {
    "ssot_drift": ("ssot", {"total_drift": -1, "agents_conf_only": [], "projects_json_only": []}),
    "disk": ("disk", {"percent": -1, "status": "error"}),
    "agent_drift": ("agents", {"total_drift": -1, "defined": 0, "loaded": 0,
                                "not_loaded": [], "loaded_not_in_conf": []}),
}
_results: dict[str, dict[str, Any]] = {}
_checked_at: str | None = None
_lock = threading.Lock()
_started = False


def _sk_command(repo_dir: Path) -> Path:
    return Path(os.environ.get("SK_CHECK_COMMAND", str(repo_dir / "bin" / "sk")))


def _check(name: str, default: dict[str, Any]) -> dict[str, Any]:
    repo_dir = Path(__file__).resolve().parents[4]
    try:
        result = subprocess.run([str(_sk_command(repo_dir)), "check", name, "--json"],
                                capture_output=True, text=True, timeout=10, cwd=str(repo_dir))
        if result.stdout.strip():
            return json.loads(result.stdout)
        return {**default, "error": f"sk check {name} 未回傳結果（代碼 {result.returncode}）"}
    except subprocess.TimeoutExpired:
        return {**default, "error": f"sk check {name} 逾時（超過 10 秒）"}
    except json.JSONDecodeError as exc:
        return {**default, "error": f"JSON 解析失敗：{exc}"}
    except FileNotFoundError:
        return {**default, "error": "找不到 sk 指令"}


def refresh_health() -> None:
    global _checked_at
    results = {key: _check(name, default) for key, (name, default) in _CHECKS.items()}
    with _lock:
        _results.update(results)
        _checked_at = datetime.now(timezone.utc).isoformat()


def _refresh_loop() -> None:
    while True:
        refresh_health()
        threading.Event().wait(300)


def start_health_refresher() -> None:
    global _started
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_refresh_loop, daemon=True, name="health-refresher").start()


@router.on_event("startup")
def _startup() -> None:
    start_health_refresher()


@router.get("/api/health", tags=["Health"])
def api_health() -> dict[str, Any]:
    with _lock:
        values = {key: dict(_results.get(key, {**default, "state": "pending"}))
                  for key, (_, default) in _CHECKS.items()}
        checked_at = _checked_at
    try:
        liveness = get_probes()
    except Exception as exc:
        liveness = [{"probe": "_store", "ok": 0,
                     "detail": f"探針資料讀取失敗：{exc}", "checked_at": None}]
    return {**values, "liveness": liveness, "checked_at": checked_at}
