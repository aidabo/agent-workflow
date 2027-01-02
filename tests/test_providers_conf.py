"""The AI CLI list lives in agent-notify/providers.conf; the places that only list names read it."""

import os
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "cross-review"))

from agent_workflow import llm_identity, providers, skills_install  # noqa: E402

EXPECTED = ("claude", "codex", "deepseek", "gemini")


def env_without_gemini() -> dict[str, str]:
    """This environment with every PATH entry that has a `gemini` removed (the machine may have it)."""
    path = [d for d in os.environ.get("PATH", "").split(os.pathsep) if not (Path(d) / "gemini").exists()]
    env = {**os.environ, "PATH": os.pathsep.join(path)}
    env.pop("AGENT_WORKFLOW_SKIP_REVIEWERS", None)
    env["AGENT_WORKFLOW_MAX_REVIEWERS"] = "9"   # these tests check who and in what order, not the cap
    return env


class ProvidersConfTest(unittest.TestCase):
    def test_conf_lists_the_four_clis(self):
        self.assertEqual(providers.NAMES, EXPECTED)
        self.assertEqual(providers.PROVIDERS, {"claude": ("claude", None), "codex": ("codex", None),
                                               "deepseek": ("deepseek", "DEEPSEEK_LAUNCHER"), "gemini": ("gemini", None)})

    def test_python_places_agree(self):
        import sync_labels
        self.assertEqual(llm_identity.KNOWN, EXPECTED)
        self.assertEqual(skills_install.SKILL_HOMES, {"claude": ".claude/skills", "codex": ".codex/skills",
                                                          "gemini": ".gemini/skills"})
        self.assertEqual(sync_labels.PROVIDERS, set(EXPECTED))

    def test_shell_list(self):
        out = subprocess.run([str(ROOT / "bin" / "agent-workflow"), "providers"], capture_output=True, text=True, check=True)
        self.assertEqual(tuple(out.stdout.split()), EXPECTED)
        sentence = subprocess.run(["bash", "-c", f"source {ROOT}/agent-notify/providers.sh; provider_names_or all"],
                                  capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(sentence, "all, claude, codex, deepseek, or gemini")

    def test_default_reviewers_keep_current_order(self):
        # A machine without gemini reviews exactly as before.
        with patch.dict(os.environ, env_without_gemini()):
            self._check_three()

    def _check_three(self):
        self.assertEqual(providers.reviewers_for("claude"), ["codex", "deepseek"])
        self.assertEqual(providers.reviewers_for("codex"), ["claude", "deepseek"])
        self.assertEqual(providers.reviewers_for("deepseek"), ["codex", "claude"])
        self.assertEqual(providers.reviewers_for("unknown"), ["claude", "codex", "deepseek"])
        out = subprocess.run(["bash", "-c", f"source {ROOT}/cross-review/config.sh; for a in claude codex deepseek unknown; do reviewers_for $a; done"],
                             env=env_without_gemini(), capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(out, ["codex deepseek", "claude deepseek", "codex claude", "claude codex deepseek"])

    def test_max_reviewers_default_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "gemini"
            fake.write_text("#!/bin/sh\nexit 0\n")
            fake.chmod(0o755)
            env = env_without_gemini()
            env["PATH"] = f"{tmp}{os.pathsep}{env['PATH']}"
            env.pop("AGENT_WORKFLOW_MAX_REVIEWERS")
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(providers.reviewers_for("claude"), ["codex", "deepseek"])      # gemini is 3rd: out
                self.assertEqual(providers.reviewers_for("unknown"), ["claude", "codex"])
                for bad in ("0", "-1", "x", ""):
                    with patch.dict(os.environ, {"AGENT_WORKFLOW_MAX_REVIEWERS": bad}):
                        self.assertEqual(len(providers.reviewers_for("unknown")), 2)
                with patch.dict(os.environ, {"AGENT_WORKFLOW_MAX_REVIEWERS": "3"}):
                    self.assertEqual(providers.reviewers_for("claude"), ["codex", "deepseek", "gemini"])
                with patch.dict(os.environ, {"AGENT_WORKFLOW_MAX_REVIEWERS": "1"}):
                    self.assertEqual(providers.reviewers_for("claude"), ["codex"])
            out = subprocess.run(["bash", "-c", f"source {ROOT}/cross-review/config.sh; reviewers_for claude; reviewers_for unknown"],
                                 env=env, capture_output=True, text=True, check=True).stdout.splitlines()
            self.assertEqual(out, ["codex deepseek", "claude codex"])

    def test_gemini_reviews_only_where_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "gemini"
            fake.write_text("#!/bin/sh\nexit 0\n")
            fake.chmod(0o755)
            env = env_without_gemini()
            env["PATH"] = f"{tmp}{os.pathsep}{env['PATH']}"
            with patch.dict(os.environ, env):
                self.assertEqual(providers.reviewers_for("claude"), ["codex", "deepseek", "gemini"])
                self.assertEqual(providers.reviewers_for("deepseek"), ["codex", "claude", "gemini"])
                self.assertEqual(providers.reviewers_for("gemini"), ["claude", "codex", "deepseek"])
            out = subprocess.run(["bash", "-c", f"source {ROOT}/cross-review/config.sh; reviewers_for codex"],
                                 env=env, capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(out, "claude deepseek gemini")

    def test_skip_reviewers_takes_a_cli_out_of_reviews_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "gemini"
            fake.write_text("#!/bin/sh\nexit 0\n")
            fake.chmod(0o755)
            env = env_without_gemini()
            env["PATH"] = f"{tmp}{os.pathsep}{env['PATH']}"
            env["AGENT_WORKFLOW_SKIP_REVIEWERS"] = "gemini"
            with patch.dict(os.environ, env):
                self.assertEqual(providers.reviewers_for("claude"), ["codex", "deepseek"])
                self.assertEqual(providers.reviewers_for("gemini"), ["claude", "codex", "deepseek"])
                self.assertIn("gemini", providers.NAMES)
            out = subprocess.run(["bash", "-c", f"source {ROOT}/cross-review/config.sh; reviewers_for codex"],
                                 env=env, capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(out, "claude deepseek")
            with patch.dict(os.environ, {**env, "AGENT_WORKFLOW_SKIP_REVIEWERS": "gemini,deepseek"}):
                self.assertEqual(providers.reviewers_for("claude"), ["codex"])

    def test_another_cli_reaches_python_and_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "providers.conf"
            conf.write_text("# list\n\n  # indented comment\nclaude claude - .claude/skills\ncodex codex - .codex/skills\n"
                            "deepseek deepseek DEEPSEEK_LAUNCHER -\nqwen qwen - -\n", encoding="utf-8")
            self.assertEqual(tuple(providers.read_conf(conf)), EXPECTED[:3] + ("qwen",))
            env = {**env_without_gemini(), "AGENT_WORKFLOW_PROVIDERS_CONF": str(conf)}
            script = (f"source {ROOT}/agent-notify/providers.sh; provider_names | paste -sd ' '; provider_names_or; "
                      "is_provider qwen && echo yes; default_reviewers_for deepseek; default_reviewers_for qwen")
            out = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True).stdout.splitlines()
            self.assertEqual(out, ["claude codex deepseek qwen", "claude, codex, deepseek, or qwen", "yes",
                                   "codex claude qwen", "claude codex deepseek"])

    def test_bad_line_names_file_and_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "providers.conf"
            conf.write_text("# x\nclaude claude -\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"providers.conf:2: need 4 columns"):
                providers.read_conf(conf)


if __name__ == "__main__":
    unittest.main()
