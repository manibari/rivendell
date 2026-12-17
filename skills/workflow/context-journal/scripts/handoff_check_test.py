import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
NOTE = """## 在做什麼
Reduce dispatch cost
## In progress
- Measure ERP-3318
## 下一步
1. Verify totals
"""


class HandoffTest(unittest.TestCase):
    def check_note(self, text, status):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "note.md"
            path.write_text(text)
            result = subprocess.run([sys.executable, HERE / "handoff_check.py", path],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, status, result.stderr)
            return result.stdout

    def test_complete(self):
        for ref in ("ERP-3318", "src/main.py", "branch: main", "feature/cost"):
            self.assertEqual(self.check_note(NOTE.replace("ERP-3318", ref), 0), "handoff ok\n")

    def test_all_gaps_and_no_disclosure(self):
        note = "## 在做什麼\nTODO(claude): fill this\n## 下一步\n- ...\n" + "\n" * 120
        output = self.check_note(note + "token=example\n---\n- src/main.py\n", 1)
        self.assertEqual(len(output.splitlines()), 5)
        self.assertNotIn("example", output)

    def test_legacy_and_explicit_progress(self):
        legacy = NOTE.replace("## In progress", "## 下一步")
        self.assertEqual(self.check_note(legacy, 0), "handoff ok\n")
        missing = NOTE.replace("ERP-3318", "cost").replace("Verify totals", "Verify ERP-3318")
        self.assertIn("in-progress", self.check_note(missing, 1))

    def test_machine_section_not_counted(self):
        self.assertEqual(self.check_note(NOTE + "\n---\n" + "- log line\n" * 200, 0), "handoff ok\n")

    def test_limits_and_keys(self):
        note = NOTE + "\n" * (120 - len(NOTE.splitlines()))
        self.assertEqual(self.check_note(note, 0), "handoff ok\n")
        self.assertIn("120", self.check_note(note + "\n", 1))
        for value in ("Bearer example", "sk-example"):
            self.assertIn("key-like", self.check_note(NOTE + value, 1))

    def test_seed_warns_and_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(["bash", HERE / "session-handoff.sh", "seed"],
                                    cwd=directory, env=dict(os.environ, HOME=directory),
                                    capture_output=True, text=True, check=True)
            self.assertIn("goal", result.stderr)
            self.assertEqual(len(result.stdout.splitlines()), 1)
            self.assertTrue(Path(result.stdout.strip()).exists())
