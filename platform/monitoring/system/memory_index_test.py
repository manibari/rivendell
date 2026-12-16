import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import memory_index as mi  # noqa: E402


class MemoryIndexTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def make(self, n, hook):
        for i in range(n):
            (self.dir / f"m{i}.md").write_text(f"fact {i}\n")
        lines = [f"- [T{i}](m{i}.md) — {hook}" for i in range(n)]
        index = self.dir / "MEMORY.md"
        index.write_text("\n".join(lines) + "\n")
        return index, lines

    def test_shortens_and_keeps_every_entry_and_full_text(self):
        index, lines = self.make(150, "the owner rule in one clause here; " + "detail " * 25)
        self.assertGreater(index.stat().st_size, mi.LIMIT)
        self.assertGreater(mi.shorten(index), 0)
        self.assertLessEqual(index.stat().st_size, mi.TARGET)
        new = index.read_text().splitlines()
        self.assertEqual(len(new), 150)
        for i, (old, now) in enumerate(zip(lines, new)):
            if old != now:
                self.assertIn(old, (self.dir / f"m{i}.md").read_text())
                self.assertTrue(now.endswith("one clause here"))

    def test_small_index_is_untouched(self):
        index, _ = self.make(3, "short; tail")
        before = index.read_text()
        self.assertEqual(mi.shorten(index), 0)
        self.assertEqual(index.read_text(), before)

    def test_entry_without_a_memory_file_is_untouched(self):
        index, lines = self.make(150, "the owner rule in one clause here; " + "detail " * 25)
        (self.dir / "m0.md").unlink()
        mi.shorten(index)
        self.assertEqual(index.read_text().splitlines()[0], lines[0])


if __name__ == "__main__":
    unittest.main()
