"""Capacity of the volume backing the home directory."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

_CACHE_SEC = 5
_cache_lock = threading.Lock()
_cache_until = 0.0
_cache: dict[str, Any] | None = None


def _read_snapshot() -> dict[str, Any]:
    home = Path.home()
    stats = os.statvfs(home)
    block = stats.f_frsize or stats.f_bsize
    available = stats.f_bavail * block

    # APFS shares container space. Subtracting free blocks from total would
    # count sibling volumes too. POSIX output keeps the mount in field six.
    output = subprocess.check_output(
        ["df", "-kP", str(home)], text=True, stderr=subprocess.DEVNULL, timeout=2,
    )
    _, _, used_kib, _, _, mount = output.splitlines()[-1].split(maxsplit=5)
    used = int(used_kib) * 1024
    capacity = used + available
    if capacity <= 0:
        raise ValueError("Invalid disk capacity")
    percent = (100 * used + capacity - 1) // capacity
    warn = int(os.getenv("SK_DISK_WARN_PCT") or 90)
    critical = int(os.getenv("SK_DISK_CRIT_PCT") or 95)
    return {
        "status": "ok",
        "total_bytes": stats.f_blocks * block,
        "used_bytes": used,
        "available_bytes": available,
        "used_percent": percent,
        "level": "critical" if percent >= critical else "warn" if percent >= warn else "normal",
        "warn_percent": warn,
        "critical_percent": critical,
        "mount": mount,
    }


def snapshot() -> dict[str, Any]:
    """Cache both successful and unavailable readings for five seconds."""
    global _cache, _cache_until
    with _cache_lock:
        now = time.monotonic()
        if _cache is None or now >= _cache_until:
            try:
                _cache = _read_snapshot()
            except (OSError, RuntimeError, ValueError, IndexError, subprocess.SubprocessError):
                _cache = {"status": "unavailable", "error": "無法讀取家目錄所在磁碟的容量"}
            _cache_until = now + _CACHE_SEC
        return dict(_cache)
