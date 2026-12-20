import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]


class NotifyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.inbox = root / "inbox"
        self.state = root / "state"
        fake_bin = root / "bin"
        fake_bin.mkdir()
        self.tmux_log = root / "tmux.log"
        (fake_bin / "tmux").write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  list-panes) printf '%s\\n' '%1 111 provider' '%2 222';;\n"
            "  capture-pane) printf '› \\n';;\n"
            "  send-keys) printf '%s\\n' \"$*\" >> \"$TMUX_LOG\";;\n"
            "esac\n", encoding="utf-8",
        )
        (fake_bin / "ps").write_text(
            "#!/bin/sh\n"
            "case \"$4\" in\n"
            "  111) printf '%s\\n' '411 codex orchestrator';;\n"
            "  222) printf '%s\\n' '422 codex';;\n"
            "esac\n", encoding="utf-8",
        )
        for executable in ("tmux", "ps"):
            (fake_bin / executable).chmod(0o755)
        config = root / "config.sh"
        config.write_text(
            f'REPOS=("repo|owner/repo|{root}/src|{root}/review")\n'
            f'STATE_DIR="{self.state}"\nINBOX_DIR="{self.inbox}"\nSENDTMUX_DELAY_SECONDS=0\n',
            encoding="utf-8",
        )
        self.env = dict(os.environ, PATH=f"{fake_bin}:{os.environ['PATH']}",
                        CROSS_REVIEW_CONFIG=str(config), TMUX_LOG=str(self.tmux_log))

    def run_notify(self):
        return subprocess.run(["bash", str(ROOT / "cross-review/notify.sh")], env=self.env,
                              capture_output=True, text=True, check=True)

    def add_pointer(self, agent, name="repo-pr1-aaaaaaaa-claude.txt"):
        directory = self.inbox / agent
        directory.mkdir(parents=True, exist_ok=True)
        pointer = directory / name
        pointer.write_text("/tmp/report.md\n", encoding="utf-8")
        return pointer

    def test_codex_worker_is_found_without_bin_prefix_and_orchestrator_is_skipped(self):
        pointer = self.add_pointer("codex")
        result = self.run_notify()
        self.assertIn("codex (%2): 通知しました（1 件）", result.stderr)
        self.assertNotIn("pane が見つからない", result.stderr)
        self.assertTrue(Path(str(pointer) + ".notified").exists())
        sent = self.tmux_log.read_text(encoding="utf-8")
        self.assertIn("-t %2", sent)
        self.assertNotIn("-t %1", sent)

    def test_missing_pane_is_logged_once_until_pending_count_changes(self):
        self.add_pointer("deepseek")
        self.assertIn("保留 1 件", self.run_notify().stderr)
        self.assertNotIn("pane が見つからない", self.run_notify().stderr)
        self.add_pointer("deepseek", "repo-pr2-bbbbbbbb-codex.txt")
        self.assertIn("保留 2 件", self.run_notify().stderr)


if __name__ == "__main__":
    unittest.main()
