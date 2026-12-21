#!/usr/bin/env python3
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[1]
COMMAND = ROOT / "bin" / "agent-workflow"


class TmuxWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.home = self.base / "home"
        self.bin = self.base / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        fake_tmux = self.bin / "tmux"
        fake_tmux.write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  -V) echo \"${FAKE_TMUX_VERSION:-tmux 3.3a}\" ;;\n"
            "  list-keys) echo \"${FAKE_TMUX_BINDING:-bind-key -T prefix L switch-client -l}\" ;;\n"
            "  *) exit 1 ;;\n"
            "esac\n"
        )
        fake_tmux.chmod(0o755)

    def tearDown(self):
        self.temp.cleanup()

    def run_workflow(self, *args, **extra_env):
        env = os.environ.copy()
        env.pop("TMUX", None)
        for name in ("HELPER_BIN_DIR", "OH_MY_TMUX_DIR", "OH_MY_TMUX_REPO"):
            env.pop(name, None)
        env.update({"HOME": str(self.home), "PATH": f"{self.bin}:{env['PATH']}"})
        env.update(extra_env)
        return subprocess.run(
            [str(COMMAND), *args], env=env, text=True, capture_output=True
        )

    def test_tmux_check_reports_missing_links_without_creating_them(self):
        result = self.run_workflow("tmux", "check")
        self.assertEqual(result.returncode, 1)
        self.assertIn(".tmux.conf.local がリポジトリ", result.stdout)
        self.assertFalse((self.home / ".tmux.conf.local").exists())

    def test_tmux_check_rejects_old_tmux(self):
        result = self.run_workflow("tmux", "check", FAKE_TMUX_VERSION="tmux 3.1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("3.2", result.stdout)

    def test_tmux_check_reports_missing_tmux(self):
        isolated_bin = self.base / "no-tmux-bin"
        isolated_bin.mkdir()
        for name in ("bash", "dirname", "readlink", "sed", "grep", "date", "mkdir", "ln", "mv"):
            target = shutil.which(name)
            if target:
                (isolated_bin / name).symlink_to(target)
        env = os.environ.copy()
        env.pop("TMUX", None)
        env.update({"HOME": str(self.home), "PATH": str(isolated_bin)})
        result = subprocess.run(
            [str(COMMAND), "tmux", "check"], env=env, text=True, capture_output=True
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("tmux がありません", result.stdout)

    def test_tmux_check_checks_active_prefix_l_binding(self):
        result = self.run_workflow(
            "tmux", "check", TMUX="test-session,1,0", FAKE_TMUX_BINDING="bind-key -T prefix L resize-pane -R"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Prefix + L", result.stdout)

    def test_tmux_check_accepts_correct_active_prefix_l_binding(self):
        self.prepare_valid_install()
        result = self.run_workflow("tmux", "check", TMUX="test-session,1,0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Prefix + L は switch-client -l です", result.stdout)

    def test_tmux_check_fails_when_required_helper_is_missing(self):
        self.prepare_valid_install(without={"fzf"})
        isolated_bin = self.base / "check-bin"
        isolated_bin.mkdir()
        for executable in self.bin.iterdir():
            if executable.name != "fzf":
                (isolated_bin / executable.name).symlink_to(executable)
        for name in ("env", "bash", "dirname", "readlink", "sed", "grep", "date", "mkdir", "ln", "mv"):
            target = shutil.which(name)
            if target:
                (isolated_bin / name).symlink_to(target)
        env = os.environ.copy()
        env.pop("TMUX", None)
        env.update({"HOME": str(self.home), "PATH": str(isolated_bin)})
        result = subprocess.run(
            [str(COMMAND), "tmux", "check"], env=env, text=True, capture_output=True
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("fzf がありません", result.stdout)

    def test_tmux_without_action_defaults_to_check(self):
        result = self.run_workflow("tmux")
        self.assertEqual(result.returncode, 1)
        self.assertIn(".tmux.conf.local がリポジトリ", result.stdout)

    def prepare_valid_install(self, without=()):
        (self.home / ".tmux.conf").write_text("# Oh my tmux\n")
        (self.home / ".tmux.conf.local").symlink_to(ROOT / "tmux/tmux.conf.local")
        local_bin = self.home / ".local/bin"
        local_bin.mkdir(parents=True)
        (local_bin / "tmux-agent-helper.sh").symlink_to(ROOT / "tmux/tmux-agent-helper.sh")
        for name in ("fzf", "perl", "lsof", "wl-paste", "wslpath", "powershell.exe"):
            if name in without:
                continue
            executable = self.bin / name
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o755)

    def test_tmux_install_creates_repository_links(self):
        self.prepare_valid_install()
        (self.home / ".tmux.conf.local").unlink()
        (self.home / ".local/bin/tmux-agent-helper.sh").unlink()
        result = self.run_workflow("tmux", "install")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.home / ".tmux.conf.local").is_symlink())
        self.assertEqual(
            (self.home / ".tmux.conf.local").resolve(), (ROOT / "tmux/tmux.conf.local").resolve()
        )
        self.assertTrue((self.home / ".local/bin/tmux-agent-helper.sh").is_symlink())

    def test_full_check_runs_tmux_check_after_config_validation(self):
        config = self.base / "config.sh"
        config.write_text('REPOS=("example|org/repo|/repo|/review")\n')
        gh = self.bin / "gh"
        gh.write_text("#!/bin/sh\nexit 0\n")
        gh.chmod(0o755)
        result = self.run_workflow("check", CROSS_REVIEW_CONFIG=str(config))
        self.assertEqual(result.returncode, 1)
        self.assertIn(".tmux.conf.local がリポジトリ", result.stdout)

    def test_unknown_tmux_action_is_usage_error(self):
        result = self.run_workflow("tmux", "remove")
        self.assertEqual(result.returncode, 64)


if __name__ == "__main__":
    unittest.main()
