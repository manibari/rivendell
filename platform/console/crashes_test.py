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

    def test_sanitize_process_name_known_list_paths_and_unknowns(self) -> None:
        cases = [
            ("node", "Node.js"),
            ("NODE", "Node.js"),
            ("python", "Python"),
            ("python3", "Python"),
            ("python3.11", "Python"),
            ("Python3.13", "Python"),
            ("com.apple.Virtualization.VirtualMachine", "虛擬機（Docker）"),
            ("/System/Library/com.apple.Virtualization.Virtua", "虛擬機（Docker）"),
            ("com.docker.backend", "Docker"),
            ("com.docker.virtualization", "Docker"),
            ("claude", "Claude Code"),
            ("codex", "Codex"),
            ("Google Chrome", "Google Chrome"),
            ("Google Chrome Helper", "Google Chrome"),
            ("Google Chrome Helper (Renderer)", "Google Chrome"),
            ("Google Chrome Helper (GPU)", "Google Chrome"),
            ("Safari", "Safari"),
            ("com.apple.WebKit.WebContent", "Safari"),
            ("com.apple.WebKit.GPU", "Safari"),
            ("Code Helper", "編輯器"),
            ("Code Helper (Renderer)", "編輯器"),
            ("Electron", "編輯器"),
            ("ffmpeg", "ffmpeg"),
            ("whisper-cli", "whisper-cli"),
            ("ollama", "ollama"),
            ("postgres", "postgres"),
            ("WindowServer", "WindowServer"),
            ("windowserver", "WindowServer"),
            ("kernel_task", "kernel_task"),
            ("mds_stores", "mds_stores"),
            ("Terminal", "Terminal"),
            ("iTerm2", "iTerm2"),
            ("iterm2", "iTerm2"),
            ("next-server", "Next.js"),
            ("next-server (v15.2.0)", "Next.js"),
            ("com.apple.Spotlight", "系統程式"),
            ("com.apple.mds", "系統程式"),
            ("/Users/alice/.nvm/versions/node/v22/bin/node", "Node.js"),
            ("/Users/alice/Code/AcmeClient/bin/AcmeClient-worker", "其他程式"),
            (r"C:\Users\alice\bin\python3.13", "Python"),
            ("AcmeClient-worker", "其他程式"),
            ("node-acme", "其他程式"),
            ("python-acme", "其他程式"),
            ("python3-acme", "其他程式"),
            ("claude-acme", "其他程式"),
            ("Google Chrome-acme", "其他程式"),
            ("Code Helper-acme", "其他程式"),
            ("Electron-acme", "其他程式"),
            ("next-server-acme", "其他程式"),
            ("com.docker-acme", "其他程式"),
            ("客戶專案程式", "其他程式"),
            ("...", "其他程式"),
            ("   ", ""),
            (None, ""),
        ]
        for raw_name, expected in cases:
            with self.subTest(raw_name=raw_name):
                self.assertEqual(sanitize_process_name(raw_name), expected)

    def test_jetsam_report_never_leaks_home_path_username_or_project(self) -> None:
        now_dt = datetime.fromtimestamp(NOW, tz=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_jetsam(
                root,
                now_dt - timedelta(hours=1),
                [{"name": "/Users/alice/Code/AcmeSecret/bin/AcmeClient-worker", "reason": "jettisoned"}],
                largest_process="/Users/alice/Code/AcmeSecret/bin/AcmeClient-worker",
            )
            entries, source = read_crashes((root,), NOW)
        self.assertTrue(source["ok"])
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][1]["name"], "當時最佔記憶體的是 其他程式")
        dumped = json.dumps(entries, ensure_ascii=False)
        for private in ("/Users/alice", "alice", "AcmeSecret", "AcmeClient-worker"):
            self.assertNotIn(private, dumped)

    def test_any_future_timestamp_counted_as_unreadable_and_now_is_allowed(self) -> None:
        self.assertFalse(hasattr(crashes_mod, "FUTURE_SKEW_SEC"))
        now_dt = datetime.fromtimestamp(NOW, tz=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_jetsam(root, now_dt, [{"name": "node", "reason": "jettisoned"}], largest_process="node")
            write_jetsam(root, now_dt + timedelta(seconds=1), [{"name": "node", "reason": "jettisoned"}], largest_process="node")
            now_panic = root / "panic-full-2026-12-27-120000.ips"
            now_panic.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 12:00:00.00 +0000"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(now_panic, (NOW, NOW))
            future_panic = root / "panic-full-2026-12-27-120001.ips"
            future_panic.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 12:00:01.00 +0000"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(future_panic, (NOW + 1, NOW + 1))

            entries, source = read_crashes((root,), NOW)

        self.assertEqual(len(entries), 2)
        self.assertFalse(source["ok"])
        self.assertEqual(source["reason"], "2 份當機報告讀不到")

    def test_read_crashes_without_now_accepts_file_written_during_call(self) -> None:
        clock = [NOW]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            written = root / "late.panic"
            written.write_text("panic(cpu 0 caller 0x1): watchdog timeout", encoding="utf-8")
            os.utime(written, (NOW + 2, NOW + 2))

            real_classify = crashes_mod._classify_panic_file

            def slow_classify(path: Path) -> tuple[str, float | None]:
                clock[0] = NOW + 3
                return real_classify(path)

            with (
                patch.object(crashes_mod.time, "time", side_effect=lambda: clock[0]),
                patch.object(crashes_mod, "_classify_panic_file", side_effect=slow_classify),
            ):
                entries, source = read_crashes((root,))

        self.assertTrue(source["ok"])
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][1]["kind"], "panic")

    def test_panic_file_content_checks_for_ips_and_panic_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good_full_210 = root / "panic-full-2026-12-27-100000.ips"
            good_full_210.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 10:00:00.00 +0000"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(good_full_210, (NOW - 3600, NOW - 3600))

            good_full_110 = root / "panic-full-2026-12-27-100500.ips"
            good_full_110.write_text(
                json.dumps({"bug_type": 110, "timestamp": "2026-12-27 10:05:00.00 +0000"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(good_full_110, (NOW - 3300, NOW - 3300))

            bad_full_text = root / "panic-full-2026-12-27-101000.ips"
            bad_full_text.write_text("panic text without json header", encoding="utf-8")
            os.utime(bad_full_text, (NOW - 3000, NOW - 3000))

            bad_full_type = root / "panic-full-2026-12-27-101500.ips"
            bad_full_type.write_text(
                json.dumps({"bug_type": "288", "timestamp": "2026-12-27 10:15:00.00 +0000"}) + "\nstackshot",
                encoding="utf-8",
            )
            os.utime(bad_full_type, (NOW - 2700, NOW - 2700))

            good_dot_panic = root / "2026-12-27-102000.panic"
            good_dot_panic.write_text("panic(cpu 0 caller 0x1): watchdog\nstack", encoding="utf-8")
            os.utime(good_dot_panic, (NOW - 2400, NOW - 2400))

            bad_dot_panic = root / "2026-12-27-102500.panic"
            bad_dot_panic.write_text("just normal text without the word", encoding="utf-8")
            os.utime(bad_dot_panic, (NOW - 2100, NOW - 2100))

            late_word_panic = root / "2026-12-27-103000.panic"
            late_word_panic.write_text(("X" * PANIC_HEAD_BYTES) + "panic(cpu 0)", encoding="utf-8")
            os.utime(late_word_panic, (NOW - 1800, NOW - 1800))

            entries, source = read_crashes((root,), NOW)

        self.assertEqual(len(entries), 3)
        self.assertFalse(source["ok"])
        self.assertEqual(source["reason"], "4 份當機報告讀不到")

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

    def test_panic_uses_report_timestamp_and_ignores_copied_old_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            recent_ips = root / "panic-full-recent.ips"
            recent_ips.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 19:00:00.00 +0800"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(recent_ips, (NOW - 60, NOW - 60))

            old_copied_ips = root / "panic-full-old-copy.ips"
            old_copied_ips.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-19 10:00:00.00 +0000"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(old_copied_ips, (NOW - 30, NOW - 30))

            old_copied_json_panic = root / "old-json-copy.panic"
            old_copied_json_panic.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-19 10:00:00.00 +0000"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(old_copied_json_panic, (NOW - 20, NOW - 20))

            old_copied_date_panic = root / "old-date-copy.panic"
            old_copied_date_panic.write_text(
                "Date/Time:       2026-12-19 10:00:00.000 +0000\npanic(cpu 0 caller 0x1): watchdog\n",
                encoding="utf-8",
            )
            os.utime(old_copied_date_panic, (NOW - 10, NOW - 10))

            recent_date_panic = root / "recent-date.panic"
            recent_date_panic.write_text(
                "Date/Time:       2026-12-27 18:30:00.000 +0800\npanic(cpu 0 caller 0x1): watchdog\n",
                encoding="utf-8",
            )
            os.utime(recent_date_panic, (NOW - 15, NOW - 15))

            entries, source = read_crashes((root,), NOW)

        self.assertTrue(source["ok"])
        self.assertEqual(
            sorted(row[1]["at"] for row in entries),
            ["2026-12-27T10:30:00+00:00", "2026-12-27T11:00:00+00:00"],
        )
        self.assertEqual(
            sorted(row[0] for row in entries),
            [NOW - 5400, NOW - 3600],
        )

    def test_panic_future_missing_and_broken_timestamps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            future_ips = root / "panic-full-future.ips"
            future_ips.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 20:00:01.00 +0800"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(future_ips, (NOW - 60, NOW - 60))

            future_panic_json = root / "future-json.panic"
            future_panic_json.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 12:05:00.00 +0000"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(future_panic_json, (NOW - 60, NOW - 60))

            future_panic_date = root / "future-date.panic"
            future_panic_date.write_text(
                "Date/Time: 2026-12-27 12:01:00.000 +0000\npanic(cpu 0 caller 0x1): watchdog\n",
                encoding="utf-8",
            )
            os.utime(future_panic_date, (NOW - 60, NOW - 60))

            no_ts_ips = root / "panic-full-no-ts.ips"
            no_ts_ips.write_text(json.dumps({"bug_type": "210"}) + "\nbody", encoding="utf-8")
            os.utime(no_ts_ips, (NOW - 60, NOW - 60))

            broken_ts_ips = root / "panic-full-bad-ts.ips"
            broken_ts_ips.write_text(
                json.dumps({"bug_type": "210", "timestamp": "not-a-timestamp"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(broken_ts_ips, (NOW - 60, NOW - 60))

            naive_ts_ips = root / "panic-full-naive-ts.ips"
            naive_ts_ips.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 11:00:00"}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(naive_ts_ips, (NOW - 60, NOW - 60))

            broken_json_panic = root / "broken-json-ts.panic"
            broken_json_panic.write_text(
                json.dumps({"bug_type": "210", "timestamp": "bad"}) + "\npanic(cpu 0 caller 0x1): watchdog\n",
                encoding="utf-8",
            )
            os.utime(broken_json_panic, (NOW - 60, NOW - 60))

            broken_date_panic = root / "broken-date.panic"
            broken_date_panic.write_text(
                "Date/Time: not-a-date\npanic(cpu 0 caller 0x1): watchdog\n",
                encoding="utf-8",
            )
            os.utime(broken_date_panic, (NOW - 60, NOW - 60))

            no_ts_panic = root / "no-ts.panic"
            no_ts_panic.write_text("panic(cpu 0 caller 0x1): watchdog\n", encoding="utf-8")
            os.utime(no_ts_panic, (NOW - 1200, NOW - 1200))

            entries, source = read_crashes((root,), NOW)

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0], NOW - 1200)
        self.assertEqual(entries[0][1]["at"], "2026-12-27T11:40:00+00:00")
        self.assertFalse(source["ok"])
        self.assertEqual(source["reason"], "8 份當機報告讀不到")

    def test_dot_panic_signatures_reject_prose_and_accept_each_real_signature(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            accepted_cases = [
                ("sig-cpu.panic", "Header line\npanic(cpu 0 caller 0x1): watchdog\n", NOW - 3600),
                (
                    "sig-bug-type.panic",
                    json.dumps({"bug_type": "210", "timestamp": "2026-12-27 11:05:00.00 +0000"}) + "\nbody",
                    NOW - 3000,
                ),
                (
                    "sig-bug-type-int.panic",
                    json.dumps({"bug_type": 110}) + "\nbody",
                    NOW - 2400,
                ),
                (
                    "sig-panic-string-compact.panic",
                    json.dumps({"build": "24D60", "panicString": "panic(cpu 0 caller 0x1): watchdog"}),
                    NOW - 1800,
                ),
                (
                    "sig-panic-string-pretty.panic",
                    '{\n  "timestamp": "2026-12-27 11:35:00.00 +0000",\n  "panicString" : "watchdog"\n}\n',
                    NOW - 1200,
                ),
                (
                    "sig-panic-string-large.panic",
                    '{"build":"24D60","panicString":"watchdog","stack":"' + ("X" * 5000) + '"}',
                    NOW - 600,
                ),
            ]
            for name, content, mtime in accepted_cases:
                target = root / name
                target.write_text(content, encoding="utf-8")
                os.utime(target, (mtime, mtime))

            rejected_cases = [
                ("no-panic.panic", "Date/Time: 2026-12-27 11:00:00.00 +0000\nno panic occurred\n"),
                ("caps-prose.panic", "Kernel PANIC on cpu 0\nstack\n"),
                ("midline-cpu.panic", "status: not panic(cpu 0 caller 0x1)\n"),
                ("prose-key.panic", 'The "panicString" field was not recorded.\n'),
                (
                    "non-panic-bug-type.panic",
                    json.dumps({"bug_type": "288", "timestamp": "2026-12-27 11:00:00.00 +0000"}) + "\nstackshot\n",
                ),
                ("empty-panic-string.panic", json.dumps({"panicString": ""})),
                ("null-panic-string.panic", json.dumps({"panicString": None})),
            ]
            for name, content in rejected_cases:
                target = root / name
                target.write_text(content, encoding="utf-8")
                os.utime(target, (NOW - 300, NOW - 300))

            entries, source = read_crashes((root,), NOW)

        self.assertEqual(len(entries), len(accepted_cases))
        self.assertFalse(source["ok"])
        self.assertEqual(source["reason"], f"{len(rejected_cases)} 份當機報告讀不到")

    def test_panic_4kb_boundary_truncation_and_utf8_cut(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cut_ips = root / "panic-full-cut-header.ips"
            cut_ips.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 11:00:00.00 +0000", "pad": "X" * PANIC_HEAD_BYTES}) + "\nbody",
                encoding="utf-8",
            )
            os.utime(cut_ips, (NOW - 600, NOW - 600))

            cut_panic_header = root / "cut-header.panic"
            cut_panic_header.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 11:00:00.00 +0000", "pad": "X" * PANIC_HEAD_BYTES}) + "\npanic(cpu 0)\n",
                encoding="utf-8",
            )
            os.utime(cut_panic_header, (NOW - 600, NOW - 600))

            cut_date_prefix = "panic(cpu 0 caller 0x1): watchdog\n"
            pad_len = PANIC_HEAD_BYTES - len(cut_date_prefix) - len("Date/Time: 2026-12-27 11:00:00 +00")
            cut_date_panic = root / "cut-date.panic"
            cut_date_panic.write_text(
                cut_date_prefix + ("A" * (pad_len - 1)) + "\nDate/Time: 2026-12-27 11:00:00 +0000\n",
                encoding="utf-8",
            )
            os.utime(cut_date_panic, (NOW - 600, NOW - 600))

            cut_json_ts_prefix = '{"panicString":"watchdog","pad":"'
            cut_json_ts_suffix = '","timestamp":"2026-12-27 11:00:00.00 +0000"}'
            json_pad = PANIC_HEAD_BYTES - len(cut_json_ts_prefix) - len('","timestamp":"2026-12-27')
            cut_json_ts_panic = root / "cut-json-ts.panic"
            cut_json_ts_panic.write_text(
                cut_json_ts_prefix + ("B" * json_pad) + cut_json_ts_suffix,
                encoding="utf-8",
            )
            os.utime(cut_json_ts_panic, (NOW - 600, NOW - 600))

            binary_panic = root / "binary.panic"
            binary_panic.write_bytes(b"\xff\xfepanic(cpu 0 caller 0x1): watchdog\n")
            os.utime(binary_panic, (NOW - 600, NOW - 600))

            utf8_prefix = b"Date/Time: 2026-12-27 11:20:00.000 +0000\npanic(cpu 0 caller 0x1): watchdog\n"
            utf8_pad = b"C" * (PANIC_HEAD_BYTES - len(utf8_prefix) - 2)
            utf8_cut_panic = root / "utf8-cut.panic"
            utf8_cut_panic.write_bytes(utf8_prefix + utf8_pad + "當".encode("utf-8") + b"\ntail\n")
            os.utime(utf8_cut_panic, (NOW - 600, NOW - 600))

            entries, source = read_crashes((root,), NOW)

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][1]["at"], "2026-12-27T11:20:00+00:00")
        self.assertFalse(source["ok"])
        self.assertEqual(source["reason"], "5 份當機報告讀不到")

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
