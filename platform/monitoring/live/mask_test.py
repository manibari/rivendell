"""Regression tests for display masking."""
import sys
import unittest
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live.board import mask  # noqa: E402


class MaskTest(unittest.TestCase):
    def test_quoted_list(self):
        for text in (
            r'{"token":["abc\\","]","demoValue"]}',
            r"{'token':['abc\\',']','demoValue']}",
            r'{"token":[["abc\\","]"],{"x":["demoValue"]}]}',
            r'{"token":["abc\"","]","demoValue"]}',
            '{"token":["abc\n]", "demoValue"]}',
        ):
            with self.subTest(text=text):
                self.assertEqual(mask(text + " done"), text[:9] + "***} done")

    def test_label(self):
        for value in (
            "[dev]demoValue", "[dev] demoValue", "[dev]'a demoValue'",
            "[dev] [[']', 'demoValue']]", "[dev]\ndemoValue",
            "[dev]Bearer demoValue", "[dev] client_secret: demoValue",
        ):
            with self.subTest(value=value):
                self.assertEqual(mask("password=" + value + " done"), "password=*** done")

    def test_incomplete_values(self):
        for value in (
            '["abc", "demoValue', "['abc', ['demoValue']", "[dev] 'cut\ndemoValue",
            "[dev demoValue", "[{] demoValue", '"cut\ndemoValue',
        ):
            with self.subTest(value=value):
                self.assertEqual(mask("password=" + value), "password=***")

    def test_ordinary_text(self):
        for text in (
            "The parser found a token.", "https://example.org/items?q=list",
            "return rows[index]['name']", '{"items":["]","abc"]}', "目前沒有執行中的工作。",
        ):
            with self.subTest(text=text):
                self.assertEqual(mask(text), text)

    def test_long_inputs(self):
        for unit in ("[", '"', "\\", "token ", "token="):
            with self.subTest(unit=unit):
                text = ("token=" + unit * 10000)[:10000]
                start = perf_counter()
                result = mask(text)
                self.assertLess(perf_counter() - start, 1)
                self.assertEqual(result, "token=***")
