"""Tests for ready-check integration in code-run."""

import contextlib
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).with_name("code-run")
REPO_ROOT = SCRIPT.resolve().parents[4]
READY_SCRIPT = REPO_ROOT / "scripts/ready_check.py"
TICKETS_SCRIPT = REPO_ROOT / "scripts/tickets.py"
TICKET_FORM_SCRIPT = REPO_ROOT / "scripts/ticket_form.py"
TICKETS_CHECK_SCRIPT = REPO_ROOT / "scripts/tickets_check.py"

LOADER = SourceFileLoader("code_run_ready_target", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
code_run = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(code_run)

ERP = "Chimes-AI-Projects/Chimes-ERP"
RIV = "manibari/rivendell"

FAKE_GH = """#!/usr/bin/env python3
import json
import sys
from pathlib import Path

args = sys.argv[1:]
root = Path(__file__).resolve().parent
data = json.loads((root / "issues.json").read_text(encoding="utf-8"))
if args and args[0] == "api":
    path = args[1]
    repo = "/".join(path.split("/")[1:3])
    payload = data.get(repo)
    if payload is None:
        sys.exit(7)
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(0)
sys.exit(9)
"""


def make_git_dir(path: Path, remote_url: str | None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if remote_url is not None:
        subprocess.run(["git", "init", "-q"], cwd=path, check=True)
        subprocess.run(["git", "remote", "add", "origin", remote_url], cwd=path, check=True)
    return path


def riv_issue(number: int, ticket: str | None = None, *, labels: list[str] | None = None) -> dict:
    key = ticket or f"RIV-{number:03d}"
    return {
        "number": number,
        "title": f"{key} DEMO: Ready check test",
        "state": "open",
        "type": None,
        "labels": [{"name": name} for name in (labels or ["module:tickets"])],
        "body": "zh: 測試\nmodule: tickets\nversion: -",
    }


def erp_issue(
    number: int,
    *,
    issue_type: str | None = "Feature",
    labels: list[str] | None = None,
    body: str | None = None,
) -> dict:
    default_body = (
        "## 背景與目的\n"
        "- 資料流：沒碰\n"
        "- 權限：沒碰\n\n"
        "## 驗收標準\n"
        "- [ ] User can open page\n"
    )
    return {
        "number": number,
        "title": f"ERP-{number} [BE] Demo",
        "state": "open",
        "type": {"name": issue_type} if issue_type else None,
        "labels": [{"name": name} for name in (labels if labels is not None else ["狀態：待做"])],
        "body": default_body if body is None else body,
    }


class CodeRunReadyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fake_gh = self.root / "fake-gh"
        self.fake_gh.write_text(FAKE_GH, encoding="utf-8")
        self.fake_gh.chmod(0o755)
        self.runs = self.root / "runs"
        self.run_index = 0
        self.tree_index = 0

    def make_profile_script(self, profiles: dict) -> Path:
        self.tree_index += 1
        tree = self.root / f"ready-tree-{self.tree_index}"
        scripts_dir = tree / "scripts"
        data_dir = tree / "data"
        scripts_dir.mkdir(parents=True)
        data_dir.mkdir(parents=True)
        script_copy = scripts_dir / "ready_check.py"
        shutil.copy2(READY_SCRIPT, script_copy)
        shutil.copy2(TICKETS_SCRIPT, scripts_dir / "tickets.py")
        shutil.copy2(TICKET_FORM_SCRIPT, scripts_dir / "ticket_form.py")
        shutil.copy2(TICKETS_CHECK_SCRIPT, scripts_dir / "tickets_check.py")
        (data_dir / "ready-check.json").write_text(json.dumps(profiles, ensure_ascii=False), encoding="utf-8")
        return script_copy

    def run_exec(
        self,
        worktree: Path,
        issues: dict,
        *extra_args: str,
        ready_script: Path | None = None,
        runs_dir: Path | None = None,
        extra_env: dict[str, str] | None = None,
        codex_exit: int = 0,
    ) -> tuple[int, str, str]:
        self.run_index += 1
        target_runs = runs_dir if runs_dir is not None else (self.runs / f"call-{self.run_index}")
        (self.root / "issues.json").write_text(json.dumps(issues, ensure_ascii=False), encoding="utf-8")

        real_popen = subprocess.Popen

        def launch(cmd, *popen_args, **kwargs):
            if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "codex":
                stdout = kwargs.get("stdout")
                usage = {"input_tokens": 5, "output_tokens": 2}
                print(json.dumps({"type": "turn.completed", "usage": usage}), file=stdout)
                return mock.Mock(pid=42, returncode=codex_exit)
            return real_popen(cmd, *popen_args, **kwargs)

        argv = ["code-run", "exec", "--executor", "codex", "-C", str(worktree),
                "--brief", "Do the work", "--all-skills", "--retries", "0", *extra_args]
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        env = {"SK_GH_BIN": str(self.fake_gh)}
        if extra_env:
            env.update(extra_env)
        stamp = f"20261225-0000{self.run_index:02d}"
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(code_run.sys, "argv", argv))
            stack.enter_context(mock.patch.object(code_run, "RUNS", target_runs))
            stack.enter_context(mock.patch.object(code_run.time, "strftime", return_value=stamp))
            stack.enter_context(mock.patch.object(code_run, "git_changes", return_value=[]))
            stack.enter_context(mock.patch.object(code_run.subprocess, "Popen", side_effect=launch))
            stack.enter_context(mock.patch.object(code_run, "watch", return_value=""))
            stack.enter_context(mock.patch.dict(os.environ, env))
            if ready_script is not None:
                stack.enter_context(mock.patch.object(code_run, "READY_CHECK", ready_script))
            stack.enter_context(contextlib.redirect_stdout(stdout_buf))
            stack.enter_context(contextlib.redirect_stderr(stderr_buf))
            try:
                exit_code = code_run.main()
            except SystemExit as exc:
                if isinstance(exc.code, str):
                    stderr_buf.write(exc.code + "\n")
                    exit_code = 1
                else:
                    exit_code = int(exc.code or 0)
        return exit_code, stdout_buf.getvalue(), stderr_buf.getvalue()

    def assert_stdout_order(self, stdout_text: str) -> dict:
        lines = stdout_text.splitlines()
        self.assertGreaterEqual(len(lines), 2, stdout_text)
        summary = json.loads(lines[-1])
        self.assertEqual(lines[0], f"run dir: {summary['run_dir']}")
        return summary

    def assert_bilingual(self, text: str) -> None:
        self.assertIn(" / ", text)
        zh_part, _, en_part = text.partition(" / ")
        self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in zh_part), text)
        self.assertTrue(any("a" <= ch.lower() <= "z" for ch in en_part), text)

    def test_enforce_no_option_refuses_and_makes_no_run_dir(self):
        repo = make_git_dir(self.root / "riv", "https://github.com/manibari/rivendell.git")
        code, stdout, stderr = self.run_exec(repo, {RIV: []})
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("--ticket", stderr)
        self.assertIn("--no-ticket", stderr)
        self.assert_bilingual(stderr.strip())
        self.assertFalse(self.runs.exists())

    def test_enforce_empty_no_ticket_refuses_and_makes_no_run_dir(self):
        repo = make_git_dir(self.root / "riv-empty", "https://github.com/manibari/rivendell.git")
        code, stdout, stderr = self.run_exec(repo, {RIV: []}, "--no-ticket", "   ")
        self.assertNotEqual(code, 0)
        self.assertEqual(stdout, "")
        self.assertIn("--no-ticket", stderr)
        self.assert_bilingual(stderr.strip())
        self.assertFalse(self.runs.exists())

    def test_enforce_no_ticket_with_reason_runs_and_records_summary(self):
        repo = make_git_dir(self.root / "riv-scout", "https://github.com/manibari/rivendell.git")
        code, stdout, stderr = self.run_exec(repo, {RIV: []}, "--no-ticket", "scout for RIV-058")
        self.assertEqual(code, 0, stderr)
        summary = self.assert_stdout_order(stdout)
        self.assertEqual(summary["ticket"], "")
        self.assertEqual(summary["no_ticket_reason"], "scout for RIV-058")
        self.assertEqual(summary["repo"], RIV)
        self.assertEqual(summary["kind"], "")

    def test_sk_ready_profiles_env_cannot_bypass_enforce(self):
        empty_profiles = self.root / "empty.json"
        empty_profiles.write_text("{}", encoding="utf-8")
        repo = make_git_dir(self.root / "riv-env", "https://github.com/manibari/rivendell.git")
        code, stdout, stderr = self.run_exec(
            repo,
            {RIV: []},
            extra_env={"SK_READY_PROFILES": str(empty_profiles)},
        )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("--ticket", stderr)
        self.assertFalse(self.runs.exists())

    def test_enforce_ready_and_failed_and_unreadable(self):
        repo = make_git_dir(self.root / "riv-check", "git@github.com:manibari/rivendell.git")
        waiting_16 = [riv_issue(idx, labels=["status:review"]) for idx in range(1, 17)]
        target = riv_issue(58, ticket="RIV-058")

        # Exit 1 stops dispatch and creates no run dir.
        code, stdout, stderr = self.run_exec(repo, {RIV: [*waiting_16, target]},
                                             "--ticket", "RIV-058", "--kind", "feature")
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("waiting-limit", stderr)
        for line in stderr.strip().splitlines():
            self.assert_bilingual(line)
        self.assertFalse(self.runs.exists())

        # Exit 2 (GitHub unreadable) stops dispatch and creates no run dir.
        code2, stdout2, stderr2 = self.run_exec(repo, {RIV: None},
                                                "--ticket", "RIV-058", "--kind", "feature")
        self.assertEqual(code2, 2)
        self.assertEqual(stdout2, "")
        self.assertIn("Cannot read GitHub issues", stderr2)
        self.assert_bilingual(stderr2.strip())
        self.assertFalse(self.runs.exists())

        # Fix ticket passes with 16 waiting and records ticket, repo, kind in summary.
        code3, stdout3, stderr3 = self.run_exec(repo, {RIV: [*waiting_16, target]},
                                                "--ticket", "RIV-058", "--kind", "fix")
        self.assertEqual(code3, 0, stderr3)
        summary = self.assert_stdout_order(stdout3)
        self.assertEqual(summary["ticket"], "RIV-058")
        self.assertEqual(summary["no_ticket_reason"], "")
        self.assertEqual(summary["repo"], RIV)
        self.assertEqual(summary["kind"], "fix")

    def test_started_ticket_passes_waiting_limit_after_exit_zero_only(self):
        repo = make_git_dir(self.root / "riv-started", "https://github.com/manibari/rivendell.git")
        shared_runs = self.root / "shared-runs"
        waiting_15 = [riv_issue(idx, labels=["status:review"]) for idx in range(1, 16)]
        waiting_16 = [*waiting_15, riv_issue(16, labels=["status:review"])]
        target = riv_issue(58, ticket="RIV-058")

        # 1. First run of a feature with 16 waiting is refused.
        code1, stdout1, stderr1 = self.run_exec(
            repo, {RIV: [*waiting_16, target]}, "--ticket", "RIV-058", "--kind", "feature",
            runs_dir=shared_runs,
        )
        self.assertEqual(code1, 1)
        self.assertEqual(stdout1, "")
        self.assertIn("waiting-limit", stderr1)
        self.assertFalse(shared_runs.exists())

        # 2. A failed run (exit 1, e.g. no quota) writes summary.json with exit=1.
        code_fail, stdout_fail, _ = self.run_exec(
            repo, {RIV: [*waiting_15, target]}, "--ticket", "RIV-058", "--kind", "feature",
            runs_dir=shared_runs, codex_exit=1,
        )
        self.assertEqual(code_fail, 1)
        failed_summary = self.assert_stdout_order(stdout_fail)
        self.assertEqual(failed_summary["exit"], 1)
        self.assertEqual(failed_summary["repo"], RIV)
        self.assertEqual(failed_summary["kind"], "feature")

        # Also add broken JSON, non-dict JSON, old summary, and exit-0 summary for another repo.
        (shared_runs / "broken").mkdir()
        (shared_runs / "broken" / "summary.json").write_text("{broken json", encoding="utf-8")
        (shared_runs / "bad-utf8").mkdir()
        (shared_runs / "bad-utf8" / "summary.json").write_bytes(b"\xff\xfe")
        (shared_runs / "list-json").mkdir()
        (shared_runs / "list-json" / "summary.json").write_text("[1, 2, 3]", encoding="utf-8")
        (shared_runs / "old-summary").mkdir()
        (shared_runs / "old-summary" / "summary.json").write_text(json.dumps({"exit": 0}), encoding="utf-8")
        (shared_runs / "other-repo").mkdir()
        (shared_runs / "other-repo" / "summary.json").write_text(
            json.dumps({"exit": 0, "ticket": "RIV-058", "repo": "someone/other"}),
            encoding="utf-8",
        )

        # 3. After exit-1 run (and broken/other-repo summaries), 16 waiting is STILL refused.
        code_after_fail, stdout_after_fail, stderr_after_fail = self.run_exec(
            repo, {RIV: [*waiting_16, target]}, "--ticket", "RIV-058", "--kind", "feature",
            runs_dir=shared_runs,
        )
        self.assertEqual(code_after_fail, 1)
        self.assertEqual(stdout_after_fail, "")
        self.assertIn("waiting-limit", stderr_after_fail)

        # 4. A completed run with exit 0 records ticket, repo and kind.
        code_ok, stdout_ok, stderr_ok = self.run_exec(
            repo, {RIV: [*waiting_15, target]}, "--ticket", "RIV-058", "--kind", "feature",
            runs_dir=shared_runs, codex_exit=0,
        )
        self.assertEqual(code_ok, 0, stderr_ok)
        ok_summary = self.assert_stdout_order(stdout_ok)
        self.assertEqual(ok_summary["exit"], 0)
        self.assertEqual(ok_summary["repo"], RIV)
        self.assertEqual(ok_summary["kind"], "feature")

        # 5. Later round of the same ticket with 16 waiting now goes with --kind feature (no --kind fix).
        code_round2, stdout_round2, stderr_round2 = self.run_exec(
            repo, {RIV: [*waiting_16, target]}, "--ticket", "RIV-058", "--kind", "feature",
            runs_dir=shared_runs, codex_exit=0,
        )
        self.assertEqual(code_round2, 0, stderr_round2)
        round2_summary = self.assert_stdout_order(stdout_round2)
        self.assertEqual(round2_summary["ticket"], "RIV-058")
        self.assertEqual(round2_summary["repo"], RIV)
        self.assertEqual(round2_summary["kind"], "feature")

    def test_erp_feature_with_kind_fix_and_16_waiting_is_refused_in_enforce(self):
        real_profiles = json.loads((REPO_ROOT / "data/ready-check.json").read_text(encoding="utf-8"))
        real_profiles[ERP]["mode"] = "enforce"
        enforce_ready = self.make_profile_script(real_profiles)

        repo = make_git_dir(self.root / "erp-enforce", "https://github.com/Chimes-AI-Projects/Chimes-ERP.git")
        waiting_16 = [erp_issue(idx, labels=["狀態：等驗收"]) for idx in range(1, 17)]
        feat = erp_issue(100, issue_type="Feature")
        bug = erp_issue(101, issue_type="Bug")

        code, stdout, stderr = self.run_exec(
            repo,
            {ERP: [*waiting_16, feat]},
            "--ticket",
            "ERP-100",
            "--kind",
            "fix",
            ready_script=enforce_ready,
        )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("waiting-limit", stderr)
        self.assertIn("Ignoring --kind fix", stderr)
        self.assertFalse(self.runs.exists())

        # Bug issue passes with 16 waiting and records resolved kind='fix' and repo in summary.
        code_bug, stdout_bug, stderr_bug = self.run_exec(
            repo,
            {ERP: [*waiting_16, bug]},
            "--ticket",
            "ERP-101",
            ready_script=enforce_ready,
        )
        self.assertEqual(code_bug, 0, stderr_bug)
        bug_summary = self.assert_stdout_order(stdout_bug)
        self.assertEqual(bug_summary["repo"], ERP)
        self.assertEqual(bug_summary["kind"], "fix")

    def test_warn_mode_prints_stderr_and_continues(self):
        repo = make_git_dir(self.root / "erp", "https://github.com/Chimes-AI-Projects/Chimes-ERP.git")

        # Missing --ticket still continues with bilingual warning on stderr.
        code, stdout, stderr = self.run_exec(repo, {ERP: []})
        self.assertEqual(code, 0)
        self.assertIn("WARNING:", stderr)
        self.assert_bilingual(stderr.strip())
        summary = self.assert_stdout_order(stdout)
        self.assertEqual(summary["repo"], ERP)

        # Failed check continues with bilingual warning on stderr.
        code2, stdout2, stderr2 = self.run_exec(repo, {ERP: [erp_issue(1, body="incomplete")]},
                                                "--ticket", "ERP-1")
        self.assertEqual(code2, 0)
        self.assertIn("WARNING:", stderr2)
        self.assertIn("no-criteria", stderr2)
        for line in stderr2.strip().splitlines():
            self.assert_bilingual(line)
        summary2 = self.assert_stdout_order(stdout2)
        self.assertEqual(summary2["ticket"], "ERP-1")
        self.assertEqual(summary2["repo"], ERP)
        self.assertEqual(summary2["kind"], "feature")

        # Unreadable GitHub still continues in warn mode.
        code3, stdout3, stderr3 = self.run_exec(repo, {ERP: None}, "--ticket", "ERP-1")
        self.assertEqual(code3, 0)
        self.assertIn("WARNING:", stderr3)
        self.assert_bilingual(stderr3.splitlines()[0])
        self.assert_stdout_order(stdout3)

    def test_unknown_repo_behaves_as_before(self):
        repo = make_git_dir(self.root / "other", "https://github.com/someone/unrelated.git")
        code, stdout, stderr = self.run_exec(repo, {})
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        summary = self.assert_stdout_order(stdout)
        self.assertEqual(summary["ticket"], "")
        self.assertEqual(summary["no_ticket_reason"], "")
        self.assertEqual(summary["repo"], "someone/unrelated")
        self.assertEqual(summary["kind"], "")

    def test_missing_ready_check_file_warns_one_line_and_continues(self):
        repo = make_git_dir(self.root / "riv-other-host", "https://github.com/manibari/rivendell.git")
        code, stdout, stderr = self.run_exec(repo, {}, ready_script=self.root / "does-not-exist.py")
        self.assertEqual(code, 0)
        self.assertEqual(len(stderr.strip().splitlines()), 1)
        self.assertIn("ready_check.py", stderr)
        self.assert_bilingual(stderr.strip())
        self.assert_stdout_order(stdout)

    def test_symlinked_skill_folder_resolves_real_ready_check(self):
        repo = make_git_dir(self.root / "riv-symlink", "https://github.com/manibari/rivendell.git")
        symlink_skill = self.root / "deployed-skill"
        symlink_skill.symlink_to(SCRIPT.resolve().parents[1])
        result = subprocess.run(
            [
                sys.executable,
                str(symlink_skill / "scripts" / "code-run"),
                "exec",
                "--executor",
                "codex",
                "-C",
                str(repo),
                "--brief",
                "Check symlink",
            ],
            env={**os.environ, "SK_GH_BIN": str(self.fake_gh)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("--ticket", result.stderr)
        self.assertIn("--no-ticket", result.stderr)

    def test_git_worktree_resolves_origin_repo_via_ready_check(self):
        self.assertFalse(hasattr(code_run, "read_origin_url"))
        self.assertFalse(hasattr(code_run, "origin_repo"))
        main_repo = make_git_dir(self.root / "riv-main", "https://github.com/manibari/rivendell.git")
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=main_repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=main_repo, check=True)
        (main_repo / "README.md").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=main_repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=main_repo, check=True)
        wt_path = self.root / "riv-wt"
        subprocess.run(["git", "worktree", "add", "-q", "-b", "wt-branch", str(wt_path)], cwd=main_repo, check=True)
        code, stdout, stderr = self.run_exec(wt_path, {RIV: []})
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("--ticket", stderr)
        self.assertIn("--no-ticket", stderr)
        self.assertFalse(self.runs.exists())


if __name__ == "__main__":
    unittest.main()
