import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]


class CheckTemplateWarningTest(unittest.TestCase):
    """`agent-workflow check` warns when REPOS still has the example (me/...) entries."""

    def run_check(self, repos: list[str], mode: str = "full") -> subprocess.CompletedProcess:
        holder = tempfile.TemporaryDirectory()      # enterContext() needs Python 3.11; README asks for 3.10+
        self.addCleanup(holder.cleanup)
        tmp = Path(holder.name)
        fake = tmp / "bin"
        fake.mkdir()
        for name in ("gh", "tmux", "flock"):      # stand-ins: gh auth status succeeds, nothing touches GitHub
            (fake / name).write_text("#!/bin/sh\nexit 0\n")
            (fake / name).chmod(0o755)
        config = tmp / "config.local.sh"
        lines = "\n".join(f'  "{r}"' for r in repos)
        config.write_text(f"REPOS=(\n{lines}\n)\n")
        env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "CROSS_REVIEW_CONFIG": str(config),
               "HOME": str(tmp)}
        return subprocess.run([str(ROOT / "bin/agent-workflow"), "check", *([] if mode == "full" else [mode])],
                              capture_output=True, text=True, env=env, timeout=60)

    def test_template_entries_are_warned_and_counted(self):
        result = self.run_check(["a|me/a|/x/a|/x/a-r", "b|me/b|/x/b|/x/b-r", "c|org/c|/x/c|/x/c-r"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("REPOS still has 2 template entries (me/...)", result.stderr)
        self.assertIn("repos=3", result.stdout)

    def test_one_template_entry_is_singular(self):
        result = self.run_check(["a|me/a|/x/a|/x/a-r"])
        self.assertIn("1 template entry (me/...)", result.stderr)

    def test_real_repositories_have_no_warning(self):
        result = self.run_check(["c|org/c|/x/c|/x/c-r", "d|someone/me|/x/d|/x/d-r"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("WARNING", result.stderr)


if __name__ == "__main__":
    unittest.main()
