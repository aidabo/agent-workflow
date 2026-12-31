"""The AI CLI list lives in agent-notify/providers.conf; the places that only list names read it."""

import subprocess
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


if __name__ == "__main__":
    unittest.main()
