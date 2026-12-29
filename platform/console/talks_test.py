"""Exercise identity and storage with an isolated home."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from console import talks, talk_store


class TalksTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)
        registry = {}
        for name in ("one", "two", "three"):
            repo = {"one": "org/App-a", "two": "org/app-a", "three": "org/app_a"}[name]
            path = self.home / name
            (path / ".sk").mkdir(parents=True)
            (path / ".sk/court.json").write_text(json.dumps({"repo": repo}))
            registry[name] = {"repo": str(path)}
        (self.home / ".claude").mkdir()
        (self.home / ".claude/projects.json").write_text(json.dumps(registry))

    def test_identity(self):
        def issue(repo, number):
            return dict(repo=repo, number=number, title="RIV-001", state="OPEN")

        cards = [talks.resolve(p, "12", read_issue=issue) for p in ("one", "two", "three")]
        first = cards[0]
        self.assertEqual((first.project, first.kind, first.key), ("one", "issue", 12))
        self.assertEqual(first, talks.resolve("one", 12, read_issue=lambda r, n: dict(
            number=n, title="RIV-099", state="closed", url=f"https://github.com/{r}/issues/{n}")))
        cards.append(talks.resolve("one", 13, read_issue=issue))
        cards.append(talks.new_need("one"))
        for card in cards:
            self.assertEqual(uuid.UUID(card.session_id).version, 5)
            self.assertRegex(card.tmux_name, r"^[a-z0-9-]{1,60}$")
        for field in ("session_id", "tmux_name"):
            self.assertEqual(len({getattr(c, field) for c in cards}), len(cards))

    def test_lookup(self):
        for item in (None, dict(number=2), dict(number=1, pull_request={}),
                     dict(number=1, url="https://github.com/org/App-a/pull/1"),
                     dict(number=1, repo="org/app-a"), dict(number=1, project="two"),
                     dict(number=1, repository_url="https://api.github.com/repos/org/other")):
            with self.assertRaises(talks.TalkNotFound):
                talks.resolve("one", 1, read_issue=lambda r, n: item)
        for name, key in (("missing", 1), ("one", True), ("one", "01"), ("one", -1),
                          ("one", "RIV-001"), ("one", str(uuid.uuid1()))):
            with self.assertRaises(talks.TalkNotFound):
                talks.resolve(name, key, read_issue=lambda r, n: dict(number=n))

    def test_lifecycle(self):
        for reason in ("owner", "cards_opened"):
            need = talks.new_need("one")
            self.assertEqual(need.kind, "need")
            self.assertEqual(uuid.UUID(need.key).version, 4)
            self.assertEqual(talks.resolve("one", need.key), need)
            with self.assertRaises(talks.TalkNotFound):
                talks.resolve("two", need.key)
            with self.assertRaises(talks.TalkNotFound):
                talks.close_need("two", need.key, reason)
            with self.assertRaises(ValueError):
                talks.close_need("one", need.key, "message")
            self.assertIn(need, talks.list_needs("one"))
            talks.close_need("one", need.key, reason)
            self.assertNotIn(need, talks.list_needs("one"))
            with self.assertRaises(talks.TalkNotFound):
                talks.resolve("one", need.key)
            with patch.object(uuid, "uuid4", side_effect=[uuid.UUID(need.key), uuid.uuid4()]):
                self.assertNotEqual(talks.new_need("one").key, need.key)

    def test_parallel_and_restart(self):
        code = """
from concurrent.futures import ThreadPoolExecutor
from console import talks
with ThreadPoolExecutor(10) as pool:
    for need in pool.map(talks.new_need, ['one'] * 10):
        print(need.session_id)
"""
        cwd = Path(__file__).resolve().parents[1]
        children = [subprocess.Popen([sys.executable, "-c", code], cwd=cwd,
                                     stdout=subprocess.PIPE, text=True) for _ in range(2)]
        ids = {line for child in children for line in child.communicate()[0].splitlines()}
        self.assertEqual([child.returncode for child in children], [0, 0])
        self.assertEqual(len(ids), 20)
        self.assertEqual(ids, {need.session_id for need in talks.list_needs("one")})
        path = talk_store.database_path()
        self.assertEqual(path, self.home / ".local/state/sk/console/talks.db")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list((self.home / "one").iterdir()), [self.home / "one/.sk"])
