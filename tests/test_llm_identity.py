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

    def test_pane_tag_and_env_must_agree(self):
        self.assertEqual(resolve("claude", {"CLAUDECODE": "1"}, "claude"), ("claude", ""))
        self.assertIsNone(resolve(None, {"CLAUDECODE": "1"}, "deepseek")[0])   # claude LLM in a deepseek pane
        self.assertEqual(resolve(None, {"CODEX_MANAGED_BY_NPM": "1"}, "codex"), ("codex", ""))

    def test_outside_a_pane_only_a_known_name_is_accepted(self):
        self.assertEqual(resolve("codex", {}, None), ("codex", ""))
        self.assertIsNone(resolve(None, {}, None)[0])
        self.assertIsNone(resolve("gpt", {}, None)[0])


if __name__ == "__main__":
    unittest.main()
