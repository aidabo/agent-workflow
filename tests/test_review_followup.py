import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cross-review"))

from followup import create_followup, review_evidence  # noqa: E402


class ReviewFollowupTests(unittest.TestCase):
    def make_workspace(self, *, mode="blocking", enabled=True):
        tmp = tempfile.TemporaryDirectory()
        workspace = Path(tmp.name)
        state = workspace / ".agent-workflow" / "state"
        for name in ("tasks", "plans", "review-followups"):
            (state / name).mkdir(parents=True)
        (workspace / "workflow.yaml").write_text(
            f"review_followup_mode: {mode}\ncontinue_after_review: {'true' if enabled else 'false'}\n",
            encoding="utf-8",
        )
        (state / "plans" / "plan-1.json").write_text(json.dumps({
            "plan_id": "plan-1", "status": "approved", "task_ids": ["task-source"],
        }), encoding="utf-8")
        (state / "tasks" / "task-source.json").write_text(json.dumps({
            "task_id": "task-source", "plan_id": "plan-1", "repo": "demo",
            "repo_dir": str(workspace / "source"), "branch": "feat/source",
            "purpose_key": "demo-work", "pr": 12, "task_status": "ready_for_review",
            "state": "waiting_user", "phase": "code_human_review",
        }), encoding="utf-8")
        report_dir = workspace / ".agent-workflow" / "reviews"
        report_dir.mkdir()
        source = workspace / "source"
        source.mkdir()
        subprocess.run(["git", "-C", str(source), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(source), "config", "user.email", "test@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(source), "config", "user.name", "Test"], check=True)
        (source / "README").write_text("source\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(source), "add", "README"], check=True)
        subprocess.run(["git", "-C", str(source), "commit", "-qm", "source"], check=True)
        head = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
        (state / f"demo-12-{head[:8]}-claude.done").touch()
        return tmp, workspace, state, report_dir, head[:8], head

    def test_creates_idempotent_task_from_blocking_report(self):
        tmp, workspace, state, report_dir, head_short, head = self.make_workspace()
        self.addCleanup(tmp.cleanup)
        report = report_dir / f"demo-pr12-{head_short}-claude.md"
        report.write_text(
            "# review\n- head: `deadbeef` / author: codex / reviewed: now\n\n"
            "## 判定\nCHANGES_REQUESTED — fix it\n## 指摘\n- [中] `src/a.py:1` — fix\n",
            encoding="utf-8",
        )
        args = type("Args", (), {
            "config": None, "report_dir": str(report_dir), "review_state_dir": str(state), "source_worktree": str(workspace / "source"), "github_repo": "owner/demo",
            "state_root": str(state), "repo": "demo", "pr": 12, "head": head, "head_short": head_short, "reviewers": ["claude"],
        })()
        first = create_followup(args)
        second = create_followup(args)
        self.assertTrue(first["created"])
        self.assertEqual(second["reason"], "already created")
        tasks = list((state / "tasks").glob("review-next-*.json"))
        self.assertEqual(len(tasks), 1)
        task = json.loads(tasks[0].read_text())
        self.assertEqual(task["base_head"], head)
        self.assertEqual(task["repo"], "owner/demo")
        self.assertEqual(task["source_repo_dir"], str(workspace / "source"))
        self.assertEqual(subprocess.check_output(["git", "-C", task["repo_dir"], "rev-parse", "HEAD"], text=True).strip(), head)
        self.assertEqual(task["plan_id"], "plan-1")

    def test_disabled_continuation_does_not_create_task(self):
        tmp, workspace, state, report_dir, head_short, head = self.make_workspace(enabled=False)
        self.addCleanup(tmp.cleanup)
        args = type("Args", (), {
            "config": None, "report_dir": str(report_dir), "review_state_dir": str(state), "source_worktree": str(workspace / "source"), "github_repo": "owner/demo",
            "state_root": str(state), "repo": "demo", "pr": 12, "head": head, "head_short": head_short, "reviewers": ["claude"],
        })()
        result = create_followup(args)
        self.assertFalse(result["created"])
        self.assertFalse(list((state / "tasks").glob("review-next-*.json")))

    def test_all_mode_accepts_proposal_only(self):
        tmp, workspace, state, report_dir, head_short, head = self.make_workspace(mode="all")
        self.addCleanup(tmp.cleanup)
        (report_dir / f"demo-pr12-{head_short}-claude.md").write_text(
            "## 判定\nAPPROVE — okay\n## 指摘\n- なし\n## 提案\n- [改善] `docs` — explain it\n",
            encoding="utf-8",
        )
        args = type("Args", (), {
            "config": None, "report_dir": str(report_dir), "review_state_dir": str(state), "source_worktree": str(workspace / "source"), "github_repo": "owner/demo",
            "state_root": str(state), "repo": "demo", "pr": 12, "head": head, "head_short": head_short, "reviewers": ["claude"],
        })()
        self.assertTrue(create_followup(args)["created"])

    def test_blocking_mode_distinguishes_approved_medium_and_high_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "demo-pr12-deadbeef-claude.md"
            (root / "demo-12-deadbeef-claude.done").touch()
            for verdict, severity, blocking in (
                ("APPROVE", "中", False),
                ("APPROVE", "高", True),
                ("COMMENT", "中", True),
            ):
                with self.subTest(verdict=verdict, severity=severity):
                    report.write_text(
                        f"## 判定\n{verdict}\n## 指摘\n- [{severity}] review finding\n",
                        encoding="utf-8",
                    )
                    result = review_evidence(root, root, "demo", 12, "deadbeef", "blocking", ["claude"])
                    self.assertEqual(bool(result["evidence"]), blocking)

    def test_existing_task_is_never_overwritten_when_event_is_missing(self):
        tmp, workspace, state, report_dir, head_short, head = self.make_workspace()
        self.addCleanup(tmp.cleanup)
        (report_dir / f"demo-pr12-{head_short}-claude.md").write_text("## 判定\nCHANGES_REQUESTED\n## 指摘\n- [中] fix\n", encoding="utf-8")
        task_path = state / "tasks" / f"review-next-demo-12-{head_short}.json"
        task_path.write_text(json.dumps({"task_id": task_path.stem, "state": "busy", "task_status": "in_progress", "agent": "codex"}), encoding="utf-8")
        args = type("Args", (), {
            "config": None, "report_dir": str(report_dir), "review_state_dir": str(state), "source_worktree": str(workspace / "source"), "github_repo": "owner/demo",
            "state_root": str(state), "repo": "demo", "pr": 12, "head": head, "head_short": head_short, "reviewers": ["claude"],
        })()
        result = create_followup(args)
        self.assertEqual(result["reason"], "already created")
        self.assertEqual(json.loads(task_path.read_text())["state"], "busy")
        self.assertTrue((state / "review-followups" / f"demo-12-{head_short}.json").exists())


if __name__ == "__main__":
    unittest.main()
