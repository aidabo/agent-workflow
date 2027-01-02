import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.monitor_data import agent_current_tasks, display_width, format_orchestrator_lines, format_task_lines, interview_attention_lines, merged_before_review_complete, task_dependency_done, task_records, workflow_artifact_lines, workflow_attention_entries, workflow_display_id, workflow_docs_location, workflow_flow_line, workflow_human_action_line, workflow_list_lines, workflow_pipeline_lines, workflow_plan_label, workflow_selected_plan, workflow_table_widths, workflow_warning_line


def attention_lines(requirements, plans, tasks, width, auto_assign_enabled=True):
    entries = workflow_attention_entries(requirements, plans, tasks, width, auto_assign_enabled)
    return [line for detail in entries.values() for line in detail]


class MonitorDataTests(unittest.TestCase):
    def test_task_dependency_done_matches_merge_and_closed_unmerged_scheduler_gates(self):
        records = {
            "waiting": {"task_id": "waiting", "state": "done", "task_status": "done", "merge_waiting": True},
            "legacy-pr": {"task_id": "legacy-pr", "state": "done", "task_status": "done", "pr": 42},
            "closed": {"task_id": "closed", "state": "done", "task_status": "done", "pr_outcome": "closed_unmerged"},
            "replacement": {"task_id": "replacement", "state": "done", "task_status": "done", "merged_at": "now"},
        }
        self.assertFalse(task_dependency_done("waiting", records))
        self.assertFalse(task_dependency_done("legacy-pr", records))
        self.assertFalse(task_dependency_done("closed", records))
        records["closed"]["superseded_by"] = "replacement"
        self.assertTrue(task_dependency_done("closed", records))
        records["waiting"]["merged_at"] = "now"
        self.assertTrue(task_dependency_done("waiting", records))

    def test_external_adopted_plan_does_not_replace_active_workflow_plan(self):
        selected = workflow_selected_plan([
            {"plan_id": "workflow-plan", "status": "draft", "updated_at": "2026-12-01"},
            {"plan_id": "adopted-plan", "status": "approved", "updated_at": "2026-12-19", "external_source": {"project": "social"}},
        ], [])
        self.assertEqual(selected["plan_id"], "workflow-plan")
    def test_workflow_warning_names_human_stop_and_missing_evidence(self):
        line = workflow_warning_line([
            {
                "plan_id": "plan-interview-1234567890",
                "status": "draft",
                "updated_at": "2026-12-14T10:00:00Z",
                "ai_review": {
                    "status": "pending",
                    "fanout": {"status": "needs_human"},
                    "verifier_findings": [
                        "missing verification-matrix.md and provider-feasibility.md",
                        "security-decision.md is required",
                    ],
                },
            }
        ])
        self.assertIn("⚠ WARNING 人の判断が必要", line)
        self.assertIn("verification-matrix.md,provider-feasibility.md,security-decision.md", line)
        self.assertIn("次=指摘を確認してplan-workを再開", line)

    def test_workflow_warning_puts_plan_title_before_id(self):
        line = workflow_warning_line([{
            "plan_id": "plan-interview-2c874345-152d-436b-9637-d59504cb8219",
            "title": "GitHub App の利用計画",
            "status": "draft",
            "ai_review": {"status": "needs_human", "critic_findings": ["確認が必要"]},
        }])
        self.assertLess(line.index("GitHub App"), line.index("plan:2c874345"))
        self.assertNotIn("plan-interview-2c874345", line)
        plan_id = "plan-interview-12345678901234"
        line = workflow_warning_line([{
            "plan_id": plan_id, "title": "GitHub App", "status": "draft",
            "ai_review": {"status": "needs_human", "critic_findings": ["確認が必要"]},
        }])
        self.assertIn(plan_id, line)

    def test_narrow_monitor_keeps_pipeline_stage_and_warning_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "pipeline").mkdir(parents=True)
            requirement = {"requirement_id": "req-long", "status": "clarified", "confirmation_status": "confirmed",
                           "desired_outcome": "計画設計確認" * 12}
            plan = {"plan_id": "plan-interview-12345678901234", "requirement_id": "req-long",
                    "title": "計画設計確認" * 12, "status": "draft",
                    "ai_review": {"status": "needs_human", "critic_findings": ["missing verification-matrix.md"]}}
            for width in (100, 120):
                pipeline = workflow_pipeline_lines(root, [requirement], [plan], [], max_rows=3, width=width)
                with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((width, 24))):
                    lines = format_orchestrator_lines(root=root, records=[], requirements=[requirement],
                                                      plan_records=[plan], pipeline_lines=pipeline, include_flow=False)
                stage = next(line for line in lines if "  pipeline:" in line)
                warning = next(line for line in lines if "⚠ WARNING" in line)
                self.assertIn("PlanReview", stage)
                self.assertIn("verification", warning)
                self.assertIn("次=plan-work再開", warning)
                self.assertIn(plan["plan_id"], warning)
                self.assertTrue(all(display_width(line) <= width for line in lines))
            self.assertLessEqual(display_width(workflow_plan_label(plan, 42, id_limit=30)), 42)
            dirty = dict(plan, ai_review={"status": "needs_human", "critic_findings": [
                "docs PR creation failed: target repository worktree is dirty"]})
            warning = workflow_warning_line([dirty], width=100)
            self.assertIn("worktree is dirty", warning)
            self.assertIn("次=docs PR再試行", warning)
            self.assertIn("docs PR creation failed: target repository worktree is dirty",
                          workflow_warning_line([dirty], width=200))
            narrow_warning = workflow_warning_line([plan], width=71)
            self.assertLessEqual(display_width(narrow_warning), 71)
            self.assertIn("次=plan-work再開", narrow_warning)
            source_finding = dict(plan, ai_review={"status": "needs_human", "critic_findings": [
                "src/app.py: missing test coverage for workflow status"]})
            self.assertIn("src/app.py", workflow_warning_line([source_finding], width=100))

    def test_workflow_warning_preserves_worktree_recovery_details(self):
        plans = [{
            "plan_id": "plan-ghapp",
            "status": "draft",
            "updated_at": "2026-12-14T10:00:00Z",
            "ai_review": {
                "status": "needs_human",
                "critic_findings": [
                    "dirty_files=src/a.py,docs/b.md; next=commit or stash then retry workflow-pipeline-advance; repo=/workspace/agent-workflow; branch=main; expected_docs_worktree=/workspace/agent-workflow-workflow-plan-ghapp; expected_docs_branch=docs/workflow-plan-ghapp"
                ],
            },
            "workflow_automation": {
                "blocked": {
                    "reason": "dirty_files=src/a.py,docs/b.md; next=commit or stash then retry workflow-pipeline-advance; repo=/workspace/agent-workflow; branch=main; expected_docs_worktree=/workspace/agent-workflow-workflow-plan-ghapp; expected_docs_branch=docs/workflow-plan-ghapp",
                    "retryable": True,
                },
            },
        }]
        line = workflow_warning_line(plans)
        self.assertIn("dirty_files=src/a.py,docs/b.md", line)
        self.assertIn("next=commit or stash then retry", line)
        self.assertIn("expected_docs_worktree=/workspace/agent-workflow-workflow-plan-ghapp", line)
        self.assertIn("expected_docs_branch=docs/workflow-plan-ghapp", line)
        action = workflow_human_action_line(plans)
        self.assertIn("dirty fileをcommit/stashして再試行", action)
        self.assertIn("次=docs PR再試行", workflow_warning_line(plans, width=120))

    def test_compact_workflow_warning_keeps_dirty_file_cause(self):
        plan = {"plan_id": "plan-ghapp", "title": "GitHub App", "status": "draft",
                "ai_review": {"status": "needs_human", "critic_findings": [
                    "docs PR creation failed: dirty_files=docs/a.md,src/b.py; next=commit or stash; "
                    "repo=/workspace/agent-workflow; expected_docs_branch=docs/workflow-plan-ghapp"]}}
        for width in (100, 120):
            line = workflow_warning_line([plan], width=width)
            self.assertIn("dirty_files=", line)
            self.assertIn("次=docs PR再試行", line)
            self.assertLessEqual(display_width(line), width)

    def test_workflow_warning_prefers_current_blocked_reason(self):
        plan = {"plan_id": "plan-current", "status": "draft",
                "ai_review": {"status": "needs_human", "critic_findings": ["old review finding"]},
                "workflow_automation": {"blocked": {"reason": "docs PR creation failed: dirty_files=docs/current.md"}}}
        line = workflow_warning_line([plan])
        self.assertIn("dirty_files=docs/current.md", line)
        self.assertNotIn("old review finding", line)

    def test_workflow_warning_tolerates_malformed_findings_and_finds_older_stopped_plan(self):
        line = workflow_warning_line([
            {"plan_id": "new-plan", "status": "draft", "updated_at": "2026-12-14T11:00:00Z", "ai_review": {"status": "pending", "critic_findings": None}},
            {"plan_id": "old-plan", "status": "draft", "updated_at": "2026-12-14T10:00:00Z", "ai_review": {"status": "needs_human", "verifier_findings": "not-a-list"}},
        ])
        self.assertIn("plan=old-plan", line)

        malformed = workflow_warning_line([
            {"plan_id": "malformed", "status": "draft", "updated_at": "2026-12-14T12:00:00Z", "ai_review": {"status": "pending", "critic_findings": "not-a-list"}},
        ])
        self.assertIn("plan=malformed", malformed)

    def test_workflow_warning_clears_after_review_approval_even_if_fanout_stays_needs_human(self):
        self.assertIsNone(workflow_warning_line([
            {
                "plan_id": "approved-plan",
                "status": "draft",
                "updated_at": "2026-12-14T12:00:00Z",
                "ai_review": {"status": "approved", "fanout": {"status": "needs_human"}, "critic_findings": [], "verifier_findings": []},
            }
        ]))

    def test_workflow_human_action_line_shows_safe_natural_guidance_and_copyable_command(self):
        line = workflow_human_action_line([{
            "plan_id": "plan-1",
            "status": "draft",
            "updated_at": "2026-12-14T12:00:00Z",
            "ai_review": {"status": "changes_requested", "verifier_findings": ["missing evidence"]},
        }])
        self.assertIn("agent完了後に内容確認", line)
        self.assertIn("@orch status", line)
        self.assertNotIn("plan approve", line)

    def test_workflow_human_action_line_targets_the_warning_plan_not_a_similar_id(self):
        line = workflow_human_action_line([
            {"plan_id": "plan-12", "status": "draft", "updated_at": "2026-12-14T12:00:00Z", "ai_review": {"status": "changes_requested", "verifier_findings": ["blocked"]}},
            {"plan_id": "plan-1", "status": "draft", "updated_at": "2026-12-14T11:00:00Z", "ai_review": {"status": "pending", "verifier_findings": []}},
        ])
        self.assertIn("@orch status", line)

    def test_retryable_workflow_block_shows_plan_scoped_retry_command(self):
        line = workflow_human_action_line([{
            "plan_id": "plan-12", "status": "draft",
            "ai_review": {"status": "needs_human", "critic_findings": ["docs PR creation failed"]},
            "workflow_automation": {"blocked": {"reason": "docs PR creation failed", "retryable": True}},
        }])
        self.assertIn("docs PR creation failed", line)
        self.assertIn("--retry --plan-id plan-12", line)

    def test_merged_or_review_limited_block_does_not_suggest_retry(self):
        line = workflow_human_action_line([{
            "plan_id": "plan-1", "status": "draft",
            "ai_review": {"status": "needs_human", "critic_findings": ["docs PR merged before review"]},
            "workflow_automation": {"blocked": {"reason": "docs PR merged before cross-review approval"}},
        }])
        self.assertIn("@orch status", line)
        self.assertNotIn("--retry", line)

    def test_merged_review_action_keeps_full_plan_command_in_narrow_frame(self):
        plan_id = "plan-interview-01234567-89ab-cdef-0123-456789abcdef"
        plan = {"plan_id": plan_id, "status": "draft", "ai_review": {
            "status": "needs_human", "pr_state": "MERGED", "missing_reviewers": ["codex"]},
            "workflow_automation": {"blocked": {"source": "plan_review", "head_sha": "a" * 40,
                                                  "retryable": False}}}
        with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((120, 24))):
            lines = format_orchestrator_lines(records=[], plan_records=[plan], include_flow=False)
        action = next(line for line in lines if line.startswith("  人の操作: 確認: @orch summary"))
        self.assertIn(plan_id, action)
        self.assertLess(action.index(plan_id), action.index("| 次="))
        self.assertLessEqual(display_width(action), 120)

    def test_workflow_table_widths_expand_into_wide_terminal(self):
        self.assertEqual(workflow_table_widths(112), (28, 28, 40))
        wide = workflow_table_widths(160)
        self.assertGreater(wide[0], 28)
        self.assertGreater(wide[1], 28)
        self.assertGreater(wide[2], 40)

    def test_workflow_flow_line_shows_interview_plan_task_and_provider(self):
        line = workflow_flow_line(
            [{"requirement_id": "req-1", "status": "clarified", "confirmation_status": "confirmed"}],
            [{"plan_id": "plan-1", "requirement_id": "req-1", "status": "draft", "ai_review": {"status": "pending"}}],
            [{"plan_id": "plan-1", "task_id": "task-1", "task_status": "ready", "agent": None}],
        )
        self.assertIn("interview(要件)[confirmed]", line)
        self.assertIn("plan(計画)[draft/pending]", line)
        self.assertIn("task[ready]", line)
        self.assertIn("provider[未割当]", line)

    def test_workflow_flow_and_artifacts_follow_the_active_plan_work(self):
        from agent_workflow.monitor_data import workflow_artifact_lines, workflow_flow_line
        plans = [
            {"plan_id": "relay", "requirement_id": "relay-req", "title": "Relay", "status": "approved",
             "updated_at": "2026-12-15T09:00:00Z"},
            {"plan_id": "workflow", "requirement_id": "workflow-req", "title": "Workflow", "status": "draft",
             "updated_at": "2026-12-14T09:00:00Z"},
        ]
        tasks = [
            {"plan_id": "workflow", "task_id": "plan-work-review", "plan_work": True,
             "state": "busy", "task_status": "in_progress", "updated_at": "2026-12-15T09:30:00Z"},
            {"plan_id": "workflow", "task_id": "workflow-task", "summary": "Workflow task",
             "state": "idle", "task_status": "ready"},
            {"plan_id": "relay", "task_id": "relay-task", "summary": "Relay task",
             "state": "idle", "task_status": "ready"},
            {"task_id": "legacy", "summary": "legacy task", "state": "busy", "task_status": "in_progress"},
        ]
        flow = workflow_flow_line(
            [{"requirement_id": "workflow-req", "confirmation_status": "confirmed"},
             {"requirement_id": "relay-req", "confirmation_status": "confirmed"}],
            plans, tasks,
        )
        rows = workflow_artifact_lines(
            [{"requirement_id": "workflow-req", "desired_outcome": "Workflow outcome"},
             {"requirement_id": "relay-req", "desired_outcome": "Relay outcome"}],
            plans, tasks,
        )
        self.assertIn("plan(計画)[draft]", flow)
        self.assertIn("Workflow task", "\n".join(rows))
        self.assertNotIn("Relay task", "\n".join(rows))
        self.assertIn("legacy task", "\n".join(rows))
        self.assertEqual(display_width(rows[0].split("│")[0]), display_width(rows[1].split("│")[0]))

    def test_workflow_artifact_rows_preserve_legacy_tasks_without_plan_id(self):
        from agent_workflow.monitor_data import workflow_artifact_lines
        lines = workflow_artifact_lines(
            [{"requirement_id": "req", "desired_outcome": "Current requirement"}],
            [{"plan_id": "current", "requirement_id": "req", "title": "Current plan", "status": "draft"}],
            [{"plan_id": "current", "task_id": "planned", "summary": "Planned task", "task_status": "ready"},
             {"task_id": "legacy", "summary": "legacy task", "state": "busy", "task_status": "in_progress"}],
        )
        self.assertIn("legacy task", "\n".join(lines))
        self.assertEqual(lines[1].split("│")[1].strip(), "Current plan")
        self.assertEqual(lines[2].split("│")[1].strip(), "legacy")
        self.assertEqual(display_width(lines[0].split("│")[0]), display_width(lines[1].split("│")[0]))

    def test_workflow_artifact_rows_repeat_group_marker_after_page_offset(self):
        from agent_workflow.monitor_data import workflow_artifact_lines
        lines = workflow_artifact_lines(
            [{"requirement_id": "req", "desired_outcome": "Current requirement"}],
            [{"plan_id": "current", "requirement_id": "req", "title": "Current plan", "status": "draft"}],
            [{"plan_id": "current", "task_id": "planned-1", "summary": "First", "task_status": "ready"},
             {"plan_id": "current", "task_id": "planned-2", "summary": "Second", "task_status": "ready"}],
            max_tasks=1, task_offset=1,
        )
        self.assertEqual(lines[1].split("│")[1].strip(), "Current plan")

    def test_workflow_artifact_rows_hide_completed_tasks(self):
        from agent_workflow.monitor_data import workflow_artifact_lines
        lines = workflow_artifact_lines(
            [{"requirement_id": "req", "desired_outcome": "Current requirement"}],
            [{"plan_id": "current", "requirement_id": "req", "title": "Current plan", "status": "approved"}],
            [{"plan_id": "current", "task_id": "done-task", "summary": "Completed work",
              "state": "done", "task_status": "done"}],
        )
        self.assertNotIn("Completed work", "\n".join(lines))
        self.assertNotIn("done-task", "\n".join(lines))

    def test_workflow_artifact_lines_show_requirement_and_plan_once_for_task_group(self):
        lines = workflow_artifact_lines(
            [{"requirement_id": "req", "desired_outcome": "SNS relay"}],
            [{"plan_id": "plan", "requirement_id": "req", "title": "Relay plan", "status": "draft"}],
            [{"plan_id": "plan", "task_id": "task-1", "summary": "Runner", "updated_at": "2026-02-02"},
             {"plan_id": "plan", "task_id": "task-2", "summary": "Consumer", "updated_at": "2026-02-01"}],
            max_tasks=2,
        )
        self.assertEqual(len(lines), 3)
        self.assertIn("plan", lines[0])
        self.assertIn("Runner", lines[1])
        self.assertIn("Consumer", lines[2])
        self.assertIn("SNS relay", lines[1])
        self.assertNotIn("SNS relay", lines[2])
        self.assertNotIn("Relay plan", lines[2])

    def test_workflow_flow_line_does_not_mix_unrelated_requirement_or_task(self):
        line = workflow_flow_line(
            [{"requirement_id": "req-a", "status": "clarified", "confirmation_status": "confirmed", "updated_at": "2026-02-02"},
             {"requirement_id": "req-b", "status": "clarified", "confirmation_status": "pending", "updated_at": "2026-02-03"}],
            [{"plan_id": "plan-a", "requirement_id": "req-a", "status": "draft", "updated_at": "2026-02-01"}],
            [{"task_id": "unrelated", "task_status": "in_progress", "agent": "claude"}],
        )
        self.assertIn("interview(要件)[confirmed]", line)
        self.assertIn("task[]", line)
        self.assertIn("provider[未割当]", line)

    def test_workflow_flow_line_ignores_done_task_when_active_task_exists(self):
        line = workflow_flow_line(
            [{"requirement_id": "req", "confirmation_status": "confirmed"}],
            [{"plan_id": "plan", "requirement_id": "req", "status": "approved"}],
            [{"plan_id": "plan", "task_id": "done", "task_status": "done", "state": "done", "agent": "codex", "updated_at": "2026-03-02"},
             {"plan_id": "plan", "task_id": "next", "task_status": "ready", "state": "idle", "agent": None, "updated_at": "2026-03-01"}],
        )
        self.assertIn("task[ready]", line)
        self.assertIn("provider[未割当]", line)
        self.assertNotIn("task[done]", line)

    def test_workflow_flow_line_shows_done_task_when_plan_is_complete(self):
        line = workflow_flow_line(
            [{"requirement_id": "req", "confirmation_status": "confirmed"}],
            [{"plan_id": "plan", "requirement_id": "req", "status": "approved"}],
            [{"plan_id": "plan", "task_id": "done", "task_status": "done", "state": "done", "agent": "codex", "updated_at": "2026-03-02"}],
        )
        self.assertIn("task[done]", line)
        self.assertIn("provider[codex/done]", line)
    def test_orchestrator_lines_show_requirement_plan_and_unassigned_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            for kind in ("requirements", "plans", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req.json").write_text(json.dumps({"requirement_id": "req", "status": "clarified"}))
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            (root / "tasks/task-a.json").write_text(json.dumps({
                "task_id": "task-a", "plan_id": "plan", "agent": "codex", "state": "busy",
                "task_status": "in_progress", "summary": "first",
            }))
            (root / "tasks/task-b.json").write_text(json.dumps({
                "task_id": "task-b", "plan_id": "plan", "agent": None, "state": "idle",
                "task_status": "ready", "pipeline_managed": True, "depends_on": ["task-a"],
                "summary": "second",
            }))
            lines = format_orchestrator_lines(root)
            self.assertIn("要件 clarified=1", lines[0])
            self.assertIn("計画 approved=1", lines[0])
            self.assertIn("未割当=1", lines[1])
            self.assertTrue(any("task-b" in line and "依存待ち=task-a" in line for line in lines))

    def test_workflow_pipeline_lines_show_active_stages_blockers_and_recent_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            root = workspace / ".agent-workflow/state"
            for kind in ("requirements", "plans", "tasks", "orchestrator/runs", "pipeline"):
                (root / kind).mkdir(parents=True, exist_ok=True)
            (workspace / "workflow.yaml").write_text("max_plan_review_rounds: 3\n", encoding="utf-8")
            requirements = [
                {"requirement_id": "req-interview", "status": "clarified", "confirmation_status": "confirmed",
                 "desired_outcome": "課金フロー", "interview": {"run_id": "run-4"}, "updated_at": "2026-12-16T12:00:00Z"},
                {"requirement_id": "req-review", "status": "clarified", "confirmation_status": "confirmed",
                 "desired_outcome": "イベント通知", "updated_at": "2026-12-16T11:00:00Z"},
                {"requirement_id": "req-queue", "status": "clarified", "confirmation_status": "confirmed",
                 "desired_outcome": "自律設定", "updated_at": "2026-12-16T10:00:00Z"},
            ]
            (root / "orchestrator/runs/run-4.json").write_text(json.dumps({
                "run_id": "run-4", "state": "awaiting_answer", "round": 2,
                "questions": [{"question_id": "q-1"}, {"question_id": "q-2"}, {"question_id": "q-3"}],
                "answers": [{"question_id": "q-1"}], "updated_at": "2026-12-16T12:00:00Z",
            }))
            plans = [
                {"plan_id": "plan-review", "requirement_id": "req-review", "status": "draft",
                 "ai_review": {"status": "pending", "round": 2}, "updated_at": "2026-12-16T11:00:00Z"},
                {"plan_id": "plan-queue", "requirement_id": "req-queue", "status": "approved",
                 "updated_at": "2026-12-16T10:00:00Z"},
            ]
            records = [{"task_id": "task-queue", "plan_id": "plan-queue", "pipeline_managed": True,
                        "agent": None, "state": "idle", "task_status": "ready", "repo_dir": "/workspace/product",
                        "branch": "task/queue", "updated_at": "2026-12-16T10:00:00Z"}]
            events = [
                {"schema_version": 1, "event_id": "e1", "occurred_at": "2026-12-16T12:01:00Z",
                 "stage": "interview", "action": "answer_recorded", "status": "succeeded", "requirement_id": "req-interview"},
                {"schema_version": 1, "event_id": "e2", "occurred_at": "2026-12-16T12:02:00Z",
                 "stage": "plan_review", "action": "plan_review_imported", "status": "pending", "plan_id": "plan-review"},
            ]
            (root / "pipeline/events.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events))
            lines = workflow_pipeline_lines(root, requirements, plans, records, max_rows=8)
            rendered = "\n".join(lines)
            self.assertIn("Active / Pending", rendered)
            self.assertIn("req-interview", rendered)
            self.assertIn("Interview: 回答待ち R2 残質問2件", rendered)
            interview_line = next(line for line in lines if "req-interview" in line)
            self.assertEqual(interview_line.count("Interview:"), 1)
            self.assertIn("pipeline: 課金フロー | req-interview", interview_line)
            self.assertIn("PlanReview 2/3", rendered)
            self.assertIn("Queue 1件", rendered)
            self.assertIn("空きagent待ち", rendered)
            self.assertIn("Recent Pipeline Events", rendered)
            self.assertIn("回答を記録", rendered)
            self.assertLessEqual(len(lines), 8)
            override = workspace / "workflow-override.yaml"
            override.write_text("max_plan_review_rounds: 5\n", encoding="utf-8")
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(override)}):
                rendered = "\n".join(workflow_pipeline_lines(root, requirements, plans, records, max_rows=8))
            self.assertIn("PlanReview 2/5", rendered)
            self.assertNotIn("PlanReview 2/3", rendered)

    def test_standalone_interview_shows_summary_subject_before_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            run_dir = root / "orchestrator/runs"
            run_dir.mkdir(parents=True)
            (run_dir / "run-ghapp.json").write_text(json.dumps({
                "run_id": "run-ghapp", "state": "awaiting_answer",
                "summary": json.dumps({"desired_outcome": "GitHub App 計画"}),
            }), encoding="utf-8")
            lines = workflow_pipeline_lines(root, [], [], [], max_rows=3)
            self.assertIn("GitHub App 計画 | run-ghapp  Interview:", "\n".join(lines))
            (run_dir / "run-project.json").write_text(json.dumps({
                "run_id": "run-project", "state": "awaiting_answer",
                "questions": [{"text": "プロジェクトページの作業台をどう設計しますか"}],
            }), encoding="utf-8")
            lines = workflow_pipeline_lines(root, [], [], [], max_rows=4)
            self.assertIn("プロジェクトページの作業台をどう設… | run-project", "\n".join(lines))
            with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((80, 24))):
                lines = workflow_pipeline_lines(root, [], [], [], max_rows=4)
            self.assertIn("プロジェクトページの作業台をどう設… | run-project", "\n".join(lines))
            (run_dir / "run-bad-summary.json").write_text(json.dumps({
                "run_id": "run-bad-summary", "state": "awaiting_answer", "summary": "{bad-json",
                "questions": [{"text": "social push relay を確認しますか"}],
            }), encoding="utf-8")
            lines = workflow_pipeline_lines(root, [], [], [], max_rows=5)
            self.assertIn("social push relay を確認しますか | run-bad-summary", "\n".join(lines))
            requirements = [{"requirement_id": "req-ghapp", "desired_outcome": "GitHub App の利用計画"}]
            (run_dir / "run-ghapp.json").write_text(json.dumps({
                "run_id": "run-ghapp", "requirement_id": "req-ghapp", "state": "awaiting_answer",
                "questions": [{"text": "質問文"}],
            }), encoding="utf-8")
            lines = workflow_pipeline_lines(root, requirements, [], [], max_rows=5)
            self.assertIn("GitHub App の利用計画 | run-ghapp", "\n".join(lines))
            (run_dir / "run-invalid.json").write_text(json.dumps({
                "run_id": "run-invalid", "state": "awaiting_answer", "summary": ["untrusted"],
                "questions": ["untrusted"],
            }), encoding="utf-8")
            lines = workflow_pipeline_lines(root, [], [], [], max_rows=6)
            self.assertIn("pipeline: run-invalid  Interview:", "\n".join(lines))

    def test_pipeline_event_budgets_keep_latest_event_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            root = workspace / ".agent-workflow/state"
            (root / "pipeline").mkdir(parents=True)
            (workspace / "workflow.yaml").write_text("max_plan_review_rounds: 3\n", encoding="utf-8")
            actions = ("question_added", "answer_recorded", "summary_ready")
            events = [
                {"schema_version": 1, "event_id": f"e{index}",
                 "occurred_at": f"2026-12-16T12:0{index}:00Z", "stage": "interview",
                 "action": action, "requirement_id": "req"}
                for index, action in enumerate(actions, 1)
            ]
            (root / "pipeline/events.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events))
            latest = workflow_pipeline_lines(root, [], [], [], max_rows=1)
            compact = workflow_pipeline_lines(root, [], [], [], max_rows=2)
            self.assertIn("要件要約を作成", latest[0])
            self.assertIn("要件要約を作成", compact[-1])
            self.assertNotIn("質問を追加", compact[-1])

            active = [{"requirement_id": "req", "status": "clarified", "confirmation_status": "pending",
                       "desired_outcome": "通知設定"}]
            limited = workflow_pipeline_lines(root, active, [], [], max_rows=4)
            self.assertEqual(len(limited), 4)
            self.assertIn("要件要約を作成", limited[-1])
            self.assertNotIn("回答を記録", limited[-1])

    def test_completed_plan_is_hidden_and_plan_work_does_not_count_as_implementation(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir()
            root = workspace / ".agent-workflow/state"
            (workspace / "workflow.yaml").write_text("max_plan_review_rounds: 3\n", encoding="utf-8")
            requirements = [{"requirement_id": "req-done", "status": "clarified", "confirmation_status": "confirmed",
                             "desired_outcome": "完了案件", "interview": {"run_id": "run-done"}}]
            plans = [{"plan_id": "plan-done", "requirement_id": "req-done", "status": "approved", "task_ids": ["done"]}]
            records = [{"task_id": "done", "plan_id": "plan-done", "state": "done", "task_status": "done"}]
            (root / "orchestrator/runs").mkdir(parents=True)
            (root / "orchestrator/runs/run-done.json").write_text(json.dumps({"run_id": "run-done", "state": "confirmed"}))
            self.assertEqual(workflow_pipeline_lines(root, requirements, plans, records, max_rows=8), [])

            plan_draft = {"plan_id": "plan-draft", "requirement_id": "req-draft", "status": "draft"}
            req_draft = {"requirement_id": "req-draft", "status": "clarified", "confirmation_status": "confirmed",
                         "desired_outcome": "計画作成中"}
            completed_plan_work = {"task_id": "plan-work-draft-plan-draft", "plan_id": "plan-draft", "plan_work": True,
                                   "agent": "codex", "state": "done", "task_status": "done"}
            lines = workflow_pipeline_lines(root, [req_draft], [plan_draft], [completed_plan_work], max_rows=8)
            rendered = "\n".join(lines)
            self.assertIn("計画作成中 | plan-draft  Plan plan-draft (草案・review待ち)", rendered)
            self.assertNotIn("Assigned", rendered)

    def test_pipeline_event_reader_ignores_bad_lines_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            pipeline = root / "pipeline"
            pipeline.mkdir(parents=True)
            event = {"schema_version": 1, "event_id": "e1", "occurred_at": "2026-12-16T12:00:00Z",
                     "stage": "interview", "action": "summary_ready"}
            path = pipeline / "events.jsonl"
            path.write_text("not-json\n" + json.dumps(event) + "\n")
            from agent_workflow.monitor_data import read_pipeline_events
            self.assertEqual(read_pipeline_events(root, 10), [event])
            outside = Path(tmp) / "outside.jsonl"
            outside.write_text(json.dumps(event) + "\n")
            path.unlink()
            path.symlink_to(outside)
            self.assertEqual(read_pipeline_events(root, 10), [])

    def test_orchestrator_lines_show_plan_and_revision_wait_reasons(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / "plans/draft.json").write_text(json.dumps({"plan_id": "draft", "status": "draft", "task_ids": ["plan-wait"], "ai_review": {"status": "changes_requested"}}))
            (root / "plans/approved.json").write_text(json.dumps({"plan_id": "approved", "status": "approved"}))
            (root / "tasks/plan-wait.json").write_text(json.dumps({
                "task_id": "plan-wait", "plan_id": "draft", "agent": None, "state": "idle",
                "task_status": "ready", "pipeline_managed": True,
            }))
            (root / "tasks/revision-wait.json").write_text(json.dumps({
                "task_id": "revision-wait", "plan_id": "approved", "agent": None, "state": "idle",
                "task_status": "ready", "pipeline_managed": True, "previous_task_id": "old",
                "revision_review": {"status": "pending"},
            }))
            lines = format_orchestrator_lines(root)
            self.assertTrue(any("draft" in line and "review=changes_requested" in line for line in lines))
            self.assertTrue(any("次=agent:指摘修正→再レビュー" in line for line in lines))
            self.assertTrue(any("入力: agentへの指摘修正・再レビュー依頼文" in line for line in lines))
            self.assertTrue(any("plan-wait" in line and "次=planレビュー/承認後に割当" in line for line in lines))
            self.assertTrue(any("revision-wait" in line and "revision-review=pending" in line for line in lines))

    def test_active_plan_work_is_shown_as_in_progress(self):
        plan = {"plan_id": "plan", "status": "draft", "task_ids": [],
                "ai_review": {"status": "pending"}}
        work = {"task_id": "plan-work", "plan_id": "plan", "plan_work": True,
                "state": "busy", "task_status": "in_progress"}
        from agent_workflow.monitor_data import plan_guidance, plan_user_action
        action = plan_user_action(plan, [work])
        self.assertIn("plan/taskレビュー中", action)
        self.assertIn("完了待ち", action)

    def test_monitor_guidance_respects_opt_in_auto_plan_mode(self):
        from agent_workflow.monitor_data import plan_user_action
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "workflow.yaml").write_text("auto_plan_to_assign: true\n", encoding="utf-8")
            plan = {
                "plan_id": "plan-auto", "workflow_contract": "v1", "status": "draft",
                "ai_review": {"status": "approved", "pr_state": "OPEN"},
                "task_ids": ["task-auto"],
            }
            assigned_plan = {**plan, "status": "approved"}
            task = {"task_id": "task-auto", "plan_id": "plan-auto", "pipeline_managed": True,
                    "agent": None, "state": "idle", "task_status": "ready",
                    "repo_dir": str(workspace / "product"), "branch": "feature/task-auto"}
            with patch.dict(os.environ, {"AGENT_WORKFLOW_WORKSPACE": str(workspace)}):
                draft_action = plan_user_action(plan, [])
                assign_action = plan_user_action(assigned_plan, [task])
            self.assertIn("自動approve/assign待ち", draft_action)
            self.assertIn("assign-ready待ち", assign_action)
            self.assertNotIn("@orch plan approve", draft_action)
            self.assertNotIn("@orch assign", assign_action)

    def test_current_line_shows_pending_interview_summary_before_plan_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "requirements").mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({
                "requirement_id": "req-1", "status": "clarified", "confirmation_status": "pending",
                "desired_outcome": "bot workflow", "updated_at": "2026-12-16T10:00:00Z",
            }))
            lines = format_orchestrator_lines(root)
            current = next(line for line in lines if "現在:" in line)
            self.assertIn("summary確認待ち", current)
            self.assertIn("bot workflow", current)
            self.assertIn("requirements/req-1.json", current)

    def test_current_line_shows_plan_title_with_stable_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            plan_id = "plan-interview-2c874345-152d-436b-9637-d59504cb8219"
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": plan_id, "status": "draft",
                "title": "Phase 0 GitHub App導入判断とrate limit検証",
                "updated_at": "2026-12-23T10:00:00Z",
            }))
            (root / "tasks/work.json").write_text(json.dumps({
                "task_id": "plan-work-draft-plan", "plan_id": plan_id,
                "plan_work": True, "state": "busy", "task_status": "in_progress",
                "agent": "deepseek", "updated_at": "2026-12-23T10:01:00Z",
            }))
            with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((120, 28))):
                lines = format_orchestrator_lines(root)
            current = next(line for line in lines if "現在:" in line)
            self.assertIn("Phase 0 GitHub", current)
            self.assertIn("plan:2c874345", current)
            self.assertIn("担当=deepseek", current)
            self.assertIn("次=完了後にreview確認", current)
            self.assertNotIn("plan=plan-interview", current)

    def test_current_line_keeps_actions_visible_at_minimum_width(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            plan_id = "plan-interview-2c874345-152d-436b-9637-d59504cb8219"
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": plan_id, "status": "draft",
                "title": "Phase 0 GitHub App導入判断とrate limit検証",
            }))
            (root / "tasks/work.json").write_text(json.dumps({
                "task_id": "plan-work-draft-plan", "plan_id": plan_id,
                "plan_work": True, "state": "busy", "task_status": "in_progress",
                "agent": "deepseek",
            }))
            with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((112, 28))):
                lines = format_orchestrator_lines(root)
            current = next(line for line in lines if "現在:" in line)
            self.assertIn("担当=deepseek", current)
            self.assertIn("次=完了後にreview確認", current)
            self.assertIn("plan:2c874345", current)

    def test_workflow_plan_label_falls_back_to_id(self):
        self.assertEqual(workflow_plan_label({"plan_id": "plan-only"}), "plan-only")

    def test_generated_workflow_ids_are_short_only_in_monitor_labels(self):
        uuid = "2c874345-152d-436b-9637-d59504cb8219"
        self.assertEqual(workflow_display_id(f"plan-interview-{uuid}"), "plan:2c874345")
        self.assertEqual(workflow_display_id(f"interview-{uuid}"), "interview:2c874345")
        self.assertEqual(workflow_display_id(uuid), "interview:2c874345")
        self.assertEqual(workflow_display_id("plan-interview-custom"), "plan-interview-custom")
        self.assertEqual(workflow_plan_label({"plan_id": f"plan-interview-{uuid}", "title": "GitHub App の利用計画"}),
                         "GitHub App の利用計画 (plan:2c874345)")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            plan = {"plan_id": f"plan-interview-{uuid}", "status": "draft", "title": "GitHub App の利用計画"}
            line = "\n".join(workflow_pipeline_lines(root, [], [plan], [], max_rows=3, width=120))
            self.assertIn("GitHub App の利用計画 | plan:2c874345", line)
            self.assertNotIn(f"plan-interview-{uuid}", line)
            run_dir = root / "orchestrator/runs"
            run_dir.mkdir(parents=True)
            (run_dir / f"{uuid}.json").write_text(json.dumps({
                "run_id": uuid, "state": "awaiting_answer", "summary": "{\"desired_outcome\": \"GitHub App\"}",
            }), encoding="utf-8")
            lines = "\n".join(workflow_pipeline_lines(root, [], [], [], max_rows=3, width=120))
            self.assertIn("GitHub App | interview:2c874345", lines)
            action = workflow_human_action_line([dict(plan, ai_review={"status": "needs_human"},
                workflow_automation={"blocked": {"reason": "dirty_files=docs/plan.md", "retryable": True}})])
            self.assertIn(f"--plan-id plan-interview-{uuid}", action)

    def test_current_line_lists_multiple_active_worker_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            for name in ("one", "two"):
                (root / f"plans/{name}.json").write_text(json.dumps({"plan_id": name, "status": "approved"}))
                (root / f"tasks/task-{name}.json").write_text(json.dumps({
                    "task_id": f"task-{name}", "plan_id": name, "agent": name, "state": "busy",
                    "task_status": "in_progress", "updated_at": "2026-12-16T10:00:00Z",
                }))
            lines = format_orchestrator_lines(root)
            current = next(line for line in lines if "現在:" in line)
            self.assertIn("task-one", current)
            self.assertIn("task-two", current)

    def test_plan_work_owner_and_kind_are_reflected_in_next_action(self):
        from agent_workflow.monitor_data import plan_user_action, plan_guidance
        plan = {"plan_id": "plan", "status": "draft", "task_ids": [],
                "ai_review": {"status": "pending"}}
        for task, expected in [
            ({"task_id": "plan-work-draft-plan", "plan_id": "plan", "plan_work": True,
              "state": "busy", "task_status": "in_progress", "agent": "claude"}, "task草案作成中"),
            ({"task_id": "plan-work-review-plan", "plan_id": "plan", "plan_work": True,
              "state": "idle", "task_status": "ready", "agent": None}, "計画task割当待ち"),
            ({"task_id": "plan-work-review-plan", "plan_id": "plan", "plan_work": True,
              "state": "blocked", "task_status": "needs_human", "agent": "claude"}, "人:plan作業の停止理由を確認"),
        ]:
            action = plan_user_action(plan, [task])
            self.assertIn(expected, action)
            prefix = "  案内:" if expected.startswith("人:") else "  入力:"
            self.assertTrue(plan_guidance(action).startswith(prefix))

    def test_stopped_plan_work_takes_priority_over_active_work_label(self):
        from agent_workflow.monitor_data import plan_user_action
        plan = {"plan_id": "plan", "status": "draft", "task_ids": []}
        task = {"task_id": "plan-work-review-plan", "plan_id": "plan", "plan_work": True,
                "state": "blocked", "task_status": "needs_human", "agent": "claude",
                "updated_at": "2026-12-13T00:00:00Z"}
        action = plan_user_action(plan, [task])
        self.assertIn("人:plan作業の停止理由を確認", action)
        self.assertNotIn("完了待ち", action)

    def test_latest_plan_work_kind_wins_over_completed_draft_history(self):
        from agent_workflow.monitor_data import plan_user_action
        plan = {"plan_id": "plan", "status": "draft", "task_ids": []}
        old = {"task_id": "plan-work-draft-plan-old", "plan_id": "plan", "plan_work": True,
               "state": "done", "task_status": "done", "updated_at": "2026-12-12T00:00:00Z"}
        current = {"task_id": "plan-work-review-plan-new", "plan_id": "plan", "plan_work": True,
                   "state": "busy", "task_status": "in_progress", "agent": "claude",
                   "updated_at": "2026-12-13T00:00:00Z"}
        self.assertIn("plan/taskレビュー中", plan_user_action(plan, [old, current]))
        self.assertNotIn("task草案作成中", plan_user_action(plan, [old, current]))

    def test_unassigned_plan_work_is_not_reported_as_running(self):
        from agent_workflow.monitor_data import plan_guidance, plan_user_action
        plan = {"plan_id": "plan", "status": "draft", "task_ids": [],
                "ai_review": {"status": "pending"}}
        task = {"task_id": "plan-work-review-plan", "plan_id": "plan", "plan_work": True,
                "state": "idle", "task_status": "ready", "agent": None,
                "updated_at": "2026-12-13T00:00:00Z"}
        action = plan_user_action(plan, [task])
        self.assertIn("計画task割当待ち", action)
        self.assertNotIn("自動送信済み", plan_guidance(action) or "")

    def test_current_workflow_line_names_active_plan_work_and_next_gate(self):
        from agent_workflow.monitor_data import current_workflow_line
        line = current_workflow_line(
            [{"plan_id": "plan", "status": "draft"}],
            [{"plan_id": "plan", "task_id": "plan-work-review-plan", "plan_work": True,
              "agent": "codex", "state": "busy", "task_status": "in_progress"}],
        )
        self.assertIn("現在: plan/taskレビュー中", line)
        self.assertIn("担当=codex", line)
        self.assertIn("次=完了後にreview確認", line)

    def test_current_workflow_line_distinguishes_assigned_idle_and_approved_history(self):
        from agent_workflow.monitor_data import current_workflow_line
        assigned = current_workflow_line(
            [{"plan_id": "plan", "status": "draft"}],
            [{"plan_id": "plan", "task_id": "plan-work-review-plan", "plan_work": True,
              "agent": "claude", "state": "idle", "task_status": "ready"}],
        )
        approved = current_workflow_line(
            [{"plan_id": "plan", "status": "approved"}],
            [{"plan_id": "plan", "task_id": "plan-work-review-plan", "plan_work": True,
              "agent": "claude", "state": "busy", "task_status": "in_progress"}],
        )
        self.assertIn("計画task着手待ち", assigned)
        self.assertIn("担当=claude", assigned)
        self.assertIn("workflow待機中", approved)

    def test_ready_for_review_plan_work_requires_human_review(self):
        from agent_workflow.monitor_data import current_workflow_line
        line = current_workflow_line(
            [{"plan_id": "plan", "status": "draft"}],
            [{"plan_id": "plan", "task_id": "plan-work-review-plan", "plan_work": True,
              "agent": "codex", "state": "busy", "task_status": "ready_for_review"}],
        )
        self.assertIn("review確認待ち", line)
        self.assertIn("次=人がreview結果を確認", line)
        self.assertNotIn("作業開始", line)

    def test_current_workflow_line_ignores_completed_plan_work(self):
        from agent_workflow.monitor_data import current_workflow_line
        line = current_workflow_line(
            [{"plan_id": "plan", "status": "draft", "updated_at": "2026-12-13T01:00:00Z"}],
            [{"plan_id": "plan", "task_id": "plan-work-review-plan", "plan_work": True,
              "agent": "codex", "state": "done", "task_status": "done",
              "updated_at": "2026-12-13T02:00:00Z"}],
        )
        self.assertIn("agent:task草案→人確認", line)
        self.assertNotIn("割当待ち", line)

    def test_current_workflow_line_reports_pending_and_stopped_plan_work(self):
        from agent_workflow.monitor_data import current_workflow_line
        pending = current_workflow_line(
            [{"plan_id": "plan", "status": "draft"}],
            [{"plan_id": "plan", "task_id": "plan-work-review-plan", "plan_work": True,
              "agent": None, "state": "idle", "task_status": "ready"}],
        )
        stopped = current_workflow_line(
            [{"plan_id": "plan", "status": "draft"}],
            [{"plan_id": "plan", "task_id": "plan-work-review-plan", "plan_work": True,
              "agent": "codex", "state": "blocked", "task_status": "needs_human"}],
        )
        self.assertIn("計画task割当待ち", pending)
        self.assertIn("人が停止理由を確認", stopped)

    def test_orchestrator_lines_show_approve_and_assign_actions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "draft"}))
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "state": "idle", "task_status": "ready",
                "pipeline_managed": True, "agent": None,
            }))
            lines = format_orchestrator_lines(root)
            self.assertTrue(any("次=人:内容確認→approve" in line for line in lines))
            self.assertTrue(any(line == "  コマンド: @orch plan approve plan" for line in lines))

            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            lines = format_orchestrator_lines(root)
            self.assertTrue(any("次=人:担当を選びassign" in line for line in lines))
            self.assertTrue(any("コマンド: @orch assign task <agent>" in line for line in lines))

    def test_plan_review_pending_and_human_stops_name_the_right_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "status": "draft", "task_ids": ["task"],
                "ai_review": {"status": "pending"},
            }))
            lines = format_orchestrator_lines(root)
            self.assertTrue(any("次=agent:review結果待ち" in line for line in lines))
            self.assertTrue(any("案内: agentのreview結果待ち" in line for line in lines))
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "status": "draft", "task_ids": ["task"],
                "ai_review": {"status": "needs_human"},
            }))
            lines = format_orchestrator_lines(root)
            self.assertTrue(any("次=人:review停止理由を確認" in line for line in lines))
            self.assertTrue(any("案内: 人がreview結果とproviderエラー" in line for line in lines))

            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "status": "draft", "task_ids": ["task"],
                "ai_review": {"status": "needs_human", "cross_review_status": "reviewed"},
            }))
            lines = format_orchestrator_lines(root)
            self.assertTrue(any("次=人:COMMENT指摘を確認してplanをapprove" in line for line in lines))
            pipeline = workflow_pipeline_lines(root, [], [json.loads((root / "plans/plan.json").read_text())], [], max_rows=4)
            self.assertTrue(any("COMMENT確認・人のapprove待ち" in line for line in pipeline))
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "status": "draft", "task_ids": ["task"],
                "ai_review": {"status": "approved", "cross_review_status": "reviewed", "critic_findings": []},
            }))
            pipeline = workflow_pipeline_lines(root, [], [json.loads((root / "plans/plan.json").read_text())], [], max_rows=4)
            self.assertTrue(any("人のapprove待ち" in line for line in pipeline))
            self.assertFalse(any("COMMENT確認・人のapprove待ち" in line for line in pipeline))

    def test_reviewed_plan_gate_is_visible_while_pipeline_tasks_are_unassigned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "pipeline").mkdir(parents=True)
            plans = [{"plan_id": "plan", "status": "draft", "ai_review": {
                "status": "needs_human", "cross_review_status": "reviewed", "round": 1,
            }}]
            tasks = [{"task_id": "task", "plan_id": "plan", "pipeline_managed": True,
                      "task_status": "ready", "state": "idle", "agent": None}]
            lines = workflow_pipeline_lines(root, [], plans, tasks, max_rows=4)
            self.assertTrue(any("COMMENT確認・人のapprove待ち" in line for line in lines))

    def test_unassigned_next_step_distinguishes_missing_and_invalid_gates(self):
        from agent_workflow.monitor_data import unassigned_next_step
        self.assertEqual(unassigned_next_step("plan=missing"), "planの作成/登録")
        self.assertEqual(unassigned_next_step("plan=draft"), "planレビュー/承認後に割当")
        self.assertEqual(unassigned_next_step("revision-review=changes_requested-unresolved"), "指摘を解消→再レビュー")
        self.assertEqual(unassigned_next_step("revision-review=approved-invalid"), "review記録を修復")
        self.assertEqual(unassigned_next_step("依存待ち=task-a"), "依存task完了待ち")
        self.assertEqual(unassigned_next_step("空きagent待ち"), "空きagentへ割当")

    def test_plan_action_does_not_assign_blocked_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            (root / "tasks/done.json").write_text(json.dumps({
                "task_id": "done", "plan_id": "plan", "agent": "codex", "state": "busy", "task_status": "in_progress",
            }))
            (root / "tasks/waiting.json").write_text(json.dumps({
                "task_id": "waiting", "plan_id": "plan", "state": "idle", "task_status": "ready",
                "pipeline_managed": True, "depends_on": ["done"],
            }))
            lines = format_orchestrator_lines(root)
            self.assertFalse(any("@orch assign" in line for line in lines))
            self.assertTrue(any("依存待ち" in line for line in lines))

    def test_workflow_table_keeps_review_and_next_step_in_distinct_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "status": "draft", "task_ids": ["task"],
                "ai_review": {"status": "changes_requested"},
            }))
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "state": "idle",
                "task_status": "ready", "pipeline_managed": True, "agent": None,
            }))
            with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((120, 40))):
                lines = format_orchestrator_lines(root, show_headers=True)
            plan = next(line for line in lines if line.startswith("  計画 "))
            task = next(line for line in lines if line.startswith("  未割当 "))
            self.assertIn("review=changes_requested", plan)
            self.assertIn("次=agent:指摘修正→再レビュー", plan)
            self.assertEqual(plan.count(" │ "), 4)
            self.assertEqual(task.count(" │ "), 3)
            self.assertIn("次=planレビュー/承認後に割当", task)
            task_header = next(line for line in lines if line.startswith("  TASK "))
            self.assertEqual(display_width(task_header.split("│", 1)[0]), display_width(task.split("│", 1)[0]))

    def test_workflow_table_sanitizes_control_characters_in_cells(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan\x1b[2J", "status": "draft", "task_ids": ["task"],
                "ai_review": {"status": "changes_requested"},
            }))
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan\x1b[2J", "pipeline_managed": True,
                "agent": None, "state": "idle", "task_status": "ready\nunsafe",
            }))
            with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((120, 40))):
                lines = format_orchestrator_lines(root, show_headers=True)
            self.assertFalse(any("\x1b" in line or "\n" in line for line in lines))
            self.assertTrue(any(line.startswith("  計画 plan[2J") for line in lines))
            self.assertTrue(any("ready unsafe" in line for line in lines))

    def test_draft_plan_without_tasks_does_not_advertise_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / "plans/empty.json").write_text(json.dumps({"plan_id": "empty", "status": "draft", "task_ids": []}))
            lines = format_orchestrator_lines(root)
            self.assertTrue(any("次=agent:task草案→人確認" in line for line in lines))
            self.assertTrue(any("入力: agentへのtask草案依頼文" in line for line in lines))
            self.assertFalse(any("@orch plan approve empty" in line for line in lines))

    def test_plan_work_task_does_not_count_as_implementation_draft(self):
        from agent_workflow.monitor_data import plan_user_action
        plan = {"plan_id": "plan", "status": "draft", "task_ids": []}
        planning_task = {"task_id": "plan-work-draft-plan", "plan_id": "plan", "plan_work": True}
        self.assertIn("taskを作成", plan_user_action(plan, [planning_task]))

    def test_plan_action_keeps_long_command_ids_copyable(self):
        long_plan = "plan-" + "p" * 50
        long_task = "task-" + "t" * 50
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / f"plans/{long_plan}.json").write_text(json.dumps({"plan_id": long_plan, "status": "approved"}))
            (root / f"tasks/{long_task}.json").write_text(json.dumps({
                "task_id": long_task, "plan_id": long_plan, "state": "idle", "task_status": "ready",
                "pipeline_managed": True,
            }))
            lines = format_orchestrator_lines(root)
            self.assertTrue(any(f"コマンド: @orch assign {long_task} <agent>" in line for line in lines))

    def test_assigned_task_section_can_exclude_unassigned_rows(self):
        records = [{
            "task_id": "task", "agent": None, "phase": "docs", "state": "idle",
            "task_status": "ready", "pipeline_managed": True,
        }]
        self.assertIn("割当済みtaskなし（未割当 1件）", format_task_lines(records=records, include_unassigned=False)[0])

    def test_zero_visible_rows_reports_hidden_assigned_tasks(self):
        records = [{
            "task_id": "active", "agent": "codex", "phase": "coding", "state": "busy",
            "task_status": "in_progress", "pipeline_managed": True,
        }]
        self.assertEqual(format_task_lines(records=records, include_unassigned=False, max_rows=0), ["  … 他 1 task"])

    def test_assigned_section_keeps_corrupt_and_legacy_unassigned_rows(self):
        records = [
            {"task_id": "bad", "state": "unknown", "error": True},
            {"task_id": "legacy", "state": "idle", "phase": "docs"},
            {"task_id": "pipeline", "state": "idle", "phase": "docs", "pipeline_managed": True},
        ]
        lines = format_task_lines(records=records, include_unassigned=False)
        self.assertTrue(any("bad" in line and "ERROR" in line for line in lines))
        self.assertTrue(any("legacy" in line for line in lines))
        self.assertFalse(any("pipeline" in line for line in lines))

    def test_orchestrator_lines_show_missing_plan_and_unresolved_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / "plans/approved.json").write_text(json.dumps({"plan_id": "approved", "status": "approved"}))
            (root / "tasks/missing-plan.json").write_text(json.dumps({
                "task_id": "missing-plan", "plan_id": "missing", "state": "idle", "task_status": "ready",
                "pipeline_managed": True,
            }))
            (root / "tasks/findings.json").write_text(json.dumps({
                "task_id": "findings", "plan_id": "approved", "state": "idle", "task_status": "ready",
                "pipeline_managed": True, "previous_task_id": "old",
                "revision_review": {"status": "approved", "critic_findings": ["open"], "verifier_findings": []},
            }))
            lines = format_orchestrator_lines(root)
            self.assertTrue(any("missing-plan" in line and "plan=missing" in line for line in lines))
            self.assertTrue(any("findings" in line and "critic_findings-unresolved" in line for line in lines))

    def test_orchestrator_lines_show_invalid_findings_state_and_ambiguous_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            tasks = [
                {"task_id": "invalid-findings", "previous_task_id": "old", "revision_review": {
                    "status": "approved", "critic_findings": [1], "verifier_findings": []}},
                {"task_id": "bad-state", "state": "busy", "task_status": "ready"},
                {"task_id": "context-target", "purpose_key": "shared"},
                {"task_id": "context-a", "purpose_key": "shared", "agent": "codex", "repo_dir": "repo-a", "branch": "feat/a", "state": "busy", "task_status": "in_progress"},
                {"task_id": "context-b", "purpose_key": "shared", "agent": "claude", "repo_dir": "repo-b", "branch": "feat/b", "state": "busy", "task_status": "in_progress"},
            ]
            for task in tasks:
                task.setdefault("plan_id", "plan")
                task.setdefault("agent", None)
                task.setdefault("state", "idle")
                task.setdefault("task_status", "ready")
                task.setdefault("pipeline_managed", True)
                (root / f"tasks/{task['task_id']}.json").write_text(json.dumps(task))
            lines = format_orchestrator_lines(root)
            self.assertTrue(any("invalid-findings" in line and "critic_findings-invalid" in line for line in lines))
            self.assertTrue(any("bad-state" in line and "状態=busy/ready" in line for line in lines))
            self.assertTrue(any("context-target" in line and "execution-context=ambiguous" in line for line in lines))

    def test_orchestrator_lines_show_free_agent_wait_and_omission_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            for index in range(3):
                (root / f"tasks/task-{index}.json").write_text(json.dumps({
                    "task_id": f"task-{index}", "plan_id": "plan", "state": "idle", "task_status": "ready",
                    "pipeline_managed": True,
                }))
            lines = format_orchestrator_lines(root, max_unassigned=1)
            self.assertTrue(any("空きagent待ち" in line for line in lines))
            self.assertIn("他 2 未割当:", lines[-1])
            self.assertIn("task-1", lines[-1])
            self.assertIn("task-0", lines[-1])
            self.assertNotIn("task-2", lines[-1])
            self.assertIn("空きagent待ち", lines[-1])

    def test_orchestrator_summary_separates_stale_from_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            records = [
                {"task_id": "stale-task", "agent": "codex", "state": "stale", "task_status": "in_progress"},
                {"task_id": "active-task", "agent": "claude", "state": "busy", "task_status": "in_progress"},
            ]
            lines = format_orchestrator_lines(Path(tmp), records=records)
            self.assertIn("割当済/実行中=1 stale=1", lines[1])
            self.assertTrue(any("stale-task" in line and "checkpoint" in line for line in lines))

    def test_orchestrator_summary_sanitizes_status_and_terminal_width(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "requirements").mkdir(parents=True)
            (root / "plans").mkdir(parents=True)
            (root / "requirements/req.json").write_text(json.dumps({"status": "clarified\u001b[2J-long-status"}))
            (root / "plans/plan.json").write_text(json.dumps({"status": "draft"}))
            with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((32, 24))):
                lines = format_orchestrator_lines(root)
            self.assertNotIn("\x1b", lines[0])
            self.assertLessEqual(display_width(lines[0]), 32)

    def test_orchestrator_summary_keeps_unassigned_task_visible_when_detail_rows_are_exhausted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "plans").mkdir(parents=True)
            records = [{
                "task_id": "task-hidden-by-height", "plan_id": "plan-1",
                "pipeline_managed": True, "state": "idle", "task_status": "ready",
            }]
            with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((120, 24))):
                lines = format_orchestrator_lines(root, records=records, max_unassigned=0, max_plan_details=0)
        self.assertIn("task-hidden-by-height", lines[1])
        self.assertIn("plan=missing", lines[1])

    def test_formats_multiple_tasks_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            for task_id, agent in (("a", "codex"), ("b", "claude")):
                (root / "tasks" / f"{task_id}.json").write_text(json.dumps({
                    "task_id": task_id, "agent": agent, "phase": "coding", "state": "busy",
                    "heartbeat_at": "2025-01-01T00:00:00+00:00", "test": {"status": "passed"},
                }))
            records = task_records(root)
            self.assertEqual({record["task_id"] for record in records}, {"a", "b"})
            lines = format_task_lines(root)
            self.assertEqual(len(lines), 2)
            self.assertTrue(any("codex" in line and "a" in line for line in lines))
            self.assertTrue(any("claude" in line and "b" in line for line in lines))

    def test_corrupt_task_is_visible_as_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "tasks/bad.json").write_text("{")
            self.assertIn("ERROR", format_task_lines(root)[0])
            (root / "tasks/list.json").write_text("[]")
            self.assertTrue(any("list" in line and "ERROR" in line for line in format_task_lines(root)))

    def test_completed_tasks_are_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            for index in range(12):
                (root / "tasks" / f"done-{index}.json").write_text(json.dumps({
                    "task_id": f"done-{index}", "state": "done", "updated_at": f"2025-01-{index + 1:02d}"
                }))
            lines = format_task_lines(root, max_rows=3, include_completed=True)
            self.assertEqual(len(lines), 4)
            self.assertIn("他 9 task", lines[-1])

    def test_completed_tasks_show_newest_first_with_date(self):
        records = [
            {"task_id": "old", "state": "done", "updated_at": "2025-01-01", "summary": "Old work"},
            {"task_id": "new", "state": "done", "updated_at": "2026-12-07", "summary": "New work"},
        ]
        lines = format_task_lines(records=records, max_rows=1, include_completed=True)
        self.assertIn("new", lines[0])
        self.assertIn("完了=2026-12-07", lines[0])
        self.assertNotIn("old", lines[0])

    def test_completed_at_outranks_later_metadata_update(self):
        records = [
            {"task_id": "latest", "state": "done", "completed_at": "2026-12-08T04:00:00+00:00",
             "updated_at": "2026-12-08T04:00:00+00:00"},
            {"task_id": "older", "state": "done", "completed_at": "2026-12-07T04:00:00+00:00",
             "updated_at": "2026-12-10T04:00:00+00:00"},
        ]
        lines = format_task_lines(records=records, max_rows=1, include_completed=True)
        self.assertIn("latest", lines[0])
        self.assertIn("完了=2026-12-08", lines[0])

    def test_full_utc_timestamp_is_a_complete_local_date(self):
        from agent_workflow.monitor_data import completed_date
        from datetime import datetime
        stamp = "2026-12-07T15:30:00+00:00"
        expected = datetime.fromisoformat(stamp).astimezone().date().isoformat()
        self.assertEqual(completed_date({"updated_at": stamp}), expected)
        self.assertEqual(len(completed_date({"updated_at": stamp})), 10)

    def test_missing_test_status_is_displayed_as_dash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "state": "busy", "test": {"status": None, "summary": "running"}
            }))
            self.assertNotIn("test=-", format_task_lines(root)[0])

    def test_task_goal_and_next_action_are_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "agent": "codex", "phase": "coding", "state": "busy",
                "summary": "parallel review queue", "goal": "internal fallback goal",
                "next_action": "run monitor checks",
            }))
            line = format_task_lines(root)[0]
            self.assertIn("内容=", line)
            self.assertIn("次=run monitor checks", line)

    def test_wide_task_columns_keep_action_last(self):
        record = {"task_id": "task-1", "agent": "codex", "phase": "coding", "state": "busy",
                  "summary": "monitor columns", "next_action": "run tests", "pr": 72,
                  "test": {"status": "passed"}, "review": {"status": "approved"}}
        with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((180, 24))):
            line = format_task_lines(records=[record])[0]
        self.assertNotIn("|", line)
        self.assertIn("codex", line)
        self.assertIn("coding", line)
        self.assertIn("task-1", line)
        self.assertIn("次=run tests PR=#72 test=passed review=approved", line)
        self.assertLessEqual(display_width(line), 180)

    def test_monitor_task_rows_can_leave_pr_review_verdict_to_cross_review_section(self):
        record = {"task_id": "task-1", "agent": "codex", "phase": "coding", "state": "busy",
                  "next_action": "wait for reviewer", "pr": 72, "test": {"status": "passed"},
                  "review": {"status": "changes_requested"}}
        with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((180, 24))):
            line = format_task_lines(records=[record], include_review_status=False)[0]
        self.assertIn("PR=#72", line)
        self.assertIn("test=passed", line)
        self.assertNotIn("review=", line)

    def test_wide_task_columns_align_across_different_labels(self):
        records = [
            {"task_id": "task-one", "agent": "codex", "phase": "coding", "state": "busy"},
            {"task_id": "task-two", "agent": "deepseek", "phase": "code_review", "state": "busy"},
        ]
        with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((180, 24))):
            first, second = format_task_lines(records=records)
        self.assertEqual(first.index("task-one"), second.index("task-two"))
        self.assertNotIn("|", first + second)

    def test_task_id_does_not_shrink_at_column_boundary(self):
        task_id = "task-" + "x" * 22
        record = {"task_id": task_id, "agent": "codex", "phase": "coding", "state": "busy"}
        for width in (99, 100, 180):
            with self.subTest(width=width), patch("agent_workflow.monitor_data.shutil.get_terminal_size",
                                                  return_value=os.terminal_size((width, 24))):
                line = format_task_lines(records=[record])[0]
            self.assertIn(task_id, line)
            self.assertLessEqual(display_width(line), width)

    def test_content_uses_space_not_needed_by_action(self):
        record = {"task_id": "task-1", "agent": "codex", "phase": "coding", "state": "busy",
                  "summary": "parallel review queue"}
        for width in (100, 104, 120, 150):
            with self.subTest(width=width), patch("agent_workflow.monitor_data.shutil.get_terminal_size",
                                                  return_value=os.terminal_size((width, 24))):
                line = format_task_lines(records=[record])[0]
            self.assertIn("内容=parallel review queue", line)
            self.assertLessEqual(display_width(line), width)

    def test_task_review_and_revision_context_are_visible(self):
        record = {"task_id": "task-r1", "agent": "codex", "phase": "docs", "state": "idle",
                  "summary": "retry", "review": {"status": "changes_requested"}, "revision": 1}
        for width in (100, 104, 120, 150):
            with self.subTest(width=width), patch("agent_workflow.monitor_data.shutil.get_terminal_size",
                                                  return_value=os.terminal_size((width, 24))):
                line = format_task_lines(records=[record])[0]
            self.assertIn("review=changes_requested", line)
            self.assertIn("revision=1", line)
            self.assertLessEqual(display_width(line), width)

    def test_superseded_task_shows_safe_lineage_marker(self):
        line = format_task_lines(records=[{
            "task_id": "task-1", "agent": "codex", "phase": "code_review", "state": "waiting_user",
            "summary": "old", "superseded_by": "task-r1", "revision": 1,
        }])[0]
        self.assertIn("superseded→task-r1", line)
        self.assertNotIn("revision=", line)

    def test_assignment_pending_tasks_are_not_work_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "tasks/pending.json").write_text(json.dumps({
                "task_id": "pending", "state": "idle", "placeholder": True,
                "goal": "task assignment pending",
            }))
            lines = format_task_lines(root)
            self.assertIn("現在の作業task未登録（agentの割当待ち 1件）", lines[0])
            self.assertNotIn("pending idle", lines[0])

    def test_assignment_pending_tasks_are_not_omitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            for name in ("one", "two"):
                (root / "tasks" / f"{name}.json").write_text(json.dumps({
                    "task_id": name, "state": "idle", "placeholder": True,
                }))
            line = format_task_lines(root)[0]
            self.assertIn("割当待ち 2件", line)
            self.assertNotIn("他 ", line)

    def test_assignment_pending_is_based_on_goal_even_with_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "tasks/pending.json").write_text(json.dumps({
                "task_id": "pending", "state": "idle", "summary": "waiting",
                "goal": "task assignment pending",
            }))
            line = format_task_lines(root)[0]
            self.assertIn("割当待ち 1件", line)

    def test_task_context_strips_control_characters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "state": "busy", "goal": "safe\u001b[2J context",
            }))
            line = format_task_lines(root)[0]
            self.assertIn("内容=sa", line)
            self.assertNotIn("\x1b", line)

    def test_task_lines_use_terminal_display_width(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "state": "busy", "goal": "日本語の長いタスク内容",
                "error": True,
            }))
            with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((20, 24))):
                line = format_task_lines(root)[0]
            self.assertLessEqual(display_width(line), 20)

    def test_long_task_id_is_displayed_without_checkpoint_internals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "checkpoints").mkdir()
            task_id = "task-" + "x" * 40
            (root / "tasks" / f"{task_id}.json").write_text(json.dumps({
                "task_id": task_id, "state": "busy",
            }))
            (root / "checkpoints" / f"{task_id}.json").write_text("checkpoint")
            self.assertNotIn("cp=", format_task_lines(root)[0])

    def test_agent_current_task_index_wins_over_task_update_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "agents").mkdir(parents=True)
            (root / "tasks/old.json").write_text(json.dumps({"task_id": "old", "agent": "codex", "state": "busy", "updated_at": "2025-02-02"}))
            (root / "tasks/current.json").write_text(json.dumps({"task_id": "current", "agent": "codex", "state": "busy", "updated_at": "2025-01-01"}))
            (root / "agents/codex.json").write_text(json.dumps({"agent": "codex", "current_task_id": "current"}))
            current = agent_current_tasks(root)
            self.assertEqual(current["codex"]["task_id"], "current")

    def test_agent_current_tasks_ignores_corrupt_indexes_and_task_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "agents").mkdir(parents=True)
            (root / "tasks/bad.json").write_text(json.dumps({"task_id": [], "state": "busy"}))
            (root / "agents/bad.json").write_text("[]")
            (root / "agents/scalar.json").write_text("null")
            self.assertEqual(agent_current_tasks(root), {})

    def test_active_tasks_are_before_completed_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "tasks/done.json").write_text(json.dumps({"task_id": "done", "state": "done", "updated_at": "2025-01-02"}))
            (root / "tasks/active.json").write_text(json.dumps({"task_id": "active", "state": "busy", "updated_at": "2025-01-01"}))
            lines = format_task_lines(root)
            self.assertIn("active", lines[0])

    def test_all_task_view_includes_unassigned_completed_and_supports_offset(self):
        records = [
            {"task_id": "unassigned", "state": "idle", "task_status": "ready", "assigned": False},
            {"task_id": "active", "state": "busy", "task_status": "in_progress"},
            {"task_id": "completed", "state": "done", "task_status": "done"},
        ]
        all_lines = format_task_lines(records=records, max_rows=3, include_unassigned=True, include_pending=True,
                                      include_completed=True)
        self.assertTrue(any("unassigned" in line for line in all_lines))
        self.assertTrue(any("completed" in line for line in all_lines))
        offset_lines = format_task_lines(records=records, max_rows=1, include_unassigned=True, include_pending=True,
                                         include_completed=True, offset=1)
        self.assertTrue(any("active" in line for line in offset_lines))
        self.assertTrue(any("表示 2-2 / 3 task" in line for line in offset_lines))

    def test_default_task_view_hides_completed_but_all_view_can_show_them(self):
        records = [
            {"task_id": "active", "state": "busy", "task_status": "in_progress"},
            {"task_id": "completed", "state": "done", "task_status": "done"},
        ]
        current = format_task_lines(records=records)
        all_tasks = format_task_lines(records=records, include_completed=True)
        self.assertIn("active", current[0])
        self.assertNotIn("completed", "\n".join(current))
        self.assertIn("completed", "\n".join(all_tasks))

    def test_concurrent_workflow_list_shows_hierarchy_and_each_lane(self):
        requirements = [
            {"requirement_id": "interview-workflow", "created_at": "2026-01-01"},
            {"requirement_id": "interview-ghapp", "created_at": "2026-01-02"},
        ]
        plans = [
            {"plan_id": "plan-workflow", "requirement_id": "interview-workflow", "status": "draft",
             "title": "Workflow 自動改善", "created_at": "2026-01-03",
             "workflow_automation": {"blocked": {"reason": "docs PR creation failed"}}},
            {"plan_id": "plan-ghapp", "requirement_id": "interview-ghapp", "status": "approved",
             "title": "GitHub App Phase 0", "created_at": "2026-01-04"},
        ]
        tasks = [
            {"task_id": "gh-inventory", "plan_id": "plan-ghapp", "summary": "API 発生源", "state": "stale",
             "agent": "codex", "created_at": "2026-01-05"},
            {"task_id": "gh-webhook", "plan_id": "plan-ghapp", "summary": "Webhook 設計", "state": "idle",
             "task_status": "ready", "pipeline_managed": True, "created_at": "2026-01-06"},
            {"task_id": "gh-done", "plan_id": "plan-ghapp", "summary": "完了", "state": "done",
             "created_at": "2026-01-07"},
        ]
        lines, maximum = workflow_list_lines(requirements, plans, tasks, 180, 20)
        rendered = "\n".join(lines)
        self.assertIn("I01-P01", rendered)
        self.assertIn("I02-P01-T001", rendered)
        self.assertIn("I02-P01-T002", rendered)
        self.assertIn("GitHub App Phase 0", rendered)
        self.assertIn("進行中      I02-P01", rendered)
        self.assertIn("Workflow 自動改善", rendered)
        self.assertIn("Webhook 設計", rendered)
        self.assertIn("あなた: 割当を確認", rendered)
        self.assertIn("詳細: agent-status unassign", rendered)  # the screen itself shows how to release it
        self.assertIn("あなたの番 2 · 進行中 1 · 待ち 1 · 完了 1", rendered)
        self.assertIn("API 発生源 [codex]", rendered)
        self.assertNotIn("I02-P01-T003", rendered)
        self.assertEqual(maximum, 0)
        self.assertTrue(all(display_width(line) <= 180 for line in lines))
        self.assertIn("I02-P01-T003", "\n".join(workflow_list_lines(requirements, plans, tasks, 180, 20, show_all=True)[0]))

    def test_task_the_bot_ended_for_a_closed_pr_is_shown_as_finished(self):
        task = {"task_id": "loose", "phase": "docs", "state": "idle", "task_status": "ready", "agent": None,
                "repo": "o/r", "lifecycle_status": "cancelled", "closed_pr_cancelled": 7, "next_action": "x"}
        rendered = "\n".join(workflow_list_lines([], [], [task], 180, 10, show_all=True)[0])
        self.assertIn("あなたの番 0", rendered)
        self.assertIn("PR #7", rendered)

    def test_concurrent_workflow_list_scrolls_without_losing_rows(self):
        requirements = [{"requirement_id": "interview-one", "created_at": "2026-01-01"}]
        plans = [{"plan_id": "plan-one", "requirement_id": "interview-one", "status": "approved"}]
        tasks = [{"task_id": f"task-{index}", "plan_id": "plan-one", "summary": f"Task {index}",
                  "state": "idle", "created_at": f"2026-01-{index + 2:02d}"} for index in range(8)]
        first, maximum = workflow_list_lines(requirements, plans, tasks, 160, 6)
        last, _ = workflow_list_lines(requirements, plans, tasks, 160, 6, offset=maximum)
        self.assertGreater(maximum, 0)
        self.assertIn("Task 0", "\n".join(first))
        self.assertIn("Task 7", "\n".join(last))
        self.assertEqual(len(last), 6)

    def test_concurrent_workflow_list_does_not_offer_unapproved_tasks_for_assignment(self):
        requirements = [{"requirement_id": "interview-one", "created_at": "2026-01-01"}]
        plans = [{"plan_id": "plan-one", "requirement_id": "interview-one", "status": "draft",
                  "workstream": "github-app", "title": "Phase 0 docs"}]
        tasks = [{"task_id": "task-one", "plan_id": "plan-one", "pipeline_managed": True, "state": "idle",
                  "task_status": "ready", "summary": "Unapproved work"}]
        normal = "\n".join(workflow_list_lines(requirements, plans, tasks, 180, 10)[0])
        expanded = "\n".join(workflow_list_lines(requirements, plans, tasks, 180, 10, show_all=True)[0])
        self.assertNotIn("Unapproved work", normal)
        self.assertIn("Unapproved work", expanded)
        self.assertIn("あなた: 計画の承認待ち", expanded)
        self.assertIn("[承認]", expanded)

    def test_task_waiting_for_pr_merge_says_merge_not_stopped(self):
        tasks = [{"task_id": "pr-task", "state": "waiting_user", "task_status": "ready_for_review",
                  "summary": "PR work", "pr": 12, "agent": "claude",
                  "review": {"status": "approved", "missing_reviewers": []}}]
        rendered = "\n".join(workflow_list_lines([], [], tasks, 170, 10)[0])
        self.assertIn("PRを確認してマージ", rendered)
        self.assertNotIn("停止理由", rendered)
        stopped = [{"task_id": "stuck", "state": "waiting_user", "task_status": "in_progress", "summary": "Stuck"}]
        self.assertIn("停止理由を確認", "\n".join(workflow_list_lines([], [], stopped, 170, 10)[0]))

    def test_pr_task_waits_for_review_until_all_reviewers_approve(self):
        base = {"task_id": "pr-task", "state": "waiting_user", "task_status": "ready_for_review",
                "summary": "PR work", "pr": 12, "agent": "claude"}

        def render(review):
            return "\n".join(workflow_list_lines([], [], [{**base, "review": review}], 170, 10)[0])

        pending = render({"status": "pending", "expected_reviewers": ["codex", "gemini"]})
        self.assertIn("レビュー待ち（codex・gemini）", pending)
        self.assertNotIn("マージ", pending)
        self.assertIn("あなたの番 0", pending)
        partial = render({"status": "approved", "missing_reviewers": ["deepseek"]})
        self.assertIn("レビュー待ち（deepseek）", partial)
        self.assertNotIn("マージ", partial)
        fix = render({"status": "changes_requested"})
        self.assertIn("claude: レビュー指摘を修正", fix)
        self.assertNotIn("マージ", fix)
        reviewed = render({"status": "reviewed", "missing_reviewers": []})
        self.assertIn("あなた: レビュー結果を見て判断", reviewed)
        self.assertNotIn("マージ", reviewed)
        stuck = render({"status": "needs_you", "missing_reviewers": ["gemini"]})
        self.assertIn("あなた: レビューが止まった→判断", stuck)
        self.assertIn("@orch task pr-task", stuck)
        self.assertNotIn("マージ", stuck)
        for no_record in (None, {}):
            unknown = render(no_record)
            self.assertIn("あなた: レビューの状態を確認", unknown)
            self.assertNotIn("マージ", unknown)
        approved = render({"status": "approved", "missing_reviewers": []})
        self.assertIn("あなた: PRを確認してマージ", approved)
        self.assertIn("あなたの番 1", approved)

    def test_overdue_human_items_show_hours_waited(self):
        from agent_workflow.monitor_data import workflow_waited_hours
        tasks = [{"task_id": "old-pr", "state": "waiting_user", "task_status": "ready_for_review", "pr": 3,
                  "summary": "Old PR", "agent": "claude", "updated_at": "2020-01-01T00:00:00+00:00"},
                 {"task_id": "new-pr", "state": "waiting_user", "task_status": "ready_for_review", "pr": 4,
                  "summary": "New PR", "agent": "claude", "updated_at": "2999-01-01T00:00:00+00:00"}]
        rendered = "\n".join(workflow_list_lines([], [], tasks, 200, 10)[0])
        old = next(line for line in rendered.splitlines() if "Old PR" in line)
        new = next(line for line in rendered.splitlines() if "New PR" in line)
        self.assertIn("日待ち", old)
        self.assertNotIn("日待ち", new)
        from datetime import datetime, timezone
        now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
        self.assertEqual(workflow_waited_hours({"updated_at": "2026-12-27T12:00:00+00:00"}, now), 72)
        self.assertIsNone(workflow_waited_hours({"updated_at": "2026-12-30T00:00:00+00:00"}, now))
        self.assertEqual(workflow_waited_hours({"updated_at": "2026-12-30T11:00:00+00:00", "workflow_automation": {
            "blocked": {"blocked_at": "2026-12-27T12:00:00+00:00"}}}, now), 72)
        self.assertIsNone(workflow_waited_hours({"updated_at": "bad"}, now))
        # requirement rows (person must answer) get it too
        requirements = [{"requirement_id": "req-old", "status": "needs_clarification",
                         "title": "Old question", "updated_at": "2020-01-01T00:00:00+00:00"}]
        rendered = "\n".join(workflow_list_lines(requirements, [], [], 200, 10)[0])
        line = next(l for l in rendered.splitlines() if "Old question" in l)
        self.assertTrue(line.startswith("あなたの番"))
        self.assertIn("日待ち", line)

    def test_concurrent_workflow_list_preserves_legacy_task_without_plan_record(self):
        tasks = [{"task_id": "legacy-task", "state": "idle", "task_status": "ready",
                  "summary": "Legacy work"}]
        rendered = "\n".join(workflow_list_lines([], [], tasks, 160, 10)[0])
        self.assertIn("Legacy work", rendered)
        self.assertIn("あなたの番", rendered)
        self.assertIn("所有者と計画を確認", rendered)

    def test_concurrent_workflow_list_keeps_reviewed_draft_plan_with_human(self):
        requirement = [{"requirement_id": "interview-one", "created_at": "2026-01-01"}]
        for pr_state, expected in (("OPEN", "あなた: docs PRをマージ"), ("MERGED", "あなた: 計画を承認")):
            with self.subTest(pr_state=pr_state):
                plan = {"plan_id": "plan-one", "requirement_id": "interview-one", "status": "draft",
                        "workflow_contract": "v1", "ai_review": {"status": "approved", "pr_state": pr_state},
                        "task_ids": ["task-one"]}
                task = {"task_id": "task-one", "plan_id": "plan-one", "pipeline_managed": True,
                        "state": "idle", "task_status": "ready"}
                rendered = "\n".join(workflow_list_lines(requirement, [plan], [task], 180, 10)[0])
                self.assertIn("あなたの番", rendered)
                self.assertIn(expected, rendered)
                self.assertNotIn("bot: 計画担当を割当中", rendered)

    def test_paused_design_task_is_not_shown_as_waiting_for_an_agent(self):
        requirement = [{"requirement_id": "interview-one", "created_at": "2026-01-01"}]
        plan = {"plan_id": "plan-one", "requirement_id": "interview-one", "status": "approved"}
        task = {"task_id": "paused", "plan_id": "plan-one", "pipeline_managed": True, "state": "idle",
                "task_status": "ready", "phase": "docs", "summary": "Paused design",
                "lifecycle_status": "paused", "next_action": "来月に再開"}
        rendered = "\n".join(workflow_list_lines(requirement, [plan], [task], 180, 20)[0])
        self.assertIn("Paused design", rendered)
        self.assertNotIn("空きagent", rendered)
        self.assertNotIn("@orch assign", rendered)

    def test_concurrent_workflow_list_omits_superseded_task_and_checks_assignment_blocks(self):
        requirement = [{"requirement_id": "interview-one", "created_at": "2026-01-01"}]
        plan = {"plan_id": "plan-one", "requirement_id": "interview-one", "status": "approved"}
        tasks = [
            {"task_id": "old", "plan_id": "plan-one", "superseded_by": "new", "state": "needs_human"},
            {"task_id": "new", "plan_id": "plan-one", "state": "done", "task_status": "done"},
            {"task_id": "revision", "plan_id": "plan-one", "pipeline_managed": True, "state": "idle",
             "task_status": "ready", "previous_task_id": "old", "summary": "Revision pending"},
            {"task_id": "tracking", "plan_id": "plan-one", "pipeline_managed": True, "state": "idle",
             "task_status": "ready", "phase": "docs", "summary": "Tracking missing"},
            {"task_id": "missing", "plan_id": "plan-unknown", "pipeline_managed": True, "state": "idle",
             "task_status": "ready", "summary": "Plan missing"},
        ]
        rendered = "\n".join(workflow_list_lines(requirement, [plan], tasks, 180, 20)[0])
        self.assertNotIn(" old ", rendered)
        self.assertIn("Revision pending", rendered)
        self.assertIn("revision再レビュー", rendered)
        self.assertIn("Tracking missing", rendered)
        self.assertIn("lifecycle_status", rendered)
        self.assertIn("agent-status task-track", rendered)
        self.assertIn("Plan missing", rendered)
        self.assertIn("planの作成/登録", rendered)

    def test_concurrent_workflow_list_shows_interview_answer_waiting(self):
        requirement = [{"requirement_id": "interview-one", "status": "needs_clarification",
                        "desired_outcome": "Clarify API", "interview": {"run_id": "run-one"}}]
        run = {"run_id": "run-one", "state": "awaiting_answer", "questions": [{"text": "Which API?"}]}
        rendered = "\n".join(workflow_list_lines(requirement, [], [], 180, 10, runs=[run])[0])
        self.assertIn("I01", rendered)
        self.assertIn("あなたの番", rendered)
        self.assertIn("[要件]", rendered)
        self.assertIn("あなた: 質問に回答", rendered)
        orphan = "\n".join(workflow_list_lines([], [], [], 180, 10, runs=[run])[0])
        self.assertIn("Which API?", orphan)

    def test_human_detail_rows_cover_interview_and_untracked_task(self):
        requirement = {"requirement_id": "interview-one", "status": "needs_clarification",
                       "title": "Clarify API"}
        task = {"task_id": "untracked-task", "state": "idle", "summary": "Untracked"}
        details = workflow_attention_entries([requirement], [], [task], 180)
        rendered = "\n".join(workflow_list_lines([requirement], [], [task], 180, 12,
                                                human_details=details)[0])
        self.assertIn("    → @orch status", rendered)
        self.assertIn("    → @orch task untracked-task", rendered)

    def test_attention_lines_link_github_docs_and_show_approval_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            manifest = repo / "docs/workflows/plan-one/workflow.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"docs_pr": {"url": "https://github.com/owner/repo/pull/17"}}))
            reviewed = {"plan_id": "plan-one", "status": "draft", "repo_dir": str(repo), "repo": "owner/repo",
                        "workflow_contract": "v1", "task_ids": ["task-one"],
                        "ai_review": {"status": "approved", "pr_state": "MERGED"}}
            task = {"task_id": "task-one", "plan_id": "plan-one", "pipeline_managed": True,
                    "state": "idle", "task_status": "ready"}
            lines = attention_lines([], [reviewed], [task], 180)
            self.assertIn("https://github.com/owner/repo/pull/17", "\n".join(lines))
            self.assertIn("@orch plan approve plan-one", "\n".join(lines))
            self.assertEqual(workflow_docs_location(reviewed), "https://github.com/owner/repo/pull/17")
            manifest.unlink()
            self.assertEqual(workflow_docs_location(reviewed), "docs PR未作成")

    def test_docs_url_rejects_other_repositories_malformed_manifest_and_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            manifest = repo / "docs/workflows/plan-one/workflow.json"
            manifest.parent.mkdir(parents=True)
            plan = {"plan_id": "plan-one", "repo": "owner/repo", "repo_dir": str(repo)}
            for url in ("https://github.com/other/repo/pull/17", "https://example.com/owner/repo/pull/17"):
                manifest.write_text(json.dumps({"docs_pr": {"url": url}}))
                self.assertEqual(workflow_docs_location(plan), "docs PR未作成")
            manifest.write_text("{")
            self.assertEqual(workflow_docs_location(plan), "docs PR未作成")
            manifest.unlink()
            outside = Path(tmp) / "outside.json"
            outside.write_text(json.dumps({"docs_pr": {"url": "https://github.com/owner/repo/pull/17"}}))
            manifest.symlink_to(outside)
            self.assertEqual(workflow_docs_location(plan), "docs PR未作成")

    def test_attention_lines_show_retry_and_stale_task_inspection(self):
        plan = {"plan_id": "plan-one", "status": "draft", "repo": "aidabo/agent-workflow",
                "workflow_automation": {"blocked": {"reason": "docs PR creation failed", "retryable": True,
                                                     "no_docs_pr": True}}}
        task = {"task_id": "task-one", "plan_id": "plan-one", "state": "stale", "agent": "codex"}
        rendered = "\n".join(attention_lines([], [plan], [task], 180))
        self.assertIn("docs PR未作成", rendered)
        self.assertIn("停止理由: docs PR creation failed", rendered)
        self.assertIn("agent-status summary -w", rendered)
        self.assertIn("workflow-pipeline-advance --retry --plan-id plan-one", rendered)
        self.assertIn("@orch task task-one", rendered)
        self.assertIn("agent-status unassign --workspace", rendered)
        self.assertIn("--task-id task-one", rendered)

    def test_merged_docs_before_review_gives_decision_not_retry_or_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            manifest = repo / "docs/workflows/plan-one/workflow.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"docs_pr": {"url": "https://github.com/owner/repo/pull/241"}}))
            plan = {"plan_id": "plan-one", "status": "draft", "repo": "owner/repo", "repo_dir": str(repo),
                    "risk_level": "high", "constraints": ["先行 Phase 0 の計測結果とGo判断が必要"],
                    "ai_review": {"status": "needs_human", "pr_state": "MERGED", "head_sha": "a" * 40,
                                  "missing_reviewers": ["codex"]},
                    "workflow_automation": {"blocked": {"source": "plan_review", "retryable": True,
                                                        "reason": "docs PR merged before cross-review was fully approved"}}}
            detail = "\n".join(workflow_attention_entries([], [plan], [], 180)[("plan", "plan-one")])
            row = "\n".join(workflow_list_lines([], [plan], [], 180, 15)[0])
            self.assertIn("あなた: 不足レビューの対応", row)
            self.assertIn("[レビュー]", row)
            self.assertIn("i キー", row)
            self.assertIn("詳細: @orch summary --plan-id plan-one", row)
            self.assertNotIn("入力文", row)
            self.assertNotIn("docs PR merged before", row)
            self.assertLessEqual(len(row.splitlines()), 4)
            self.assertIn("停止理由: レビュー完了前に docs PR がマージされた", detail)
            self.assertIn("未完了review: codex", detail)
            self.assertIn("https://github.com/owner/repo/pull/241", detail)
            self.assertIn("計画確認: @orch summary --plan-id plan-one", detail)
            self.assertIn("不足reviewの再実施を手配するか計画を保留", detail)
            self.assertIn("Phase 0の実測とGo判断までは承認しない", detail)
            self.assertIn("入力文・不足review", detail)
            self.assertIn("入力文・保留", detail)
            self.assertIn("HEAD " + "a" * 40, detail)
            self.assertNotIn("--retry", detail)
            self.assertNotIn("@orch plan approve", detail)
            self.assertIn("人の操作: 確認: @orch summary --plan-id plan-one", workflow_human_action_line([plan]))
            warning = workflow_warning_line([plan])
            self.assertIn("不足review確認→判断", warning)
            self.assertNotIn("plan-workを再開", warning)

    def test_merged_docs_with_all_reviewers_present_points_to_findings(self):
        plan = {"plan_id": "plan-one", "status": "draft", "ai_review": {
            "status": "needs_human", "pr_state": "MERGED", "missing_reviewers": []},
            "workflow_automation": {"blocked": {"source": "plan_review", "retryable": False}}}
        self.assertFalse(merged_before_review_complete(plan))
        detail = "\n".join(workflow_attention_entries([], [plan], [], 180)[("plan", "plan-one")])
        self.assertIn("入力文・review確認", detail)
        self.assertIn("入力文・修正依頼", detail)
        self.assertIn("merge済み内容を含む最新mainから専用branch", detail)
        self.assertIn("@orch summary --plan-id plan-one", workflow_human_action_line([plan]))
        self.assertIn("COMMENT確認 / follow-up修正", workflow_human_action_line([plan]))

    def test_done_task_with_unmet_evidence_is_not_hidden_in_done(self):
        task = {"task_id": "inventory", "state": "done", "task_status": "done",
                "lifecycle_status": "blocked", "blocked_reason": "HTTP実測が未達", "pr": 243,
                "repo": "owner/repo", "summary": "API棚卸し"}
        details = workflow_attention_entries([], [], [task], 180)
        rendered = "\n".join(workflow_list_lines([], [], [task], 180, 15, human_details=details)[0])
        self.assertIn("あなたの番", rendered)
        self.assertIn("あなた: 証拠不足を確認", rendered)
        self.assertNotIn("未達理由", rendered)
        self.assertIn("    → @orch task inventory", rendered)
        self.assertIn("未達理由: HTTP実測が未達", "\n".join(details[("task", "inventory")]))
        self.assertIn("https://github.com/owner/repo/pull/243", rendered)

    def test_blocked_lifecycle_detail_keeps_reason_and_pr_url(self):
        task = {"task_id": "blocked-evidence", "state": "blocked", "task_status": "blocked",
                "lifecycle_status": "blocked", "blocked_reason": "permission evidence missing",
                "pr": 243, "repo": "owner/repo"}
        details = workflow_attention_entries([], [], [task], 180)
        rendered = "\n".join(details[("task", "blocked-evidence")])
        self.assertIn("permission evidence missing", rendered)
        self.assertIn("@orch task blocked-evidence", rendered)
        self.assertIn("https://github.com/owner/repo/pull/243", rendered)

    def test_lifecycle_blocked_non_done_tasks_keep_specific_action(self):
        tasks = [
            {"task_id": "stale", "state": "stale", "lifecycle_status": "blocked", "blocked_reason": "heartbeat"},
            {"task_id": "blocked", "state": "blocked", "lifecycle_status": "blocked", "blocked_reason": "permission"},
        ]
        rendered = "\n".join(workflow_list_lines([], [], tasks, 180, 12)[0])
        self.assertIn("割当を確認", rendered)
        self.assertIn("停止理由を確認", rendered)   # not pipeline-managed: the bot could not assign it after an answer
        self.assertNotIn("PR完了≠", rendered)

    def test_done_lifecycle_blocked_task_under_draft_plan_remains_visible(self):
        plan = {"plan_id": "plan-one", "status": "draft"}
        task = {"task_id": "done-evidence", "plan_id": "plan-one", "state": "done", "task_status": "done",
                "lifecycle_status": "blocked", "blocked_reason": "evidence pending"}
        rendered = "\n".join(workflow_list_lines([], [plan], [task], 180, 12)[0])
        self.assertIn("あなたの番", rendered)
        self.assertIn("証拠不足を確認", rendered)

    def test_unlinked_interview_and_untracked_task_show_read_only_checks(self):
        run = {"run_id": "run-one", "state": "awaiting_answer", "questions": [{"text": "どちらの案ですか？"}]}
        task = {"task_id": "orphan", "state": "idle", "task_status": "ready", "summary": "所有者不明"}
        details = workflow_attention_entries([], [], [task], 180, runs=[run])
        rendered = "\n".join(workflow_list_lines([], [], [task], 180, 15, runs=[run],
                                                 human_details=details)[0])
        self.assertIn("どちらの案ですか？", rendered)
        self.assertIn("→ monitor で o キー → 質問を見て回答を入力", rendered)
        self.assertIn("所有者と計画を確認", rendered)
        self.assertIn("→ @orch task orphan", rendered)
        self.assertIn("I01 質問: どちらの案ですか？", "\n".join(details[("run", "run-one")]))
        self.assertNotIn("@orch assign orphan", rendered)

    def test_interview_with_last_human_message_requests_record_reconciliation(self):
        run = {"run_id": "run-one", "state": "awaiting_answer",
               "questions": [{"question_id": "q-1", "text": "どちらの案ですか？"}],
               "answers": [], "messages": [{"role": "agent", "text": "どちらの案ですか？"},
                                        {"role": "human", "text": "A案です"}]}
        details = workflow_attention_entries([], [], [], 180, runs=[run])
        rendered = "\n".join(workflow_list_lines([], [], [], 180, 10, runs=[run],
                                                human_details=details)[0])
        self.assertIn("あなた: 回答記録の照合を依頼", rendered)  # until the bot has sent it
        self.assertNotIn("質問に回答", rendered)
        run["messages"][-1]["created_at"] = "2026-12-25T05:46:55+00:00"  # the field orchestrator_queue writes
        run["reconcile_requested_for"] = "2026-12-25T05:46:55+00:00"
        rendered = "\n".join(workflow_list_lines([], [], [], 180, 10, runs=[run])[0])
        self.assertIn("依頼済み", rendered)
        self.assertIn("あなたの番 0", rendered)

    def test_manual_assignment_command_wins_over_findings_ack(self):
        plan = {"plan_id": "p1", "status": "approved", "ai_review": {
            "approved_by": "docs_pr_merge", "findings_at_merge": {"critic_findings": ["x"]}}}
        task = {"task_id": "t1", "plan_id": "p1", "phase": "docs", "state": "idle", "task_status": "ready",
                "agent": None, "pipeline_managed": True, "lifecycle_status": "continue", "next_action": "作る"}
        text = "\n".join(workflow_list_lines([], [plan], [task], 220, 10, auto_assign_enabled=False)[0])
        self.assertIn("@orch assign t1", text)
        self.assertNotIn("plan-findings-ack", text)

    def test_shelved_items_leave_needs_you_but_stay_answerable(self):
        plan = {"plan_id": "p1", "status": "approved"}
        at = "2026-01-01T00:00:00+00:00"
        task = {"task_id": "t1", "plan_id": "p1", "phase": "docs", "state": "idle", "task_status": "ready", "agent": None,
                "pipeline_managed": True, "lifecycle_status": "paused", "next_action": "A か B", "updated_at": at,
                "shelved": {"at": "2026-01-04T00:00:00+00:00", "since": at}}
        run = {"run_id": "r1", "state": "awaiting_answer", "updated_at": at, "questions": [{"text": "q?"}],
               "shelved": {"at": "2026-01-04T00:00:00+00:00", "since": at}}
        lines, _ = workflow_list_lines([], [plan], [task], 220, 10, runs=[run])
        text = "\n".join(lines)
        self.assertIn("あなたの番 0", text)
        self.assertEqual(text.count("棚上げ中（o キーで再開）"), 2)

    def test_task_waiting_for_a_decision_points_to_o_key(self):
        plan = {"plan_id": "p1", "status": "approved"}
        task = {"task_id": "t1", "plan_id": "p1", "phase": "docs", "state": "idle", "task_status": "ready", "agent": None,
                "pipeline_managed": True, "lifecycle_status": "paused", "next_action": "A か B"}
        text = "\n".join(workflow_list_lines([], [plan], [task], 220, 10)[0])
        self.assertIn("判断待ち（o キーで答える）", text)
        self.assertIn("monitor で o キー", text)
        task.update({"state": "blocked", "task_status": "needs_human"})      # stopped with a blocked state too
        text = "\n".join(workflow_list_lines([], [plan], [task], 220, 10)[0])
        self.assertIn("判断待ち（o キーで答える）", text)

    def test_plan_merged_with_open_findings_tells_the_person(self):
        plan = {"plan_id": "p1", "status": "approved", "ai_review": {
            "approved_by": "docs_pr_merge", "findings_at_merge": {"critic_findings": ["x"]}}}
        task = {"task_id": "t1", "plan_id": "p1", "state": "idle", "task_status": "ready"}
        text = "\n".join(workflow_list_lines([], [plan], [task], 220, 10)[0])
        self.assertIn("指摘ありでマージ→確認", text)
        self.assertIn("agent-status plan-findings-ack --plan-id p1", text)   # the command is on its own line
        task.update({"state": "done", "task_status": "done"})                 # all tasks finished: still told
        self.assertIn("指摘ありでマージ→確認", "\n".join(workflow_list_lines([], [plan], [task], 220, 10)[0]))
        plan["ai_review"]["findings_acknowledged_at"] = "2026-12-30T00:00:00+00:00"  # the person looked: gone
        self.assertNotIn("指摘ありでマージ→確認", "\n".join(workflow_list_lines([], [plan], [task], 220, 10)[0]))
        plan["ai_review"].pop("findings_acknowledged_at")
        plan["ai_review"]["findings_at_merge"] = {}
        self.assertNotIn("指摘ありでマージ→確認", "\n".join(workflow_list_lines([], [plan], [task], 220, 10)[0]))

    def test_confirmation_waiting_interview_points_to_o_key(self):
        run = {"run_id": "run-one", "state": "awaiting_confirmation", "questions": [], "answers": [],
               "messages": [{"role": "agent", "text": "この内容で確定してよいですか"}]}
        lines = "\n".join(interview_attention_lines("I01", run, 180))
        self.assertIn("o キー", lines)
        self.assertNotIn("@orch status", lines)

    def test_interview_uses_first_unanswered_question(self):
        run = {"run_id": "run-one", "state": "awaiting_answer",
               "questions": [{"question_id": "q-1", "text": "First question"},
                             {"question_id": "q-2", "text": "Second question"}],
               "answers": [{"question_id": "q-2", "value": "answered"}]}
        rendered = "\n".join(interview_attention_lines("I01", run, 180))
        self.assertIn("First question", rendered)
        self.assertNotIn("Second question", rendered)

    def test_colliding_display_ids_keep_each_plan_and_task_command_with_its_own_row(self):
        plans = [{"plan_id": f"plan-monitor-redesign-{suffix}", "status": "draft", "title": suffix,
                  "workflow_automation": {"blocked": {"reason": f"blocked {suffix}", "retryable": True}}}
                 for suffix in ("alpha", "beta")]
        tasks = [{"task_id": f"task-monitor-redesign-{suffix}", "state": "stale", "summary": suffix,
                  "agent": "codex"} for suffix in ("alpha", "beta")]
        details = workflow_attention_entries([], plans, tasks, 180)
        rendered = "\n".join(workflow_list_lines([], plans, tasks, 180, 25, human_details=details)[0])
        lines = rendered.splitlines()
        for kind in ("plan", "task"):
            for suffix, other in (("alpha", "beta"), ("beta", "alpha")):
                row = next(index for index, line in enumerate(lines)
                           if line.startswith("あなたの番") and f"{kind}-monitor" in line and f" {suffix}" in line)
                following = "\n".join(lines[row + 1:next((i for i in range(row + 1, len(lines))
                                                            if lines[i].startswith("あなたの番")), len(lines))])
                self.assertIn(f"{kind}-monitor-redesign-{suffix}", following)
                self.assertNotIn(f"{kind}-monitor-redesign-{other}", following)

    def test_nondefault_state_root_is_in_copyable_summary_command(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "AGENT_WORKFLOW_WORKSPACE": tmp, "AGENT_WORKFLOW_STATE_ROOT": str(Path(tmp) / "custom-state")}):
            plan = {"plan_id": "plan-one", "status": "draft",
                    "workflow_automation": {"blocked": {"reason": "docs PR failed"}}}
            details = "\n".join(workflow_attention_entries([], [plan], [], 180)[("plan", "plan-one")])
            self.assertIn(f"-s {tmp}/custom-state", details)

    def test_concurrent_list_manual_assignment_names_human_and_command(self):
        plan = {"plan_id": "plan-one", "status": "approved", "title": "Ready plan"}
        task = {"task_id": "task-one", "plan_id": "plan-one", "pipeline_managed": True,
                "state": "idle", "task_status": "ready", "summary": "Ready task"}
        rendered = "\n".join(workflow_list_lines([], [plan], [task], 180, 12,
                                                auto_assign_enabled=False)[0])
        details = "\n".join(attention_lines([], [plan], [task], 180,
                                            auto_assign_enabled=False))
        self.assertIn("あなたの番", rendered)
        self.assertIn("あなた: 担当を選んで割当", rendered)
        self.assertNotIn("bot: 次の作業を準備中", rendered)
        self.assertNotIn("bot: 空きagent待ち", rendered)
        self.assertIn("@orch assign task-one <agent>", details)

    def test_closed_unmerged_dependency_needs_successor_but_existing_successor_waits(self):
        plan = {"plan_id": "plan-one", "status": "approved"}
        dependency = {"task_id": "old", "plan_id": "plan-one", "state": "done",
                      "task_status": "done", "pr_outcome": "closed_unmerged", "pr": 3}
        task = {"task_id": "next", "plan_id": "plan-one", "pipeline_managed": True,
                "state": "idle", "task_status": "ready", "depends_on": ["old"], "summary": "Next"}
        needs_you = "\n".join(workflow_list_lines([], [plan], [dependency, task], 180, 12)[0])
        self.assertIn("依存PRの後継taskを作成/確認", needs_you)
        self.assertIn("@orch task next", "\n".join(attention_lines([], [plan], [dependency, task], 180)))
        dependency["superseded_by"] = "replacement"
        replacement = {"task_id": "replacement", "plan_id": "plan-one", "state": "busy"}
        queued = "\n".join(workflow_list_lines([], [plan], [dependency, replacement, task], 180, 15)[0])
        self.assertIn("bot: 依存taskの完了待ち", queued)
        self.assertNotIn("依存PRの後継taskを作成/確認", queued)
        replacement.update({"state": "done", "task_status": "done", "pr_outcome": "closed_unmerged"})
        needs_you_again = "\n".join(workflow_list_lines([], [plan], [dependency, replacement, task], 180, 15)[0])
        self.assertIn("依存PRの後継taskを作成/確認", needs_you_again)
        dependency["superseded_by"] = ["malformed"]
        malformed = "\n".join(workflow_list_lines([], [plan], [dependency, replacement, task], 180, 15)[0])
        self.assertIn("依存PRの後継taskを作成/確認", malformed)

    def test_attention_entries_keep_all_human_actions_for_scrolling(self):
        plans = [{"plan_id": f"plan-{index}", "status": "draft",
                  "workflow_automation": {"blocked": {"retryable": True, "no_docs_pr": True}}}
                 for index in range(4)]
        task = {"task_id": "stale-task", "state": "stale", "agent": "codex"}
        lines = attention_lines([], plans, [task], 180)
        rendered = "\n".join(lines)
        self.assertIn("plan-0 docs PR未作成", rendered)
        self.assertIn("workflow-pipeline-advance --retry --plan-id plan-0", rendered)
        self.assertIn("workflow-pipeline-advance --retry --plan-id plan-3", rendered)
        self.assertIn("@orch task stale-task", rendered)

    def test_long_docs_command_wrap_without_exposing_local_path(self):
        plan_id = "plan-interview-01234567-89ab-cdef-0123-456789abcdef"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / ("a" * 80) / "repo"
            plan = {"plan_id": plan_id, "status": "draft", "repo_dir": str(repo),
                    "workflow_automation": {"blocked": {"retryable": True, "no_docs_pr": True}}}
            lines = attention_lines([], [plan], [], 160)
            self.assertTrue(all(display_width(line) <= 160 for line in lines))
            joined = "".join(line.strip() for line in lines)
            self.assertNotIn(str(repo), joined)
            self.assertIn("agent-status summary -w", joined)
            self.assertIn(f"--plan-id {plan_id}", joined)

    def test_stale_plan_work_without_eligible_plan_needs_human_but_legacy_requirement_does_not(self):
        requirement = {"requirement_id": "interview-one", "status": "clarified",
                       "title": "Clarified without confirmation_status"}
        task = {"task_id": "plan-work-one", "plan_id": "plan-one", "plan_work": True,
                "state": "stale", "agent": "claude"}
        rendered = "\n".join(workflow_list_lines([requirement], [], [task], 180, 12)[0])
        self.assertIn("bot: 計画を作成中", rendered)
        self.assertIn("あなた: 割当を確認", rendered)
        self.assertNotIn("要件summaryを確認", rendered)
        self.assertIn("@orch task plan-work-one", "\n".join(attention_lines([requirement], [], [task], 180)))

    def test_stale_plan_work_is_bot_only_when_draft_assignment_can_recover_it(self):
        requirement = {"requirement_id": "interview-one", "status": "clarified"}
        plan = {"plan_id": "plan-one", "requirement_id": "interview-one", "status": "draft"}
        digest = hashlib.sha256(b"initial").hexdigest()[:8]
        task_id = f"plan-work-draft-plan-one-{digest}"
        task = {"task_id": task_id, "plan_id": "plan-one", "plan_work": True,
                "state": "stale", "agent": "claude"}
        def check(bot_expected: bool, auto_assign: bool = True):
            rendered = "\n".join(workflow_list_lines([requirement], [plan], [task], 180, 12,
                                                    auto_assign_enabled=auto_assign)[0])
            details = "\n".join(attention_lines([requirement], [plan], [task], 180,
                                              auto_assign_enabled=auto_assign))
            if bot_expected:
                self.assertIn("bot: 再割当中", rendered)
                self.assertNotIn(f"@orch task {task_id}", details)
            else:
                self.assertIn("あなた: 割当を確認", rendered)
                self.assertIn(f"@orch task {task_id}", details)
        check(True)
        check(False, auto_assign=False)
        plan["status"] = "approved"
        check(False)
        plan["status"] = "draft"
        plan["ai_review"] = {"status": "pending"}
        check(False)

    def test_plan_section_is_one_row_per_item_without_long_ids_or_prompts(self):
        plan_id = "plan-interview-052fca37-f88a-48dc-b836-21af0fbadccc"
        requirement = {"requirement_id": "interview-one", "created_at": "2026-01-01"}
        plan = {"plan_id": plan_id, "requirement_id": "interview-one", "status": "draft",
                "title": "Phase 0のdocs",
                "ai_review": {"status": "needs_human", "pr_state": "MERGED", "missing_reviewers": ["codex"]},
                "workflow_automation": {"blocked": {"source": "plan_review",
                                                    "reason": "docs PR merged before cross-review was fully approved"}}}
        for width in (100, 180):
            with self.subTest(width=width):
                lines = workflow_list_lines([requirement], [plan], [], width, 20)[0]
                self.assertIn("あなたの番 1 · 進行中 0 · 待ち 0 · 完了 0", lines[0])
                main = next(line for line in lines if line.startswith("あなたの番"))
                self.assertIn("I01-P01", main)
                self.assertIn("あなた: 不足レビューの対応", main)
                self.assertIn("③レビュー" if width < 150 else "[レビュー]", main)
                self.assertNotIn(plan_id, main)
                self.assertLessEqual(display_width(main), width)
                rendered = "\n".join(lines)
                self.assertNotIn("入力文", rendered)
                self.assertNotIn("merged before", rendered)
                self.assertIn(f"@orch summary --plan-id {plan_id}", rendered)

    def test_stop_reason_translation_falls_back_to_original_in_detail(self):
        from agent_workflow.monitor_data import stop_reason_ja
        self.assertEqual(stop_reason_ja("docs PR merged before cross-review was fully approved"),
                         "レビュー完了前に docs PR がマージされた")
        self.assertIsNone(stop_reason_ja("something unexpected"))
        plan = {"plan_id": "plan-one", "status": "draft",
                "workflow_automation": {"blocked": {"reason": "something unexpected"}}}
        detail = "\n".join(workflow_attention_entries([], [plan], [], 180)[("plan", "plan-one")])
        self.assertIn("停止理由: something unexpected", detail)

    def test_reviewed_plan_waiting_for_docs_merge_is_at_approval_stage(self):
        plan = {"plan_id": "plan-one", "status": "draft", "workflow_contract": "v1", "title": "Docs",
                "ai_review": {"status": "approved", "pr_state": "OPEN"}, "task_ids": ["task-one"]}
        task = {"task_id": "task-one", "plan_id": "plan-one", "pipeline_managed": True,
                "state": "idle", "task_status": "ready"}
        main = next(line for line in workflow_list_lines([], [plan], [task], 180, 10)[0]
                    if line.startswith("あなたの番"))
        self.assertIn("[承認]", main)
        self.assertIn("あなた: docs PRをマージ", main)

    def test_multiple_missing_reviewers_do_not_point_to_i_key(self):
        plan = {"plan_id": "plan-one", "status": "draft", "title": "Docs",
                "ai_review": {"status": "needs_human", "pr_state": "MERGED",
                              "missing_reviewers": ["codex", "claude"]},
                "workflow_automation": {"blocked": {"source": "plan_review", "reason": "x"}}}
        rendered = "\n".join(workflow_list_lines([], [plan], [], 180, 10)[0])
        self.assertNotIn("i キー", rendered)
        self.assertIn("人が手配", rendered)
        self.assertIn("@orch summary --plan-id plan-one", rendered)

    def test_next_label_strips_plan_id_suffix_and_command_line_wraps(self):
        from agent_workflow.monitor_data import workflow_next_label, workflow_wrap_command
        self.assertEqual(workflow_next_label("bot · 何か（plan=plan-interview-abc）"), "bot: 何か")
        plan_id = "plan-interview-052fca37-f88a-48dc-b836-21af0fbadccc"
        lines = workflow_wrap_command(f"    → @orch plan approve {plan_id}", 40)
        self.assertTrue(all(display_width(line) <= 40 for line in lines))
        self.assertGreater(len(lines), 1)
        self.assertIn(plan_id, "".join(line.strip() for line in lines))
        plan = {"plan_id": plan_id, "status": "draft", "workflow_contract": "v1", "title": "Docs",
                "ai_review": {"status": "approved", "pr_state": "MERGED"}, "task_ids": ["t"]}
        task = {"task_id": "t", "plan_id": plan_id, "pipeline_managed": True, "state": "idle", "task_status": "ready"}
        rendered = workflow_list_lines([], [plan], [task], 90, 20)[0]
        self.assertTrue(all(display_width(line) <= 90 for line in rendered))

    def test_taskless_reviewed_plan_asks_human_for_draft_request(self):
        plan = {"plan_id": "plan-one", "status": "draft", "workflow_contract": "v1",
                "ai_review": {"status": "approved", "pr_state": "MERGED"}}
        rendered = "\n".join(workflow_list_lines([], [plan], [], 180, 12)[0])
        self.assertIn("あなた: agentにtask草案を依頼", rendered)
        self.assertNotIn("あなた: agent:", rendered)
        self.assertNotIn("bot: agent:", rendered)
