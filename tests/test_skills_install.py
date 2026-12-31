import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_workflow import skills_install  # noqa: E402


class SkillsInstallTest(unittest.TestCase):
    def test_links_workspace_skills_into_installed_clis_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws, home = Path(tmp) / "ws", Path(tmp) / "home"
            skill = ws / "skills-repo" / "skills" / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: demo\n---\n")
            subprocess.run(["git", "init", "-q", str(ws / "skills-repo")], check=True)
            (home / ".codex/skills/mine").mkdir(parents=True)                       # the user's own skill
            (ws / "skills-repo/skills/mine").mkdir()
            (ws / "skills-repo/skills/mine/SKILL.md").write_text("x")
            which = lambda cli: "/bin/x" if cli == "codex" else None                 # only codex installed
            with patch.object(skills_install.Path, "home", return_value=home), \
                    patch.object(skills_install.shutil, "which", side_effect=which):
                self.assertEqual(skills_install.main(["--workspace", str(ws), "--yes"]), 0)
                self.assertEqual((home / ".codex/skills/demo").resolve(), skill.resolve())
                self.assertFalse((home / ".claude/skills/demo").exists())
                self.assertFalse((home / ".codex/skills/mine").is_symlink())          # left alone
                self.assertEqual(skills_install.main(["--workspace", str(ws), "--yes"]), 0)   # again: nothing to do
                elsewhere = Path(tmp) / "elsewhere" / "demo2"
                elsewhere.mkdir(parents=True)
                (ws / "skills-repo/skills/demo2").mkdir()
                (ws / "skills-repo/skills/demo2/SKILL.md").write_text("x")
                (home / ".codex/skills/demo2").symlink_to(elsewhere)                 # the user's own link
                skills_install.main(["--workspace", str(ws), "--yes"])
                self.assertEqual((home / ".codex/skills/demo2").resolve(), elsewhere.resolve())

    def test_quiet_links_new_skills_and_says_nothing_when_all_are_in(self):
        import io
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as tmp:
            ws, home = Path(tmp) / "ws", Path(tmp) / "home"
            skill = ws / "skills-repo" / "skills" / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("x")
            subprocess.run(["git", "init", "-q", str(ws / "skills-repo")], check=True)
            (home / ".claude/skills/mine").mkdir(parents=True)                      # the user's own skill
            (ws / "skills-repo/skills/mine").mkdir()
            (ws / "skills-repo/skills/mine/SKILL.md").write_text("x")
            which = lambda cli: "/bin/x" if cli == "claude" else None
            with patch.object(skills_install.Path, "home", return_value=home), \
                    patch.object(skills_install.shutil, "which", side_effect=which):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(skills_install.main(["--workspace", str(ws), "--quiet"]), 0)
                self.assertIn("1 件入れました（demo）", out.getvalue())
                self.assertEqual((home / ".claude/skills/demo").resolve(), skill.resolve())
                self.assertFalse((home / ".claude/skills/mine").is_symlink())          # never replaced
                out = io.StringIO()
                with redirect_stdout(out):
                    skills_install.main(["--workspace", str(ws), "--quiet"])
                self.assertEqual(out.getvalue(), "")                                    # nothing new: silent


if __name__ == "__main__":
    unittest.main()
