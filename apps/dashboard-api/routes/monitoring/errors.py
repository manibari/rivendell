"""Recent agent error log read model."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter

router = APIRouter()


def _reports_dir(repo_dir: Path) -> Path:
    return Path(os.environ.get("REPORTS_DIR", str(repo_dir / "reports")))

@router.get("/api/health/errors", tags=["Health"])
def api_recent_errors() -> dict[str, Any]:
    """Recent non-empty agent error logs (reports/*-error.log).

    Complements /api/issues (which only shows exit codes) by surfacing the
    actual captured stderr text. "Noisy when broken, silent when fine" — an
    empty list means every recent agent run wrote nothing to stderr.
    """
    import time as _time

    repo_dir = Path(__file__).resolve().parent.parent.parent.parent.parent
    reports = _reports_dir(repo_dir)
    recent_days = 14
    cutoff = _time.time() - recent_days * 86400
    errors: list[dict[str, Any]] = []
    available = False
    unreadable = 0
    unreadable_mtimes: list[str] = []
    try:
        is_dir = reports.is_dir()
    except OSError:
        is_dir = False
    if is_dir:
        try:
            with os.scandir(reports) as scan:
                log_paths = [Path(entry.path) for entry in scan if entry.name.endswith("-error.log")]
            available = True
        except OSError:
            log_paths = []
        for f in log_paths:
            try:
                st = f.stat()
            except OSError:
                unreadable += 1
                continue
            if st.st_size == 0 or st.st_mtime < cutoff:
                continue
            mtime = datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()
            try:
                text = f.read_text(errors="replace")
            except OSError:
                unreadable += 1
                unreadable_mtimes.append(mtime)
                text = ""
            tail = "\n".join(text.splitlines()[-12:])
            errors.append({
                "name": f.name,
                "size": st.st_size,
                "mtime": mtime,
                "tail": tail[:2000],
            })
    errors.sort(key=lambda e: e["mtime"], reverse=True)
    return {
        "recent_days": recent_days,
        "total": len(errors),
        "errors": errors,
        "available": available,
        "unreadable": unreadable,
        "unreadable_mtimes": unreadable_mtimes,
    }
