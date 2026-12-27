"""Unit tests for the console crash report reader."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

_PLATFORM_DIR = str(Path(__file__).resolve().parents[1])
if _PLATFORM_DIR not in sys.path:
    sys.path.insert(0, _PLATFORM_DIR)

from console import crashes as crashes_mod  # noqa: E402
from console.crashes import PANIC_HEAD_BYTES, read_crashes, sanitize_process_name  # noqa: E402

NOW = datetime(2026, 12, 27, 12, 0, 0, tzinfo=timezone.utc).timestamp()


def write_jetsam(
    folder: Path,
    stamp: datetime,
    processes: list[dict],
    *,
    largest_process: str | None = None,
    filename: str | None = None,
    mtime: float | None = None,
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    report_path = folder / (filename or f"JetsamEvent-{stamp:%Y-%m-%d-%H%M%S}.ips")
    date_str = stamp.strftime("%Y-%m-%d %H:%M:%S.00 %z")
    header = {"bug_type": "298", "timestamp": date_str}
    body: dict = {"date": date_str, "memoryStatus": {"pageSize": 16384}, "processes": processes}
    if largest_process is not None:
        body["largestProcess"] = largest_process
    report_path.write_text(json.dumps(header) + "\n" + json.dumps(body), encoding="utf-8")
    target_mtime = stamp.timestamp() if mtime is None else mtime
    os.utime(report_path, (target_mtime, target_mtime))
    return report_path


class ConsoleCrashesTest(unittest.TestCase):
    def setUp(self) -> None:
        crashes_mod._JETSAM_CACHE.clear()

    def test_sanitize_process_name_paths_usernames_and_plain_names(self) -> None:
        users = ("alice",)
        self.assertEqual(sanitize_process_name("/Users/alice/Code/AcmeClient/bin/my-worker", usernames=users), "my-worker")
        self.assertEqual(sanitize_process_name(r"C:\Users\alice\worker.exe", usernames=users), "worker.exe")
        self.assertEqual(sanitize_process_name("/Users/alice/alice", usernames=users), "其他程式")
        self.assertEqual(sanitize_process_name("alice-daemon", usernames=users), "其他程式")
        self.assertEqual(sanitize_process_name("MY_ALICE_PROC", usernames=users), "其他程式")
        self.assertEqual(sanitize_process_name("Google Chrome Helper (Renderer)", usernames=users), "Google Chrome Helper (Renderer)")
        self.assertEqual(sanitize_process_name("python3.11", usernames=users), "python3.11")
        self.assertEqual(sanitize_process_name("com.apple.Virtualization.VirtualMachine", usernames=users), "虛擬機（Docker）")
        self.assertEqual(sanitize_process_name("/System/Library/com.apple.Virtualization.Virtua", usernames=users), "虛擬機（Docker）")
        self.assertEqual(sanitize_process_name("Acme:secret=1", usernames=users), "其他程式")
        self.assertEqual(sanitize_process_name("客戶專案程式", usernames=users), "其他程式")
        self.assertEqual(sanitize_process_name("a" * 61, usernames=users), "其他程式")
        self.assertEqual(sanitize_process_name("...", usernames=users), "其他程式")
        self.assertEqual(sanitize_process_name("   ", usernames=users), "")
        self.assertEqual(sanitize_process_name(None, usernames=users), "")

    def test_jetsam_report_never_leaks_home_path_username_or_project(self) -> None:
        now_dt = datetime.fromtimestamp(NOW, tz=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_jetsam(
                root,
                now_dt - timedelta(hours=1),
                [{"name": "/Users/alice/Code/AcmeSecret/bin/alice-runner", "reason": "jettisoned"}],
                largest_process="/Users/alice/Code/AcmeSecret/bin/alice-runner",
            )
            entries, source = read_crashes((root,), NOW, usernames=("alice",))
        self.assertTrue(source["ok"])
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][1]["name"], "當時最佔記憶體的是 其他程式")
        dumped = json.dumps(entries, ensure_ascii=False)
        for private in ("/Users/alice", "alice", "AcmeSecret"):
            self.assertNotIn(private, dumped)

    def test_future_timestamps_beyond_five_minutes_counted_as_unreadable(self) -> None:
        now_dt = datetime.fromtimestamp(NOW, tz=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_jetsam(root, now_dt + timedelta(minutes=4), [{"name": "node", "reason": "jettisoned"}], largest_process="node")
            write_jetsam(root, now_dt + timedelta(minutes=6), [{"name": "node", "reason": "jettisoned"}], largest_process="node")
            near_panic = root / "panic-full-2026-12-27-120400.ips"
            near_panic.write_text("panic data", encoding="utf-8")
            os.utime(near_panic, (NOW + 240, NOW + 240))
            far_panic = root / "panic-full-2026-12-27-120600.ips"
            far_panic.write_text("future panic data", encoding="utf-8")
            os.utime(far_panic, (NOW + 360, NOW + 360))

            entries, source = read_crashes((root,), NOW)

        self.assertEqual(len(entries), 2)
        self.assertFalse(source["ok"])
        self.assertEqual(source["reason"], "2 份當機報告讀不到")

    def test_panic_files_empty_unopenable_kernel_header_and_4kb_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            valid_kernel = root / "Kernel-2026-12-27-100000.ips"
            valid_kernel.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 10:00:00.00 +0000"}) + "\nSECRET_PANIC_BODY\n" + ("X" * 8192),
                encoding="utf-8",
            )
            os.utime(valid_kernel, (NOW - 3600, NOW - 3600))

            non_panic_kernel = root / "Kernel-2026-12-27-101000.ips"
            non_panic_kernel.write_text(
                json.dumps({"bug_type": "288", "timestamp": "2026-12-27 10:10:00.00 +0000"}) + "\nstackshot",
                encoding="utf-8",
            )
            os.utime(non_panic_kernel, (NOW - 3000, NOW - 3000))

            broken_kernel = root / "Kernel-2026-12-27-102000.ips"
            broken_kernel.write_text("not json header", encoding="utf-8")
            os.utime(broken_kernel, (NOW - 2400, NOW - 2400))

            empty_panic = root / "empty.panic"
            empty_panic.write_text("", encoding="utf-8")
            os.utime(empty_panic, (NOW - 1800, NOW - 1800))

            unopenable = root / "locked.panic"
            unopenable.write_text("locked content", encoding="utf-8")
            os.utime(unopenable, (NOW - 1200, NOW - 1200))

            read_sizes: list[int] = []
            real_open = Path.open

            def spy_open(path_self: Path, *args, **kwargs):
                if path_self == unopenable:
                    raise PermissionError("denied")
                handle = real_open(path_self, *args, **kwargs)
                if path_self == valid_kernel:
                    real_read = handle.read

                    def limited_read(size: int = -1):
                        read_sizes.append(size)
                        return real_read(size)

                    handle.read = limited_read  # type: ignore[method-assign]
                return handle

            with patch.object(Path, "open", autospec=True, side_effect=spy_open):
                entries, source = read_crashes((root,), NOW)

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][1]["reason"], "電腦當機重開")
        self.assertEqual(entries[0][1]["name"], "")
        self.assertNotIn("SECRET_PANIC_BODY", json.dumps(entries, ensure_ascii=False))
        self.assertEqual(read_sizes, [PANIC_HEAD_BYTES])
        self.assertFalse(source["ok"])
        self.assertEqual(source["reason"], "3 份當機報告讀不到")

    def test_kernel_ips_other_type_only_is_skipped_and_stays_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            other_kernel = root / "Kernel-2026-12-27-101000.ips"
            other_kernel.write_text(
                json.dumps({"bug_type": "288", "timestamp": "2026-12-27 10:10:00.00 +0000"}) + "\nstackshot",
                encoding="utf-8",
            )
            os.utime(other_kernel, (NOW - 3000, NOW - 3000))
            entries, source = read_crashes((root,), NOW)
        self.assertEqual(entries, [])
        self.assertTrue(source["ok"])

    def test_cache_retries_failed_read_and_evicts_unused_when_full(self) -> None:
        now_dt = datetime.fromtimestamp(NOW, tz=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flaky = write_jetsam(root, now_dt - timedelta(hours=1), [{"name": "node", "reason": "jettisoned"}], largest_process="node")
            attempts = 0
            real_load = crashes_mod.jetsam.load_reports

            def flaky_load(paths: list[Path]) -> list[dict]:
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    return []
                return real_load(paths)

            with patch.object(crashes_mod.jetsam, "load_reports", side_effect=flaky_load):
                first_entries, first_src = read_crashes((root,), NOW)
                second_entries, second_src = read_crashes((root,), NOW)
                third_entries, third_src = read_crashes((root,), NOW)

        self.assertEqual(first_entries, [])
        self.assertFalse(first_src["ok"])
        self.assertEqual(len(second_entries), 1)
        self.assertTrue(second_src["ok"])
        self.assertEqual(len(third_entries), 1)
        self.assertTrue(third_src["ok"])
        self.assertEqual(attempts, 2)
        self.assertIn(str(flaky), {key[0] for key in crashes_mod._JETSAM_CACHE})

    def test_cache_eviction_keeps_used_entries_and_handles_more_than_limit(self) -> None:
        now_dt = datetime.fromtimestamp(NOW, tz=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_dir = root / "old"
            active_dir = root / "active"
            old_report = write_jetsam(old_dir, now_dt - timedelta(hours=5), [{"name": "node"}], largest_process="node")
            kept_a = write_jetsam(active_dir, now_dt - timedelta(hours=3), [{"name": "node"}], largest_process="node")
            kept_b = write_jetsam(active_dir, now_dt - timedelta(hours=2), [{"name": "python"}], largest_process="python")

            with patch.object(crashes_mod, "_JETSAM_CACHE_LIMIT", 2):
                read_crashes((old_dir,), NOW)
                self.assertEqual(len(crashes_mod._JETSAM_CACHE), 1)

                loaded_batches: list[list[Path]] = []
                real_load = crashes_mod.jetsam.load_reports

                def spy_load(paths: list[Path]) -> list[dict]:
                    loaded_batches.append(list(paths))
                    return real_load(paths)

                with patch.object(crashes_mod.jetsam, "load_reports", side_effect=spy_load):
                    entries_first, src_first = read_crashes((active_dir,), NOW)
                    entries_second, src_second = read_crashes((active_dir,), NOW)

                self.assertEqual(len(entries_first), 2)
                self.assertTrue(src_first["ok"])
                self.assertEqual(len(entries_second), 2)
                self.assertTrue(src_second["ok"])
                self.assertEqual(len(loaded_batches), 1)
                cached_paths = {key[0] for key in crashes_mod._JETSAM_CACHE}
                self.assertNotIn(str(old_report), cached_paths)
                self.assertEqual(cached_paths, {str(kept_a), str(kept_b)})

                write_jetsam(active_dir, now_dt - timedelta(hours=1), [{"name": "zsh"}], largest_process="zsh")
                write_jetsam(active_dir, now_dt - timedelta(minutes=30), [{"name": "curl"}], largest_process="curl")
                entries_many, src_many = read_crashes((active_dir,), NOW)

        self.assertEqual(len(entries_many), 4)
        self.assertTrue(src_many["ok"])
        self.assertLessEqual(len(crashes_mod._JETSAM_CACHE), 2)


if __name__ == "__main__":
    unittest.main()
