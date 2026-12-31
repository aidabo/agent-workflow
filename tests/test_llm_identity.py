import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_workflow.llm_identity import resolve  # noqa: E402

DEEPSEEK_IN_CLAUDE_CLI = {"CLAUDECODE": "1", "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic"}


class LlmIdentityTest(unittest.TestCase):
    def test_the_llm_decides_not_the_cli_or_the_typed_name(self):
        self.assertEqual(resolve(None, DEEPSEEK_IN_CLAUDE_CLI, None), ("deepseek", ""))
        provider, reason = resolve("claude", DEEPSEEK_IN_CLAUDE_CLI, None)      # model calls itself claude
        self.assertIsNone(provider)
        self.assertIn("mismatch", reason)

    def test_overriding_the_panes_name_is_refused(self):
        pane = {**DEEPSEEK_IN_CLAUDE_CLI, "AGENT_WORKFLOW_PROVIDER": "deepseek"}
        self.assertIsNone(resolve("claude", pane, None)[0])                      # the #1549 case
        self.assertEqual(resolve("deepseek", pane, None), ("deepseek", ""))
        self.assertEqual(resolve("claude", {"CLAUDECODE": "1"}, "claude"), ("claude", ""))
        self.assertEqual(resolve(None, {"CODEX_MANAGED_BY_NPM": "1"}, "codex"), ("codex", ""))

    def test_llm_wins_over_a_pane_set_up_with_the_cli_name(self):
        # agents.yaml `cli: claude` but the claude CLI talks to DeepSeek: the author is deepseek.
        pane = {**DEEPSEEK_IN_CLAUDE_CLI, "AGENT_WORKFLOW_PROVIDER": "claude"}
        self.assertEqual(resolve("claude", pane, None), ("deepseek", ""))
        self.assertEqual(resolve("deepseek", pane, None), ("deepseek", ""))   # status begin --agent deepseek works

    def test_unrelated_codex_variables_are_not_codex(self):
        self.assertEqual(resolve("claude", {"CODEX_HOME": "/x"}, None), ("claude", ""))

    def test_gemini_shell_children_are_gemini(self):
        self.assertEqual(resolve(None, {"GEMINI_CLI": "1"}, None), ("gemini", ""))
        self.assertIsNone(resolve("claude", {"GEMINI_CLI": "1", "AGENT_WORKFLOW_PROVIDER": "gemini"}, None)[0])
        self.assertEqual(resolve(None, {}, "gemini"), ("gemini", ""))          # pane tag alone

    def test_outside_a_pane_only_a_known_name_is_accepted(self):
        self.assertEqual(resolve("codex", {}, None), ("codex", ""))
        self.assertIsNone(resolve(None, {}, None)[0])
        self.assertIsNone(resolve("gpt", {}, None)[0])


if __name__ == "__main__":
    unittest.main()
