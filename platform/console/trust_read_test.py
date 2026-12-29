"""Check display masking across command sources."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from console import trust, trust_read


class DisplayTest(unittest.TestCase):
    def test_names(self):
        for part in ("token", "key", "secret", "password", "passwd", "auth", "credential"):
            name = "MY_" + part.upper() + "_VALUE"
            with self.subTest(name=name):
                self.assertEqual(trust_read.masked(f"run {name}=hidden"), f"run {name}=***")

    def test_prefixes(self):
        for prefix in ("sk-", "ghp_", "gho_", "github_pat_", "xox", "AKIA", "eyJ"):
            with self.subTest(prefix=prefix):
                self.assertEqual(trust_read.masked("run " + prefix + "fake"), "run ***")

    def test_flags(self):
        for value, expected in (("--api-key hidden", "--api-key ***"),
                                ("--token=hidden", "--token=***"),
                                ('-H "Authorization: Bearer hidden"', '-H "Authorization: Bearer ***"')):
            with self.subTest(expected=expected):
                self.assertEqual(trust_read.masked("run " + value), "run " + expected)

    def test_display_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / ".claude"
            (folder / "agents").mkdir(parents=True)
            (folder / "agents/drafter.md").write_text("text")
            (folder / "commands").mkdir()
            (folder / "commands/run.md").write_text("!`run --token=hidden`")
            settings = folder / "settings.json"
            args = ["--api-key", "hidden", "--token=hidden", "-H",
                    "Authorization: Bearer hidden", "MY_AUTH_ID=hidden", "gho_hidden"]
            obj = {"mcpServers": {"x": dict(command="run", args=args)},
                   "hooks": {"Start": [{"hooks": [dict(command="run --token", args=["hidden"])]}]},
                   "apiKeyHelper": "run --api-key hidden"}
            settings.write_text(json.dumps(obj))
            review = trust.inspect(root)
            self.assertNotIn("hidden", repr(review))
            self.assertEqual(review["commands"][0]["command"], "!`run --token=***`")
            self.assertEqual(review["hooks"][0]["args"], ["***"])
            self.assertEqual(review["servers"][0]["args"], [
                "--api-key", "***", "--token=***", "-H", "Authorization: Bearer ***",
                "MY_AUTH_ID=***", "***"])
            args[1] = "changed"
            settings.write_text(json.dumps(obj))
            changed = trust.inspect(root)
            self.assertNotEqual(review.pop("fingerprint"), changed.pop("fingerprint"))
            self.assertEqual(review, changed)
