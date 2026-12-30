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

from agent_workflow.status import count_merge_waiting_prs, dependency_is_done, main


class ParallelTaskSchedulerTests(unittest.TestCase):
    def test_merge_waiting_count_is_unique_per_unmerged_pr(self):
        self.assertEqual(count_merge_waiting_prs([
            {"merge_waiting": True, "repo": "owner/repo", "pr": 1},
            {"merge_waiting": True, "repo": "owner/repo", "pr": 1},
            {"merge_waiting": True, "repo": "owner/repo", "pr": 2},
            {"merge_waiting": True, "repo": "owner/repo", "pr": 3, "merged_at": "now"},
            {"merge_waiting": False, "repo": "owner/repo", "pr": 4},
        ]), 2)

    def test_merge_waiting_task_is_not_a_completed_dependency_until_merge(self):
        task = {"task_status": "done", "state": "done", "merge_waiting": True}
        records = {"source": task}
        self.assertFalse(dependency_is_done("source", records, set()))
        task.update({"merge_waiting": False, "pr": 42})
        self.assertFalse(dependency_is_done("source", records, set()))
        task["merge_waiting"] = False
        task["merged_at"] = "2026-12-19T00:00:00Z"
        self.assertTrue(dependency_is_done("source", records, set()))
        task["pr_outcome"] = "closed_unmerged"
        task.pop("merged_at")
        self.assertFalse(dependency_is_done("source", records, set()))
        records["replacement"] = {"task_status": "done", "state": "done", "merged_at": "later"}
        task["superseded_by"] = "replacement"
        self.assertTrue(dependency_is_done("source", records, set()))

    def test_advance_reconciles_legacy_done_pr_before_assigning_dependents(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            (state / "plans").mkdir(parents=True)
            (state / "tasks").mkdir(parents=True)
            (state / "plans/p.json").write_text(json.dumps({"plan_id": "p", "status": "approved"}))
            source_path = state / "tasks/source.json"
            source_path.write_text(json.dumps({
                "task_id": "source", "plan_id": "p", "task_status": "done", "state": "done",
                "repo": "owner/repo", "pr": 42,
            }))
            next_path = state / "tasks/next.json"
            next_path.write_text(json.dumps({
                "task_id": "next", "plan_id": "p", "pipeline_managed": True,
                "task_status": "ready", "state": "idle", "depends_on": ["source"],
            }))
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "closed", "merged_at": "2026-12-19T00:00:00Z", "merge_commit_sha": "abc",
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp, "--assign-agent", "codex"]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(json.loads(source_path.read_text())["merged_at"], "2026-12-19T00:00:00Z")
            self.assertEqual(result["assignments"], [{"task_id": "next", "agent": "codex"}])
    def test_assign_ready_waits_for_merge_or_replacement_of_dependency_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            (state / "plans").mkdir(parents=True)
            (state / "tasks").mkdir(parents=True)
            (state / "plans/p.json").write_text(json.dumps({"plan_id": "p", "status": "approved"}))
            source_path = state / "tasks/source.json"
            source_path.write_text(json.dumps({
                "task_id": "source", "plan_id": "p", "task_status": "done", "state": "done",
                "merge_waiting": True, "repo": "owner/repo", "pr": 1,
            }))
            next_path = state / "tasks/next.json"
            next_path.write_text(json.dumps({
                "task_id": "next", "plan_id": "p", "pipeline_managed": True,
                "task_status": "ready", "state": "idle", "depends_on": ["source"],
            }))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["assign-ready", "--workspace", tmp, "--agent", "codex"]), 0)
            blocked = json.loads(output.getvalue())
            self.assertEqual(blocked["assigned"], [])
            self.assertEqual(blocked["waiting"], [{
                "task_id": "next", "reason": "dependencies", "depends_on": ["source"],
            }])

            source = json.loads(source_path.read_text())
            source.update({"merge_waiting": False, "merged_at": "2026-12-19T00:00:00Z"})
            source_path.write_text(json.dumps(source))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["assign-ready", "--workspace", tmp, "--agent", "codex"]), 0)
            self.assertEqual(json.loads(output.getvalue())["assigned"], [{"task_id": "next", "agent": "codex"}])

    def test_assign_ready_explains_dependency_closed_without_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            (state / "plans").mkdir(parents=True)
            (state / "tasks").mkdir(parents=True)
            (state / "plans/p.json").write_text(json.dumps({"plan_id": "p", "status": "approved"}))
            (state / "tasks/source.json").write_text(json.dumps({
                "task_id": "source", "task_status": "done", "state": "done",
                "merge_waiting": False, "pr_outcome": "closed_unmerged",
            }))
            (state / "tasks/next.json").write_text(json.dumps({
                "task_id": "next", "plan_id": "p", "pipeline_managed": True,
                "task_status": "ready", "state": "idle", "depends_on": ["source"],
            }))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["assign-ready", "--workspace", tmp, "--agent", "codex"]), 0)
            self.assertEqual(json.loads(output.getvalue())["waiting"], [{
                "task_id": "next", "reason": "dependency_closed_unmerged", "depends_on": ["source"],
            }])

    def test_assign_ready_holds_at_merge_waiting_pr_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            (state / "plans").mkdir(parents=True)
            task_dir = Path(tmp) / ".agent-workflow/state/tasks"
            task_dir.mkdir(parents=True)
            (state / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            for pr in range(1, 31):
                (task_dir / f"waiting-{pr}.json").write_text(json.dumps({
                    "task_id": f"waiting-{pr}", "merge_waiting": True,
                    "repo": "owner/repo", "pr": pr,
                }))
            (task_dir / "next.json").write_text(json.dumps({
                "task_id": "next", "task_status": "ready", "state": "idle",
                "plan_id": "plan", "pipeline_managed": True, "depends_on": [],
            }))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["assign-ready", "--workspace", tmp, "--agent", "codex"]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["assigned"], [])
            self.assertEqual(result["waiting"], [{
                "task_id": "next", "reason": "merge_waiting_cap", "count": 30, "limit": 30,
            }])

    def test_assign_ready_at_cap_still_allows_review_followup(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            (state / "plans").mkdir(parents=True)
            tasks = state / "tasks"
            tasks.mkdir(parents=True)
            (state / "plans/p.json").write_text(json.dumps({"plan_id": "p", "status": "approved"}))
            for pr in range(1, 31):
                (tasks / f"waiting-{pr}.json").write_text(json.dumps({
                    "task_id": f"waiting-{pr}", "merge_waiting": True, "repo": "owner/repo", "pr": pr,
                }))
            for task_id, extra in (("normal", {}), ("fix-review", {"review_followup": {"pr": 1, "head": "a" * 40}})):
                (tasks / f"{task_id}.json").write_text(json.dumps({
                    "task_id": task_id, "plan_id": "p", "pipeline_managed": True,
                    "task_status": "ready", "state": "idle", "depends_on": [], **extra,
                }))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["assign-ready", "--workspace", tmp, "--agent", "codex"]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["assigned"], [{"task_id": "fix-review", "agent": "codex"}])
            self.assertEqual(result["waiting"][0]["task_id"], "normal")

    def test_advance_clears_merge_waiting_when_pr_closed_without_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            task_path = Path(tmp) / ".agent-workflow/state/tasks/closed.json"
            task_path.parent.mkdir(parents=True)
            task_path.write_text(json.dumps({
                "task_id": "closed", "repo": "owner/repo", "pr": 42,
                "phase": "done", "state": "done", "task_status": "done",
                "merge_waiting": True,
            }))
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "closed", "closed_at": "2026-12-19T00:00:00Z",
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            result = json.loads(output.getvalue())
            task = json.loads(task_path.read_text())
            self.assertEqual(result["closed"], [{"task_id": "closed", "pr": 42, "pr_outcome": "closed_unmerged"}])
            self.assertFalse(task["merge_waiting"])
            self.assertEqual(task["pr_outcome"], "closed_unmerged")
            self.assertEqual(count_merge_waiting_prs([task]), 0)

    def test_advance_waits_for_followup_before_releasing_changes_requested_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "source",
                "--repo", "owner/repo", "--pr", "42", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            task_path = Path(tmp) / ".agent-workflow/state/tasks/source.json"
            task = json.loads(task_path.read_text())
            task["review"] = {"status": "changes_requested", "head_sha": "a" * 40,
                              "pr_state": "OPEN", "missing_reviewers": []}
            task_path.write_text(json.dumps(task))
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "open", "head": {"sha": "a" * 40},
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            self.assertEqual(json.loads(output.getvalue())["released"], [])
            self.assertEqual(json.loads(task_path.read_text())["task_status"], "ready_for_review")

            followup_path = task_path.parent / "followup.json"
            followup_path.write_text(json.dumps({
                "task_id": "followup", "repo": "owner/repo",
                "review_followup": {"pr": 42, "head": "a" * 40},
            }))
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            self.assertEqual(json.loads(output.getvalue())["released"][0]["review_status"], "changes_requested")

    def test_advance_does_not_release_stale_head_or_incomplete_review(self):
        for review in (
            {"status": "approved", "head_sha": "b" * 40, "pr_state": "OPEN", "missing_reviewers": []},
            {"status": "approved", "head_sha": "a" * 40, "pr_state": "OPEN", "missing_reviewers": ["deepseek"]},
        ):
            with self.subTest(review=review), tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(main([
                    "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "source",
                    "--repo", "owner/repo", "--pr", "42", "--phase", "code_human_review",
                    "--state", "waiting_user", "--task-status", "ready_for_review",
                ]), 0)
                task_path = Path(tmp) / ".agent-workflow/state/tasks/source.json"
                task = json.loads(task_path.read_text())
                task["review"] = review
                task_path.write_text(json.dumps(task))
                response = SimpleNamespace(returncode=0, stdout=json.dumps({
                    "state": "open", "head": {"sha": "a" * 40},
                }), stderr="")
                output = io.StringIO()
                with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                    self.assertEqual(main(["advance", "--workspace", tmp]), 0)
                self.assertEqual(json.loads(output.getvalue())["released"], [])
                self.assertEqual(json.loads(task_path.read_text())["task_status"], "ready_for_review")

    def test_advance_merge_of_previously_released_task_is_not_a_missing_agent_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            task_path = Path(tmp) / ".agent-workflow/state/tasks/task.json"
            task_path.parent.mkdir(parents=True)
            task_path.write_text(json.dumps({
                "task_id": "task", "repo": "owner/repo", "pr": 42, "agent": "codex",
                "phase": "done", "state": "done", "task_status": "done", "merge_waiting": True,
            }))
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "closed", "merged_at": "2026-12-19T00:00:00Z",
                "merge_commit_sha": "abc",
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["warnings"], [])
            task = json.loads(task_path.read_text())
            self.assertFalse(task["merge_waiting"])
            checkpoint = json.loads((Path(tmp) / ".agent-workflow/state/checkpoints/task.json").read_text())
            self.assertEqual(checkpoint["task_status"], "done")
            self.assertEqual(checkpoint["merge_commit"], "abc")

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
                "state": "open", "head": {"sha": "a" * 40},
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

    def test_assign_ready_gives_work_to_the_least_recently_used_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["plan-create", "--workspace", tmp, "--plan-id", "plan-1", "--title", "Plan", "--requirement", "R"]), 0)
            self.assertEqual(main(["task-create", "--workspace", tmp, "--task-id", "task-a", "--plan-id", "plan-1",
                                   "--summary", "a", "--goal", "goal"]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)
            agents = Path(tmp) / ".agent-workflow/state/agents"
            agents.mkdir(parents=True, exist_ok=True)
            (agents / "codex.json").write_text(json.dumps({"agent": "codex", "active_task_ids": [], "updated_at": "2026-12-30T10:00:00+00:00"}))
            (agents / "claude.json").write_text(json.dumps({"agent": "claude", "active_task_ids": [], "updated_at": "2026-12-29T10:00:00+00:00"}))
            self.assertEqual(main(["assign-ready", "--workspace", tmp, "--plan-id", "plan-1", "--agent", "codex", "--agent", "claude"]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-a.json").read_text())
            self.assertEqual(task["agent"], "claude")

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
                "state": "closed", "merged_at": "2026-11-29T00:00:00Z",
                "merge_commit_sha": "abc",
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
                "state": "closed", "merged_at": "2026-11-29T00:00:00Z",
                "merge_commit_sha": "abc",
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
            merged = json.loads((Path(tmp) / ".agent-workflow/state/tasks/merged-task.json").read_text())
            self.assertEqual(main(["end", "--workspace", tmp, "--agent", "codex", "--task-id", "merged-task",
                                   "--assignment-id", merged["assignment_id"]]), 0)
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
                "state": "closed", "merged_at": "2026-11-29T00:00:00Z",
                "merge_commit_sha": "abc",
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
                "state": "closed", "merged_at": "2026-11-29T00:00:00Z", "merge_commit_sha": "abc",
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
            task_a = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-a.json").read_text())
            self.assertEqual(main([
                "update", "--workspace", tmp, "--task-id", "task-a", "--agent", "codex",
                "--assignment-id", task_a["assignment_id"],
                "--repo", "owner/repo", "--pr", "42", "--phase", "code_human_review",
                "--state", "waiting_user", "--task-status", "ready_for_review",
            ]), 0)
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "closed", "merged_at": "2026-11-29T00:00:00Z", "merge_commit_sha": "abc",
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
                {"number": 42, "head": {"ref": "feat/task-1", "repo": {"full_name": "owner/repo",
                 "owner": {"login": "owner"}}}, "base": {"repo": {"full_name": "owner/repo"}},
                 "created_at": "9999-11-29T00:00:00Z", "state": "open"},
            ]), stderr="")
            view_response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "closed", "merged_at": "2026-11-29T00:00:00Z",
                "merge_commit_sha": "abc", "head": {"sha": "def"},
            }), stderr="")
            with patch("agent_workflow.status.subprocess.run", side_effect=[list_response, view_response]) as run:
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)
            self.assertEqual(run.call_args_list[0].args[0][1], "api")
            self.assertIn("pulls?state=all&head=owner:feat%2Ftask-1", run.call_args_list[0].args[0][2])
            self.assertEqual(run.call_args_list[1].args[0], ["gh", "api", "repos/owner/repo/pulls/42"])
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
                {"number": 42, "head": {"ref": "feat/task-1", "repo": {"full_name": "fork/repo",
                 "owner": {"login": "fork-owner"}}}, "base": {"repo": {"full_name": "owner/repo"}},
                 "created_at": "9999-01-01T00:00:00Z", "state": "open"},
                {"number": 43, "head": {"ref": "feat/task-1", "repo": {"full_name": "owner/repo",
                 "owner": {"login": "owner"}}}, "base": {"repo": {"full_name": "owner/repo"}},
                 "created_at": "9999-01-01T00:00:00Z", "state": "closed"},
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
                {"number": 41, "head": {"ref": "feat/task-1", "repo": {"full_name": "owner/repo",
                 "owner": {"login": "owner"}}}, "base": {"repo": {"full_name": "owner/repo"}},
                 "created_at": "2000-01-01T00:00:00Z", "state": "closed",
                 "merged_at": "2000-01-02T00:00:00Z"},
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
            source_a = json.loads((Path(tmp) / ".agent-workflow/state/tasks/source-a.json").read_text())
            source_b = json.loads((Path(tmp) / ".agent-workflow/state/tasks/source-b.json").read_text())
            self.assertEqual(main([
                "update", "--workspace", tmp, "--task-id", "source-a", "--agent", "codex",
                "--assignment-id", source_a["assignment_id"],
                "--repo-dir", "repo-a", "--branch", "feat/a",
            ]), 0)
            self.assertEqual(main([
                "update", "--workspace", tmp, "--task-id", "source-b", "--agent", "claude",
                "--assignment-id", source_b["assignment_id"],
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
