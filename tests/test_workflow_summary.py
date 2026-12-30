import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_workflow.workflow_summary import render_workflow_summary


class WorkflowSummaryTests(unittest.TestCase):
    def test_renders_requirement_plan_and_task_for_users(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            for kind in ("requirements", "plans", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({
                "requirement_id": "req-1", "status": "clarified", "background": "背景",
                "problem": "問題", "desired_outcome": "成果", "risk_level": "low",
                "scope": ["画面"], "non_goals": ["deploy"], "constraints": ["互換性"],
                "acceptance_criteria": ["test succeeds"],
            }))
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "requirement_id": "req-1", "title": "計画",
                "status": "approved", "task_ids": ["task-1"],
            }))
            (root / "tasks/task-1.json").write_text(json.dumps({
                "task_id": "task-1", "summary": "実装", "goal": "完成",
                "next_action": "test", "agent": "codex", "phase": "coding",
                "state": "busy", "task_status": "in_progress",
                "depends_on": ["source"],
                "acceptance_criteria": ["test succeeds"],
            }))
            result = render_workflow_summary(root, "plan-1")
            self.assertEqual(result["task_count"], 1)
            for expected in ("# Workflow summary: 計画", "## 仕様", "成果", "## Task", "`task-1`", "agent: codex", "depends_on: source"):
                self.assertIn(expected, result["markdown"])

    def test_summary_shows_stop_reason_missing_reviewers_and_docs_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            for kind in ("requirements", "plans", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({"requirement_id": "req-1"}))
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "requirement_id": "req-1", "status": "draft",
                "ai_review": {"status": "needs_human", "missing_reviewers": ["codex", "claude"]},
                "workflow_automation": {"blocked": {
                    "reason": "docs PR merged before cross-review was fully approved"}},
            }))
            markdown = render_workflow_summary(root, "plan-1")["markdown"]
            self.assertIn("停止理由: レビュー完了前に docs PR がマージされた"
                          "（docs PR merged before cross-review was fully approved）", markdown)
            self.assertIn("未完了review: codex, claude", markdown)
            self.assertIn("docs PR: docs PR未作成", markdown)

    def test_requires_plan_when_multiple_plans_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            for plan_id in ("plan-1", "plan-2"):
                (root / f"plans/{plan_id}.json").write_text(json.dumps({"plan_id": plan_id, "requirement_id": "req-1"}))
            with self.assertRaisesRegex(ValueError, "requires --plan-id"):
                render_workflow_summary(root)

    def test_external_adopted_plan_does_not_change_summary_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            for kind in ("requirements", "plans", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({"requirement_id": "req-1", "status": "clarified"}))
            (root / "plans/workflow-plan.json").write_text(json.dumps({
                "plan_id": "workflow-plan", "requirement_id": "req-1", "status": "approved", "task_ids": [],
            }))
            (root / "plans/external-plan.json").write_text(json.dumps({
                "plan_id": "external-plan", "status": "approved", "external_source": {"project": "social"},
                "task_ids": [],
            }))

            result = render_workflow_summary(root)
            self.assertIn("workflow-plan", result["markdown"])
            with self.assertRaisesRegex(ValueError, "external adopted plan"):
                render_workflow_summary(root, "external-plan")

    def test_rejects_non_object_plan_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan-1.json").write_text("[]")
            with self.assertRaisesRegex(ValueError, "not a JSON object"):
                render_workflow_summary(root, "plan-1")

    def test_malformed_depends_on_is_rendered_as_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            for kind in ("requirements", "plans", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({"requirement_id": "req-1", "status": "clarified"}))
            (root / "plans/plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "requirement_id": "req-1", "task_ids": ["task-1"]}))
            (root / "tasks/task-1.json").write_text(json.dumps({"task_id": "task-1", "depends_on": "source"}))
            result = render_workflow_summary(root, "plan-1")
            self.assertIn("depends_on: なし", result["markdown"])
