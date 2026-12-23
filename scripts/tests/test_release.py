"""Integration tests for the local release and version gate."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SOURCE / "scripts"))
from tickets_test import install_fake, issue

RELEASE_FILES = ("VERSION", "CHANGELOG.md", "TODOS.md", "docs/development/deliveries.md")
SCRIPTS = ("scripts/tickets.py", "scripts/release.py", "scripts/check_version.py", "scripts/hooks/pre-push", "scripts/install-hooks.sh")


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in SCRIPTS:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SOURCE / name, target)
        (self.root / "docs/development").mkdir(parents=True)
        (self.root / "VERSION").write_text("0.3.0\n")
        (self.root / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n\n- Pending work\n\n## 0.3.0 — Old — 2026-01-01\n")
        (self.root / "TODOS.md").write_text(
            "- [r] **RIV-001 FIRST: First ticket** — module: one; version: -; note\n"
            "- [r] **RIV-002 SECOND: Second ticket, /api/* guard** — module: two; version: -; note\n"
        )
        (self.root / "docs/development/deliveries.md").write_text("# Deliveries\n")
        self.binary, self.db = install_fake(self.root, [
            issue(11, "RIV-001 FIRST: First ticket", "one"),
            issue(12, "RIV-002 SECOND: Second ticket, /api/* guard", "two"),
        ])
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.git("add", ".")
        self.git("commit", "-qm", "RIV-001 initial")

    def run_cmd(self, *args, input=None):
        return subprocess.run(args, cwd=self.root, env={**os.environ, "SK_GH_BIN": str(self.binary)}, text=True, input=input, capture_output=True)

    def git(self, *args):
        result = self.run_cmd("git", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def release(self, *args):
        return self.run_cmd(sys.executable, "scripts/release.py", *args)

    def test_failure_after_the_tag_gives_the_recovery_command(self):
        result = subprocess.run(
            [sys.executable, "scripts/release.py", "--ticket", "RIV-001", "--kind", "fix", "--title", "Fix"],
            cwd=self.root, text=True, capture_output=True,
            env={**os.environ, "SK_GH_BIN": str(self.binary), "FAKE_FAIL_COMMENT": "1"})
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("mark-released RIV-NNN 0.3.1", result.stderr)
        self.assertNotIn("Release refused", result.stderr)
        self.assertEqual(self.git("tag", "--list", "v0.3.1"), "v0.3.1")

    def check(self, *args):
        return self.run_cmd(sys.executable, "scripts/check_version.py", *args)

    def test_feature_then_fix_and_commit_isolation(self):
        (self.root / "other.txt").write_text("staged")
        self.git("add", "other.txt")
        result = self.release("--ticket", "RIV-001", "--kind", "feature", "--title", "First release")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "VERSION").read_text(), "0.4.0\n")
        self.assertEqual(set(self.git("show", "--pretty=format:", "--name-only", "HEAD^").splitlines()), set(RELEASE_FILES) - {"TODOS.md"})
        self.assertEqual(self.git("show", "--pretty=format:", "--name-only", "HEAD"), "TODOS.md")
        self.assertEqual(self.git("log", "-1", "--format=%s"), "docs: ticket snapshot after 0.4.0")
        data = json.loads(self.db.read_text())
        self.assertIn("version: 0.4.0", data["issues"][0]["body"])
        self.assertEqual(data["issues"][0]["labels"], [{"name": "status:review"}])
        self.assertEqual(data["comments"], ["released in 0.4.0 (" + self.git("rev-parse", "--short", "HEAD^") + ")"])
        self.assertEqual(self.git("rev-parse", "v0.4.0^{}"), self.git("rev-parse", "HEAD^"))
        self.assertIn("other.txt", self.git("diff", "--cached", "--name-only"))
        self.assertIn("- RIV-001 FIRST: First ticket", (self.root / "CHANGELOG.md").read_text())
        self.assertIn("- Pending work", (self.root / "CHANGELOG.md").read_text().split("## 0.4.0", 1)[1])
        self.assertNotIn("- Pending work", (self.root / "CHANGELOG.md").read_text().split("## Unreleased", 1)[1].split("## 0.4.0", 1)[0])
        self.assertIn("version: 0.4.0", (self.root / "TODOS.md").read_text())
        block = re.search(r"```json\n(.*?)\n```", (self.root / "docs/development/deliveries.md").read_text(), re.S)
        delivery = json.loads(block.group(1))
        self.assertEqual(delivery["work_ids"], ["RIV-001"])
        self.assertEqual(delivery["release"]["previous_version"], "0.3.0")
        self.assertEqual(delivery["release"]["kind"], "minor")
        self.assertEqual(delivery["release"]["requirement_source"], "https://example.invalid/issues/11")
        self.assertEqual(delivery["sources"], ["https://example.invalid/issues/11"])
        self.assertIsNone(delivery["verified_on"])
        result = self.release("--ticket", "RIV-002", "--kind", "fix", "--title", "Second release")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "VERSION").read_text(), "0.4.1\n")
        self.assertEqual(self.git("rev-parse", "v0.4.1^{}"), self.git("rev-parse", "HEAD^"))

    def test_hash_from_note_then_subject_not_body(self):
        data = json.loads(self.db.read_text())
        data["issues"][0]["body"] = data["issues"][0]["body"].replace("note", "commit abcdef1; note")
        self.db.write_text(json.dumps(data))
        (self.root / "bin").mkdir(exist_ok=True)
        (self.root / "bin" / "x").write_text("x\n")
        self.git("add", ".")
        self.git("commit", "-qm", "feat: RIV-002 work")
        subject_hash = self.git("log", "-1", "--format=%h")
        (self.root / "bin" / "x").write_text("y\n")
        self.git("add", ".")
        self.git("commit", "-qm", "chore: other", "-m", "Body mentions RIV-002 and RIV-001.")
        result = self.release("--ticket", "RIV-001", "--ticket", "RIV-002", "--kind", "feature", "--title", "Hashes")
        self.assertEqual(result.returncode, 0, result.stderr)
        changelog = (self.root / "CHANGELOG.md").read_text()
        self.assertIn("- RIV-001 FIRST: First ticket (abcdef1)", changelog)
        self.assertIn(f"Second ticket, /api/* guard ({subject_hash})", changelog)

    def test_two_tickets_one_delivery(self):
        result = self.release("--ticket", "RIV-001", "--ticket", "RIV-002", "--kind", "feature", "--title", "Pair")
        self.assertEqual(result.returncode, 0, result.stderr)
        changelog = (self.root / "CHANGELOG.md").read_text()
        self.assertIn("- RIV-001 FIRST: First ticket", changelog)
        self.assertIn("- RIV-002 SECOND: Second ticket, /api/* guard", changelog)
        self.assertEqual((self.root / "TODOS.md").read_text().count("version: 0.4.0"), 2)
        ledger = (self.root / "docs/development/deliveries.md").read_text()
        self.assertEqual(ledger.count("```json"), 1)
        self.assertEqual(json.loads(re.search(r"```json\n(.*?)\n```", ledger, re.S).group(1))["work_ids"], ["RIV-001", "RIV-002"])

    def test_refusals_and_dry_run_leave_files_alone(self):
        before = {name: (self.root / name).read_bytes() for name in RELEASE_FILES}
        commands = [
            ("--ticket", "RIV-001", "--kind", "feature", "--title", "Dry", "--dry-run"),
            ("--ticket", "RIV-999", "--kind", "feature", "--title", "Missing"),
        ]
        for args in commands:
            result = self.release(*args)
            self.assertEqual(result.returncode, 0 if "--dry-run" in args else 1, result.stderr)
            self.assertEqual(before, {name: (self.root / name).read_bytes() for name in RELEASE_FILES})
        self.git("tag", "-a", "v0.4.0", "-m", "Existing")
        self.assertNotEqual(self.release("--ticket", "RIV-001", "--kind", "feature", "--title", "Existing").returncode, 0)
        self.assertEqual(before, {name: (self.root / name).read_bytes() for name in RELEASE_FILES})
        (self.root / "VERSION").write_text("0.3.1\n")
        self.git("add", "VERSION")
        (self.root / "VERSION").write_text("0.3.0\n")
        staged = self.release("--ticket", "RIV-001", "--kind", "feature", "--title", "Staged")
        self.assertNotEqual(staged.returncode, 0)
        self.assertEqual(before, {name: (self.root / name).read_bytes() for name in RELEASE_FILES})
        self.git("reset", "-q", "--", "VERSION")
        self.git("tag", "-d", "v0.4.0")
        data = json.loads(self.db.read_text())
        self.assertEqual(data["writes"], [])
        data["issues"][0].update(state="CLOSED", stateReason="COMPLETED")
        self.db.write_text(json.dumps(data))
        self.assertEqual(self.release("--ticket", "RIV-001", "--kind", "feature", "--title", "Closed").returncode, 1)
        self.assertEqual(before, {name: (self.root / name).read_bytes() for name in RELEASE_FILES})
        data["issues"][0].update(state="OPEN", stateReason=None)
        data["issues"][0]["body"] = data["issues"][0]["body"].replace("version: -", "version: 0.3.1")
        self.db.write_text(json.dumps(data))
        before = {name: (self.root / name).read_bytes() for name in RELEASE_FILES}
        self.assertNotEqual(self.release("--ticket", "RIV-001", "--kind", "feature", "--title", "Already").returncode, 0)
        self.assertEqual(before, {name: (self.root / name).read_bytes() for name in RELEASE_FILES})

    def test_version_checks_and_pre_push(self):
        self.assertEqual(self.check("--since-tag").returncode, 0)
        self.assertIn("No version tag", self.check("--since-tag").stderr)
        self.git("tag", "-a", "v0.3.0", "-m", "Baseline")
        (self.root / "apps").mkdir()
        (self.root / "apps/app.py").write_text("x = 1\n")
        self.git("add", "apps/app.py")
        self.git("commit", "-qm", "Product change")
        self.assertEqual(self.check("--since-tag").returncode, 1)
        self.assertEqual(self.run_cmd("bash", "scripts/hooks/pre-push", input="HEAD 123 refs/heads/main 456\n").returncode, 1)
        self.assertEqual(self.run_cmd("bash", "scripts/hooks/pre-push", input="HEAD 123 refs/heads/topic 456\n").returncode, 0)
        skipped = subprocess.run(["bash", "scripts/hooks/pre-push"], cwd=self.root, text=True,
                                 input="HEAD 123 refs/heads/main 456\n", capture_output=True,
                                 env={**os.environ, "SKIP_VERSION_GATE": "1"})
        self.assertEqual(skipped.returncode, 0)

    def test_non_product_and_metadata_checks(self):
        self.git("tag", "-a", "v0.3.0", "-m", "Baseline")
        for path in ("docs/readme.md", "skills/example/SKILL.md", "apps/notes.md"):
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("Changed\n")
        self.git("add", "docs", "skills", "apps/notes.md")
        self.git("commit", "-qm", "Documentation")
        self.assertEqual(self.check("--since-tag").returncode, 0)
        (self.root / "VERSION").write_text("0.4.0\n")
        self.assertEqual(self.check().returncode, 1)
        with (self.root / "CHANGELOG.md").open("a") as stream:
            stream.write("\n## 0.4.0 — New — 2026-01-02\n")
        self.assertEqual(self.check().returncode, 1)
        self.assertIn("deliveries.md", self.check().stderr)

    def test_installer_is_idempotent_and_respects_other_paths(self):
        first = self.run_cmd("bash", "scripts/install-hooks.sh")
        second = self.run_cmd("bash", "scripts/install-hooks.sh")
        self.assertEqual((first.returncode, second.returncode), (0, 0))
        self.assertEqual(self.git("config", "--local", "--get", "core.hooksPath"), "scripts/hooks")
        self.git("config", "--local", "core.hooksPath", "custom/hooks")
        refused = self.run_cmd("bash", "scripts/install-hooks.sh")
        self.assertEqual(refused.returncode, 1)
        self.assertEqual(self.git("config", "--local", "--get", "core.hooksPath"), "custom/hooks")


if __name__ == "__main__":
    unittest.main()
