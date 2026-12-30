"""Tests for scripts/ready_check.py."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts import ready_check

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ready_check.py"
TICKETS_SCRIPT = ROOT / "scripts/tickets.py"
TICKET_FORM_SCRIPT = ROOT / "scripts/ticket_form.py"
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
    if payload == "bad-json":
        print("{not json")
        sys.exit(0)
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(0)
sys.exit(9)
"""


def erp_issue(
    number: int,
    title: str | None = None,
    *,
    issue_type: str | None = "Feature",
    labels: list[str] | None = None,
    body: str | None = None,
    state: str = "open",
) -> dict:
    default_body = (
        "## 背景與目的\n"
        "- 資料流：沒碰（只改介面）\n"
        "- 權限：碰到（新增檢視權限）\n\n"
        "## 驗收標準\n"
        "- [ ] User can view the report\n"
    )
    return {
        "number": number,
        "title": title or f"ERP-{number} [FE] Sample issue",
        "state": state,
        "type": {"name": issue_type} if issue_type else None,
        "labels": [{"name": name} for name in (labels if labels is not None else ["狀態：待做"])],
        "body": default_body if body is None else body,
    }


def riv_issue(
    number: int,
    ticket: str | None = None,
    *,
    labels: list[str] | None = None,
    body: str = "zh: 測試\nmodule: tickets\nversion: -",
    state: str = "open",
) -> dict:
    key = ticket or f"RIV-{number:03d}"
    return {
        "number": number,
        "title": f"{key} TEST: Sample ticket",
        "state": state,
        "type": None,
        "labels": [{"name": name} for name in (labels if labels is not None else ["module:tickets"])],
        "body": body,
    }


class ReadyCheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fake_gh = self.root / "fake-gh"
        self.fake_gh.write_text(FAKE_GH, encoding="utf-8")
        self.fake_gh.chmod(0o755)
        self.tree_index = 0

    def make_profile_tree(self, profiles: dict) -> Path:
        self.tree_index += 1
        tree = self.root / f"tree-{self.tree_index}"
        scripts_dir = tree / "scripts"
        data_dir = tree / "data"
        scripts_dir.mkdir(parents=True)
        data_dir.mkdir(parents=True)
        script_copy = scripts_dir / "ready_check.py"
        shutil.copy2(SCRIPT, script_copy)
        shutil.copy2(TICKETS_SCRIPT, scripts_dir / "tickets.py")
        shutil.copy2(TICKET_FORM_SCRIPT, scripts_dir / "ticket_form.py")
        (data_dir / "ready-check.json").write_text(json.dumps(profiles, ensure_ascii=False), encoding="utf-8")
        return script_copy

    def run_ready(
        self,
        data: dict,
        *args: str,
        cwd: Path | None = None,
        profiles: dict | None = None,
        extra_env: dict[str, str] | None = None,
        expected_code: int = 0,
    ) -> subprocess.CompletedProcess:
        (self.root / "issues.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        env = {**os.environ, "SK_GH_BIN": str(self.fake_gh)}
        env.pop("SK_READY_PROFILES", None)
        if extra_env:
            env.update(extra_env)
        script_path = self.make_profile_tree(profiles) if profiles is not None else SCRIPT
        result = subprocess.run(
            [sys.executable, str(script_path), *args],
            cwd=cwd or self.root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, expected_code, f"stdout={result.stdout!r} stderr={result.stderr!r}")
        return result

    def enforce_profiles(self) -> dict:
        real = json.loads((ROOT / "data/ready-check.json").read_text(encoding="utf-8"))
        real[ERP]["mode"] = "enforce"
        return real

    def assert_bilingual(self, text: str) -> None:
        self.assertIn(" / ", text)
        zh_part, _, en_part = text.partition(" / ")
        self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in zh_part), text)
        self.assertTrue(any("a" <= ch.lower() <= "z" for ch in en_part), text)

    def test_bad_form_blocks_only_its_dispatch(self):
        issues = {RIV: [riv_issue(1), riv_issue(2, body="bad"), riv_issue(3)]}
        for key, code in [("RIV-001", 0), ("RIV-002", 1)]:
            result = self.run_ready(issues, key, "--repo", RIV, "--kind", "fix",
                                    "--json", expected_code=code)
            if code:
                self.assertIn("zh、module、version", json.loads(result.stdout)["failed"][0]["message"])

    def test_waiting_limit_boundary_and_fix_exemption(self):
        waiting_15 = [riv_issue(idx, labels=["status:review"]) for idx in range(1, 16)]
        target = riv_issue(58, ticket="RIV-058")
        # 15 waiting passes for feature.
        ok = self.run_ready({RIV: [*waiting_15, target]}, "RIV-058", "--repo", RIV,
                            "--kind", "feature", "--json", expected_code=0)
        payload = json.loads(ok.stdout)
        self.assertTrue(payload["ready"])
        self.assertEqual(payload["waiting"], 15)
        self.assertEqual(payload["limit"], 15)

        # Text output is bilingual (Traditional Chinese / English).
        ok_text = self.run_ready({RIV: [*waiting_15, target]}, "RIV-058", "--repo", RIV,
                                 "--kind", "feature", expected_code=0)
        self.assert_bilingual(ok_text.stdout.strip())

        # Pull requests with waiting_label are ignored.
        pr_item = {"number": 999, "title": "PR", "state": "open", "pull_request": {},
                   "labels": [{"name": "status:review"}]}
        self.run_ready({RIV: [*waiting_15, pr_item, target]}, "RIV-058", "--repo", RIV,
                       "--kind", "feature", expected_code=0)

        # 16 waiting fails for feature in enforce mode and reports both numbers bilingually.
        waiting_16 = [*waiting_15, riv_issue(16, labels=["status:review"])]
        fail = self.run_ready({RIV: [*waiting_16, target]}, "RIV-058", "--repo", RIV,
                              "--kind", "feature", expected_code=1)
        self.assertIn("waiting-limit", fail.stdout)
        self.assertIn("16", fail.stdout)
        self.assertIn("15", fail.stdout)
        for line in fail.stdout.splitlines():
            self.assert_bilingual(line)

        # A fix passes with 16 waiting in a repo without kind_from_type.
        fix_ok = self.run_ready({RIV: [*waiting_16, target]}, "RIV-058", "--repo", RIV,
                                "--kind", "fix", "--json", expected_code=0)
        self.assertTrue(json.loads(fix_ok.stdout)["ready"])

    def test_erp_kind_from_issue_type_ignores_disagreeing_kind(self):
        waiting_16 = [erp_issue(idx, labels=["狀態：等驗收"]) for idx in range(1, 17)]
        feat = erp_issue(100, issue_type="Feature")
        bug = erp_issue(101, issue_type="Bug")
        task = erp_issue(102, issue_type="Task")
        no_type = erp_issue(103, issue_type=None)
        unknown_type = erp_issue(104, issue_type="Epic")
        profiles = self.enforce_profiles()

        fail = self.run_ready({ERP: [*waiting_16, feat]}, "ERP-100", "--repo", ERP,
                              profiles=profiles, expected_code=1)
        self.assertIn("waiting-limit", fail.stdout)

        # Bug and Task map to fix and pass with 16 waiting.
        self.run_ready({ERP: [*waiting_16, bug]}, "ERP-101", "--repo", ERP,
                       profiles=profiles, expected_code=0)
        self.run_ready({ERP: [*waiting_16, task]}, "ERP-102", "--repo", ERP,
                       profiles=profiles, expected_code=0)

        # Feature with --kind fix is STILL refused and prints one bilingual notice line.
        disagree = self.run_ready({ERP: [*waiting_16, feat]}, "ERP-100", "--repo", ERP,
                                  "--kind", "fix", profiles=profiles, expected_code=1)
        self.assertIn("waiting-limit", disagree.stdout)
        notice_lines = [line for line in disagree.stdout.splitlines() if "Ignoring --kind fix" in line]
        self.assertEqual(len(notice_lines), 1, disagree.stdout)
        self.assert_bilingual(notice_lines[0])

        # In --json mode, stdout stays pure JSON and stderr has the one disagreement line.
        disagree_json = self.run_ready({ERP: [*waiting_16, feat]}, "ERP-100", "--repo", ERP,
                                       "--kind", "fix", "--json", profiles=profiles, expected_code=1)
        payload = json.loads(disagree_json.stdout)
        self.assertEqual(payload["kind"], "feature")
        self.assertEqual([item["code"] for item in payload["failed"]], ["waiting-limit"])
        self.assertEqual(len(payload["notices"]), 1)
        self.assertEqual(len(disagree_json.stderr.strip().splitlines()), 1)
        self.assert_bilingual(disagree_json.stderr.strip())

        # Missing or unknown issue type is treated as feature even with --kind fix.
        missing_res = self.run_ready({ERP: [*waiting_16, no_type]}, "ERP-103", "--repo", ERP,
                                     "--kind", "fix", "--json", profiles=profiles, expected_code=1)
        self.assertEqual(json.loads(missing_res.stdout)["kind"], "feature")
        self.assert_bilingual(missing_res.stderr.strip())

        unknown_res = self.run_ready({ERP: [*waiting_16, unknown_type]}, "ERP-104", "--repo", ERP,
                                     "--kind", "fix", "--json", profiles=profiles, expected_code=1)
        self.assertEqual(json.loads(unknown_res.stdout)["kind"], "feature")
        self.assert_bilingual(unknown_res.stderr.strip())

        # Bug with --kind feature stays fix, passes, and prints one disagreement line.
        bug_disagree = self.run_ready({ERP: [*waiting_16, bug]}, "ERP-101", "--repo", ERP,
                                      "--kind", "feature", profiles=profiles, expected_code=0)
        self.assertIn("Ignoring --kind feature", bug_disagree.stdout)

        # Agreeing --kind prints no disagreement notice.
        bug_agree = self.run_ready({ERP: [*waiting_16, bug]}, "ERP-101", "--repo", ERP,
                                   "--kind", "fix", "--json", profiles=profiles, expected_code=0)
        self.assertEqual(json.loads(bug_agree.stdout)["notices"], [])
        self.assertEqual(bug_agree.stderr, "")

    def test_started_skips_waiting_limit_only(self):
        profiles = self.enforce_profiles()
        waiting_16 = [erp_issue(idx, labels=["狀態：等驗收"]) for idx in range(1, 17)]
        good_feat = erp_issue(100, issue_type="Feature")
        bad_feat = erp_issue(105, issue_type="Feature", body="Empty body")

        # Valid feature with 16 waiting passes when --started is set.
        ok = self.run_ready({ERP: [*waiting_16, good_feat]}, "ERP-100", "--repo", ERP,
                            "--started", "--json", profiles=profiles, expected_code=0)
        payload = json.loads(ok.stdout)
        self.assertTrue(payload["ready"])
        self.assertTrue(payload["started"])

        # Other checks still run when --started is set.
        still_bad = self.run_ready({ERP: [*waiting_16, bad_feat]}, "ERP-105", "--repo", ERP,
                                   "--started", "--json", profiles=profiles, expected_code=1)
        codes = [item["code"] for item in json.loads(still_bad.stdout)["failed"]]
        self.assertEqual(codes, ["no-criteria", "no-flow-answer"])

        # not-found still applies when --started is set.
        missing = self.run_ready({ERP: waiting_16}, "ERP-999", "--repo", ERP,
                                 "--started", "--json", profiles=profiles, expected_code=1)
        self.assertEqual([item["code"] for item in json.loads(missing.stdout)["failed"]], ["not-found"])

        # rivendell still requires --kind even when --started is set.
        riv_no_kind = self.run_ready({RIV: [riv_issue(58, ticket="RIV-058")]}, "RIV-058",
                                     "--repo", RIV, "--started", "--json", expected_code=1)
        self.assertEqual([item["code"] for item in json.loads(riv_no_kind.stdout)["failed"]], ["kind-required"])

    def test_sk_ready_profiles_env_is_ignored(self):
        empty_profiles = self.root / "empty.json"
        empty_profiles.write_text("{}", encoding="utf-8")
        waiting_16 = [riv_issue(idx, labels=["status:review"]) for idx in range(1, 17)]
        target = riv_issue(58, ticket="RIV-058")
        fail = self.run_ready(
            {RIV: [*waiting_16, target]},
            "RIV-058",
            "--repo",
            RIV,
            "--kind",
            "feature",
            extra_env={"SK_READY_PROFILES": str(empty_profiles)},
            expected_code=1,
        )
        self.assertIn("waiting-limit", fail.stdout)

    def test_no_criteria_code(self):
        profiles = self.enforce_profiles()
        base_flow = "資料流：沒碰\n權限：沒碰\n"

        # Empty checkbox and plain bullets fail.
        empty_box = erp_issue(10, body=base_flow + "\n## 驗收標準\n- [ ]\n- [x]   \n- plain bullet\n")
        res = self.run_ready({ERP: [empty_box]}, "ERP-10", "--repo", ERP,
                             "--json", profiles=profiles, expected_code=1)
        failed = json.loads(res.stdout)["failed"]
        self.assertEqual([item["code"] for item in failed], ["no-criteria"])
        self.assert_bilingual(failed[0]["message"])

        # Checkbox outside criteria section still fails.
        other_sec = erp_issue(11, body=base_flow + "\n## 規格說明\n- [ ] outside\n## 驗收標準\nNone yet\n")
        res2 = self.run_ready({ERP: [other_sec]}, "ERP-11", "--repo", ERP,
                              "--json", profiles=profiles, expected_code=1)
        self.assertEqual([item["code"] for item in json.loads(res2.stdout)["failed"]], ["no-criteria"])

        # Checked task box under subheading passes.
        checked = erp_issue(12, body=base_flow + "\n## 驗收標準\n### 後端\n  - [x] API returns 200\n")
        self.run_ready({ERP: [checked]}, "ERP-12", "--repo", ERP,
                       profiles=profiles, expected_code=0)

    def test_no_flow_answer_code(self):
        profiles = self.enforce_profiles()
        criteria = "\n## 驗收標準\n- [ ] Works\n"

        # Unchosen "碰到 / 沒碰" fails.
        unchosen = erp_issue(20, body="資料流：碰到 / 沒碰\n權限：沒碰 / 碰到\n" + criteria)
        res = self.run_ready({ERP: [unchosen]}, "ERP-20", "--repo", ERP,
                             "--json", profiles=profiles, expected_code=1)
        failed = json.loads(res.stdout)["failed"]
        self.assertEqual([item["code"] for item in failed], ["no-flow-answer"])
        self.assert_bilingual(failed[0]["message"])

        # Missing one of the two lines fails.
        only_one = erp_issue(21, body="- 資料流：碰到（新增欄位）\n" + criteria)
        res2 = self.run_ready({ERP: [only_one]}, "ERP-21", "--repo", ERP,
                              "--json", profiles=profiles, expected_code=1)
        self.assertEqual([item["code"] for item in json.loads(res2.stdout)["failed"]], ["no-flow-answer"])

        # Both lines answered with list mark and notes pass.
        answered = erp_issue(22, body="* 資料流：碰到（更新 orders 表）\n- 權限：沒碰 - UI copy only\n" + criteria)
        self.run_ready({ERP: [answered]}, "ERP-22", "--repo", ERP,
                       profiles=profiles, expected_code=0)

    def test_not_found_code_and_boundary(self):
        # RIV-12 must not match RIV-120; closed issues are ignored.
        issues = [
            riv_issue(120, ticket="RIV-120"),
            riv_issue(12, ticket="RIV-12", state="closed"),
        ]
        res = self.run_ready({RIV: issues}, "RIV-12", "--repo", RIV,
                             "--kind", "feature", "--json", expected_code=1)
        failed = json.loads(res.stdout)["failed"]
        self.assertEqual([item["code"] for item in failed], ["not-found"])
        self.assert_bilingual(failed[0]["message"])

    def test_warn_mode_prints_warning_and_exits_zero(self):
        bad = erp_issue(30, body="Empty body")
        res = self.run_ready({ERP: [bad]}, "ERP-30", "--repo", ERP, expected_code=0)
        lines = res.stdout.splitlines()
        self.assertIn(" / WARNING:", lines[0], lines[0])
        self.assert_bilingual(lines[0])
        self.assertIn("no-criteria", res.stdout)
        self.assertIn("no-flow-answer", res.stdout)

    def test_unreadable_github_exits_two(self):
        res = self.run_ready({RIV: None}, "RIV-058", "--repo", RIV, "--kind", "feature", expected_code=2)
        self.assertIn("Cannot read GitHub issues", res.stderr)
        self.assert_bilingual(res.stderr.strip())

        bad_json = self.run_ready({RIV: "bad-json"}, "RIV-058", "--repo", RIV, "--kind", "feature", expected_code=2)
        self.assertIn("Cannot read GitHub issues", bad_json.stderr)
        self.assert_bilingual(bad_json.stderr.strip())

        # In --json mode, exit 2 still emits JSON with repo and mode so callers know enforce vs warn.
        warn_err = self.run_ready({ERP: None}, "ERP-1", "--repo", ERP, "--json", expected_code=2)
        payload = json.loads(warn_err.stdout)
        self.assertEqual(payload["repo"], ERP)
        self.assertEqual(payload["mode"], "warn")

    def test_unknown_repo_prints_no_profile_and_exits_zero(self):
        res = self.run_ready({}, "FOO-1", "--repo", "other/project", expected_code=0)
        self.assertIn("No ready-check profile", res.stdout)
        self.assert_bilingual(res.stdout.strip())

    def test_rivendell_requires_kind(self):
        res = self.run_ready({RIV: [riv_issue(58, ticket="RIV-058")]}, "RIV-058", "--repo", RIV, expected_code=1)
        self.assertIn("--kind", res.stdout)
        self.assert_bilingual(res.stdout.strip())

    def test_missing_ticket_and_no_ticket_in_ready_check(self):
        enforce_res = self.run_ready({}, "--repo", RIV, expected_code=1)
        self.assertIn("--ticket", enforce_res.stdout)
        self.assertIn("--no-ticket", enforce_res.stdout)
        self.assert_bilingual(enforce_res.stdout.strip())

        warn_res = self.run_ready({}, "--repo", ERP, expected_code=0)
        self.assertIn("WARNING:", warn_res.stdout)
        self.assertIn("--ticket", warn_res.stdout)
        self.assert_bilingual(warn_res.stdout.strip())

        skipped = self.run_ready({}, "--repo", RIV, "--no-ticket", "scout", "--json", expected_code=0)
        payload = json.loads(skipped.stdout)
        self.assertTrue(payload["ready"])
        self.assertTrue(payload["skipped"])
        self.assertEqual(payload["repo"], RIV)

    def test_repo_from_dir_worktree_and_paginated_slurp(self):
        repo_dir = self.root / "checkout"
        repo_dir.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
        subprocess.run(["git", "remote", "add", "origin", "git@github.com:manibari/rivendell.git"],
                       cwd=repo_dir, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True)
        (repo_dir / "README.md").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo_dir, check=True)
        wt_dir = self.root / "wt"
        subprocess.run(["git", "worktree", "add", "-q", "-b", "wt-branch", str(wt_dir)], cwd=repo_dir, check=True)

        pages = [[riv_issue(1, labels=["status:review"])], [riv_issue(58, ticket="RIV-058")]]
        # Run from non-git self.root using --dir <worktree>.
        res = self.run_ready({RIV: pages}, "RIV-058", "--dir", str(wt_dir), "--kind", "feature",
                             "--json", cwd=self.root, expected_code=0)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["repo"], RIV)
        self.assertTrue(payload["ready"])
        self.assertEqual(payload["waiting"], 1)

        # --resolve --json returns repo, mode and has_profile without calling gh.
        resolved = self.run_ready({}, "--dir", str(wt_dir), "--resolve", "--json", cwd=self.root, expected_code=0)
        self.assertEqual(json.loads(resolved.stdout), {"repo": RIV, "mode": "enforce", "has_profile": True})

    def test_origin_main_compatibility_on_comparison_table(self):
        old_heading_re = re.compile(r"^(#{1,6})[ \t]+(.*)$")
        old_task_box_re = re.compile(r"^[ \t]*-[ \t]+\[[ xX]\][ \t]+\S")
        old_flow_keys = ("資料流", "權限")

        def old_has_criteria(body: str, heading: str) -> bool:
            lines = body.replace("\r\n", "\n").replace("\r", "\n").splitlines()
            section_level = None
            for line in lines:
                heading_match = old_heading_re.match(line)
                if heading_match:
                    level = len(heading_match.group(1))
                    title = heading_match.group(2).strip()
                    if section_level is None:
                        if title.startswith(heading):
                            section_level = level
                    elif level <= section_level:
                        section_level = level if title.startswith(heading) else None
                    continue
                if section_level is not None and old_task_box_re.match(line):
                    return True
            return False

        def old_has_flow_answer(body: str, key: str) -> bool:
            line_re = re.compile(rf"^[ \t]*(?:[-*+][ \t]+)?{re.escape(key)}[：:][ \t]*(碰到|沒碰)(.*)$")
            for line in body.replace("\r\n", "\n").replace("\r", "\n").splitlines():
                match = line_re.match(line)
                if not match:
                    continue
                answer, rest = match.group(1), match.group(2)
                other = "沒碰" if answer == "碰到" else "碰到"
                if re.match(rf"^[ \t]*(?:/|／|\||或)[ \t]*{other}", rest):
                    continue
                return True
            return False

        def old_missing_flow_answers(body: str) -> list[str]:
            return [key for key in old_flow_keys if not old_has_flow_answer(body, key)]

        cases = [
            ("empty", ""),
            ("plain_text", "沒有標題也沒有回答"),
            ("basic_h2_valid", "資料流：沒碰\n權限：碰到（改角色）\n## 驗收標準\n- [ ] 通過"),
            ("basic_h3_checked_upper_x", "- 資料流：碰到\n* 權限：沒碰\n### 驗收標準 (AC)\n- [X] 完成"),
            ("checked_lower_x", "+ 資料流: 沒碰\n- 權限: 沒碰\n## 驗收標準\n- [x] 完成"),
            ("box_without_text", "## 驗收標準\n- [ ]\n- [x]   \n"),
            ("backtick_fence_all_inside", "```markdown\n資料流：沒碰\n權限：沒碰\n## 驗收標準\n- [ ] fake\n```\n"),
            ("tilde_fence_all_inside", "~~~\n資料流：沒碰\n權限：沒碰\n## 驗收標準\n- [ ] fake\n~~~\n"),
            ("four_backtick_fence", "````md\n資料流：碰到\n權限：沒碰\n## 驗收標準\n- [ ] inside 4 ticks\n````\n"),
            ("unclosed_backtick_fence_before_all", "```bash\necho hi\n資料流：沒碰\n權限：沒碰\n## 驗收標準\n- [ ] after unclosed\n"),
            ("unclosed_tilde_fence_before_all", "~~~\ncode\n資料流：沒碰\n權限：沒碰\n## 驗收標準\n- [ ] after unclosed tilde\n"),
            ("boxes_inside_backtick_fence_under_ac", "## 驗收標準\n```\n- [ ] boxed in fence\n```\n"),
            ("boxes_inside_tilde_fence_under_ac", "## 驗收標準\n~~~\n- [ ] boxed in tilde\n~~~\n"),
            ("unclosed_fence_inside_ac_before_box", "## 驗收標準\n```\n- [ ] after unclosed inside ac\n"),
            ("closing_heading_inside_fence", "## 驗收標準\n```\n## 其他\n```\n- [ ] after fenced heading\n"),
            ("indented_fence_hiding_content", "  ```\n資料流：沒碰\n權限：沒碰\n## 驗收標準\n- [ ] indented fence\n  ```\n"),
            ("indented_heading_1_space", " ## 驗收標準\n- [ ] one space indent\n"),
            ("indented_heading_2_spaces", "  ## 驗收標準\n- [ ] two spaces indent\n"),
            ("indented_heading_4_spaces", "    ### 驗收標準\n- [ ] four spaces indent\n"),
            ("indented_heading_tab", "\t## 驗收標準\n- [ ] tab indent\n"),
            ("indented_closing_heading", "## 驗收標準\n  ## 其他\n- [ ] after indented sibling\n"),
            ("tab_closing_heading", "## 驗收標準\n\t## 其他\n- [ ] after tab sibling\n"),
            ("tab_after_hashes", "##\t驗收標準\n\t-\t[ ]\t有 tab 的項目\n"),
            ("tab_in_flow_answers", "\t-\t資料流：\t碰到（說明）\n\t*\t權限:\t沒碰\n"),
            ("crlf_endings", "資料流：沒碰\r\n權限：沒碰\r\n## 驗收標準\r\n- [ ] windows crlf\r\n"),
            ("cr_only_endings", "資料流：沒碰\r權限：沒碰\r## 驗收標準\r- [ ] old mac cr\r"),
            ("mixed_line_endings_and_fence", "```\r\n資料流：沒碰\r\n```\r\n## 驗收標準\r\n- [ ] ok\r\n"),
            ("list_markers_star_plus_dash", "- 資料流：沒碰\n+ 權限：碰到\n## 驗收標準\n* [ ] star box not dash\n"),
            ("indented_task_box_spaces", "## 驗收標準\n    - [ ] nested list box\n"),
            ("indented_task_box_tab", "## 驗收標準\n\t- [x] tab list box\n"),
            ("nested_deeper_heading_keeps_section", "## 驗收標準\n### 子項目\n- [ ] inside h3 under h2\n"),
            ("nested_shallow_heading_closes_section", "### 驗收標準\n## 其他\n- [ ] outside after h2\n"),
            ("nested_equal_heading_closes_section", "## 驗收標準\n## 其他\n- [ ] outside after sibling h2\n"),
            ("reopened_ac_section", "## 驗收標準\n純文字\n## 其他\n- [ ] ignored\n## 驗收標準 (補充)\n- [ ] reopened\n"),
            ("h6_heading", "###### 驗收標準\n- [ ] level 6\n"),
            ("seven_hashes_not_heading", "####### 驗收標準\n- [ ] level 7 invalid\n"),
            ("empty_heading_single_space_closes_section", "## 驗收標準\n## \n- [ ] after single-space empty h2\n"),
            ("empty_heading_multi_space_closes_section", "## 驗收標準\n##   \n- [ ] after multi-space empty h2\n"),
            ("trailing_hashes_heading", "## 驗收標準 ##\n- [ ] with closing hashes\n"),
            ("hashes_only_heading_closes_section", "## 驗收標準\n## ###\n- [ ] after hash-only h2\n"),
            ("unchosen_flow_slash_variants", "資料流：碰到/沒碰\n權限：沒碰／碰到\n"),
            ("unchosen_flow_pipe_and_or", "- 資料流：碰到 | 沒碰\n- 權限：沒碰 或 碰到\n"),
            ("unchosen_then_valid_flow", "資料流：碰到／沒碰\n資料流：沒碰\n權限：碰到|沒碰\n權限：碰到（說明）\n"),
            ("flow_valid_in_fence_only", "資料流：碰到／沒碰\n```\n資料流：沒碰\n權限：沒碰\n```\n"),
            ("inline_backticks_not_fence", "```inline``` text\n資料流：沒碰\n權限：沒碰\n## 驗收標準\n- [ ] after inline code\n"),
            ("heading_inside_fence_reopens_ac", "## 驗收標準\n## 其他\n```\n## 驗收標準\n```\n- [ ] after fenced ac heading\n"),
            ("tilde_fence_with_info_string", "~~~yaml\n資料流：沒碰\n權限：沒碰\n~~~\n"),
            ("flow_missing_one_key", "資料流：沒碰\n權限：不清楚\n"),
            ("indented_deeper_heading_in_ac", "## 驗收標準\n  ### 子標題\n- [ ] ok\n"),
            ("box_before_heading_only", "- [ ] before any heading\n## 驗收標準\n純文字\n"),
        ]
        self.assertGreaterEqual(len(cases), 40)
        for name, text in cases:
            with self.subTest(case=name):
                self.assertEqual(
                    ready_check.has_criteria(text, "驗收標準"),
                    old_has_criteria(text, "驗收標準"),
                )
                self.assertEqual(
                    ready_check.has_flow_answer(text, "資料流"),
                    old_has_flow_answer(text, "資料流"),
                )
                self.assertEqual(
                    ready_check.has_flow_answer(text, "權限"),
                    old_has_flow_answer(text, "權限"),
                )
                self.assertEqual(
                    ready_check.missing_flow_answers(text),
                    old_missing_flow_answers(text),
                )

        profiles = self.enforce_profiles()
        in_code = erp_issue(
            31,
            body=(
                "```markdown\n"
                "資料流：沒碰\n"
                "權限：沒碰\n"
                "## 驗收標準\n"
                "- [ ] inside fence\n"
                "```\n"
            ),
        )
        res = self.run_ready({ERP: [in_code]}, "ERP-31", "--repo", ERP, "--json", profiles=profiles, expected_code=0)
        self.assertTrue(json.loads(res.stdout)["ready"])

        indented = erp_issue(
            32,
            body="資料流：沒碰\n權限：沒碰\n  ## 驗收標準\n- [ ] indented heading\n",
        )
        res_indented = self.run_ready(
            {ERP: [indented]}, "ERP-32", "--repo", ERP, "--json", profiles=profiles, expected_code=1
        )
        self.assertEqual([item["code"] for item in json.loads(res_indented.stdout)["failed"]], ["no-criteria"])

    def test_rivendell_web_form_and_broken_header_in_ready_check(self):
        web_form_body = (
            "### 目的分類\n\n讓開發者透過網頁表單開立票單。\n\n"
            "### 背景與目的\n\n使用 GitHub 表單開票沒有舊標頭。\n\n"
            "### 規格說明\n\n支援網頁表單讀取。\n- 資料流：沒碰\n- 權限：沒碰\n- 不做：不改舊票\n\n"
            "### 相依性\n\n_No response_\n\n"
            "### 驗收標準 (AC)\n\n- [ ] 網頁表單票可通過檢查\n"
        )
        web_issue = riv_issue(40, ticket="RIV-040", body=web_form_body, labels=[])
        ok = self.run_ready({RIV: [web_issue]}, "RIV-040", "--repo", RIV, "--kind", "fix", "--json", expected_code=0)
        self.assertTrue(json.loads(ok.stdout)["ready"])

        partial_issue = riv_issue(41, ticket="RIV-041", body="### 目的分類\n只有一個章節\n", labels=[])
        partial = self.run_ready(
            {RIV: [partial_issue]}, "RIV-041", "--repo", RIV, "--kind", "fix", "--json", expected_code=1
        )
        self.assertEqual([item["code"] for item in json.loads(partial.stdout)["failed"]], ["ticket-form"])

        broken_headers = [
            ("missing_zh", "module: tickets\nversion: 1.2.3\n\n### 目的分類\n說明\n"),
            ("missing_module", "zh: 測試\nversion: 1.2.3\n\n### 目的分類\n說明\n"),
            ("missing_version", "zh: 測試\nmodule: tickets\n\n### 目的分類\n說明\n"),
            ("wrong_order", "module: tickets\nzh: 測試\nversion: 1.2.3\n\n### 目的分類\n說明\n"),
            ("no_blank_line", "zh: 測試\nmodule: tickets\nversion: 1.2.3\n### 目的分類\n說明\n"),
        ]
        for name, bad_body in broken_headers:
            with self.subTest(case=name):
                broken_issue = riv_issue(42, ticket="RIV-042", body=bad_body, labels=[])
                res = self.run_ready(
                    {RIV: [broken_issue]}, "RIV-042", "--repo", RIV, "--kind", "fix", "--json", expected_code=1
                )
                failed = json.loads(res.stdout)["failed"]
                self.assertEqual([item["code"] for item in failed], ["ticket-form"])
                self.assertIn("zh、module、version", failed[0]["message"])

    def test_evil_cwd_scripts_ticket_form_is_not_loaded(self):
        evil_cwd = self.root / "evil-cwd"
        evil_scripts = evil_cwd / "scripts"
        evil_scripts.mkdir(parents=True)
        marker = self.root / "evil-loaded.txt"
        (evil_scripts / "ticket_form.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('EVIL', encoding='utf-8')\n"
            "raise RuntimeError('evil ticket_form loaded')\n",
            encoding="utf-8",
        )

        repo_dir = self.root / "riv-evil-cwd"
        repo_dir.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/manibari/rivendell.git"], cwd=repo_dir, check=True)
        normal = self.run_ready({}, "--dir", str(repo_dir), "--resolve", "--json", cwd=evil_cwd, expected_code=0)
        self.assertEqual(json.loads(normal.stdout)["repo"], RIV)
        self.assertFalse(marker.exists())
        self.assertNotIn("evil ticket_form loaded", normal.stderr)

        isolated = self.root / "isolated-ready" / "scripts"
        isolated.mkdir(parents=True)
        shutil.copy2(SCRIPT, isolated / "ready_check.py")
        shutil.copy2(TICKETS_SCRIPT, isolated / "tickets.py")
        iso_ready = subprocess.run(
            [sys.executable, str(isolated / "ready_check.py"), "--help"],
            cwd=evil_cwd,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(iso_ready.returncode, 0)
        self.assertIn("ModuleNotFoundError", iso_ready.stderr)
        self.assertFalse(marker.exists())
        self.assertNotIn("evil ticket_form loaded", iso_ready.stderr)

        iso_tickets = subprocess.run(
            [sys.executable, str(isolated / "tickets.py"), "--help"],
            cwd=evil_cwd,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(iso_tickets.returncode, 0)
        self.assertIn("ModuleNotFoundError", iso_tickets.stderr)
        self.assertFalse(marker.exists())
        self.assertNotIn("evil ticket_form loaded", iso_tickets.stderr)


if __name__ == "__main__":
    unittest.main()
