import json
from pathlib import Path
import tempfile
import unittest

from code_run_waste import reason, scan


class WasteTest(unittest.TestCase):
    def events(self, *attempts):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / "missing"]
            for i, commands in enumerate(attempts):
                path = Path(directory) / f"events.retry{i}.jsonl"
                paths.append(path)
                with path.open("w") as stream:
                    stream.write('broken\nnull\n{"type":"item.started","item":{"type":"command_execution","command":"sleep 9"}}\n')
                    for cmd in commands:
                        item = cmd if isinstance(cmd, dict) else {
                            "type": "command_execution", "command": cmd, "aggregated_output": "private"}
                        print(json.dumps({"type": "item.completed", "item": item}), file=stream)
            return scan(paths)

    def test_reads_across_attempts(self):
        result = self.events(["cat x", "nl -ba ./x"], ["sed -n '2p' x", "/bin/zsh -lc 'head -5 x'"])
        self.assertEqual(result["repeat_reads"], 2)
        self.assertEqual(result["repeat_reads_top"], [{"path": "x", "n": 2}])
        self.assertEqual(result["reads_before_first_edit"], 4)
        self.assertEqual(result["polls"], 0)

    def test_paths_and_edits(self):
        for edit in ({"type": "file_change", "changes": [{"path": "x"}]},
                     "tee x", "echo hi >x", "echo hi >> x", "sed -i s/a/b/ x",
                     "perl -pi -e s/a/b/ x", "perl -i -pe s/a/b/ x", "apply_patch <<'END'\n*** Update File: x\nEND"):
            result = self.events(["cat x y", "cat x y", "pytest", edit, "pytest", "tail -n 2 x y"])
            self.assertEqual(result["repeat_reads_top"], [{"path": "y", "n": 1}], edit)
            self.assertEqual(result["repeat_tests"], 0, edit)
            self.assertEqual(result["reads_before_first_edit"], 2)

    def test_search_and_polling(self):
        result = self.events(["rg -n foo x", "grep bar x", "rg foo x y", "less x", "bat x",
                              "sleep 4", "sleep 30", "watch ls", "until ok; do sleep 1; done"])
        self.assertEqual(result["repeat_reads"], 2)
        self.assertEqual(result["polls"], 3)
        self.assertEqual(result["reads_before_first_edit"], 4)

    def test_normalization_and_redaction(self):
        result = self.events(["pytest   x"], ["/bin/zsh -lc 'pytest x'"] +
                             ["cat sk-example", "npm test token=example 'Bearer example'"] * 3)
        self.assertEqual(result["repeat_tests"], 3)
        self.assertIn({"command": "pytest x", "n": 1}, result["repeat_tests_top"])
        self.assertNotIn("example", str(result))
        self.assertNotIn("private", str(result))

    def test_reasons_and_limits(self):
        result = self.events(["cat x"] * 40)
        self.assertEqual(reason(result), "repeated reads")
        result = self.events(["cat x"] * 41 + ["sleep 30"] +
                             [f"node --test {i}" + "a" * 170 for i in range(6)] * 2)
        self.assertEqual(reason(result), "repeated tests, repeated reads, polling, long exploration")
        self.assertEqual(len(result["repeat_tests_top"]), 5)
        self.assertEqual(len(result["repeat_tests_top"][0]["command"]), 160)
