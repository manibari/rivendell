"""Tests for the machine-wide suite lock."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).with_name("suite_lock.py")
SK_BIN = REPO_ROOT / "bin" / "sk"
HOLDER_LIFETIME_SECONDS = 60


def wait_for_file(path: Path, timeout: float = 15.0) -> None:
    """Wait until path exists or fail after timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    raise TimeoutError(f"Timed out waiting for {path}")


def wait_for_pid_exit(pid: int, timeout: float = 15.0) -> bool:
    """Return True once pid is no longer alive, or False on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(0.02)
    return False


class SuiteLockTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock_path = self.root / "state" / "suite.lock"
        self.holder_path = self.lock_path.parent / "suite.holder.json"

    def make_env(self, extra_env: dict[str, str] | None = None) -> dict[str, str]:
        env = os.environ.copy()
        env.pop("SK_SUITE_HELD", None)
        env["SK_SUITE_LOCK"] = str(self.lock_path)
        if extra_env:
            env.update(extra_env)
        return env

    def run_cli(
        self,
        *args: str,
        stdin_text: str | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            env=self.make_env(extra_env),
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def spawn_cli(
        self,
        *args: str,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.Popen[str]:
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), *args],
            env=self.make_env(extra_env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(self._cleanup_proc, proc)
        return proc

    @staticmethod
    def _cleanup_pid(pid: int) -> None:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        except PermissionError:
            return
        if not wait_for_pid_exit(pid, timeout=2.0):
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                return
            wait_for_pid_exit(pid, timeout=2.0)

    @staticmethod
    def _cleanup_proc(proc: subprocess.Popen[str]) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()

    def test_two_runs_queue_in_order(self) -> None:
        marker = self.root / "order.log"
        first_started = self.root / "first.started"
        release_first = self.root / "first.release"

        first_script = "\n".join(
            [
                "from pathlib import Path",
                "import time",
                f"marker = Path({str(marker)!r})",
                f"Path({str(first_started)!r}).write_text('1')",
                "with marker.open('a') as handle: handle.write('first-start\\n')",
                f"deadline = time.monotonic() + {HOLDER_LIFETIME_SECONDS}",
                f"while not Path({str(release_first)!r}).exists() and time.monotonic() < deadline:",
                "    time.sleep(0.02)",
                "with marker.open('a') as handle: handle.write('first-end\\n')",
            ]
        )
        second_script = (
            "from pathlib import Path; "
            f"marker = Path({str(marker)!r}); "
            "marker.open('a').write('second-start\\n'); "
            "marker.open('a').write('second-end\\n')"
        )

        first_proc = self.spawn_cli("run", "--name", "first-suite", "--", sys.executable, "-c", first_script)
        wait_for_file(first_started)

        try:
            second_proc = self.spawn_cli("run", "--name", "second-suite", "--", sys.executable, "-c", second_script)
            time.sleep(0.15)
            self.assertIsNone(second_proc.poll(), "Second process should wait while first holds the lock")
        finally:
            release_first.write_text("go", encoding="utf-8")
        first_out, first_err = first_proc.communicate(timeout=10)
        second_out, second_err = second_proc.communicate(timeout=10)

        self.assertEqual(first_proc.returncode, 0, first_err)
        self.assertEqual(second_proc.returncode, 0, second_err)
        self.assertEqual(first_out, "")
        self.assertEqual(second_out, "")
        self.assertIn("first-suite", second_err)
        self.assertIn(" / ", second_err)

        lines = marker.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines, ["first-start", "first-end", "second-start", "second-end"])
        self.assertFalse(self.holder_path.exists())

    def test_exit_code_and_stdio_passthrough(self) -> None:
        ok_result = self.run_cli(
            "run",
            "--",
            sys.executable,
            "-c",
            "import sys; data = sys.stdin.read(); sys.stdout.write(data.upper()); sys.stderr.write('err-line\\n')",
            stdin_text="hello suite\n",
        )
        self.assertEqual(ok_result.returncode, 0)
        self.assertEqual(ok_result.stdout, "HELLO SUITE\n")
        self.assertEqual(ok_result.stderr, "err-line\n")

        fail_result = self.run_cli("run", "--", sys.executable, "-c", "import sys; sys.exit(42)")
        self.assertEqual(fail_result.returncode, 42)

    def test_wait_min_zero_exits_75_with_holder_name(self) -> None:
        started = self.root / "hold.started"
        release = self.root / "hold.release"
        hold_script = "\n".join(
            [
                "from pathlib import Path",
                "import time",
                f"Path({str(started)!r}).write_text('1')",
                f"deadline = time.monotonic() + {HOLDER_LIFETIME_SECONDS}",
                f"while not Path({str(release)!r}).exists() and time.monotonic() < deadline:",
                "    time.sleep(0.02)",
            ]
        )
        holder_proc = self.spawn_cli("run", "--name", "alpha-build", "--", sys.executable, "-c", hold_script)
        wait_for_file(started)

        try:
            blocked = self.run_cli("run", "--wait-min", "0", "--", sys.executable, "-c", "print('should-not-run')")
            self.assertEqual(blocked.returncode, 75)
            self.assertEqual(blocked.stdout, "")
            self.assertIn("alpha-build", blocked.stderr)
            self.assertIn(" / ", blocked.stderr)
        finally:
            release.write_text("go", encoding="utf-8")
            holder_proc.communicate(timeout=10)

    def test_stale_holder_file_reports_stale_and_does_not_block(self) -> None:
        short_proc = subprocess.Popen([sys.executable, "-c", "pass"])
        dead_pid = short_proc.pid
        short_proc.wait(timeout=15)

        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.holder_path.write_text(
            json.dumps(
                {
                    "pid": dead_pid,
                    "name": "crashed-suite",
                    "cwd": str(self.root),
                    "command": "pytest",
                    "started_at": "2026-12-23T04:33:00+08:00",
                }
            ),
            encoding="utf-8",
        )

        status = self.run_cli("status")
        self.assertEqual(status.returncode, 0)
        self.assertIn("free", status.stdout)
        self.assertIn("stale", status.stdout)
        self.assertIn(" / ", status.stdout)

        run_result = self.run_cli("run", "--wait-min", "0", "--", sys.executable, "-c", "print('ran-ok')")
        self.assertEqual(run_result.returncode, 0, run_result.stderr)
        self.assertEqual(run_result.stdout.strip(), "ran-ok")
        self.assertFalse(self.holder_path.exists())

    def test_live_status_and_holder_metadata_truncates_command(self) -> None:
        started = self.root / "meta.started"
        release = self.root / "meta.release"
        long_arg = "x" * 240
        hold_script = "\n".join(
            [
                "from pathlib import Path",
                "import time",
                f"Path({str(started)!r}).write_text('1')",
                f"deadline = time.monotonic() + {HOLDER_LIFETIME_SECONDS}",
                f"while not Path({str(release)!r}).exists() and time.monotonic() < deadline:",
                "    time.sleep(0.02)",
            ]
        )

        holder_proc = self.spawn_cli(
            "run",
            "--name",
            "long-suite",
            "--",
            sys.executable,
            "-c",
            hold_script,
            long_arg,
        )
        wait_for_file(started)

        try:
            holder_data = json.loads(self.holder_path.read_text(encoding="utf-8"))
            self.assertEqual(holder_data["pid"], holder_proc.pid)
            self.assertEqual(holder_data["name"], "long-suite")
            self.assertEqual(holder_data["cwd"], os.getcwd())
            self.assertEqual(len(holder_data["command"]), 200)
            self.assertTrue(holder_data["started_at"])

            status = self.run_cli("status")
            self.assertEqual(status.returncode, 0)
            self.assertIn("long-suite", status.stdout)
            self.assertIn(str(holder_proc.pid), status.stdout)
            self.assertIn(" / ", status.stdout)
        finally:
            release.write_text("go", encoding="utf-8")
            holder_proc.communicate(timeout=10)

        after = self.run_cli("status")
        self.assertEqual(after.returncode, 0)
        self.assertIn("free", after.stdout)

    def test_sigterm_stops_process_group_and_releases_lock(self) -> None:
        grandchild_pid_file = self.root / "grandchild.pid"
        parent_script = (
            "import subprocess, sys, time; from pathlib import Path; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
            f"Path({str(grandchild_pid_file)!r}).write_text(str(child.pid)); "
            "time.sleep(30)"
        )

        holder_proc = self.spawn_cli("run", "--name", "term-suite", "--", sys.executable, "-c", parent_script)
        wait_for_file(grandchild_pid_file)
        grandchild_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())
        self.addCleanup(self._cleanup_pid, grandchild_pid)

        holder_proc.send_signal(signal.SIGTERM)
        holder_proc.communicate(timeout=10)

        self.assertEqual(holder_proc.returncode, 128 + signal.SIGTERM)
        self.assertTrue(wait_for_pid_exit(grandchild_pid, timeout=15.0), "Grandchild process should be stopped")
        self.assertFalse(self.holder_path.exists())

        follow_up = self.run_cli("run", "--wait-min", "0", "--", sys.executable, "-c", "print('unlocked')")
        self.assertEqual(follow_up.returncode, 0, follow_up.stderr)
        self.assertEqual(follow_up.stdout.strip(), "unlocked")

    def test_sigint_stops_child_and_releases_lock(self) -> None:
        started = self.root / "int.started"
        child_script = (
            "from pathlib import Path; import time; "
            f"Path({str(started)!r}).write_text('1'); "
            "time.sleep(30)"
        )

        holder_proc = self.spawn_cli("run", "--name", "int-suite", "--", sys.executable, "-c", child_script)
        wait_for_file(started)

        holder_proc.send_signal(signal.SIGINT)
        holder_proc.communicate(timeout=10)

        self.assertEqual(holder_proc.returncode, 128 + signal.SIGINT)
        self.assertFalse(self.holder_path.exists())

        status = self.run_cli("status")
        self.assertEqual(status.returncode, 0)
        self.assertIn("free", status.stdout)

    def test_help_explains_scope(self) -> None:
        help_result = self.run_cli("--help")
        self.assertEqual(help_result.returncode, 0)
        self.assertIn("docker build", help_result.stdout)
        self.assertIn("cargo build", help_result.stdout)
        self.assertIn("one file", help_result.stdout)
        self.assertIn(" / ", help_result.stdout)

    def test_sk_dispatch_status(self) -> None:
        result = subprocess.run(
            [str(SK_BIN), "suite", "status"],
            env=self.make_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("free", result.stdout)

    def test_nested_run_executes_immediately_and_preserves_holder(self) -> None:
        holder_snapshot = self.root / "holder.snapshot.json"
        outer_script = "\n".join(
            [
                "import json, os, subprocess, sys",
                "from pathlib import Path",
                f"script = {str(SCRIPT)!r}",
                f"holder_path = Path({str(self.holder_path)!r})",
                f"snapshot_path = Path({str(holder_snapshot)!r})",
                "before = json.loads(holder_path.read_text(encoding='utf-8'))",
                "held_env = os.environ.get('SK_SUITE_HELD', '')",
                "assert os.path.isabs(held_env), f'expected absolute SK_SUITE_HELD, got {held_env!r}'",
                "ok_inner = subprocess.run(",
                '    [sys.executable, script, "run", "--name", "inner-ok", "--wait-min", "0", "--", sys.executable, "-c", "print(\'inner-ran\')"],',
                "    capture_output=True,",
                "    text=True,",
                "    timeout=10,",
                ")",
                "assert ok_inner.returncode == 0, ok_inner.stderr",
                "assert ok_inner.stdout.strip() == 'inner-ran', ok_inner.stdout",
                "after_ok = json.loads(holder_path.read_text(encoding='utf-8'))",
                "assert after_ok == before, (before, after_ok)",
                "fail_inner = subprocess.run(",
                "    [sys.executable, script, 'run', '--name', 'inner-fail', '--', sys.executable, '-c', 'import sys; sys.exit(23)'],",
                "    capture_output=True,",
                "    text=True,",
                "    timeout=10,",
                ")",
                "after_fail = json.loads(holder_path.read_text(encoding='utf-8'))",
                "snapshot_path.write_text(json.dumps({'before': before, 'after_fail': after_fail, 'held_env': held_env}), encoding='utf-8')",
                "sys.exit(fail_inner.returncode)",
            ]
        )

        result = self.run_cli("run", "--name", "outer-suite", "--", sys.executable, "-c", outer_script)
        self.assertEqual(result.returncode, 23, result.stderr)
        data = json.loads(holder_snapshot.read_text(encoding="utf-8"))
        self.assertEqual(data["before"]["name"], "outer-suite")
        self.assertEqual(data["after_fail"], data["before"])
        self.assertEqual(data["held_env"], os.path.realpath(os.path.abspath(str(self.lock_path))))
        self.assertFalse(self.holder_path.exists())

    def test_stale_held_env_takes_lock_normally(self) -> None:
        started = self.root / "stale-env.started"
        release = self.root / "stale-env.release"
        hold_script = "\n".join(
            [
                "from pathlib import Path",
                "import time",
                f"Path({str(started)!r}).write_text('1')",
                f"deadline = time.monotonic() + {HOLDER_LIFETIME_SECONDS}",
                f"while not Path({str(release)!r}).exists() and time.monotonic() < deadline:",
                "    time.sleep(0.02)",
            ]
        )

        stale_env = {"SK_SUITE_HELD": os.path.realpath(os.path.abspath(str(self.lock_path)))}
        holder_proc = self.spawn_cli(
            "run",
            "--name",
            "stale-env-suite",
            "--",
            sys.executable,
            "-c",
            hold_script,
            extra_env=stale_env,
        )
        wait_for_file(started)

        try:
            self.assertTrue(self.holder_path.exists())
            holder_data = json.loads(self.holder_path.read_text(encoding="utf-8"))
            self.assertEqual(holder_data["name"], "stale-env-suite")

            blocked = self.run_cli("run", "--wait-min", "0", "--", sys.executable, "-c", "print('blocked')")
            self.assertEqual(blocked.returncode, 75)
            self.assertIn("stale-env-suite", blocked.stderr)

            other_lock = self.root / "other" / "suite.lock"
            blocked_other = self.run_cli(
                "run",
                "--wait-min",
                "0",
                "--",
                sys.executable,
                "-c",
                "print('blocked-other')",
                extra_env={"SK_SUITE_HELD": str(other_lock)},
            )
            self.assertEqual(blocked_other.returncode, 75)
        finally:
            release.write_text("go", encoding="utf-8")
            holder_proc.communicate(timeout=10)

        self.assertEqual(holder_proc.returncode, 0)
        self.assertFalse(self.holder_path.exists())

    def test_sigkill_holder_keeps_lock_until_command_exits_and_status_reports_held(self) -> None:
        child_pid_file = self.root / "sigkill-child.pid"
        release_file = self.root / "sigkill-child.release"
        child_script = "\n".join(
            [
                "marker_arg = 'marker-arg'",
                "import os, sys, time",
                "from pathlib import Path",
                "Path(sys.argv[1]).write_text(str(os.getpid()), encoding='utf-8')",
                f"deadline = time.monotonic() + {HOLDER_LIFETIME_SECONDS}",
                "while not Path(sys.argv[2]).exists() and time.monotonic() < deadline:",
                "    time.sleep(0.02)",
            ]
        )

        holder_proc = self.spawn_cli(
            "run",
            "--name",
            "killed-holder-suite",
            "--",
            sys.executable,
            "-c",
            child_script,
            str(child_pid_file),
            str(release_file),
        )
        wait_for_file(child_pid_file)
        child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        self.addCleanup(self._cleanup_pid, child_pid)

        holder_proc.kill()
        holder_proc.wait(timeout=5)
        self.assertTrue(wait_for_pid_exit(holder_proc.pid, timeout=15.0))

        try:
            blocked = self.run_cli("run", "--wait-min", "0", "--", sys.executable, "-c", "print('nope')")
            self.assertEqual(blocked.returncode, 75)
            self.assertIn("killed-holder-suite", blocked.stderr)

            status_while_running = self.run_cli("status")
            self.assertEqual(status_while_running.returncode, 0)
            self.assertIn("held", status_while_running.stdout)
            self.assertNotIn("Lock status: free", status_while_running.stdout)
            self.assertIn("still runs", status_while_running.stdout)
            self.assertIn("killed-holder-suite", status_while_running.stdout)
            self.assertIn("marker-arg", status_while_running.stdout)
            self.assertIn(" / ", status_while_running.stdout)
        finally:
            release_file.write_text("go", encoding="utf-8")

        self.assertTrue(wait_for_pid_exit(child_pid, timeout=15.0), "Orphaned command should exit after release")

        status_after_exit = self.run_cli("status")
        self.assertEqual(status_after_exit.returncode, 0)
        self.assertIn("free", status_after_exit.stdout)
        self.assertIn("stale", status_after_exit.stdout)

        follow_up = self.run_cli("run", "--wait-min", "0", "--", sys.executable, "-c", "print('after-orphan')")
        self.assertEqual(follow_up.returncode, 0, follow_up.stderr)
        self.assertEqual(follow_up.stdout.strip(), "after-orphan")
        self.assertFalse(self.holder_path.exists())

    def test_sighup_stops_process_group_and_releases_lock(self) -> None:
        grandchild_pid_file = self.root / "hup-grandchild.pid"
        parent_script = (
            "import subprocess, sys, time; from pathlib import Path; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
            f"Path({str(grandchild_pid_file)!r}).write_text(str(child.pid)); "
            "time.sleep(30)"
        )

        holder_proc = self.spawn_cli("run", "--name", "hup-suite", "--", sys.executable, "-c", parent_script)
        wait_for_file(grandchild_pid_file)
        grandchild_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())
        self.addCleanup(self._cleanup_pid, grandchild_pid)

        holder_proc.send_signal(signal.SIGHUP)
        holder_proc.communicate(timeout=10)

        self.assertEqual(holder_proc.returncode, 128 + signal.SIGHUP)
        self.assertTrue(wait_for_pid_exit(grandchild_pid, timeout=15.0), "Grandchild process should be stopped on SIGHUP")
        self.assertFalse(self.holder_path.exists())

        follow_up = self.run_cli("run", "--wait-min", "0", "--", sys.executable, "-c", "print('hup-unlocked')")
        self.assertEqual(follow_up.returncode, 0, follow_up.stderr)
        self.assertEqual(follow_up.stdout.strip(), "hup-unlocked")

    def test_background_process_does_not_hold_lock_after_command_ends(self) -> None:
        bg_pid_file = self.root / "bg.pid"
        spawn_bg_script = "\n".join(
            [
                "import subprocess, sys",
                "from pathlib import Path",
                "bg = subprocess.Popen(",
                "    [sys.executable, '-c', 'import time; time.sleep(30)'],",
                "    stdin=subprocess.DEVNULL,",
                "    stdout=subprocess.DEVNULL,",
                "    stderr=subprocess.DEVNULL,",
                "    close_fds=False,",
                "    start_new_session=True,",
                ")",
                f"Path({str(bg_pid_file)!r}).write_text(str(bg.pid), encoding='utf-8')",
            ]
        )

        result = self.run_cli("run", "--name", "bg-suite", "--", sys.executable, "-c", spawn_bg_script)
        self.assertEqual(result.returncode, 0, result.stderr)
        wait_for_file(bg_pid_file)
        bg_pid = int(bg_pid_file.read_text(encoding="utf-8").strip())
        self.addCleanup(self._cleanup_pid, bg_pid)

        os.kill(bg_pid, 0)
        self.assertFalse(self.holder_path.exists())

        status = self.run_cli("status")
        self.assertEqual(status.returncode, 0)
        self.assertIn("free", status.stdout)

        follow_up = self.run_cli("run", "--wait-min", "0", "--", sys.executable, "-c", "print('bg-unlocked')")
        self.assertEqual(follow_up.returncode, 0, follow_up.stderr)
        self.assertEqual(follow_up.stdout.strip(), "bg-unlocked")


if __name__ == "__main__":
    unittest.main()
