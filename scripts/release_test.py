"""Check one branch release without external writes."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, patch

from scripts import release


class ReleaseTests(unittest.TestCase):
    def test_one_release(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, text in zip(release.FILES, ["1.2.3", "## Unreleased\n", ""]):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        ids = ["RIV-070", "RIV-071"]
        rows = [dict(id=key, status="in-progress", version="-", note="commit abc1234",
                     url=key, slug="TEST", title="Work") for key in ids]
        self.enterContext(patch.object(release, "ROOT", root))
        self.enterContext(patch("sys.argv", ["release", "--ticket", ids[0], "--ticket", ids[1],
                                             "--kind", "feature", "--title", "Together"]))
        self.enterContext(patch.object(release.tickets, "read_tickets", return_value=rows))
        self.enterContext(patch.object(release.tickets, "export"))
        mark = self.enterContext(patch.object(release.tickets, "released"))
        self.enterContext(patch.object(release.subprocess, "run")).return_value.returncode = 1
        git = self.enterContext(patch.object(release, "git", side_effect=lambda op, *a:
                                            "abc1234" if op == "rev-parse" else ""))
        self.assertEqual(release.main(), 0)
        self.assertEqual((root / "VERSION").read_text(), "1.3.0\n")
        ledger = (root / release.FILES[2]).read_text()
        self.assertEqual(ledger.count("```json"), 1)
        delivery = json.loads(ledger.split("```json")[1].split("```")[0])
        self.assertEqual(delivery["work_ids"], ids)
        self.assertEqual(delivery["version"], "1.3.0")
        self.assertEqual([c for c in git.call_args_list if c.args[0] == "tag"],
                         [call("tag", "-a", "v1.3.0", "-m", "1.3.0 — Together")])
        self.assertEqual(mark.call_args_list, [call(row, "1.3.0", "abc1234") for row in rows])
