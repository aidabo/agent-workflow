import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first


class AgentPrCreateTests(unittest.TestCase):
    def test_adds_normalized_machine_label_limited_to_eight_characters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            gh_log = root / "gh.log"
            gh = fake_bin / "gh"
            gh.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$*" >> "$GH_LOG"\n', encoding="utf-8"
            )
            gh.chmod(0o755)
            env = dict(os.environ)
            env.update({
                "PATH": f"{fake_bin}:{env['PATH']}",
                "GH_LOG": str(gh_log),
                "CROSS_REVIEW_AGENT": "codex",
                "AGENT_WORKFLOW_MACHINE": "My-Laptop-123",
            })

            subprocess.run(
                ["bash", str(ROOT / "bin/agent-pr-create"), "--title", "test"],
                cwd=ROOT, env=env, check=True, capture_output=True, text=True,
            )

            calls = gh_log.read_text(encoding="utf-8").splitlines()
            self.assertIn("label create machine:my-lapto --color 6E7781 --description Machine that created the PR (name limited to 8 characters) --force", calls)
            pr_create = next(call for call in calls if call.startswith("pr create "))
            self.assertIn("--label machine:my-lapto", pr_create)
            self.assertEqual(len("my-lapto"), 8)

    def test_rejects_manually_supplied_machine_label(self):
        result = subprocess.run(
            ["bash", str(ROOT / "bin/agent-pr-create"), "--label", "machine:other"],
            cwd=ROOT,
            env={**os.environ, "CROSS_REVIEW_AGENT": "codex", "AGENT_WORKFLOW_MACHINE": "test"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 64)
        self.assertIn("machine label is managed automatically", result.stderr)


if __name__ == "__main__":
    unittest.main()
