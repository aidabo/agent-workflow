import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.provider_wrapper import SYSTEM_PROMPT, run


class ProviderWrapperTests(unittest.TestCase):
    def test_orchestrator_system_prompt_preserves_read_only_approval_boundaries(self):
        self.assertIn("read-only current source of truth", SYSTEM_PROMPT)
        self.assertIn("do not implement code, assign", SYSTEM_PROMPT)
        self.assertIn("tasks, approve plans", SYSTEM_PROMPT)
        self.assertIn("contradictory", SYSTEM_PROMPT)

    def request(self):
        return {
            "schema_version": 1,
            "operation": "interview",
            "preflight": {"workspace_root": str(Path.cwd()), "schema_version": 1},
            "payload": {"problem": "P"},
        }

    def test_normalizes_claude_json_result_without_live_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "fake-claude"
            fake.write_text("#!/bin/sh\nprintf '%s' '{\"result\":\"{\\\"background\\\":\\\"B\\\",\\\"problem\\\":\\\"P\\\",\\\"desired_outcome\\\":\\\"O\\\"}\"}'\n")
            fake.chmod(0o700)
            with patch.dict("os.environ", {"AGENT_WORKFLOW_CLAUDE_COMMAND": str(fake)}):
                result = run("claude", self.request())
            self.assertEqual(result["result"], {"background": "B", "problem": "P", "desired_outcome": "O"})

    def test_rejects_unknown_provider_and_missing_deepseek_command(self):
        with self.assertRaises(ValueError):
            run("unknown", self.request())
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(RuntimeError):
                run("deepseek", self.request())

    def test_normalizes_codex_output_file_and_cleans_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "fake-codex"
            fake.write_text("#!/bin/sh\npython3 -c 'import pathlib,sys; pathlib.Path(sys.argv[sys.argv.index(\"-o\")+1]).write_text(\"{\\\"background\\\":\\\"B\\\",\\\"problem\\\":\\\"P\\\",\\\"desired_outcome\\\":\\\"O\\\"}\")' \"$@\"\n")
            fake.chmod(0o700)
            with patch.dict("os.environ", {"AGENT_WORKFLOW_CODEX_COMMAND": str(fake)}):
                result = run("codex", self.request())
            self.assertEqual(result["result"]["desired_outcome"], "O")

    def test_normalizes_deepseek_stdin_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "fake-deepseek"
            fake.write_text("#!/bin/sh\nprintf '%s' '{\"background\":\"B\",\"problem\":\"P\",\"desired_outcome\":\"O\"}'\n")
            fake.chmod(0o700)
            with patch.dict("os.environ", {"AGENT_WORKFLOW_DEEPSEEK_COMMAND": str(fake)}):
                result = run("deepseek", self.request())
        self.assertEqual(result["result"]["problem"], "P")

    def test_gemini_reads_stdin_in_plan_mode_and_returns_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "fake-gemini"
            args = Path(tmp) / "args"
            fake.write_text("#!/bin/sh\necho \"$*\" > " + str(args) + "\ncat > /dev/null\n"
                            "printf '%s' '{\"response\":\"{\\\"background\\\":\\\"B\\\",\\\"problem\\\":\\\"P\\\",\\\"desired_outcome\\\":\\\"O\\\"}\",\"stats\":{}}'\n")
            fake.chmod(0o700)
            with patch.dict("os.environ", {"AGENT_WORKFLOW_GEMINI_COMMAND": str(fake)}):
                result = run("gemini", self.request())
            self.assertIn("--approval-mode plan", args.read_text())
            self.assertIn("--output-format json", args.read_text())
        self.assertEqual(result["result"]["desired_outcome"], "O")

    def test_wrapper_timeout_kills_provider_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "slow-provider"
            fake.write_text("#!/bin/sh\nsleep 2\n")
            fake.chmod(0o700)
            with patch.dict("os.environ", {
                "AGENT_WORKFLOW_DEEPSEEK_COMMAND": str(fake),
                "AGENT_WORKFLOW_WRAPPER_TIMEOUT": "1",
            }):
                with self.assertRaises(RuntimeError):
                    run("deepseek", self.request())


if __name__ == "__main__":
    unittest.main()
