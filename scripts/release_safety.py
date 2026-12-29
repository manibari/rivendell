"""Require a complete safety run before a release."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess


# drafter_live_test.py needs a real tmux server and a private socket directory.
REQUIRED = (
    "apps/dashboard-api/tests/safety/test_logins.py",
    "apps/dashboard-api/tests/safety/test_terminal.py",
    "apps/dashboard-api/tests/safety/test_terminal_access.py",
    "apps/dashboard-api/tests/safety/test_terminal_frames.py",
    "apps/dashboard-api/tests/safety/test_terminal_guards.py",
    "apps/dashboard-api/tests/safety/test_terminal_needs.py",
    "platform/console/drafter_guard_test.py",
    "platform/console/trust_test.py",
    "platform/console/drafter_test.py",
    "platform/console/talks_test.py",
)

RUN = """
import sys
import unittest

loader = unittest.defaultTestLoader
if sys.argv[1:]:
    sys.path.insert(0, "platform/console")
    suite = loader.loadTestsFromNames(sys.argv[1:])
else:
    suite = loader.discover("tests/safety", pattern="test_*.py")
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
    modules = []
    for name in REQUIRED:
        console = name.startswith("platform/console/")
        if not (root / name).is_file():
            group = "需求助理" if console else "登入"
            raise ValueError(f"找不到{group}安全測試檔案 {name}")
        if console:
            modules.append(Path(name).stem)
    relative = Path("apps/dashboard-api/.venv/bin/python")
    python = root / relative
    if not python.is_file() or not os.access(python, os.X_OK):
        common = git("rev-parse", "--git-common-dir")
        python = (root / common).resolve().parent / relative
        if not python.is_file() or not os.access(python, os.X_OK):
            raise ValueError("找不到可執行登入安全測試的 Python")
    with ThreadPoolExecutor(max_workers=2) as pool:
        dashboard = pool.submit(run_group, python, api, "登入安全測試", [])
        console = pool.submit(run_group, python, root, "需求助理安全測試", modules)
        dashboard.result()
        console.result()


def run_group(python, cwd, group, modules):
    try:
        result = subprocess.run([str(python), "-E", "-B", "-c", RUN, *modules], cwd=cwd,
                                capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise ValueError(f"{group}超過 120 秒") from None
    except OSError:
        raise ValueError(f"無法啟動{group}") from None
    if result.returncode == 2:
        raise ValueError(f"有{group}被略過")
    if result.returncode == 3:
        raise ValueError(f"沒有執行任何{group}")
    if result.returncode or not result.stdout.rstrip().endswith(b"safety passed"):
        raise ValueError(f"{group}失敗")
