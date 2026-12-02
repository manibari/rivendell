"""Tests for skill settings in code-run executor requests."""
import importlib.util
import json
import os
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


SCRIPT = Path(__file__).with_name("code-run")
LOADER = SourceFileLoader("code_run", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
code_run = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(code_run)


class SkillConfigTest(unittest.TestCase):
    def test_scans_roots_and_formats_toml(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            codex_home = home / ".codex-qwen"
            keep_file = home / "keep.txt"
            keep_file.write_text("# Keep these skills\n\nkept\n")
            for root, names in ((codex_home / "skills", ("kept", "alpha", ".system", ".hidden", "empty")),
                                (home / ".agents" / "skills", ("beta", "kept"))):
                for name in names:
                    skill = root / name
                    skill.mkdir(parents=True)
                    if name != "empty":
                        (skill / "SKILL.md").write_text("skill")

            result = code_run.skill_config_args(codex_home, keep_file, home=home)
            expected = (f'skills.config=[{{path="{codex_home / "skills" / "alpha" / "SKILL.md"}",enabled=false}},'
                        f'{{path="{home / ".agents" / "skills" / "beta" / "SKILL.md"}",enabled=false}}]')
            self.assertEqual(result, ["-c", expected])

    def test_pack_skills_one_level_down(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            pack = home / ".agents" / "skills" / "pack"
            for folder in (pack, pack / "inner", pack / "kept", pack / ".hidden"):
                folder.mkdir(parents=True)
                (folder / "SKILL.md").write_text("skill")
            keep_file = home / "keep.txt"
            keep_file.write_text("kept\n")
            result = code_run.skill_config_args(home / ".codex", keep_file, home=home)
            expected = (f'skills.config=[{{path="{pack / "SKILL.md"}",enabled=false}},'
                        f'{{path="{pack / "inner" / "SKILL.md"}",enabled=false}}]')
            self.assertEqual(result, ["-c", expected])

    def test_missing_keep_file_disables_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            skill = home / ".codex" / "skills" / "alpha"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("skill")
            result = code_run.skill_config_args(home / ".codex", home / "missing.txt", home=home)
            self.assertEqual(result, [])

    def test_roots_can_be_injected(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            root = home / "custom"
            skill = root / "alpha"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("skill")
            keep_file = home / "keep.txt"
            keep_file.write_text("# Empty keep list\n")
            result = code_run.skill_config_args(home / ".codex", keep_file,
                                                roots=(root, home / "absent"))
            self.assertEqual(result, ["-c", f'skills.config=[{{path="{skill / "SKILL.md"}",enabled=false}}]'])


class ExecutorCommandTest(unittest.TestCase):
    def run_executor(self, executor, all_skills, run_root, codex_home, session_id=None):
        args = SimpleNamespace(C=str(run_root), brief="Small task", brief_file=None,
                               executor=executor, model=None, network=False,
                               all_skills=all_skills, idle_min=1, timeout_min=1,
                               retries=0)
        proc = MagicMock(returncode=0)
        proc.pid = 1
        with (patch.object(code_run, "RUNS", run_root / "runs"),
              patch.object(code_run, "HOME", run_root / ".codex-qwen"),
              patch.object(code_run, "GEMINI_HOME", run_root / ".codex-gemini"),
              patch.object(code_run, "proxy_start"),
              patch.object(code_run, "gateway_key", return_value="test-key"),
              patch.object(code_run, "git_changes", return_value=[]),
              patch.object(code_run, "watch", return_value=""),
              patch.object(code_run, "read_events", return_value=({}, "")),
              patch.object(code_run, "skill_config_args",
                           return_value=["-c", 'skills.config=[{path="/sample/SKILL.md",enabled=false}]']) as config,
              patch.object(code_run.subprocess, "Popen", return_value=proc) as popen,
              patch.dict(os.environ, {"CODEX_HOME": str(codex_home),
                                   "CLAUDE_CODE_SESSION_ID": session_id or ""})):
            self.assertEqual(code_run.cmd_exec(args), 0)
            command = popen.call_args.args[0]
            run_dir = next((run_root / "runs").iterdir())
            summary = json.loads((run_dir / "summary.json").read_text())
            run = json.loads((run_dir / "run.json").read_text())
        return command, summary, config, run

    def test_each_executor_uses_its_run_home(self):
        with tempfile.TemporaryDirectory() as temp:
            for executor, suffix in (("codex", ".codex-custom"),
                                     ("qwen", ".codex-qwen"),
                                     ("gemini", ".codex-gemini")):
                with self.subTest(executor=executor):
                    root = Path(temp) / executor
                    root.mkdir()
                    command, summary, config, _ = self.run_executor(
                        executor, False, root, root / ".codex-custom")
                    config.assert_called_once_with(root / suffix)
                    self.assertTrue(any(item.startswith("skills.config=[{path=")
                                        for item in command))
                    self.assertEqual(summary["skills_off"], 1)

    def test_all_skills_omits_skill_config(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            command, summary, config, _ = self.run_executor(
                "codex", True, root, root / ".codex-custom")
            config.assert_not_called()
            self.assertFalse(any("skills.config" in item for item in command))
            self.assertEqual(summary["skills_off"], 0)

    def test_run_records_claude_session_id_when_present(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _, _, _, run = self.run_executor("codex", True, root, root / ".codex", "12345678-aaaa")
            self.assertEqual(run["session_id"], "12345678-aaaa")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _, _, _, run = self.run_executor("codex", True, root, root / ".codex")
            self.assertIsNone(run["session_id"])




class NetworkRetryTest(unittest.TestCase):
    def test_network_errors_are_retried_but_other_errors_are_not(self):
        import importlib.machinery, pathlib
        path = pathlib.Path(__file__).with_name("code-run")
        loader = importlib.machinery.SourceFileLoader("code_run_net", str(path))
        spec = importlib.util.spec_from_loader("code_run_net", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        for message in ("workspace routing discovery failed", "Connection failed: error sending request",
                        "getaddrinfo ENOTFOUND chatgpt.com",
                        "/responses: Invalid model name passed in model= gemini-4-argon"):
            self.assertTrue(module.NETWORK_ERROR.search(message), message)
        for message in ("You exceeded your current quota", "tests failed", ""):
            self.assertFalse(module.NETWORK_ERROR.search(message), message)

if __name__ == "__main__":
    unittest.main()
