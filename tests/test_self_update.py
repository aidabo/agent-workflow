import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/self-update.sh"


GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
GIT_ENV.pop("AGENT_WORKFLOW_NO_SELF_UPDATE", None)


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, env=GIT_ENV).stdout.strip()


class SelfUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.env = GIT_ENV
        self.origin = base / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True, env=GIT_ENV)
        self.author = base / "author"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.author)], check=True, capture_output=True, env=GIT_ENV)
        (self.author / "a.txt").write_text("1\n")
        git(self.author, "add", "a.txt"); git(self.author, "commit", "-qm", "one"); git(self.author, "push", "-q", "origin", "HEAD:main")
        self.shared = base / "shared"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.shared)], check=True, capture_output=True, env=GIT_ENV)

    def merge_upstream(self):
        (self.author / "a.txt").write_text("2\n")
        git(self.author, "commit", "-qam", "two"); git(self.author, "push", "-q", "origin", "HEAD:main")

    def run_script(self, **extra):
        return subprocess.run(["bash", str(SCRIPT), str(self.shared)], env=dict(self.env, **extra),
                              capture_output=True, text=True, check=True).stdout

    def test_clean_main_is_fast_forwarded(self):
        self.merge_upstream()
        out = self.run_script()
        self.assertIn("更新しました（1 件", out)
        self.assertEqual((self.shared / "a.txt").read_text(), "2\n")

    def test_up_to_date_prints_nothing(self):
        self.assertEqual(self.run_script(), "")

    def test_local_change_is_kept(self):
        self.merge_upstream()
        (self.shared / "a.txt").write_text("mine\n")
        out = self.run_script()
        self.assertIn("手の変更がある", out)
        self.assertEqual((self.shared / "a.txt").read_text(), "mine\n")

    def test_untracked_file_does_not_block(self):
        self.merge_upstream()
        (self.shared / "notes.txt").write_text("x\n")
        self.assertIn("更新しました", self.run_script())

    def test_other_branch_is_not_touched(self):
        self.merge_upstream()
        git(self.shared, "switch", "-q", "-c", "work")
        self.assertIn("main でない（work）", self.run_script())
        self.assertEqual((self.shared / "a.txt").read_text(), "1\n")

    def test_diverged_main_is_not_touched(self):
        self.merge_upstream()
        (self.shared / "b.txt").write_text("local\n")
        git(self.shared, "add", "b.txt"); git(self.shared, "commit", "-qm", "local")
        self.assertIn("早送りできない", self.run_script())
        self.assertEqual((self.shared / "a.txt").read_text(), "1\n")

    def test_untracked_file_in_the_way_reports_git_reason(self):
        (self.author / "new.txt").write_text("theirs\n")
        git(self.author, "add", "new.txt"); git(self.author, "commit", "-qm", "new"); git(self.author, "push", "-q", "origin", "HEAD:main")
        (self.shared / "new.txt").write_text("mine\n")
        out = self.run_script()
        self.assertIn("更新できない — ", out)
        self.assertNotIn("独自の commit", out)
        self.assertEqual((self.shared / "new.txt").read_text(), "mine\n")

    def test_opt_out(self):
        self.merge_upstream()
        self.assertEqual(self.run_script(AGENT_WORKFLOW_NO_SELF_UPDATE="1"), "")
        self.assertEqual((self.shared / "a.txt").read_text(), "1\n")


if __name__ == "__main__":
    unittest.main()
