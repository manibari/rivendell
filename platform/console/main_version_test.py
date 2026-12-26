import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from console.git_facts import MAIN_REF, read_main_version


class MainVersionTest(unittest.TestCase):
    def setUp(self):
        self.sources = {"git": {"ok": True}}

    def test_version_from_main(self):
        with patch("console.git_facts.git", side_effect=["VERSION\n", "0.25.0\n"]) as git:
            self.assertEqual(read_main_version(".", self.sources), "0.25.0")
            self.assertEqual(git.call_args, call(".", "show", MAIN_REF + ":VERSION"))

    def test_newest_merged_version_tag(self):
        with patch("console.git_facts.git", side_effect=["", "snapshot\nv1.2.3\nv1.2.2"]) as git:
            self.assertEqual(read_main_version(".", self.sources), "v1.2.3")
            self.assertEqual(git.call_args, call(".", "tag", "--merged", MAIN_REF, "--sort=-creatordate"))

    def test_no_version(self):
        with patch("console.git_facts.git", side_effect=["", "snapshot"]):
            self.assertIsNone(read_main_version(".", self.sources))
            self.assertTrue(self.sources["git"]["ok"])

    def test_read_error(self):
        with patch("console.git_facts.git", side_effect=["VERSION", subprocess.CalledProcessError(1, "git")]):
            self.assertIsNone(read_main_version(".", self.sources))
            self.assertFalse(self.sources["git"]["ok"])
