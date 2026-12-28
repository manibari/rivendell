"""Check direct commands and trust against a local Git checkout."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from console import trust, talk_store

AGENT = ".claude/agents/drafter.md"
LOCAL = ".claude/settings.local.json"
SETTINGS = ".claude/settings.json"


class TrustTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        env = patch.dict(os.environ, HOME=str(home), GIT_CONFIG_NOSYSTEM="1")
        env.start()
        self.addCleanup(env.stop)
        self.root = home / "checkout"
        self.root.mkdir()
        (home / ".claude").mkdir()
        (home / ".claude/projects.json").write_text(json.dumps({"app": {"repo": str(self.root)}}))
        self.write(".sk/court.json", {"repo": "org/app"})
        self.write(AGENT, "agent")
        self.write("start.sh", "exit 0")
        self.hooks("bash start.sh")
        self.write(".mcp.json", {"mcpServers": {"local": {"command": "node", "args": ["x.mjs"]}}})
        self.write("x.mjs", "")
        self.git("init", "-q", "-b", "stable")
        self.git("add", ".")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "initial")
        self.git("remote", "add", "origin", "git@github.com:org/app.git")
        self.git("update-ref", "refs/remotes/origin/stable", "HEAD")
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/stable")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, timeout=10)

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data))

    def hooks(self, *commands):
        self.write(SETTINGS, {"hooks": {"PreToolUse": [{"matcher": "Read", "hooks": [
            {"type": "command", "command": cmd} for cmd in commands]}]}})

    def approve(self):
        trust.approve("app", trust.fingerprint(self.root), "owner")
        self.assertEqual(trust.may_start("app"), (True, ""))

    def test_direct_files(self):
        paths = ["dir/x", "a.sh", "b.py", "c.mjs", "d", "e", "f", "g"]
        for path in paths:
            self.write(path, "first")
        commands = ["cd dir && ./x", "bash a.sh", "python3 b.py", "node c.mjs",
                    "./d", str(self.root / "e"), "$CLAUDE_PROJECT_DIR/f",
                    '"${CLAUDE_PROJECT_DIR}"/g']
        self.hooks(*commands)
        review = trust.inspect(self.root)
        self.assertFalse(review["unresolved"])
        self.assertEqual([h["command"] for h in review["hooks"]], commands)
        for hook in review["hooks"]:
            self.assertEqual((hook["event"], hook["matcher"]), ("PreToolUse", "Read"))
        self.assertEqual(review["agent"], AGENT)
        self.assertEqual(review["servers"][0]["args"], ["x.mjs"])
        for path in paths + ["x.mjs"]:
            self.assertIn(path, review["files"])
            before = trust.fingerprint(self.root)
            self.write(path, "second")
            self.assertNotEqual(before, trust.fingerprint(self.root))

    def test_external_interpreter_and_bad_settings(self):
        self.hooks("/bin/bash start.sh")
        self.approve()
        self.write("start.sh", "exit 1")
        self.assertFalse(trust.may_start("app")[0])
        for bad in ('{"hooks":{"Read":{}}}', '{"x":NaN}', '{"hooks":{},"hooks":{}}'):
            self.write(LOCAL, bad)
            self.assertEqual(trust.may_start("app"), (False, "專案設定的 JSON 格式錯誤"))

    def test_changes(self):
        self.assertIn("尚未核准", trust.may_start("app")[1])
        self.approve()
        for path, data in [("start.sh", "exit 1"), ("x.mjs", "updated"), (".mcp.json", {}), (LOCAL, {}),
                           (AGENT, "updated"), (SETTINGS, {})]:
            old = trust.fingerprint(self.root)
            self.write(path, data)
            allowed, reason = trust.may_start("app")
            self.assertFalse(allowed)
            self.assertIn("變更", reason)
            with self.assertRaises(trust.Refused):
                trust.approve("app", old, "owner")
            self.approve()
        (self.root / LOCAL).unlink()
        self.assertFalse(trust.may_start("app")[0])
        self.approve()
        (self.root / AGENT).rename(self.root / "other.md")
        self.assertFalse(trust.may_start("app")[0])

    def test_restart_and_revoke(self):
        self.approve()
        subprocess.run([sys.executable, "-c", """
from console import trust
assert trust.may_start('app') == (True, '')
trust.revoke('app')
"""], cwd=Path(__file__).resolve().parents[1], check=True)
        self.assertFalse(trust.may_start("app")[0])
        self.assertFalse(trust.may_start("missing")[0])
        with self.assertRaises(trust.Refused):
            trust.approve("missing", trust.fingerprint(self.root), "owner")

    def test_unresolved(self):
        outside = self.root.parent / "outside"
        outside.write_text("outside")
        (self.root / "link").symlink_to(outside)
        for cmd in ("$(echo x)", "eval x", "./link", "python3 missing.py", "bash -c x"):
            self.hooks(cmd)
            review = trust.inspect(self.root)
            self.assertTrue(review["unresolved"][0]["reason"])
            with self.assertRaises(trust.Refused):
                trust.approve("app", review["fingerprint"], "owner")
            self.assertFalse(trust.may_start("app")[0])

    def test_errors(self):
        self.approve()
        (self.root / "start.sh").chmod(0)
        self.assertEqual(trust.may_start("app"), (False, "無法讀取專案檔案"))
        (self.root / "start.sh").chmod(0o600)
        self.write(LOCAL, "{")
        self.assertEqual(trust.may_start("app"), (False, "專案設定的 JSON 格式錯誤"))
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 5)):
            self.assertFalse(trust.may_start("app")[0])

    def test_private_values(self):
        secret = "hidden-value"
        url = f"https://{secret}@example.invalid/service?q={secret}"
        self.write(LOCAL, {"env": {"LOCAL": secret}, "mcpServers": {
            "remote": {"url": url, "env": {"VALUE": secret}, "headers": {"Auth": secret}}}})
        review = trust.inspect(self.root)
        self.assertEqual(review["env"], ["LOCAL", "VALUE"])
        self.assertEqual(review["headers"], ["Auth"])
        self.assertEqual(review["servers"][0]["url"], "https://example.invalid/service")
        self.assertNotIn(secret, repr(review))
        files = set(self.root.rglob("*"))
        self.approve()
        self.assertEqual(talk_store.database_path().stat().st_mode & 0o777, 0o600)
        self.assertEqual(files, set(self.root.rglob("*")))
        self.write(LOCAL, "{" + secret)
        with self.assertRaises(trust.Refused) as exc:
            trust.approve("app", review["fingerprint"], "owner")
        self.assertNotIn(secret, repr(exc.exception) + repr(trust.may_start("app")))
        self.assertNotIn(secret.encode(), talk_store.database_path().read_bytes())

    def test_folder(self):
        self.assertEqual(trust.start_folder("app"), self.root)
        self.approve()
        other = self.root.parent / "linked"
        self.git("worktree", "add", "-q", "-b", "topic", str(other))
        for path in (other, self.root.parent):
            with self.assertRaises(trust.Refused):
                trust.start_folder("app", read_project=lambda p: talk_store.Project(p, "org/app", path))
        self.git("checkout", "-qb", "draft")
        self.assertIn("draft", trust.may_start("app")[1])
        with self.assertRaisesRegex(trust.Refused, "stable"):
            trust.start_folder("app")
        self.git("checkout", "-q", "stable")
        self.git("remote", "set-url", "origin", "https://github.com/other/app.git")
        with self.assertRaisesRegex(trust.Refused, "來源"):
            trust.start_folder("app")
        self.assertFalse(trust.may_start("app")[0])

    def test_normal_project(self):
        self.write("skills/x.sh", "exit 0")
        self.hooks('bash "$CLAUDE_PROJECT_DIR"/skills/x.sh', '"$CLAUDE_PROJECT_DIR"/skills/x.sh')
        self.write(AGENT, "---\nname: drafter\nskills:\n  - x\n---\nhooks: example")
        review = trust.inspect(self.root)
        self.assertEqual(review["unresolved"], [])
        self.assertEqual(len(review["hooks"]), 2)
        self.assertIn("skills/x.sh", review["files"])

    def test_settings_commands(self):
        for key in ("statusLine.command", "subagentStatusLine.command", "fileSuggestion.command",
                    "apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh",
                    "otelHeadersHelper"):
            with self.subTest(key=key):
                command = "bash helper.sh"
                name, _, field = key.partition(".")
                self.write(LOCAL, {name: {field: command} if field else command})
                self.write("helper.sh", "first")
                review = trust.inspect(self.root)
                self.assertFalse(review["unresolved"])
                self.assertEqual(review["commands"], [dict(file=LOCAL, key=key, command=command)])
                self.assertIn("helper.sh", review["files"])
                self.write("helper.sh", "second")
                self.assertNotEqual(review["fingerprint"], trust.fingerprint(self.root))
                (self.root / "helper.sh").unlink()
                self.assertTrue(trust.inspect(self.root)["unresolved"])

    def test_agent_blocks_approval(self):
        for header in ("hooks: {}", "mcpServers: []", '"hooks": {}', "'mcpServers': []",
                       "name:\tx", "{hooks: {}}", "skills: [x]", "name: x\nname: y"):
            with self.subTest(header=header):
                self.write(AGENT, f"---\n{header}\n---\n")
                self.assertEqual(trust.inspect(self.root)["unresolved"], [
                    dict(file=AGENT, reason="總管設定檔裡有 hook 或 MCP，請移到專案設定")])
        self.write(AGENT, "---\nname: x")
        self.assertTrue(trust.inspect(self.root)["unresolved"])

    def test_project_documents(self):
        for name in (".claude/skills/x/SKILL.md", ".claude/commands/x.md",
                     ".claude/commands/group/sub/x.md"):
            with self.subTest(name=name):
                before = trust.fingerprint(self.root)
                self.write(name, "plain")
                plain = trust.inspect(self.root)
                self.assertIn(name, plain["files"])
                self.assertNotEqual(before, plain["fingerprint"])
                self.write(name, "---\nhooks:\n  Start:\n    command: run\n---\nnow !`run`")
                review = trust.inspect(self.root)
                self.assertFalse(review["unresolved"])
                self.assertNotEqual(plain["fingerprint"], review["fingerprint"])
                rows = [r["command"] for r in review["commands"] if r["file"] == name]
                self.assertEqual(rows, ["hooks:\n  Start:\n    command: run", "now !`run`"])

    def test_skill_link(self):
        folder = self.root / ".claude/skills"
        folder.mkdir()
        self.write("inside/SKILL.md", "text")
        (folder / "local").symlink_to(self.root / "inside")
        self.assertIn(".claude/skills/local/SKILL.md", trust.inspect(self.root)["files"])
        (folder / "external").symlink_to(self.root.parent)
        self.assertEqual(trust.inspect(self.root)["unresolved"][0]["file"], ".claude/skills/external")

    def test_plugins(self):
        for key in ("enabledPlugins", "extraKnownMarketplaces"):
            for value in (True, [], ["x"], {"source": {"source": "github"}}):
                with self.subTest(key=key, value=value):
                    self.write(LOCAL, {key: {"x": value}})
                    self.assertEqual(trust.inspect(self.root)["unresolved"], [
                        dict(file=LOCAL, reason="專案設定會載入外掛，無法檢查")])
            for value in ({}, False, {"x": False}):
                self.write(LOCAL, {key: value})
                self.assertFalse(trust.inspect(self.root)["unresolved"])

    def test_environment(self):
        for key in ("PATH", "NODE_OPTIONS", "BASH_ENV", "ENV", "ZDOTDIR", "PYTHONSTARTUP",
                    "PYTHONPATH", "LD_PRELOAD", "DYLD_TEST"):
            item = dict(command="run", env={key: "hidden-value"})
            for obj in ({"env": item["env"]}, {"hooks": {"Start": [{"hooks": [item]}]}},
                        {"mcpServers": {"x": item}}):
                with self.subTest(key=key, location=next(iter(obj))):
                    self.write(LOCAL, obj)
                    review = trust.inspect(self.root)
                    self.assertEqual(review["unresolved"], [
                        dict(file=LOCAL, reason="專案設定會改變執行環境：" + key)])
                    self.assertNotIn("hidden-value", repr(review))
