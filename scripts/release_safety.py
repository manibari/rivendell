"""Require a complete dashboard safety run before a release."""

import os
from pathlib import Path
import subprocess


RUN = """
import unittest
suite = unittest.defaultTestLoader.discover("tests/safety", pattern="test_*.py")
result = unittest.TextTestRunner().run(suite)
if not result.wasSuccessful() or result.expectedFailures:
    raise SystemExit(1)
if result.skipped:
    raise SystemExit(2)
if not result.testsRun:
    raise SystemExit(3)
print("safety passed")
"""


def require_pass(root, git):
    api = root / "apps/dashboard-api"
    if not (api / "tests/safety").is_dir():
        raise ValueError("找不到登入安全測試目錄")
    relative = Path("apps/dashboard-api/.venv/bin/python")
    python = root / relative
    if not python.is_file() or not os.access(python, os.X_OK):
        common = git("rev-parse", "--git-common-dir")
        python = (root / common).resolve().parent / relative
        if not python.is_file() or not os.access(python, os.X_OK):
            raise ValueError("找不到可執行登入安全測試的 Python")
    try:
        result = subprocess.run([str(python), "-E", "-B", "-c", RUN], cwd=api,
                                capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise ValueError("登入安全測試超過 120 秒") from None
    except OSError:
        raise ValueError("無法啟動登入安全測試") from None
    if result.returncode == 2:
        raise ValueError("有登入安全測試被略過")
    if result.returncode == 3:
        raise ValueError("沒有執行任何登入安全測試")
    if result.returncode or not result.stdout.rstrip().endswith(b"safety passed"):
        raise ValueError("登入安全測試失敗")
