import json
from contextlib import redirect_stdout
from io import StringIO
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.orchestrator_queue import enqueue, execute, inspect_command, cancel_queued_command, process_once, resolve_auto_assign_agents, _next_instruction, _process_identity, _processing_owner_alive
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

ADAPTER_LOADER = SourceFileLoader("agent_orchestrator_adapter", str(ROOT / "bin/agent-orchestrator-adapter"))
ADAPTER_SPEC = spec_from_loader("agent_orchestrator_adapter", ADAPTER_LOADER)
ADAPTER = module_from_spec(ADAPTER_SPEC)
assert ADAPTER_SPEC.loader is not None
ADAPTER_SPEC.loader.exec_module(ADAPTER)
from agent_workflow.status import state_root


class OrchestratorQueueTests(unittest.TestCase):
    def test_command_inspection_is_read_only_and_cancelled_work_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            self.assertEqual(ADAPTER.normalize("@orch command cmd-1"), ("command", {"command_id": "cmd-1"}))
            self.assertEqual(ADAPTER.normalize("@orch cancel cmd-1"), ("cancel", {"command_id": "cmd-1"}))
            self.assertEqual(ADAPTER.normalize('@orch plan "検索結果をCSVでexportする"'),
                             ("plan", {"title": "検索結果をCSVでexportする"}))
            self.assertEqual(ADAPTER.normalize('@orch plan "CSV export" --requirement-id req-001'),
                             ("plan", {"title": "CSV export", "requirement_id": "req-001"}))
            self.assertEqual(ADAPTER.normalize('@orch plan "approve the export flow"'),
                             ("plan", {"title": "approve the export flow"}))
            self.assertEqual(ADAPTER.normalize("@orch plan --title approve"),
                             ("plan", {"title": "approve"}))
            with self.assertRaisesRegex(ValueError, "approve requires PLAN_ID"):
                ADAPTER.normalize("@orch plan approve")
            self.assertEqual(ADAPTER.normalize("@orch plan approve plan-1 extra"),
                             ("plan", {"title": "approve plan-1 extra"}))
            queued = enqueue(workspace, root, "codex", "plan", {}, "cancel-key")
            before = json.loads((root / "orchestrator/commands" / f"{queued['command_id']}.json").read_text())
            self.assertEqual(inspect_command(root, queued["command_id"])["state"], "queued")
            self.assertEqual(json.loads((root / "orchestrator/commands" / f"{queued['command_id']}.json").read_text()), before)

            cancelled = cancel_queued_command(root, queued["command_id"], "codex")
            self.assertEqual(cancelled["state"], "cancelled")
            self.assertEqual(process_once(root), [])
            command = json.loads((root / "orchestrator/commands" / f"{queued['command_id']}.json").read_text())
            index = json.loads((root / "orchestrator/idempotency/cancel-key.json").read_text())
            self.assertEqual(command["state"], "cancelled")
            self.assertEqual(index["state"], "cancelled")
            self.assertFalse((root / "plans").exists())
            self.assertEqual(enqueue(workspace, root, "codex", "plan", {}, "cancel-key")["state"], "cancelled")
            self.assertEqual(cancel_queued_command(root, queued["command_id"], "codex"), cancelled)

    def test_adapter_runs_command_and_cancel_without_controller(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            queued = enqueue(workspace, root, "codex", "plan", {}, "adapter-cancel-key")
            command_id = queued["command_id"]
            common = [sys.executable, str(ROOT / "bin/agent-orchestrator-adapter"),
                      "--workspace", str(workspace), "--actor", "codex", "--idempotency-key", "unused"]
            cancelled = subprocess.run([*common, "@orch", "cancel", command_id], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(cancelled.stdout)["state"], "cancelled")
            inspected = subprocess.run([*common, "@orch", "command", command_id], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(inspected.stdout)["result"]["command"]["state"], "cancelled")

    def test_command_inspection_reads_result_when_queue_file_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            queued = enqueue(workspace, root, "codex", "status", {}, "result-only-key")
            self.assertEqual(process_once(root)[0]["state"], "succeeded")
            (root / "orchestrator/commands" / f"{queued['command_id']}.json").unlink()
            self.assertEqual(inspect_command(root, queued["command_id"])["state"], "succeeded")

    def test_provider_initial_command_allows_inspection_but_rejects_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            fake_bin = workspace / "bin"
            fake_bin.mkdir()
            fake_codex = fake_bin / "codex"
            fake_codex.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
            fake_codex.chmod(0o755)
            env = dict(os.environ)
            env.update({"PATH": f"{fake_bin}:{env.get('PATH', '')}", "WORKSPACE": str(workspace),
                        "AGENT_WORKFLOW_HOME": str(ROOT),
                        "AGENT_ORCHESTRATOR_INITIAL_COMMAND": "@orch command cmd-1"})
            allowed = subprocess.run([str(ROOT / "bin/agent-orchestrator-provider"), "codex"],
                                      capture_output=True, text=True, env=env, check=True)
            self.assertIn("@orch command cmd-1", allowed.stdout)
            env["AGENT_ORCHESTRATOR_INITIAL_COMMAND"] = "@orch cancel cmd-1"
            rejected = subprocess.run([str(ROOT / "bin/agent-orchestrator-provider"), "codex"],
                                      capture_output=True, text=True, env=env, check=False)
            self.assertEqual(rejected.returncode, 64)
            self.assertIn("refusing non-read-only", rejected.stderr)

    def test_process_once_does_not_overwrite_a_terminal_command_with_stale_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            queued = enqueue(workspace, root, "codex", "status", {}, "terminal-race-key")
            command_path = root / "orchestrator/commands" / f"{queued['command_id']}.json"

            def complete_as_cancelled(_root, _command):
                current = json.loads(command_path.read_text())
                current.update({"state": "cancelled", "result": {"state": "cancelled"}})
                current.pop("lease_until", None)
                current.pop("processing_pid", None)
                current.pop("processing_pid_start", None)
                current.pop("processing_token", None)
                command_path.write_text(json.dumps(current))
                (root / "orchestrator/idempotency/terminal-race-key.json").write_text(
                    json.dumps({"command_id": queued["command_id"], "state": "cancelled"})
                )
                return {"state": "succeeded", "result": {"unexpected": True}}

            with patch("agent_workflow.orchestrator_queue.execute", side_effect=complete_as_cancelled):
                self.assertEqual(process_once(root), [])
            command = json.loads(command_path.read_text())
            self.assertEqual(command["state"], "cancelled")
            self.assertEqual(command["result"], {"state": "cancelled"})

    def test_cancel_rejects_processing_and_completed_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            queued = enqueue(workspace, root, "codex", "status", {}, "state-key")
            path = root / "orchestrator/commands" / f"{queued['command_id']}.json"
            command = json.loads(path.read_text())
            command["state"] = "processing"
            command["lease_until"] = time.time() - 1
            command["processing_pid"] = os.getpid()
            path.write_text(json.dumps(command))
            with self.assertRaisesRegex(ValueError, "state=processing"):
                cancel_queued_command(root, queued["command_id"], "codex")
            summary = execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})["queue_summary"]
            self.assertEqual(summary["expired_processing"], 1)
            self.assertEqual(summary["stale_processing"], 0)
            self.assertEqual(summary["expired_processing_command_ids"], [queued["command_id"]])
            self.assertEqual(process_once(root), [])
            command["state"] = "succeeded"
            path.write_text(json.dumps(command))
            with self.assertRaisesRegex(ValueError, "state=succeeded"):
                cancel_queued_command(root, queued["command_id"], "codex")

    def test_processing_owner_identity_rejects_pid_reuse_and_zombie(self):
        pid = os.getpid()
        identity = _process_identity(pid)
        self.assertIsNotNone(identity)
        command = {"processing_pid": pid, "processing_pid_start": identity[1]}
        self.assertTrue(_processing_owner_alive(command))
        command["processing_pid_start"] = "different-start-time"
        self.assertFalse(_processing_owner_alive(command))
        with patch("agent_workflow.orchestrator_queue._process_identity", return_value=("Z", identity[1])):
            self.assertFalse(_processing_owner_alive({"processing_pid": pid, "processing_pid_start": identity[1]}))

    def test_expired_abandoned_processing_command_is_stale_and_cancellable(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            queued = enqueue(workspace, root, "codex", "plan", {}, "orphan-key")
            path = root / "orchestrator/commands" / f"{queued['command_id']}.json"
            command = json.loads(path.read_text())
            command.update({"state": "processing", "lease_until": time.time() - 1,
                           "processing_at": time.time() - 60, "processing_pid": 99999999,
                           "processing_token": "dead-owner"})
            path.write_text(json.dumps(command))

            summary = execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})["queue_summary"]
            self.assertEqual(summary["stale_processing"], 1)
            self.assertEqual(summary["stale_processing_command_ids"], [queued["command_id"]])
            self.assertEqual(cancel_queued_command(root, queued["command_id"], "codex")["state"], "cancelled")
            self.assertEqual(process_once(root), [])
            self.assertFalse((root / "plans").exists())

    def test_status_summarizes_stale_queued_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            queued = enqueue(workspace, root, "codex", "status", {}, "stale-key")
            path = root / "orchestrator/commands" / f"{queued['command_id']}.json"
            command = json.loads(path.read_text())
            command["created_at"] = "2020-01-01T00:00:00+00:00"
            path.write_text(json.dumps(command))
            summary = execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})["queue_summary"]
            self.assertEqual(summary["queued"], 1)
            self.assertEqual(summary["stale_queued"], 1)
            self.assertEqual(summary["stale_command_ids"], [queued["command_id"]])

    def test_auto_assign_provider_resolution_matches_agents_yaml_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "agents.yaml").parent.mkdir(parents=True)
            (workspace / "agents.yaml").write_text("""
agents:
  - name: primary
    cli: "codex"
    brief:
      cli: deepseek
  - name: secondary
    cli: claude
""")
            previous_yaml = os.environ.pop("AGENTS_YAML", None)
            previous_assign = os.environ.pop("AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS", None)
            try:
                self.assertEqual(resolve_auto_assign_agents(root, str(workspace)), ["codex", "claude"])
                custom = workspace / "custom-agents.yaml"
                custom.write_text("agents:\n  - name: custom\n    cli: deepseek\n")
                os.environ["AGENTS_YAML"] = str(custom)
                self.assertEqual(resolve_auto_assign_agents(root, str(workspace)), ["deepseek"])
                os.environ["AGENTS_YAML"] = str(workspace / "missing-agents.yaml")
                self.assertEqual(resolve_auto_assign_agents(root, str(workspace)), [])
                unreadable = workspace / "unreadable-agents.yaml"
                unreadable.write_bytes(b"agents:\n  - cli: \xff\n")
                os.environ["AGENTS_YAML"] = str(unreadable)
                self.assertEqual(resolve_auto_assign_agents(root, str(workspace)), [])
            finally:
                if previous_yaml is not None:
                    os.environ["AGENTS_YAML"] = previous_yaml
                else:
                    os.environ.pop("AGENTS_YAML", None)
                if previous_assign is not None:
                    os.environ["AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS"] = previous_assign
                else:
                    os.environ.pop("AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS", None)

    def test_two_agent_inputs_are_durable_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            first = enqueue(workspace, root, "claude", "status", {}, "same-key")
            retry = enqueue(workspace, root, "claude", "status", {}, "same-key")
            second = enqueue(workspace, root, "codex", "tasks", {"state": "busy"}, "other-key")

            self.assertFalse(first["reused"])
            self.assertTrue(retry["reused"])
            self.assertNotEqual(first["command_id"], second["command_id"])
            processed = process_once(root)
            self.assertEqual({item["actor"] for item in processed}, {"claude", "codex"})
            for item in processed:
                result = json.loads((root / "orchestrator/results" / f"{item['command_id']}.json").read_text())
                self.assertEqual(result["state"], "succeeded")

    def test_same_idempotency_key_rejects_changed_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            enqueue(workspace, root, "claude", "status", {}, "same-key")
            with self.assertRaisesRegex(ValueError, "different payload"):
                enqueue(workspace, root, "claude", "tasks", {}, "same-key")

    def test_task_command_reads_json_state_without_mutating_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "tasks").mkdir(parents=True)
            (root / "tasks/task-1.json").write_text(json.dumps({"task_id": "task-1", "state": "busy"}))
            enqueue(workspace, root, "deepseek", "task", {"task_id": "task-1"}, "task-key")
            result = process_once(root)[0]
            self.assertEqual(result["result"]["task"]["task_id"], "task-1")
            self.assertEqual(json.loads((root / "tasks/task-1.json").read_text())["state"], "busy")

    def test_status_includes_workflow_warning_for_human_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1",
                "status": "draft",
                "updated_at": "2026-12-14T10:00:00Z",
                "ai_review": {
                    "status": "pending",
                    "fanout": {"status": "needs_human"},
                    "verifier_findings": ["missing verification-matrix.md"],
                },
            }))
            result = execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})
            self.assertIn("⚠ WARNING 人の判断が必要", result["workflow_warning"])
            self.assertIn("verification-matrix.md", result["workflow_warning"])
            self.assertTrue(result["next_instruction"]["requires_human"])

    def test_merged_docs_review_warning_points_to_plan_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan-merged.json").write_text(json.dumps({
                "plan_id": "plan-merged", "status": "draft",
                "ai_review": {"status": "needs_human", "pr_state": "MERGED", "missing_reviewers": []},
                "workflow_automation": {"blocked": {"source": "plan_review", "retryable": False,
                                                        "reason": "docs PR merged before review decision"}},
            }))
            result = execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})
            self.assertEqual(result["next_instruction"]["command"], "@orch summary --plan-id plan-merged")
            self.assertIn("review 指摘/COMMENT", result["next_instruction"]["action"])
            self.assertTrue(result["next_instruction"]["requires_human"])

    def test_review_warning_next_instruction_targets_same_newest_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = state_root(Path(tmp), None)
            plans = [
                {"plan_id": "plan-old", "status": "draft", "updated_at": "2026-01-01",
                 "ai_review": {"status": "needs_human", "pr_state": "MERGED", "missing_reviewers": []}},
                {"plan_id": "plan-new", "status": "draft", "updated_at": "2026-02-01",
                 "ai_review": {"status": "needs_human", "pr_state": "MERGED", "missing_reviewers": ["codex"]}},
            ]
            result = _next_instruction(root, [], plans, [], "review needs human")
            self.assertEqual(result["command"], "@orch summary --plan-id plan-new")
            self.assertIn("不足 review", result["action"])

    def test_non_merged_review_warning_keeps_generic_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = state_root(Path(tmp), None)
            plan = {"plan_id": "plan-dirty", "status": "draft", "updated_at": "2026-02-01",
                    "ai_review": {"status": "needs_human", "pr_state": "OPEN",
                                  "critic_findings": ["docs PR creation failed: dirty_files=docs/a.md"]}}
            result = _next_instruction(root, [], [plan], [], "docs PR creation failed: dirty_files=docs/a.md")
            self.assertEqual(result["command"], "@orch status")
            self.assertIn("dirty_files=docs/a.md", result["action"])
            self.assertNotIn("マージ済み", result["action"])

    def test_status_next_instruction_honors_review_stale_and_approval_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "status": "draft", "title": "Example",
            }))
            (root / "tasks").mkdir()
            task_path = root / "tasks/task-1.json"
            task_path.write_text(json.dumps({
                "task_id": "task-1", "plan_id": "plan-1", "state": "idle", "task_status": "ready",
            }))
            command = {"verb": "status", "workspace": str(workspace), "params": {}}
            result = execute(root, command)["next_instruction"]
            self.assertEqual(result["command"], "@orch plan approve plan-1")
            self.assertTrue(result["requires_human"])

            task_path.write_text(json.dumps({
                "task_id": "task-1", "plan_id": "plan-1", "state": "stale", "task_status": "in_progress",
            }))
            result = execute(root, command)["next_instruction"]
            self.assertEqual(result["command"], "@orch task task-1")
            self.assertTrue(result["requires_human"])

            returns = root / "returns/orchestrator"
            returns.mkdir(parents=True)
            (returns / "review-1.json").write_text(json.dumps({
                "event": "review_result", "event_id": "review-1", "task_id": "task-1",
            }))
            result = execute(root, command)["next_instruction"]
            self.assertEqual(result["actor"], "orchestrator")
            self.assertEqual(result["command"], "@orch review ack review-1")
            self.assertIn("review-1", result["action"])
            self.assertFalse(result["requires_human"])
            execute(root, {"verb": "review-ack", "workspace": str(workspace), "params": {"event_id": "review-1"}})
            self.assertEqual(execute(root, command)["next_instruction"]["command"], "@orch task task-1")

    def test_next_instruction_separates_human_stops_from_agent_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plans = [{"plan_id": "plan-1", "status": "approved"}]
            for state in ("needs_human", "waiting_user", "blocked"):
                task = {"task_id": "task-1", "plan_id": "plan-1", "state": state, "task_status": "in_progress"}
                result = _next_instruction(root, [task], plans, [], None)
                self.assertEqual((result["actor"], result["command"], result["requires_human"]),
                                 ("human", "@orch task task-1", True))
            running = {"task_id": "task-1", "plan_id": "plan-1", "state": "busy", "task_status": "in_progress", "agent": "codex"}
            result = _next_instruction(root, [running], plans, [], None)
            self.assertEqual(result["actor"], "agent")
            self.assertIn("完了を待つ", result["action"])

    def test_next_instruction_prioritizes_human_plan_action_and_rejects_invalid_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plans = [
                {"plan_id": "plan-older", "status": "draft", "updated_at": "2026-01-01"},
                {"plan_id": "plan-newer", "status": "draft", "updated_at": "2026-02-01"},
            ]
            tasks = [
                {"task_id": "task-older", "plan_id": "plan-older", "state": "idle", "task_status": "ready"},
                {"task_id": "plan-work-review-newer", "plan_id": "plan-newer", "plan_work": True,
                 "state": "busy", "task_status": "in_progress", "agent": "claude"},
            ]
            result = _next_instruction(root, tasks, plans, [], None)
            self.assertEqual(result["command"], "@orch plan approve plan-older")
            self.assertEqual(result["actor"], "human")
            review_stop = {"plan_id": "plan-stop", "status": "draft", "ai_review": {"status": "needs_human"}}
            result = _next_instruction(root, [], [review_stop], [], None)
            self.assertEqual(result["actor"], "human")
            self.assertTrue(result["requires_human"])
            result = _next_instruction(root, [{"task_id": "..", "state": "stale"}], [], [], None)
            self.assertEqual(result["command"], "@orch tasks")

    def test_next_instruction_summary_and_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(_next_instruction(root, [], [], [], None)["action"], "新しい依頼を待つ")
            (root / "requirements").mkdir()
            (root / "requirements/req-1.json").write_text(json.dumps({
                "requirement_id": "req-1", "status": "clarified", "confirmation_status": "pending",
            }))
            result = _next_instruction(root, [], [], [], None)
            self.assertEqual(result["actor"], "human")
            self.assertIsNone(result["command"])

    def test_provider_prompt_requires_a_fresh_next_instruction_without_auto_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            fake_bin = workspace / "bin"
            fake_bin.mkdir()
            fake_codex = fake_bin / "codex"
            fake_codex.write_text("#!/bin/sh\nprintf '%s' \"$1\"\n")
            fake_codex.chmod(0o755)
            env = dict(os.environ)
            env.update({"PATH": f"{fake_bin}:{env.get('PATH', '')}", "WORKSPACE": str(workspace),
                        "AGENT_WORKFLOW_HOME": str(ROOT)})
            prompt = subprocess.run([str(ROOT / "bin/agent-orchestrator-provider"), "codex"],
                                    capture_output=True, text=True, env=env, check=True).stdout
            self.assertIn("present its next_instruction", prompt)
            self.assertIn("never execute its command merely because it appears in status", prompt)
            self.assertIn("inspect its findings and checkpoint first", prompt)

    def test_status_reads_and_acknowledges_orchestrator_review_returns(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            returns = root / "returns/orchestrator"
            returns.mkdir(parents=True)
            event = {"event": "review_result", "event_id": "review-task-1", "task_id": "task-1", "kind": "review"}
            (returns / "review-task-1.json").write_text(json.dumps(event))
            result = execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})
            self.assertEqual(result["review_returns"][0]["event_id"], "review-task-1")
            acknowledged = execute(root, {"verb": "review-ack", "workspace": str(workspace), "params": {"event_id": "review-task-1"}})
            self.assertTrue(acknowledged["consumed"])
            self.assertEqual(execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})["review_returns"], [])

    def test_status_hides_review_return_after_plan_is_approved(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1",
                "status": "approved",
                "approved_at": "2026-12-23T01:00:00+00:00",
                "ai_review": {"status": "approved"},
            }))
            returns = root / "returns/orchestrator"
            returns.mkdir(parents=True)
            (returns / "review-stale.json").write_text(json.dumps({
                "event": "review_result",
                "event_id": "review-stale",
                "plan_id": "plan-1",
                "completed_at": "2026-12-23T00:59:00+00:00",
                "review": {"status": "needs_you"},
            }))
            result = execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})
            self.assertEqual(result["review_returns"], [])

    def test_status_keeps_review_return_until_plan_is_approved(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1",
                "status": "draft",
                "ai_review": {"status": "pending"},
            }))
            returns = root / "returns/orchestrator"
            returns.mkdir(parents=True)
            (returns / "review-current.json").write_text(json.dumps({
                "event": "review_result",
                "event_id": "review-current",
                "plan_id": "plan-1",
                "review": {"status": "needs_you"},
            }))
            result = execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})
            self.assertEqual(result["review_returns"][0]["event_id"], "review-current")

    def test_status_keeps_review_return_completed_after_plan_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "status": "approved",
                "approved_at": "2026-12-23T01:00:00+00:00",
                "ai_review": {"status": "approved", "updated_at": "2026-12-23T00:59:00+00:00"},
            }))
            returns = root / "returns/orchestrator"
            returns.mkdir(parents=True)
            (returns / "review-after-approval.json").write_text(json.dumps({
                "event": "review_result", "event_id": "review-after-approval", "plan_id": "plan-1",
                "completed_at": "2026-12-23T01:01:00+00:00", "review": {"status": "changes_requested"},
            }))
            result = execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})
            self.assertEqual(result["review_returns"][0]["event_id"], "review-after-approval")

    def test_status_keeps_review_return_when_approval_timestamp_is_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "status": "approved", "approved_at": "not-a-timestamp",
                "ai_review": {"status": "approved"},
            }))
            returns = root / "returns/orchestrator"
            returns.mkdir(parents=True)
            (returns / "review-invalid-time.json").write_text(json.dumps({
                "event": "review_result", "event_id": "review-invalid-time", "plan_id": "plan-1",
                "completed_at": "2026-12-23T01:01:00+00:00", "review": {"status": "needs_you"},
            }))
            result = execute(root, {"verb": "status", "workspace": str(workspace), "params": {}})
            self.assertEqual(result["review_returns"][0]["event_id"], "review-invalid-time")

    def test_review_ack_round_trip_uses_adapter_and_controller_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            returns = root / "returns/orchestrator"
            returns.mkdir(parents=True)
            (returns / "review-event.json").write_text(json.dumps({"event": "review_result", "event_id": "review-event"}))
            verb, params = ADAPTER.normalize("@orch review ack review-event")
            self.assertEqual((verb, params), ("review-ack", {"event_id": "review-event"}))
            queued = enqueue(workspace, root, "codex", verb, params, "review-ack-key")
            processed = process_once(root)
            self.assertEqual(processed[0]["state"], "succeeded")
            self.assertTrue(json.loads((root / "orchestrator/results" / f"{queued['command_id']}.json").read_text())["result"]["consumed"])

    def test_rebuilds_missing_idempotency_index_and_reclaims_expired_processing(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            first = enqueue(workspace, root, "claude", "status", {}, "recover-key")
            (root / "orchestrator/idempotency/recover-key.json").unlink()
            recovered = enqueue(workspace, root, "claude", "status", {}, "recover-key")
            self.assertEqual(first["command_id"], recovered["command_id"])
            command_path = root / "orchestrator/commands" / f"{first['command_id']}.json"
            command = json.loads(command_path.read_text())
            command.update({"state": "processing", "lease_until": time.time() - 1})
            command_path.write_text(json.dumps(command))
            processed = process_once(root)
            self.assertEqual(processed[0]["state"], "succeeded")
            index = json.loads((root / "orchestrator/idempotency/recover-key.json").read_text())
            self.assertEqual(index["state"], "succeeded")
            self.assertIsNotNone(index["result"])

    def test_malformed_command_is_quarantined(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            commands = root / "orchestrator/commands"
            commands.mkdir(parents=True)
            (commands / "bad.json").write_text("{")
            self.assertEqual(process_once(root), [])
            self.assertTrue((root / "orchestrator/quarantine/bad.json").exists())

    def test_interview_and_answer_mutate_run_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            enqueue(workspace, root, "claude", "interview", {"run_id": "run-1", "questions": ["利用者は誰ですか"]}, "interview-key")
            run_result = process_once(root)[0]["result"]["run"]
            self.assertEqual(run_result["state"], "awaiting_answer")
            enqueue(workspace, root, "codex", "answer", {"run_id": "run-1", "question_id": "q-1", "value": "スタッフ"}, "answer-key")
            answered = process_once(root)[0]["result"]["run"]
            self.assertEqual(answered["state"], "answered")

    def test_interview_isolated_from_malformed_task_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "tasks").mkdir(parents=True)
            (root / "tasks/bad.json").write_text("{")
            enqueue(workspace, root, "claude", "interview", {"questions": ["Q"]}, "interview-bad-task")
            result = process_once(root)[0]["result"]["run"]
            self.assertEqual(result["state"], "awaiting_answer")

    def test_interview_without_question_starts_interactive_and_records_dialogue(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            first = enqueue(workspace, root, "codex", "interview", {"providers": ["codex"], "questions": [], "interactive": True}, "interactive-key")
            run = process_once(root)[0]["result"]["run"]
            self.assertEqual(run["state"], "interactive")
            run_id = run["run_id"]
            enqueue(workspace, root, "codex", "interview", {"action": "ask", "run_id": run_id, "text": "目的は何ですか"}, "ask-key")
            asked = process_once(root)[0]["result"]["run"]
            self.assertEqual(asked["state"], "awaiting_answer")
            enqueue(workspace, root, "codex", "interview", {"action": "note", "run_id": run_id, "text": "人間からの補足"}, "note-key")
            noted = process_once(root)[0]["result"]["run"]
            self.assertEqual([message["role"] for message in noted["messages"]], ["agent", "human"])
            enqueue(workspace, root, "codex", "answer", {"run_id": run_id, "question_id": "q-1", "value": "旅行者"}, "answer-key")
            answered = process_once(root)[0]["result"]["run"]
            self.assertEqual(answered["state"], "interactive")
            enqueue(workspace, root, "codex", "interview", {"action": "ask", "run_id": run_id, "text": "開催時期はいつですか"}, "ask-2-key")
            continued = process_once(root)[0]["result"]["run"]
            self.assertEqual(len(continued["questions"]), 2)
            summary = json.dumps({"background": "背景", "users": ["旅行者"], "problem": "課題", "desired_outcome": "成果", "scope": ["ページ"], "non_goals": [], "constraints": [], "acceptance_criteria": ["公開できる"], "open_questions": [], "assumptions": [], "risk_level": "medium"}, ensure_ascii=False)
            enqueue(workspace, root, "codex", "interview", {"action": "close", "run_id": run_id, "text": summary}, "close-key")
            close_result = process_once(root)[0]["result"]
            closed = close_result["run"]
            self.assertEqual(closed["state"], "awaiting_confirmation")
            self.assertEqual(closed["spec"]["desired_outcome"], "成果")
            self.assertTrue(close_result["confirmation_required"])
            self.assertTrue(list((root / "requirements").glob("interview-*.json")))
            requirement = json.loads(next((root / "requirements").glob("interview-*.json")).read_text())
            self.assertEqual(requirement["status"], "clarified")
            self.assertEqual(requirement["confirmation_status"], "pending")
            self.assertEqual(requirement["interview"]["run_id"], run_id)
            enqueue(workspace, root, "codex", "plan", {"requirement_id": requirement["requirement_id"]}, "plan-before-confirm")
            blocked = process_once(root)[0]
            self.assertIn("explicit confirmation", blocked["error"])
            enqueue(workspace, root, "codex", "interview", {"action": "confirm", "run_id": run_id}, "confirm-key")
            confirmed = process_once(root)[0]
            self.assertEqual(confirmed["state"], "succeeded", confirmed)
            self.assertTrue(confirmed["result"]["confirmed"])
            plan = confirmed["result"]["plan"]
            self.assertEqual(plan["requirement_id"], requirement["requirement_id"])
            self.assertEqual(plan["workflow_contract"], "v1")
            self.assertEqual(plan["status"], "draft")
            enqueue(workspace, root, "codex", "interview", {"action": "confirm", "run_id": run_id}, "confirm-again-key")
            self.assertEqual(process_once(root)[0]["state"], "failed")
            enqueue(workspace, root, "codex", "interview", {"action": "close", "run_id": run_id, "text": summary}, "close-again-key")
            close_again = process_once(root)[0]
            self.assertEqual(close_again["state"], "succeeded")
            self.assertTrue(close_again["result"].get("reused"))
            confirmed_requirement = json.loads(next((root / "requirements").glob("interview-*.json")).read_text())
            self.assertEqual(confirmed_requirement["confirmation_status"], "confirmed")
            self.assertEqual(confirmed_requirement["confirmed_by"], "codex")
            enqueue(workspace, root, "codex", "answer", {"run_id": run_id, "question_id": "q-1", "value": "再回答"}, "answer-after-close")
            rejected = process_once(root)[0]
            self.assertEqual(rejected["state"], "failed")
            self.assertIn("already closed", rejected["error"])

    def test_interview_close_rejects_invalid_summary_without_closing_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            enqueue(workspace, root, "codex", "interview", {"providers": ["codex"], "questions": [], "interactive": True}, "summary-key")
            run = process_once(root)[0]["result"]["run"]
            bad = json.dumps({"background": "", "status": "approved", "open_questions": [], "acceptance_criteria": ["ok"]})
            enqueue(workspace, root, "codex", "interview", {"action": "close", "run_id": run["run_id"], "text": bad}, "bad-close-key")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "failed")
            stored = json.loads((root / "orchestrator/runs" / f"{run['run_id']}.json").read_text())
            self.assertEqual(stored["state"], "interactive")

    def test_adapter_normalizes_common_provider_commands(self):
        self.assertEqual(ADAPTER.normalize("@orch status"), ("status", {}))
        self.assertEqual(ADAPTER.normalize("@orch adopt --project social --task-id task-1"), ("adopt", {"project": "social", "task_id": "task-1"}))
        self.assertEqual(ADAPTER.normalize('@orchestrator answer run-1 q-1 "家族"'), ("answer", {"run_id": "run-1", "question_id": "q-1", "value": "家族"}))
        self.assertEqual(ADAPTER.normalize("@orch assign task-1 codex"), ("assign", {"task_id": "task-1", "agent": "codex"}))
        self.assertEqual(ADAPTER.normalize('@orch interview claude --question "利用者は誰ですか"'), ("interview", {"providers": ["claude"], "questions": ["利用者は誰ですか"], "interactive": False}))

    def test_adopt_project_task_is_explicit_provenanced_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            repo = workspace / "social"
            docs = repo / "docs"
            docs.mkdir(parents=True)
            (workspace / "agent-context.json").write_text(json.dumps({
                "workspace_root": str(workspace),
                "projects": {"social": {"repo": "owner/social", "repo_dir": str(repo)}},
            }))
            (docs / "plan.md").write_text("# Social Relay approved plan\n- plan: relay-plan (approved)\n")
            (docs / "phase0.md").write_text("# Phase zero scope\n- Plan: relay-plan\n- Task: relay-phase0\n- Status: ready\n")
            params = {"project": "social", "task_id": "relay-phase0"}
            enqueue(workspace, root, "codex", "adopt", params, "adopt-first")
            first = process_once(root, expected_workspace=workspace)[0]
            self.assertEqual(first["state"], "succeeded")
            created = first["result"]["task"]
            self.assertEqual(created["adopted_from"]["plan_id"], "relay-plan")
            self.assertEqual(created["adopted_from"]["project"], "social")
            self.assertEqual(created["repo"], "owner/social")
            self.assertEqual(created["source_repo_dir"], str(repo))
            self.assertEqual(created["summary"], "Phase zero scope")
            self.assertTrue(created["acceptance_criteria_source"].startswith("not extracted"))

            with self.assertRaisesRegex(ValueError, "approved plan"):
                execute(root, {"workspace": str(workspace), "actor": "codex", "verb": "explain-video", "params": {}})
            with self.assertRaisesRegex(ValueError, "requires a plan"):
                execute(root, {"workspace": str(workspace), "actor": "codex", "verb": "summary", "params": {}})
            self.assertIsNone(created["agent"])
            self.assertEqual(created["task_status"], "ready")
            self.assertFalse(created["pipeline_managed"])

            with self.assertRaisesRegex(ValueError, "approved plan"):
                execute(root, {"workspace": str(workspace), "actor": "codex", "verb": "explain-video", "params": {}})
            with self.assertRaisesRegex(ValueError, "requires a plan"):
                execute(root, {"workspace": str(workspace), "actor": "codex", "verb": "summary", "params": {}})

            assign_ready = subprocess.run([
                sys.executable, str(ROOT / "bin/agent-status"), "assign-ready", "--workspace", str(workspace),
                "--state-root", str(root), "--agent", "claude",
            ], capture_output=True, text=True, check=False)
            self.assertEqual(assign_ready.returncode, 0, assign_ready.stderr)
            self.assertEqual(json.loads(assign_ready.stdout)["assigned"], [])
            enqueue(workspace, root, "codex", "assign", {"task_id": "relay-phase0", "agent": "claude"}, "manual-assign")
            manual_assign = process_once(root, expected_workspace=workspace)[0]
            self.assertEqual(manual_assign["state"], "failed")
            self.assertIn("lifecycle_paused", manual_assign["error"])

            phase_doc = docs / "phase0.md"
            stat = phase_doc.stat()
            os.utime(phase_doc, (stat.st_atime + 5, stat.st_mtime + 5))
            (docs / "phase0-copy.md").write_text("- Plan: relay-plan\n- Task: relay-phase0\n- Status: ready\n")
            enqueue(workspace, root, "codex", "adopt", params, "adopt-retry")
            retry = process_once(root, expected_workspace=workspace)[0]

            self.assertEqual(retry["state"], "succeeded")
            self.assertTrue(retry["result"]["reused"])
            self.assertTrue(retry["result"]["source_changed"])
            self.assertIn("task_source_paths", retry["result"]["source_changed_fields"])
            self.assertIn("task_modified_at", retry["result"]["source_changed_fields"])
            self.assertIn("phase0-copy.md", " ".join(retry["result"]["current_source"]["task_source_paths"]))
            stored = json.loads((root / "tasks/relay-phase0.json").read_text())
            self.assertIsNone(stored["agent"])
            self.assertEqual(stored["state"], "idle")

            (docs / "phase1.md").write_text("- Plan: relay-plan\n- Task: relay-phase1\n- Status: ready\n")
            enqueue(workspace, root, "codex", "adopt", {"project": "social", "task_id": "relay-phase1"}, "adopt-second")
            second = process_once(root, expected_workspace=workspace)[0]
            self.assertEqual(second["state"], "succeeded")
            plan = json.loads((root / "plans/relay-plan.json").read_text())
            self.assertEqual(plan["task_ids"], ["relay-phase0", "relay-phase1"])
            self.assertEqual(plan["title"], "Social Relay approved plan")
            listed = execute(root, {"workspace": str(workspace), "verb": "tasks", "params": {}})
            self.assertEqual({task["task_id"] for task in listed["tasks"]}, {"relay-phase0", "relay-phase1"})
            self.assertEqual(listed["project_tasks"], [])
            status = execute(root, {"workspace": str(workspace), "verb": "status", "params": {}})
            source_task = status["project_artifacts"]["tasks"][0]
            self.assertTrue(source_task["adopted"])
            self.assertEqual(source_task["workflow_state"], "idle")

    def test_adopt_rejects_unapproved_source_and_existing_task_without_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            repo = workspace / "social"
            docs = repo / "docs"
            docs.mkdir(parents=True)
            (workspace / "agent-context.json").write_text(json.dumps({
                "workspace_root": str(workspace),
                "projects": {"social": {"repo_dir": str(repo)}},
            }))
            (docs / "plan.md").write_text("- plan: relay-plan (draft)\n")
            (docs / "phase0.md").write_text("- Plan: relay-plan\n- Task: relay-phase0\n")
            enqueue(workspace, root, "codex", "adopt", {"project": "social", "task_id": "relay-phase0"}, "adopt-draft")
            rejected = process_once(root, expected_workspace=workspace)[0]
            self.assertEqual(rejected["state"], "failed")
            self.assertIn("approved", rejected["error"])
            self.assertFalse((root / "tasks/relay-phase0.json").exists())

            (docs / "plan.md").write_text("- plan: relay-plan (approved)\n")
            (root / "tasks").mkdir(parents=True, exist_ok=True)
            (root / "tasks/relay-phase0.json").write_text(json.dumps({"task_id": "relay-phase0", "state": "done"}))
            enqueue(workspace, root, "codex", "adopt", {"project": "social", "task_id": "relay-phase0"}, "adopt-collision")
            collision = process_once(root, expected_workspace=workspace)[0]
            self.assertEqual(collision["state"], "failed")
            self.assertIn("different or no project provenance", collision["error"])

            (docs / "phase2.md").write_text("- Plan: relay-plan\n- Task: relay-phase2\n")
            (root / "plans").mkdir(parents=True, exist_ok=True)
            (root / "plans/relay-plan.json").write_text(json.dumps({"plan_id": "relay-plan", "status": "approved", "task_ids": []}))
            enqueue(workspace, root, "codex", "adopt", {"project": "social", "task_id": "relay-phase2"}, "adopt-plan-collision")
            plan_collision = process_once(root, expected_workspace=workspace)[0]
            self.assertEqual(plan_collision["state"], "failed")
            self.assertIn("different or no project provenance", plan_collision["error"])

    def test_adapter_read_only_commands_return_without_controller_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            state = Path(tmp) / "state"
            (state / "tasks").mkdir(parents=True)
            (state / "requirements").mkdir()
            (state / "plans").mkdir()
            (state / "tasks/task-1.json").write_text(json.dumps({"task_id": "task-1", "state": "busy"}))
            (state / "requirements/req-1.json").write_text(json.dumps({
                "requirement_id": "req-1", "status": "clarified", "background": "B",
                "problem": "P", "desired_outcome": "O", "scope": [], "non_goals": [],
                "constraints": [], "acceptance_criteria": ["C"], "risk_level": "low",
            }))
            (state / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "requirement_id": "req-1", "status": "approved", "task_ids": [],
            }))
            commands = [
                ["status"], ["tasks"], ["task", "task-1"], ["summary", "--plan-id", "plan-1"],
            ]
            for index, command in enumerate(commands):
                with self.subTest(command=command):
                    output = StringIO()
                    argv = [str(ROOT / "bin/agent-orchestrator-adapter"), "--workspace", tmp,
                            "--state-root", str(state), "--actor", "codex", "--idempotency-key", f"read-{index}", *command]
                    with patch.object(ADAPTER.sys, "argv", argv), redirect_stdout(output):
                        self.assertEqual(ADAPTER.main(), 0)
                    result = json.loads(output.getvalue())
                    self.assertEqual(result["state"], "succeeded")
                    if command[0] == "status":
                        self.assertEqual(result["result"]["task_count"], 1)
            self.assertFalse((state / "orchestrator" / "commands").exists())

    def test_adapter_serializes_read_only_filesystem_errors_as_failed_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = StringIO()
            argv = [str(ROOT / "bin/agent-orchestrator-adapter"), "--workspace", tmp,
                    "--actor", "codex", "--idempotency-key", "read-error", "summary"]
            with patch.object(ADAPTER.sys, "argv", argv), \
                 patch.object(ADAPTER, "execute", side_effect=OSError("state unavailable")), \
                 redirect_stdout(output):
                self.assertEqual(ADAPTER.main(), 1)
            result = json.loads(output.getvalue())
            self.assertEqual(result, {"state": "failed", "error": "state unavailable"})

    def test_provider_allows_summary_as_a_read_only_initial_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            captured = root / "captured-prompt"
            codex = fake_bin / "codex"
            codex.write_text("#!/bin/sh\nprintf '%s' \"$1\" > \"$CAPTURE_FILE\"\n", encoding="utf-8")
            codex.chmod(0o755)
            env = os.environ.copy()
            env.update({
                "AGENT_ORCHESTRATOR_INITIAL_COMMAND": "@orch summary --plan-id plan-1",
                "AGENT_WORKFLOW_HOME": str(ROOT), "WORKSPACE": tmp, "CAPTURE_FILE": str(captured),
                "PATH": f"{fake_bin}:{env['PATH']}",
            })
            result = subprocess.run([str(ROOT / "bin/agent-orchestrator-provider"), "codex"], env=env,
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("summary --plan-id plan-1", captured.read_text(encoding="utf-8"))

    def test_provider_injects_read_only_context_and_reports_context_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            fake_bin = workspace / "bin"
            fake_bin.mkdir()
            captured = workspace / "captured-prompt"
            fake_codex = fake_bin / "codex"
            fake_codex.write_text("#!/bin/sh\nprintf '%s' \"$1\" > \"$CAPTURE_FILE\"\n", encoding="utf-8")
            fake_codex.chmod(0o755)
            images = workspace / "images"
            images.mkdir()
            (images / "Screenshot_21.png").write_bytes(b"image")
            (workspace / "repo").mkdir()
            context_file = workspace / "agent-context.json"
            context_file.write_text(json.dumps({
                "workspace_root": str(workspace),
                "default_screenshot_dirs": [str(images)],
                "projects": {"configured-project": {
                    "repo": "owner/repo", "repo_dir": str(ROOT),
                    "screenshot_dirs": [str(images)],
                }},
                "allow_external_nonsecret": True,
            }), encoding="utf-8")
            env = os.environ.copy()
            env.update({
                "AGENT_WORKFLOW_HOME": str(ROOT), "WORKSPACE": str(workspace),
                "CAPTURE_FILE": str(captured), "PATH": f"{fake_bin}:{env['PATH']}",
            })

            result = subprocess.run([str(ROOT / "bin/agent-orchestrator-provider"), "codex"], env=env,
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            prompt = captured.read_text(encoding="utf-8")
            self.assertIn('"project":"configured-project"', prompt)
            self.assertIn(str(images / "Screenshot_21.png"), prompt)
            self.assertIn("Context warnings:", prompt)

            context_file.write_text("{", encoding="utf-8")
            result = subprocess.run([str(ROOT / "bin/agent-orchestrator-provider"), "codex"], env=env,
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            prompt = captured.read_text(encoding="utf-8")
            self.assertIn("Workspace context could not be resolved", prompt)
            self.assertNotIn("Traceback", prompt)

            context_file.unlink()
            result = subprocess.run([str(ROOT / "bin/agent-orchestrator-provider"), "codex"], env=env,
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("No workspace agent-context.json", captured.read_text(encoding="utf-8"))

    def test_provider_does_not_claim_an_unmatched_project_was_resolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            fake_bin = workspace / "bin"
            fake_bin.mkdir()
            captured = workspace / "captured-prompt"
            fake_codex = fake_bin / "codex"
            fake_codex.write_text("#!/bin/sh\nprintf '%s' \"$1\" > \"$CAPTURE_FILE\"\n", encoding="utf-8")
            fake_codex.chmod(0o755)
            (workspace / "agent-context.json").write_text(json.dumps({
                "workspace_root": str(workspace),
                "default_screenshot_dirs": [],
                "projects": {"different-project": {"repo_dir": str(workspace / "different")}},
            }), encoding="utf-8")
            env = os.environ.copy()
            env.update({
                "AGENT_WORKFLOW_HOME": str(ROOT), "WORKSPACE": str(workspace),
                "CAPTURE_FILE": str(captured), "PATH": f"{fake_bin}:{env['PATH']}",
            })
            result = subprocess.run([str(ROOT / "bin/agent-orchestrator-provider"), "codex"], env=env,
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            prompt = captured.read_text(encoding="utf-8")
            self.assertIn("No unique project entry matched", prompt)
            self.assertIn('"project":null', prompt)
            self.assertNotIn("project=11-agent-workflow", prompt)

    def test_provider_resolves_project_from_a_renamed_git_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = workspace / "registered-workflow"
            checkout = workspace / "renamed-checkout"
            fake_bin = workspace / "bin"
            for path in (repo, fake_bin):
                path.mkdir()
            (repo / "README.md").write_text("workflow", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                            "user.email=test@example.com", "commit", "-qm", "initial"], check=True)
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(checkout), "HEAD"],
                           capture_output=True, text=True, check=True)
            try:
                (checkout / "bin").mkdir()
                (checkout / "bin" / "agent-status").symlink_to(ROOT / "bin" / "agent-status")
                images = workspace / "screenshots"
                images.mkdir()
                (images / "Screen.png").write_bytes(b"image")
                (workspace / "agent-context.json").write_text(json.dumps({
                    "workspace_root": str(workspace),
                    "projects": {"registered-name": {
                        "repo": "owner/workflow", "repo_dir": str(repo),
                        "screenshot_dirs": [str(images)],
                    }},
                    "allow_external_nonsecret": True,
                }), encoding="utf-8")
                captured = workspace / "captured-prompt"
                fake_codex = fake_bin / "codex"
                fake_codex.write_text("#!/bin/sh\nprintf '%s' \"$1\" > \"$CAPTURE_FILE\"\n", encoding="utf-8")
                fake_codex.chmod(0o755)
                env = os.environ.copy()
                env.update({"AGENT_WORKFLOW_HOME": str(checkout), "WORKSPACE": str(workspace),
                            "CAPTURE_FILE": str(captured), "PATH": f"{fake_bin}:{env['PATH']}"})
                result = subprocess.run([str(ROOT / "bin/agent-orchestrator-provider"), "codex"], env=env,
                                        capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                prompt = captured.read_text(encoding="utf-8")
                self.assertIn('"project":"registered-name"', prompt)
                self.assertIn(str(images / "Screen.png"), prompt)
            finally:
                subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(checkout)],
                               capture_output=True, text=True, check=False)

    def test_adapter_normalizes_interview_for_multiple_providers(self):
        self.assertEqual(
            ADAPTER.normalize('@orch interview claude codex --question "両方へ確認"'),
            ("interview", {"providers": ["claude", "codex"], "questions": ["両方へ確認"], "interactive": False}),
        )

    def test_adapter_rejects_interview_without_provider(self):
        self.assertEqual(
            ADAPTER.normalize('@orch interview --question "質問"', "codex"),
            ("interview", {"providers": ["codex"], "questions": ["質問"], "interactive": False}),
        )
        with self.assertRaisesRegex(ValueError, "recognized current pane provider"):
            ADAPTER.normalize('@orch interview --question "質問"', "unknown")

    def test_orch_help_is_local_and_does_not_enqueue(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [str(ROOT / "bin/@orch"), "help"],
                cwd=tmp,
                env={**os.environ, "WORKSPACE": tmp},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("@orch interview", result.stdout)
            self.assertNotIn("RUN_ID", result.stdout)
            self.assertIn("@orch status", result.stdout)
            self.assertFalse((Path(tmp) / ".agent-workflow/state/orchestrator/commands").exists())

    def test_orch_without_arguments_prints_help_to_stderr(self):
        result = subprocess.run([str(ROOT / "bin/@orch")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("@orch command", result.stderr)

    def test_explain_video_requires_approved_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            enqueue(workspace, root, "codex", "explain-video", {}, "video-key")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "failed")
            self.assertIn("approved plan", result["error"])

    def test_summary_command_returns_canonical_workflow_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "requirements").mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({
                "requirement_id": "req-1", "status": "clarified", "background": "B",
                "problem": "P", "desired_outcome": "O", "scope": [], "non_goals": [],
                "constraints": [], "acceptance_criteria": ["C"], "risk_level": "low",
            }))
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan-1.json").write_text(json.dumps({
                "plan_id": "plan-1", "requirement_id": "req-1", "status": "approved",
                "task_ids": [],
            }))
            enqueue(workspace, root, "codex", "summary", {"plan_id": "plan-1"}, "summary-key")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "succeeded")
            self.assertIn("## 仕様", result["result"]["summary"]["markdown"])

    def test_failed_interview_command_does_not_emit_success_transition(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            enqueue(workspace, root, "codex", "interview", {"action": "close", "requirement_id": "missing"}, "failed-close")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "failed")
            event_path = root / "pipeline/events.jsonl"
            self.assertFalse(event_path.exists())

    def test_explain_video_writes_manifest_from_spec_plan_and_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            requirements = root / "requirements"
            requirements.mkdir(parents=True)
            (requirements / "req-1.json").write_text(json.dumps({"requirement_id": "req-1", "status": "clarified", "desired_outcome": "demo"}))
            plans = root / "plans"
            plans.mkdir(parents=True)
            (plans / "plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "requirement_id": "req-1", "status": "approved", "task_ids": ["task-in"]}))
            tasks = root / "tasks"
            tasks.mkdir(parents=True)
            (tasks / "task-in.json").write_text(json.dumps({"task_id": "task-in", "plan_id": "plan-1"}))
            (tasks / "task-out.json").write_text(json.dumps({"task_id": "task-out", "plan_id": "other"}))
            enqueue(workspace, root, "codex", "explain-video", {"plan_id": "plan-1", "language": "ja"}, "video-key")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "succeeded")
            request = result["result"]["video_request"]
            self.assertEqual(request["spec"]["desired_outcome"], "demo")
            self.assertEqual([task["task_id"] for task in request["tasks"]], ["task-in"])
            self.assertTrue(list((root / "orchestrator/video-requests").glob("*.json")))
            # ...and a ready task for an idle agent to make the video (assigned like any plan task)
            video = json.loads((tasks / f"{result['result']['task_id']}.json").read_text())
            self.assertEqual((video["plan_id"], video["task_status"], video["pipeline_managed"]), ("plan-1", "ready", True))
            self.assertNotIn("agent", video)
            self.assertIn("product-intro-video", video["goal"])
            self.assertTrue(video["video_output"].startswith(str(root / "videos")))
            self.assertEqual(video["task_kind"], "video")          # no branch/PR: prompt, resume, cleanup skip it
            self.assertIn("No plan.md was found", video["goal"])     # no repo docs here: the request JSON is used
            self.assertNotIn("video_copy", video)                     # no temporary_dirs.videos: no copy

    def test_video_task_finds_plan_docs_under_a_relative_repo_dir(self):
        from agent_workflow.orchestrator_queue import video_task
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            docs = workspace / "repos" / "app" / "docs" / "workflows" / "plan-1"
            docs.mkdir(parents=True)
            (docs / "plan.md").write_text("# Plan: demo\n")
            request = {"request_id": "abcdef1234", "workspace": str(workspace), "source": {"plan_id": "plan-1"},
                       "tasks": [{"task_id": "t", "repo_dir": "repos/app"}]}
            task = video_task(workspace / ".agent-workflow/state", request, workspace / "req.json")
            self.assertIn(f"Plan documents: {docs.resolve()}", task["goal"])

    def test_video_copy_dir_checks_the_path_like_context_references(self):
        from agent_workflow.orchestrator_queue import video_copy_dir
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "videos").mkdir()
            (workspace / ".ssh").mkdir()
            outside = tempfile.mkdtemp()
            cases = (("videos", None, str((workspace / "videos").resolve())),       # relative to the workspace
                     (".ssh", None, None),                                           # credential folder: refused
                     ("videos\nrm -rf /", None, None),                               # a newline: refused
                     ("missing", None, None),                                        # must exist
                     (outside, None, None),                                          # outside: only when allowed
                     (outside, True, str(Path(outside).resolve())),
                     ("", None, None))
            for value, allow, expected in cases:
                context = {"temporary_dirs": {"videos": value}, **({"allow_external_nonsecret": True} if allow else {})}
                (workspace / "agent-context.json").write_text(json.dumps(context))
                self.assertEqual(video_copy_dir(workspace), expected, value)

    def test_explain_video_rejects_workspace_external_bgm(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            enqueue(workspace, root, "codex", "explain-video", {"bgm": "../secret.mp3"}, "video-path-key")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "failed")
            self.assertIn("workspace-relative", result["error"])

    def test_plan_creates_draft_from_clarified_requirement(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            requirements = root / "requirements"
            requirements.mkdir(parents=True)
            (requirements / "req-1.json").write_text(json.dumps({"requirement_id": "req-1", "status": "clarified", "desired_outcome": "demo", "users": [], "acceptance_criteria": ["works"], "scope": [], "non_goals": [], "constraints": [], "open_questions": [], "assumptions": [], "risk_level": "low"}))
            enqueue(workspace, root, "codex", "plan", {"requirement_id": "req-1", "plan_id": "plan-1", "title": "Demo plan"}, "plan-key")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "succeeded")
            self.assertEqual(result["result"]["plan"]["status"], "draft")
            self.assertEqual(result["result"]["requirement_id"], "req-1")
            self.assertEqual(result["result"]["plan"]["workflow_contract"], "v1")
            stored = json.loads((root / "plans" / "plan-1.json").read_text())
            self.assertEqual(stored["workflow_contract"], "v1")

    def test_plan_requires_requirement_id_when_multiple_requirements_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            requirements = root / "requirements"
            requirements.mkdir(parents=True)
            for requirement_id in ("req-1", "req-2"):
                (requirements / f"{requirement_id}.json").write_text(json.dumps({"requirement_id": requirement_id, "status": "clarified", "desired_outcome": requirement_id}))
            enqueue(workspace, root, "codex", "plan", {}, "ambiguous-plan-key")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "failed")
            self.assertIn("multiple clarified requirements", result["error"])

    def test_task_draft_adds_task_to_draft_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            plans = root / "plans"
            plans.mkdir(parents=True)
            (plans / "plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "status": "draft", "task_ids": []}))
            enqueue(workspace, root, "codex", "task-draft", {"plan_id": "plan-1", "task_id": "task-1", "summary": "実装", "goal": "完成", "next_action": "コードを確認", "acceptance_criteria": ["test succeeds"]}, "task-draft-key")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "succeeded")
            self.assertEqual(result["result"]["task"]["task_id"], "task-1")
            self.assertEqual(result["result"]["artifacts"]["state"], "needs_human")
            self.assertFalse((workspace / "docs/workflows").exists())

    def test_task_draft_reuses_default_purpose_key_on_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({"requirement_id": "req-1", "status": "clarified"}))
            (root / "plans/plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "requirement_id": "req-1", "status": "draft", "task_ids": []}))
            payload = {"plan_id": "plan-1", "task_id": "task-1", "summary": "S", "goal": "G", "next_action": "N", "acceptance_criteria": []}
            enqueue(workspace, root, "codex", "task-draft", payload, "retry-purpose-1")
            self.assertEqual(process_once(root)[0]["state"], "succeeded")
            enqueue(workspace, root, "codex", "task-draft", payload, "retry-purpose-2")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "succeeded")
            self.assertTrue(result["result"]["reused"])

    def test_task_draft_defers_artifacts_until_docs_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            product = workspace / "product"
            product.mkdir()
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({"requirement_id": "req-1", "status": "clarified", "desired_outcome": "demo"}))
            (root / "plans/plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "requirement_id": "req-1", "status": "draft", "task_ids": []}))
            enqueue(workspace, root, "codex", "task-draft", {
                "plan_id": "plan-1", "task_id": "task-1", "summary": "実装", "goal": "完成", "next_action": "コードを確認",
                "acceptance_criteria": ["test succeeds"], "repo_dir": str(product),
            }, "task-artifacts-key")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "succeeded")
            self.assertEqual(result["result"]["artifacts"]["state"], "deferred")
            self.assertFalse((product / "docs/workflows/plan-1/plan.md").exists())

    def test_task_draft_reports_ambiguous_repositories_without_materializing(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            first = workspace / "first"
            second = workspace / "second"
            first.mkdir()
            second.mkdir()
            (root / "plans").mkdir(parents=True)
            (root / "requirements").mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({"requirement_id": "req-1", "status": "clarified", "desired_outcome": "demo"}))
            (root / "plans/plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "requirement_id": "req-1", "status": "draft", "task_ids": []}))
            first_command = {"plan_id": "plan-1", "task_id": "task-1", "summary": "one", "goal": "one", "next_action": "one", "acceptance_criteria": ["one"], "repo_dir": str(first)}
            enqueue(workspace, root, "codex", "task-draft", first_command, "ambiguous-first")
            self.assertEqual(process_once(root)[0]["state"], "succeeded")
            second_command = {"plan_id": "plan-1", "task_id": "task-2", "summary": "two", "goal": "two", "next_action": "two", "acceptance_criteria": ["two"], "repo_dir": str(second)}
            enqueue(workspace, root, "codex", "task-draft", second_command, "ambiguous-second")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "succeeded")
            self.assertEqual(result["result"]["artifacts"]["state"], "needs_human")
            self.assertIn("multiple task repositories", result["result"]["artifacts"]["reason"])
            self.assertFalse((first / "docs/workflows").exists())
            self.assertFalse((second / "docs/workflows").exists())

    def test_task_draft_rejects_non_string_repository_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "plans/plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "status": "draft", "task_ids": []}))
            enqueue(workspace, root, "codex", "task-draft", {
                "plan_id": "plan-1", "task_id": "task-1", "summary": "S", "goal": "G", "next_action": "N",
                "acceptance_criteria": [], "repo_dir": ["not", "a", "path"],
            }, "invalid-repo-dir")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "failed")
            self.assertIn("repo_dir must be a non-empty string", result["error"])

    def test_plan_approve_delegates_to_canonical_status_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / "requirements").mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({"requirement_id": "req-1", "status": "clarified", "open_questions": []}))
            (root / "plans/plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "requirement_id": "req-1", "status": "draft", "task_ids": ["task-1"]}))
            (root / "tasks/task-1.json").write_text(json.dumps({"task_id": "task-1", "plan_id": "plan-1", "depends_on": []}))
            enqueue(workspace, root, "codex", "plan", {"action": "approve", "plan_id": "plan-1"}, "approve-key")
            result = process_once(root)[0]
            self.assertEqual(result["state"], "succeeded")
            self.assertTrue(result["result"]["approved"])

    def test_plan_approve_defers_assignment_until_monitor_finds_idle_pane(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            for kind in ("plans", "requirements", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "requirements/req-1.json").write_text(json.dumps({"requirement_id": "req-1", "status": "clarified", "confirmation_status": "confirmed", "open_questions": []}))
            (root / "plans/plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "requirement_id": "req-1", "status": "draft", "task_ids": ["task-1"]}))
            (root / "tasks/task-1.json").write_text(json.dumps({"task_id": "task-1", "plan_id": "plan-1", "pipeline_managed": True, "state": "idle", "task_status": "ready", "agent": None, "depends_on": []}))
            previous = os.environ.get("AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS")
            os.environ["AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS"] = "codex"
            try:
                enqueue(workspace, root, "codex", "plan", {"action": "approve", "plan_id": "plan-1"}, "auto-assign-plan")
                result = process_once(root)[0]
            finally:
                if previous is None:
                    os.environ.pop("AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS", None)
                else:
                    os.environ["AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS"] = previous
            self.assertEqual(result["state"], "succeeded")
            self.assertTrue(result["result"]["approved"])
            self.assertEqual(result["result"]["auto_assign"], {"state": "waiting_for_idle_pane", "agents": ["codex"]})
            task = json.loads((root / "tasks/task-1.json").read_text())
            self.assertIsNone(task["agent"])
            self.assertEqual(task["task_status"], "ready")

    def test_plan_approve_respects_auto_assign_disabled_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            for kind in ("plans", "requirements", "tasks"):
                (root / kind).mkdir(parents=True)
            (root / "auto-assign.disabled").write_text("")
            (root / "requirements/req-1.json").write_text(json.dumps({"requirement_id": "req-1", "status": "clarified", "confirmation_status": "confirmed", "open_questions": []}))
            (root / "plans/plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "requirement_id": "req-1", "status": "draft", "task_ids": ["task-1"]}))
            (root / "tasks/task-1.json").write_text(json.dumps({"task_id": "task-1", "plan_id": "plan-1", "pipeline_managed": True, "state": "idle", "task_status": "ready", "agent": None, "depends_on": []}))
            previous = os.environ.get("AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS")
            os.environ["AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS"] = "codex"
            try:
                enqueue(workspace, root, "codex", "plan", {"action": "approve", "plan_id": "plan-1"}, "disabled-auto-assign-plan")
                result = process_once(root)[0]
            finally:
                if previous is None:
                    os.environ.pop("AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS", None)
                else:
                    os.environ["AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS"] = previous
            self.assertEqual(result["state"], "succeeded")
            self.assertNotIn("auto_assign", result["result"])
            task = json.loads((root / "tasks/task-1.json").read_text())
            self.assertIsNone(task["agent"])

    def test_interview_confirmation_creates_plan_and_unreviewed_plan_cannot_approve(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            root.mkdir(parents=True)
            (root / "auto-assign.disabled").write_text("")
            enqueue(workspace, root, "codex", "interview", {"providers": ["codex"], "questions": [], "interactive": True, "run_id": "run-1"}, "flow-interview-key")
            started = process_once(root)[0]["result"]["run"]
            summary = json.dumps({"background": "背景", "users": ["利用者"], "problem": "課題", "desired_outcome": "成果", "scope": ["画面"], "non_goals": [], "constraints": [], "acceptance_criteria": ["テストが通る"], "open_questions": [], "assumptions": [], "risk_level": "medium"}, ensure_ascii=False)
            enqueue(workspace, root, "codex", "interview", {"action": "close", "run_id": started["run_id"], "text": summary}, "flow-close-key")
            closed = process_once(root)[0]["result"]["run"]
            requirement_id = closed["requirement_id"]
            enqueue(workspace, root, "codex", "interview", {"action": "confirm", "run_id": started["run_id"]}, "flow-confirm-key")
            confirmation = process_once(root)[0]
            self.assertEqual(confirmation["state"], "succeeded", confirmation)
            self.assertEqual(confirmation["result"]["plan"]["workflow_contract"], "v1")
            enqueue(workspace, root, "codex", "plan", {"requirement_id": requirement_id}, "flow-plan-key")
            planned = process_once(root)[0]
            self.assertEqual(planned["state"], "succeeded")
            plan_id = planned["result"]["plan"]["plan_id"]
            self.assertEqual(planned["result"]["plan"]["requirement_id"], requirement_id)
            self.assertEqual(planned["result"]["plan"]["background"], "背景")
            self.assertEqual(planned["result"]["plan"]["problem"], "課題")
            self.assertEqual(planned["result"]["plan"]["interview"]["run_id"], "run-1")
            enqueue(workspace, root, "codex", "task-draft", {"plan_id": plan_id, "task_id": "task-flow-1", "summary": "実装", "goal": "成果を実現", "next_action": "実装を開始", "acceptance_criteria": ["テストが通る"]}, "flow-task-key")
            drafted = process_once(root)[0]
            self.assertEqual(drafted["state"], "succeeded")
            enqueue(workspace, root, "codex", "plan", {"action": "approve", "plan_id": plan_id}, "flow-approve-key")
            approved = process_once(root)[0]
            self.assertEqual(approved["state"], "failed")
            self.assertIn("requires cross-review", approved["error"])
            self.assertEqual(json.loads((root / "plans" / f"{plan_id}.json").read_text())["status"], "draft")
            self.assertIsNone(json.loads((root / "tasks/task-flow-1.json").read_text())["agent"])
            events = [json.loads(line) for line in (root / "pipeline/events.jsonl").read_text().splitlines()]
            self.assertIn("summary_ready", [item["action"] for item in events])
            self.assertIn("summary_confirmed", [item["action"] for item in events])

    def test_assign_mutation_uses_existing_status_gate_and_notification(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            root = state_root(workspace, None)
            (root / "plans").mkdir(parents=True)
            (root / "tasks").mkdir(parents=True)
            (root / "plans/plan-1.json").write_text(json.dumps({"plan_id": "plan-1", "status": "approved", "task_ids": ["task-1"]}))
            (root / "tasks/task-1.json").write_text(json.dumps({
                "task_id": "task-1", "plan_id": "plan-1", "pipeline_managed": True,
                "state": "idle", "task_status": "ready", "phase": "docs", "agent": None,
                "lifecycle_status": "continue", "next_action": "実装を開始",
            }))
            enqueue(workspace, root, "claude", "assign", {"task_id": "task-1", "agent": "codex"}, "assign-key")
            result = process_once(root)[0]["result"]["assignment"]["task"]
            self.assertEqual(result["agent"], "codex")
            self.assertTrue(list((root / "notifications/codex").glob("*.json")))


if __name__ == "__main__":
    unittest.main()
