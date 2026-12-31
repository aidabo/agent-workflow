import select
import shutil
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
SPEC = importlib.util.spec_from_file_location("agent_notify_status", ROOT / "agent-notify/status.py")
STATUS = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(STATUS)


class _TTY:
    def isatty(self):
        return True


class _Reviews:
    def render(self):
        return ["review"] * STATUS.review_lines_free()


class _EmptyReviews:
    def render(self):
        return []


# These tests cover the compact legacy layout, which is now used only below the board's minimum size.
LEGACY_LAYOUT = lambda test: patch.object(STATUS, "BOARD_MIN_COLUMNS", 160)(patch.object(STATUS, "BOARD_MIN_ROWS", 32)(test))


class MonitorFrameTests(unittest.TestCase):
    def setUp(self):
        self.monitor_state_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.monitor_state_tmp.cleanup)
        self.review_state_patch = patch.object(
            STATUS, "review_state_dir", return_value=Path(self.monitor_state_tmp.name),
        )
        self.review_state_patch.start()
        self.addCleanup(self.review_state_patch.stop)

    def test_needs_you_colors_only_status_and_human_action(self):
        row = "あなたの番  I01-P01           Phase 0 docs  要件›計画›レビュー›[承認]›作業›PR   あなた: 計画を承認"
        colored = STATUS.color_workflow_list_line(row)
        self.assertEqual(STATUS.ANSI.sub("", colored), row)
        self.assertIn(STATUS.RESET + "  I01-P01           Phase 0 docs", colored)
        self.assertIn(STATUS.YELLOW + STATUS.BOLD + "[承認]", colored)
        self.assertIn(STATUS.YELLOW + STATUS.BOLD + "あなた: 計画を承認", colored)
        command = "    → @orch plan approve plan-one"
        self.assertEqual(STATUS.ANSI.sub("", STATUS.color_workflow_list_line(command)), command)

    def test_wide_frame_without_auto_assignment_keeps_manual_command_at_minimum_size(self):
        review = SimpleNamespace(render=lambda: ["Open", "PR #1"])
        plan = {"plan_id": "plan-one", "status": "approved", "title": "Manual assignment"}
        task = {"task_id": "task-one", "plan_id": "plan-one", "pipeline_managed": True,
                "state": "idle", "task_status": "ready", "summary": "Ready task"}
        with patch.dict(os.environ, {"AGENT_WORKFLOW_AUTO_ADVANCE": "1",
                                  "AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS": ""}), \
             patch.object(STATUS, "gh_limit_line", return_value="gh: cached"), \
             patch.object(STATUS, "workflow_warning_line", return_value=""), \
             patch.object(STATUS, "pipeline_event_lines", return_value=[]), \
             patch.object(STATUS, "interview_run_records", return_value=[]):
            rendered = STATUS.ANSI.sub("", STATUS.concurrent_workflow_frame(
                review, [task], ["codex busy"], ["Open", "PR #1"], [plan], [],
                32, 160, False, 0))
        self.assertIn("PR #1", rendered)
        self.assertIn("あなた: 担当を選んで割当", rendered)
        self.assertIn("→ @orch assign task-one <agent>", rendered)
        self.assertNotIn("bot: 空きagent待ち", rendered)

    def test_wide_frame_auto_advance_off_requires_human_for_stale_plan_work(self):
        requirement = {"requirement_id": "interview-one", "status": "clarified"}
        plan = {"plan_id": "plan-one", "requirement_id": "interview-one", "status": "draft"}
        task = {"task_id": "plan-work-one", "plan_id": "plan-one", "plan_work": True,
                "state": "stale", "agent": "claude"}
        with patch.dict(os.environ, {"AGENT_WORKFLOW_AUTO_ADVANCE": "0",
                                  "AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS": "claude"}), \
             patch.object(STATUS, "gh_limit_line", return_value="gh: cached"), \
             patch.object(STATUS, "workflow_warning_line", return_value=""), \
             patch.object(STATUS, "pipeline_event_lines", return_value=[]), \
             patch.object(STATUS, "interview_run_records", return_value=[]):
            rendered = STATUS.ANSI.sub("", STATUS.concurrent_workflow_frame(
                SimpleNamespace(), [task], ["claude idle"], [], [plan], [requirement],
                32, 160, False, 0))
        self.assertIn("あなた: 割当を確認", rendered)
        self.assertIn("→ @orch task plan-work-one", rendered)
        self.assertNotIn("bot: 再割当中", rendered)

    def test_minimum_wide_frame_keeps_human_actions_scrollable_with_many_reviews(self):
        plans = [{"plan_id": f"plan-{index}", "status": "draft",
                  "workflow_automation": {"blocked": {"retryable": True, "no_docs_pr": True}}}
                 for index in range(4)]
        task = {"task_id": "stale-task", "state": "stale", "agent": "codex"}
        review_lines = [f"PR #{index}" for index in range(10)]
        with patch.dict(os.environ, {"AGENT_WORKFLOW_AUTO_ADVANCE": "1",
                                  "AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS": "codex"}), \
             patch.object(STATUS, "gh_limit_line", return_value="gh: cached"), \
             patch.object(STATUS, "workflow_warning_line", return_value=""), \
             patch.object(STATUS, "pipeline_event_lines", return_value=["event one", "event two"]), \
             patch.object(STATUS, "interview_run_records", return_value=[]):
            rendered = STATUS.ANSI.sub("", STATUS.concurrent_workflow_frame(
                SimpleNamespace(), [task], ["codex busy", "claude busy", "deepseek busy"],
                review_lines, plans, [], 32, 160, False, 0))
            tail = STATUS.ANSI.sub("", STATUS.concurrent_workflow_frame(
                SimpleNamespace(), [task], ["codex busy", "claude busy", "deepseek busy"],
                review_lines, plans, [], 32, 160, False, STATUS.monitor_end_offset()))
        self.assertLessEqual(len(rendered.splitlines()), 32)
        self.assertIn("plan-0", rendered)
        self.assertIn("docs PR未作成の理由を確認", rendered)
        self.assertIn("--retry --plan-id plan-0", rendered)
        self.assertIn("@orch task stale-task", tail)
        self.assertNotIn("pipeline:", rendered)

    def test_wide_frame_uses_concurrent_status_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for kind in ("requirements", "plans", "tasks"):
                (root / kind).mkdir()
            (root / "requirements/interview-one.json").write_text(json.dumps({
                "requirement_id": "interview-one", "created_at": "2026-01-01",
            }))
            (root / "plans/plan-one.json").write_text(json.dumps({
                "plan_id": "plan-one", "requirement_id": "interview-one", "status": "approved",
                "title": "GitHub App Phase 0", "created_at": "2026-01-02",
            }))
            (root / "tasks/task-one.json").write_text(json.dumps({
                "task_id": "task-one", "plan_id": "plan-one", "state": "stale", "agent": "codex",
                "summary": "API inventory", "created_at": "2026-01-03",
            }))
            review = SimpleNamespace(render=lambda: ["Open", "PR #1"])
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((180, 40))), \
                 patch.object(STATUS, "agent_lines", return_value=["codex busy"]), \
                 patch.object(STATUS, "gh_limit_line", return_value="gh: cached"):
                lines = STATUS.ANSI.sub("", STATUS.frame(review)).splitlines()
            rendered = "\n".join(lines)
            self.assertIn("計画・設計・タスク", rendered)
            self.assertIn("I01-P01-T001", rendered)
            self.assertIn("API inventory", rendered)
            self.assertIn("PR #1", rendered)
            self.assertNotIn("FLOW interview", rendered)
            self.assertLessEqual(len(lines), 40)

    def test_wide_frame_shows_only_human_actions_beside_needs_you(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for kind in ("requirements", "plans", "tasks", "orchestrator/runs", "pipeline"):
                (root / kind).mkdir(parents=True, exist_ok=True)
            (root / "plans/blocked.json").write_text(json.dumps({
                "plan_id": "blocked", "status": "draft", "title": "Blocked docs",
                "ai_review": {"status": "needs_human"},
                "workflow_automation": {"blocked": {"reason": "docs PR creation failed: target worktree is dirty", "retryable": True}},
            }))
            (root / "plans/approved-review.json").write_text(json.dumps({
                "plan_id": "approved-review", "status": "draft", "title": "Ready for approval",
                "workflow_contract": "v1", "task_ids": ["task-one"],
                "ai_review": {"status": "approved", "pr_state": "MERGED"},
            }))
            (root / "tasks/task-one.json").write_text(json.dumps({
                "task_id": "task-one", "plan_id": "approved-review", "state": "idle",
                "task_status": "ready", "pipeline_managed": True,
            }))
            (root / "orchestrator/runs/run-one.json").write_text(json.dumps({
                "run_id": "run-one", "state": "awaiting_answer", "questions": [{"text": "What should change?"}],
            }))
            (root / "pipeline/events.jsonl").write_text(json.dumps({
                "schema_version": 1, "stage": "plan", "action": "plan_created",
                "plan_id": "approved-review", "created_at": "2026-01-01",
            }) + "\n")
            review = SimpleNamespace(render=lambda: ["Open", "PR #1"])
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((180, 45))), \
                 patch.object(STATUS, "agent_lines", return_value=[]), \
                 patch.object(STATUS, "gh_limit_line", return_value="gh: cached"), \
                 patch.object(STATUS, "PLAN_WORK_NOTICE", "割当待ち"), \
                 patch.object(STATUS, "WORKFLOW_PIPELINE_NOTICE", "plan=blocked停止"):
                rendered = STATUS.ANSI.sub("", STATUS.frame(review))
            self.assertIn("→ agent-status workflow-pipeline-advance --retry --plan-id blocked", rendered)
            self.assertIn("詳細: @orch summary --plan-id blocked", rendered)
            self.assertNotIn("停止理由:", rendered)
            self.assertIn("@orch plan approve approved-review", rendered)
            self.assertNotIn("計画task 割当待ち", rendered)
            self.assertNotIn("pipeline: plan=blocked停止", rendered)
            self.assertIn("What should change?", rendered)
            self.assertIn("質問に回答", rendered)
            self.assertIn("→ monitor で o キー → 質問を見て回答を入力", rendered)

    def test_wide_frame_end_offset_includes_plan_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "tasks").mkdir()
            for index in range(40):
                (root / f"plans/plan-{index}.json").write_text(json.dumps({
                    "plan_id": f"plan-{index}", "status": "draft", "title": f"Plan {index}",
                }))
            review = SimpleNamespace(render=lambda: [])
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((180, 32))), \
                 patch.object(STATUS, "agent_lines", return_value=[]), \
                 patch.object(STATUS, "gh_limit_line", return_value="gh: cached"):
                STATUS.frame(review)
                self.assertGreater(STATUS.monitor_end_offset(), len(STATUS.task_records()))
                tail = STATUS.ANSI.sub("", STATUS.frame(review, task_offset=STATUS.monitor_end_offset()))
            self.assertIn("Plan 9", tail)

    def test_gh_limit_line_uses_cached_rate_limit_command(self):
        STATUS.GH_LIMIT_CACHE.update({"at": 0.0, "line": "gh: unavailable"})
        completed = subprocess.CompletedProcess([], 0, stdout="123/5000 remaining 4877 reset 2026-12-23 12:00:00 JST\n", stderr="")
        with patch.object(STATUS.subprocess, "run", return_value=completed) as run:
            self.assertEqual(STATUS.gh_limit_line(), "gh: 123/5000 remaining 4877 reset 2026-12-23 12:00:00 JST")
            run.assert_called_once()

    def test_gh_limit_line_is_cached_for_five_minutes(self):
        STATUS.GH_LIMIT_CACHE.update({"at": time.time(), "line": "gh: cached"})
        with patch.object(STATUS.subprocess, "run") as run:
            self.assertEqual(STATUS.gh_limit_line(), "gh: cached")
            run.assert_not_called()

    def test_exhausted_gh_limit_line_is_highlighted(self):
        self.assertIn(STATUS.RED + STATUS.BOLD, STATUS.color_gh_limit_line("gh: 5000/5000 remaining 0 reset now"))
        self.assertNotIn(STATUS.RED, STATUS.color_gh_limit_line("gh: 100/5000 remaining 4900 reset now"))

    def test_review_poll_defaults_are_rate_limit_friendly(self):
        # S1（2026-12-30）: 30/10 秒 → 60/30 秒、rate_limit の照会は 5 → 15 分
        self.assertEqual(STATUS.DEFAULT_REVIEW_INTERVAL, 60.0)
        self.assertEqual(STATUS.DEFAULT_BUSY_REVIEW_INTERVAL, 30.0)
        self.assertEqual(STATUS.DEFAULT_GH_LIMIT_INTERVAL, 900.0)

    def test_gh_limit_query_reports_core_and_graphql(self):
        STATUS.GH_LIMIT_CACHE.update({"at": 0.0, "line": "gh: unavailable"})
        completed = subprocess.CompletedProcess([], 0, stdout="1/5000 graphql 2/5000 remaining 4999 reset now\n", stderr="")
        with patch.object(STATUS.subprocess, "run", return_value=completed) as run:
            STATUS.gh_limit_line()
        query = run.call_args.args[0][-1]
        self.assertIn("$r.graphql.used", query)
        self.assertIn("$r.core.used", query)

    def test_review_poll_intervals_default_to_balanced_values_and_support_environment_overrides(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(STATUS.positive_interval(None, "AGENT_WORKFLOW_MONITOR_REVIEW_INTERVAL", 30), 30)
            self.assertEqual(STATUS.positive_interval(None, "AGENT_WORKFLOW_MONITOR_BUSY_REVIEW_INTERVAL", 10), 10)
        with patch.dict(os.environ, {
            "AGENT_WORKFLOW_MONITOR_REVIEW_INTERVAL": "45",
            "AGENT_WORKFLOW_MONITOR_BUSY_REVIEW_INTERVAL": "15",
        }, clear=True):
            self.assertEqual(STATUS.positive_interval(None, "AGENT_WORKFLOW_MONITOR_REVIEW_INTERVAL", 30), 45)
            self.assertEqual(STATUS.positive_interval(None, "AGENT_WORKFLOW_MONITOR_BUSY_REVIEW_INTERVAL", 10), 15)

    def test_review_poll_lock_allows_one_monitor_and_rejects_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"CROSS_REVIEW_STATE_DIR": tmp}, clear=False):
            with STATUS.review_poll_lock() as owner:
                self.assertTrue(owner)
                with STATUS.review_poll_lock() as duplicate:
                    self.assertFalse(duplicate)

    def test_pane_send_lock_serializes_sends_across_monitor_threads(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(STATUS, "review_state_dir", return_value=Path(tmp)):
            acquired = threading.Event()
            release = threading.Event()

            def wait_for_send_lock():
                with STATUS.pane_send_lock():
                    acquired.set()
                    release.wait(1)

            with STATUS.pane_send_lock():
                worker = threading.Thread(target=wait_for_send_lock)
                worker.start()
                time.sleep(0.05)
                self.assertFalse(acquired.is_set())
            self.assertTrue(acquired.wait(1))
            release.set()
            worker.join(1)
            self.assertFalse(worker.is_alive())

    def test_pane_send_lock_timeout_returns_without_waiting_forever(self):
        with STATUS.pane_send_lock():
            with self.assertRaises(TimeoutError):
                with STATUS.pane_send_lock(timeout=0.01):
                    self.fail("timed-out lock must not be acquired")

    def test_review_snapshot_is_shared_until_expired(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"CROSS_REVIEW_STATE_DIR": tmp}, clear=False):
            STATUS.write_review_snapshot(["cross-review APPROVED", "Open", "none"])
            self.assertEqual(STATUS.read_review_snapshot()[0], ["cross-review APPROVED", "Open", "none"])

    def test_two_monitors_share_one_poll_and_refresh_after_interval(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"CROSS_REVIEW_STATE_DIR": tmp}, clear=False):
            reviews = []
            for _ in range(2):
                item = STATUS.ReviewStatus.__new__(STATUS.ReviewStatus)
                item.interval, item.busy_interval = 30, 10
                item.lines, item.updated = [], 0
                item.lock = STATUS.threading.Lock()
                item.once = False
                reviews.append(item)
            result = subprocess.CompletedProcess([], 0, "cross-review APPROVED\nOpen\nnone\n", "")
            with patch.object(STATUS.subprocess, "run", return_value=result) as run:
                reviews[0].refresh_once()
                reviews[1].refresh_once()
                self.assertEqual(run.call_count, 1)
                self.assertEqual(reviews[1].updated, STATUS.review_snapshot_path().stat().st_mtime)
                os.utime(STATUS.review_snapshot_path(), (time.time() - 31, time.time() - 31))
                reviews[1].refresh_once()
                self.assertEqual(run.call_count, 2)

    def test_once_forces_poll_and_lock_contention_reads_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"CROSS_REVIEW_STATE_DIR": tmp}, clear=False):
            STATUS.write_review_snapshot(["cross-review old"])
            item = STATUS.ReviewStatus.__new__(STATUS.ReviewStatus)
            item.interval, item.busy_interval = 1e9, 1e9
            item.lines, item.updated = [], 0
            item.lock = STATUS.threading.Lock()
            item.once = True
            result = subprocess.CompletedProcess([], 0, "cross-review new\n", "")
            with STATUS.review_poll_lock(), patch.object(STATUS.subprocess, "run", return_value=result) as run:
                self.assertEqual(item.refresh_once(force=True), 0.5)
                self.assertEqual(item.lines, [])
                run.assert_not_called()
            with patch.object(STATUS.subprocess, "run", return_value=result):
                item.refresh_once(force=True)
            self.assertEqual(item.lines, ["cross-review new"])

    def test_review_summary_keeps_update_stamp_when_pr_rows_use_full_width(self):
        review = STATUS.ReviewStatus.__new__(STATUS.ReviewStatus)
        review.lines = ["cross-review " + ("APPROVED " * 20)]
        review.updated = time.time()
        review.lock = STATUS.threading.Lock()
        with patch.object(STATUS.sys, "stdout", _TTY()), \
             patch.object(STATUS.shutil, "get_terminal_size", return_value=os.terminal_size((60, 24))):
            line = review.render()[0]
        plain = STATUS.ANSI.sub("", line)
        self.assertIn("更新", plain)
        self.assertLessEqual(STATUS.display_width(plain), 60)

    def test_pipeline_colors_only_pipeline_rows(self):
        warning = "  ⚠ WARNING Queue review state needs a person"
        self.assertEqual(STATUS.color_pipeline_line(warning), warning)
        queue = STATUS.color_pipeline_line("  pipeline: plan  Queue 2件 | Queue summary")
        self.assertEqual(queue.count(STATUS.RED + STATUS.BOLD), 1)
        self.assertIn("Queue summary", queue)
        titled = STATUS.color_pipeline_line("  pipeline: GitHub App | interview-123  PlanReview 2/3 (確認中)")
        self.assertIn(STATUS.YELLOW + STATUS.BOLD + "PlanReview", titled)

    def test_human_next_action_has_distinct_color(self):
        line = "  現在: draft | 次=人:内容確認→approve"
        self.assertIn(STATUS.YELLOW + STATUS.BOLD, STATUS.color_human_next_action(line))
        self.assertIn(STATUS.YELLOW + STATUS.BOLD, STATUS.color_human_next_action("  P01 入力文・不足review: merged HEADを再レビュー"))
        self.assertNotIn(STATUS.YELLOW + STATUS.BOLD, STATUS.color_human_next_action("  現在: review確認待ち | 次=agent作業"))

    def test_human_command_tail_highlights_supported_commands_without_changing_text(self):
        for line in (
            "  plan確認: @orch summary --plan-id plan-one",
            "  操作: agent-status workflow-review-sync --plan-id plan-one",
            f"  既存色 {STATUS.CYAN}説明{STATUS.RESET} @orch task task-one",
        ):
            colored = STATUS.color_human_command_tail(line)
            self.assertIn(STATUS.MAGENTA + STATUS.BOLD, colored)
            self.assertEqual(STATUS.ANSI.sub("", colored), STATUS.ANSI.sub("", line))
        plain = "  説明だけで実行commandはありません"
        self.assertEqual(STATUS.color_human_command_tail(plain), plain)
        command_row = STATUS.color_human_next_action("  コマンド: @orch summary --plan-id plan-one")
        self.assertIn(STATUS.MAGENTA + STATUS.BOLD, command_row)
    def test_review_row_allocation_has_medium_pane_boundary(self):
        self.assertEqual(STATUS.preferred_review_rows(10, 30), 7)
        self.assertEqual(STATUS.preferred_review_rows(10, 39), 9)
        self.assertEqual(STATUS.preferred_review_rows(10, 40), 10)

    def test_workflow_flow_colors_completed_current_and_next_arrow(self):
        from agent_workflow.monitor_data import workflow_flow_line
        line = workflow_flow_line(
            [{"requirement_id": "req", "confirmation_status": "confirmed"}],
            [{"plan_id": "plan", "requirement_id": "req", "status": "draft", "ai_review": {"status": "pending"}}],
            [{"plan_id": "plan", "task_status": "ready", "agent": None}],
        )
        colored = STATUS.color_workflow_flow(line)
        self.assertIn(STATUS.GREEN, colored)
        self.assertIn(STATUS.YELLOW + STATUS.BOLD, colored)
        self.assertIn(STATUS.BLINK + STATUS.YELLOW, colored)

    def test_workflow_flow_marks_completed_provider_stage_green(self):
        from agent_workflow.monitor_data import workflow_flow_line
        line = workflow_flow_line(
            [{"requirement_id": "req", "confirmation_status": "confirmed"}],
            [{"plan_id": "plan", "requirement_id": "req", "status": "approved"}],
            [{"plan_id": "plan", "task_status": "done", "state": "done", "agent": "codex"}],
        )
        colored = STATUS.color_workflow_flow(line)
        self.assertNotIn(STATUS.YELLOW + STATUS.BOLD + "provider[codex/done]", colored)
        self.assertIn(STATUS.GREEN + "provider[codex/done]", colored)

    @LEGACY_LAYOUT

    def test_workflow_flow_is_kept_on_its_own_row(self):
        with patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "state_records", side_effect=lambda kind: [{"plan_id": "plan", "status": "draft"}] if kind == "plans" else []), \
             patch.object(STATUS, "agent_lines", return_value=[]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))), \
             patch.object(STATUS.sys, "stdout", _TTY()):
            rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
        self.assertIn("FLOW interview(要件)", rendered)

    @LEGACY_LAYOUT

    def test_all_task_view_replaces_wide_workflow_card_with_full_task_list(self):
        records = [
            {"task_id": "current", "plan_id": "plan-current", "summary": "Current plan task",
             "pipeline_managed": True, "agent": "codex", "state": "busy", "task_status": "in_progress"},
            {"task_id": "other", "plan_id": "plan-other", "summary": "Other plan task",
             "pipeline_managed": True, "agent": "claude", "state": "busy", "task_status": "in_progress"},
        ]
        plans = [{"plan_id": "plan-current", "status": "draft", "task_ids": ["current"]}]
        with patch.object(STATUS, "task_records", return_value=records), \
             patch.object(STATUS, "state_records", side_effect=lambda kind: plans if kind == "plans" else []), \
             patch.object(STATUS, "agent_lines", return_value=[]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))):
            rendered = STATUS.ANSI.sub("", STATUS.frame(_Reviews(), task_view_all=True))
        self.assertNotIn("FLOW interview(要件)", rendered)
        self.assertIn("TASK | task / agent / state / 次", rendered)
        self.assertIn("Current plan task", rendered)
        self.assertIn("Other plan task", rendered)
    def test_monitor_key_decoder_prioritizes_arrow_sequences(self):
        self.assertEqual(STATUS.decode_monitor_key("\x1b[A"), "up")
        self.assertEqual(STATUS.decode_monitor_key("\x1b[B"), "down")
        self.assertEqual(STATUS.decode_monitor_key("\x1b"), "pending")
        self.assertEqual(STATUS.decode_monitor_key("A"), "toggle")
        self.assertEqual(STATUS.decode_monitor_key("i"), "send_review_prompt")
        self.assertEqual(STATUS.decode_monitor_key("G"), "end")

    @LEGACY_LAYOUT

    def test_frame_names_the_review_plan_assignment_and_execution_sections(self):
        records = [{"task_id": "task", "plan_id": "plan", "pipeline_managed": True,
                    "agent": None, "state": "idle", "task_status": "ready"}]
        plans = [{"plan_id": "plan", "status": "draft", "task_ids": ["task"]}]
        with patch.object(STATUS, "task_records", return_value=records), \
             patch.object(STATUS, "state_records", side_effect=lambda kind: plans if kind == "plans" else []), \
             patch.object(STATUS, "agent_lines", return_value=[]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))):
            rendered = STATUS.ANSI.sub("", STATUS.frame(_Reviews()))
        self.assertIn("PR・コードレビュー", rendered)
        self.assertIn("計画・設計 | plan / review / 次", rendered)
        self.assertNotIn("TASK | task / agent / state / 次", rendered)
        self.assertIn("対象要件", rendered)
        self.assertNotIn("実装・割り当て", rendered)
        self.assertNotIn("実装taskの進捗", rendered)

    @LEGACY_LAYOUT

    def test_wide_plan_frame_keeps_stale_visible_and_excludes_it_from_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            records = [{"task_id": "stale-task", "plan_id": "plan", "pipeline_managed": True,
                        "agent": "codex", "state": "stale", "task_status": "in_progress"}]
            plans = [{"plan_id": "plan", "status": "draft", "task_ids": ["stale-task"]}]
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                 patch.object(STATUS, "task_records", return_value=records), \
                 patch.object(STATUS, "state_records", side_effect=lambda kind: plans if kind == "plans" else []), \
                 patch.object(STATUS, "workflow_pipeline_lines", return_value=["  pipeline: synthetic"]), \
                 patch.object(STATUS, "agent_lines", return_value=[]), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))):
                rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
            self.assertIn("stale: stale-task", rendered)
            self.assertIn("実行中:0", rendered)

    def test_frame_adds_pipeline_cards_and_recent_events_on_wide_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            workspace = root.parent.parent
            for kind in ("requirements", "plans", "tasks", "orchestrator/runs", "pipeline"):
                (root / kind).mkdir(parents=True, exist_ok=True)
            (workspace / "workflow.yaml").write_text("max_plan_review_rounds: 3\n", encoding="utf-8")
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "desired_outcome": "通知フロー", "interview": {"run_id": "run"},
            }))
            (root / "orchestrator/runs/run.json").write_text(json.dumps({
                "run_id": "run", "state": "awaiting_answer", "round": 2,
                "questions": [{"question_id": "q1"}, {"question_id": "q2"}],
                "answers": [],
            }))
            (root / "pipeline/events.jsonl").write_text(json.dumps({
                "schema_version": 1, "event_id": "e1", "occurred_at": "2026-12-16T12:01:00Z",
                "stage": "interview", "action": "answer_recorded", "requirement_id": "req",
            }) + "\n")
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": str(root)}), \
                 patch.object(STATUS, "agent_lines", return_value=[]), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))):
                rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
            self.assertIn("pipeline (未割当:0 / 実行中:0 / 完了:0)", rendered)
            self.assertIn("Active / Pending", rendered)
            self.assertIn("Interview: 回答待ち R2", rendered)
            self.assertIn("Recent Pipeline Events", rendered)
            self.assertIn("回答を記録", rendered)
            self.assertLessEqual(len(rendered.splitlines()), 40)

    def test_small_or_narrow_board_hides_pipeline_panel(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            for kind in ("requirements", "plans", "tasks", "pipeline"):
                (root / kind).mkdir(parents=True, exist_ok=True)
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "pending",
            }))
            (root / "pipeline/events.jsonl").write_text(json.dumps({
                "schema_version": 1, "event_id": "e1", "stage": "interview", "action": "question_added",
            }) + "\n")
            for width, height in ((120, 20), (80, 40)):
                with self.subTest(width=width, height=height), \
                     patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": str(root)}), \
                     patch.object(STATUS, "agent_lines", return_value=[]), \
                     patch.object(STATUS.sys, "stdout", _TTY()), \
                     patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((width, height))):
                    rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
                self.assertNotIn("Active / Pending", rendered)
                self.assertNotIn("Recent Pipeline Events", rendered)

    @LEGACY_LAYOUT

    def test_plan_approval_command_stays_visible_with_pipeline_panel(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            for kind in ("requirements", "plans", "tasks", "pipeline"):
                (root / kind).mkdir(parents=True, exist_ok=True)
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "desired_outcome": "検証済みworkflow計画",
            }))
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft", "workflow_contract": "v1",
                "task_ids": ["task"], "ai_review": {"status": "approved", "pr_state": "MERGED"},
            }))
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "pipeline_managed": True,
                "agent": None, "state": "idle", "task_status": "ready",
            }))
            (root / "pipeline/events.jsonl").write_text(json.dumps({
                "schema_version": 1, "event_id": "e1", "stage": "plan_review", "action": "plan_review_imported",
            }) + "\n")
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": str(root)}), \
                 patch.object(STATUS, "agent_lines", return_value=[]), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 28))):
                rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
            self.assertIn("@orch plan approve plan", rendered)
            self.assertIn("Active / Pending", rendered)

    def test_frame_omits_pr_review_header_when_review_output_is_empty(self):
        with patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_lines", return_value=[]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))):
            rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
        self.assertNotIn("PR・コードレビュー", rendered)
        self.assertIn("計画・設計 | plan / review / 次", rendered)

    def test_workflow_table_headers_stay_in_their_sections(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "tasks").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "status": "draft", "task_ids": ["task"],
                "ai_review": {"status": "changes_requested"},
            }))
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "pipeline_managed": True,
                "agent": None, "state": "idle", "task_status": "ready",
            }))
            for height in (28, 40):
                with self.subTest(height=height), patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                     patch.object(STATUS.sys, "stdout", _TTY()), \
                     patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, height))), \
                     patch.object(STATUS, "agent_lines", return_value=[]):
                    rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
                self.assertLessEqual(len(rendered.splitlines()), height)
                if "task 未割当" in rendered:
                    self.assertLess(rendered.index("PLAN plan ID"), rendered.index("task 未割当"))

    @LEGACY_LAYOUT

    def test_workflow_table_headers_have_distinct_colors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "tasks").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "draft", "task_ids": ["task"]}))
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "pipeline_managed": True,
                "agent": None, "state": "idle", "task_status": "ready",
            }))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                 patch.object(STATUS, "agent_lines", return_value=[]), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 32))), \
                 patch.object(STATUS.sys, "stdout", _TTY()):
                rendered = STATUS.frame(_EmptyReviews())
        self.assertIn(f"{STATUS.BOLD}{STATUS.YELLOW}  PLAN ", rendered)
        self.assertNotIn(f"{STATUS.BOLD}{STATUS.CYAN}  TASK ", rendered)

    def test_major_board_sections_have_horizontal_rules(self):
        with patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_lines", return_value=[]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))), \
             patch.object(STATUS.sys, "stdout", _TTY()):
            rendered = STATUS.frame(_EmptyReviews())
        rule = f"{STATUS.DIM}{'─' * 120}{STATUS.RESET}"
        self.assertEqual(rendered.count(rule), 1)

    def test_short_panes_omit_section_rules_to_keep_plan_visible(self):
        with patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_lines", return_value=["agent-a", "agent-b"]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 16))), \
             patch.object(STATUS.sys, "stdout", _TTY()):
            rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
        self.assertNotIn("─" * 30, rendered)

    @LEGACY_LAYOUT

    def test_workflow_table_uses_compact_rows_below_size_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "tasks").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "status": "draft", "task_ids": ["task"],
                "ai_review": {"status": "changes_requested"},
            }))
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "pipeline_managed": True,
                "agent": None, "state": "idle", "task_status": "ready", "summary": "Readable summary",
            }))
            for size in ((119, 40), (120, 27)):
                with self.subTest(size=size), patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                     patch.object(STATUS.sys, "stdout", _TTY()), \
                     patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size(size)), \
                     patch.object(STATUS, "agent_lines", return_value=[]):
                    rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
                self.assertNotIn("PLAN plan ID", rendered)
                self.assertNotIn("TASK   task ID", rendered)
                self.assertIn("Readable summary", rendered)

    def test_frame_keeps_plan_omission_in_plan_section(self):
        reviews = _EmptyReviews()
        records = []
        with patch.object(STATUS, "task_records", return_value=records), \
             patch.object(STATUS, "agent_lines", return_value=[]), \
             patch.object(STATUS, "format_orchestrator_lines", return_value=[
                 "  要件 clarified=1 | 計画 draft=5",
                 "  task 未割当=0 割当済/実行中=0 完了=0",
                 "  計画 p-1 [draft] review=pending task=0",
                 "  … 他 4 計画",
             ]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))):
            rendered = STATUS.ANSI.sub("", STATUS.frame(reviews))
        self.assertLess(rendered.index("計画 p-1"), rendered.index("task 未割当"))
        self.assertLess(rendered.index("… 他 4 計画"), rendered.index("task 未割当"))

    def test_short_pane_keeps_plan_row_before_optional_guidance(self):
        plan = {"plan_id": "plan", "status": "draft", "task_ids": [],
                "ai_review": {"status": "changes_requested"}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "plans/plan.json").write_text(json.dumps(plan))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                 patch.object(STATUS, "task_records", return_value=[]), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS, "agent_lines", return_value=["agent-a", "agent-b"]), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 15))):
                rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
        self.assertIn("計画 plan", rendered)
        self.assertIn("次=agent:指摘修正→再レビュー", rendered)
        self.assertNotIn("案内:", rendered)

    @LEGACY_LAYOUT

    def test_normal_width_flow_keeps_and_colors_human_review_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan-merged", "status": "draft", "task_ids": [],
                "ai_review": {"status": "needs_human", "pr_state": "MERGED", "missing_reviewers": ["codex"]},
                "workflow_automation": {"blocked": {"source": "plan_review", "head_sha": "a" * 40,
                                                        "reason": "docs PR merged before review completion",
                                                        "retryable": False}},
            }))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                 patch.object(STATUS, "task_records", return_value=[]), \
                 patch.object(STATUS, "agent_lines", return_value=[]), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))):
                colored = STATUS.frame(_EmptyReviews())
            rendered = STATUS.ANSI.sub("", colored)
        line = next(line for line in rendered.splitlines() if "@orch summary --plan-id plan-merged" in line)
        self.assertIn("人の操作: 確認:", line)
        self.assertIn("次=不足review補完 / 保留", line)
        self.assertIn(STATUS.YELLOW + STATUS.BOLD, colored)

    def test_plan_work_notice_keeps_review_rows_visible(self):
        with patch.object(STATUS, "PLAN_WORK_NOTICE", "待機: plan (malformed_plan)"), \
             patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_lines", return_value=[]), \
             patch.object(STATUS.sys, "stdout", _TTY()), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 20))):
            lines = STATUS.ANSI.sub("", STATUS.frame(SimpleNamespace(render=lambda: ["Open", "PR #134", "review"]))).splitlines()
        self.assertIn("  計画task 待機: plan (malformed_plan)", lines)
        self.assertIn("PR #134", lines)
        self.assertLessEqual(len(lines), 20)

    def test_plan_work_notice_does_not_wrap_on_narrow_pane(self):
        with patch.object(STATUS, "PLAN_WORK_NOTICE", "待機: " + "長い状態" * 30), \
             patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_lines", return_value=[]), \
             patch.object(STATUS.sys, "stdout", _TTY()), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((80, 20))):
            lines = STATUS.ANSI.sub("", STATUS.frame(SimpleNamespace(render=lambda: ["Open", "PR #134", "review"]))).splitlines()
        notice = next(line for line in lines if line.startswith("  計画task"))
        self.assertLessEqual(STATUS.display_width(notice), 80)
        self.assertIn("PR #134", lines)

    def test_frame_keeps_compact_plan_and_command_rows_together(self):
        with patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_lines", return_value=[]), \
             patch.object(STATUS, "format_orchestrator_lines", return_value=[
                 "  要件 clarified=1 | 計画 draft=1",
                 "  task 未割当=0 割当済/実行中=0 完了=0",
                 "  計画 plan-1                       draft    review=not_started   task= 0 次=approve→内容確認",
                 "  コマンド: @orch plan approve plan-1",
             ]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))):
            rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
        self.assertLess(rendered.index("計画 plan-1"), rendered.index("task 未割当"))
        self.assertLess(rendered.index("コマンド: @orch plan approve plan-1"), rendered.index("task 未割当"))

    def test_task_status_fields_keep_text_and_add_color(self):
        line = STATUS.color_task_line(
            "  codex  coding  task-1  busy  内容=work  次=test PR=#1 test=passed review=approved",
            {"task_id": "task-1", "state": "busy", "test": {"status": "passed"},
             "review": {"status": "approved"}},
        )
        self.assertTrue(line.startswith(STATUS.CYAN))
        self.assertIn(f"test={STATUS.DIM}passed{STATUS.RESET}", line)
        self.assertIn(f"review={STATUS.DIM}approved{STATUS.RESET}", line)
        self.assertEqual(STATUS.ANSI.sub("", line),
                         "  codex  coding  task-1  busy  内容=work  次=test PR=#1 test=passed review=approved")

    def test_task_row_color_continues_after_test_and_review_outcomes(self):
        line = STATUS.color_task_line(
            "  codex  coding  task-1  blocked  内容=work  次=- test=failed review=pending ERROR",
            {"task_id": "task-1", "state": "blocked", "test": {"status": "failed"},
             "review": {"status": "pending"}},
        )
        self.assertIn(f"test={STATUS.RED}{STATUS.BOLD}failed{STATUS.RESET}{STATUS.RED}{STATUS.BOLD}", line)
        self.assertIn(f"review={STATUS.YELLOW}pending{STATUS.RESET}{STATUS.RED}{STATUS.BOLD} ERROR", line)
        self.assertTrue(line.endswith(STATUS.RESET))

    def test_task_colors_match_display_order_and_state_after_task_id(self):
        records = [
            {"task_id": "task-1", "agent": "codex", "state": "busy"},
            {"task_id": "task-10-busy", "agent": "claude", "state": "waiting_user"},
        ]
        lines = [
            "  codex  coding  task-1         busy          内容=one  次=-",
            "  claude coding  task-10-busy   waiting_…     内容=two  次=-",
        ]
        colored = STATUS.color_task_lines(lines, records, include_completed=True)
        self.assertTrue(colored[0].startswith(STATUS.CYAN))
        self.assertTrue(colored[1].startswith(STATUS.YELLOW + STATUS.BOLD))
        self.assertEqual(STATUS.ANSI.sub("", colored[1]), lines[1])

    def test_task_colors_handle_done_and_superseded_rows_in_display_order(self):
        records = [
            {"task_id": "task-1", "agent": "codex", "state": "done"},
            {"task_id": "task-1-r1", "agent": "codex", "state": "blocked"},
        ]
        lines = [
            "  codex  coding task-1-r1  blocked  内容=new  次=-",
            "  codex  done  task-1     done     内容=old  次=- superseded→task-1-r1",
        ]
        colored = STATUS.color_task_lines(lines, records, include_completed=True)
        self.assertTrue(colored[0].startswith(STATUS.RED + STATUS.BOLD))
        self.assertTrue(colored[1].startswith(STATUS.DIM))

    def test_bot_asks_the_run_agent_to_reconcile_an_unanswered_human_message_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp) / ".agent-workflow/state/orchestrator/runs"  # default state root: none given
            runs.mkdir(parents=True)
            run_path = runs / "r1.json"
            run_path.write_text(json.dumps({
                "run_id": "r1", "actor": "deepseek", "state": "awaiting_answer",
                "messages": [{"role": "agent", "created_at": "2026-12-24T15:01:15+00:00"},
                             {"role": "human", "created_at": "2026-12-25T05:46:55+00:00", "command_id": "c-1"}],
            }))
            sent = []
            with patch.object(STATUS, "orch_provider_pane", return_value="%9"), \
                    patch.object(STATUS, "send_prompt_to_pane",
                                 side_effect=lambda pane, prompt: (sent.append((pane, prompt)), (True, "sent"))[1]):
                self.assertEqual(STATUS.deliver_interview_reconciliation(tmp, None), ["r1"])
                self.assertEqual(STATUS.deliver_interview_reconciliation(tmp, None), [])  # once
            self.assertEqual(len(sent), 1)
            self.assertIn("r1", sent[0][1])
            self.assertEqual(json.loads(run_path.read_text())["reconcile_requested_for"], "c-1")
            # a second answer in the same second is a new message: it is sent again
            record = json.loads(run_path.read_text())
            record["messages"].append({"role": "human", "created_at": "2026-12-25T05:46:55+00:00", "command_id": "c-2"})
            run_path.write_text(json.dumps(record))
            with patch.object(STATUS, "orch_provider_pane", return_value="%9"), \
                    patch.object(STATUS, "send_prompt_to_pane", return_value=(True, "sent")):
                self.assertEqual(STATUS.deliver_interview_reconciliation(tmp, None), ["r1"])
            # a busy pane or an open dialog: nothing is sent and nothing is recorded
            run_path.write_text(json.dumps({**json.loads(run_path.read_text()), "reconcile_requested_for": None}))
            with patch.object(STATUS, "orch_provider_pane", return_value=None), \
                    patch.object(STATUS, "send_prompt_to_pane") as send:
                self.assertEqual(STATUS.deliver_interview_reconciliation(tmp, None), [])
                send.assert_not_called()
            (Path(tmp) / ".agent-workflow/state/automation.disabled").write_text("")
            with patch.object(STATUS, "orch_provider_pane", return_value="%9"), \
                    patch.object(STATUS, "send_prompt_to_pane") as send:
                self.assertEqual(STATUS.deliver_interview_reconciliation(tmp, None), [])
                send.assert_not_called()

    def test_o_key_lists_tasks_waiting_for_a_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tasks").mkdir()
            base = {"agent": None, "phase": "docs", "state": "idle", "task_status": "ready", "pipeline_managed": True}
            (root / "tasks/wait.json").write_text(json.dumps({**base, "task_id": "wait", "summary": "ボタンの扱い",
                                                              "lifecycle_status": "paused", "next_action": "A か B を選ぶ",
                                                              "depends_on": ["audit"]}))
            (root / "tasks/audit.json").write_text(json.dumps({"task_id": "audit", "state": "done", "task_status": "done",
                                                               "agent": "codex", "next_action": "隠すか説明付きで無効か"}))
            (root / "tasks/held.json").write_text(json.dumps({**base, "task_id": "held", "lifecycle_status": "paused",
                                                              "next_action": "x", "held_from": {}}))
            (root / "tasks/go.json").write_text(json.dumps({**base, "task_id": "go", "lifecycle_status": "continue",
                                                            "next_action": "x"}))
            (root / "tasks/adopted.json").write_text(json.dumps({**base, "task_id": "adopted", "lifecycle_status": "paused",
                                                                 "next_action": "x", "pipeline_managed": False}))
            (root / "tasks/old.json").write_text(json.dumps({**base, "task_id": "old", "lifecycle_status": "paused",
                                                             "next_action": "x", "superseded_by": "new"}))
            targets = STATUS.decision_task_targets(root)
            self.assertEqual([item["task_id"] for item in targets], ["wait"])   # held by plan-hold / running: not here
            self.assertIn("A か B を選ぶ", targets[0]["question"])
            self.assertIn("隠すか説明付きで無効か", targets[0]["question"])   # what the audit left for the person

    def test_restarted_cli_in_a_tagged_pane_gets_its_jobs_resume_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = str(Path(tmp).resolve())
            opts = {"%5": {"@aw_cli_pid": "", "@aw_resumed": ""}, "%6": {"@aw_cli_pid": "", "@aw_resumed": ""},
                    "%9": {"@aw_cli_pid": "", "@aw_resumed": ""}}
            paths = {"%5": ws, "%6": ws, "%9": "/elsewhere"}
            cli = {"50": "100", "60": "300", "90": "900"}

            def fake_run(*cmd):
                if cmd[:2] == ("tmux", "list-panes"):
                    # pane1 runs the claude CLI with DeepSeek's model: known by its tag. %9 is another project.
                    return "".join(f"{p}\t{sh}\t{paths[p]}\tworker\tdeepseek\t{opts[p]['@aw_cli_pid']}\t{opts[p]['@aw_resumed']}\n"
                                   for p, sh in (("%5", "50"), ("%6", "60"), ("%9", "90")))
                if cmd[:2] == ("tmux", "set-option"):
                    opts[cmd[4]][cmd[5]] = cmd[6]
                    return ""
                return "pane"
            resume = {"resume_candidates": [
                {"task_id": "t1", "agent": "deepseek", "auto_resume": False,
                 "warning": ["task state is stale; human confirmation required"], "prompt": "t1 の続き"},
                {"task_id": "t2", "agent": "claude", "auto_resume": True, "warning": [], "prompt": "t2"}]}
            sent = []
            runner = lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(resume), "")
            with patch.object(STATUS, "run", side_effect=fake_run), \
                    patch.object(STATUS, "_process_children_with_pids", side_effect=lambda pid: [(int(cli[str(pid)]), "claude")]), \
                    patch.object(STATUS, "classify", return_value="idle"), \
                    patch.object(STATUS, "send_prompt_to_pane", side_effect=lambda pane, text: sent.append((pane, text)) or (True, "")):
                STATUS.resume_restarted_panes(ws, None, runner=runner)
                self.assertEqual(sent, [])                         # first sight: `start` sends its own prompt
                cli["50"], cli["60"], cli["90"] = "200", "400", "901"   # every CLI restarts
                STATUS.resume_restarted_panes(ws, None, runner=runner)
                self.assertEqual(sent, [("%5", "t1 の続き")])       # once, to one pane of the job, not the other project
                self.assertEqual(opts["%9"], {"@aw_cli_pid": "", "@aw_resumed": ""})  # other project's pane untouched
                STATUS.resume_restarted_panes(ws, None, runner=runner)
                self.assertEqual(len(sent), 1)                     # same CLIs: nothing more

    def test_o_key_shows_the_whole_requirement_summary_for_confirmation(self):
        text = STATUS.requirement_summary_text({"desired_outcome": "v2 で確定", "scope": ["左パネル", "右パネル"],
                                                "acceptance_criteria": ["表示できる"], "risk_level": "low"})
        for part in ("■ ねらい: v2 で確定", "■ 範囲", "  - 左パネル", "■ 完了条件", "  - 表示できる", "■ risk: low"):
            self.assertIn(part, text)

    def test_o_key_answers_the_waiting_question_inside_the_monitor(self):
        self.assertEqual(STATUS.decode_monitor_key("o"), "open_answer_pane")
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp) / "orchestrator/runs"
            runs.mkdir(parents=True)
            (runs / "r1.json").write_text(json.dumps({"run_id": "r1", "actor": "deepseek", "state": "awaiting_answer",
                                                      "questions": [{"question_id": "q-1", "text": "最初の質問"},
                                                                    {"question_id": "q-2", "text": "後の質問"}],
                                                      "answers": [{"question_id": "q-2", "value": "x"}]}))
            (runs / "r2.json").write_text(json.dumps({"run_id": "r2", "actor": "codex", "state": "completed"}))
            with patch.object(STATUS, "orch_provider_panes", return_value=[("%1", "t")]):
                targets = STATUS.answer_pane_targets(Path(tmp), tmp)
            self.assertEqual([(t["run_id"], t["question"]) for t in targets], [("r1", "最初の質問")])
            read_fd, write_fd = os.pipe()
            try:
                def typed(data):
                    os.write(write_fd, data.encode())
                    return STATUS.read_answer_line(read_fd, ["q"], timeout=1)
                with patch.object(STATUS.sys, "stdout"):
                    self.assertEqual(typed("はいX\x7f\r"), "はい")      # Backspace edits, Enter sends
                    self.assertIsNone(typed("\x1b"))                   # Esc: back to the monitor
            finally:
                os.close(read_fd)
                os.close(write_fd)
            parse = STATUS.parse_answer_keys
            self.assertEqual(parse("\x1b[200~一行目\n二行目\x1b[201~\r", ""), ("一行目\n二行目", "send", ""))  # paste keeps lines
            self.assertEqual(parse("\x1b[200~一行目\r二行目\r\n三行目\x1b[201~\r", ""),
                             ("一行目\n二行目\n三行目", "send", ""))                     # \r and \r\n pastes
            self.assertEqual(parse("\x1b[Aはい", ""), ("はい", None, ""))     # arrow key skipped, text kept
            self.assertEqual(parse("\x1b[", "あ"), ("あ", None, "\x1b["))     # split sequence carried over
            self.assertEqual(parse("\x1b[200~途中", ""), ("", None, "\x1b[200~途中"))
            read_fd, write_fd = os.pipe()
            try:
                os.write(write_fd, "答え\rq".encode())              # keys after Enter must not reach the monitor
                with patch.object(STATUS.sys, "stdout"):
                    self.assertEqual(STATUS.read_answer_line(read_fd, ["q"], timeout=1), "答え")
                self.assertFalse(select.select([read_fd], [], [], 0)[0])
            finally:
                os.close(read_fd)
                os.close(write_fd)
            with patch.object(STATUS, "state_root", return_value=Path(tmp)), \
                    patch.object(STATUS, "orch_provider_panes", return_value=[]), \
                    patch.object(STATUS, "read_answer_line") as typed_answer:
                self.assertIn("決まらない", STATUS.answer_question_in_monitor(0, tmp))  # no pane: no typing first
                typed_answer.assert_not_called()
            sent = []
            with patch.object(STATUS, "state_root", return_value=Path(tmp)), \
                    patch.object(STATUS, "orch_provider_panes", return_value=[("%1", "t")]), \
                    patch.object(STATUS, "read_answer_line", return_value="この構成で確定"), \
                    patch.object(STATUS, "orch_provider_pane", return_value="%1"), \
                    patch.object(STATUS, "send_prompt_to_pane", side_effect=lambda p, t: (sent.append((p, t)), (True, ""))[1]):
                self.assertIn("送りました", STATUS.answer_question_in_monitor(0, tmp))
            self.assertEqual(sent[0][0], "%1")
            self.assertIn("この構成で確定", sent[0][1])
            with patch.object(STATUS, "state_root", return_value=Path(tmp)), \
                    patch.object(STATUS, "orch_provider_panes", return_value=[("%1", "t")]), \
                    patch.object(STATUS, "read_answer_line", return_value=None), \
                    patch.object(STATUS, "send_prompt_to_pane") as send:
                self.assertIn("取消", STATUS.answer_question_in_monitor(0, tmp))   # Esc sends nothing
                send.assert_not_called()
            with patch.object(STATUS, "state_root", return_value=Path(tmp)), \
                    patch.object(STATUS, "orch_provider_panes", return_value=[("%1", "t")]), \
                    patch.object(STATUS, "read_answer_line", return_value="x"), \
                    patch.object(STATUS, "orch_provider_pane", return_value=None), \
                    patch.object(STATUS, "send_prompt_to_pane") as send:
                self.assertIn("未送信", STATUS.answer_question_in_monitor(0, tmp))  # bot busy: not sent
                send.assert_not_called()

    def test_idle_delivery_target_requires_one_matching_idle_pane(self):
        self.assertEqual(
            STATUS.idle_delivery_target([("%1", "idle", "/workspace")], "/workspace", "/workspace/repo"),
            "%1",
        )
        self.assertIsNone(STATUS.idle_delivery_target(
            [("%2", "idle", "/other"), ("%3", "busy", "/workspace")], "/workspace", "/workspace/repo",
        ))
        self.assertEqual(
            STATUS.idle_delivery_target([("%7", "idle", "/workspace/repo")], "/workspace", "repo"),
            "%7",
        )

    def test_review_prompt_options_include_only_one_known_missing_reviewer(self):
        base = {"status": "draft", "repo_dir": "/workspace/repo",
                "ai_review": {"status": "needs_human", "pr_state": "MERGED", "head_sha": "a" * 40},
                "workflow_automation": {"blocked": {"source": "plan_review"}}}
        plans = [
            {**base, "plan_id": "plan-one", "ai_review": {**base["ai_review"], "missing_reviewers": ["codex"]}},
            {**base, "plan_id": "plan-two", "ai_review": {**base["ai_review"], "missing_reviewers": ["codex", "claude"]}},
            {**base, "plan_id": "plan-three", "ai_review": {**base["ai_review"], "missing_reviewers": ["unknown"]}},
        ]
        options = STATUS.workflow_review_prompt_options([], plans, [])
        self.assertEqual([(item["plan_id"], item["agent"]) for item in options], [("plan-one", "codex")])
        self.assertIn("HEAD " + "a" * 40, options[0]["prompt"])
        self.assertIn("plan plan-one", options[0]["prompt"])
        self.assertIn("あなたは不足reviewer（codex）です", options[0]["prompt"])

    def test_review_prompt_options_ignore_malformed_missing_reviewer_values(self):
        base = {"status": "draft", "repo_dir": "/workspace/repo",
                "ai_review": {"status": "needs_human", "pr_state": "MERGED"},
                "workflow_automation": {"blocked": {"source": "plan_review"}}}
        plans = [{**base, "plan_id": f"plan-{index}", "ai_review": {
            **base["ai_review"], "missing_reviewers": [value],
        }} for index, value in enumerate(({}, [], None))]
        self.assertEqual(STATUS.workflow_review_prompt_options([], plans, []), [])

    def test_review_prompt_candidates_require_unique_idle_pane_in_target_repo(self):
        option = {"plan_id": "plan-one", "agent": "codex", "repo_dir": "/workspace/repo", "prompt": "review"}
        with patch.object(STATUS, "git_common_dir", return_value=Path("/workspace/repo/.git")):
            self.assertEqual(STATUS.review_prompt_delivery_candidates(
                [option], {"codex": [("%1", "idle", "/workspace/repo")]}, "/workspace"
            )[0]["pane_id"], "%1")
            self.assertEqual(STATUS.review_prompt_delivery_candidates(
                [option], {"codex": [("%1", "busy", "/workspace/repo")]}, "/workspace"
            ), [])
            self.assertEqual(STATUS.review_prompt_delivery_candidates(
                [option], {"codex": [("%1", "idle", "/workspace/repo"),
                                     ("%2", "idle", "/workspace/repo/subrepo")]}, "/workspace"
            ), [])
        with patch.object(STATUS, "git_common_dir", side_effect=lambda path: Path("/workspace/.git")
                          if str(path) == "/workspace" else Path("/workspace/repo/.git")):
            self.assertIsNone(STATUS.review_prompt_pane_target(
                [("%3", "idle", "/workspace")], "/workspace", "/workspace/repo",
            ))
        self.assertIsNone(STATUS.review_prompt_pane_target(
            [("%3", "idle", "/workspace/repo")], "/workspace", None,
        ))
        self.assertEqual(STATUS.review_prompt_delivery_candidates(
            [option], {"codex": [("%1", "idle", "/workspace/repo")]}, "/workspace", {"codex"},
        ), [])

    def test_review_prompt_menu_sends_selected_text_to_rechecked_target(self):
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"1")
        os.close(write_fd)
        option = {"label": "I02-P01", "plan_id": "plan-one", "agent": "codex",
                  "repo_dir": "/workspace/repo", "prompt": "exact review request"}
        with patch.object(STATUS, "workflow_review_prompt_options", return_value=[option]), \
             patch.object(STATUS, "git_common_dir", return_value=Path("/workspace/repo/.git")), \
             patch.object(STATUS, "agent_current_tasks", return_value={}), \
             patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%7", "idle", "/workspace/repo")]}), \
             patch.object(STATUS, "send_prompt_to_pane", return_value=(True, "sent")) as send, \
             patch.object(STATUS.sys, "stdout", SimpleNamespace(write=lambda _value: None, flush=lambda: None)):
            result = STATUS.choose_and_send_review_prompt(
                read_fd, [], [], [], "/workspace", {"codex": [("%7", "idle", "/workspace/repo")]},
            )
        os.close(read_fd)
        self.assertEqual(result, "I02-P01 → codex pane %7 に送信")
        send.assert_called_once_with("%7", "exact review request")

    def test_review_prompt_menu_rechecks_pane_before_send(self):
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"1")
        os.close(write_fd)
        option = {"label": "I02-P01", "plan_id": "plan-one", "agent": "codex",
                  "repo_dir": "/workspace/repo", "prompt": "exact review request"}
        with patch.object(STATUS, "workflow_review_prompt_options", return_value=[option]), \
             patch.object(STATUS, "git_common_dir", return_value=Path("/workspace/repo/.git")), \
             patch.object(STATUS, "agent_current_tasks", return_value={}), \
             patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%7", "busy", "/workspace/repo")]}), \
             patch.object(STATUS, "send_prompt_to_pane") as send, \
             patch.object(STATUS.sys, "stdout", SimpleNamespace(write=lambda _value: None, flush=lambda: None)):
            result = STATUS.choose_and_send_review_prompt(
                read_fd, [], [], [], "/workspace", {"codex": [("%7", "idle", "/workspace/repo")]},
            )
        os.close(read_fd)
        self.assertIn("未送信", result)
        send.assert_not_called()

    def test_review_prompt_menu_rechecks_task_ownership_before_send(self):
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"1")
        os.close(write_fd)
        option = {"label": "I02-P01", "plan_id": "plan-one", "agent": "codex",
                  "repo_dir": "/workspace/repo", "prompt": "exact review request"}
        with patch.object(STATUS, "workflow_review_prompt_options", return_value=[option]), \
             patch.object(STATUS, "git_common_dir", return_value=Path("/workspace/repo/.git")), \
             patch.object(STATUS, "agent_current_tasks", side_effect=[{}, {"codex": {"task_id": "active"}}]), \
             patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "send_prompt_to_pane") as send, \
             patch.object(STATUS.sys, "stdout", SimpleNamespace(write=lambda _value: None, flush=lambda: None)):
            result = STATUS.choose_and_send_review_prompt(
                read_fd, [], [], [], "/workspace", {"codex": [("%7", "idle", "/workspace/repo")]},
            )
        os.close(read_fd)
        self.assertIn("task進行中", result)
        send.assert_not_called()

    def test_review_prompt_menu_rejects_unicode_digit_selection(self):
        read_fd, write_fd = os.pipe()
        os.write(write_fd, "²".encode())
        os.close(write_fd)
        option = {"label": "I02-P01", "plan_id": "plan-one", "agent": "codex",
                  "repo_dir": "/workspace/repo", "prompt": "exact review request"}
        with patch.object(STATUS, "workflow_review_prompt_options", return_value=[option]), \
             patch.object(STATUS, "git_common_dir", return_value=Path("/workspace/repo/.git")), \
             patch.object(STATUS, "send_prompt_to_pane") as send, \
             patch.object(STATUS.sys, "stdout", SimpleNamespace(write=lambda _value: None, flush=lambda: None)):
            result = STATUS.choose_and_send_review_prompt(
                read_fd, [], [], [], "/workspace", {"codex": [("%7", "idle", "/workspace/repo")]},
            )
        os.close(read_fd)
        self.assertIn("取消", result)
        send.assert_not_called()

    def test_review_prompt_menu_cancels_empty_and_invalid_keys(self):
        option = {"label": "I02-P01", "plan_id": "plan-one", "agent": "codex",
                  "repo_dir": "/workspace/repo", "prompt": "exact review request"}
        for keys in (b"\r", b"\n", b" ", b"", b"0", b"12", b"9", b"\x1b", b"q"):
            with self.subTest(keys=keys):
                read_fd, write_fd = os.pipe()
                if keys:
                    os.write(write_fd, keys)
                os.close(write_fd)
                with patch.object(STATUS, "workflow_review_prompt_options", return_value=[option]), \
                     patch.object(STATUS, "git_common_dir", return_value=Path("/workspace/repo/.git")), \
                     patch.object(STATUS, "send_prompt_to_pane") as send, \
                     patch.object(STATUS.sys, "stdout", SimpleNamespace(write=lambda _value: None, flush=lambda: None)):
                    result = STATUS.choose_and_send_review_prompt(
                        read_fd, [], [], [], "/workspace", {"codex": [("%7", "idle", "/workspace/repo")]},
                    )
                os.close(read_fd)
                self.assertIn("取消", result)
                send.assert_not_called()

    def test_review_prompt_menu_rejects_repo_that_changed_while_open(self):
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"1")
        os.close(write_fd)
        option = {"label": "I02-P01", "plan_id": "plan-one", "agent": "codex",
                  "repo_dir": "/workspace/repo", "prompt": "old review request"}
        changed_option = {**option, "repo_dir": "/workspace/other"}
        with patch.object(STATUS, "workflow_review_prompt_options", side_effect=[[option], [changed_option]]), \
             patch.object(STATUS, "git_common_dir", return_value=Path("/workspace/repo/.git")), \
             patch.object(STATUS, "agent_current_tasks", return_value={}), \
             patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "send_prompt_to_pane") as send, \
             patch.object(STATUS.sys, "stdout", SimpleNamespace(write=lambda _value: None, flush=lambda: None)):
            result = STATUS.choose_and_send_review_prompt(
                read_fd, [], [], [], "/workspace", {"codex": [("%7", "idle", "/workspace/repo")]},
            )
        os.close(read_fd)
        self.assertIn("変わった", result)
        send.assert_not_called()

    def test_review_prompt_menu_rejects_changed_prompt_text(self):
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"1")
        os.close(write_fd)
        option = {"label": "I02-P01", "plan_id": "plan-one", "agent": "codex",
                  "repo_dir": "/workspace/repo", "prompt": "old review request"}
        changed_option = {**option, "prompt": "new review request"}
        with patch.object(STATUS, "workflow_review_prompt_options", side_effect=[[option], [changed_option]]), \
             patch.object(STATUS, "git_common_dir", return_value=Path("/workspace/repo/.git")), \
             patch.object(STATUS, "agent_current_tasks", return_value={}), \
             patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "send_prompt_to_pane") as send, \
             patch.object(STATUS.sys, "stdout", SimpleNamespace(write=lambda _value: None, flush=lambda: None)):
            result = STATUS.choose_and_send_review_prompt(
                read_fd, [], [], [], "/workspace", {"codex": [("%7", "idle", "/workspace/repo")]},
            )
        os.close(read_fd)
        self.assertIn("変わった", result)
        send.assert_not_called()

    def test_send_prompt_to_pane_pastes_exact_text_before_submit(self):
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(STATUS.time, "sleep"):
            ok, message = STATUS.send_prompt_to_pane("%8", "exact prompt", runner=runner)
        self.assertTrue(ok)
        self.assertEqual(message, "sent")
        self.assertEqual(calls[0][0][:3], ["tmux", "load-buffer", "-b"])
        self.assertEqual(calls[0][1]["input"], "exact prompt")
        self.assertEqual(calls[1][0][0:3], ["tmux", "paste-buffer", "-p"])
        self.assertIn("%8", calls[1][0])
        self.assertEqual(calls[2][0], ["tmux", "send-keys", "-t", "%8", "C-m"])

    def test_send_prompt_to_pane_does_not_submit_after_load_or_paste_failure(self):
        for failed_index in (0, 1):
            calls = []

            def runner(command, **kwargs):
                calls.append(command)
                return SimpleNamespace(returncode=int(len(calls) - 1 == failed_index), stdout="",
                                       stderr="failed" if len(calls) - 1 == failed_index else "")

            ok, _message = STATUS.send_prompt_to_pane("%8", "exact prompt", runner=runner)
            self.assertFalse(ok)
            self.assertNotIn(["tmux", "send-keys", "-t", "%8", "C-m"], calls)

    def test_send_prompt_to_pane_clears_paste_when_submit_fails(self):
        calls = []

        def runner(command, **kwargs):
            calls.append(command)
            return SimpleNamespace(returncode=int(command[-1] == "C-m"), stdout="", stderr="failed")

        with patch.object(STATUS.time, "sleep"):
            ok, _message = STATUS.send_prompt_to_pane("%8", "exact prompt", runner=runner)
        self.assertFalse(ok)
        self.assertEqual(calls[-1], ["tmux", "send-keys", "-t", "%8", "C-c"])

    def test_auto_assignment_uses_only_unique_idle_worker_panes(self):
        panes = {
            "codex": [("%1", "busy", "/workspace")],
            "claude": [("%2", "idle", "/workspace/repo")],
            "deepseek": [("%3", "idle", "/workspace"), ("%4", "idle", "/workspace/repo")],
        }
        self.assertEqual(STATUS.idle_auto_assign_agents(["codex", "claude", "deepseek"], panes, "/workspace"),
                         ["claude"])
        self.assertEqual(STATUS.idle_auto_assign_agents(["codex"], {"codex": [("%1", "typing", "/workspace")]}, "/workspace"), [])
        self.assertEqual(STATUS.idle_auto_assign_agents(["codex"], {"codex": [("%1", "attention", "/workspace")]}, "/workspace"), [])

    def test_advance_command_has_no_assignment_agents_when_not_configured(self):
        command = STATUS.advance_status_command("/workspace", "/state", [])
        self.assertNotIn("--assign-agent", command)
        self.assertEqual(
            STATUS.idle_delivery_target([("%4", "idle", "/workspace/tools")], "/workspace", None),
            "%4",
        )
        self.assertIsNone(STATUS.idle_delivery_target(
            [("%5", "idle", "/workspace"), ("%6", "idle", "/workspace/repo")],
            "/workspace", "/workspace/repo",
        ))

    def test_monitor_resolves_assign_agents_from_agents_yaml_when_env_is_unset(self):
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, True)
        Path(state, "orch-tick.json").write_text(json.dumps({"at": time.time(), "driver": "controller", "interval": 60}))
        calls = []
        env = {k: v for k, v in os.environ.items() if k not in {"AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS", "AGENTS_YAML"}}
        env.update({"AGENT_WORKFLOW_WORKSPACE": "/workspace", "AGENT_WORKFLOW_STATE_ROOT": state,
                    "AGENT_WORKFLOW_AUTO_ADVANCE": "1", "AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS": "0"})

        def run(command, **_kwargs):
            calls.append(command)
            return SimpleNamespace(returncode=0, stdout='{"assigned":[],"waiting":[]}', stderr="")

        # the bundled agent-notify/agents.yaml lists codex among its CLIs
        with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", ["status.py", "--once"]), \
             patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%1", "idle", "/workspace")]}), \
             patch.object(STATUS, "ReviewStatus", return_value=SimpleNamespace(updated=True, lines=[])), \
             patch.object(STATUS, "frame", return_value="ok"), \
             patch.object(STATUS.subprocess, "run", side_effect=run):
            self.assertEqual(STATUS.main(), 0)
        assign = next(call for call in calls if call[1] == "assign-ready")
        self.assertIn("codex", assign)

    def test_unreadable_kill_switch_fails_closed(self):
        calls = []

        def run(command, **_kwargs):
            calls.append(command)
            return SimpleNamespace(returncode=0, stdout='{"assigned":[],"waiting":[]}', stderr="")

        with patch.dict(os.environ, {
            "AGENT_WORKFLOW_WORKSPACE": "/workspace", "AGENT_WORKFLOW_STATE_ROOT": "/state",
            "AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS": "codex", "AGENT_WORKFLOW_AUTO_ADVANCE": "1",
            "AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS": "1",
        }), patch.object(sys, "argv", ["status.py", "--once"]), \
             patch("agent_workflow.orch_tick.automation_disabled", side_effect=PermissionError("denied")), \
             patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%1", "idle", "/workspace")]}), \
             patch.object(STATUS, "ReviewStatus", return_value=SimpleNamespace(updated=True, lines=[])), \
             patch.object(STATUS, "frame", return_value="ok"), \
             patch.object(STATUS, "deliver_assignment_events") as deliver, \
             patch.object(STATUS.subprocess, "run", side_effect=run):
            self.assertEqual(STATUS.main(), 0)
        self.assertEqual(calls, [])
        deliver.assert_not_called()
        self.assertIn("確かめられない", STATUS.WORKFLOW_PIPELINE_NOTICE)

    def test_agent_panes_are_only_those_inside_this_workspace(self):
        rows = "\n".join([
            "s1\t%1\t101\tclaude\t/work/project1\t",
            "s1\t%2\t102\tcodex\t/work/project1/repo-wt\t",
            "s2\t%3\t103\tclaude\t/work/project2\t",
        ])
        with patch.dict(os.environ, {"AGENT_WORKFLOW_WORKSPACE": "/work/project1", "AGENT_WORKFLOW_MONITOR_PANE_ID": "%9"}), \
             patch.object(STATUS, "run", return_value=rows), \
             patch.object(STATUS, "process_children", return_value={}), \
             patch.object(STATUS, "agent_of", side_effect=lambda pid, _c, title: title), \
             patch.object(STATUS, "classify", return_value="idle"):
            panes = STATUS.agent_pane_states()
        self.assertEqual(panes, {"claude": [("%1", "idle", "/work/project1")],
                                 "codex": [("%2", "idle", "/work/project1/repo-wt")]})

    def test_kill_switch_stops_every_monitor_change(self):
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, True)
        Path(state, "automation.disabled").touch()
        calls = []

        def run(command, **_kwargs):
            calls.append(command)
            return SimpleNamespace(returncode=0, stdout='{"assigned":[],"waiting":[]}', stderr="")

        with patch.dict(os.environ, {
            "AGENT_WORKFLOW_WORKSPACE": "/workspace", "AGENT_WORKFLOW_STATE_ROOT": state,
            "AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS": "codex", "AGENT_WORKFLOW_AUTO_ADVANCE": "1",
            "AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS": "1",
        }), patch.object(sys, "argv", ["status.py", "--once"]), \
             patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%1", "idle", "/workspace")]}), \
             patch.object(STATUS, "ReviewStatus", return_value=SimpleNamespace(updated=True, lines=[])), \
             patch.object(STATUS, "frame", return_value="ok"), \
             patch.object(STATUS, "deliver_assignment_events") as deliver, \
             patch.object(STATUS.subprocess, "run", side_effect=run):
            self.assertEqual(STATUS.main(), 0)
        self.assertEqual(calls, [])
        deliver.assert_not_called()

    def test_monitor_only_assigns_idle_panes_while_controller_drives(self):
        panes = {"codex": [("%1", "idle", "/workspace")]}
        calls = []
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, True)
        Path(state, "orch-tick.json").write_text(json.dumps({"at": time.time(), "driver": "controller", "interval": 60}))

        def run(command, **_kwargs):
            calls.append(command)
            return SimpleNamespace(returncode=0, stdout='{"assigned":[],"waiting":[]}', stderr="")

        with patch.dict(os.environ, {
            "AGENT_WORKFLOW_WORKSPACE": "/workspace", "AGENT_WORKFLOW_STATE_ROOT": state,
            "AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS": "codex", "AGENT_WORKFLOW_AUTO_ADVANCE": "1",
            "AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS": "0",
        }), patch.object(sys, "argv", ["status.py", "--once"]), \
             patch.object(STATUS, "agent_pane_states", return_value=panes), \
             patch.object(STATUS, "ReviewStatus", return_value=SimpleNamespace(updated=True, lines=[])), \
             patch.object(STATUS, "frame", return_value="ok"), \
             patch.object(STATUS.subprocess, "run", side_effect=run):
            self.assertEqual(STATUS.main(), 0)
        names = [call[1] for call in calls]
        self.assertNotIn("sweep", names)
        self.assertNotIn("workflow-pipeline-advance", names)
        assign = next(call for call in calls if call[1] == "assign-ready")
        self.assertEqual(assign[assign.index("--agent") + 1], "codex")

    def test_monitor_assigns_with_idle_pane_even_when_auto_delivery_is_disabled(self):
        panes = {"codex": [("%1", "idle", "/workspace")]}
        calls = []

        def run(command, **_kwargs):
            calls.append(command)
            return SimpleNamespace(returncode=0, stdout='{"assigned":[],"waiting":[]}', stderr="")

        # S2: the monitor's tick takes orch-tick.lock in the state root, so it must be writable
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, True)
        with patch.dict(os.environ, {
            "AGENT_WORKFLOW_WORKSPACE": "/workspace", "AGENT_WORKFLOW_STATE_ROOT": state,
            "AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS": "codex", "AGENT_WORKFLOW_AUTO_ADVANCE": "1",
            "AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS": "0",
        }), patch.object(sys, "argv", ["status.py", "--once"]), \
             patch.object(STATUS, "agent_pane_states", return_value=panes), \
             patch.object(STATUS, "ReviewStatus", return_value=SimpleNamespace(updated=True, lines=[])), \
             patch.object(STATUS, "frame", return_value="ok"), \
             patch.object(STATUS, "deliver_assignment_events") as deliver, \
             patch.object(STATUS.subprocess, "run", side_effect=run):
            self.assertEqual(STATUS.main(), 0)
        self.assertTrue(any("advance" in call and "--assign-agent" in call for call in calls))
        self.assertTrue(any("assign-plan-work" in call for call in calls))
        deliver.assert_not_called()

    def test_video_task_prompt_says_no_branch(self):
        prompt = STATUS.assignment_prompt({"task_id": "video-plan-1-abc", "summary": "計画の説明動画", "goal": "Make it",
                                           "task_kind": "video"})
        self.assertIn("branch・commit・PRは作らず", prompt)
        self.assertNotIn("専用branchを作成", prompt)

    def test_assignment_prompt_contains_work_context(self):
        prompt = STATUS.assignment_prompt({
            "task_id": "task-1", "assignment_id": "current-assignment", "plan_id": "plan-1", "summary": "Implement", "goal": "Done",
            "next_action": "Run tests", "repo": "owner/repo", "repo_dir": "/work/repo",
            "branch": "feat/task", "acceptance_criteria": ["tests pass"],
        })
        self.assertIn("task_id: task-1", prompt)
        self.assertIn("assignment_id: current-assignment", prompt)
        self.assertIn("--assignment-id", prompt)
        self.assertIn("branch: feat/task", prompt)
        self.assertIn("- tests pass", prompt)
        self.assertIn("agent-context.json", prompt)
        self.assertIn("編集しない", prompt)
        self.assertIn("既存checkpointやtask履歴があれば前セッションの内容", prompt)
        self.assertIn("既存PR・review結果", prompt)
        self.assertIn("plan approve、task assign、merge", prompt)
        self.assertIn("needs_humanとして報告", prompt)

    def test_assignment_prompt_includes_resolved_context_images_and_cross_review_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = workspace / "repo"
            worktree = workspace / "task-worktree"
            images = workspace / "images"
            refs = workspace / "references"
            state = workspace / ".agent-workflow" / "state"
            for path in (repo, worktree, images, refs, state / "tasks"):
                path.mkdir(parents=True, exist_ok=True)
            screenshot = images / "Screenshot_5.png"
            screenshot.write_bytes(b"image placeholder")
            (workspace / "agent-context.json").write_text(json.dumps({
                "workspace_root": str(workspace),
                "default_screenshot_dirs": [str(images)],
                "default_reference_dirs": [str(refs)],
                "projects": {"sample-project": {
                    "repo": "owner/repo", "repo_dir": str(repo),
                }},
            }))
            (state / "tasks" / "task-1.json").write_text(json.dumps({
                "repo_dir": str(worktree), "screenshots": [str(screenshot)],
            }))

            prompt = STATUS.assignment_prompt({
                "task_id": "task-1", "repo": "owner/repo", "repo_dir": str(worktree),
            }, str(workspace), str(state))

        self.assertIn(str(screenshot), prompt)
        self.assertIn(str(images), prompt)
        self.assertIn("Screenshot_5.png", prompt)
        self.assertIn(str(ROOT / "cross-review/PROTOCOL.md"), prompt)
        self.assertIn('ls "$CROSS_REVIEW_HOME/inbox/$CROSS_REVIEW_AGENT"', prompt)
        self.assertIn("cross-review通知は副作業です", prompt)
        self.assertIn("専用backend subprocess/subagent", prompt)
        self.assertIn("担当paneを維持", prompt)
        self.assertIn("絶対パス", prompt)

    def test_assignment_prompt_treats_missing_context_as_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt = STATUS.assignment_prompt({"task_id": "task-1"}, tmp)
        self.assertIn("agent-context.json は未設定です", prompt)
        self.assertNotIn("context 解決に失敗しました", prompt)
        self.assertNotIn("agent-context.json not found", prompt)

    def test_assignment_prompt_reports_invalid_context_without_stopping_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            for contents in ("[]", json.dumps({"workspace_root": tmp, "projects": []})):
                (workspace / "agent-context.json").write_text(contents)
                prompt = STATUS.assignment_prompt({"task_id": "task-1"}, tmp)
                self.assertIn("could not resolve agent context", prompt)
                self.assertIn("context 解決に失敗しました", prompt)

    def test_assignment_context_does_not_read_invalid_task_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            images = workspace / "images"
            images.mkdir()
            state = workspace / ".agent-workflow" / "state"
            (state / "tasks").mkdir(parents=True)
            invalid_task = state / "escape.json"
            invalid_task.write_text(json.dumps({"screenshots": [str(images / "must-not-appear.png")]}))
            (workspace / "agent-context.json").write_text(json.dumps({
                "workspace_root": str(workspace), "default_screenshot_dirs": [str(images)],
            }))
            prompt = STATUS.assignment_prompt({"task_id": "../escape"}, tmp, str(state))
        self.assertNotIn("must-not-appear.png", prompt)

    def test_assignment_context_resolves_project_from_task_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = workspace / "repo"
            worktree = workspace / "repo-task"
            repo.mkdir()
            subprocess.run(["git", "init", str(repo)], capture_output=True, check=True)
            (repo / "README.md").write_text("project")
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], capture_output=True, check=True)
            subprocess.run([
                "git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.com",
                "commit", "-m", "initial",
            ], capture_output=True, check=True)
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(worktree), "HEAD"],
                           capture_output=True, check=True)
            (workspace / "agent-context.json").write_text(json.dumps({
                "workspace_root": str(workspace),
                "projects": {"sample-project": {"repo_dir": str(repo)}},
            }))

            prompt = STATUS.assignment_prompt({"task_id": "task-1", "repo_dir": str(worktree)}, tmp)

        self.assertIn('"project": "sample-project"', prompt)

    def test_plan_work_prompt_keeps_implementation_branch_out_of_scope(self):
        prompt = STATUS.assignment_prompt({"task_id": "plan-work-review-p", "plan_id": "p", "plan_work": True})
        self.assertIn("計画・レビュー用task", prompt)
        self.assertIn("現在: plan/taskレビュー", prompt)
        self.assertIn("完了条件: plan/taskを再レビュー可能", prompt)
        self.assertIn("完了後: controllerがdocs PRとcross-reviewを進める", prompt)
        self.assertNotIn("無ければ専用branchを作成", prompt)

    def test_plan_work_prompt_names_draft_stage(self):
        prompt = STATUS.assignment_prompt({"task_id": "plan-work-draft-p", "plan_id": "p", "plan_work": True})
        self.assertIn("現在: task草案作成", prompt)

    def test_deepseek_pane_title_wins_over_claude_launcher_child(self):
        with patch.object(STATUS, "_process_children_with_pids", return_value=[]):
            self.assertEqual(STATUS.agent_of(10, {10: ["claude"]}, "pane1 — role [provider=deepseek]"), "deepseek")
            self.assertEqual(STATUS.agent_of(10, {10: ["/usr/local/bin/codex"]}, "pane1 — deepseek-output-check [provider=codex]"), "codex")
            self.assertEqual(STATUS.agent_of(10, {10: ["claude"]}, "pane4 — claude [provider=claude]"), "claude")

    def test_deepseek_process_environment_wins_over_claude_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            environ = Path(tmp) / "42" / "environ"
            environ.parent.mkdir()
            environ.write_bytes(b"CROSS_REVIEW_AGENT=deepseek\0ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic\0")
            with patch.dict(os.environ, {"AGENT_NOTIFY_PROC_ROOT": tmp}, clear=False), \
                 patch.object(STATUS, "run", return_value="42 10 claude"):
                self.assertEqual(STATUS.agent_of(10, {10: ["claude"]}, "cross-review 受信レビュー"), "deepseek")

    def test_stale_shell_environment_does_not_override_deepseek_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            environ = Path(tmp) / "42" / "environ"
            environ.parent.mkdir()
            environ.write_bytes(b"CROSS_REVIEW_AGENT=deepseek\0")
            with patch.dict(os.environ, {"AGENT_NOTIFY_PROC_ROOT": tmp}, clear=False), \
                 patch.object(STATUS, "run", return_value="42 10 claude"):
                self.assertEqual(STATUS.agent_of(10, {10: ["claude"]}, "pane [provider=codex]"), "deepseek")

    def test_agent_lines_preserves_deepseek_pane_identity_with_claude_child(self):
        panes = "ThinkAI-Agents\t1.1\t%1\t123\tpane1 [provider=deepseek]"
        with patch.object(STATUS, "current_session", return_value="monitor"), \
             patch.object(STATUS, "process_children", return_value={123: ["claude"]}), \
             patch.object(STATUS, "classify", return_value="idle"), \
             patch.object(STATUS, "run", return_value=panes):
            lines = STATUS.agent_lines(records=[])
        self.assertIn("deepseek", lines[0])

    def test_agent_lines_recognizes_versioned_python_controller_command(self):
        panes = "\n".join([
            "monitor\t0.0\t%1\t123\torchestrator\torchestrator\tpython3.12",
            "monitor\t0.1\t%2\t124\tprovider — codex\tprovider\tcodex",
            "monitor\t0.2\t%3\t125\tmonitor\tmonitor\tpython3",
        ])
        with patch.object(STATUS, "current_session", return_value="monitor"), \
             patch.object(STATUS, "process_children", return_value={124: ["/usr/local/bin/codex"]}), \
             patch.object(STATUS, "WORKFLOW_PIPELINE_NOTICE", "plan=p cross-review待ち"), \
             patch.dict(STATUS.os.environ, {"AGENT_WORKFLOW_MONITOR_PANE_ID": "%3"}), \
             patch.object(STATUS, "classify", return_value="idle"), \
             patch.object(STATUS, "run", return_value=panes):
            lines = STATUS.agent_lines(records=[])
        self.assertIn("orch controller", lines[0])
        self.assertIn("稼働中", lines[0])
        self.assertIn("plan=p cross-review待ち", lines[0])
        self.assertIn("orch bot/codex", lines[0])
        self.assertNotIn("0.2", lines[0])

    def test_workflow_pipeline_notice_prioritizes_human_stop_and_reports_reason(self):
        result = SimpleNamespace(returncode=0, stdout=json.dumps({
            "workflows": [
                {"plan_id": "plan-pending", "state": "pending"},
                {"plan_id": "plan-blocked", "state": "needs_human", "reason": "target repository is ambiguous"},
            ],
            "task_reviews": [],
        }))
        notice = STATUS.workflow_pipeline_notice(result)
        self.assertTrue(notice.startswith("plan=plan-blocked 人判断待ち: "))
        self.assertIn("target repository", notice)
        self.assertEqual(
            STATUS.workflow_pipeline_notice(SimpleNamespace(returncode=0, stdout="invalid json")),
            "pipeline sync unavailable",
        )

    def test_agent_pane_states_keeps_worker_panes_beside_orchestrator(self):
        panes = "\n".join([
            "monitor\t%1\t123\torchestrator\t/workspace\torchestrator",
            "monitor\t%2\t124\tprovider — codex\t/workspace\tprovider",
            "monitor\t%3\t125\tmonitor\t/workspace\tmonitor",
            "monitor\t%4\t126\tcodex worker\t/workspace/product\t",
        ])
        with patch.object(STATUS, "current_session", return_value="monitor"), \
             patch.object(STATUS, "process_children", return_value={124: ["/usr/local/bin/codex"], 126: ["/usr/local/bin/codex"]}), \
             patch.dict(STATUS.os.environ, {"AGENT_WORKFLOW_MONITOR_PANE_ID": "%3", "AGENT_WORKFLOW_WORKSPACE": "/workspace"}), \
             patch.object(STATUS, "classify", return_value="idle"), \
             patch.object(STATUS, "run", return_value=panes):
            states = STATUS.agent_pane_states()
        self.assertEqual(states, {"codex": [("%4", "idle", "/workspace/product")]})

    def test_agent_lines_shows_background_cross_review_activity(self):
        panes = "ThinkAI-Agents\t1.1\t%1\t123\tpane1 [provider=deepseek]"
        with patch.object(STATUS, "current_session", return_value="monitor"), \
             patch.object(STATUS, "process_children", return_value={123: ["claude"]}), \
             patch.object(STATUS, "classify", return_value="idle"), \
             patch.object(STATUS, "run", return_value=panes):
            lines = STATUS.agent_lines(records=[], review_lines=["  ● IN REVIEW active reviewers: deepseek · remaining: deepseek thinking"])
        self.assertIn("deepseek", lines[0])
        self.assertIn("レビュー中", lines[0])

    def test_delivery_pastes_then_acks_exact_assignment(self):
        event = {
            "task_id": "task-1", "assignment_id": "abc123", "created_at": "2026-01-01",
            "summary": "Implement", "goal": "Done",
        }
        responses = [
            SimpleNamespace(returncode=0, stdout=json.dumps({"events": [event], "warnings": []}), stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout=json.dumps({"events": [event]}), stderr=""),
        ]
        STATUS.DELIVERED_ASSIGNMENT_IDS.clear()
        with patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%1", "idle", "/workspace")]}), \
             patch.object(STATUS.subprocess, "run", side_effect=responses) as run, \
             patch.object(STATUS.time, "sleep"):
            STATUS.deliver_assignment_events("/workspace", "/state", ["codex"])
        commands = [call.args[0] for call in run.call_args_list]
        self.assertIn(["tmux", "paste-buffer", "-p", "-b", "agent-workflow-abc123", "-t", "%1", "-d"], commands)
        self.assertTrue(any("worker-delivered" in command for command in commands))
        self.assertTrue(any("--assignment-id" in command and "abc123" in command and "--ack" in command for command in commands))

    def test_delivery_selects_matching_repo_when_agent_has_multiple_idle_panes(self):
        event = {
            "task_id": "task-1", "assignment_id": "repo-assignment", "created_at": "2026-01-01",
            "repo_dir": "/workspace/a", "summary": "Implement", "goal": "Done",
        }
        responses = [
            SimpleNamespace(returncode=0, stdout=json.dumps({"events": [event]}), stderr=""),
            *[SimpleNamespace(returncode=0, stdout="", stderr="") for _ in range(5)],
        ]
        STATUS.DELIVERED_ASSIGNMENT_IDS.clear()
        panes = {"codex": [("%1", "idle", "/workspace/a"), ("%2", "idle", "/workspace/b")]}
        with patch.object(STATUS, "agent_pane_states", return_value=panes), \
             patch.object(STATUS.subprocess, "run", side_effect=responses) as run, \
             patch.object(STATUS.time, "sleep"):
            STATUS.deliver_assignment_events("/workspace", "/state", ["codex"], panes)
        self.assertTrue(any(call.args[0][:3] == ["tmux", "paste-buffer", "-p"]
                            and "%1" in call.args[0] for call in run.call_args_list))

    def test_delivery_keeps_queue_when_pane_is_busy(self):
        with patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%1", "busy", "/workspace")]}), \
             patch.object(STATUS.subprocess, "run") as run:
            STATUS.deliver_assignment_events("/workspace", "/state", ["codex"])
        run.assert_not_called()

    def test_delivery_does_nothing_without_configured_agents(self):
        with patch.object(STATUS.subprocess, "run") as run:
            STATUS.deliver_assignment_events("/workspace", "/state", [])
        run.assert_not_called()

    def test_delivery_does_not_ack_when_paste_fails(self):
        event = {"task_id": "task-1", "assignment_id": "failed", "created_at": "2026-01-01", "repo_dir": "/workspace/repo"}
        responses = [
            SimpleNamespace(returncode=0, stdout=json.dumps({"events": [event]}), stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=1, stdout="", stderr="paste failed"),
        ]
        STATUS.DELIVERED_ASSIGNMENT_IDS.clear()
        with patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%1", "idle", "/workspace")]}), \
             patch.object(STATUS.subprocess, "run", side_effect=responses) as run:
            STATUS.deliver_assignment_events("/workspace", "/state", ["codex"])
        commands = [call.args[0] for call in run.call_args_list]
        self.assertFalse(any("worker-delivered" in command or "--ack" in command for command in commands))

    def test_delivery_clears_unsent_prompt_when_enter_fails(self):
        event = {"task_id": "task-1", "assignment_id": "failed-enter", "created_at": "2026-01-01", "repo_dir": "/workspace/repo"}
        responses = [
            SimpleNamespace(returncode=0, stdout=json.dumps({"events": [event]}), stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=1, stdout="", stderr="send failed"),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
        ]
        STATUS.DELIVERED_ASSIGNMENT_IDS.clear()
        with patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%1", "idle", "/workspace")]}), \
             patch.object(STATUS.subprocess, "run", side_effect=responses) as run, \
             patch.object(STATUS.time, "sleep"):
            STATUS.deliver_assignment_events("/workspace", "/state", ["codex"])
        commands = [call.args[0] for call in run.call_args_list]
        self.assertIn(["tmux", "send-keys", "-t", "%1", "C-c"], commands)
        self.assertFalse(any("worker-delivered" in command or "--ack" in command for command in commands))

    def test_delivery_marker_failure_suppresses_repeat_in_same_process(self):
        event = {"task_id": "task-1", "assignment_id": "marker-failed", "created_at": "2026-01-01", "repo_dir": "/workspace/repo"}
        responses = [
            SimpleNamespace(returncode=0, stdout=json.dumps({"events": [event]}), stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=1, stdout="", stderr="marker failed"),
            SimpleNamespace(returncode=0, stdout=json.dumps({"events": [event]}), stderr=""),
        ]
        STATUS.DELIVERED_ASSIGNMENT_IDS.clear()
        panes = {"codex": [("%1", "idle", "/workspace")]}
        with patch.object(STATUS, "agent_pane_states", return_value=panes), \
             patch.object(STATUS.subprocess, "run", side_effect=responses) as run, \
             patch.object(STATUS.time, "sleep"):
            STATUS.deliver_assignment_events("/workspace", "/state", ["codex"])
            STATUS.deliver_assignment_events("/workspace", "/state", ["codex"])
        paste_calls = [call for call in run.call_args_list if "paste-buffer" in call.args[0]]
        self.assertEqual(len(paste_calls), 1)

    def test_delivery_rejects_other_project_pane(self):
        events = [
            {"task_id": "new", "assignment_id": "new", "created_at": "2026-02-01", "repo_dir": "/workspace/repo"},
            {"task_id": "old", "assignment_id": "old", "created_at": "2026-01-01", "repo_dir": "/workspace/repo"},
        ]
        response = SimpleNamespace(returncode=0, stdout=json.dumps({"events": events}), stderr="")
        STATUS.DELIVERED_ASSIGNMENT_IDS.clear()
        with patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%1", "idle", "/other-project")]}), \
             patch.object(STATUS.subprocess, "run", return_value=response) as run:
            STATUS.deliver_assignment_events("/workspace", "/state", ["codex"])
        self.assertEqual(len(run.call_args_list), 1)

    def test_delivery_uses_oldest_event(self):
        events = [
            {"task_id": "new", "assignment_id": "new", "created_at": "2026-02-01", "repo_dir": "/workspace/repo"},
            {"task_id": "old", "assignment_id": "old", "created_at": "2026-01-01", "repo_dir": "/workspace/repo"},
        ]
        responses = [
            SimpleNamespace(returncode=0, stdout=json.dumps({"events": events}), stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
        ]
        STATUS.DELIVERED_ASSIGNMENT_IDS.clear()
        with patch.object(STATUS, "agent_pane_states", return_value={"codex": [("%1", "idle", "/workspace")]}), \
             patch.object(STATUS.subprocess, "run", side_effect=responses) as run, \
             patch.object(STATUS.time, "sleep"):
            STATUS.deliver_assignment_events("/workspace", "/state", ["codex"])
        self.assertEqual(run.call_args_list[1].args[0][3], "agent-workflow-old")

    def test_frame_fits_24_line_terminal_with_unassigned_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tasks").mkdir()
            (root / "plans").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            for index in range(4):
                (root / f"tasks/task-{index}.json").write_text(json.dumps({
                    "task_id": f"task-{index}", "plan_id": "plan", "pipeline_managed": True,
                    "agent": None, "state": "idle", "task_status": "ready",
                }))
            previous = os.environ.get("AGENT_WORKFLOW_STATE_ROOT")
            os.environ["AGENT_WORKFLOW_STATE_ROOT"] = str(root)
            try:
                with patch.object(STATUS.sys, "stdout", _TTY()), \
                     patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 24))), \
                     patch.object(STATUS, "agent_lines", return_value=["agent"]):
                    lines = STATUS.frame(_Reviews()).splitlines()
            finally:
                if previous is None:
                    os.environ.pop("AGENT_WORKFLOW_STATE_ROOT", None)
                else:
                    os.environ["AGENT_WORKFLOW_STATE_ROOT"] = previous
            self.assertLessEqual(len(lines), 24)

    def test_frame_shows_multiple_open_prs_and_recent_done_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "tasks").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "status": "draft", "task_ids": ["task-0"],
                "ai_review": {"status": "changes_requested"},
            }))
            for index in range(8):
                (root / f"tasks/unassigned-{index}.json").write_text(json.dumps({
                    "task_id": f"unassigned-{index}", "plan_id": "plan", "pipeline_managed": True,
                    "agent": None, "state": "idle", "task_status": "ready",
                }))
            for index in range(4):
                (root / f"tasks/active-{index}.json").write_text(json.dumps({
                    "task_id": f"active-{index}", "agent": "codex", "state": "busy", "task_status": "in_progress",
                }))
            for index in range(6):
                (root / f"tasks/done-{index}.json").write_text(json.dumps({
                    "task_id": f"done-{index}", "agent": "codex", "state": "done", "task_status": "done",
                    "updated_at": f"2026-12-{index + 1:02d}",
                }))
            review = SimpleNamespace(render=lambda: ["summary", "Open", *(f"PR #{index}" for index in range(6)),
                                                     "Done (last 3 days · 2)", "MERGED PR #7", "MERGED PR #6"])
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((180, 34))), \
                 patch.object(STATUS, "agent_lines", return_value=["agent-a", "agent-b"]), \
                 patch.object(STATUS, "PLAN_WORK_NOTICE", ""):
                lines = STATUS.ANSI.sub("", STATUS.frame(review)).splitlines()
            self.assertLessEqual(len(lines), 34)
            self.assertIn("PR #5", "\n".join(lines))
            self.assertIn("MERGED PR #7", "\n".join(lines))
            self.assertNotIn("done-0", "\n".join(lines))

    def test_frame_keeps_empty_active_task_guidance_when_only_completed_tasks_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "tasks").mkdir()
            (root / "tasks/done.json").write_text(json.dumps({
                "task_id": "done-task", "summary": "Completed only task", "agent": "codex",
                "state": "done", "task_status": "done",
            }))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": str(root)}), \
                 patch.object(STATUS, "agent_lines", return_value=[]), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))), \
                 patch.object(STATUS, "PLAN_WORK_NOTICE", ""):
                rendered = STATUS.ANSI.sub("", STATUS.frame(_Reviews()))
        self.assertIn("TASK | task / agent / state / 次", rendered)
        self.assertIn("割当・進行中taskなし（aで全task表示）", rendered)
        self.assertNotIn("Completed only task", rendered)

    @LEGACY_LAYOUT

    def test_wide_workflow_artifacts_hide_done_tasks_in_default_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "tasks").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "status": "approved", "task_ids": ["done-task"],
            }))
            (root / "tasks/done.json").write_text(json.dumps({
                "task_id": "done-task", "plan_id": "plan", "summary": "Completed workflow task",
                "state": "done", "task_status": "done",
            }))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": str(root)}), \
                 patch.object(STATUS, "agent_lines", return_value=[]), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 40))), \
                 patch.object(STATUS, "PLAN_WORK_NOTICE", ""):
                rendered = STATUS.ANSI.sub("", STATUS.frame(_Reviews()))
        self.assertIn("FLOW interview(要件)", rendered)
        self.assertIn("対象要件", rendered)
        self.assertNotIn("Completed workflow task", rendered)

    def test_done_review_count_requires_the_cross_review_heading_line(self):
        self.assertEqual(STATUS.recent_done_review_count(["PR #2 Done (last 3 days · 99)", "Done (last 3 days · 2)"]), 2)
        self.assertEqual(STATUS.recent_done_review_count(["Done (last 3 days · 0)"]), 0)
        self.assertEqual(STATUS.recent_done_review_count(["Done (last 0.5 days · 5)"]), 5)

    @LEGACY_LAYOUT

    def test_medium_pane_keeps_plan_command_and_returns_unused_review_space(self):
        review = SimpleNamespace(render=lambda: ["summary", "Open", *(f"PR #{index}" for index in range(10))])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "tasks").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "draft", "task_ids": ["task"], "ai_review": {"status": "approved", "critic_findings": [], "verifier_findings": []}}))
            (root / "tasks/task.json").write_text(json.dumps({"task_id": "task", "plan_id": "plan", "pipeline_managed": True, "state": "idle", "task_status": "ready", "agent": None}))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                 patch.object(STATUS, "agent_lines", return_value=[]), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 30))), \
                 patch.object(STATUS.sys, "stdout", _TTY()):
                rendered = STATUS.ANSI.sub("", STATUS.frame(review))
        self.assertIn("コマンド:", rendered)
        self.assertIn("PR #4", rendered)
        self.assertIn("PR #9", rendered)

    def test_few_reviews_release_unused_rows_to_tasks(self):
        records = [
            {"task_id": f"active-{index}", "agent": "codex", "state": "busy", "task_status": "in_progress"}
            for index in range(6)
        ]
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
             patch.object(STATUS, "task_records", return_value=records), \
             patch.object(STATUS, "state_records", return_value=[]), \
             patch.object(STATUS, "agent_lines", return_value=["agent-a", "agent-b"]), \
             patch.object(STATUS, "PLAN_WORK_NOTICE", ""), \
             patch.object(STATUS.sys, "stdout", _TTY()), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 20))):
            rendered = STATUS.ANSI.sub("", STATUS.frame(SimpleNamespace(render=lambda: ["summary", "Open", "PR #1"])))
        self.assertIn("active-2", rendered)
        self.assertIn("PR #1", rendered)

    @LEGACY_LAYOUT

    def test_short_board_keeps_copyable_plan_command_with_task_rows(self):
        records = [
            {"task_id": f"active-{index}", "agent": "codex", "state": "busy", "task_status": "in_progress"}
            for index in range(4)
        ]
        records.append({"task_id": "draft-task", "plan_id": "plan", "pipeline_managed": True,
                        "state": "idle", "task_status": "ready", "agent": None})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "draft", "task_ids": ["draft-task"]}))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                 patch.object(STATUS, "task_records", return_value=records), \
                 patch.object(STATUS, "agent_lines", return_value=["agent-a", "agent-b"]), \
                 patch.object(STATUS, "PLAN_WORK_NOTICE", ""), \
                 patch.object(STATUS.sys, "stdout", _TTY()), \
                 patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 20))):
                rendered = STATUS.ANSI.sub("", STATUS.frame(SimpleNamespace(render=lambda: ["summary", "Open", "PR #1"])))
        self.assertIn("コマンド: @orch plan approve plan", rendered)
        self.assertIn("PR #1", rendered)

    def test_frame_fits_small_terminals_when_task_omission_row_is_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tasks").mkdir()
            (root / "plans").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            for index in range(5):
                (root / f"tasks/unassigned-{index}.json").write_text(json.dumps({
                    "task_id": f"unassigned-{index}", "plan_id": "plan", "pipeline_managed": True,
                    "agent": None, "state": "idle", "task_status": "ready",
                }))
            for index in range(10):
                (root / f"tasks/active-{index}.json").write_text(json.dumps({
                    "task_id": f"active-{index}", "plan_id": "plan", "pipeline_managed": True,
                    "agent": "codex", "phase": "coding", "state": "busy", "task_status": "in_progress",
                }))
            previous = os.environ.get("AGENT_WORKFLOW_STATE_ROOT")
            os.environ["AGENT_WORKFLOW_STATE_ROOT"] = str(root)
            try:
                for height in (16, 20, 24):
                    with self.subTest(height=height), \
                         patch.object(STATUS.sys, "stdout", _TTY()), \
                         patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, height))), \
                         patch.object(STATUS, "agent_lines", return_value=["agent"]):
                        lines = STATUS.frame(_Reviews()).splitlines()
                    self.assertLessEqual(len(lines), height)
                    self.assertNotIn("割当済みtaskなし", "\n".join(lines))
            finally:
                if previous is None:
                    os.environ.pop("AGENT_WORKFLOW_STATE_ROOT", None)
                else:
                    os.environ["AGENT_WORKFLOW_STATE_ROOT"] = previous

    def test_frame_keeps_cross_review_list_when_terminal_is_too_short_for_task_details(self):
        with patch.object(STATUS, "task_records", return_value=[{
                "task_id": "active", "agent": "codex", "state": "busy", "task_status": "in_progress",
        }]), \
             patch.object(STATUS, "agent_lines", return_value=["agent"]), \
             patch.object(STATUS.sys, "stdout", _TTY()), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 14))):
            rendered = STATUS.ANSI.sub("", STATUS.frame(SimpleNamespace(render=lambda: ["cross-review", "Open", "PR #120"])))
        self.assertIn("PR・コードレビュー", rendered)
        self.assertIn("PR #120", rendered)
        self.assertIn("計画・設計 | plan / review / 次", rendered)
        self.assertNotIn("TASK | task / agent / state / 次", rendered)

    def test_frame_keeps_pane_attention_state_inside_implementation_section(self):
        with patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_lines", return_value=["  pane4  claude  確認待ち"]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 24))):
            rendered = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews()))
        self.assertNotIn("TASK | task / agent / state / 次", rendered)
        self.assertIn("pane4  claude  確認待ち", rendered)

    def test_provider_line_is_immediately_below_header(self):
        with patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_lines", return_value=["  session  codex 作業中"]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 24))):
            lines = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews())).splitlines()
        self.assertTrue(lines[0].startswith("gh: "))
        self.assertIn("provider session  codex 作業中", lines[2])

    def test_provider_line_is_width_bounded(self):
        with patch.object(STATUS, "task_records", return_value=[]), \
             patch.object(STATUS, "agent_lines", return_value=["  " + "codex " * 30]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((40, 24))), \
             patch.object(STATUS.sys, "stdout", _TTY()):
            lines = STATUS.ANSI.sub("", STATUS.frame(_EmptyReviews())).splitlines()
        self.assertLessEqual(STATUS.display_width(lines[0]), 40)
        self.assertLessEqual(STATUS.display_width(lines[2]), 40)

    def test_frame_accounts_for_wrapped_plan_action_rows(self):
        with patch.object(STATUS, "task_records", return_value=[{
                 "task_id": "task", "plan_id": "plan-" + "p" * 50, "state": "idle",
                 "task_status": "ready", "pipeline_managed": True,
             }]), \
             patch.object(STATUS, "agent_lines", return_value=[]), \
             patch.object(STATUS, "state_records", return_value=[{
                 "plan_id": "plan-" + "p" * 50, "status": "approved", "task_ids": ["task"]
             }]), \
             patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((60, 24))):
            lines = STATUS.frame(_EmptyReviews()).splitlines()
        self.assertLessEqual(len(lines), 24)

    def test_board_on_a_short_pane_keeps_its_rows_over_reviews(self):
        # A freshly opened monitor's board pane is shorter than it used to need: the board is used,
        # and on a 16-row pane the review list gives up rows so the plan row is not cut.
        class _ManyReviews(_EmptyReviews):
            def render(self):
                return ([" Open"] + [f"  ● IN REVIEW repo #{n} title" for n in range(4)]
                        + [" Done (last 3 days · 9)"] + [f"  ✓ MERGED repo #{n} title" for n in range(9)])
        with tempfile.TemporaryDirectory() as tmp:
            records = [{"task_id": f"task-{c}", "plan_id": "plan-a", "pipeline_managed": True,
                        "agent": "codex", "state": "busy", "task_status": "in_progress"} for c in "abc"]
            plans = [{"plan_id": "plan-a", "status": "approved", "task_ids": ["task-a", "task-b", "task-c"]}]
            for size in ((100, 16), (120, 16), (179, 31)):
                with patch.dict(os.environ, {"AGENT_WORKFLOW_STATE_ROOT": tmp}), \
                     patch.object(STATUS, "task_records", return_value=records), \
                     patch.object(STATUS, "state_records", side_effect=lambda kind: plans if kind == "plans" else []), \
                     patch.object(STATUS, "agent_lines", return_value=["  1.1 claude 待機", "  1.2 codex 作業中"]), \
                     patch.object(STATUS.sys, "stdout", _TTY()), \
                     patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size(size)):
                    rendered = STATUS.ANSI.sub("", STATUS.frame(_ManyReviews()))
                self.assertIn("計画・設計・タスク", rendered, size)
                self.assertIn("plan-a", rendered, size)
                self.assertIn("task-a", rendered, size)            # the table keeps its 4 rows
                self.assertLessEqual(len(rendered.splitlines()), size[1], size)

if __name__ == "__main__":
    unittest.main()
