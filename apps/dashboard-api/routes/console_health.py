"""Owner-only health summary API for the development console."""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from auth import FORBIDDEN, get_current_user
from lib import system_history, system_sensors
from routes.monitoring.errors import api_recent_errors

_PLATFORM_DIR = str(Path(__file__).resolve().parents[3] / "platform")
if _PLATFORM_DIR not in sys.path:
    sys.path.insert(0, _PLATFORM_DIR)
from console.health import read_health  # noqa: E402
from monitoring.system import jetsam  # noqa: E402

CRASH_DIRS = (jetsam.REPORT_DIR, jetsam.REPORT_DIR / "Retired")


def _require_owner(request: Request) -> dict[str, Any]:
    user = get_current_user(request)
    if user.get("role") != "owner":
        raise HTTPException(status_code=403, detail=FORBIDDEN)
    return user


router = APIRouter(dependencies=[Depends(_require_owner)])


@router.get("/api/console/health", tags=["Console"])
def api_console_health() -> dict[str, Any]:
    """Return owner-only Mac health summary for /dev/health."""
    return read_health(
        read_sensors=system_sensors.snapshot,
        read_history=system_history.query,
        read_errors=api_recent_errors,
        crash_dirs=CRASH_DIRS,
    )
