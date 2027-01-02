import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.context import available_images, resolve_context
from agent_workflow.monitor_data import format_task_lines
from agent_workflow.status import _workflow_stage, append_pipeline_event, atomic_write, auto_approve_and_assign_plan, latest_review, main, reject_secret, sweep_stale


class StatusTests(unittest.TestCase):
    def test_env_state_root_of_another_workspace_is_refused(self):
        with tempfile.TemporaryDirectory() as owner, tempfile.TemporaryDirectory() as other:
            env = {"AGENT_WORKFLOW_WORKSPACE": owner, "AGENT_WORKFLOW_STATE_ROOT": f"{owner}/.agent-workflow/state"}
            with patch.dict(os.environ, env):
                # another project: stop, write nothing
                self.assertEqual(main(["plan-create", "--workspace", other, "--plan-id", "plan-1",
                                       "--title", "T", "--requirement", "R"]), 2)
                self.assertFalse(Path(owner, ".agent-workflow/state/plans/plan-1.json").exists())
                # a repo inside the session workspace still uses the session state
                Path(owner, "repo").mkdir()
                self.assertEqual(main(["plan-create", "--workspace", f"{owner}/repo", "--plan-id", "plan-1",
                                       "--title", "T", "--requirement", "R"]), 0)
                self.assertTrue(Path(owner, ".agent-workflow/state/plans/plan-1.json").exists())
                # an explicit --state-root is the user's choice
                self.assertEqual(main(["plan-create", "--workspace", other, "--state-root", f"{other}/s",
                                       "--plan-id", "plan-2", "--title", "T", "--requirement", "R"]), 0)

    def test_summary_markdown_prints_readable_plan_without_json_wrapper(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch("agent_workflow.workflow_summary.render_workflow_summary",
                   return_value={"markdown": "# Plan\n\nReview the design."}), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["summary", "-w", tmp, "-p", "plan-one", "-m"]), 0)
        self.assertEqual(output.getvalue(), "# Plan\n\nReview the design.\n")

    def test_summary_markdown_supports_plan_without_linked_requirement(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            (state / "plans").mkdir(parents=True)
            (state / "plans/plan-one.json").write_text(json.dumps({
                "plan_id": "plan-one", "status": "draft", "title": "Ad hoc plan",
                "requirement": "Fix the monitor", "task_ids": [],
            }))
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["summary", "-w", tmp, "-s", str(state), "-p", "plan-one", "-m"]), 0)
        self.assertIn("requirement: 未連携", output.getvalue())
        self.assertIn("Fix the monitor", output.getvalue())

    def _auto_plan_fixture(self, workspace: Path, risk: str = "low"):
        root = workspace / ".agent-workflow/state"
        for directory in ("plans", "requirements", "tasks", "agents"):
            (root / directory).mkdir(parents=True, exist_ok=True)
        product = workspace / "product"
        product.mkdir(exist_ok=True)
        docs_worktree = workspace / "product-workflow-plan-1"
        manifest = docs_worktree / "docs/workflows/plan-1/workflow.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({
            "docs_pr": {"number": 17, "url": "https://github.com/owner/repo/pull/17"},
        }))
        head = "a" * 40
        (root / "requirements/req-1.json").write_text(json.dumps({
            "requirement_id": "req-1", "status": "clarified", "confirmation_status": "confirmed",
            "risk_level": risk, "open_questions": [],
        }))
        plan_path = root / "plans/plan-1.json"
        plan_path.write_text(json.dumps({
            "plan_id": "plan-1", "requirement_id": "req-1", "status": "draft",
            "workflow_contract": "v1", "repo": "owner/repo", "repo_dir": str(product),
            "risk_level": risk, "task_ids": ["task-1"],
            "ai_review": {
                "status": "approved", "head_sha": head, "reviewed_head": head,
                "expected_reviewers": ["claude", "deepseek"], "missing_reviewers": [],
                "pr_state": "OPEN", "critic_findings": [], "verifier_findings": [],
            },
        }))
        (root / "tasks/task-1.json").write_text(json.dumps({
            "task_id": "task-1", "plan_id": "plan-1", "pipeline_managed": True,
            "agent": None, "state": "idle", "task_status": "ready", "depends_on": [],
            "repo": "owner/repo", "repo_dir": str(product), "branch": "feature/task-1",
        }))
        (workspace / "workflow.yaml").write_text(
            "auto_plan_to_assign: true\nmax_plan_review_rounds: 2\n", encoding="utf-8",
        )
        return root, plan_path, head

    def _comment_review_sync(self, *, risk="low", auto=True, reviews=None, disabled=False, missing=None,
                             blocked_before=False, pr_state="OPEN"):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, head = self._auto_plan_fixture(workspace, risk=risk)
            if not auto:
                (workspace / "workflow.yaml").write_text("auto_plan_to_assign: false\n", encoding="utf-8")
            if disabled:
                (root / "automation.disabled").touch()
            if blocked_before:
                plan = json.loads(plan_path.read_text())
                plan["workflow_automation"] = {"blocked": {
                    "reason": "cross-review status requires human follow-up: reviewed", "source": "plan_review",
                    "head_sha": head, "no_docs_pr": False, "retryable": False, "blocked_at": "2026-12-30T00:00:00+00:00"}}
                plan_path.write_text(json.dumps(plan))
            manifest = workspace / "product-workflow-plan-1/docs/workflows/plan-1/workflow.json"
            manifest.write_text(json.dumps({"docs_pr": {"number": 17}}))
            review = {
                "github_repo": "owner/repo", "number": 17, "head_sha": head,
                "status": "reviewed", "pr_state": pr_state, "expected_reviewers": ["claude", "deepseek"],
                "missing_reviewers": missing or [], "reviews": reviews or {
                    "claude": {"verdict": "COMMENT", "sev": {"低": 1}, "report": "reports/claude.md"},
                    "deepseek": {"verdict": "APPROVE", "sev": {}, "report": "reports/deepseek.md"},
                },
            }
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout=json.dumps(review), stderr="")), contextlib.redirect_stdout(output):
                self.assertEqual(main([
                    "workflow-review-sync", "--workspace", str(workspace), "--state-root", str(root),
                    "--plan-id", "plan-1",
                ]), 0)
            plan = json.loads(plan_path.read_text())
            if plan["ai_review"]["status"] == "approved":
                # review #264: an S3 approval must not keep a human plan_review block
                self.assertNotIn("blocked", plan.get("workflow_automation", {}))
            return json.loads(output.getvalue())["review"]["status"]

    def test_s3_non_blocking_comment_counts_as_approved_only_under_automatic_approval(self):
        # 2026-12-30 S3: low/medium risk + auto_plan_to_assign + APPROVE/COMMENT without blocking findings
        self.assertEqual(self._comment_review_sync(), "approved")
        self.assertEqual(self._comment_review_sync(risk="medium"), "approved")
        self.assertEqual(self._comment_review_sync(blocked_before=True), "approved")
        # everything else stays with a person
        self.assertEqual(self._comment_review_sync(auto=False), "needs_human")
        self.assertEqual(self._comment_review_sync(risk="high"), "needs_human")
        self.assertEqual(self._comment_review_sync(disabled=True), "needs_human")
        for bad in ({"verdict": "COMMENT", "sev": {}, "secrets": True},
                    {"verdict": "COMMENT", "sev": {}, "tests_failed": True},
                    {"verdict": "COMMENT", "sev": {"中": 1}},
                    {"verdict": "APPROVE", "sev": {"高": 1}},
                    {"verdict": "MAYBE", "sev": {}}):
            with self.subTest(report=bad):
                self.assertEqual(self._comment_review_sync(reviews={
                    "claude": bad, "deepseek": {"verdict": "COMMENT", "sev": {}}}), "needs_human")
        self.assertEqual(self._comment_review_sync(reviews={"claude": {"verdict": "COMMENT", "sev": {}}}), "needs_human")
        self.assertEqual(self._comment_review_sync(pr_state="MERGED"), "needs_human")

    def test_workflow_review_sync_accepts_clean_reviewed_state_without_approving_plan(self):
        # high risk: a clean COMMENT review still waits for a person (S3 does not apply)
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, head = self._auto_plan_fixture(workspace, risk="high")
            manifest = workspace / "product-workflow-plan-1/docs/workflows/plan-1/workflow.json"
            manifest.write_text(json.dumps({"docs_pr": {"number": 17}}))
            review = {
                "github_repo": "owner/repo", "number": 17, "head_sha": head,
                "status": "reviewed", "pr_state": "OPEN", "expected_reviewers": ["claude", "deepseek"],
                "missing_reviewers": [], "reviews": {
                    "claude": {"verdict": "COMMENT", "sev": {"低": 1}, "report": "reports/claude.md"},
                    "deepseek": {"verdict": "COMMENT", "sev": {"低": 0}, "report": "reports/deepseek.md"},
                },
            }
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout=json.dumps(review), stderr="")), contextlib.redirect_stdout(output):
                self.assertEqual(main([
                    "workflow-review-sync", "--workspace", str(workspace), "--state-root", str(root),
                    "--plan-id", "plan-1",
                ]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["review"]["status"], "needs_human")
            self.assertEqual(result["review"]["cross_review_status"], "reviewed")
            self.assertEqual(result["review"]["reviewed_head"], head)
            self.assertTrue(result["review"]["critic_findings"])
            self.assertEqual(_workflow_stage(json.loads(plan_path.read_text()), []),
                             ("plan_human_review", "blockingなしCOMMENTを確認後、planを人が承認"))
            updated = json.loads(plan_path.read_text())
            self.assertEqual(updated["status"], "draft")
            self.assertEqual(updated["workflow_automation"]["blocked"]["source"], "plan_review")

            def sync_plan_review(command, **_kwargs):
                if any("workflow-review-sync" in str(part) for part in command):
                    plan = json.loads(plan_path.read_text())
                    return SimpleNamespace(returncode=0, stdout=json.dumps({
                        "plan_id": "plan-1", "review": plan["ai_review"],
                    }), stderr="")
                self.fail(f"unexpected workflow advancement subprocess: {command}")

            with patch("agent_workflow.status.subprocess.run", side_effect=sync_plan_review), contextlib.redirect_stdout(output := io.StringIO()):
                self.assertEqual(main([
                    "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                ]), 0)
            self.assertEqual(json.loads(output.getvalue())["workflows"][0]["state"], "needs_human")
            self.assertEqual(json.loads(plan_path.read_text())["status"], "draft")

    def test_workflow_review_sync_resolves_review_blocks_after_current_head_approval(self):
        for block, resolved in (
            ({"reason": "cross-review reached its round limit"}, True),
            ({"reason": "docs PR merged before cross-review was fully approved"}, True),
            ({"reason": "max_plan_review_rounds reached (2)"}, True),
            ({"reason": "Review stopped", "source": "plan_review"}, True),
            ({"reason": "target repository worktree is dirty"}, False),
            ({"reason": "cross-review reached its round limit", "no_docs_pr": True}, False),
        ):
            with self.subTest(block=block), tempfile.TemporaryDirectory() as tmp:
                workspace = Path(tmp)
                root, plan_path, old_head = self._auto_plan_fixture(workspace)
                current_head = "b" * 40
                plan = json.loads(plan_path.read_text())
                plan["ai_review"]["status"] = "needs_human"
                blocked = {"head_sha": current_head, "no_docs_pr": False, "retryable": False, **block}
                plan["workflow_automation"] = {"blocked": blocked}
                plan_path.write_text(json.dumps(plan))
                review = {"github_repo": "owner/repo", "number": 17, "head_sha": current_head,
                          "status": "approved", "pr_state": "MERGED",
                          "expected_reviewers": ["claude", "deepseek"], "missing_reviewers": [],
                          "reviews": {"claude": {"verdict": "APPROVE"}, "deepseek": {"verdict": "APPROVE"}}}
                with patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                        returncode=0, stdout=json.dumps(review), stderr="")), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["workflow-review-sync", "--workspace", str(workspace),
                                           "--state-root", str(root), "--plan-id", "plan-1"]), 0)
                updated = json.loads(plan_path.read_text())
                self.assertEqual(updated["ai_review"]["status"], "approved" if resolved else "needs_human")
                self.assertEqual(updated["ai_review"]["reviewed_head"], current_head if resolved else old_head)
                self.assertEqual(updated["workflow_automation"].get("blocked"), None if resolved else blocked)

    def test_workflow_review_sync_updates_missing_reviewers_for_same_head_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, head = self._auto_plan_fixture(workspace)
            plan = json.loads(plan_path.read_text())
            plan["ai_review"].update({"status": "needs_human", "pr_state": "MERGED",
                                      "missing_reviewers": ["codex"]})
            plan["workflow_automation"] = {"blocked": {
                "source": "plan_review", "head_sha": head, "reason": "docs PR merged before review completion",
                "no_docs_pr": False, "retryable": False,
            }}
            plan_path.write_text(json.dumps(plan))
            review = {
                "github_repo": "owner/repo", "number": 17, "head_sha": head,
                "status": "reviewed", "pr_state": "MERGED", "expected_reviewers": ["claude", "codex"],
                "missing_reviewers": [], "reviews": {
                    "claude": {"verdict": "APPROVE", "report": "reports/claude.md"},
                    "codex": {"verdict": "COMMENT", "sev": {"低": 1}, "report": "reports/codex.md"},
                },
            }
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout=json.dumps(review), stderr="")), contextlib.redirect_stdout(output):
                self.assertEqual(main([
                    "workflow-review-sync", "--workspace", str(workspace), "--state-root", str(root),
                    "--plan-id", "plan-1",
                ]), 0)
            updated = json.loads(plan_path.read_text())
            self.assertEqual(updated["ai_review"]["cross_review_status"], "reviewed")
            self.assertEqual(updated["ai_review"]["missing_reviewers"], [])
            self.assertEqual(updated["ai_review"]["reviewed_head"], head)
            self.assertEqual(updated["workflow_automation"]["blocked"]["source"], "plan_review")
            self.assertFalse(updated["workflow_automation"]["blocked"]["retryable"])
            stable_content = plan_path.read_text()
            with patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout=json.dumps(review), stderr="")), \
                    patch("agent_workflow.status.now", side_effect=[
                        "2026-12-29T08:00:01+00:00", "2026-12-29T08:00:02+00:00", "2026-12-29T08:00:03+00:00",
                    ]), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "workflow-review-sync", "--workspace", str(workspace), "--state-root", str(root),
                    "--plan-id", "plan-1",
                ]), 0)
            self.assertEqual(plan_path.read_text(), stable_content)

    def test_task_transition_events_are_private_and_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = workspace / ".agent-workflow/state"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "begin", "--workspace", str(workspace), "--state-root", str(root),
                    "--agent", "codex", "--task-id", "task-1", "--phase", "coding",
                    "--goal", "Build the feature",
                ]), 0)
                self.assertEqual(main([
                    "pipeline-events", "--workspace", str(workspace), "--state-root", str(root), "--limit", "10",
                ]), 0)
            path = root / "pipeline/events.jsonl"
            self.assertTrue(path.is_file())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            event = json.loads(path.read_text().splitlines()[0])
            self.assertEqual(event["action"], "task_started")
            self.assertEqual(event["task_id"], "task-1")
            self.assertNotIn("goal", event)

    def test_pipeline_events_reject_unsafe_ids_and_secret_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            self.assertIsNone(append_pipeline_event(root, {"stage": "interview", "action": "answer", "actor": "../escape"}))
            self.assertIsNone(append_pipeline_event(root, {"stage": "interview", "action": "answer", "reason": "sk-" + "a" * 24}))
            self.assertFalse((root / "pipeline/events.jsonl").exists())

    def test_pipeline_events_reader_rejects_symlinked_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            outside = Path(tmp) / "outside"
            workspace.mkdir()
            outside.mkdir()
            (outside / "events.jsonl").write_text('{"schema_version":1,"action":"outside"}\n')
            root = workspace / ".agent-workflow/state"
            root.mkdir(parents=True)
            (root / "pipeline").symlink_to(outside, target_is_directory=True)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["pipeline-events", "--workspace", str(workspace), "--state-root", str(root)]), 0)
            self.assertEqual(json.loads(output.getvalue())["events"], [])

    def test_auto_plan_gate_approves_open_reviewed_docs_pr_and_waits_for_idle_pane(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, head = self._auto_plan_fixture(workspace)
            (workspace / "workflow.yaml").write_text("auto_plan_to_assign: false\nmax_plan_review_rounds: 2\n")
            override = workspace / "workflow-override.yaml"
            override.write_text("auto_plan_to_assign: true\nmax_plan_review_rounds: 2\n")
            pr_url = "https://github.com/owner/repo/pull/17"

            def run(command, **_kwargs):
                if any("workflow-review-sync" in str(part) for part in command):
                    plan = json.loads(plan_path.read_text())
                    return SimpleNamespace(returncode=0, stdout=json.dumps({
                        "plan_id": "plan-1", "review": plan["ai_review"],
                    }), stderr="")
                if command[0] == "git":
                    return SimpleNamespace(returncode=0, stdout="https://github.com/owner/repo.git\n", stderr="")
                if command[0] == "gh" or command[0].endswith("/gh"):
                    return SimpleNamespace(returncode=0, stdout=json.dumps({
                        "html_url": pr_url, "state": "open", "head": {"sha": head},
                    }), stderr="")
                self.fail(f"unexpected subprocess: {command}")

            with patch.dict(os.environ, {"AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS": "codex", "AGENT_WORKFLOW_CONFIG": str(override)}), \
                 patch("agent_workflow.status.subprocess.run", side_effect=run), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main([
                    "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                ]), 0)
            result = json.loads(output.getvalue())["workflows"][0]
            self.assertEqual(result["state"], "approved")
            self.assertEqual(result["auto_assign"], {"state": "waiting_for_idle_pane", "agents": ["codex"]})
            self.assertEqual(json.loads(plan_path.read_text())["status"], "approved")
            task = json.loads((root / "tasks/task-1.json").read_text())
            self.assertIsNone(task.get("agent"))
            events = [json.loads(line) for line in (root / "pipeline/events.jsonl").read_text().splitlines()]
            self.assertEqual([event["action"] for event in events], ["plan_approved"])

    def test_auto_plan_gate_stops_high_risk_for_human_without_approving(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace, risk="high")
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = auto_approve_and_assign_plan(workspace, root, plan_path, "plan-1")
            self.assertEqual(result["state"], "needs_human")
            plan = json.loads(plan_path.read_text())
            self.assertEqual(plan["status"], "draft")
            self.assertEqual(plan["ai_review"]["status"], "needs_human")
            self.assertFalse(plan["workflow_automation"]["blocked"]["retryable"])

    def test_auto_plan_gate_uses_highest_plan_or_requirement_risk(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace, risk="low")
            requirement_path = root / "requirements/req-1.json"
            requirement = json.loads(requirement_path.read_text())
            requirement["risk_level"] = "high"
            requirement_path.write_text(json.dumps(requirement))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = auto_approve_and_assign_plan(workspace, root, plan_path, "plan-1")
            self.assertEqual(result["state"], "needs_human")
            self.assertEqual(json.loads(plan_path.read_text())["status"], "draft")

    def test_auto_plan_gate_treats_missing_requirement_risk_as_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace, risk="medium")
            requirement_path = root / "requirements/req-1.json"
            requirement = json.loads(requirement_path.read_text())
            requirement.pop("risk_level")
            requirement_path.write_text(json.dumps(requirement))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = auto_approve_and_assign_plan(workspace, root, plan_path, "plan-1")
            self.assertEqual(result["state"], "needs_human")
            self.assertIn("unknown", json.loads(plan_path.read_text())["ai_review"]["critic_findings"][-1])

    def test_auto_plan_gate_stops_for_stale_plan_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace)
            (root / "tasks/plan-work-review-plan-1.json").write_text(json.dumps({
                "task_id": "plan-work-review-plan-1", "plan_id": "plan-1", "plan_work": True,
                "state": "stale", "task_status": "in_progress", "agent": "codex",
            }))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = auto_approve_and_assign_plan(workspace, root, plan_path, "plan-1")
            self.assertEqual(result["state"], "needs_human")
            self.assertEqual(json.loads(plan_path.read_text())["status"], "draft")

    def test_auto_plan_gate_stops_when_auto_assignment_is_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace)
            (workspace / "workflow.yaml").write_text(
                "auto_plan_to_assign: true\nauto_assign: false\nmax_plan_review_rounds: 2\n", encoding="utf-8",
            )
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}):
                result = auto_approve_and_assign_plan(workspace, root, plan_path, "plan-1")
            self.assertEqual(result["state"], "needs_human")
            self.assertEqual(json.loads(plan_path.read_text())["status"], "draft")

    def test_auto_plan_gate_rejects_docs_pr_head_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace)

            def run(command, **_kwargs):
                if command[0] == "git":
                    return SimpleNamespace(returncode=0, stdout="https://github.com/owner/repo.git\n", stderr="")
                if command[0] == "gh" or command[0].endswith("/gh"):
                    return SimpleNamespace(returncode=0, stdout=json.dumps({
                        "url": "https://github.com/owner/repo/pull/17", "state": "OPEN", "headRefOid": "b" * 40,
                    }), stderr="")
                self.fail(f"unexpected subprocess: {command}")

            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml"),
                                         "AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS": "codex"}), \
                 patch("agent_workflow.status.subprocess.run", side_effect=run), contextlib.redirect_stdout(io.StringIO()):
                result = auto_approve_and_assign_plan(workspace, root, plan_path, "plan-1")
            self.assertEqual(result["state"], "needs_human")
            self.assertEqual(json.loads(plan_path.read_text())["status"], "draft")

    def test_auto_plan_gate_rejects_missing_cross_reviewers(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace)
            plan = json.loads(plan_path.read_text())
            plan["ai_review"]["missing_reviewers"] = ["deepseek"]
            plan_path.write_text(json.dumps(plan))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}):
                result = auto_approve_and_assign_plan(workspace, root, plan_path, "plan-1")
            self.assertEqual(result["state"], "needs_human")
            self.assertEqual(json.loads(plan_path.read_text())["status"], "draft")

    def test_concurrent_plan_approval_does_not_bypass_assignment_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace)

            def approve_then_race(*_args, **_kwargs):
                plan = json.loads(plan_path.read_text())
                plan["status"] = "approved"
                plan_path.write_text(json.dumps(plan))
                raise ValueError("plan plan-1 is not draft: approved")

            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), \
                 patch("agent_workflow.orchestrator_queue.resolve_auto_assign_agents", return_value=["codex"]), \
                 patch("agent_workflow.status.command_plan_approve", side_effect=approve_then_race):
                result = auto_approve_and_assign_plan(workspace, root, plan_path, "plan-1")
            self.assertEqual(result["state"], "approved_waiting")
            self.assertIsNone(json.loads((root / "tasks/task-1.json").read_text())["agent"])

    def test_auto_plan_approval_remains_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace)
            (workspace / "workflow.yaml").write_text(
                "auto_plan_to_assign: false\nmax_plan_review_rounds: 2\n", encoding="utf-8",
            )
            synced = {"plan_id": "plan-1", "review": json.loads(plan_path.read_text())["ai_review"]}
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), \
                 patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout=json.dumps(synced), stderr="")), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                ]), 0)
            self.assertEqual(json.loads(plan_path.read_text())["status"], "draft")

    def test_plan_review_round_cap_stops_before_reassigning_review_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace)
            plan = json.loads(plan_path.read_text())
            plan["ai_review"].update({
                "status": "changes_requested", "history": [{"status": "changes_requested"}],
                "critic_findings": ["still needs work"],
            })
            plan_path.write_text(json.dumps(plan))
            (root / "requirements/req-1.json").write_text(json.dumps({
                "requirement_id": "req-1", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (root / "agents/codex.json").write_text(json.dumps({"agent": "codex", "active_task_ids": []}))
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["assign-plan-work", "--workspace", str(workspace), "--state-root", str(root), "--agent", "codex"]), 0)
            updated = json.loads(plan_path.read_text())
            self.assertEqual(updated["ai_review"]["status"], "needs_human")
            self.assertTrue(updated["workflow_automation"]["blocked"]["retryable"])
            self.assertEqual(updated["workflow_automation"]["blocked"]["source"], "plan_review")
            self.assertEqual(list((root / "tasks").glob("plan-work-review-*.json")), [])

    def test_pipeline_round_cap_blocks_review_head_until_human_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace)
            plan = json.loads(plan_path.read_text())
            plan["ai_review"].update({
                "status": "changes_requested", "history": [{"status": "changes_requested"}],
                "critic_findings": ["still needs work"],
            })
            plan_path.write_text(json.dumps(plan))
            sync_payload = {"plan_id": "plan-1", "review": plan["ai_review"]}
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), \
                 patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout=json.dumps(sync_payload), stderr="")), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main([
                    "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                ]), 0)
            result = json.loads(output.getvalue())["workflows"][0]
            self.assertEqual(result["state"], "needs_human")
            updated = json.loads(plan_path.read_text())
            self.assertFalse(updated["workflow_automation"]["blocked"]["no_docs_pr"])
            self.assertTrue(updated["workflow_automation"]["blocked"]["retryable"])
            self.assertEqual(updated["workflow_automation"]["blocked"]["source"], "plan_review")
            self.assertEqual(updated["ai_review"]["status"], "needs_human")

    def test_increased_review_limit_and_retry_reassigns_plan_review_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root, plan_path, _head = self._auto_plan_fixture(workspace)
            plan = json.loads(plan_path.read_text())
            review = {**plan["ai_review"], "status": "changes_requested",
                      "history": [{"status": "changes_requested"}],
                      "critic_findings": ["still needs work"]}
            plan["ai_review"] = review
            plan_path.write_text(json.dumps(plan))
            (root / "requirements/req-1.json").write_text(json.dumps({
                "requirement_id": "req-1", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [], "risk_level": "low",
            }))
            (root / "agents/codex.json").write_text(json.dumps({"agent": "codex", "active_task_ids": []}))

            def sync_review(*_args, **_kwargs):
                updated = json.loads(plan_path.read_text())
                updated["ai_review"] = review
                automation = updated.get("workflow_automation", {})
                automation.pop("blocked", None)
                updated["workflow_automation"] = automation
                plan_path.write_text(json.dumps(updated))
                return SimpleNamespace(returncode=0, stdout=json.dumps({"plan_id": "plan-1", "review": review}), stderr="")

            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), \
                 patch("agent_workflow.status.subprocess.run", side_effect=sync_review), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                ]), 0)
            capped = json.loads(plan_path.read_text())
            self.assertEqual(capped["ai_review"]["status"], "needs_human")
            self.assertTrue(capped["workflow_automation"]["blocked"]["retryable"])

            (workspace / "workflow.yaml").write_text(
                "auto_plan_to_assign: true\nmax_plan_review_rounds: 3\n", encoding="utf-8",
            )
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), \
                 patch("agent_workflow.status.subprocess.run", side_effect=sync_review), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                    "--retry", "--plan-id", "plan-1",
                ]), 0)
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(workspace / "workflow.yaml")}), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "assign-plan-work", "--workspace", str(workspace), "--state-root", str(root), "--agent", "codex",
                ]), 0)
            review_tasks = list((root / "tasks").glob("plan-work-review-*.json"))
            self.assertEqual(len(review_tasks), 1)
            self.assertEqual(json.loads(review_tasks[0].read_text())["agent"], "codex")

    def test_worker_delivery_is_recorded_for_pipeline_timeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = workspace / ".agent-workflow/state"
            notification = root / "notifications/codex/assignment-1.json"
            notification.parent.mkdir(parents=True)
            notification.write_text(json.dumps({
                "agent": "codex", "assignment_id": "assignment-1", "plan_id": "plan-1",
                "task_id": "task-1", "event": "task_assigned",
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "worker-delivered", "--workspace", str(workspace), "--state-root", str(root),
                    "--agent", "codex", "--assignment-id", "assignment-1", "--pane-id", "%2",
                ]), 0)
            events = [json.loads(line) for line in (root / "pipeline/events.jsonl").read_text().splitlines()]
            self.assertEqual(events[-1]["action"], "task_delivered")
            self.assertEqual(events[-1]["pane_id"], "%2")
            self.assertEqual(events[-1]["actor"], "codex")
            invalid_notification = root / "notifications/codex/assignment-2.json"
            invalid_notification.write_text(json.dumps({
                "agent": "codex", "assignment_id": "assignment-2", "plan_id": "plan-1",
                "task_id": "task-2", "event": "task_assigned",
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "worker-delivered", "--workspace", str(workspace), "--state-root", str(root),
                    "--agent", "codex", "--assignment-id", "assignment-2", "--pane-id", "not-a-pane",
                ]), 0)
            events = [json.loads(line) for line in (root / "pipeline/events.jsonl").read_text().splitlines()]
            self.assertNotIn("pane_id", events[-1])
            from agent_workflow.monitor_data import pipeline_event_lines
            rendered = pipeline_event_lines(root, 1)[0]
            self.assertIn("実装 task-2", rendered)
            self.assertIn("paneへ配送完了", rendered)

    def test_workflow_needs_human_stays_blocked_for_same_review_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = workspace / ".agent-workflow/state"
            product = workspace / "product"
            docs_worktree = workspace / "product-workflow-plan-1"
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir()
            (root / "tasks").mkdir()
            (root / "agents").mkdir()
            product.mkdir()
            manifest = docs_worktree / "docs/workflows/plan-1/workflow.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"docs_pr": {"number": 17, "url": "https://github.com/owner/repo/pull/17"}}))
            head = "a" * 40
            original_review_time = "2026-12-16T12:00:00+00:00"
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "requirement_id": "req-1", "status": "draft",
                "workflow_contract": "v1", "repo": "owner/repo", "repo_dir": str(product),
                "task_ids": ["implementation-task"],
                "ai_review": {"status": "needs_human", "head_sha": head, "reviewed_head": head,
                              "updated_at": original_review_time, "critic_findings": ["review task produced no update"]},
                "workflow_automation": {"blocked": {"head_sha": None, "no_docs_pr": False,
                                                    "reason": "review task produced no update"}},
            }))
            (root / "requirements/req-1.json").write_text(json.dumps({
                "requirement_id": "req-1", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (root / "tasks/implementation-task.json").write_text(json.dumps({
                "task_id": "implementation-task", "plan_id": "plan-1",
            }))
            cross_review = {
                "github_repo": "owner/repo", "number": 17, "head_sha": head, "pr_state": "OPEN",
                "status": "changes_requested", "expected_reviewers": ["claude", "deepseek"],
                "missing_reviewers": [], "reviews": {
                    "claude": {"verdict": "CHANGES_REQUESTED", "sev": {"高": 1}},
                    "deepseek": {"verdict": "APPROVE", "sev": {}},
                },
            }
            completed = SimpleNamespace(returncode=0, stdout=json.dumps(cross_review), stderr="")
            with patch("agent_workflow.status.subprocess.run", return_value=completed):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-review-sync", "--workspace", str(workspace), "--state-root", str(root),
                        "--plan-id", "plan-1",
                    ]), 0)
            plan = json.loads((root / "plans/plan-1.json").read_text())
            self.assertEqual(plan["ai_review"]["status"], "needs_human")
            self.assertEqual(plan["ai_review"]["updated_at"], original_review_time)
            self.assertIsNone(plan["workflow_automation"]["blocked"]["head_sha"])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "assign-plan-work", "--workspace", str(workspace), "--state-root", str(root), "--agent", "codex",
                ]), 0)
            self.assertFalse(list((root / "tasks").glob("plan-work-review-*.json")))
            plan["workflow_automation"]["blocked"]["head_sha"] = head
            (root / "plans/plan-1.json").write_text(json.dumps(plan))
            with patch("agent_workflow.status.subprocess.run", return_value=completed):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-review-sync", "--workspace", str(workspace), "--state-root", str(root),
                        "--plan-id", "plan-1",
                    ]), 0)
            unchanged = json.loads((root / "plans/plan-1.json").read_text())
            self.assertEqual(unchanged["ai_review"]["status"], "needs_human")
            self.assertEqual(unchanged["ai_review"]["updated_at"], original_review_time)
            new_head = "b" * 40
            changed_review = {**cross_review, "head_sha": new_head, "status": "pending",
                              "missing_reviewers": ["claude", "deepseek"], "reviews": {}}
            with patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout=json.dumps(changed_review), stderr="")):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-review-sync", "--workspace", str(workspace), "--state-root", str(root),
                        "--plan-id", "plan-1",
                    ]), 0)
            advanced = json.loads((root / "plans/plan-1.json").read_text())
            self.assertEqual(advanced["ai_review"]["status"], "pending")
            self.assertEqual(advanced["ai_review"]["head_sha"], new_head)
            self.assertNotIn("blocked", advanced["workflow_automation"])

    def test_pipeline_does_not_retry_docs_pr_until_block_is_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = workspace / ".agent-workflow/state"
            product = workspace / "product"
            for name in ("plans", "tasks"):
                (root / name).mkdir(parents=True)
            product.mkdir()
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "status": "draft", "workflow_contract": "v1",
                "repo": "owner/repo", "repo_dir": str(product), "task_ids": ["implementation-task"],
                "ai_review": {"status": "needs_human"},
                "workflow_automation": {"blocked": {"head_sha": None, "no_docs_pr": True, "reason": "push failed"}},
            }))
            (root / "tasks/implementation-task.json").write_text(json.dumps({
                "task_id": "implementation-task", "plan_id": "plan-1",
            }))
            (root / "tasks/plan-work-draft-plan-1.json").write_text(json.dumps({
                "task_id": "plan-work-draft-plan-1", "plan_id": "plan-1", "plan_work": True,
                "agent": "codex", "phase": "done", "state": "done", "task_status": "done",
            }))
            with patch("agent_workflow.status.subprocess.run") as run:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                    ]), 0)
                run.assert_not_called()

    def _plan_with_tasks_no_draft(self, workspace):
        root = workspace / ".agent-workflow/state"
        product = workspace / "product"
        for name in ("plans", "tasks"):
            (root / name).mkdir(parents=True)
        product.mkdir()
        (root / "plans/plan-split.json").write_text(json.dumps({
            "plan_id": "plan-split", "status": "draft", "workflow_contract": "v1",
            "repo": "owner/repo", "repo_dir": str(product), "task_ids": ["split-task"],
            "ai_review": {"status": "draft"}, "workflow_automation": {},
        }))
        (root / "tasks/split-task.json").write_text(json.dumps({
            "task_id": "split-task", "plan_id": "plan-split", "agent": None,
        }))
        return root

    def test_pipeline_opens_docs_pr_for_plan_that_already_has_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = self._plan_with_tasks_no_draft(workspace)
            ok = SimpleNamespace(returncode=0, stdout="{}", stderr="")
            with patch.dict(os.environ, {"CROSS_REVIEW_AGENT": "codex"}), \
                    patch("agent_workflow.status.subprocess.run", return_value=ok) as run:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                    ]), 0)
            commands = [call.args[0] for call in run.call_args_list]
            docs = [c for c in commands if c[0].endswith("agent-workflow-docs-pr")]
            self.assertEqual(len(docs), 1)
            self.assertIn("plan-split", docs[0])
            self.assertEqual(run.call_args_list[commands.index(docs[0])].kwargs["env"]["CROSS_REVIEW_AGENT"], "codex")

    def test_plan_with_tasks_and_no_known_author_needs_a_human(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = self._plan_with_tasks_no_draft(workspace)
            env = {k: v for k, v in os.environ.items() if k != "CROSS_REVIEW_AGENT"}
            with patch.dict(os.environ, env, clear=True), \
                    patch("agent_workflow.status.subprocess.run") as run:
                with contextlib.redirect_stdout(io.StringIO()):
                    main(["workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root)])
            docs = [c.args[0] for c in run.call_args_list if c.args and c.args[0][0].endswith("agent-workflow-docs-pr")]
            self.assertEqual(docs, [])     # never authored under a made-up identity
            plan = json.loads((root / "plans/plan-split.json").read_text())
            self.assertEqual(plan["ai_review"]["status"], "needs_human")

    def test_stale_draft_task_does_not_block_docs_pr_of_plan_with_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = self._plan_with_tasks_no_draft(workspace)
            (root / "tasks/plan-work-draft-plan-split.json").write_text(json.dumps({
                "task_id": "plan-work-draft-plan-split", "plan_id": "plan-split", "plan_work": True,
                "agent": "codex", "state": "stale", "task_status": "in_progress",
            }))
            ok = SimpleNamespace(returncode=0, stdout="{}", stderr="")
            with patch.dict(os.environ, {"CROSS_REVIEW_AGENT": "codex"}), \
                    patch("agent_workflow.status.subprocess.run", return_value=ok) as run:
                with contextlib.redirect_stdout(io.StringIO()):
                    main(["workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root)])
            docs = [c.args[0] for c in run.call_args_list if c.args and c.args[0][0].endswith("agent-workflow-docs-pr")]
            self.assertEqual(len(docs), 1)

    def test_empty_draft_plan_without_draft_task_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = self._plan_with_tasks_no_draft(workspace)
            plan_path = root / "plans/plan-split.json"
            plan = json.loads(plan_path.read_text()); plan["task_ids"] = []
            plan_path.write_text(json.dumps(plan))
            with patch.dict(os.environ, {"CROSS_REVIEW_AGENT": "codex"}), \
                    patch("agent_workflow.status.subprocess.run") as run:
                with contextlib.redirect_stdout(io.StringIO()):
                    main(["workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root)])
            docs = [c.args[0] for c in run.call_args_list if c.args and c.args[0][0].endswith("agent-workflow-docs-pr")]
            self.assertEqual(docs, [])
            after = json.loads(plan_path.read_text())
            self.assertNotEqual((after.get("ai_review") or {}).get("status"), "needs_human")
            self.assertNotEqual((after.get("workflow_automation") or {}).get("state"), "needs_human")

    def test_pipeline_waits_for_running_draft_task_of_plan_with_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = self._plan_with_tasks_no_draft(workspace)
            (root / "tasks/plan-work-draft-plan-split.json").write_text(json.dumps({
                "task_id": "plan-work-draft-plan-split", "plan_id": "plan-split", "plan_work": True,
                "agent": "codex", "state": "in_progress", "task_status": "in_progress",
            }))
            with patch("agent_workflow.status.subprocess.run") as run:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                    ]), 0)
                run.assert_not_called()

    def test_docs_pr_update_failure_does_not_reassign_review_task_next_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = workspace / ".agent-workflow/state"
            for name in ("plans", "tasks", "requirements"):
                (root / name).mkdir(parents=True)
            product = workspace / "product"
            product.mkdir()
            docs_worktree = workspace / "product-workflow-plan-1"
            manifest = docs_worktree / "docs/workflows/plan-1/workflow.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"docs_pr": {"number": 17, "url": "https://github.com/owner/repo/pull/17"}}))
            head = "a" * 40
            (root / "requirements/req-1.json").write_text(json.dumps({
                "requirement_id": "req-1", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "requirement_id": "req-1", "status": "draft",
                "workflow_contract": "v1", "repo": "owner/repo", "repo_dir": str(product),
                "task_ids": ["implementation-task"],
                "ai_review": {"status": "changes_requested", "head_sha": head, "reviewed_head": head,
                              "updated_at": "2026-12-16T12:00:00+00:00",
                              "critic_findings": ["review finding"]},
                "workflow_automation": {},
            }))
            (root / "tasks/implementation-task.json").write_text(json.dumps({
                "task_id": "implementation-task", "plan_id": "plan-1",
            }))
            (root / "tasks/plan-work-review-plan-1.json").write_text(json.dumps({
                "task_id": "plan-work-review-plan-1", "plan_id": "plan-1", "plan_work": True,
                "agent": "codex", "phase": "done", "state": "done", "task_status": "done",
                "completed_at": "2026-12-16T12:30:00+00:00",
            }))
            original_review_tasks = {path.name for path in (root / "tasks").glob("plan-work-review-*.json")}
            failed = SimpleNamespace(returncode=1, stdout="", stderr="temporary push failure")
            with patch("agent_workflow.status.subprocess.run", return_value=failed):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                    ]), 0)
            plan = json.loads((root / "plans/plan-1.json").read_text())
            self.assertEqual(plan["ai_review"]["status"], "needs_human")
            self.assertIsNone(plan["workflow_automation"]["blocked"]["head_sha"])
            with patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({"plan_id": "plan-1", "review": {"status": "changes_requested", "head_sha": head}}),
                    stderr="")) as run:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                    ]), 0)
            self.assertEqual(run.call_count, 1)
            self.assertIn("workflow-review-sync", run.call_args.args[0])
            self.assertNotIn("agent-workflow-docs-pr", run.call_args.args[0])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "assign-plan-work", "--workspace", str(workspace), "--state-root", str(root), "--agent", "codex",
                ]), 0)
            self.assertEqual(
                {path.name for path in (root / "tasks").glob("plan-work-review-*.json")},
                original_review_tasks,
            )

    def test_pipeline_retry_is_limited_to_the_selected_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = workspace / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir()
            product = workspace / "product"
            product.mkdir()
            for plan_id in ("plan-a", "plan-b"):
                (root / f"plans/{plan_id}.json").write_text(json.dumps({
                    "plan_id": plan_id, "status": "draft", "workflow_contract": "v1",
                    "repo": "owner/repo", "repo_dir": str(product), "task_ids": [f"impl-{plan_id}"],
                    "ai_review": {"status": "needs_human"},
                    "workflow_automation": {"blocked": {"head_sha": None, "no_docs_pr": True, "reason": "push failed"}},
                }))
                (root / f"tasks/impl-{plan_id}.json").write_text(json.dumps({
                    "task_id": f"impl-{plan_id}", "plan_id": plan_id,
                }))
                (root / f"tasks/plan-work-draft-{plan_id}.json").write_text(json.dumps({
                    "task_id": f"plan-work-draft-{plan_id}", "plan_id": plan_id, "plan_work": True,
                    "agent": "codex", "phase": "done", "state": "done", "task_status": "done",
                }))
            with patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout="docs PR created", stderr="")) as run:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                        "--retry", "--plan-id", "plan-a",
                    ]), 0)
            self.assertEqual(run.call_count, 1)
            command = run.call_args.args[0]
            self.assertIn("--state-root", command)
            self.assertEqual(command[command.index("--state-root") + 1], str(root))
            plan_a = json.loads((root / "plans/plan-a.json").read_text())
            plan_b = json.loads((root / "plans/plan-b.json").read_text())
            self.assertNotIn("blocked", plan_a["workflow_automation"])
            self.assertTrue(plan_b["workflow_automation"]["blocked"]["no_docs_pr"])

    def test_pipeline_retry_requires_a_plan_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main([
                    "workflow-pipeline-advance", "--workspace", tmp, "--state-root", str(root), "--retry",
                ]), 2)
                self.assertEqual(main([
                    "workflow-pipeline-advance", "--workspace", tmp, "--state-root", str(root),
                    "--retry", "--plan-id", "missing-plan",
                ]), 2)

    def test_pipeline_clears_missing_pr_block_when_manifest_appears(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = workspace / ".agent-workflow/state"
            product = workspace / "product"
            docs_worktree = workspace / "product-workflow-plan-1"
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir()
            product.mkdir()
            manifest = docs_worktree / "docs/workflows/plan-1/workflow.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"docs_pr": {"number": 17}}))
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "status": "draft", "workflow_contract": "v1",
                "repo": "owner/repo", "repo_dir": str(product), "task_ids": ["implementation-task"],
                "ai_review": {"status": "needs_human"},
                "workflow_automation": {"blocked": {"head_sha": None, "no_docs_pr": True, "reason": "create failed"}},
            }))
            (root / "tasks/implementation-task.json").write_text(json.dumps({
                "task_id": "implementation-task", "plan_id": "plan-1",
            }))
            synced = {"plan_id": "plan-1", "review": {"status": "pending", "head_sha": "a" * 40}}
            with patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout=json.dumps(synced), stderr="")):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                    ]), 0)
            plan = json.loads((root / "plans/plan-1.json").read_text())
            self.assertNotIn("blocked", plan["workflow_automation"])

    def test_pipeline_quarantines_external_repo_path_and_continues(self):
        with tempfile.TemporaryDirectory() as workspace_tmp, tempfile.TemporaryDirectory() as external_tmp:
            workspace = Path(workspace_tmp)
            root = workspace / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            product = workspace / "product"
            product.mkdir()
            docs_worktree = workspace / "product-workflow-plan-good"
            manifest = docs_worktree / "docs/workflows/plan-good/workflow.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"docs_pr": {"number": 12, "url": "https://github.com/owner/repo/pull/12"}}))
            (root / "plans/plan-bad.json").write_text(json.dumps({
                "plan_id": "plan-bad", "status": "draft", "workflow_contract": "v1",
                "repo": "owner/repo", "repo_dir": external_tmp, "task_ids": [],
            }))
            (root / "plans/plan-good.json").write_text(json.dumps({
                "plan_id": "plan-good", "status": "draft", "workflow_contract": "v1",
                "repo": "owner/repo", "repo_dir": str(product), "task_ids": [],
                "ai_review": {"status": "pending"},
            }))
            sync_result = {"plan_id": "plan-good", "review": {"status": "pending", "head_sha": "a" * 40}}
            with patch("agent_workflow.status.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout=json.dumps(sync_result), stderr="")) as run:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([
                        "workflow-pipeline-advance", "--workspace", str(workspace), "--state-root", str(root),
                    ]), 0)
            plan = json.loads((root / "plans/plan-bad.json").read_text())
            self.assertEqual(plan["ai_review"]["status"], "needs_human")
            self.assertIn("inside workspace", plan["ai_review"]["critic_findings"][0])
            self.assertEqual(run.call_count, 1)

    def test_task_creation_validates_all_linked_repo_paths_before_writing(self):
        with tempfile.TemporaryDirectory() as workspace_tmp, tempfile.TemporaryDirectory() as external_tmp:
            workspace = Path(workspace_tmp)
            product = workspace / "product"
            product.mkdir()
            root = workspace / ".agent-workflow/state"
            for name in ("plans", "tasks"):
                (root / name).mkdir(parents=True)
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "status": "draft", "workflow_contract": "v1",
                "task_ids": ["existing-task"],
            }))
            (root / "tasks/existing-task.json").write_text(json.dumps({
                "task_id": "existing-task", "plan_id": "plan-1",
                "repo": "owner/repo", "repo_dir": external_tmp,
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "task-create", "--workspace", str(workspace), "--state-root", str(root),
                    "--plan-id", "plan-1", "--task-id", "new-task", "--summary", "S",
                    "--goal", "G", "--repo", "owner/repo", "--repo-dir", str(product),
                ]), 2)
            self.assertFalse((root / "tasks/new-task.json").exists())
            plan = json.loads((root / "plans/plan-1.json").read_text())
            self.assertEqual(plan["task_ids"], ["existing-task"])

    def test_workflow_artifacts_materialize_and_reuse_docs_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            target = Path(tmp) / "product"
            target.mkdir()
            for kind in ("plans", "requirements", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "background": "B", "problem": "P", "desired_outcome": "O",
                "acceptance_criteria": ["C"], "scope": [], "non_goals": [], "constraints": [],
            }))
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "title": "Plan", "status": "draft",
                "task_ids": ["task"], "acceptance_criteria": ["C"], "ai_review": {"status": "pending"},
            }))
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "summary": "S", "goal": "G",
                "next_action": "N", "depends_on": ["source"], "phase": "docs", "state": "idle", "task_status": "ready",
            }))
            args = ["workflow-artifacts", "--workspace", tmp, "--state-root", str(root),
                    "--plan-id", "plan", "--target-workspace", str(target)]
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(args), 0)
                self.assertEqual(main(args), 0)
            folder = target / "docs/workflows/plan"
            (folder / "plan.md").write_text("human review edit\n")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 0)
            self.assertEqual((folder / "plan.md").read_text(), "human review edit\n")
            self.assertTrue((folder / "summary.md").is_file())
            self.assertTrue((folder / "plan.md").is_file())
            self.assertTrue((folder / "task-plan.md").is_file())
            self.assertTrue((folder / "verification-matrix.md").is_file())
            manifest = json.loads((folder / "workflow.json").read_text())
            self.assertEqual(manifest["stage"], "plan_review")

    def test_workflow_artifacts_preserve_extra_artifacts_and_dependencies_on_force_regeneration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            target = Path(tmp) / "product"
            target.mkdir()
            for kind in ("plans", "requirements", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req.json").write_text(json.dumps({"requirement_id": "req", "status": "clarified"}))
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": ["task"],
                "ai_review": {"status": "needs_human", "head_sha": "a" * 40},
            }))
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "summary": "S", "goal": "G", "next_action": "N",
                "depends_on": ["source"], "phase": "docs", "state": "idle", "task_status": "ready",
            }))
            folder = target / "docs/workflows/plan"
            folder.mkdir(parents=True)
            (folder / "workflow.json").write_text(json.dumps({"artifacts": {
                "architecture": "architecture.md", "plan": "stale.md", "summary": None,
            }}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["workflow-artifacts", "--workspace", tmp, "--state-root", str(root), "--plan-id", "plan", "--target-workspace", str(target), "--force"]), 0)
            manifest = json.loads((folder / "workflow.json").read_text())
            self.assertEqual(manifest["artifacts"]["architecture"], "architecture.md")
            self.assertEqual(manifest["artifacts"]["plan"], "plan.md")
            self.assertEqual(manifest["artifacts"]["summary"], "summary.md")
            self.assertIn("depends_on: source", (folder / "task-plan.md").read_text())
            summary = (folder / "summary.md").read_text()
            self.assertIn("現在のreview状態", summary)
            self.assertIn("needs_human", summary)

    def test_workflow_artifacts_derive_approved_plan_assignment_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            target = Path(tmp) / "product"
            target.mkdir()
            for kind in ("plans", "requirements", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req.json").write_text(json.dumps({"requirement_id": "req", "status": "clarified", "open_questions": []}))
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "requirement_id": "req", "status": "approved", "task_ids": ["task"]}))
            (root / "tasks/task.json").write_text(json.dumps({"task_id": "task", "plan_id": "plan", "phase": "docs", "state": "idle", "task_status": "ready"}))
            result = io.StringIO()
            with contextlib.redirect_stdout(result):
                self.assertEqual(main(["workflow-artifacts", "--workspace", tmp, "--state-root", str(root), "--plan-id", "plan", "--target-workspace", str(target)]), 0)
            self.assertEqual(json.loads((target / "docs/workflows/plan/workflow.json").read_text())["stage"], "implementation_assign")

    def test_workflow_artifacts_human_review_stage_and_null_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            target = Path(tmp) / "product"
            target.mkdir()
            for kind in ("plans", "requirements", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req.json").write_text(json.dumps({"requirement_id": "req", "status": "clarified"}))
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": ["task"], "ai_review": None,
            }))
            (root / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "phase": "docs_human_review", "state": "waiting_user", "task_status": "ready_for_review",
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["workflow-artifacts", "--workspace", tmp, "--state-root", str(root), "--plan-id", "plan", "--target-workspace", str(target)]), 0)
            folder = target / "docs/workflows/plan"
            manifest = json.loads((folder / "workflow.json").read_text())
            self.assertEqual(manifest["stage"], "plan_human_review")
            self.assertIn("docs PR", manifest["next_action"])
            self.assertIn("not_started", (folder / "plan.md").read_text())

    def test_workflow_artifacts_rejects_sensitive_target_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            target = Path(tmp) / ".ssh"
            target.mkdir()
            for kind in ("plans", "requirements", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req.json").write_text(json.dumps({"requirement_id": "req", "status": "clarified"}))
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": []}))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["workflow-artifacts", "--workspace", tmp, "--state-root", str(root), "--plan-id", "plan", "--target-workspace", str(target)]), 2)
            self.assertFalse((target / "docs").exists())

    def test_plan_review_work_assigns_idle_agent_without_approving_implementation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir()
            (root / "tasks").mkdir()
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft",
                "task_ids": ["implementation"], "ai_review": {"status": "changes_requested"},
            }))
            (root / "tasks/implementation.json").write_text(json.dumps({
                "task_id": "implementation", "plan_id": "plan", "pipeline_managed": True,
                "state": "idle", "task_status": "ready", "agent": None,
            }))
            command = ["assign-plan-work", "--workspace", tmp, "--agent", "codex"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(command), 0)
                self.assertEqual(main(command), 0)
            task = json.loads(next((root / "tasks").glob("plan-work-review-plan-*.json")).read_text())
            self.assertEqual(task["agent"], "codex")
            self.assertFalse(task["pipeline_managed"])
            self.assertIn("planとtask草案をまとめて再レビュー", task["next_action"])
            self.assertEqual(json.loads((root / "plans/plan.json").read_text())["status"], "draft")
            self.assertIsNone(json.loads((root / "tasks/implementation.json").read_text())["agent"])
            self.assertEqual(len(list((root / "notifications/codex").glob("*.json"))), 1)
            event = json.loads(next((root / "notifications/codex").glob("*.json")).read_text())
            self.assertTrue(event["plan_work"])

    def test_plan_review_does_not_claim_agent_with_hand_entered_main_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir()
            (root / "tasks").mkdir()
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
            }))
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": [],
            }))
            command = ["assign-plan-work", "--workspace", tmp, "--agent", "codex"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "manual-main",
                                       "--phase", "coding"]), 0)
            before = json.loads((root / "agents/codex.json").read_text())
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(command), 0)
            self.assertEqual(json.loads(output.getvalue())["assigned"], [])
            self.assertEqual(json.loads((root / "agents/codex.json").read_text()), before)
            self.assertFalse((root / "notifications/codex").exists())

    def test_plan_work_recovers_unassigned_task_after_interrupted_assignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir()
            (root / "tasks").mkdir()
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
            }))
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": [],
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "codex"]), 0)
            task_path = next((root / "tasks").glob("plan-work-*.json"))
            task = json.loads(task_path.read_text())
            self.assertEqual(task["agent"], "codex")
            task.update({"agent": None, "state": "idle", "task_status": "ready", "phase": "docs"})
            task_path.write_text(json.dumps(task))
            (root / "agents/codex.json").write_text(json.dumps({"agent": "codex", "active_task_ids": []}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "codex"]), 0)
            self.assertEqual(json.loads(task_path.read_text())["agent"], "codex")
            self.assertEqual(len(list((root / "tasks").glob("plan-work-*.json"))), 1)

    def test_plan_work_reassigns_stale_task_and_clears_old_agent_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir()
            (root / "tasks").mkdir()
            (root / "agents").mkdir()
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": ["implementation"],
                "ai_review": {"status": "changes_requested"},
            }))
            (root / "tasks/implementation.json").write_text(json.dumps({
                "task_id": "implementation", "plan_id": "plan", "pipeline_managed": True,
                "state": "idle", "task_status": "ready", "agent": None,
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "codex"]), 0)
            task_path = next((root / "tasks").glob("plan-work-review-plan-*.json"))
            task_id = task_path.stem
            stale = json.loads(task_path.read_text())
            old_assignment_id = stale["assignment_id"]
            stale.update({"phase": "coding", "state": "stale", "task_status": "in_progress"})
            task_path.write_text(json.dumps(stale))
            (root / "agents/codex.json").write_text(json.dumps({"agent": "codex", "active_task_ids": [task_id], "current_task_id": task_id}))
            (root / "agents/deepseek.json").write_text(json.dumps({"agent": "deepseek", "active_task_ids": ["other-task"]}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "deepseek"]), 0)
            unassigned = json.loads(task_path.read_text())
            self.assertIsNone(unassigned["agent"])
            self.assertNotIn("assignment_id", unassigned)
            self.assertEqual(main(["heartbeat", "--workspace", tmp, "--agent", "codex", "--task-id", task_id,
                                   "--assignment-id", old_assignment_id]), 2)
            (root / "agents/deepseek.json").write_text(json.dumps({"agent": "deepseek", "active_task_ids": []}))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "deepseek"]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["assigned"][0], {"task_id": task_id, "agent": "deepseek"})
            repaired = json.loads((root / f"tasks/{task_id}.json").read_text())
            self.assertEqual(repaired["agent"], "deepseek")
            self.assertNotEqual(repaired["assignment_id"], old_assignment_id)
            self.assertEqual(main(["heartbeat", "--workspace", tmp, "--agent", "codex", "--task-id", task_id,
                                   "--assignment-id", old_assignment_id]), 2)
            self.assertEqual(main(["end", "--workspace", tmp, "--agent", "codex", "--task-id", task_id,
                                   "--assignment-id", old_assignment_id]), 2)
            self.assertEqual(main(["checkpoint", "--workspace", tmp, "--agent", "codex", "--task-id", task_id,
                                   "--assignment-id", old_assignment_id]), 2)
            self.assertEqual(json.loads(task_path.read_text()), repaired)
            self.assertEqual(repaired["state"], "busy")
            self.assertEqual(repaired["task_status"], "in_progress")
            self.assertNotIn("stale_at", repaired)
            self.assertNotIn("previous_state", repaired)
            self.assertIsNotNone(repaired["heartbeat_at"])
            self.assertNotIn(task_id, json.loads((root / "agents/codex.json").read_text())["active_task_ids"])

    def test_sweep_does_not_stale_human_or_ready_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state/tasks"
            root.mkdir(parents=True)
            old = "2025-01-01T00:00:00+00:00"
            for task_id, state, status in (("waiting", "waiting_user", "ready_for_review"), ("blocked", "blocked", "needs_human"), ("ready", "idle", "ready")):
                (root / f"{task_id}.json").write_text(json.dumps({
                    "task_id": task_id, "state": state, "task_status": status, "heartbeat_at": old,
                }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["sweep", "--workspace", tmp, "--now", "2025-01-01T00:20:00+00:00"]), 0)
            for task_id in ("waiting", "blocked", "ready"):
                self.assertEqual(json.loads((root / f"{task_id}.json").read_text())["state"], {"waiting": "waiting_user", "blocked": "blocked", "ready": "idle"}[task_id])

    def test_plan_work_recovery_survives_corrupt_previous_agent_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir()
            (root / "tasks").mkdir()
            (root / "agents").mkdir()
            (root / "requirements/req.json").write_text(json.dumps({"requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed"}))
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": [], "ai_review": {"status": "changes_requested"}}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "codex"]), 0)
            task_path = next((root / "tasks").glob("plan-work-*.json"))
            task = json.loads(task_path.read_text())
            task.update({"agent": "codex", "phase": "coding", "state": "stale", "task_status": "in_progress"})
            task_path.write_text(json.dumps(task))
            (root / "agents/codex.json").write_text("{")
            (root / "agents/deepseek.json").write_text(json.dumps({"agent": "deepseek", "active_task_ids": []}))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "deepseek"]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(json.loads(task_path.read_text())["agent"], "deepseek")
            self.assertIn({"plan_id": "plan", "reason": "malformed_agent:codex"}, result["waiting"])
            self.assertEqual((root / "agents/codex.json").read_text(), "{")

    def test_plan_work_recovery_survives_invalid_previous_agent_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir()
            (root / "tasks").mkdir()
            (root / "requirements/req.json").write_text(json.dumps({"requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed"}))
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": [], "ai_review": {"status": "changes_requested"}}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "codex"]), 0)
            task_path = next((root / "tasks").glob("plan-work-*.json"))
            task = json.loads(task_path.read_text())
            task.update({"agent": "../bad", "phase": "coding", "state": "stale", "task_status": "in_progress"})
            task_path.write_text(json.dumps(task))
            (root / "agents").mkdir(exist_ok=True)
            (root / "agents/deepseek.json").write_text(json.dumps({"agent": "deepseek", "active_task_ids": []}))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "deepseek"]), 0)
            result = json.loads(output.getvalue())
            self.assertIsNone(json.loads(task_path.read_text())["agent"])
            self.assertIn({"plan_id": "plan", "reason": "malformed_agent:../bad"}, result["waiting"])

    def test_plan_work_end_returns_review_result_to_orchestrator_channel(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "tasks").mkdir(parents=True)
            (root / "agents").mkdir(parents=True)
            task_id = "plan-work-review-task"
            (root / f"tasks/{task_id}.json").write_text(json.dumps({
                "task_id": task_id, "plan_id": "plan-1", "plan_work": True,
                "agent": "deepseek", "phase": "assigned", "state": "busy",
                "task_status": "in_progress", "next_action": "review findings",
            }))
            (root / "agents/deepseek.json").write_text(json.dumps({"agent": "deepseek", "active_task_ids": [task_id], "current_task_id": task_id}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["end", "--workspace", tmp, "--agent", "deepseek", "--task-id", task_id, "--review-status", "pending", "--review-summary", "review complete"]), 0)
            events = list((root / "returns/orchestrator").glob("review-*.json"))
            self.assertEqual(len(events), 1)
            event = json.loads(events[0].read_text())
            self.assertEqual((event["event"], event["return_to"], event["task_id"]), ("review_result", "orchestrator", task_id))

    def test_plan_work_reports_malformed_record_and_assigns_valid_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir()
            (root / "tasks").mkdir()
            (root / "plans/a-broken.json").write_text("{")
            (root / "tasks/plan-work-corrupt.json").write_text("{")
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
            }))
            (root / "plans/z-valid.json").write_text(json.dumps({
                "plan_id": "z-valid", "requirement_id": "req", "status": "draft", "task_ids": [],
            }))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "codex"]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(len(result["assigned"]), 1)
            self.assertEqual(result["assigned"][0]["agent"], "codex")
            self.assertIn("malformed_plan", [item["reason"] for item in result["waiting"]])
            self.assertTrue(any(item["reason"].startswith("malformed_plan_task") for item in result["waiting"]))

    def test_plan_work_requires_confirmed_requirement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": [],
            }))
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "pending",
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["assign-plan-work", "--workspace", tmp, "--agent", "codex"]), 0)
            self.assertFalse(list((root / "tasks").glob("plan-work-draft-plan-*.json")))

    def test_plan_work_skips_human_review_and_reassigns_new_review_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir()
            (root / "tasks").mkdir()
            (root / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            plan_path = root / "plans/plan.json"
            plan = {"plan_id": "plan", "requirement_id": "req", "status": "draft",
                    "task_ids": ["implementation"],
                    "ai_review": {"status": "needs_human", "updated_at": "first"}}
            plan_path.write_text(json.dumps(plan))
            command = ["assign-plan-work", "--workspace", tmp, "--agent", "codex"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(command), 0)
            self.assertFalse(list((root / "tasks").glob("plan-work-*.json")))
            plan["ai_review"] = {"status": "changes_requested", "updated_at": "first"}
            plan_path.write_text(json.dumps(plan))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(command), 0)
            first = next((root / "tasks").glob("plan-work-*.json"))
            task = json.loads(first.read_text())
            task["state"] = "done"
            task["task_status"] = "done"
            first.write_text(json.dumps(task))
            (root / "agents/codex.json").write_text(json.dumps({"agent": "codex", "active_task_ids": []}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(command), 0)
            self.assertEqual(len(list((root / "tasks").glob("plan-work-*.json"))), 1)
            plan["ai_review"]["updated_at"] = "second"
            plan_path.write_text(json.dumps(plan))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(command), 0)
            self.assertEqual(len(list((root / "tasks").glob("plan-work-*.json"))), 2)

    def test_requirement_create_persists_clarified_artifact_and_questions(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-1",
                "--background", "Need it", "--problem", "Too slow", "--desired-outcome", "Fast",
                "--users", "operator", "--acceptance-criteria", "Runs fast",
                "--open-questions", "Which provider?", "--risk-level", "high",
            ]), 0)
            path = Path(tmp) / ".agent-workflow/state/requirements/req-1.json"
            record = json.loads(path.read_text())
            self.assertEqual(record["status"], "needs_clarification")
            self.assertEqual(record["risk_level"], "high")
            self.assertEqual(record["open_questions"], ["Which provider?"])
            self.assertNotIn("completed_at", record["interview"])
            self.assertIn("recorded_at", record["interview"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            show_output = io.StringIO()
            with contextlib.redirect_stdout(show_output):
                self.assertEqual(main(["requirement-show", "--workspace", tmp, "--requirement-id", "req-1"]), 0)
            self.assertEqual(json.loads(show_output.getvalue())["requirement_id"], "req-1")
            self.assertEqual(main([
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-open",
                "--background", "B", "--problem", "P", "--desired-outcome", "O",
                "--open-questions", "Q",
            ]), 0)
            self.assertEqual(main([
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-clarified",
                "--background", "B", "--problem", "P", "--desired-outcome", "O",
                "--acceptance-criteria", "C",
            ]), 0)
            list_output = io.StringIO()
            with contextlib.redirect_stdout(list_output):
                self.assertEqual(main(["requirement-list", "--workspace", tmp, "--status", "needs_clarification"]), 0)
            listed = json.loads(list_output.getvalue())
            self.assertEqual([record["requirement_id"] for record in listed], ["req-1", "req-open"])
            self.assertEqual(main(["requirement-show", "--workspace", tmp, "--requirement-id", "missing"]), 2)

    def test_requirement_without_acceptance_criteria_needs_clarification_and_round_is_positive(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-1",
                "--background", "B", "--problem", "P", "--desired-outcome", "O",
            ]), 0)
            record = json.loads((Path(tmp) / ".agent-workflow/state/requirements/req-1.json").read_text())
            self.assertEqual(record["status"], "needs_clarification")
            self.assertEqual(main([
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-2",
                "--background", "B", "--problem", "P", "--desired-outcome", "O", "--round", "0",
            ]), 2)

    def test_plan_create_from_clarified_requirement_transfers_lineage_and_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-1",
                "--background", "B", "--problem", "P", "--desired-outcome", "O",
                "--users", "operator", "--scope", "src", "--acceptance-criteria", "C",
            ]), 0)
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Plan", "--requirement-id", "req-1",
            ]), 0)
            plan = json.loads((Path(tmp) / ".agent-workflow/state/plans/plan-1.json").read_text())
            self.assertEqual(plan["requirement_id"], "req-1")
            self.assertEqual(plan["requirement"], "O")
            self.assertEqual(plan["background"], "B")
            self.assertEqual(plan["problem"], "P")
            self.assertEqual(plan["interview"]["mode"], "targeted")
            self.assertEqual(plan["acceptance_criteria"], ["C"])
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-2",
                "--title", "Blocked", "--requirement-id", "req-missing",
            ]), 2)
            self.assertEqual(main([
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-open",
                "--background", "B", "--problem", "P", "--desired-outcome", "O",
                "--acceptance-criteria", "C", "--open-questions", "Q",
            ]), 0)
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-3",
                "--title", "Blocked", "--requirement-id", "req-open",
            ]), 2)
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-4",
                "--title", "Blocked",
            ]), 2)
            self.assertFalse((Path(tmp) / ".agent-workflow/state/plans/plan-4.json").exists())

    def test_plan_review_records_critic_and_verifier_findings_without_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Plan", "--requirement", "Requirement",
            ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1", "--plan-id", "plan-1",
                "--summary", "Work", "--goal", "Done",
            ]), 0)
            self.assertEqual(main([
                "plan-review", "--workspace", tmp, "--plan-id", "plan-1",
                "--review-status", "changes_requested", "--critic-finding", "Scope too broad",
                "--verifier-finding", "Missing test evidence",
            ]), 0)
            plan = json.loads((Path(tmp) / ".agent-workflow/state/plans/plan-1.json").read_text())
            self.assertEqual(plan["status"], "draft")
            self.assertEqual(plan["ai_review"]["critic_findings"], ["Scope too broad"])
            self.assertEqual(plan["ai_review"]["verifier_findings"], ["Missing test evidence"])
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 2)
            self.assertEqual(main([
                "plan-review", "--workspace", tmp, "--plan-id", "plan-1", "--review-status", "changes_requested",
                "--clear-findings", "--critic-finding", "new finding",
            ]), 2)
            self.assertEqual(main([
                "plan-review", "--workspace", tmp, "--plan-id", "plan-1", "--review-status", "approved",
                "--critic-finding", "new finding",
            ]), 2)
            self.assertEqual(main([
                "plan-review", "--workspace", tmp, "--plan-id", "plan-1", "--review-status", "approved",
            ]), 2)
            self.assertEqual(main([
                "plan-review", "--workspace", tmp, "--plan-id", "plan-1", "--review-status", "approved",
                "--clear-findings",
            ]), 0)
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1", "--title", "Revised",
                "--requirement", "Changed", "--force",
            ]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 2)
            self.assertEqual(main([
                "plan-review", "--workspace", tmp, "--plan-id", "plan-1", "--review-status", "approved",
                "--clear-findings",
            ]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)

    def test_plan_approve_requires_merged_workflow_docs_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "product"
            target.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=target, check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/product.git"], cwd=target, check=True)
            state = workspace / ".agent-workflow/state"
            for kind in ("plans", "requirements", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed", "open_questions": [],
            }))
            (state / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": ["task"],
                "ai_review": {"status": "approved", "critic_findings": [], "verifier_findings": []},
            }))
            (state / "tasks/task.json").write_text(json.dumps({"task_id": "task", "plan_id": "plan", "repo_dir": str(target), "depends_on": []}))
            artifact_dir = target / "docs/workflows/plan"
            artifact_dir.mkdir(parents=True)
            (artifact_dir / "workflow.json").write_text(json.dumps({"docs_pr": {"number": 12, "url": "https://github.com/example/product/pull/12", "state": "open"}}))
            fake_bin = workspace / "fake-bin"
            fake_bin.mkdir()
            gh = fake_bin / "gh"
            gh.write_text("#!/bin/sh\nprintf '%s\\n' '{\"state\":\"open\",\"merged_at\":null,\"html_url\":\"https://github.com/example/product/pull/12\"}'\n")
            gh.chmod(0o755)
            previous_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan"]), 2)
                gh.write_text("#!/bin/sh\nprintf '%s\\n' '{\"state\":\"closed\",\"merged_at\":\"2026-01-01T00:00:00Z\",\"html_url\":\"https://github.com/example/product/pull/12\"}'\n")
                self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan"]), 0)
            finally:
                os.environ["PATH"] = previous_path

    def test_plan_approve_rejects_merged_docs_pr_head_not_reviewed_in_workflow_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "product"
            target.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=target, check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/product.git"], cwd=target, check=True)
            state = workspace / ".agent-workflow/state"
            for kind in ("plans", "requirements", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (state / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft",
                "workflow_contract": "v1", "task_ids": ["task"],
                "ai_review": {"status": "approved", "critic_findings": [], "verifier_findings": [],
                              "reviewed_head": "a" * 40},
            }))
            (state / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "repo_dir": str(target), "depends_on": [],
            }))
            worktree = workspace / "product-workflow-plan"
            manifest_dir = worktree / "docs/workflows/plan"
            manifest_dir.mkdir(parents=True)
            subprocess.run(["git", "init", "-q"], cwd=worktree, check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/product.git"], cwd=worktree, check=True)
            (manifest_dir / "workflow.json").write_text(json.dumps({
                "docs_pr": {"number": 12, "url": "https://github.com/example/product/pull/12", "state": "open"},
            }))
            fake_bin = workspace / "fake-bin"
            fake_bin.mkdir()
            gh = fake_bin / "gh"
            gh.write_text(
                "#!/bin/sh\nprintf '%s\\n' "
                "'{\"state\":\"closed\",\"merged_at\":\"2026-01-01T00:00:00Z\","
                "\"html_url\":\"https://github.com/example/product/pull/12\",\"head\":{\"sha\":\""
                + "b" * 40 + "\"}}'\n"
            )
            gh.chmod(0o755)
            previous_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan"]), 2)
            finally:
                os.environ["PATH"] = previous_path
            plan = json.loads((state / "plans/plan.json").read_text())
            self.assertEqual(plan["status"], "draft")

    def test_plan_approve_rejects_merged_docs_pr_head_not_reviewed_in_product_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "product"
            target.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=target, check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/product.git"], cwd=target, check=True)
            state = workspace / ".agent-workflow/state"
            for kind in ("plans", "requirements", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (state / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft",
                "workflow_contract": "v1", "repo": "example/product", "repo_dir": str(target),
                "task_ids": ["task"],
                "ai_review": {"status": "approved", "critic_findings": [], "verifier_findings": [],
                              "reviewed_head": "a" * 40},
            }))
            (state / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "repo": "example/product",
                "repo_dir": str(target), "depends_on": [],
            }))
            artifact_dir = target / "docs/workflows/plan"
            artifact_dir.mkdir(parents=True)
            (artifact_dir / "workflow.json").write_text(json.dumps({
                "docs_pr": {"number": 12, "url": "https://github.com/example/product/pull/12", "state": "open"},
            }))
            fake_bin = workspace / "fake-bin"
            fake_bin.mkdir()
            gh = fake_bin / "gh"
            gh.write_text(
                "#!/bin/sh\nprintf '%s\\n' "
                "'{\"state\":\"closed\",\"merged_at\":\"2026-01-01T00:00:00Z\","
                "\"html_url\":\"https://github.com/example/product/pull/12\",\"head\":{\"sha\":\""
                + "b" * 40 + "\"}}'\n"
            )
            gh.chmod(0o755)
            previous_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan"]), 2)
            finally:
                os.environ["PATH"] = previous_path
            plan = json.loads((state / "plans/plan.json").read_text())
            self.assertEqual(plan["status"], "draft")

    def test_sweep_frees_an_agent_that_stopped_its_task_for_a_person(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            for kind in ("tasks", "agents"):
                (state / kind).mkdir(parents=True)
            base = {"phase": "assigned", "state": "needs_human", "task_status": "needs_human", "agent": "codex",
                    "lifecycle_status": "paused", "blocked_reason": "needs Go", "branch": "feat/x", "pipeline_managed": True}
            (state / "tasks/wait.json").write_text(json.dumps({**base, "task_id": "wait"}))
            (state / "tasks/pr.json").write_text(json.dumps({**base, "task_id": "pr", "agent": "claude", "pr": 9}))
            (state / "tasks/ask.json").write_text(json.dumps({**base, "task_id": "ask", "agent": "deepseek",
                                                              "lifecycle_status": "continue"}))
            (state / "tasks/user.json").write_text(json.dumps({**base, "task_id": "user", "agent": "gemini",
                                                               "state": "waiting_user", "lifecycle_status": "blocked"}))
            (state / "tasks/review-next-1.json").write_text(json.dumps({**base, "task_id": "review-next-1",
                                                                         "agent": "qwen"}))
            (state / "tasks/bad.json").write_text(json.dumps({**base, "task_id": "bad", "agent": "../x"}))
            (state / "agents/codex.json").write_text(json.dumps({"agent": "codex", "active_task_ids": ["wait"],
                                                                 "current_task_id": "wait"}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["sweep", "--workspace", tmp]), 0)
            wait = json.loads((state / "tasks/wait.json").read_text())
            self.assertIsNone(wait["agent"])
            self.assertEqual((wait["lifecycle_status"], wait["branch"], wait["blocked_reason"]), ("paused", "feat/x", "needs Go"))
            self.assertEqual(wait["released_from"]["agent"], "codex")
            self.assertEqual(json.loads((state / "agents/codex.json").read_text())["active_task_ids"], [])
            self.assertEqual(json.loads((state / "tasks/pr.json").read_text())["agent"], "claude")      # PR waits for review
            self.assertEqual(json.loads((state / "tasks/ask.json").read_text())["agent"], "deepseek")   # still its own work
            user = json.loads((state / "tasks/user.json").read_text())
            self.assertEqual((user["agent"], user["lifecycle_status"]), (None, "blocked"))       # waiting_user too
            self.assertEqual(json.loads((state / "tasks/review-next-1.json").read_text())["agent"], "qwen")  # review task
            self.assertEqual(json.loads((state / "tasks/bad.json").read_text())["agent"], "../x")   # skipped, sweep goes on
    def test_pipeline_closes_untaken_plan_work_of_an_approved_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            for kind in ("plans", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "plans/p.json").write_text(json.dumps({"plan_id": "p", "status": "approved"}))
            (state / "plans/d.json").write_text(json.dumps({"plan_id": "d", "status": "draft"}))
            base = {"plan_work": True, "phase": "docs", "state": "idle", "task_status": "ready", "agent": None}
            (state / "tasks/left.json").write_text(json.dumps({**base, "task_id": "left", "plan_id": "p"}))
            (state / "tasks/taken.json").write_text(json.dumps({**base, "task_id": "taken", "plan_id": "p",
                                                                "agent": "codex", "state": "busy"}))
            (state / "tasks/draft.json").write_text(json.dumps({**base, "task_id": "draft", "plan_id": "d"}))
            (state / "tasks/finished.json").write_text(json.dumps({**base, "task_id": "finished", "plan_id": "p",
                                                                   "state": None, "task_status": "done"}))
            (state / "tasks/stale.json").write_text(json.dumps({**base, "task_id": "stale", "plan_id": "p",
                                                                "agent": "deepseek", "state": "stale",
                                                                "task_status": "in_progress"}))
            (state / "agents").mkdir()
            (state / "agents/deepseek.json").write_text(json.dumps({"agent": "deepseek", "active_task_ids": ["stale"]}))
            (state / "plans/broken.json").write_text(json.dumps({"plan_id": ["x"], "status": "approved"}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["workflow-pipeline-advance", "--workspace", tmp]), 0)
            left = json.loads((state / "tasks/left.json").read_text())
            self.assertEqual((left["state"], left["lifecycle_status"]), ("done", "cancelled"))
            self.assertEqual(json.loads((state / "tasks/taken.json").read_text())["state"], "busy")   # its agent works on
            self.assertEqual(json.loads((state / "tasks/draft.json").read_text())["state"], "idle")   # plan still draft
            self.assertNotIn("lifecycle_status", json.loads((state / "tasks/finished.json").read_text()))  # done stays done
            stale = json.loads((state / "tasks/stale.json").read_text())
            self.assertEqual((stale["state"], stale["agent"]), ("done", None))                     # abandoned: closed
            self.assertEqual(stale["previous_state"]["agent"], "deepseek")
            self.assertEqual(json.loads((state / "agents/deepseek.json").read_text())["active_task_ids"], [])

    def test_plan_hold_stops_not_started_tasks_and_resume_restores_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            for kind in ("plans", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "plans/p.json").write_text(json.dumps({"plan_id": "p", "status": "approved"}))
            base = {"plan_id": "p", "phase": "docs", "state": "idle", "task_status": "ready", "agent": None,
                    "pipeline_managed": True, "lifecycle_status": "continue", "next_action": "作る"}
            (state / "tasks/a.json").write_text(json.dumps({**base, "task_id": "a"}))
            (state / "tasks/b.json").write_text(json.dumps({**base, "task_id": "b", "agent": "codex", "state": "busy"}))
            (state / "tasks/review-next-0.json").write_text(json.dumps({**base, "task_id": "review-next-0",
                                                                         "agent": "claude", "state": "busy"}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["plan-hold", "--workspace", tmp, "--plan-id", "p", "--reason", "間違えて承認"]), 0)
            result = json.loads(out.getvalue())
            self.assertEqual(result["held"], ["a", "b"])
            self.assertEqual(result["running_left_to_person"], [{"task_id": "b", "agent": "codex"},
                                                                {"task_id": "review-next-0", "agent": "claude"}])
            self.assertEqual(json.loads((state / "tasks/b.json").read_text())["lifecycle_status"], "paused")  # survives unassign
            # A task added to the plan while it is held (or a review follow-up) is not assigned either.
            (state / "tasks/review-next-1.json").write_text(json.dumps({**base, "task_id": "review-next-1"}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["assign-ready", "--workspace", tmp, "--agent", "deepseek"])
            self.assertIn("plan_on_hold", out.getvalue())
            self.assertIsNone(json.loads((state / "tasks/review-next-1.json").read_text())["agent"])
            a = json.loads((state / "tasks/a.json").read_text())
            self.assertEqual(a["lifecycle_status"], "paused")
            self.assertIn("間違えて承認", a["next_action"])
            from agent_workflow.task_lifecycle import assignment_error
            self.assertEqual(assignment_error(a), "lifecycle_paused")          # bot will not assign it
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["plan-hold", "--workspace", tmp, "--plan-id", "p", "--resume"]), 0)
            a = json.loads((state / "tasks/a.json").read_text())
            self.assertEqual((a["lifecycle_status"], a["next_action"]), ("continue", "作る"))
            self.assertNotIn("held_from", a)
            self.assertNotIn("on_hold", json.loads((state / "plans/p.json").read_text()))
    def test_sweep_drops_task_ids_the_agent_record_holds_by_mistake(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            for kind in ("tasks", "agents"):
                (state / kind).mkdir(parents=True)
            (state / "tasks/mine.json").write_text(json.dumps({"task_id": "mine", "agent": "codex", "task_status": "in_progress"}))
            (state / "tasks/edited.json").write_text(json.dumps({"task_id": "edited", "agent": None, "task_status": "ready",
                                                                 "assignment_contract": 2}))
            (state / "tasks/legacy.json").write_text(json.dumps({"task_id": "legacy", "agent": None,
                                                                 "phase": "assigned", "state": "busy"}))  # reconcile restores it
            (state / "tasks/old.json").write_text(json.dumps({"task_id": "old", "agent": "codex", "state": "done"}))
            (state / "tasks/badcode.json").write_bytes(b"\xff\xfe{")
            (state / "tasks/over.json").write_text(json.dumps({"task_id": "over", "agent": "codex", "task_status": "done"}))
            (state / "agents/codex.json").write_text(json.dumps({"agent": "codex", "current_task_id": "edited",
                                                                 "active_task_ids": ["mine", "edited", "over", "unknown",
                                                                                     "legacy", "old", "badcode"]}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["sweep", "--workspace", tmp]), 0)
            record = json.loads((state / "agents/codex.json").read_text())
            self.assertEqual(record["active_task_ids"], ["badcode", "legacy", "mine", "unknown"])  # unreadable/legacy: kept
            self.assertEqual(record["current_task_id"], "unknown")

    def test_task_decide_records_the_decision_and_lets_the_bot_assign_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            (state / "tasks").mkdir(parents=True)
            task = {"task_id": "wait", "agent": None, "phase": "docs", "state": "idle", "task_status": "ready",
                    "pipeline_managed": True, "lifecycle_status": "paused", "next_action": "A か B を選ぶ",
                    "blocked_reason": "人の判断待ち", "state": "blocked", "phase": "coding"}
            (state / "tasks/wait.json").write_text(json.dumps(task))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["task-decide", "--workspace", tmp, "--task-id", "wait", "--answer", "A にする"]), 0)
            saved = json.loads((state / "tasks/wait.json").read_text())
            self.assertEqual(saved["lifecycle_status"], "continue")
            self.assertTrue(saved["next_action"].startswith("人の判断"))
            self.assertIn("A にする", saved["next_action"])
            self.assertNotIn("blocked_reason", saved)
            self.assertEqual((saved["phase"], saved["state"], saved["task_status"]), ("coding", "idle", "ready"))
            self.assertEqual(saved["human_decisions"][0]["previous_next_action"], "A か B を選ぶ")
            from agent_workflow.task_lifecycle import assignment_error
            self.assertIsNone(assignment_error(saved))                           # assignable again
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertNotEqual(main(["task-decide", "--workspace", tmp, "--task-id", "wait", "--answer", "B"]), 0)

    def test_pipeline_shelves_what_waited_three_days_for_a_person(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            for kind in ("plans", "tasks", "orchestrator/runs"):
                (state / kind).mkdir(parents=True)
            from agent_workflow.status import now
            old, fresh = "2026-01-01T00:00:00+00:00", now()
            base = {"agent": None, "phase": "docs", "state": "idle", "task_status": "ready", "pipeline_managed": True,
                    "lifecycle_status": "paused", "next_action": "A か B"}
            (state / "tasks/old.json").write_text(json.dumps({**base, "task_id": "old", "updated_at": old}))
            (state / "tasks/new.json").write_text(json.dumps({**base, "task_id": "new", "updated_at": fresh}))
            (state / "orchestrator/runs/r1.json").write_text(json.dumps({"run_id": "r1", "state": "awaiting_answer",
                                                                         "updated_at": old}))
            (state / "plans/p1.json").write_text(json.dumps({"plan_id": "p1", "status": "approved", "updated_at": old,
                "ai_review": {"approved_by": "docs_pr_merge", "findings_at_merge": {"critic_findings": ["x"]}}}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["workflow-pipeline-advance", "--workspace", tmp]), 0)
            from agent_workflow.task_lifecycle import shelved_now
            task = json.loads((state / "tasks/old.json").read_text())
            self.assertTrue(shelved_now(task))
            self.assertEqual(task["updated_at"], old)                               # when the person was asked
            self.assertFalse(shelved_now(json.loads((state / "tasks/new.json").read_text())))   # not yet 3 days
            self.assertTrue(shelved_now(json.loads((state / "orchestrator/runs/r1.json").read_text())))
            review = json.loads((state / "plans/p1.json").read_text())["ai_review"]
            self.assertIn("findings_acknowledged_at", review)
            record = next((state / "shelved").glob("*.md")).read_text()
            self.assertIn("判断待ちの task old", record)
            self.assertIn("interview r1", record)
            self.assertIn("計画 p1", record)
            # The next pass does not shelve them again; an answer (a later change) unshelves.
            with contextlib.redirect_stdout(io.StringIO()):
                main(["workflow-pipeline-advance", "--workspace", tmp])
            self.assertEqual(record, next((state / "shelved").glob("*.md")).read_text())
            task["updated_at"] = now()
            self.assertFalse(shelved_now(task))

    def test_shelved_records_of_a_plan_go_to_a_docs_pr_and_wait_after_a_failure(self):
        from agent_workflow.status import append_shelved_record, publish_shelved_records
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            repo = Path(tmp) / "repo"
            (root / "plans").mkdir(parents=True)
            repo.mkdir()
            (root / "plans/p1.json").write_text(json.dumps({"plan_id": "p1", "repo_dir": str(repo)}))
            append_shelved_record(root, {"what": "判断待ちの task t1", "how": "棚上げ", "since": "x", "plan_id": "p1"})
            append_shelved_record(root, {"what": "interview r1", "how": "棚上げ", "since": "x", "plan_id": None})
            self.assertEqual(oct((root / "shelved/outbox.jsonl").stat().st_mode & 0o777), "0o600")
            calls = []

            def fail(cmd, **kw):
                calls.append((cmd, kw["input"]))
                return subprocess.CompletedProcess(cmd, 1, "", "gh down")
            self.assertEqual(publish_shelved_records(root, runner=fail), [])
            self.assertEqual(len(calls), 1)
            self.assertIn("p1\t| ", calls[0][1])                      # only the plan's record, not the interview
            self.assertEqual(publish_shelved_records(root, runner=fail), [])
            self.assertEqual(len(calls), 1)                            # waits an hour, not every tick
            line = json.loads((root / "shelved/outbox.jsonl").read_text())
            line["retry_after"] = "2000-01-01T00:00:00+00:00"
            (root / "shelved/outbox.jsonl").write_text(json.dumps(line) + "\n")
            ok = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", "")
            self.assertEqual(publish_shelved_records(root, runner=ok), [{"repo_dir": str(repo), "records": 1}])
            self.assertEqual((root / "shelved/outbox.jsonl").read_text(), "")
            append_shelved_record(root, {"what": "t3", "how": "棚上げ", "since": "x", "plan_id": "gone"})
            self.assertEqual(publish_shelved_records(root, runner=ok), [])
            self.assertIn("retry_after", (root / "shelved/outbox.jsonl").read_text())   # kept, not dropped

            def boom(cmd, **kw):
                raise subprocess.TimeoutExpired(cmd, 1)
            append_shelved_record(root, {"what": "t4", "how": "棚上げ", "since": "x", "plan_id": "p1"})
            publish_shelved_records(root, runner=boom)
            self.assertEqual(len((root / "shelved/outbox.jsonl").read_text().splitlines()), 2)  # nothing lost

    def test_shelved_record_is_not_written_through_a_link(self):
        from agent_workflow.status import append_shelved_record
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "shelved").mkdir(parents=True)
            outside = Path(tmp) / "outside.md"
            outside.write_text("")
            from agent_workflow.status import now
            (root / "shelved" / f"{now()[:7]}.md").symlink_to(outside)
            append_shelved_record(root, {"what": "x", "how": "y", "since": "z"})
            self.assertEqual(outside.read_text(), "")

    def test_pipeline_approves_plan_when_a_person_merged_its_docs_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "product"
            target.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=target, check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/product.git"], cwd=target, check=True)
            state = workspace / ".agent-workflow/state"
            for kind in ("plans", "requirements", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (state / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft",
                "workflow_contract": "v1", "repo": "example/product", "repo_dir": str(target),
                "task_ids": ["task"],
                "ai_review": {"status": "needs_human", "pr_state": "MERGED", "missing_reviewers": ["codex"],
                              "critic_findings": ["COMMENT: wording"], "verifier_findings": [],
                              "reviewed_head": "a" * 40},
            }))
            (state / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "repo": "example/product",
                "repo_dir": str(target), "depends_on": [],
            }))
            artifact_dir = target / "docs/workflows/plan"
            artifact_dir.mkdir(parents=True)
            (artifact_dir / "workflow.json").write_text(json.dumps({
                "docs_pr": {"number": 12, "url": "https://github.com/example/product/pull/12", "state": "open"},
            }))
            fake_bin = workspace / "fake-bin"
            fake_bin.mkdir()
            gh = fake_bin / "gh"
            gh.write_text(
                "#!/bin/sh\nprintf '%s\\n' "
                "'{\"state\":\"closed\",\"merged_at\":\"2026-01-01T00:00:00Z\","
                "\"html_url\":\"https://github.com/example/product/pull/12\",\"head\":{\"sha\":\""
                + "b" * 40 + "\"}}'\n"
            )
            gh.chmod(0o755)
            previous_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(main(["workflow-pipeline-advance", "--workspace", tmp]), 0)
            finally:
                os.environ["PATH"] = previous_path
            plan = json.loads((state / "plans/plan.json").read_text())
            self.assertEqual(plan["status"], "approved")  # the merge was the human approval
            self.assertEqual(plan["ai_review"]["approved_by"], "docs_pr_merge")
            self.assertEqual(plan["ai_review"]["status_at_merge"], "needs_human")
            self.assertEqual(plan["ai_review"]["findings_at_merge"]["critic_findings"], ["COMMENT: wording"])

    def test_failed_merge_approval_waits_and_keeps_the_merge_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "product"
            target.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=target, check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/product.git"], cwd=target, check=True)
            state = workspace / ".agent-workflow/state"
            for kind in ("plans", "requirements", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (state / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft",
                "workflow_contract": "v1", "repo": "example/product", "repo_dir": str(target),
                "task_ids": ["task"],
                "ai_review": {"status": "needs_human", "pr_state": "MERGED", "missing_reviewers": ["codex"],
                              "critic_findings": ["COMMENT: wording"], "verifier_findings": [],
                              "reviewed_head": "a" * 40},
            }))
            (state / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "repo": "example/product",
                "repo_dir": str(target), "depends_on": [],
            }))
            artifact_dir = target / "docs/workflows/plan"
            artifact_dir.mkdir(parents=True)
            (artifact_dir / "workflow.json").write_text(json.dumps({
                "docs_pr": {"number": 12, "url": "https://github.com/example/product/pull/12", "state": "open"},
            }))
            fake_bin = workspace / "fake-bin"
            fake_bin.mkdir()
            gh = fake_bin / "gh"
            gh.write_text(
                "#!/bin/sh\nprintf '%s\\n' "
                "'{\"state\":\"open\",\"merged_at\":null,"
                "\"html_url\":\"https://github.com/example/product/pull/12\",\"head\":{\"sha\":\""
                + "b" * 40 + "\"}}'\n"
            )
            gh.chmod(0o755)
            previous_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    for _tick in range(2):
                        with contextlib.redirect_stdout(io.StringIO()):
                            self.assertEqual(main(["workflow-pipeline-advance", "--workspace", tmp]), 0)
            finally:
                os.environ["PATH"] = previous_path
            plan = json.loads((state / "plans/plan.json").read_text())
            self.assertEqual(plan["status"], "draft")
            self.assertEqual(plan["workflow_automation"]["blocked"]["source"], "docs_pr_merge")  # waits for --retry
            self.assertEqual(plan["ai_review"]["status_at_merge"], "needs_human")
            self.assertEqual(plan["ai_review"]["findings_at_merge"]["critic_findings"], ["COMMENT: wording"])

    def test_retry_resumes_a_failed_merge_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "product"
            target.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=target, check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/product.git"], cwd=target, check=True)
            state = workspace / ".agent-workflow/state"
            for kind in ("plans", "requirements", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (state / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft",
                "workflow_contract": "v1", "repo": "example/product", "repo_dir": str(target),
                "task_ids": ["task"],
                "workflow_automation": {"blocked": {"source": "docs_pr_merge", "reason": "fixed now"}},
                "ai_review": {"status": "needs_human", "pr_state": "MERGED", "missing_reviewers": ["codex"],
                              "critic_findings": ["COMMENT: wording"], "verifier_findings": [],
                              "reviewed_head": "a" * 40},
            }))
            (state / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "repo": "example/product",
                "repo_dir": str(target), "depends_on": [],
            }))
            artifact_dir = target / "docs/workflows/plan"
            artifact_dir.mkdir(parents=True)
            (artifact_dir / "workflow.json").write_text(json.dumps({
                "docs_pr": {"number": 12, "url": "https://github.com/example/product/pull/12", "state": "open"},
            }))
            fake_bin = workspace / "fake-bin"
            fake_bin.mkdir()
            gh = fake_bin / "gh"
            gh.write_text(
                "#!/bin/sh\nprintf '%s\\n' "
                "'{\"state\":\"closed\",\"merged_at\":\"2026-01-01T00:00:00Z\","
                "\"html_url\":\"https://github.com/example/product/pull/12\",\"head\":{\"sha\":\""
                + "b" * 40 + "\"}}'\n"
            )
            gh.chmod(0o755)
            previous_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(main(["workflow-pipeline-advance", "--workspace", tmp, "--retry", "--plan-id", "plan"]), 0)
            finally:
                os.environ["PATH"] = previous_path
            plan = json.loads((state / "plans/plan.json").read_text())
            self.assertEqual(plan["status"], "approved")
            self.assertNotIn("blocked", plan.get("workflow_automation", {}))

    def test_pipeline_does_not_treat_an_open_docs_pr_as_human_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "product"
            target.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=target, check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/product.git"], cwd=target, check=True)
            state = workspace / ".agent-workflow/state"
            for kind in ("plans", "requirements", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (state / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft",
                "workflow_contract": "v1", "repo": "example/product", "repo_dir": str(target),
                "task_ids": ["task"],
                "ai_review": {"status": "needs_human", "pr_state": "OPEN", "missing_reviewers": ["codex"],
                              "critic_findings": ["COMMENT: wording"], "verifier_findings": [],
                              "reviewed_head": "a" * 40},
            }))
            (state / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "repo": "example/product",
                "repo_dir": str(target), "depends_on": [],
            }))
            artifact_dir = target / "docs/workflows/plan"
            artifact_dir.mkdir(parents=True)
            (artifact_dir / "workflow.json").write_text(json.dumps({
                "docs_pr": {"number": 12, "url": "https://github.com/example/product/pull/12", "state": "open"},
            }))
            fake_bin = workspace / "fake-bin"
            fake_bin.mkdir()
            gh = fake_bin / "gh"
            gh.write_text(
                "#!/bin/sh\nprintf '%s\\n' "
                "'{\"state\":\"closed\",\"merged_at\":\"2026-01-01T00:00:00Z\","
                "\"html_url\":\"https://github.com/example/product/pull/12\",\"head\":{\"sha\":\""
                + "b" * 40 + "\"}}'\n"
            )
            gh.chmod(0o755)
            previous_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(main(["workflow-pipeline-advance", "--workspace", tmp]), 0)
            finally:
                os.environ["PATH"] = previous_path
            plan = json.loads((state / "plans/plan.json").read_text())
            self.assertEqual(plan["status"], "draft")
            self.assertNotIn("approved_by", plan["ai_review"])

    def test_plan_approve_rejects_merged_docs_pr_without_head_oid(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "product"
            target.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=target, check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/product.git"], cwd=target, check=True)
            state = workspace / ".agent-workflow/state"
            for kind in ("plans", "requirements", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "requirements/req.json").write_text(json.dumps({
                "requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed",
                "open_questions": [],
            }))
            (state / "plans/plan.json").write_text(json.dumps({
                "plan_id": "plan", "requirement_id": "req", "status": "draft",
                "workflow_contract": "v1", "task_ids": ["task"],
                "ai_review": {"status": "approved", "critic_findings": [], "verifier_findings": [],
                              "reviewed_head": "a" * 40},
            }))
            (state / "tasks/task.json").write_text(json.dumps({
                "task_id": "task", "plan_id": "plan", "repo_dir": str(target), "depends_on": [],
            }))
            artifact_dir = target / "docs/workflows/plan"
            artifact_dir.mkdir(parents=True)
            (artifact_dir / "workflow.json").write_text(json.dumps({
                "docs_pr": {"number": 12, "url": "https://github.com/example/product/pull/12"},
            }))
            fake_bin = workspace / "fake-bin"
            fake_bin.mkdir()
            gh = fake_bin / "gh"
            gh.write_text(
                "#!/bin/sh\nprintf '%s\\n' "
                "'{\"state\":\"closed\",\"merged_at\":\"2026-01-01T00:00:00Z\","
                "\"html_url\":\"https://github.com/example/product/pull/12\"}'\n"
            )
            gh.chmod(0o755)
            previous_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan"]), 2)
            finally:
                os.environ["PATH"] = previous_path
            plan = json.loads((state / "plans/plan.json").read_text())
            self.assertEqual(plan["status"], "draft")

    def test_plan_approve_finds_manifest_in_workflow_worktree_and_uses_pr_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "product"
            target.mkdir()
            state = workspace / ".agent-workflow/state"
            for kind in ("plans", "requirements", "tasks"):
                (state / kind).mkdir(parents=True)
            (state / "requirements/req.json").write_text(json.dumps({"requirement_id": "req", "status": "clarified", "confirmation_status": "confirmed", "open_questions": []}))
            (state / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "requirement_id": "req", "status": "draft", "task_ids": ["task"], "ai_review": {"status": "approved", "critic_findings": [], "verifier_findings": []}}))
            (state / "tasks/task.json").write_text(json.dumps({"task_id": "task", "plan_id": "plan", "repo_dir": str(target), "depends_on": []}))
            worktree = workspace / "product-workflow-plan"
            (worktree / "docs/workflows/plan").mkdir(parents=True)
            subprocess.run(["git", "init", "-q"], cwd=worktree, check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/product.git"], cwd=worktree, check=True)
            (worktree / "docs/workflows/plan/workflow.json").write_text(json.dumps({"docs_pr": {"number": 12, "url": "https://github.com/example/product/pull/12", "state": "open"}}))
            fake_bin = workspace / "fake-bin"
            fake_bin.mkdir()
            gh = fake_bin / "gh"
            gh.write_text("#!/bin/sh\nprintf '%s\\n' '{\"state\":\"closed\",\"merged_at\":\"2026-01-01T00:00:00Z\",\"html_url\":\"https://github.com/example/product/pull/12\"}'\n")
            gh.chmod(0o755)
            previous_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan"]), 0)
            finally:
                os.environ["PATH"] = previous_path

    def test_plan_approve_rejects_unresolved_requirement_questions(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-1",
                "--background", "B", "--problem", "P", "--desired-outcome", "O",
                "--acceptance-criteria", "C",
            ]), 0)
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Plan", "--requirement-id", "req-1",
            ]), 0)
            requirement_path = Path(tmp) / ".agent-workflow/state/requirements/req-1.json"
            requirement = json.loads(requirement_path.read_text())
            requirement["open_questions"] = ["Q"]
            requirement["status"] = "needs_clarification"
            atomic_write(requirement_path, requirement)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 2)

    def test_plan_approve_rejects_malformed_or_unresolved_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Plan", "--requirement", "R",
            ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1", "--plan-id", "plan-1",
                "--summary", "Work", "--goal", "Done",
            ]), 0)
            path = Path(tmp) / ".agent-workflow/state/plans/plan-1.json"
            plan = json.loads(path.read_text())
            plan["ai_review"] = {"status": "approved", "critic_findings": ["still open"], "verifier_findings": []}
            atomic_write(path, plan)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 2)

    def test_planner_fixture_creates_reproducible_draft_plan_and_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-1",
                "--background", "B", "--problem", "P", "--desired-outcome", "O",
                "--acceptance-criteria", "C",
            ]), 0)
            fixture = Path(tmp) / "planner.json"
            fixture.write_text(json.dumps({"title": "Fixture plan", "tasks": [
                {"task_id": "task-a", "summary": "Inspect", "goal": "Inspection complete", "next_action": "Run checks"},
            ]}))
            self.assertEqual(main([
                "planner-fixture", "--workspace", tmp, "--requirement-id", "req-1",
                "--plan-id", "plan-fixture", "--input", "planner.json",
            ]), 0)
            plan = json.loads((Path(tmp) / ".agent-workflow/state/plans/plan-fixture.json").read_text())
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-a.json").read_text())
            self.assertEqual((plan["status"], plan["requirement_id"], plan["task_ids"]), ("draft", "req-1", ["task-a"]))
            self.assertEqual((task["task_status"], task["agent"]), ("ready", None))
            self.assertEqual(main([
                "planner-fixture", "--workspace", tmp, "--requirement-id", "req-1",
                "--plan-id", "plan-fixture-2", "--input", "planner.json",
            ]), 2)
            self.assertFalse((Path(tmp) / ".agent-workflow/state/plans/plan-fixture-2.json").exists())
            invalid_risk = Path(tmp) / "invalid-risk.json"
            invalid_risk.write_text(json.dumps({"risk_level": [], "tasks": [
                {"task_id": "task-b", "summary": "Inspect", "goal": "Done"},
            ]}))
            self.assertEqual(main([
                "planner-fixture", "--workspace", tmp, "--requirement-id", "req-1",
                "--plan-id", "plan-invalid-risk", "--input", "invalid-risk.json",
            ]), 2)
            invalid_task = Path(tmp) / "invalid-task.json"
            invalid_task.write_text(json.dumps({"tasks": [
                {"task_id": 1, "summary": "Inspect", "goal": "Done"},
            ]}))
            self.assertEqual(main([
                "planner-fixture", "--workspace", tmp, "--requirement-id", "req-1",
                "--plan-id", "plan-invalid-task", "--input", "invalid-task.json",
            ]), 2)

    def test_requirement_create_rejects_secret_and_duplicate_without_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = [
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-1",
                "--background", "Need it", "--problem", "Problem", "--desired-outcome", "Outcome",
            ]
            self.assertEqual(main([*args, "--background", "sk-secret-value-that-must-not-save"]), 2)
            self.assertEqual(main(args), 0)
            self.assertEqual(main(args), 2)

    def test_requirement_interview_converts_answer_fixture_to_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            answers = Path(tmp) / "answers.json"
            answers.write_text(json.dumps({
                "background": "B", "problem": "P", "desired_outcome": "O",
                "users": ["operator"], "acceptance_criteria": ["C"],
                "open_questions": [], "risk_level": "low",
            }))
            self.assertEqual(main([
                "requirement-interview", "--workspace", tmp, "--requirement-id", "req-1",
                "--input", "answers.json", "--interview-mode", "full", "--round", "2",
            ]), 0)
            record = json.loads((Path(tmp) / ".agent-workflow/state/requirements/req-1.json").read_text())
            self.assertEqual((record["status"], record["interview"]["mode"], record["interview"]["round"]), ("clarified", "full", 2))

    def test_requirement_interview_rejects_invalid_risk_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            answers = Path(tmp) / "answers.json"
            answers.write_text(json.dumps({
                "background": "B", "problem": "P", "desired_outcome": "O",
                "acceptance_criteria": ["C"], "risk_level": "critical",
            }))
            self.assertEqual(main([
                "requirement-interview", "--workspace", tmp, "--requirement-id", "req-1",
                "--input", "answers.json",
            ]), 2)

    def test_secret_prefix_must_start_at_word_boundary(self):
        task_id = "plan-work-review-plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608-accfbe35"
        reject_secret(task_id, "task_id")
        reject_secret("desk-" + "a" * 24, "task_id")
        reject_secret("task_sk-" + "a" * 24, "task_id")
        for secret in ("sk-" + "A1" * 12, "rk-live_" + "a" * 24, "key=sk-" + "a" * 24):
            with self.subTest(secret=secret), self.assertRaises(ValueError):
                reject_secret(secret, "task_id")

    def test_begin_accepts_generated_plan_work_task_id(self):
        task_id = "plan-work-review-plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608-accfbe35"
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([
                "begin", "--workspace", tmp, "--agent", "codex", "--task-id", task_id, "--phase", "coding",
            ]), 0)
            self.assertTrue((Path(tmp) / f".agent-workflow/state/tasks/{task_id}.json").exists())

    def test_requirement_interview_rejects_secret_like_answers(self):
        with tempfile.TemporaryDirectory() as tmp:
            answers = Path(tmp) / "answers.json"
            answers.write_text(json.dumps({
                "background": "B", "problem": "github_pat_" + "A" * 30,
                "desired_outcome": "O", "acceptance_criteria": ["C"],
            }))
            self.assertEqual(main([
                "requirement-interview", "--workspace", tmp, "--requirement-id", "req-1",
                "--input", "answers.json",
            ]), 2)
            self.assertFalse((Path(tmp) / ".agent-workflow/state/requirements/req-1.json").exists())

    def test_requirement_interview_rejects_environment_style_secret_names(self):
        for secret_name, value in (
            ("AWS_SECRET_ACCESS_KEY", "A" * 20),
            ("SECRET_KEY", "dummy"),
            ("client_secret", "A" * 20),
            ("DB_PASSWORD", "dummy"),
            ("TOKEN", "'dummy!pass'"),
        ):
            with self.subTest(secret_name=secret_name), tempfile.TemporaryDirectory() as tmp:
                answers = Path(tmp) / "answers.json"
                answers.write_text(json.dumps({
                    "background": "B", "problem": f"{secret_name}={value}",
                    "desired_outcome": "O", "acceptance_criteria": ["C"],
                }))
                self.assertEqual(main([
                    "requirement-interview", "--workspace", tmp, "--requirement-id", "req-1",
                    "--input", "answers.json",
                ]), 2)

    def test_requirement_interview_accepts_secret_terms_in_specifications(self):
        with tempfile.TemporaryDirectory() as tmp:
            answers = Path(tmp) / "answers.json"
            answers.write_text(json.dumps({
                "background": "B", "problem": "P", "desired_outcome": "O",
                "constraints": ["password: 8文字以上", "token: 24時間で失効"],
                "acceptance_criteria": ["C"],
            }))
            self.assertEqual(main([
                "requirement-interview", "--workspace", tmp, "--requirement-id", "req-1",
                "--input", "answers.json",
            ]), 0)
            record = json.loads((Path(tmp) / ".agent-workflow/state/requirements/req-1.json").read_text())
            self.assertEqual(record["constraints"], ["password: 8文字以上", "token: 24時間で失効"])

    def test_requirement_force_preserves_created_at_and_rejects_clarified(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = [
                "requirement-create", "--workspace", tmp, "--requirement-id", "req-1",
                "--background", "B", "--problem", "P", "--desired-outcome", "O",
            ]
            self.assertEqual(main(args), 0)
            path = Path(tmp) / ".agent-workflow/state/requirements/req-1.json"
            created_at = json.loads(path.read_text())["created_at"]
            self.assertEqual(main([*args, "--acceptance-criteria", "C", "--force"]), 0)
            self.assertEqual(json.loads(path.read_text())["created_at"], created_at)
            self.assertEqual(main([*args, "--background", "B3", "--force"]), 2)

    def test_latest_review_prefers_newer_evidence(self):
        self.assertEqual(latest_review(
            {"status": "approved", "updated_at": "2026-01-01T00:00:00+00:00"},
            {"status": "changes_requested", "updated_at": "2026-01-02T00:00:00+00:00"},
        )["status"], "changes_requested")
    def test_plan_and_task_draft_commands_create_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Test plan", "--requirement", "Do the thing",
                "--users", "operator", "--risk-level", "low",
            ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1",
                "--plan-id", "plan-1", "--summary", "Do the thing",
                "--goal", "The thing works", "--next-action", "Run tests",
            ]), 0)
            plan = json.loads((Path(tmp) / ".agent-workflow/state/plans/plan-1.json").read_text())
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-1.json").read_text())
            self.assertEqual(plan["status"], "draft")
            self.assertEqual(plan["task_ids"], ["task-1"])
            self.assertEqual(task["task_status"], "ready")
            self.assertTrue(task["pipeline_managed"])

    def test_assign_reuses_unambiguous_execution_context_for_same_purpose(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Plan", "--requirement", "Same purpose",
            ]), 0)
            for task_id in ("task-a", "task-b"):
                self.assertEqual(main([
                    "task-create", "--workspace", tmp, "--task-id", task_id, "--plan-id", "plan-1",
                    "--summary", task_id, "--goal", "goal",
                ]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "task-a", "--agent", "codex"]), 0)
            task_a = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-a.json").read_text())
            self.assertEqual(main([
                "update", "--workspace", tmp, "--agent", "codex", "--task-id", "task-a",
                "--assignment-id", task_a["assignment_id"],
                "--repo", "owner/repo", "--repo-dir", "repo-worktree", "--branch", "feat/same-purpose",
            ]), 0)
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "task-b", "--agent", "claude"]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-b.json").read_text())
            self.assertEqual((task["repo_dir"], task["branch"], task["execution_context_reused_from"]),
                             ("repo-worktree", "feat/same-purpose", "task-a"))

    def test_plan_and_task_drafts_reject_secret_list_and_force_active_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Test", "--requirement", "Do thing",
                "--acceptance-criteria", "sk-secret-value-that-must-not-save",
            ]), 2)
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Test", "--requirement", "Do thing",
            ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1",
                "--plan-id", "plan-1", "--summary", "Summary", "--goal", "Goal",
            ]), 0)
            task_path = Path(tmp) / ".agent-workflow/state/tasks/task-1.json"
            task = json.loads(task_path.read_text())
            task.update({"phase": "code_review", "state": "waiting_user", "task_status": "ready_for_review"})
            atomic_write(task_path, task)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1",
                "--plan-id", "plan-1", "--summary", "Reset", "--goal", "Reset", "--force",
            ]), 2)

    def test_revision_create_preserves_source_task_and_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["plan-create", "--workspace", tmp, "--plan-id", "p", "--title", "P", "--requirement", "R"]), 0)
            self.assertEqual(main(["task-create", "--workspace", tmp, "--task-id", "t", "--plan-id", "p", "--summary", "S", "--goal", "G"]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "p"]), 0)
            source_path = Path(tmp) / ".agent-workflow/state/tasks/t.json"
            source = json.loads(source_path.read_text())
            source.update({"phase": "code_review", "state": "waiting_user", "task_status": "ready_for_review"})
            atomic_write(source_path, source)
            self.assertEqual(main([
                "revision-create", "--workspace", tmp, "--source-task-id", "t", "--task-id", "t-r1",
                "--summary", "Fix", "--goal", "Fixed", "--failure-reason", "verification failed",
                "--previous-evidence", "test log",
            ]), 0)
            root = Path(tmp) / ".agent-workflow/state/tasks"
            source = json.loads((root / "t.json").read_text())
            revision = json.loads((root / "t-r1.json").read_text())
            self.assertEqual((revision["previous_task_id"], revision["revision"]), ("t", 1))
            self.assertEqual(revision["previous_evidence"], ["test log"])
            self.assertEqual(revision["revision_review"]["status"], "pending")
            self.assertIsNone(source["agent"])
            self.assertEqual(source["superseded_by"], "t-r1")
            self.assertEqual(main([
                "assign", "--workspace", tmp, "--task-id", "t-r1", "--agent", "codex",
            ]), 2)
            self.assertEqual(main([
                "revision-review", "--workspace", tmp, "--task-id", "t-r1",
                "--review-status", "approved",
            ]), 0)
            self.assertEqual(main([
                "assign", "--workspace", tmp, "--task-id", "t-r1", "--agent", "codex",
            ]), 0)
            self.assertEqual(main([
                "revision-create", "--workspace", tmp, "--source-task-id", "t", "--task-id", "t-r2",
                "--summary", "Fix2", "--goal", "Fixed2", "--failure-reason", "again",
            ]), 2)

    def test_status_with_pr_but_no_repo_fills_repo_from_origin_or_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "checkout"
            checkout.mkdir()
            subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            subprocess.run(["git", "-C", str(checkout), "remote", "add", "origin", "git@github.com:example/product.git"], check=True)
            base = ["--workspace", tmp, "--agent", "codex"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["begin", *base, "--task-id", "ok", "--repo-dir", str(checkout), "--phase", "coding"]), 0)
                self.assertEqual(main(["update", *base, "--task-id", "ok", "--pr", "5"]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/ok.json").read_text())
            self.assertEqual((task["repo"], task["pr"]), ("example/product", 5))
            plain = Path(tmp) / "plain"
            plain.mkdir()
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                self.assertNotEqual(main(["begin", *base, "--task-id", "ng", "--repo-dir", str(plain), "--phase", "coding", "--pr", "6"]), 0)
            self.assertIn("--repo owner/name", err.getvalue())
            self.assertFalse((Path(tmp) / ".agent-workflow/state/tasks/ng.json").exists())
            # an old task that already has a PR but no repo can still heartbeat and end (so it can be closed)
            tasks = Path(tmp) / ".agent-workflow/state/tasks"
            legacy = json.loads((tasks / "ok.json").read_text())
            legacy.update({"task_id": "legacy", "repo": None, "repo_dir": str(plain), "pr": 7})
            (tasks / "legacy.json").write_text(json.dumps(legacy))
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["heartbeat", *base, "--task-id", "legacy"]), 0)
                self.assertEqual(main(["end", *base, "--task-id", "legacy", "--task-status", "done"]), 0)
            self.assertEqual(json.loads((tasks / "legacy.json").read_text())["task_status"], "done")

    def test_advance_warns_about_pr_task_without_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            (state / "tasks").mkdir(parents=True)
            (state / "tasks/norepo.json").write_text(json.dumps({
                "task_id": "norepo", "agent": "deepseek", "pr": 1492, "phase": "code_review",
                "state": "waiting_user", "task_status": "ready_for_review"}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                main(["advance", "--workspace", tmp])
            self.assertIn("norepo: repo が無いので PR #1492 を追えない", out.getvalue())

    def test_advance_cancels_unplanned_unassigned_task_whose_pr_closed_unmerged(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / ".agent-workflow/state"
            (state / "tasks").mkdir(parents=True)
            base = {"repo": "example/product", "pr": 7, "phase": "docs", "state": "idle",
                    "task_status": "ready", "lifecycle_status": "continue"}
            (state / "tasks/loose.json").write_text(json.dumps({**base, "task_id": "loose", "agent": None}))
            (state / "tasks/planned.json").write_text(json.dumps({**base, "task_id": "planned", "agent": None, "plan_id": "p"}))
            (state / "tasks/owned.json").write_text(json.dumps({**base, "task_id": "owned", "agent": "codex"}))
            (state / "tasks/coding.json").write_text(json.dumps({**base, "task_id": "coding", "agent": None, "phase": "coding"}))
            fake_bin = Path(tmp) / "fake-bin"
            fake_bin.mkdir()
            gh = fake_bin / "gh"
            gh.write_text("#!/bin/sh\nprintf '%s\\n' '{\"state\":\"closed\",\"merged_at\":null,\"closed_at\":\"2026-01-01T00:00:00Z\"}'\n")
            gh.chmod(0o755)
            previous_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    main(["advance", "--workspace", tmp])
            finally:
                os.environ["PATH"] = previous_path
            loose = json.loads((state / "tasks/loose.json").read_text())
            self.assertEqual(loose["lifecycle_status"], "cancelled")
            self.assertIn("PR #7", loose["next_action"])
            self.assertEqual(loose["closed_pr_cancelled"], 7)
            self.assertNotIn("pr_outcome", loose)  # dependencies still see it as not done, not as a closed PR
            # a person resumes it: later passes must not cancel it again
            self.assertEqual(main(["task-track", "--workspace", tmp, "--task-id", "loose", "--lifecycle-status", "continue",
                                   "--next-action", "新しい PR を作る"]), 0)
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                for _tick in range(2):
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        main(["advance", "--workspace", tmp])
            finally:
                os.environ["PATH"] = previous_path
            self.assertEqual(json.loads((state / "tasks/loose.json").read_text())["lifecycle_status"], "continue")
            # the person reopens the same PR and it is merged: the task finishes
            gh.write_text("#!/bin/sh\nprintf '%s\\n' '{\"state\":\"closed\",\"merged_at\":\"2026-01-02T00:00:00Z\",\"merge_commit_sha\":\"" + "c" * 40 + "\"}'\n")
            os.environ["PATH"] = f"{fake_bin}:{previous_path}"
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    main(["advance", "--workspace", tmp])
            finally:
                os.environ["PATH"] = previous_path
            merged = json.loads((state / "tasks/loose.json").read_text())
            self.assertEqual(merged["task_status"], "done")
            self.assertEqual(merged["merged_at"], "2026-01-02T00:00:00Z")
            for name in ("planned", "owned", "coding"):  # a plan/agent owns it, or not a design task: a person decides
                self.assertEqual(json.loads((state / f"tasks/{name}.json").read_text())["lifecycle_status"], "continue")

    def test_revision_create_can_replace_task_whose_pr_closed_without_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["plan-create", "--workspace", tmp, "--plan-id", "p", "--title", "P", "--requirement", "R"]), 0)
            self.assertEqual(main(["task-create", "--workspace", tmp, "--task-id", "closed", "--plan-id", "p", "--summary", "S", "--goal", "G"]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "p"]), 0)
            source_path = Path(tmp) / ".agent-workflow/state/tasks/closed.json"
            source = json.loads(source_path.read_text())
            source.update({
                "phase": "done", "state": "done", "task_status": "done",
                "pr": 42, "pr_outcome": "closed_unmerged", "merge_waiting": False,
            })
            atomic_write(source_path, source)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main([
                    "revision-create", "--workspace", tmp, "--source-task-id", "closed",
                    "--task-id", "replacement", "--summary", "Replacement", "--goal", "Implement replacement",
                    "--failure-reason", "source PR closed without merge",
                ]), 0)
            replacement = json.loads((source_path.parent / "replacement.json").read_text())
            updated_source = json.loads(source_path.read_text())
            self.assertEqual(updated_source["superseded_by"], "replacement")
            self.assertEqual(replacement["previous_task_id"], "closed")

    def test_revision_review_rejects_conflicting_or_unresolved_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["plan-create", "--workspace", tmp, "--plan-id", "p", "--title", "P", "--requirement", "R"]), 0)
            self.assertEqual(main(["task-create", "--workspace", tmp, "--task-id", "t", "--plan-id", "p", "--summary", "S", "--goal", "G"]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "p"]), 0)
            source_path = Path(tmp) / ".agent-workflow/state/tasks/t.json"
            source = json.loads(source_path.read_text())
            source.update({"phase": "code_review", "state": "waiting_user", "task_status": "ready_for_review"})
            atomic_write(source_path, source)
            self.assertEqual(main([
                "revision-create", "--workspace", tmp, "--source-task-id", "t", "--task-id", "t-r1",
                "--summary", "Fix", "--goal", "Fixed", "--failure-reason", "verification failed",
            ]), 0)
            self.assertEqual(main([
                "revision-review", "--workspace", tmp, "--task-id", "t-r1", "--review-status", "changes_requested",
                "--critic-finding", "fix scope",
            ]), 0)
            self.assertEqual(main([
                "revision-review", "--workspace", tmp, "--task-id", "t-r1", "--review-status", "approved",
            ]), 2)
            self.assertEqual(main([
                "revision-review", "--workspace", tmp, "--task-id", "t-r1", "--review-status", "approved",
                "--clear-findings", "--critic-finding", "new",
            ]), 2)

    def test_force_preserves_plan_task_ids_and_rejects_heartbeat_active_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            create_plan = [
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Test", "--requirement", "Do thing",
            ]
            self.assertEqual(main(create_plan), 0)
            create_task = [
                "task-create", "--workspace", tmp, "--task-id", "task-1",
                "--plan-id", "plan-1", "--summary", "Summary", "--goal", "Goal",
            ]
            self.assertEqual(main(create_task), 0)
            self.assertEqual(main([*create_plan, "--title", "Revised", "--force"]), 0)
            plan_path = Path(tmp) / ".agent-workflow/state/plans/plan-1.json"
            self.assertEqual(json.loads(plan_path.read_text())["task_ids"], ["task-1"])
            self.assertEqual(main([
                "heartbeat", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
            ]), 0)
            self.assertEqual(main([*create_task, "--summary", "Reset", "--goal", "Reset", "--force"]), 2)

    def test_force_move_updates_plan_task_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            for plan_id in ("plan-1", "plan-2"):
                self.assertEqual(main([
                    "plan-create", "--workspace", tmp, "--plan-id", plan_id,
                    "--title", plan_id, "--requirement", "Do thing",
                ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1",
                "--plan-id", "plan-1", "--summary", "Summary", "--goal", "Goal",
            ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1",
                "--plan-id", "plan-2", "--summary", "Moved", "--goal", "New goal", "--force",
            ]), 0)
            root = Path(tmp) / ".agent-workflow/state/plans"
            self.assertEqual(json.loads((root / "plan-1.json").read_text())["task_ids"], [])
            self.assertEqual(json.loads((root / "plan-2.json").read_text())["task_ids"], ["task-1"])

    def test_plan_approve_and_assign_update_task_and_agent_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Test", "--requirement", "Do thing",
            ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1",
                "--plan-id", "plan-1", "--summary", "Summary", "--goal", "Goal",
            ]), 0)
            assign_args = [
                "assign", "--workspace", tmp, "--task-id", "task-1", "--agent", "codex",
            ]
            self.assertEqual(main(assign_args), 2)
            root = Path(tmp) / ".agent-workflow/state"
            atomic_write(root / "agents/claude.json", {
                "agent": "claude", "active_task_ids": ["task-1"], "current_task_id": "task-1",
            })
            self.assertEqual(main(assign_args), 2)
            (root / "agents/claude.json").unlink()
            self.assertEqual(main([
                "plan-approve", "--workspace", tmp, "--plan-id", "plan-1",
            ]), 0)
            self.assertEqual(main(assign_args), 0)
            root = Path(tmp) / ".agent-workflow/state"
            task = json.loads((root / "tasks/task-1.json").read_text())
            agent = json.loads((root / "agents/codex.json").read_text())
            self.assertEqual((task["agent"], task["phase"], task["state"], task["task_status"]),
                             ("codex", "assigned", "busy", "in_progress"))
            self.assertEqual(agent["active_task_ids"], ["task-1"])
            self.assertEqual(agent["current_task_id"], "task-1")

    def test_orchestrator_assign_does_not_replace_hand_entered_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["plan-create", "--workspace", tmp, "--plan-id", "plan-1", "--title", "Plan",
                                   "--requirement", "Isolate task lanes"]), 0)
            self.assertEqual(main(["task-create", "--workspace", tmp, "--plan-id", "plan-1",
                                   "--task-id", "orch-task", "--summary", "Next", "--goal", "Done"]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "manual-task",
                                   "--phase", "coding", "--goal", "Human requested work"]), 0)
            root = Path(tmp) / ".agent-workflow/state"
            before = json.loads((root / "agents/codex.json").read_text())
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "orch-task", "--agent", "codex"]), 2)
            self.assertEqual(json.loads((root / "agents/codex.json").read_text()), before)
            self.assertIsNone(json.loads((root / "tasks/orch-task.json").read_text()).get("agent"))
            self.assertEqual(main(["end", "--workspace", tmp, "--agent", "codex", "--task-id", "manual-task"]), 0)
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "orch-task", "--agent", "codex"]), 0)

    def test_task_track_fills_missing_tracking_so_an_old_design_task_can_be_assigned(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                                   "--title", "Test", "--requirement", "Do thing"]), 0)
            self.assertEqual(main(["task-create", "--workspace", tmp, "--task-id", "task-1",
                                   "--plan-id", "plan-1", "--summary", "Summary", "--goal", "Goal"]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)
            path = Path(tmp) / ".agent-workflow/state/tasks/task-1.json"
            task = json.loads(path.read_text())
            task["phase"] = "docs"
            task.pop("lifecycle_status", None)
            task.pop("next_action", None)
            path.write_text(json.dumps(task))
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "task-1", "--agent", "codex"]), 2)
            self.assertEqual(main(["task-track", "--workspace", tmp, "--task-id", "task-1",
                                   "--lifecycle-status", "continue", "--next-action", " "]), 2)
            self.assertEqual(main(["task-track", "--workspace", tmp, "--task-id", "task-1",
                                   "--lifecycle-status", "continue", "--next-action", "token=sk-" + "a" * 40]), 2)
            self.assertEqual(main(["task-track", "--workspace", tmp, "--task-id", "task-1",
                                   "--lifecycle-status", "continue", "--next-action", "設計を続ける"]), 0)
            tracked = json.loads(path.read_text())
            self.assertEqual((tracked["lifecycle_status"], tracked["next_action"]), ("continue", "設計を続ける"))
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "task-1", "--agent", "codex"]), 0)
            self.assertEqual(main(["task-track", "--workspace", tmp, "--task-id", "task-1",
                                   "--lifecycle-status", "paused", "--next-action", "x"]), 2)
            (path.parent / "task-2.json").write_text(json.dumps({"task_id": "task-2", "plan_id": "plan-1",
                                                                  "phase": "coding", "state": "idle", "task_status": "ready"}))
            self.assertEqual(main(["task-track", "--workspace", tmp, "--task-id", "task-2",
                                   "--lifecycle-status", "paused", "--next-action", "x"]), 2)  # not a design task

    def test_stale_coding_task_can_be_released_and_reassigned_with_its_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                                   "--title", "Test", "--requirement", "Do thing"]), 0)
            self.assertEqual(main(["task-create", "--workspace", tmp, "--task-id", "task-1",
                                   "--plan-id", "plan-1", "--summary", "Summary", "--goal", "Goal"]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "task-1", "--agent", "codex"]), 0)
            root = Path(tmp) / ".agent-workflow/state"
            path = root / "tasks/task-1.json"
            task = json.loads(path.read_text())
            task.update({"phase": "coding", "state": "stale", "branch": "feat/x", "stale_at": "2026-12-30T00:00:00+00:00"})
            path.write_text(json.dumps(task))
            self.assertEqual(main(["unassign", "--workspace", tmp, "--task-id", "task-1"]), 0)
            released = json.loads(path.read_text())
            self.assertIsNone(released["agent"])
            self.assertEqual((released["state"], released["task_status"]), ("idle", "ready"))
            self.assertEqual(released["branch"], "feat/x")
            self.assertEqual(released["released_from"]["phase"], "coding")
            self.assertNotIn("stale_at", released)
            self.assertEqual(json.loads((root / "agents/codex.json").read_text())["active_task_ids"], [])
            self.assertEqual(main(["assign", "--workspace", tmp, "--task-id", "task-1", "--agent", "claude"]), 0)
            self.assertEqual(json.loads(path.read_text())["branch"], "feat/x")

    def test_unassign_clears_current_task_but_does_not_unassign_active_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Test", "--requirement", "Do thing",
            ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1",
                "--plan-id", "plan-1", "--summary", "Summary", "--goal", "Goal",
            ]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)
            self.assertEqual(main([
                "assign", "--workspace", tmp, "--task-id", "task-1", "--agent", "codex",
            ]), 0)
            root = Path(tmp) / ".agent-workflow/state"
            assigned = json.loads((root / "tasks/task-1.json").read_text())
            self.assertEqual(main(["unassign", "--workspace", tmp, "--task-id", "task-1"]), 0)
            task = json.loads((root / "tasks/task-1.json").read_text())
            agent = json.loads((root / "agents/codex.json").read_text())
            self.assertIsNone(task["agent"])
            self.assertNotIn("assignment_id", task)
            self.assertEqual(main(["heartbeat", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                                   "--assignment-id", assigned["assignment_id"]]), 2)
            self.assertEqual(main(["checkpoint", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                                   "--assignment-id", assigned["assignment_id"]]), 2)
            self.assertEqual((task["phase"], task["state"], task["task_status"]), ("docs", "idle", "ready"))
            self.assertEqual(agent["active_task_ids"], [])
            self.assertNotIn("current_task_id", agent)

    def test_reconcile_repairs_task_and_agent_sides_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Test", "--requirement", "Do thing",
            ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1",
                "--plan-id", "plan-1", "--summary", "Summary", "--goal", "Goal",
            ]), 0)
            root = Path(tmp) / ".agent-workflow/state"
            task_path = root / "tasks/task-1.json"
            task = json.loads(task_path.read_text())
            task.update({"phase": "assigned", "state": "busy", "task_status": "in_progress"})
            atomic_write(task_path, task)
            atomic_write(root / "agents/codex.json", {
                "agent": "codex", "active_task_ids": ["task-1"], "current_task_id": "task-1",
            })
            self.assertEqual(main(["reconcile", "--workspace", tmp]), 0)
            task = json.loads((root / "tasks/task-1.json").read_text())
            self.assertEqual(task["agent"], "codex")
            self.assertEqual(json.loads((root / "agents/codex.json").read_text())["active_task_ids"], ["task-1"])
            self.assertEqual(main(["reconcile", "--workspace", tmp]), 0)

    def test_reconcile_does_not_resurrect_pipeline_task_after_unassign_side_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Test", "--requirement", "Do thing",
            ]), 0)
            self.assertEqual(main([
                "task-create", "--workspace", tmp, "--task-id", "task-1",
                "--plan-id", "plan-1", "--summary", "Summary", "--goal", "Goal",
            ]), 0)
            root = Path(tmp) / ".agent-workflow/state"
            task_path = root / "tasks/task-1.json"
            task = json.loads(task_path.read_text())
            task["agent"] = None
            task["phase"] = "docs"
            task["state"] = "idle"
            task["task_status"] = "ready"
            atomic_write(task_path, task)
            atomic_write(root / "agents/codex.json", {
                "agent": "codex", "active_task_ids": ["task-1"], "current_task_id": "task-1",
            })
            self.assertEqual(main(["reconcile", "--workspace", tmp]), 0)
            repaired_task = json.loads(task_path.read_text())
            repaired_agent = json.loads((root / "agents/codex.json").read_text())
            self.assertIsNone(repaired_task["agent"])
            self.assertEqual(repaired_agent["active_task_ids"], [])

    def test_reconcile_does_not_restore_fenced_unassigned_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            atomic_write(root / "tasks/task-1.json", {
                "task_id": "task-1", "agent": None, "assignment_contract": 2,
                "assignment_id": "old-id",
                "phase": "assigned", "state": "busy", "task_status": "in_progress",
            })
            atomic_write(root / "agents/codex.json", {
                "agent": "codex", "active_task_ids": ["task-1"], "current_task_id": "task-1",
            })
            before = json.loads((root / "tasks/task-1.json").read_text())
            base = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                    "--assignment-id", "old-id"]
            for command in ("begin", "update", "heartbeat", "test", "end", "checkpoint"):
                args = [command, *base]
                if command == "begin":
                    args.extend(["--phase", "coding"])
                self.assertEqual(main(args), 2, command)
            self.assertEqual(json.loads((root / "tasks/task-1.json").read_text()), before)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["reconcile", "--workspace", tmp]), 0)
            self.assertTrue(any("unowned but not assignable" in warning for warning in json.loads(output.getvalue())["warnings"]))
            self.assertIsNone(json.loads((root / "tasks/task-1.json").read_text())["agent"])
            self.assertNotIn("assignment_id", json.loads((root / "tasks/task-1.json").read_text()))
            self.assertEqual(main(["heartbeat", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                                   "--assignment-id", "old-id"]), 2)
            self.assertEqual(json.loads((root / "agents/codex.json").read_text())["active_task_ids"], [])

    def test_reconcile_warns_for_unowned_waiting_task_that_assign_cannot_accept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            atomic_write(root / "tasks/waiting.json", {
                "task_id": "waiting", "agent": None, "assignment_contract": 2,
                "assignment_id": "old-id", "phase": "code_human_review",
                "state": "waiting_user", "task_status": "needs_human",
            })
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["reconcile", "--workspace", tmp]), 0)
            warnings = json.loads(output.getvalue())["warnings"]
            self.assertTrue(any("tasks/waiting.json" in warning and "state=idle" in warning for warning in warnings))
            self.assertNotIn("assignment_id", json.loads((root / "tasks/waiting.json").read_text()))

    def test_plan_approve_rejects_empty_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "plan-create", "--workspace", tmp, "--plan-id", "plan-1",
                "--title", "Empty", "--requirement", "Nothing yet",
            ]), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 2)

    def test_checkpoint_and_resume_builds_complete_restart_handoff_without_changing_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *args, "--phase", "coding", "--branch", "feature/x", "--pr", "12", "--repo", "example/product"]), 0)
            self.assertEqual(main(["checkpoint", *args, "--next-action", "run tests"]), 0)
            checkpoint = Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json"
            self.assertTrue(checkpoint.exists())
            data = json.loads(checkpoint.read_text())
            self.assertEqual(data["next_action"], "run tests")
            self.assertEqual(data["branch"], "feature/x")
            self.assertEqual(data["pr"], 12)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["resume", "--workspace", tmp]), 0)
            candidate = json.loads(output.getvalue())["resume_candidates"][0]
            self.assertTrue(candidate["auto_resume"])
            self.assertIn("task_id: task-1", candidate["prompt"])
            self.assertIn("branch: feature/x", candidate["prompt"])
            self.assertIn("next action: run tests", candidate["prompt"])
            self.assertIn("前のセッションで担当していた作業内容", candidate["prompt"])
            self.assertIn("自分が担当したPR、commit、review結果", candidate["prompt"])
            self.assertIn("docs/**とAGENTS.md", candidate["prompt"])
            self.assertIn("agent-context.jsonが存在する場合", candidate["prompt"])
            self.assertIn("needs_humanとして報告", candidate["prompt"])
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-1.json").read_text())
            self.assertEqual(task["phase"], "coding")
            self.assertEqual(task["task_status"], "in_progress")

    def test_resume_uses_isolated_state_root_from_environment(self):
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as isolated:
            previous = os.environ.get("AGENT_WORKFLOW_STATE_ROOT")
            os.environ["AGENT_WORKFLOW_STATE_ROOT"] = isolated
            try:
                args = ["--workspace", workspace, "--agent", "codex", "--task-id", "task-1"]
                self.assertEqual(main(["begin", *args, "--phase", "coding", "--goal", "resume me"]), 0)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(main(["resume", "--workspace", workspace]), 0)
                data = json.loads(output.getvalue())
                self.assertEqual(data["resume_candidates"][0]["task_id"], "task-1")
                self.assertFalse((Path(workspace) / ".agent-workflow").exists())
            finally:
                if previous is None:
                    os.environ.pop("AGENT_WORKFLOW_STATE_ROOT", None)
                else:
                    os.environ["AGENT_WORKFLOW_STATE_ROOT"] = previous

    def test_resume_does_not_auto_resume_assignment_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *args, "--phase", "assigned", "--task-status", "ready", "--state", "idle"]), 0)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["resume", "--workspace", tmp]), 0)
            candidate = json.loads(output.getvalue())["resume_candidates"][0]
            self.assertFalse(candidate["auto_resume"])
            self.assertIn("assignment is pending", candidate["warning"][0])

    def test_resume_requires_branch_for_active_code_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *args, "--phase", "coding"]), 0)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["resume", "--workspace", tmp]), 0)
            candidate = json.loads(output.getvalue())["resume_candidates"][0]
            self.assertFalse(candidate["auto_resume"])
            self.assertTrue(any("no recorded branch" in item for item in candidate["warning"]))

    def test_new_assignment_uses_start_prompt_without_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "tasks").mkdir(parents=True)
            atomic_write(root / "tasks/task-1.json", {
                "task_id": "task-1", "agent": "codex", "phase": "assigned",
                "state": "busy", "task_status": "in_progress", "goal": "start work",
            })
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["resume", "--workspace", tmp]), 0)
            candidate = json.loads(output.getvalue())["resume_candidates"][0]
            self.assertTrue(candidate["auto_resume"])
            self.assertEqual(candidate["resume_kind"], "start")
            self.assertIn("新しく割り当てられたtask", candidate["prompt"])

    def test_superseded_task_is_never_auto_resumed(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *args, "--phase", "coding", "--branch", "feat/old"]), 0)
            path = Path(tmp) / ".agent-workflow/state/tasks/task-1.json"
            task = json.loads(path.read_text())
            task["superseded_by"] = "task-1-r1"
            atomic_write(path, task)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["resume", "--workspace", tmp]), 0)
            candidate = json.loads(output.getvalue())["resume_candidates"][0]
            self.assertFalse(candidate["auto_resume"])
            self.assertTrue(any("superseded" in item for item in candidate["warning"]))

    def test_begin_and_test_events_create_checkpoint_but_heartbeat_does_not_change_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *args, "--phase", "coding", "--goal", "goal"]), 0)
            checkpoint = Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json"
            self.assertTrue(checkpoint.exists())
            first_inode = checkpoint.stat().st_ino
            self.assertEqual(main(["heartbeat", *args]), 0)
            self.assertEqual(checkpoint.stat().st_ino, first_inode)
            self.assertEqual(main(["test", *args, "--test-status", "passed", "--test-summary", "unit"]), 0)
            self.assertNotEqual(checkpoint.stat().st_ino, first_inode)

    def test_automatic_checkpoint_keeps_manual_next_action_and_recovers_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *args, "--phase", "coding", "--goal", "goal"]), 0)
            self.assertEqual(main(["checkpoint", *args, "--next-action", "manual next"]), 0)
            checkpoint = Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json"
            self.assertEqual(main(["update", *args, "--branch", "feature/x"]), 0)
            self.assertEqual(json.loads(checkpoint.read_text())["next_action"], "manual next")
            checkpoint.write_text("not json")
            self.assertEqual(main(["update", *args, "--pr", "1", "--repo", "example/product"]), 0)
            data = json.loads(checkpoint.read_text())
            self.assertEqual(data["next_action"], "goal")

    def test_end_writes_final_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *args, "--phase", "coding"]), 0)
            self.assertEqual(main(["end", *args]), 0)
            data = json.loads((Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json").read_text())
            self.assertEqual(data["task_status"], "done")
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-1.json").read_text())
            self.assertEqual(task["completed_at"], task["updated_at"])

    def test_checkpoint_rejects_unknown_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "checkpoint", "--workspace", tmp, "--agent", "codex", "--task-id", "missing",
            ]), 2)

    def test_assigned_task_rejects_missing_or_superseded_assignment_on_all_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "tasks").mkdir(parents=True)
            task_path = root / "tasks/task-1.json"
            atomic_write(task_path, {"task_id": "task-1", "phase": "assigned", "state": "idle",
                                     "task_status": "ready"})
            self.assertEqual(main(["assign", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]), 0)
            assigned = json.loads(task_path.read_text())
            assignment_id = assigned["assignment_id"]
            self.assertEqual(assigned["assignment_contract"], 2)
            base = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *base, "--phase", "coding"]), 2)
            self.assertEqual(main(["heartbeat", *base, "--assignment-id", "obsolete"]), 2)
            self.assertEqual(main(["end", *base, "--assignment-id", "obsolete"]), 2)
            self.assertEqual(main(["checkpoint", *base, "--assignment-id", "obsolete"]), 2)
            self.assertEqual(main(["heartbeat", "--workspace", tmp, "--agent", "claude",
                                   "--task-id", "task-1", "--assignment-id", assignment_id]), 2)
            self.assertEqual(json.loads(task_path.read_text()), assigned)
            self.assertEqual(main(["begin", *base, "--assignment-id", assignment_id,
                                   "--phase", "coding"]), 0)
            resumed = io.StringIO()
            with contextlib.redirect_stdout(resumed):
                self.assertEqual(main(["resume", "--workspace", tmp, "--task-id", "task-1"]), 0)
            self.assertIn(f"--assignment-id {assignment_id}",
                          json.loads(resumed.getvalue())["resume_candidates"][0]["prompt"])
            self.assertEqual(main(["checkpoint", *base, "--assignment-id", assignment_id]), 0)
            current = json.loads(task_path.read_text())
            current["assignment_id"] = "replacement"
            atomic_write(task_path, current)
            self.assertEqual(main(["heartbeat", *base, "--assignment-id", assignment_id]), 2)
            self.assertEqual(main(["end", *base, "--assignment-id", assignment_id]), 2)
            self.assertEqual(main(["checkpoint", *base, "--assignment-id", assignment_id]), 2)
            self.assertEqual(json.loads(task_path.read_text()), current)

    def test_manual_checkpoint_recovers_corrupt_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *args, "--phase", "coding", "--goal", "goal"]), 0)
            checkpoint = Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json"
            checkpoint.write_text("not json")
            self.assertEqual(main(["checkpoint", *args, "--next-action", "recover"]), 0)
            self.assertEqual(json.loads(checkpoint.read_text())["next_action"], "recover")

    def test_checkpoint_prune_is_dry_run_and_skips_active_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *args, "--phase", "coding"]), 0)
            result = main(["checkpoint-prune", "--workspace", tmp, "--older-than", "0s"])
            self.assertEqual(result, 0)
            self.assertTrue((Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json").exists())
            output_path = Path(tmp) / ".agent-workflow/state/tasks/task-1.json"
            record = json.loads(output_path.read_text())
            record["state"] = "done"
            record["phase"] = "done"
            record["task_status"] = "done"
            output_path.write_text(json.dumps(record))
            import os
            os.utime(Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json", (1, 1))
            self.assertEqual(main(["checkpoint-prune", "--workspace", tmp, "--older-than", "0s", "--apply"]), 0)
            self.assertFalse((Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json").exists())

    def test_checkpoint_prune_skips_unknown_task_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state"
            (root / "checkpoints").mkdir(parents=True)
            (root / "tasks").mkdir()
            (root / "tasks/task-1.json").write_text("[]")
            (root / "checkpoints/task-1.json").write_text("checkpoint")
            self.assertEqual(main(["checkpoint-prune", "--workspace", tmp, "--older-than", "0s", "--apply"]), 0)
            self.assertTrue((root / "checkpoints/task-1.json").exists())

    def test_begin_and_heartbeat_write_separate_atomic_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            self.assertEqual(main([
                "begin", "--workspace", str(workspace), "--agent", "codex", "--task-id", "task-1",
                "--repo", "aidabo/example", "--repo-dir", "example", "--phase", "docs",
                "--goal", "write a plan",
            ]), 0)
            task = json.loads((workspace / ".agent-workflow/state/tasks/task-1.json").read_text())
            agent = json.loads((workspace / ".agent-workflow/state/agents/codex.json").read_text())
            self.assertEqual(task["task_status"], "in_progress")
            self.assertEqual(task["state"], "busy")
            self.assertEqual(main([
                "heartbeat", "--workspace", str(workspace), "--agent", "codex", "--task-id", "task-1",
            ]), 0)
            self.assertTrue(json.loads((workspace / ".agent-workflow/state/agents/codex.json").read_text())["heartbeat_at"])

    def test_rejects_path_traversal_and_secret_like_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "../codex", "--task-id", "task-1"]), 2)
            fake_key = "AKIA" + "0" * 16
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--goal", fake_key]), 2)

    def test_parallel_tasks_keep_independent_task_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "one", "--phase", "coding", "--branch", "old", "--pr", "1", "--repo", "example/product"]), 0)
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "two", "--phase", "docs"]), 0)
            agent = json.loads((Path(tmp) / ".agent-workflow/state/agents/codex.json").read_text())
            one = json.loads((Path(tmp) / ".agent-workflow/state/tasks/one.json").read_text())
            two = json.loads((Path(tmp) / ".agent-workflow/state/tasks/two.json").read_text())
            self.assertEqual(agent["active_task_ids"], ["one", "two"])
            self.assertEqual(agent["current_task_id"], "two")
            self.assertEqual(one["branch"], "old")
            self.assertEqual(one["pr"], 1)
            self.assertEqual(two["task_id"], "two")
            self.assertEqual(main(["end", "--workspace", tmp, "--agent", "codex", "--task-id", "one"]), 0)
            agent = json.loads((Path(tmp) / ".agent-workflow/state/agents/codex.json").read_text())
            self.assertEqual(agent["active_task_ids"], ["two"])
            self.assertEqual(agent["current_task_id"], "two")

    def test_completed_task_cannot_be_updated(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--phase", "coding"]), 0)
            self.assertEqual(main(["end", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]), 0)
            self.assertEqual(main(["test", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--test-status", "passed"]), 2)

    def test_rejects_invalid_state_combination(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--phase", "done"]), 2)

    def test_sweep_stale_has_599_600_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow" / "state"
            heartbeat = "2025-01-01T00:00:00+00:00"
            path = root / "tasks" / "task-1.json"
            atomic_write(path, {"task_id": "task-1", "agent": "codex", "state": "busy", "heartbeat_at": heartbeat})
            current = datetime(2025, 1, 1, 0, 9, 59, tzinfo=timezone.utc)
            self.assertEqual(sweep_stale(root, 600, 60, current), [])
            current = datetime(2025, 1, 1, 0, 10, 0, tzinfo=timezone.utc)
            self.assertEqual(sweep_stale(root, 600, 60, current), ["task-1"])
            self.assertEqual(json.loads(path.read_text())["state"], "stale")

    def test_sweep_marks_busy_in_progress_task_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agent-workflow/state/tasks"
            root.mkdir(parents=True)
            path = root / "active.json"
            path.write_text(json.dumps({
                "task_id": "active", "state": "busy", "task_status": "in_progress",
                "heartbeat_at": "2025-01-01T00:00:00+00:00",
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["sweep", "--workspace", tmp, "--now", "2025-01-01T00:20:00+00:00"]), 0)
            self.assertEqual(json.loads(path.read_text())["state"], "stale")

    def test_sweep_validates_heartbeat_ratio_and_naive_now(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["sweep", "--workspace", tmp, "--heartbeat-interval-seconds", "120", "--stale-after-seconds", "600"]), 2)
            self.assertEqual(main(["sweep", "--workspace", tmp, "--heartbeat-interval-seconds", "120", "--stale-after-seconds", "1200", "--now", "2025-01-01T00:00:00"]), 0)

    def test_state_directories_are_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--phase", "docs"]), 0)
            root = Path(tmp) / ".agent-workflow"
            self.assertEqual((root / "state").stat().st_mode & 0o777, 0o700)
            self.assertEqual((root / "state/tasks").stat().st_mode & 0o777, 0o700)
            self.assertEqual((root / "state/tasks/task-1.json").stat().st_mode & 0o777, 0o600)

    def test_rejects_phase_status_mismatch_after_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--phase", "coding"]), 0)
            self.assertEqual(main(["update", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--task-status", "ready_for_review"]), 2)
            self.assertEqual(main(["end", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]), 0)
            self.assertEqual(main(["update", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--phase", "coding"]), 2)

    def test_phase_and_state_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--phase", "docs_human_review", "--task-status", "ready_for_review", "--state", "busy"]), 2)
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--phase", "docs_human_review", "--task-status", "ready_for_review", "--state", "waiting_user"]), 0)

    def test_review_evidence_is_recorded_on_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]
            self.assertEqual(main(["begin", *args, "--phase", "coding"]), 0)
            self.assertEqual(main(["update", *args, "--review-status", "changes_requested", "--review-summary", "Fix test"]), 0)
            self.assertEqual(main(["update", *args, "--review-summary", "Fix test 2"]), 0)
            self.assertEqual(main(["heartbeat", *args]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-1.json").read_text())
            self.assertEqual(task["review"]["status"], "changes_requested")
            self.assertEqual(task["review"]["summary"], "Fix test 2")
            checkpoint = json.loads((Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json").read_text())
            self.assertEqual(checkpoint["review"]["status"], "changes_requested")

    def test_first_status_update_records_created_at_for_legacy_task_linking(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main([
                "update", "--workspace", tmp, "--agent", "codex", "--task-id", "legacy-task",
                "--phase", "code_human_review", "--state", "waiting_user",
                "--task-status", "ready_for_review", "--repo", "owner/repo", "--branch", "feat/legacy",
            ]), 0)
            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/legacy-task.json").read_text())
            self.assertTrue(task["created_at"])

    def test_heartbeat_preserves_human_state_and_recovers_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1", "--phase", "docs_human_review", "--task-status", "ready_for_review", "--state", "waiting_user"]), 0)
            self.assertEqual(main(["heartbeat", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]), 0)
            task_path = Path(tmp) / ".agent-workflow/state/tasks/task-1.json"
            self.assertEqual(json.loads(task_path.read_text())["state"], "waiting_user")
            record = json.loads(task_path.read_text())
            record["state"] = "stale"
            record["previous_state"] = "waiting_user"
            task_path.write_text(json.dumps(record))
            self.assertEqual(main(["heartbeat", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1"]), 0)
            self.assertEqual(json.loads(task_path.read_text())["state"], "waiting_user")
            self.assertEqual(main(["begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-2", "--phase", "docs_review"]), 0)


class ContextTests(unittest.TestCase):
    def test_available_images_lists_latest_twenty_regular_image_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / f"Screenshot_{index}.png" for index in range(22)]
            for index, path in enumerate(paths):
                path.write_bytes(b"image")
                os.utime(path, (index + 1, index + 1))
            text_file = root / "notes.txt"
            text_file.write_text("not an image")
            symlink = root / "Screenshot_link.png"
            symlink.symlink_to(paths[-1])

            result = available_images([str(root)])

        image_paths = [entry["path"] for entry in result]
        self.assertEqual(len(image_paths), 20)
        self.assertEqual(image_paths[0], str(paths[-1]))
        self.assertNotIn(str(paths[0]), image_paths)
        self.assertNotIn(str(symlink), image_paths)
        self.assertFalse(any(path.endswith("notes.txt") for path in image_paths))

    def test_merges_defaults_project_and_task_and_denies_sensitive_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "images").mkdir()
            (root / "Screenshot.png").write_text("placeholder")
            config = root / "context.json"
            config.write_text(json.dumps({
                "workspace_root": str(root),
                "default_reference_dirs": ["docs"],
                "projects": {"app": {"screenshot_dirs": ["images"]}},
            }))
            task = root / "task.json"
            task.write_text(json.dumps({"screenshots": ["Screenshot.png"], "reference_dirs": ["docs"]}))
            result = resolve_context(config, "app", str(task))
            self.assertEqual(result["reference_dirs"], [str(root / "docs")])
            self.assertEqual(result["screenshots"], [str(root / "Screenshot.png")])

            for sensitive in (".env.local", "credentials.json", "secrets.yaml", "secret", "credential", ".ssh"):
                sensitive_path = root / sensitive
                if sensitive in {".ssh"}:
                    sensitive_path.mkdir()
                else:
                    sensitive_path.write_text("x")
                config.write_text(json.dumps({"workspace_root": str(root), "default_reference_dirs": [sensitive]}))
                with self.assertRaises(ValueError):
                    resolve_context(config, None, None)

    def test_task_repo_dir_overrides_project_and_is_expanded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "project-repo").mkdir()
            (root / "task-repo").mkdir()
            config = root / "context.json"
            config.write_text(json.dumps({
                "workspace_root": "${WORKSPACE}",
                "projects": {"app": {"repo_dir": "${WORKSPACE}/project-repo"}},
            }))
            task = root / "task.json"
            task.write_text(json.dumps({"repo_dir": "${WORKSPACE}/task-repo"}))
            old_workspace = os.environ.get("WORKSPACE")
            os.environ["WORKSPACE"] = str(root)
            try:
                result = resolve_context(config, "app", str(task))
            finally:
                if old_workspace is None:
                    os.environ.pop("WORKSPACE", None)
                else:
                    os.environ["WORKSPACE"] = old_workspace
            self.assertEqual(result["repo_dir"], str(root / "task-repo"))

    def test_external_nonsecret_reference_returns_warning(self):
        with tempfile.TemporaryDirectory() as workspace_tmp, tempfile.TemporaryDirectory() as external_tmp:
            workspace = Path(workspace_tmp)
            external = Path(external_tmp)
            config = workspace / "context.json"
            config.write_text(json.dumps({
                "workspace_root": str(workspace),
                "allow_external_nonsecret": True,
                "default_reference_dirs": [str(external)],
            }))
            result = resolve_context(config, None, None)
            self.assertEqual(result["reference_dirs"], [str(external)])
            self.assertTrue(result["warnings"])



class PaneClassifyTests(unittest.TestCase):
    """agent-notify/status.py classify: input prompt / busy marker per CLI."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("agent_notify_status_classify", ROOT / "agent-notify/status.py")
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def classify(self, screen: str) -> str:
        with patch.object(self.mod, "run", return_value=screen):
            return self.mod.classify("%1", "gemini")

    def test_gemini_prompt_idle_typing_and_busy(self):
        # Made-up captures shaped like gemini-cli's InputPrompt ("> " + dim placeholder)
        # and LoadingIndicator ("(esc to cancel, 3s)").
        box = "\u2500" * 40
        idle = f"{box}\n >   \x1b[2mType your message or @path/to/file\x1b[0m\n ~/repo   no sandbox   gemini-2.5-pro\n"
        self.assertEqual(self.classify(idle), "idle")
        self.assertEqual(self.classify(f"{box}\n > fix the test\n ~/repo\n"), "typing")
        # placeholder in a gray colour (not dim) is still empty
        self.assertEqual(self.classify(f"{box}\n >   \x1b[90mType your message or @path/to/file\x1b[39m\n"), "idle")
        busy = f"\u280b Reading files (esc to cancel, 3s)\n{box}\n >   \x1b[2mType your message\x1b[0m\n"
        self.assertEqual(self.classify(busy), "busy")
        self.assertEqual(self.classify("Allow execution?\n\u25cf 1. Yes\n"), "attention")


if __name__ == "__main__":
    unittest.main()
