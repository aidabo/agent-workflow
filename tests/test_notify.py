import os
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
STATUS_SPEC = importlib.util.spec_from_file_location("agent_notify_status", ROOT / "agent-notify/status.py")
AGENT_NOTIFY_STATUS = importlib.util.module_from_spec(STATUS_SPEC)
STATUS_SPEC.loader.exec_module(AGENT_NOTIFY_STATUS)


class NotifyTests(unittest.TestCase):
    def test_status_codex_detection_matches_notify_commands(self):
        for command in ("codex", "/usr/local/bin/codex", "node /x/bin/codex.js", "bash /x/bin/codex"):
            with self.subTest(command=command):
                self.assertTrue(AGENT_NOTIFY_STATUS._is_codex(command))
        self.assertFalse(AGENT_NOTIFY_STATUS._is_codex("node /x/bin/codex-helper"))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.inbox = root / "inbox"
        self.state = root / "state"
        fake_bin = root / "bin"
        fake_bin.mkdir()
        self.tmux_log = root / "tmux.log"
        self.proc_root = root / "proc"
        self.proc_root.mkdir()
        (root / "src").mkdir()
        (root / "other").mkdir()
        # The worker pane (pid 422) sits in the repo, like a real worker.
        (self.proc_root / "422").mkdir()
        (self.proc_root / "422" / "cwd").symlink_to(root / "src")
        (fake_bin / "tmux").write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  list-panes) printf '%s\\n' '%1 111 provider' '%2 222' '%3 333 orchestrator' '%4 444 monitor';;\n"
            "  capture-pane) printf '› \\n';;\n"
            "  send-keys) printf '%s\\n' \"$*\" >> \"$TMUX_LOG\";;\n"
            "esac\n", encoding="utf-8",
        )
        (fake_bin / "ps").write_text(
            "#!/bin/sh\n"
            "case \"$4\" in\n"
            "  111) printf '%s\\n' '411 codex orchestrator';;\n"
            "  222) printf '%s\\n' '422 codex';;\n"
            "  333) printf '%s\\n' '433 codex';;\n"
            "  444) printf '%s\\n' '4444 codex';;\n"
            "esac\n", encoding="utf-8",
        )
        for executable in ("tmux", "ps"):
            (fake_bin / executable).chmod(0o755)
        config = root / "config.sh"
        config.write_text(
            f'REPOS=("repo|owner/repo|{root}/src|{root}/review" "repo-two|owner/two|/elsewhere/two|/elsewhere/two-review")\n'
            f'STATE_DIR="{self.state}"\nINBOX_DIR="{self.inbox}"\nSENDTMUX_DELAY_SECONDS=0\n',
            encoding="utf-8",
        )
        self.env = dict(os.environ, PATH=f"{fake_bin}:{os.environ['PATH']}",
                        CROSS_REVIEW_CONFIG=str(config), TMUX_LOG=str(self.tmux_log),
                        NOTIFY_PROC_ROOT=str(self.proc_root))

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

    def test_pane_of_another_project_does_not_receive_the_review(self):
        self.add_pointer("codex")
        root = Path(self.temp.name)
        (self.proc_root / "422" / "cwd").unlink()
        (self.proc_root / "422" / "cwd").symlink_to("/some/other/project")
        result = self.run_notify()
        self.assertIn("pane が見つからない", result.stderr)
        self.assertFalse(self.tmux_log.exists() and "-t %2" in self.tmux_log.read_text(encoding="utf-8"))
        (self.proc_root / "422" / "cwd").unlink()
        (root / "src-feature").mkdir()
        (self.proc_root / "422" / "cwd").symlink_to(root / "src-feature")  # a worktree next to the repo
        self.assertIn("codex (%2): 通知しました", self.run_notify().stderr)

    def test_unknown_cwd_or_unknown_repo_is_held_not_sent(self):
        (self.proc_root / "422" / "cwd").unlink()
        unknown_cwd = self.add_pointer("codex")
        unknown_repo = self.add_pointer("codex", "mystery-pr1-aaaaaaaa-claude.txt")
        result = self.run_notify()
        self.assertIn("保留", result.stderr)
        self.assertIn("REPOS に無い repo", result.stderr)
        self.assertFalse(Path(str(unknown_cwd) + ".notified").exists())
        self.assertFalse(Path(str(unknown_repo) + ".notified").exists())

    def test_each_repo_is_notified_only_to_its_own_project(self):
        mine = self.add_pointer("codex")
        theirs = self.add_pointer("codex", "repo-two-pr5-bbbbbbbb-claude.txt")
        result = self.run_notify()
        self.assertIn("codex (%2): 通知しました（1 件）", result.stderr)
        self.assertIn("repo-two の project に pane が見つからない", result.stderr)
        self.assertTrue(Path(str(mine) + ".notified").exists())
        self.assertFalse(Path(str(theirs) + ".notified").exists())

    def test_symlinked_workspace_path_still_matches(self):
        root = Path(self.temp.name)
        (root / "link").symlink_to(root, target_is_directory=True)
        config = Path(self.env["CROSS_REVIEW_CONFIG"])
        config.write_text(config.read_text(encoding="utf-8").replace(f"{root}/src|", f"{root}/link/src|"), encoding="utf-8")
        self.add_pointer("codex")
        self.assertIn("codex (%2): 通知しました", self.run_notify().stderr)

    def test_missing_pane_is_logged_once_until_pending_count_changes(self):
        self.add_pointer("deepseek")
        self.assertIn("保留 1 件", self.run_notify().stderr)
        self.assertNotIn("pane が見つからない", self.run_notify().stderr)
        self.add_pointer("deepseek", "repo-pr2-bbbbbbbb-codex.txt")
        self.assertIn("保留 2 件", self.run_notify().stderr)

    def test_codex_interpreter_launches_are_found(self):
        fake_ps = Path(self.env["PATH"].split(":", 1)[0]) / "ps"
        fake_ps.write_text(
            '#!/bin/sh\ncase "$4" in\n'
            "  111) printf '%s\\n' '411 codex orchestrator';;\n"
            '  222) printf \'%s\\n\' "422 $CODEX_ARGS";;\n'
            "esac\n", encoding="utf-8",
        )
        fake_ps.chmod(0o755)
        for command in ("node /x/bin/codex.js", "bash /x/bin/codex", "/usr/local/bin/codex"):
            with self.subTest(command=command):
                self.add_pointer("codex", f"repo-pr{len(command)}-aaaaaaaa-claude.txt")
                result = self.run_notify_with_codex_args(command)
                self.assertIn("codex (%2): 通知しました", result.stderr)

    def test_deepseek_wrapper_is_found_from_provider_environment(self):
        fake_ps = Path(self.env["PATH"].split(":", 1)[0]) / "ps"
        fake_ps.write_text(
            "#!/bin/sh\ncase \"$4\" in\n"
            "  111) printf '%s\\n' '411 codex orchestrator';;\n"
            "  222) printf '%s\\n' '422 claude';;\n"
            "esac\n", encoding="utf-8",
        )
        fake_ps.chmod(0o755)
        proc = self.proc_root / "422"
        (proc / "environ").write_bytes(b"CROSS_REVIEW_AGENT=deepseek\0AGENT_WORKFLOW_PROVIDER=deepseek\0")
        pointer = self.add_pointer("deepseek")
        result = self.run_notify()
        self.assertIn("deepseek (%2): 通知しました（1 件）", result.stderr)
        self.assertNotIn("pane が見つからない", result.stderr)
        self.assertTrue(Path(str(pointer) + ".notified").exists())

    def test_deepseek_wrapper_is_not_a_claude_notification_target(self):
        fake_ps = Path(self.env["PATH"].split(":", 1)[0]) / "ps"
        fake_ps.write_text(
            "#!/bin/sh\ncase \"$4\" in\n"
            "  111) printf '%s\\n' '411 codex orchestrator';;\n"
            "  222) printf '%s\\n' '422 claude';;\n"
            "esac\n", encoding="utf-8",
        )
        fake_ps.chmod(0o755)
        proc = self.proc_root / "422"
        (proc / "environ").write_bytes(b"CROSS_REVIEW_AGENT=deepseek\0")
        pointer = self.add_pointer("claude")
        result = self.run_notify()
        self.assertIn("claude", result.stderr)
        self.assertIn("pane が見つからない", result.stderr)
        self.assertFalse(Path(str(pointer) + ".notified").exists())

    def gemini_pane(self, screen):
        fake_bin = Path(self.env["PATH"].split(":", 1)[0])
        (fake_bin / "ps").write_text(
            "#!/bin/sh\ncase \"$4\" in\n"
            "  111) printf '%s\\n' '411 codex orchestrator';;\n"
            "  222) printf '%s\\n' '422 node /x/bin/gemini';;\n"
            "esac\n", encoding="utf-8",
        )
        (fake_bin / "tmux").write_text(
            "#!/bin/sh\ncase \"$1\" in\n"
            "  list-panes) printf '%s\\n' '%1 111 provider' '%2 222';;\n"
            "  capture-pane) cat \"$SCREEN\";;\n"
            "  send-keys) printf '%s\\n' \"$*\" >> \"$TMUX_LOG\";;\n"
            "esac\n", encoding="utf-8",
        )
        screen_file = Path(self.temp.name) / "screen.txt"
        screen_file.write_text(screen, encoding="utf-8")
        self.env["SCREEN"] = str(screen_file)
        (self.proc_root / "422" / "environ").write_bytes(b"GEMINI_CLI=1\0AGENT_WORKFLOW_PROVIDER=gemini\0")

    def test_idle_gemini_pane_receives_its_review(self):
        self.gemini_pane("> Type your message or @path/to/file\n")
        pointer = self.add_pointer("gemini")
        result = self.run_notify()
        self.assertIn("gemini (%2): 通知しました（1 件）", result.stderr)
        self.assertTrue(Path(str(pointer) + ".notified").exists())
        self.assertIn("send-keys", self.tmux_log.read_text(encoding="utf-8"))

    def test_busy_gemini_pane_is_held(self):
        self.gemini_pane("⠏ Reading files (esc to cancel, 12s)\n> Type your message or @path/to/file\n")
        pointer = self.add_pointer("gemini")
        result = self.run_notify()
        self.assertIn("gemini (%2): 作業中か入力中", result.stderr)
        self.assertFalse(Path(str(pointer) + ".notified").exists())
        self.assertFalse(self.tmux_log.exists())

    def test_gemini_pane_is_not_a_claude_target(self):
        self.gemini_pane("> Type your message or @path/to/file\n")
        pointer = self.add_pointer("claude")
        result = self.run_notify()
        self.assertIn("pane が見つからない", result.stderr)
        self.assertFalse(Path(str(pointer) + ".notified").exists())

    def run_notify_with_codex_args(self, command):
        env = dict(self.env, CODEX_ARGS=command)
        return subprocess.run(["bash", str(ROOT / "cross-review/notify.sh")], env=env,
                              capture_output=True, text=True, check=True)


if __name__ == "__main__":
    unittest.main()
