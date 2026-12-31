"""The AI CLI list lives in agent-notify/providers.conf; the places that only list names read it."""

import os
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "cross-review"))

from agent_workflow import llm_identity, providers, skills_install  # noqa: E402

EXPECTED = ("claude", "codex", "deepseek")


class ProvidersConfTest(unittest.TestCase):
    def test_conf_lists_the_three_clis(self):
        self.assertEqual(providers.NAMES, EXPECTED)
        self.assertEqual(providers.PROVIDERS, {"claude": ("claude", None), "codex": ("codex", None),
                                               "deepseek": ("deepseek", "DEEPSEEK_LAUNCHER")})

    def test_python_places_agree(self):
        import sync_labels
        self.assertEqual(llm_identity.KNOWN, EXPECTED)
        self.assertEqual(skills_install.SKILL_HOMES, {"claude": ".claude/skills", "codex": ".codex/skills"})
        self.assertEqual(sync_labels.PROVIDERS, set(EXPECTED))

    def test_shell_list(self):
        out = subprocess.run([str(ROOT / "bin" / "agent-workflow"), "providers"], capture_output=True, text=True, check=True)
        self.assertEqual(tuple(out.stdout.split()), EXPECTED)
        sentence = subprocess.run(["bash", "-c", f"source {ROOT}/agent-notify/providers.sh; provider_names_or all"],
                                  capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(sentence, "all, claude, codex, or deepseek")

    def test_default_reviewers_keep_current_order(self):
        self.assertEqual(providers.reviewers_for("claude"), ["codex", "deepseek"])
        self.assertEqual(providers.reviewers_for("codex"), ["claude", "deepseek"])
        self.assertEqual(providers.reviewers_for("deepseek"), ["codex", "claude"])
        self.assertEqual(providers.reviewers_for("unknown"), ["claude", "codex", "deepseek"])
        out = subprocess.run(["bash", "-c", f"source {ROOT}/cross-review/config.sh; for a in claude codex deepseek unknown; do reviewers_for $a; done"],
                             capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(out, ["codex deepseek", "claude deepseek", "codex claude", "claude codex deepseek"])

    def test_a_fourth_cli_reaches_python_and_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "providers.conf"
            conf.write_text("# list\n\n  # indented comment\nclaude claude - .claude/skills\ncodex codex - .codex/skills\n"
                            "deepseek deepseek DEEPSEEK_LAUNCHER -\ngemini gemini - .gemini/skills\n", encoding="utf-8")
            self.assertEqual(tuple(providers.read_conf(conf)), EXPECTED + ("gemini",))
            env = {**os.environ, "AGENT_WORKFLOW_PROVIDERS_CONF": str(conf)}
            script = (f"source {ROOT}/agent-notify/providers.sh; provider_names | paste -sd ' '; provider_names_or; "
                      "is_provider gemini && echo yes; default_reviewers_for deepseek; default_reviewers_for gemini")
            out = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True).stdout.splitlines()
            self.assertEqual(out, ["claude codex deepseek gemini", "claude, codex, deepseek, or gemini", "yes",
                                   "codex claude gemini", "claude codex deepseek"])

    def test_bad_line_names_file_and_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "providers.conf"
            conf.write_text("# x\nclaude claude -\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"providers.conf:2: need 4 columns"):
                providers.read_conf(conf)


if __name__ == "__main__":
    unittest.main()
