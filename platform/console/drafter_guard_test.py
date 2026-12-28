import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from console import drafter, drafter_guard as guard


class GuardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "project"
        self.root.mkdir()
        self.session = str(uuid.uuid4())
        env = patch.dict(os.environ, HOME=temp.name, DRAFTER_FOLDER=str(self.root),
                         DRAFTER_REPO="team/app", DRAFTER_SESSION_ID=self.session)
        env.start()
        self.addCleanup(env.stop)
        self.file = guard.state_dir() / (self.session + ".json")
        (self.root / "src").mkdir()
        (self.root / "src/main.py").touch()
        for name in [".env", ".env.local", ".ENV", "a.pem", "x.key", "id_rsa",
                     "credentials.json", ".netrc", ".git/config"]:
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.touch()
        (self.root / "etc").symlink_to("/etc")
        (self.root / "alias").symlink_to(".env")
        (self.root / "ok").symlink_to("src/main.py")

    def event(self, tool="Bash", name="PreToolUse", **data):
        return json.dumps(dict(hook_event_name=name, session_id=self.session, cwd=str(self.root),
                               tool_name=tool, tool_input=data)).encode()

    def table(self):
        for args in ("list", "view 88", "view 1 -R team/app", "list -R team/app",
                     "-R team/app view 2", "-R team/app list"):
            yield self.event(command="gh issue " + args), "allow"
        for verb in ("git log", "git show"):
            for args in ("", " --oneline", " --stat", " --name-only", " HEAD",
                         " --no-patch", " -n 4", " -1", " --no-color", " 'HEAD~1'",
                         " abcdef0", " --max-count=4", " --no-ext-diff", " -p"):
                yield self.event(command=verb + args), "allow"
        for path in ("src/main.py", str(self.root / "src/main.py"), "ok"):
            yield self.event("Read", file_path=path), "allow"
            yield self.event(command="git grep main -- src/main.py"), "allow"
        for pattern in ("*.py", "**/*.py", "main.py"):
            yield self.event(command=f"git ls-files -- 'src/{pattern}'"), "allow"
            yield self.event(command=f"git grep def -- 'src/{pattern}'"), "allow"
        for command in [
            "gh issue view 88 --json number,title,state,author,labels,createdAt,body,comments",
            "gh issue view 88 --comments --repo team/app", "gh issue view 88 --json=body",
            "gh issue list --state open --limit 1", "gh issue list --state=closed --limit=999",
            "gh issue list --state all --label 'two words' --search \"修正\" --json number,title",
            "gh issue list --label='a b' --search='x y' --json=number --repo=team/app",
            "gh issue list -R=team/app", "gh issue --repo team/app view 88",
            r"""git grep -nE '#88\b|RIV-088' -- '*.md' '*.py' | head -30""",
            "git grep -n -i -w -l -c -I -E -F x", "git grep -niwIcF x -- src",
            "git grep -e '-x' -- .", "git grep -ne 'x y'",
            "git grep -A 0 -B 99 -C 2 x | head -n 999",
            "git grep --heading --break x", "git grep --count x",
            "git grep --files-with-matches x", "git grep --name-only x",
            "git grep '$(id) ; ! `x` $HOME' -- '*.py'", 'git grep "a|b" | head -1',
            "git ls-files", "git ls-files -- src 'a b' '*.md' | head -999",
            'git ls-files "*ticket*" ".github/*" "bin/sk"', "git ls-files -- 'a/*'",
            "git show HEAD:src/main.py", "git show main:README.md",
            "git show abcdef0:src/main.py", "git show HEAD -- src",
            "git log -- src 'a b'", "git log --since=2026-01-01 --until 2026-12-25",
            "git log --since 2026-01-01 --until=2026-12-25",
            "git log --grep 'two words' --author=\"A B\"",
            "git log --author 'A B' --grep='a|b'", "git log --format='%h - %s: %ad, 1'",
            "git status --short", "git branch --show-current",
        ]:
            yield self.event(command=command), "allow"
        for command in [
            "git grep -O", "git grep --open-files-in-pager=sh x", "git grep --no-index x /etc",
            "git grep -f /etc/passwd", "git grep -nO x", "git grep -rnE x", "git grep -e",
            "git grep --open-files-in-pager sh x", "git grep --untracked x",
            "git grep --no-exclude-standard x", "git grep --ext-grep x", "git grep --textconv x",
            "git grep --recurse-submodules x", "git grep -A 100 x", "git grep -C -1 x",
            "git grep -B=1 x", "git grep -e x y", "git grep x y", "git grep '-x'",
            "git grep x | head -5; ssh x", "git grep x | tee x", "git grep x | head -0",
            "git log | head -1000", "git log | head -n 0", "git log | head -5 x",
            "git log | head -n 1 | head -5", "git log || head -2",
            r"""git grep -nE "#88\b|RIV-088" -- '*.md' '*.py' | head -30""",
            'git grep "$(id)"', "git grep 'a'$(id)", """git grep 'a'"$HOME" """,
            "git grep 'a", 'git grep "a', "git grep 'a\nb'", 'git grep "a\nb"',
            'git grep "`id`"', 'git grep "!"', "git grep ~", "git grep =ls", "git grep *",
            "git grep ?", "git grep [x]", "git grep {a,b}", "git grep ^x", "git grep #x",
            "git log --format='%x00' --output=x", "git log --format='%s.'",
            "git log --since yesterday", "git log --until=1", "git log --author x",
            "git log --grep=x", "git show main:../x", "git show HEAD:.env", "git show x:file",
            "git show HEAD:/etc", "git ls-files --others", "git ls-files -z -- x",
            "git ls-files -o", "git ls-files 'x' --others", "git ls-files ':(top)x'",
            "git ls-files '../x'", "git ls-files '.env'", "git ls-files *.md",
            "git ls-files x -- y", "git ls-files x '-o'",
            "git status", "git branch -D main",
            "gh issue list --search x -R other/repo", "gh issue view 88 -R team/app -R other/repo",
            "gh issue view 88 -R manibari/rivendell -R other/repo",
            "gh issue view 88 --repo=other/repo", "gh issue list -R=other/repo",
            "gh issue list --repo team/app --repo=other/repo", "gh issue list --state=done",
            "gh issue list --limit 0", "gh issue list --limit=1000", "gh issue view 88 --search=x",
            "gh issue list --search a,b", "gh issue list --label", "gh issue list --search=", "gh issue list --json a,,b",
            "gh issue list --json=1", "gh issue view 88 --comments=true",
            "gh issue list --jq x", "gh issue view 88 --jq=x", "gh issue list --template=x",
            "gh issue view 88 --template x", "gh issue list --web=true",
        ]:
            yield self.event(command=command), "ask"
        for verb in ("log", "show", "grep x", "ls-files"):
            for path in ("../x", "/etc", "':(glob)*'", ".env"):
                yield self.event(command=f"git {verb} -- {path}"), "ask"
        for cmd in [
            "ssh host", "scp a b", "nc host", "find .", "sk tickets plan", "gh issue edit 1",
            "gh issue view 1 -R other/repo", "gh issue list -R other/repo",
            "gh issue view 0", "gh issue view 1 --web", "gh issue list --web",
            "gh issue view https://example.org", "gh issue view 1 -R team/app -R team/app",
            "git show --output=x", "git log --output x", "git show --ext-diff",
            "git log --textconv", "git -c core.pager=cat log", "git log -c",
            "git --exec-path show", "git log --git-dir=x", "git log --work-tree=x",
            "git -C x show", "git log --format=%x00 > x", "git show HEAD:.env",
            "git log && git show", "git log;ssh host", "git log | cat", "git log\nfind .",
            'git log "', "git", "git log -n", "git log --help", "git log " + " " * 70000,
        ]:
            yield self.event(command=cmd), "ask"
        for sign in ";&|<>$`(){}\n\\":
            yield self.event(command="git log" + sign), "ask"
        for path in (".env", ".env.local", ".ENV", "a.pem", "x.key", "id_rsa", "credentials.json",
                     ".netrc", ".git/config", "alias", "etc/hosts", "/etc/hosts", "../", ""):
            for tool in ("Read", "Grep", "Glob"):
                data = {"file_path": path} if tool == "Read" else {"path": path, "pattern": "*"}
                yield self.event(tool, **data), "ask"
        for value in ("../*", "/etc/*", "x/../../*", "~/file", "{foo,../bar}", ""):
            for tool in ("Glob", "Grep"):
                yield self.event(tool, path="src", pattern=value), "ask"
            yield self.event("Grep", path="src", pattern="abc", glob=value), "ask"
        for tool in ("mcp__app__read", "Write", "Edit", "WebFetch", "Task", "Unknown"):
            yield self.event(tool, command="git log"), "ask"
        for raw in (b"!", b"{}", b"[]", b'{"a":1,"a":2}', self.event(), self.event("Read"),
                    self.event(name="Other"), self.event(command=None), self.event("Glob", pattern="**/*"),
                    self.event(command="git log", dangerouslyDisableSandbox=True)):
            yield raw, "ask"

    def test_table(self):
        cases = list(self.table())
        self.assertGreaterEqual(len(cases), 60)
        self.assertGreaterEqual(sum(a == "ask" for _, a in cases), len(cases) / 2)
        for i, (raw, expected) in enumerate(cases):
            with self.subTest(i=i):
                output = guard.handle(raw)["hookSpecificOutput"]
                self.assertEqual(expected, output["permissionDecision"])
                if expected == "ask":
                    self.assertRegex(output["permissionDecisionReason"], "[一-龥]")

    def test_workspace(self):
        source = self.root / "src/main.py"
        event = json.loads(self.event(command="git log"))
        with patch.dict(os.environ, DRAFTER_FOLDER=str(source)), \
                patch.object(guard, "checked", wraps=guard.checked) as checked:
            self.assertFalse(guard.allowed(dict(event, cwd=str(source))))
            checked.assert_not_called()
        with patch.dict(os.environ, DRAFTER_REPO="invalid"):
            self.assertFalse(guard.allowed(event))
        for cwd in (".", str(self.root / "src")):
            with self.subTest(cwd=cwd):
                self.assertFalse(guard.allowed(dict(event, cwd=cwd)))
        read = json.loads(self.event("Read", file_path=str(source)))
        self.assertFalse(guard.allowed(dict(read, cwd=str(source))))
        self.assertFalse(guard.allowed(dict(read, tool_input=[])))
        self.assertFalse(guard.allowed(json.loads(self.event("Read", file_path="src"))))

    def test_tool_options(self):
        for tool, base, options in [
            ("Bash", {"command": "git log"},
             dict(description=[], timeout=True, extra=False, run_in_background=True,
                  dangerouslyDisableSandbox=True)),
            ("Read", {"file_path": "src/main.py"},
             dict(offset=True, limit=True, pages=1, extra=False)),
        ]:
            for key, value in options.items():
                with self.subTest(tool=tool, option=key):
                    event = json.loads(self.event(tool, **base, **{key: value}))
                    self.assertFalse(guard.allowed(event))

    def test_shell_words(self):
        commands = set()
        attacks = set()
        for raw, decision in self.table():
            if b'"tool_name": "Bash"' not in raw:
                continue
            command = json.loads(raw)["tool_input"].get("command")
            if command:
                (commands if decision == "allow" else attacks).add(command)
        self.assertGreaterEqual(len(commands), 40)
        self.assertGreaterEqual(len(attacks - commands), 60)
        for command in sorted(commands):
            words, _, tail = guard.parse(command)
            parts = command.rsplit("|", 1) if tail else [command]
            for shell in (["/bin/sh"], ["zsh", "-f"]):
                with self.subTest(command=command, shell=shell):
                    for part, expected in zip(parts, (words, tail)):
                        script = r"printf '%s\0' " + part
                        output = subprocess.check_output([*shell, "-c", script], cwd=self.root)
                        self.assertEqual(output, b"".join(w.encode() + b"\0" for w in expected))

    def test_reasons(self):
        for raw, reason in [
            (self.event(command="git log; ssh host"), "一次有好幾個指令"),
            (self.event(command="git push"), "不在清單裡的指令：git"),
            (self.event(command="ssh host"), "不在清單裡的指令：ssh"),
            (self.event("Grep", pattern="main"), "不在清單裡的工具：Grep"),
            (self.event("Glob", pattern="*.py"), "不在清單裡的工具：Glob"),
            (self.event("a" * 50), "不在清單裡的工具：" + "a" * 30),
            (self.event(command="git show HEAD:.env"), "可能是機密檔案"),
            (self.event("Read", file_path="alias"), "可能是機密檔案"),
            (self.event("Read", file_path="etc/hosts"), "檔案在專案外面"),
            (self.event(command="git grep $HOME"), "看不懂的寫法"),
        ]:
            self.assertEqual(guard.handle(raw)["hookSpecificOutput"]["permissionDecisionReason"],
                             reason)

    def test_system_python(self):
        def cpu_seconds():
            # process_time excludes the guard subprocess.
            times = os.times()
            return time.process_time() + times.children_user + times.children_system

        env = drafter.environment()
        env.update({k: v for k, v in os.environ.items() if k.startswith("DRAFTER_")})
        for raw, expected in [(self.event(command="git log"), "allow"),
                              (self.event(command="git log; git show"), "ask"),
                              (self.event(command="git log " + " " * 70000), "ask"),
                              (self.event("Read", file_path="etc/hosts"), "ask"),
                              (b"invalid", "ask")]:
            started = cpu_seconds()
            proc = subprocess.run(["/usr/bin/python3", "-I", "-S", guard.__file__],
                                  input=raw, capture_output=True, check=True, env=env, cwd=self.root)
            self.assertLess(cpu_seconds() - started, 1.0)
            self.assertEqual(proc.stderr, b"")
            self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"],
                             expected)

    def test_states_and_privacy(self):
        for name, state in [("SessionStart", "idle"), ("UserPromptSubmit", "working"),
                            ("PreToolUse", "working"), ("PermissionRequest", "asking"),
                            ("Notification", "asking"), ("PostToolUse", "working"),
                            ("Stop", "idle"), ("SessionEnd", "ended")]:
            guard.handle(self.event(name=name, command="git log"))
            data = json.loads(self.file.read_text())
            self.assertEqual(data, dict(event=name, state=state, time=data["time"]))
            self.assertLessEqual(data["time"], time.time())
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        guard.handle(self.event(command="ssh host"))
        self.assertEqual(json.loads(self.file.read_text())["state"], "asking")

    def test_failures(self):
        raw = self.event(command="git show")
        missing = json.loads(raw)
        del missing["cwd"]
        self.assertEqual(guard.handle(json.dumps(missing)), guard.answer())
        with patch.object(guard, "allowed", side_effect=KeyboardInterrupt):
            self.assertEqual(guard.handle(raw), guard.answer())
        with patch.object(guard, "record", side_effect=OSError):
            self.assertEqual(guard.handle(raw), guard.answer(True))
            self.assertEqual(guard.handle(self.event(command="ssh host")), guard.answer())
        with patch.dict(os.environ, DRAFTER_SESSION_ID="../x"):
            self.assertEqual(guard.handle(raw), guard.answer())
