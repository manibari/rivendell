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


class BudgetTest(unittest.TestCase):
    def dispatch(self, *options, retry=False):
        import contextlib
        import io
        import json
        import tempfile
        from unittest import mock

        prompts = []

        def launch(cmd, stdout, **kwargs):
            prompts.append(cmd[-1])
            usage = {"input_tokens": 10, "cached_input_tokens": 8, "output_tokens": 2}
            print(json.dumps({"type": "turn.completed", "usage": usage}), file=stdout)
            print(json.dumps({"type": "item.completed", "item": {
                "type": "command_execution", "command": "pytest"}}), file=stdout)
            return mock.Mock(pid=123, returncode=0)

        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            root = Path(directory)
            argv = ["code-run", "exec", "--executor", "codex", "-C", directory,
                    "--brief", "original", "--all-skills", "--retries", "1", *options]
            stack.enter_context(mock.patch.object(code_run.sys, "argv", argv))
            stack.enter_context(mock.patch.object(code_run, "RUNS", root))
            stack.enter_context(mock.patch.object(code_run, "git_changes", return_value=[]))
            stack.enter_context(mock.patch.object(code_run.subprocess, "Popen", side_effect=launch))
            stops = ["stalled", ""] if retry else [""]
            stack.enter_context(mock.patch.object(code_run, "watch", side_effect=stops))
            output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            self.assertEqual(code_run.main(), 0)
            lines = output.getvalue().splitlines()
            summary = json.loads(lines[-1])
            run = Path(summary["run_dir"])
            self.assertEqual(lines[0], f"run dir: {run}")
            self.assertEqual(json.loads((run / "summary.json").read_text()), summary)
            self.assertEqual((run / "brief.md").read_text(), "original")
            for prompt in prompts:
                self.assertIn(f"Token budget for this run: {summary['budget_tokens']}.", prompt)
                self.assertTrue(prompt.endswith("- Do not wait with sleep loops."))
            return summary

    def test_budgets(self):
        for size, limit in (("S", 3000000), ("M", 6000000), ("L", 12000000)):
            summary = self.dispatch() if size == "M" else self.dispatch("--size", size)
            self.assertEqual(summary["size"], size)
            self.assertEqual(summary["budget_tokens"], limit)
            self.assertFalse(summary["over_budget"])
            self.assertEqual(summary["over_reason"], "")

    def test_override_and_retries(self):
        summary = self.dispatch("--size", "S", "--budget-tokens", "13", retry=True)
        self.assertEqual(summary["used_tokens"], 24)
        self.assertTrue(summary["over_budget"])
        self.assertEqual(summary["over_reason"], "repeated tests")
        self.assertEqual(summary["waste"]["repeat_tests"], 1)
        self.assertEqual(self.dispatch("--budget-tokens", "11")["over_reason"],
                         "no waste found: scope or rounds")
        self.assertFalse(self.dispatch("--budget-tokens", "12")["over_budget"])

    def test_run_json_records_ticket_kind_and_model_at_start(self):
        import contextlib
        import io
        import json
        import tempfile
        from unittest import mock

        captured_run: dict = {}

        def launch(cmd, stdout, **kwargs):
            usage = {"input_tokens": 5, "cached_input_tokens": 0, "output_tokens": 2}
            print(json.dumps({"type": "turn.completed", "usage": usage}), file=stdout)
            return mock.Mock(pid=456, returncode=0)

        def capture_watch(proc, events, idle, timeout):
            run_json = json.loads((events.parent / "run.json").read_text())
            captured_run.update(run_json)
            return ""

        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            root = Path(directory)
            argv = ["code-run", "exec", "--executor", "codex", "-C", directory,
                    "--brief", "original", "--all-skills", "--ticket", "RIV-064",
                    "--kind", "feature", "--model", "gpt-5.3-codex"]
            stack.enter_context(mock.patch.object(code_run.sys, "argv", argv))
            stack.enter_context(mock.patch.object(code_run, "RUNS", root))
            stack.enter_context(mock.patch.object(code_run, "git_changes", return_value=[]))
            stack.enter_context(mock.patch.object(code_run.subprocess, "Popen", side_effect=launch))
            stack.enter_context(mock.patch.object(code_run, "watch", side_effect=capture_watch))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            self.assertEqual(code_run.main(), 0)

        self.assertEqual(captured_run["ticket"], "RIV-064")
        self.assertEqual(captured_run["kind"], "feature")
        self.assertEqual(captured_run["model"], "gpt-5.3-codex")
        for field in ("pid", "executor", "worktree", "session_id", "started_at", "brief_file"):
            self.assertIn(field, captured_run)


if __name__ == "__main__":
    unittest.main()
