import os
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
                self.assertIn("1 個入れました（demo）", out.getvalue())
                self.assertEqual((home / ".claude/skills/demo").resolve(), skill.resolve())
                self.assertFalse((home / ".claude/skills/mine").is_symlink())          # never replaced
                out = io.StringIO()
                with redirect_stdout(out):
                    skills_install.main(["--workspace", str(ws), "--quiet"])
                self.assertEqual(out.getvalue(), "")                                    # nothing new: silent


class AgentStartLinksSkillsTest(unittest.TestCase):
    """`agent-workflow agent` links the workspace skills before it starts the panes."""

    def start(self, extra_env: dict[str, str]) -> tuple[subprocess.CompletedProcess, Path]:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        tmp = Path(holder.name)
        fake = tmp / "bin"
        fake.mkdir()
        for name in ("tmux", "claude", "gh", "flock"):       # stand-ins; codex is not "installed"
            (fake / name).write_text("#!/bin/sh\nexit 0\n")
            (fake / name).chmod(0o755)
        ws = tmp / "ws"
        skill = ws / "skrepo" / "skills" / "demo"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("x")
        subprocess.run(["git", "init", "-q", str(ws / "skrepo")], check=True)
        (ws / "agents.yaml").write_text("agents: []\n")         # no panes: the start stops right after the setup
        (tmp / "config.sh").write_text('REPOS=("a|org/a|/x|/y")\n')
        path = ":".join(p for p in os.environ["PATH"].split(":") if not (Path(p) / "codex").exists())
        env = {**os.environ, "HOME": str(tmp / "home"), "PATH": f"{fake}:{path}", "AGENTS_PROJECT_ROOT": str(ws),
               "CROSS_REVIEW_CONFIG": str(tmp / "config.sh"), "AGENT_WORKFLOW_NO_CRON": "1", **extra_env}
        env.pop("TMUX", None)
        result = subprocess.run([str(Path(__file__).resolve().parents[1] / "bin/agent-workflow"), "agent"],
                                capture_output=True, text=True, env=env, timeout=60)
        return result, tmp / "home" / ".claude/skills/demo"

    def test_agent_start_links_the_workspace_skills(self):
        result, link = self.start({})
        self.assertEqual(link.resolve(), link.parent.parent.parent.parent.joinpath("ws/skrepo/skills/demo").resolve(),
                         result.stdout + result.stderr)
        self.assertIn("skill を 1 個入れました（demo）", result.stdout)

    def test_agent_start_can_skip_skills(self):
        result, link = self.start({"AGENT_WORKFLOW_NO_SKILLS": "1"})
        self.assertFalse(link.exists(), result.stdout)


if __name__ == "__main__":
    unittest.main()
