import json
import contextlib
import io
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.status import count_merge_waiting_prs, main


class ParallelTaskSchedulerTests(unittest.TestCase):
    def test_merge_waiting_count_is_unique_per_unmerged_pr(self):
        self.assertEqual(count_merge_waiting_prs([
            {"merge_waiting": True, "repo": "owner/repo", "pr": 1},
            {"merge_waiting": True, "repo": "owner/repo", "pr": 1},
            {"merge_waiting": True, "repo": "owner/repo", "pr": 2},
            {"merge_waiting": True, "repo": "owner/repo", "pr": 3, "merged_at": "now"},
            {"merge_waiting": False, "repo": "owner/repo", "pr": 4},
        ]), 2)

    def test_assign_ready_holds_at_merge_waiting_pr_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            task_dir = Path(tmp) / ".agent-workflow/state/tasks"
            task_dir.mkdir(parents=True)
            for pr in range(1, 31):
                (task_dir / f"waiting-{pr}.json").write_text(json.dumps({
                    "task_id": f"waiting-{pr}", "merge_waiting": True,
                    "repo": "owner/repo", "pr": pr,
                }))
            (task_dir / "next.json").write_text(json.dumps({
                "task_id": "next", "task_status": "ready", "state": "idle",
                "pipeline_managed": False, "depends_on": [],
            }))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["assign-ready", "--workspace", tmp, "--agent", "codex"]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["assigned"], [])
            self.assertEqual(result["waiting"], [{
                "reason": "merge_waiting_cap", "count": 30, "limit": 30,
            }])

    def test_advance_releases_agent_after_current_head_review_without_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                "--repo", "owner/repo", "--pr", "42", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            task_path = Path(tmp) / ".agent-workflow/state/tasks/task-1.json"
            task = json.loads(task_path.read_text())
            task["review"] = {
                "status": "approved", "head_sha": "a" * 40, "pr_state": "OPEN",
                "missing_reviewers": [],
            }
            task_path.write_text(json.dumps(task))
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "OPEN", "headRefOid": "a" * 40,
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)

            result = json.loads(output.getvalue())
            updated = json.loads(task_path.read_text())
            self.assertEqual(result["released"][0]["review_status"], "approved")
            self.assertEqual(updated["task_status"], "done")
            self.assertTrue(updated["merge_waiting"])
            self.assertEqual(updated["pr"], 42)
            self.assertEqual(updated["agent"], "codex")  # retain ownership for attribution
            agent_record = json.loads((Path(tmp) / ".agent-workflow/state/agents/codex.json").read_text())
            self.assertEqual(agent_record["active_task_ids"], [])

    def test_assign_ready_assigns_independent_tasks_in_parallel(self):
        with tempfile.TemporaryDirectory() as tmp:
            for task_id, dependencies in (("task-a", []), ("task-b", []), ("task-c", ["task-a"])):
                self.assertEqual(main([
                    "plan-create", "--workspace", tmp, "--plan-id", "plan-1", "--title", "Plan", "--requirement", "R",
                ]), 0) if task_id == "task-a" else None
                args = [
                    "task-create", "--workspace", tmp, "--task-id", task_id, "--plan-id", "plan-1",
                    "--summary", task_id, "--goal", "goal",
                ]
                for dependency in dependencies:
                    args.extend(["--depends-on", dependency])
                self.assertEqual(main(args), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)
            self.assertEqual(main([
                "assign-ready", "--workspace", tmp, "--plan-id", "plan-1", "--agent", "codex", "--agent", "claude",
            ]), 0)
            root = Path(tmp) / ".agent-workflow/state/tasks"
            task_a = json.loads((root / "task-a.json").read_text())
            task_b = json.loads((root / "task-b.json").read_text())
            task_c = json.loads((root / "task-c.json").read_text())
            self.assertEqual({task_a["agent"], task_b["agent"]}, {"codex", "claude"})
            self.assertIsNone(task_c["agent"])
            self.assertEqual(task_c["task_status"], "ready")
            poll = io.StringIO()
            with contextlib.redirect_stdout(poll):
                self.assertEqual(main(["worker-poll", "--workspace", tmp, "--agent", "codex"]), 0)
            events = json.loads(poll.getvalue())["events"]
            self.assertEqual(events[0]["event"], "task_assigned")
            self.assertEqual(events[0]["task_id"], "task-a")
            self.assertEqual(main(["unassign", "--workspace", tmp, "--task-id", "task-a"]), 0)
            poll_after_unassign = io.StringIO()
            with contextlib.redirect_stdout(poll_after_unassign):
                self.assertEqual(main(["worker-poll", "--workspace", tmp, "--agent", "codex"]), 0)
            self.assertEqual(json.loads(poll_after_unassign.getvalue())["events"], [])

    def test_worker_poll_acks_only_requested_assignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "tasks").mkdir(parents=True)
            (root / "notifications/codex").mkdir(parents=True)
            task = {
                "task_id": "task-1", "agent": "codex", "state": "busy", "task_status": "in_progress",
                "phase": "assigned", "assignment_id": "current",
            }
            (root / "tasks/task-1.json").write_text(json.dumps(task))
            for assignment_id in ("current", "other"):
                (root / f"notifications/codex/{assignment_id}.json").write_text(json.dumps({
                    "event": "task_assigned", "task_id": "task-1", "agent": "codex",
                    "assignment_id": assignment_id,
                }))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main([
                    "worker-poll", "--workspace", tmp, "--agent", "codex",
                    "--assignment-id", "current", "--ack",
                ]), 0)
            self.assertEqual([event["assignment_id"] for event in json.loads(output.getvalue())["events"]], ["current"])
            self.assertFalse((root / "notifications/codex/current.json").exists())
            self.assertTrue((root / "notifications/codex/other.json").exists())

    def test_delivered_marker_suppresses_repeat_until_exact_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "tasks").mkdir(parents=True)
            (root / "notifications/codex").mkdir(parents=True)
            task = {
                "task_id": "task-1", "agent": "codex", "state": "busy", "task_status": "in_progress",
                "phase": "assigned", "assignment_id": "current",
            }
            (root / "tasks/task-1.json").write_text(json.dumps(task))
            event_path = root / "notifications/codex/current.json"
            event_path.write_text(json.dumps({
                "event": "task_assigned", "task_id": "task-1", "agent": "codex", "assignment_id": "current",
            }))
            self.assertEqual(main([
                "worker-delivered", "--workspace", tmp, "--agent", "codex",
                "--assignment-id", "current", "--pane-id", "%1",
            ]), 0)
            poll = io.StringIO()
            with contextlib.redirect_stdout(poll):
                self.assertEqual(main(["worker-poll", "--workspace", tmp, "--agent", "codex"]), 0)
            self.assertEqual(json.loads(poll.getvalue())["events"], [])
            self.assertTrue(event_path.exists())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "worker-poll", "--workspace", tmp, "--agent", "codex",
                    "--assignment-id", "current", "--ack",
                ]), 0)
            self.assertFalse(event_path.exists())

    def test_worker_poll_does_not_deliver_assignment_after_task_started(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "tasks").mkdir(parents=True)
            (root / "notifications/codex").mkdir(parents=True)
            (root / "tasks/task-1.json").write_text(json.dumps({
                "task_id": "task-1", "agent": "codex", "phase": "coding", "state": "busy",
                "task_status": "in_progress", "assignment_id": "current",
            }))
            event_path = root / "notifications/codex/current.json"
            event_path.write_text(json.dumps({
                "event": "task_assigned", "task_id": "task-1", "agent": "codex", "assignment_id": "current",
            }))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["worker-poll", "--workspace", tmp, "--agent", "codex"]), 0)
            self.assertEqual(json.loads(output.getvalue())["events"], [])
            self.assertTrue(event_path.exists())

    def test_advance_marks_merged_pr_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                "--repo", "owner/repo", "--pr", "42", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "MERGED", "mergedAt": "2026-11-29T00:00:00Z",
                "mergeCommit": {"oid": "abc"},
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-1.json").read_text())
            self.assertEqual((task["phase"], task["state"], task["task_status"], task["merge_commit"]), ("done", "done", "done", "abc"))
            self.assertFalse(json.loads(output.getvalue())["assigned"])

    def test_advance_marks_merged_docs_pr_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "docs-task",
                "--repo", "owner/repo", "--pr", "42", "--phase", "docs",
                "--state", "busy", "--task-status", "in_progress",
            ]), 0)
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "MERGED", "mergedAt": "2026-11-29T00:00:00Z",
                "mergeCommit": {"oid": "abc"},
            }), stderr="")
            with patch("agent_workflow.status.subprocess.run", return_value=response):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/docs-task.json").read_text())
            self.assertEqual((task["phase"], task["state"], task["task_status"]), ("done", "done", "done"))

    def test_advance_does_not_autolink_unreviewed_docs_or_coding_task(self):
        for phase in ("docs", "coding"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(main([
                    "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                    "--repo", "owner/repo", "--branch", "feature", "--phase", phase,
                    "--state", "busy", "--task-status", "in_progress",
                ]), 0)
                with patch("agent_workflow.status.subprocess.run") as run:
                    self.assertEqual(main(["advance", "--workspace", tmp]), 0)
                run.assert_not_called()

    def test_advance_retries_dependency_ready_assignment_after_worker_frees(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1", "--title", "Plan", "--requirement", "R",
            ]), 0)
            for task_id, dependency in (("merged-task", None), ("next-task", "merged-task")):
                args = ["task-create", "--workspace", tmp, "--plan-id", "plan-1",
                        "--task-id", task_id, "--summary", task_id, "--goal", "goal"]
                if dependency:
                    args.extend(["--depends-on", dependency])
                self.assertEqual(main(args), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "merged-task", "--agent", "codex"]), 0)
            self.assertEqual(main(["end", "--workspace", tmp, "--agent", "codex", "--task-id", "merged-task"]), 0)
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "other-active-task",
                "--phase", "coding", "--goal", "finish existing work",
            ]), 0)

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp, "--assign-agent", "codex"]), 0)
            first_pass = json.loads(output.getvalue())
            self.assertEqual(first_pass["advanced"], [])
            self.assertEqual(first_pass["assignments"], [])
            self.assertIn({"task_id": "next-task", "reason": "no_free_agent"}, first_pass["waiting"])
            next_path = Path(tmp) / ".agent-workflow/state/tasks/next-task.json"
            self.assertEqual(json.loads(next_path.read_text())["task_status"], "ready")

            self.assertEqual(main(["end", "--workspace", tmp, "--agent", "codex", "--task-id", "other-active-task"]), 0)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp, "--assign-agent", "codex"]), 0)
            second_pass = json.loads(output.getvalue())
            self.assertEqual(second_pass["advanced"], [])
            self.assertFalse(second_pass["assigned"])
            self.assertEqual(second_pass["assignments"], [{"task_id": "next-task", "agent": "codex"}])
            poll = io.StringIO()
            with contextlib.redirect_stdout(poll):
                self.assertEqual(main(["worker-poll", "--workspace", tmp, "--agent", "codex"]), 0)
            events = json.loads(poll.getvalue())["events"]
            self.assertEqual(events[0]["task_id"], "next-task")

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp, "--assign-agent", "codex"]), 0)
            self.assertEqual(json.loads(output.getvalue())["assignments"], [])
            poll = io.StringIO()
            with contextlib.redirect_stdout(poll):
                self.assertEqual(main(["worker-poll", "--workspace", tmp, "--agent", "codex"]), 0)
            self.assertEqual(len(json.loads(poll.getvalue())["events"]), 1)

    def test_advance_reports_invalid_assignment_state_without_failing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            (root / "tasks/bad-task.json").write_text(json.dumps({
                "task_id": "bad-task", "plan_id": "plan", "pipeline_managed": True,
                "agent": None, "state": "idle", "task_status": "ready", "depends_on": "malformed",
            }))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp, "--assign-agent", "codex"]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["assignments"], [])
            self.assertIn("assign-ready failed", result["warnings"][0])

    def test_advance_marks_merged_docs_pr_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "docs-task",
                "--repo", "owner/repo", "--pr", "42", "--phase", "docs",
                "--state", "busy", "--task-status", "in_progress",
            ]), 0)
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "MERGED", "mergedAt": "2026-11-29T00:00:00Z",
                "mergeCommit": {"oid": "abc"},
            }), stderr="")
            with patch("agent_workflow.status.subprocess.run", return_value=response):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/docs-task.json").read_text())
            self.assertEqual((task["phase"], task["state"], task["task_status"]), ("done", "done", "done"))

    def test_advance_does_not_autolink_unreviewed_docs_task_without_pr(self):
        for phase in ("docs", "coding"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(main([
                    "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                    "--repo", "owner/repo", "--branch", "feature", "--phase", phase,
                    "--state", "busy", "--task-status", "in_progress",
                ]), 0)
                with patch("agent_workflow.status.subprocess.run") as run:
                    self.assertEqual(main(["advance", "--workspace", tmp]), 0)
                run.assert_not_called()

    def test_advance_preserves_assigned_attempt_flag_when_no_next_task_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                "--repo", "owner/repo", "--pr", "42", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "MERGED", "mergedAt": "2026-11-29T00:00:00Z", "mergeCommit": {"oid": "abc"},
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp, "--assign-agent", "codex"]), 0)
            result = json.loads(output.getvalue())
            self.assertTrue(result["assigned"])
            self.assertEqual(result["assignments"], [])

    def test_advance_assigns_next_task_and_creates_delivery_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["plan-create", "--workspace", tmp, "--plan-id", "plan", "--title", "Plan", "--requirement", "R"]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--plan-id", "plan", "--task-id", "task-a",
                "--summary", "First", "--goal", "First done",
            ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--plan-id", "plan", "--task-id", "task-b",
                "--summary", "Next", "--goal", "Next done", "--depends-on", "task-a",
            ]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan"]), 0)
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "task-a", "--agent", "codex"]), 0)
            self.assertEqual(main([
                "update", "--workspace", tmp, "--task-id", "task-a", "--agent", "codex",
                "--repo", "owner/repo", "--pr", "42", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "MERGED", "mergedAt": "2026-11-29T00:00:00Z", "mergeCommit": {"oid": "abc"},
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp, "--assign-agent", "codex"]), 0)
            result = json.loads(output.getvalue())
            self.assertTrue(result["assigned"])
            self.assertEqual(result["assignments"], [{"task_id": "task-b", "agent": "codex"}])
            task_b = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-b.json").read_text())
            event_path = Path(tmp) / f".agent-workflow/state/notifications/codex/{task_b['assignment_id']}.json"
            self.assertTrue(event_path.exists())
            event = json.loads(event_path.read_text())
            self.assertEqual((event["task_id"], event["goal"]), ("task-b", "Next done"))

    def test_advance_links_pr_from_branch_before_marking_merged_task_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                "--repo", "owner/repo", "--branch", "feat/task-1", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            list_response = SimpleNamespace(returncode=0, stdout=json.dumps([
                {"number": 42, "headRefName": "feat/task-1", "headRepositoryOwner": {"login": "owner"},
                 "isCrossRepository": False, "createdAt": "9999-11-29T00:00:00Z", "state": "OPEN"},
            ]), stderr="")
            view_response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "MERGED", "mergedAt": "2026-11-29T00:00:00Z",
                "mergeCommit": {"oid": "abc"},
            }), stderr="")
            with patch("agent_workflow.status.subprocess.run", side_effect=[list_response, view_response]):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-1.json").read_text())
            self.assertEqual((task["pr"], task["phase"], task["merge_commit"]), (42, "done", "abc"))

    def test_advance_does_not_link_fork_or_ambiguous_pr_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                "--repo", "owner/repo", "--branch", "feat/task-1", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            response = SimpleNamespace(returncode=0, stdout=json.dumps([
                {"number": 42, "headRefName": "feat/task-1", "headRepositoryOwner": {"login": "fork-owner"},
                 "isCrossRepository": True, "createdAt": "9999-01-01T00:00:00Z", "state": "OPEN"},
                {"number": 43, "headRefName": "feat/task-1", "headRepositoryOwner": {"login": "owner"},
                 "isCrossRepository": False, "createdAt": "9999-01-01T00:00:00Z", "state": "CLOSED"},
            ]), stderr="")
            with patch("agent_workflow.status.subprocess.run", return_value=response):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-1.json").read_text())
            self.assertIsNone(task.get("pr"))

    def test_advance_warns_when_pr_lookup_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                "--repo", "owner/repo", "--branch", "feat/task-1", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            response = SimpleNamespace(returncode=1, stdout="", stderr="offline")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            self.assertIn("GitHub PR lookup failed", json.loads(output.getvalue())["warnings"][0])

    def test_advance_does_not_link_old_or_ambiguous_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                "--repo", "owner/repo", "--branch", "feat/task-1", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            old_response = SimpleNamespace(returncode=0, stdout=json.dumps([
                {"number": 41, "headRefName": "feat/task-1", "headRepositoryOwner": {"login": "owner"},
                 "isCrossRepository": False, "createdAt": "2000-01-01T00:00:00Z", "state": "MERGED"},
            ]), stderr="")
            with patch("agent_workflow.status.subprocess.run", return_value=old_response):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-1.json").read_text())
            self.assertIsNone(task.get("pr"))
            self.assertNotEqual(task["state"], "done")

    def test_advance_ignores_unlinked_task_without_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                "--repo", "owner/repo", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            with patch("agent_workflow.status.subprocess.run") as run:
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            run.assert_not_called()

    def test_ambiguous_context_waits_without_blocking_other_purpose(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1", "--title", "Plan", "--requirement", "R",
            ]), 0)
            for task_id, purpose in (("source-a", "shared"), ("source-b", "shared"), ("target", "shared"), ("z-independent", "other")):
                self.assertEqual(main([
                    "task-create", "--workspace", tmp, "--task-id", task_id, "--plan-id", "plan-1",
                    "--summary", task_id, "--goal", "goal", "--purpose-key", purpose,
                ]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "source-a", "--agent", "codex"]), 0)
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "source-b", "--agent", "claude"]), 0)
            self.assertEqual(main([
                "update", "--workspace", tmp, "--task-id", "source-a", "--agent", "codex",
                "--repo-dir", "repo-a", "--branch", "feat/a",
            ]), 0)
            self.assertEqual(main([
                "update", "--workspace", tmp, "--task-id", "source-b", "--agent", "claude",
                "--repo-dir", "repo-b", "--branch", "feat/b",
            ]), 0)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main([
                    "assign-ready", "--workspace", tmp, "--plan-id", "plan-1",
                    "--agent", "codex", "--agent", "claude", "--agent", "deepseek",
                ]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["assigned"], [{"task_id": "z-independent", "agent": "deepseek"}])
            target_wait = next(item for item in result["waiting"] if item["task_id"] == "target")
            self.assertEqual(target_wait["reason"], "ambiguous_execution_context")

    def test_task_with_explicit_context_ignores_other_same_purpose_worktrees(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["plan-create", "--workspace", tmp, "--plan-id", "p", "--title", "P", "--requirement", "R"]), 0)
            for task_id, repo_dir, branch in (("source-a", "repo-a", "feat/a"), ("source-b", "repo-b", "feat/b"), ("target", "repo-target", "feat/target")):
                self.assertEqual(main([
                    "task-create", "--workspace", tmp, "--task-id", task_id, "--plan-id", "p",
                    "--summary", task_id, "--goal", "goal", "--purpose-key", "shared",
                    "--repo-dir", repo_dir, "--branch", branch,
                ]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "p"]), 0)
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "source-a", "--agent", "codex"]), 0)
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "source-b", "--agent", "claude"]), 0)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main([
                    "assign-ready", "--workspace", tmp, "--plan-id", "p",
                    "--agent", "codex", "--agent", "claude", "--agent", "deepseek",
                ]), 0)
            self.assertEqual(json.loads(output.getvalue())["assigned"], [{"task_id": "target", "agent": "deepseek"}])
