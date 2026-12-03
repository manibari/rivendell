"""Tests for the error and warning fields of the code-run summary."""
import importlib.util
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

SCRIPT = Path(__file__).with_name("code-run")
LOADER = SourceFileLoader("code_run", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
code_run = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(code_run)

RECONNECT = "Reconnecting... 1/5 (stream disconnected before completion)"


class FinalErrorTest(unittest.TestCase):
    def test_exit_zero_keeps_a_recovered_error_as_warning(self):
        self.assertEqual(code_run.final_error(0, "", RECONNECT), ("", RECONNECT))

    def test_exit_zero_with_no_error_is_clean(self):
        self.assertEqual(code_run.final_error(0, "", ""), ("", ""))

    def test_nonzero_exit_keeps_the_error(self):
        message = "Invalid model name passed in model= gemini-4-neon"
        self.assertEqual(code_run.final_error(1, "", message), (message, ""))

    def test_stop_is_an_error_even_with_exit_zero(self):
        stopped = "stalled: no event, CPU or network for 182 s"
        self.assertEqual(code_run.final_error(0, stopped, RECONNECT),
                         (f"{stopped}; last codex error: {RECONNECT}", ""))

    def test_stop_with_no_codex_error(self):
        self.assertEqual(code_run.final_error(-15, "timeout: run passed 90 min", ""),
                         ("timeout: run passed 90 min", ""))


if __name__ == "__main__":
    unittest.main()
