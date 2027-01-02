"""JSON-backed canonical command ingress for the orchestrator session."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .providers import NAMES
from .status import assignment_lock, append_pipeline_event, atomic_write, now, read_json, reject_secret_values, safe_id, state_root


COMMANDS = {"status", "tasks", "task", "interview", "answer", "assign", "plan", "task-draft", "adopt", "summary", "explain-video", "review-ack"}
ROOT = Path(__file__).resolve().parents[2]
STALE_QUEUE_SECONDS = 300
VIDEO_LANGUAGES = {"ja", "en", "zh", "zh-TW"}
VIDEO_VALUE = re.compile(r"^[A-Za-z0-9_.:-]+$")


def resolve_auto_assign_agents(root: Path, workspace: str) -> list[str]:
    """Resolve providers with the controller safety order: marker, env, AGENTS_YAML, workspace, bundled config."""
    if (root / "auto-assign.disabled").exists():
        return []
    configured = os.environ.get("AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS")
    if configured is not None:
        return list(dict.fromkeys(value for value in (item.strip() for item in configured.split(",")) if value in NAMES))
    configured_yaml = os.environ.get("AGENTS_YAML")
    if configured_yaml:
        candidates = [Path(configured_yaml).expanduser()]
    else:
        candidates = [Path(workspace) / "agents.yaml", ROOT / "agent-notify" / "agents.yaml"]
    agents_file = next((path for path in candidates if path.is_file()), None)
    if not agents_file:
        return []
    resolved: list[str] = []
    in_agent = False
    brief_indent: int | None = None
    try:
        lines = agents_file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if stripped.startswith("- name:"):
            in_agent = True
            brief_indent = None
            continue
        if not in_agent:
            continue
        if stripped.startswith("brief:"):
            brief_indent = indent
            continue
        if brief_indent is not None and indent > brief_indent:
            continue
        match = re.match(r"^\s*cli:\s*(.*?)\s*$", raw)
        if match:
            value = match.group(1).split(" #", 1)[0].strip().strip('"').strip("'")
            if value in NAMES and value not in resolved:
                resolved.append(value)
    return resolved


def queue_root(root: Path) -> Path:
    return root / "orchestrator"


def canonical_payload(workspace: Path, actor: str, verb: str, params: dict[str, Any], key: str) -> dict[str, Any]:
    safe_id(actor, "actor")
    safe_id(key, "idempotency_key")
    if verb not in COMMANDS:
        raise ValueError(f"unsupported orchestrator command: {verb}")
    return {
        "schema_version": 1,
        "command_id": str(uuid.uuid4()),
        "idempotency_key": key,
        "workspace": str(workspace),
        "actor": actor,
        "verb": verb,
        "params": params,
        "state": "queued",
        "created_at": now(),
        "updated_at": now(),
    }


def payload_hash(command: dict[str, Any]) -> str:
    value = {key: command.get(key) for key in ("workspace", "actor", "verb", "params")}
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def enqueue(workspace: Path, root: Path, actor: str, verb: str, params: dict[str, Any], key: str) -> dict[str, Any]:
    base = queue_root(root)
    commands = base / "commands"
    idempotency = base / "idempotency"
    with assignment_lock(root):
        previous_path = idempotency / f"{safe_id(key, 'idempotency_key')}.json"
        previous = read_json(previous_path)
        digest = payload_hash({"workspace": str(workspace), "actor": actor, "verb": verb, "params": params})
        if previous:
            if previous.get("payload_hash") != digest:
                raise ValueError("idempotency key is already used with a different payload")
            command_path = commands / f"{previous['command_id']}.json"
            if not command_path.exists():
                command = canonical_payload(workspace, actor, verb, params, key)
                command["command_id"] = previous["command_id"]
                command["payload_hash"] = digest
                command["state"] = previous.get("state", "queued")
                atomic_write(command_path, command)
            result = previous.get("result")
            return {"command_id": previous["command_id"], "state": previous.get("state", "queued"), "result": result, "reused": True}
        # Recover a command written immediately before a crash interrupted the index write.
        for command_path in commands.glob("*.json") if commands.is_dir() else []:
            try:
                command = read_json(command_path)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
            if command.get("idempotency_key") != key:
                continue
            if command.get("payload_hash") != digest:
                raise ValueError("idempotency key is already used with a different payload")
            atomic_write(previous_path, {"command_id": command["command_id"], "payload_hash": digest, "state": command.get("state", "queued")})
            return {"command_id": command["command_id"], "state": command.get("state", "queued"), "reused": True}
        command = canonical_payload(workspace, actor, verb, params, key)
        command["payload_hash"] = digest
        atomic_write(commands / f"{command['command_id']}.json", command)
        atomic_write(previous_path, {"command_id": command["command_id"], "payload_hash": digest, "state": "queued"})
        return {"command_id": command["command_id"], "state": "queued", "reused": False}


def inspect_command(root: Path, command_id: str) -> dict[str, Any]:
    command_id = safe_id(command_id, "command_id")
    base = queue_root(root)
    with assignment_lock(root):
        command = read_json(base / "commands" / f"{command_id}.json")
        if not command:
            command = read_json(base / "results" / f"{command_id}.json")
        if not command:
            raise ValueError(f"orchestrator command does not exist: {command_id}")
        return command


def cancel_queued_command(root: Path, command_id: str, actor: str) -> dict[str, Any]:
    command_id = safe_id(command_id, "command_id")
    actor = safe_id(actor, "actor")
    base = queue_root(root)
    command_path = base / "commands" / f"{command_id}.json"
    with assignment_lock(root):
        command = read_json(command_path)
        if not command:
            raise ValueError(f"orchestrator command does not exist: {command_id}")
        state = command.get("state")
        if state == "cancelled":
            return command.get("result") or {"command_id": command_id, "state": "cancelled"}
        stale_processing = state == "processing" and _expired(command) and not _processing_owner_alive(command)
        if state != "queued" and not stale_processing:
            raise ValueError(f"only queued or abandoned processing commands can be cancelled (state={state or 'unknown'})")
        command.update({"state": "cancelled", "cancelled_by": actor, "cancelled_at": now(), "updated_at": now()})
        command.pop("lease_until", None)
        command.pop("processing_pid", None)
        command.pop("processing_pid_start", None)
        command.pop("processing_token", None)
        result = {"command_id": command_id, "state": "cancelled", "cancelled_by": actor,
                  "cancelled_at": command["cancelled_at"], "verb": command.get("verb")}
        command["result"] = result
        atomic_write(command_path, command)
        atomic_write(base / "results" / f"{command_id}.json", command)
        key = command.get("idempotency_key")
        try:
            safe_id(key, "idempotency_key")
        except ValueError:
            key = None
        if key is not None:
            atomic_write(base / "idempotency" / f"{key}.json", {
                "command_id": command_id, "payload_hash": command.get("payload_hash"),
                "state": "cancelled", "result": result,
            })
        return result


def queue_summary(root: Path, stale_after_seconds: int = STALE_QUEUE_SECONDS) -> dict[str, Any]:
    queued = []
    processing = 0
    expired_processing = []
    stale_processing = []
    base = queue_root(root)
    for path in sorted((base / "commands").glob("*.json")) if (base / "commands").is_dir() else []:
        try:
            command = read_json(path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        state = command.get("state") if isinstance(command, dict) else None
        if state == "queued":
            try:
                created_at = datetime.fromisoformat(str(command.get("created_at", "")).replace("Z", "+00:00"))
                age = max(0, int((datetime.now(timezone.utc) - created_at.astimezone(timezone.utc)).total_seconds()))
            except (ValueError, TypeError, OverflowError):
                age = 0
            queued.append({"command_id": command.get("command_id", path.stem), "age_seconds": age})
        elif state == "processing":
            processing += 1
            if _expired(command):
                command_id = command.get("command_id", path.stem)
                expired_processing.append(command_id)
                if not _processing_owner_alive(command):
                    stale_processing.append(command_id)
    stale = [item for item in queued if item["age_seconds"] >= stale_after_seconds]
    return {"queued": len(queued), "processing": processing, "stale_queued": len(stale),
            "stale_processing": len(stale_processing),
            "expired_processing": len(expired_processing),
            "expired_processing_command_ids": expired_processing,
            "stale_processing_command_ids": stale_processing,
            "oldest_queued_seconds": max((item["age_seconds"] for item in queued), default=0),
            "stale_command_ids": [item["command_id"] for item in stale]}


def _task_records(root: Path) -> list[dict[str, Any]]:
    records = []
    for path in sorted((root / "tasks").glob("*.json")):
        try:
            record = read_json(path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _latest_interview(root: Path, run_id: str | None = None) -> dict[str, Any] | None:
    runs_dir = queue_root(root) / "runs"
    runs = []
    for path in sorted(runs_dir.glob("*.json")) if runs_dir.is_dir() else []:
        run = read_json(path)
        if isinstance(run, dict) and (not run_id or run.get("run_id") == run_id):
            runs.append(run)
    if not runs:
        return None
    return max(runs, key=lambda run: str(run.get("updated_at") or run.get("created_at") or ""))


def _materialize_workflow_artifacts(command: dict[str, Any], root: Path, plan_id: str, allow_auto_target: bool = False) -> dict[str, Any]:
    """Report readiness; generated docs belong in the dedicated docs-PR worktree."""
    if not allow_auto_target:
        return {"state": "needs_human", "reason": "repo_dir is not recorded"}
    plan = read_json(root / "plans" / f"{plan_id}.json")
    task_ids = plan.get("task_ids") if isinstance(plan, dict) else None
    tasks = [read_json(root / "tasks" / f"{safe_id(str(task_id), 'task_id')}.json")
             for task_id in task_ids] if isinstance(task_ids, list) else []
    repo_dirs = {
        str((Path(str(task.get("repo_dir"))).expanduser()
             if Path(str(task.get("repo_dir"))).expanduser().is_absolute()
             else Path(str(command["workspace"])) / str(task.get("repo_dir"))).resolve())
        for task in tasks if isinstance(task, dict) and task.get("repo_dir")
    }
    if len(repo_dirs) > 1 or any(not isinstance(task, dict) or not task.get("repo_dir") for task in tasks):
        return {"state": "needs_human", "reason": "multiple task repositories or missing repo_dir"}
    repo_dir = next(iter(repo_dirs), None)
    return {
        "state": "deferred",
        "target_repo": repo_dir,
        "reason": "workflow docs are materialized in the dedicated docs-PR worktree after plan/task drafting",
    }


def adopt_project_task(root: Path, workspace: Path, project: str, task_id: str, actor: str) -> dict[str, Any]:
    """Explicitly mirror one approved Markdown task into workflow state once."""
    from .project_artifacts import discover_project_artifacts

    project = safe_id(project, "project")
    task_id = safe_id(task_id, "task_id")
    artifacts = discover_project_artifacts(workspace)
    matches = [task for task in artifacts["tasks"] if task.get("project") == project and task.get("task_id") == task_id]
    if len(matches) != 1:
        raise ValueError(f"project task does not exist or is ambiguous: {project}/{task_id}")
    source_task = matches[0]
    tracking_complete = source_task.get("tracking_complete") is True
    lifecycle_status = source_task.get("lifecycle_status") if tracking_complete else "paused"
    lifecycle_next_action = (
        source_task.get("next_action")
        if tracking_complete
        else "source task must record lifecycle_status and next_action before assignment"
    )
    plan_id = safe_id(str(source_task.get("plan_id") or ""), "plan_id")
    plans = [plan for plan in artifacts["plans"] if plan.get("project") == project and plan.get("plan_id") == plan_id]
    if len(plans) != 1:
        raise ValueError(f"source plan does not exist or is ambiguous: {project}/{plan_id}")
    source_plan = plans[0]
    provenance = {
        "project": project,
        "plan_id": plan_id,
        "plan_source_path": source_plan["source_path"],
        "plan_modified_at": source_plan["modified_at"],
        "plan_status": source_plan.get("status"),
        "task_title": source_task.get("title"),
        "source_repo_dir": source_task.get("repo_dir"),
        "task_source_paths": source_task["source_paths"],
        "task_modified_at": source_task["modified_at"],
        "source_kind": "markdown",
    }
    plan_path = root / "plans" / f"{plan_id}.json"
    task_path = root / "tasks" / f"{task_id}.json"
    with assignment_lock(root):
        existing_task = read_json(task_path)
        if existing_task:
            existing_provenance = existing_task.get("adopted_from")
            if not isinstance(existing_provenance, dict) or any(
                existing_provenance.get(key) != provenance.get(key)
                for key in ("project", "plan_id", "source_kind")
            ):
                raise ValueError(f"task ID already exists with different or no project provenance: {task_id}")
            changed_fields = [key for key, value in provenance.items() if existing_provenance.get(key) != value]
            return {"task": existing_task, "plan_id": plan_id, "adopted": True, "reused": True,
                    "source_changed": bool(changed_fields), "source_changed_fields": changed_fields,
                    "current_source": provenance if changed_fields else None}

        if str(source_plan.get("status", "")).lower() != "approved":
            raise ValueError(f"source plan must be explicitly marked approved: {project}/{plan_id}")

        plan = read_json(plan_path)
        expected_source = {"project": project, "source_path": source_plan["source_path"], "source_kind": "markdown"}
        if plan:
            if plan.get("external_source") != expected_source or plan.get("status") != "approved":
                raise ValueError(f"plan ID already exists with different or no project provenance: {plan_id}")
        else:
            plan = {
                "plan_id": plan_id,
                "title": source_plan.get("title") or plan_id,
                "requirement": source_plan.get("title") or f"Approved project plan {plan_id}",
                "status": "approved",
                "risk_level": "unknown",
                "task_ids": [],
                "external_source": expected_source,
                "source_modified_at": source_plan["modified_at"],
                "adopted_by": actor,
                "created_at": now(),
                "updated_at": now(),
            }
        task = {
            "task_id": task_id,
            "plan_id": plan_id,
            "summary": source_task.get("title") or task_id,
            "goal": f"Complete the approved task described in {', '.join(provenance['task_source_paths'])}.",
            "next_action": lifecycle_next_action,
            "lifecycle_status": lifecycle_status,
            "tracking_source_complete": tracking_complete,
            "acceptance_criteria": [],
            "acceptance_criteria_source": "not extracted from Markdown metadata; confirm from source documents before assignment",
            "phase": "docs",
            "state": "idle",
            "task_status": "ready",
            "pipeline_managed": False,
            "agent": None,
            "repo": source_task.get("repo"),
            "source_repo_dir": source_task.get("repo_dir"),
            "source_kind": "markdown",
            "source_path": source_task.get("source_path"),
            "source_paths": provenance["task_source_paths"],
            "source_modified_at": source_task["modified_at"],
            "adopted_from": provenance,
            "adopted_by": actor,
            "adopted_at": now(),
            "created_at": now(),
            "updated_at": now(),
        }
        task_ids = plan.get("task_ids")
        if not isinstance(task_ids, list):
            raise ValueError(f"source plan mirror has invalid task_ids: {plan_id}")
        if task_id not in task_ids:
            plan["task_ids"] = [*task_ids, task_id]
            plan["updated_at"] = now()
        reject_secret_values(plan, "adopted plan")
        reject_secret_values(task, "adopted task")
        atomic_write(plan_path, plan)
        atomic_write(task_path, task)
    append_pipeline_event(root, {
        "actor": actor, "stage": "task", "action": "project_task_adopted", "status": "ready",
        "project": project, "plan_id": plan_id, "task_id": task_id, "source": "markdown",
    })
    return {"task": task, "plan_id": plan_id, "adopted": True, "reused": False}


def annotate_project_adoptions(artifacts: dict[str, Any], task_records: list[dict[str, Any]]) -> None:
    adopted = {}
    for task in task_records:
        source = task.get("adopted_from") if isinstance(task, dict) else None
        if isinstance(source, dict):
            adopted[(source.get("project"), task.get("task_id"))] = task
    for task in artifacts.get("tasks", []):
        workflow_task = adopted.get((task.get("project"), task.get("task_id")))
        if workflow_task:
            task["adopted"] = True
            task["workflow_state"] = workflow_task.get("state") or "unknown"


def _review_return_is_resolved(root: Path, event: dict[str, Any]) -> bool:
    """Hide a completed review handoff after its plan has been approved.

    Review returns are durable handoffs, but a plan approval can happen after
    the review task has already emitted a ``needs_you`` return. Keeping that
    old return visible made ``@orch status`` report a blocker forever even
    though the plan's current review gate and docs PR were already resolved.
    """
    plan_id = event.get("plan_id")
    if not isinstance(plan_id, str) or not plan_id:
        return False
    try:
        plan = read_json(root / "plans" / f"{safe_id(plan_id, 'plan_id')}.json")
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False
    if not isinstance(plan, dict) or plan.get("status") != "approved":
        return False
    review = plan.get("ai_review")
    if not isinstance(review, dict) or review.get("status") != "approved":
        return False
    completed_at = event.get("completed_at")
    approval_at = plan.get("approved_at") or review.get("approved_at") or review.get("updated_at")
    if not isinstance(completed_at, str) or not isinstance(approval_at, str):
        return False
    try:
        completed = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
        approved = datetime.fromisoformat(approval_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=timezone.utc)
    if approved.tzinfo is None:
        approved = approved.replace(tzinfo=timezone.utc)
    return completed <= approved


def _next_instruction(root: Path, records: list[dict], plans: list[dict], returns: list[dict], warning: str | None) -> dict[str, Any]:
    from .monitor_data import _workflow_warning_target, plan_action_command, plan_user_action, state_records

    def command_id(value: object) -> str | None:
        try:
            return safe_id(value, "id") if isinstance(value, str) else None
        except ValueError:
            return None

    unfinished = sorted(
        (task for task in records if task.get("state") != "done" and task.get("task_status") != "done"),
        key=lambda task: str(task.get("updated_at") or ""), reverse=True,
    )
    if returns:
        event_id = command_id(returns[0].get("event_id"))
        if not event_id:
            return {"actor": "human", "action": "review返却のIDが不正。記録を確認する", "command": "@orch status", "requires_human": True}
        return {"actor": "orchestrator", "action": f"review返却 {event_id} の指摘とcheckpointを確認し、確認後にackする",
                "command": f"@orch review ack {event_id}", "requires_human": False}

    stale = next((task for task in unfinished if task.get("state") == "stale"), None)
    stopped = next((task for task in unfinished if task.get("state") in {"needs_human", "waiting_user", "blocked"}
                    or task.get("task_status") == "needs_human"), None)
    if stale or stopped:
        task = stale or stopped
        task_id = command_id(task.get("task_id"))
        reason = "stale task" if stale else "停止中task"
        return {"actor": "human", "action": f"{reason} {task_id or '(invalid ID)'} のcheckpointと担当paneを確認して復旧を判断する",
                "command": f"@orch task {task_id}" if task_id else "@orch tasks",
                "requires_human": True}
    if warning:
        warning_target = _workflow_warning_target(plans)
        review_plan = warning_target[0] if warning_target else None
        review = review_plan.get("ai_review") if review_plan and isinstance(review_plan.get("ai_review"), dict) else {}
        if review.get("pr_state") != "MERGED" or review.get("status") != "needs_human":
            review_plan = None
        if review_plan:
            plan_id = command_id(review_plan.get("plan_id"))
            if plan_id:
                review = review_plan["ai_review"]
                missing = review.get("missing_reviewers")
                action = ("マージ済み docs PR の不足 review を確認し、再レビュー手配か計画保留を判断する"
                          if isinstance(missing, list) and missing
                          else "マージ済み docs PR の review 指摘/COMMENT を確認して判断する")
                return {"actor": "human", "action": action,
                        "command": f"@orch summary --plan-id {plan_id}", "requires_human": True}
        return {"actor": "human", "action": warning.strip(), "command": "@orch status", "requires_human": True}

    pending = [item for item in state_records("requirements", root)
               if item.get("status") == "clarified" and item.get("confirmation_status") == "pending"]
    if pending:
        return {"actor": "human", "action": "要件summaryを確認し、修正点または承認を回答する",
                "command": None, "requires_human": True}

    actionable = []
    for plan in plans:
        if plan.get("status") not in {"draft", "approved"} or plan.get("external_source"):
            continue
        action = plan_user_action(plan, records)
        if not action:
            continue
        if action.startswith(("@orch ", "人", "指摘を確認", "taskを作成")):
            actor = "human"
        elif action.startswith("agent:"):
            actor = "agent"
        else:
            actor = "orchestrator"
        actionable.append((actor == "human", str(plan.get("updated_at") or ""), actor, action))
    if actionable:
        _human, _updated, actor, action = max(actionable)
        return {"actor": actor, "action": action, "command": plan_action_command(action),
                "requires_human": actor == "human"}
    active = next((task for task in unfinished if task.get("state") == "busy" or task.get("task_status") == "in_progress"), None)
    if active:
        return {"actor": "agent", "action": f"task {command_id(active.get('task_id')) or '(invalid ID)'} の作業完了を待つ",
                "command": None, "requires_human": False}
    return {"actor": "orchestrator", "action": "新しい依頼を待つ", "command": None, "requires_human": False}


def execute(root: Path, command: dict[str, Any]) -> dict[str, Any]:
    verb = command.get("verb")
    params = command.get("params") if isinstance(command.get("params"), dict) else {}
    if verb == "status":
        from .monitor_data import state_records, workflow_warning_line
        from .project_artifacts import discover_project_artifacts
        records = _task_records(root)
        counts: dict[str, int] = {}
        for task in records:
            state = str(task.get("state") or "unknown")
            counts[state] = counts.get(state, 0) + 1
        plans = state_records("plans", root)
        returns = []
        directory = root / "returns" / "orchestrator"
        candidates = sorted(directory.glob("review-*.json"), key=lambda item: item.stat().st_mtime, reverse=True) if directory.is_dir() else []
        for path in candidates:
            try:
                event = read_json(path)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
            if (isinstance(event, dict) and event.get("event") == "review_result"
                    and not event.get("consumed_at") and not _review_return_is_resolved(root, event)):
                returns.append(event)
        returns = returns[:20]
        warning = workflow_warning_line(plans)
        next_instruction = _next_instruction(root, records, plans, returns, warning)
        workspace = Path(str(command.get("workspace") or ".")).expanduser().resolve()
        project_artifacts = discover_project_artifacts(workspace)
        annotate_project_adoptions(project_artifacts, records)
        return {"workspace": command.get("workspace"), "task_count": len(records), "state_counts": counts,
                "workflow_warning": warning, "review_returns": returns,
                "next_instruction": next_instruction,
                "project_artifacts": project_artifacts, "queue_summary": queue_summary(root)}
    if verb == "review-ack":
        event_id = safe_id(str(params.get("event_id") or ""), "event_id")
        directory = root / "returns" / "orchestrator"
        with assignment_lock(root):
            matches = [path for path in directory.glob("review-*.json") if path.stem == event_id] if directory.is_dir() else []
            if len(matches) != 1:
                raise ValueError(f"review return does not exist: {event_id}")
            event = read_json(matches[0])
            event["consumed_at"] = now()
            atomic_write(matches[0], event)
        return {"event_id": event_id, "consumed": True}
    if verb == "command":
        return {"command": inspect_command(root, str(params.get("command_id") or ""))}
    if verb == "tasks":
        from .project_artifacts import discover_project_artifacts
        records = _task_records(root)
        state = params.get("state")
        workspace = Path(str(command.get("workspace") or ".")).expanduser().resolve()
        project_artifacts = discover_project_artifacts(workspace)
        workflow_tasks = [task for task in records if isinstance(task.get("adopted_from"), dict)]
        annotate_project_adoptions(project_artifacts, workflow_tasks)
        unadopted_project_tasks = [task for task in project_artifacts["tasks"] if not task.get("adopted")]
        return {"tasks": [task for task in records if not state or task.get("state") == state],
                "project_tasks": unadopted_project_tasks,
                "project_artifacts_warnings": project_artifacts["warnings"],
                "project_tasks_filter": "not_applied" if state else None}
    if verb == "adopt":
        workspace = Path(str(command.get("workspace") or ".")).expanduser().resolve()
        return adopt_project_task(root, workspace, str(params.get("project") or ""),
                                  str(params.get("task_id") or ""), str(command.get("actor") or "unknown"))
    if verb == "task":
        records = _task_records(root)
        task_id = safe_id(str(params.get("task_id") or ""), "task_id")
        for task in records:
            if task.get("task_id") == task_id:
                return {"task": task}
        raise ValueError(f"task does not exist: {task_id}")
    if verb == "interview":
        action = params.get("action")
        if action in {"ask", "note", "close", "confirm"}:
            run_id = safe_id(str(params.get("run_id") or ""), "run_id")
            text = params.get("text")
            if action == "close":
                if text is not None and (not isinstance(text, str) or not text.strip()):
                    raise ValueError("interview summary must be non-empty")
            elif action != "confirm" and (not isinstance(text, str) or not text.strip()):
                raise ValueError("interview message must be non-empty")
            with assignment_lock(root):
                run_path = queue_root(root) / "runs" / f"{run_id}.json"
                run = read_json(run_path)
                if not run or run.get("workspace") != command["workspace"]:
                    raise ValueError("run does not exist in this workspace")
                if action == "confirm":
                    if run.get("state") != "awaiting_confirmation" or not run.get("requirement_id"):
                        raise ValueError("interview summary is not awaiting confirmation")
                    requirement_path = root / "requirements" / f"{safe_id(run['requirement_id'], 'requirement_id')}.json"
                    requirement = read_json(requirement_path)
                    if not isinstance(requirement, dict):
                        raise ValueError("interview requirement is missing or malformed")
                    if requirement.get("confirmation_status") != "pending":
                        raise ValueError("interview summary is already confirmed")
                    # Confirmation is the workflow handoff: create one deterministic
                    # draft plan so the always-on monitor can assign plan-work. Write
                    # the plan first so a transient failure leaves the confirmation
                    # retryable; the existing plan is reused on that retry.
                    plan_id = safe_id(f"plan-{requirement['requirement_id']}", "plan_id")
                    plan_path = root / "plans" / f"{plan_id}.json"
                    plan = read_json(plan_path)
                    for other_path in (root / "plans").glob("*.json"):
                        if other_path == plan_path:
                            continue
                        other = read_json(other_path)
                        if (isinstance(other, dict)
                                and other.get("requirement_id") == requirement["requirement_id"]
                                and other.get("status") in {"draft", "approved"}):
                            raise ValueError(
                                f"an active plan already exists for requirement {requirement['requirement_id']}: "
                                f"{other.get('plan_id') or other_path.stem}"
                            )
                    if not plan:
                        plan_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                        spec = {key: requirement.get(key) for key in (
                            "background", "problem", "users", "acceptance_criteria", "scope",
                            "non_goals", "constraints", "open_questions", "assumptions", "risk_level",
                        )}
                        plan = {
                            "plan_id": plan_id,
                            "requirement_id": requirement["requirement_id"],
                            "title": requirement.get("desired_outcome") or "workflow plan",
                            "requirement": requirement.get("desired_outcome"),
                            **spec,
                            "task_ids": [],
                            "interview": requirement.get("interview", {}),
                            "workflow_contract": "v1",
                            "status": "draft",
                            "created_at": now(),
                            "updated_at": now(),
                        }
                        atomic_write(plan_path, plan)
                    elif plan.get("requirement_id") != requirement["requirement_id"] or plan.get("status") not in {"draft", "approved"}:
                        raise ValueError(f"an active plan already exists for requirement {requirement['requirement_id']}")
                    requirement["confirmation_status"] = "confirmed"
                    requirement["confirmed_at"] = requirement.get("confirmed_at") or now()
                    requirement["confirmed_by"] = requirement.get("confirmed_by") or command["actor"]
                    requirement["updated_at"] = now()
                    atomic_write(requirement_path, requirement)
                    run["state"] = "confirmed"
                    run["confirmed_at"] = run.get("confirmed_at") or now()
                    run["updated_at"] = now()
                    atomic_write(run_path, run)
                    return {"run": run, "requirement": requirement, "plan": plan, "confirmed": True}
                if action == "close":
                    if not run.get("interactive"):
                        raise ValueError("only interactive interviews can be closed")
                    if run.get("state") in {"completed", "confirmed"}:
                        return {"run": run, "reused": True}
                    if not text:
                        raise ValueError("interview close requires a structured JSON summary")
                    try:
                        spec = json.loads(text)
                    except (TypeError, ValueError, json.JSONDecodeError) as exc:
                        raise ValueError("interview close summary must be a JSON object") from exc
                    if not isinstance(spec, dict):
                        raise ValueError("interview close summary must be a JSON object")
                    required = ("background", "users", "problem", "desired_outcome", "scope", "non_goals", "constraints", "acceptance_criteria", "open_questions", "assumptions", "risk_level")
                    missing = [field for field in required if field not in spec]
                    if missing or spec.get("open_questions") or not spec.get("acceptance_criteria"):
                        raise ValueError("interview summary is not finalized; require all fields, no open_questions, and acceptance_criteria")
                    for field in ("background", "problem", "desired_outcome"):
                        if not isinstance(spec[field], str) or not spec[field].strip():
                            raise ValueError(f"interview summary {field} must be a non-empty string")
                    for field in ("users", "scope", "non_goals", "constraints", "acceptance_criteria", "open_questions", "assumptions"):
                        if not isinstance(spec[field], list) or not all(isinstance(item, str) and item.strip() for item in spec[field]):
                            raise ValueError(f"interview summary {field} must be a list of non-empty strings")
                    if spec.get("risk_level") not in {"low", "medium", "high"}:
                        raise ValueError("interview summary risk_level must be low, medium, or high")
                    for field in required:
                        reject_secret_values(spec[field], field)
                    requirement_id = f"interview-{safe_id(run_id, 'run_id')}"
                    requirement_path = root / "requirements" / f"{requirement_id}.json"
                    existing_requirement = read_json(requirement_path)
                    existing_run_id = existing_requirement.get("interview", {}).get("run_id") if isinstance(existing_requirement, dict) and isinstance(existing_requirement.get("interview"), dict) else None
                    if isinstance(existing_requirement, dict) and existing_requirement.get("status") in {"clarified", "approved"} and existing_run_id != run_id:
                        raise ValueError(f"requirement already finalized: {requirement_id}")
                    clean_spec = {field: spec[field] for field in required}
                    requirement = {"requirement_id": requirement_id, "status": "clarified", "confirmation_status": "pending", **clean_spec, "interview": {"run_id": run_id, "completed_at": now()}, "created_at": now(), "updated_at": now()}
                    atomic_write(requirement_path, requirement)
                    if text:
                        messages = run.setdefault("messages", [])
                        if not any(message.get("command_id") == command["command_id"] for message in messages):
                            messages.append({"role": "agent", "kind": "summary", "text": text, "actor": command["actor"], "command_id": command["command_id"], "created_at": now()})
                        run["summary"] = text
                    run["spec"] = requirement
                    run["requirement_id"] = requirement_id
                    run["state"] = "awaiting_confirmation"
                    run["closed_at"] = now()
                    run["updated_at"] = now()
                    atomic_write(run_path, run)
                    return {"run": run, "requirement": requirement, "confirmation_required": True}
                if not run.get("interactive") or run.get("state") in {"completed", "clarified", "awaiting_confirmation", "confirmed"}:
                    raise ValueError("interview is already closed")
                messages = run.setdefault("messages", [])
                if any(message.get("command_id") == command["command_id"] for message in messages):
                    return {"run": run, "reused": True}
                messages.append({"role": "agent" if action == "ask" else "human", "text": text, "actor": command["actor"], "command_id": command["command_id"], "created_at": now()})
                if action == "ask":
                    questions = run.setdefault("questions", [])
                    questions.append({"question_id": f"q-{len(questions) + 1}", "text": text})
                    run["state"] = "awaiting_answer"
                run["updated_at"] = now()
                atomic_write(run_path, run)
            return {"run": run}
        run_id = safe_id(str(params.get("run_id") or command["command_id"]), "run_id")
        questions = params.get("questions", [])
        if not isinstance(questions, list) or not all(isinstance(item, str) and item for item in questions):
            raise ValueError("interview questions must be a list of strings")
        if not questions and not params.get("interactive"):
            raise ValueError("interview requires a question or interactive mode")
        run = {
            "run_id": run_id,
            "workspace": command["workspace"],
            "operation": "interview",
            "actor": command["actor"],
            "providers": params.get("providers", []),
            "round": 1,
            "questions": [{"question_id": f"q-{index + 1}", "text": value} for index, value in enumerate(questions)],
            "answers": [],
            "interactive": bool(params.get("interactive")),
            "messages": [],
            "state": "awaiting_answer" if questions else ("interactive" if params.get("interactive") else "completed"),
            "created_at": now(),
            "updated_at": now(),
        }
        with assignment_lock(root):
            runs = queue_root(root) / "runs"
            existing = read_json(runs / f"{run_id}.json")
            if existing:
                return {"run": existing, "reused": True}
            atomic_write(runs / f"{run_id}.json", run)
        return {"run": run, "reused": False}
    if verb == "answer":
        run_id = safe_id(str(params.get("run_id") or ""), "run_id")
        question_id = safe_id(str(params.get("question_id") or ""), "question_id")
        value = params.get("value")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("answer value must be a non-empty string")
        with assignment_lock(root):
            run_path = queue_root(root) / "runs" / f"{run_id}.json"
            run = read_json(run_path)
            if not run or run.get("workspace") != command["workspace"]:
                raise ValueError("run does not exist in this workspace")
            if run.get("state") in {"completed", "clarified", "awaiting_confirmation", "confirmed"}:
                raise ValueError("interview is already closed")
            if run.get("round") != params.get("round", run.get("round")):
                raise ValueError("answer belongs to a stale interview round")
            if not any(item.get("question_id") == question_id for item in run.get("questions", [])):
                raise ValueError(f"question does not exist: {question_id}")
            if not any(item.get("question_id") == question_id for item in run.get("answers", [])):
                run.setdefault("answers", []).append({"question_id": question_id, "value": value, "actor": command["actor"], "command_id": command["command_id"]})
            if len(run["answers"]) >= len(run.get("questions", [])):
                run["state"] = "interactive" if run.get("interactive") else "answered"
            run["updated_at"] = now()
            atomic_write(run_path, run)
        return {"run": run}
    if verb == "assign":
        task_id = safe_id(str(params.get("task_id") or ""), "task_id")
        agent = safe_id(str(params.get("agent") or ""), "agent")
        completed = subprocess.run(
            [str(ROOT / "bin/agent-status"), "assign", "--workspace", command["workspace"], "--state-root", str(root), "--task-id", task_id, "--agent", agent],
            capture_output=True, text=True, check=False,
        )
        if completed.returncode != 0:
            raise ValueError(completed.stderr.strip() or completed.stdout.strip() or "assignment failed")
        try:
            return {"assignment": json.loads(completed.stdout)}
        except json.JSONDecodeError as exc:
            raise ValueError("assignment returned invalid JSON") from exc
    if verb == "plan":
        if params.get("action") == "approve":
            plan_id = safe_id(str(params.get("plan_id") or ""), "plan_id")
            completed = subprocess.run(
                [str(ROOT / "bin/agent-status"), "plan-approve", "--workspace", command["workspace"], "--state-root", str(root), "--plan-id", plan_id],
                capture_output=True, text=True, check=False,
            )
            if completed.returncode != 0:
                raise ValueError(completed.stderr.strip() or completed.stdout.strip() or "plan approval failed")
            try:
                result = {"plan": json.loads(completed.stdout), "approved": True}
            except json.JSONDecodeError as exc:
                raise ValueError("plan-approve returned invalid JSON") from exc
            configured = resolve_auto_assign_agents(root, command["workspace"])
            if not configured:
                return result
            try:
                agents = [safe_id(value, "agent") for value in configured]
            except ValueError as exc:
                result["auto_assign"] = {"state": "needs_human", "reason": str(exc)}
                return result
            # The monitor checks live pane idleness before assigning. The
            # controller cannot tell whether an unregistered hand-entered task
            # is occupying a worker pane, so approval only makes tasks ready.
            result["auto_assign"] = {"state": "waiting_for_idle_pane", "agents": agents}
            return result
        requirement_id = params.get("requirement_id")
        requirements_dir = root / "requirements"
        candidates = []
        for path in sorted(requirements_dir.glob("*.json")) if requirements_dir.is_dir() else []:
            try:
                item = read_json(path)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
            if isinstance(item, dict) and item.get("status") == "clarified" and path.stem == item.get("requirement_id") and isinstance(item.get("requirement_id"), str) and (not requirement_id or item.get("requirement_id") == requirement_id):
                candidates.append(item)
        if not requirement_id and len(candidates) > 1:
            raise ValueError("plan requires --requirement-id when multiple clarified requirements exist")
        requirement = candidates[0] if candidates else None
        if not requirement:
            if requirement_id:
                raise ValueError(f"requirement is missing or not clarified: {requirement_id}")
            raise ValueError("plan requires a clarified requirement; complete @orch interview first")
        if requirement.get("confirmation_status") == "pending":
            raise ValueError("plan requires explicit confirmation of the interview summary")
        plan_id = safe_id(str(params.get("plan_id") or f"plan-{requirement['requirement_id']}"), "plan_id")
        title = str(params.get("title") or requirement.get("desired_outcome") or "workflow plan")
        for candidate_path in (root / "plans").glob("*.json"):
            if candidate_path.stem == plan_id:
                continue
            candidate = read_json(candidate_path)
            if (isinstance(candidate, dict)
                    and candidate.get("requirement_id") == requirement["requirement_id"]
                    and candidate.get("status") in {"draft", "approved"}):
                raise ValueError(
                    f"an active plan already exists for requirement {requirement['requirement_id']}: "
                    f"{candidate.get('plan_id') or candidate_path.stem}"
                )
        existing_plan = read_json(root / "plans" / f"{plan_id}.json")
        if isinstance(existing_plan, dict) and existing_plan:
            if existing_plan.get("requirement_id") != requirement["requirement_id"]:
                raise ValueError(f"plan already exists for another requirement: {plan_id}")
            if existing_plan.get("status") in {"draft", "approved"}:
                return {"plan": existing_plan, "requirement_id": requirement["requirement_id"], "reused": True}
            raise ValueError(f"plan ID cannot be reused while plan has status {existing_plan.get('status')}: {plan_id}")
        completed = subprocess.run(
            [str(ROOT / "bin/agent-status"), "plan-create", "--workspace", command["workspace"], "--state-root", str(root), "--plan-id", plan_id, "--requirement-id", str(requirement["requirement_id"]), "--title", title, "--workflow-contract", "v1"],
            capture_output=True, text=True, check=False,
        )
        if completed.returncode != 0:
            raise ValueError(completed.stderr.strip() or completed.stdout.strip() or "plan creation failed")
        try:
            return {"plan": json.loads(completed.stdout), "requirement_id": requirement["requirement_id"]}
        except json.JSONDecodeError as exc:
            raise ValueError("plan-create returned invalid JSON") from exc
    if verb == "task-draft":
        plan_id = safe_id(str(params.get("plan_id") or ""), "plan_id")
        required_text = ("task_id", "summary", "goal", "next_action")
        missing = [field for field in required_text if not isinstance(params.get(field), str) or not params[field].strip()]
        if missing:
            raise ValueError(f"task-draft requires non-empty fields: {', '.join(missing)}")
        acceptance = params.get("acceptance_criteria", [])
        if not isinstance(acceptance, list) or not all(isinstance(item, str) and item.strip() for item in acceptance):
            raise ValueError("task-draft acceptance_criteria must be a list of non-empty strings")
        metadata_options = {"repo": "--repo", "repo_dir": "--repo-dir", "branch": "--branch", "base_branch": "--base-branch", "purpose_key": "--purpose-key"}
        for key in metadata_options:
            value = params.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"task-draft {key} must be a non-empty string")
        task_id = safe_id(params["task_id"], "task_id")
        existing_task = read_json(root / "tasks" / f"{task_id}.json")
        if isinstance(existing_task, dict) and existing_task:
            plan_for_defaults = read_json(root / "plans" / f"{plan_id}.json")
            expected_metadata = {key: params.get(key) for key in metadata_options}
            if "purpose_key" not in params:
                expected_metadata["purpose_key"] = (plan_for_defaults.get("requirement_id") if isinstance(plan_for_defaults, dict) else None) or plan_id
            same_metadata = all(existing_task.get(key) == value for key, value in expected_metadata.items())
            if all(existing_task.get(key) == params[key] for key in ("plan_id", "summary", "goal", "next_action")) and existing_task.get("acceptance_criteria", []) == acceptance and same_metadata:
                plan_repaired = False
                with assignment_lock(root):
                    plan = read_json(root / "plans" / f"{plan_id}.json")
                    task_ids = plan.get("task_ids") if isinstance(plan, dict) else None
                    if not isinstance(task_ids, list):
                        raise ValueError(f"plan {plan_id} has invalid task_ids")
                    if task_id not in task_ids:
                        if plan.get("status") != "draft":
                            raise ValueError(f"task {task_id} is not linked to non-draft plan {plan_id}; operator must repair the approved plan")
                        plan["task_ids"] = [*task_ids, task_id]
                        plan["updated_at"] = now()
                        atomic_write(root / "plans" / f"{plan_id}.json", plan)
                        plan_repaired = True
                artifacts = _materialize_workflow_artifacts(command, root, plan_id, allow_auto_target=bool(existing_task.get("repo_dir")))
                return {"task": existing_task, "plan_id": plan_id, "reused": True, "plan_repaired": plan_repaired, "artifacts": artifacts}
            raise ValueError(f"task already exists with different draft metadata: {task_id}")
        args = [str(ROOT / "bin/agent-status"), "task-create", "--workspace", command["workspace"], "--state-root", str(root), "--plan-id", plan_id, "--task-id", task_id, "--summary", params["summary"], "--goal", params["goal"], "--next-action", params["next_action"]]
        for item in acceptance:
            args.extend(["--acceptance-criteria", item])
        for key, option in metadata_options.items():
            if params.get(key):
                args.extend([option, str(params[key])])
        completed = subprocess.run(args, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise ValueError(completed.stderr.strip() or completed.stdout.strip() or "task creation failed")
        try:
            task = json.loads(completed.stdout)
            return {"task": task, "plan_id": plan_id, "artifacts": _materialize_workflow_artifacts(command, root, plan_id, allow_auto_target=bool(task.get("repo_dir")))}
        except json.JSONDecodeError as exc:
            raise ValueError("task-create returned invalid JSON") from exc
    if verb == "summary":
        from .workflow_summary import render_workflow_summary

        plan_id = params.get("plan_id")
        if plan_id is not None:
            plan_id = safe_id(str(plan_id), "plan_id")
        return {"summary": render_workflow_summary(root, plan_id)}
    if verb == "explain-video":
        language = params.get("language", "ja")
        if language not in VIDEO_LANGUAGES:
            raise ValueError(f"unsupported video language: {language}")
        voice = params.get("voice")
        if voice is not None and (not isinstance(voice, str) or not VIDEO_VALUE.fullmatch(voice)):
            raise ValueError("video voice must use a safe provider:id value")
        bgm = params.get("bgm")
        if bgm is not None:
            bgm_path = Path(str(bgm))
            if bgm_path.is_absolute() or any(part.startswith(".") for part in bgm_path.parts):
                raise ValueError("video bgm must be a workspace-relative public asset")
            resolved_bgm = (Path(str(command["workspace"])) / bgm_path).resolve()
            if Path(str(command["workspace"])).resolve() not in resolved_bgm.parents:
                raise ValueError("video bgm must remain inside the workspace")
            bgm = bgm_path.as_posix()
        plan_id = params.get("plan_id")
        plan_paths = sorted((root / "plans").glob("*.json")) if (root / "plans").is_dir() else []
        plans = []
        for path in plan_paths:
            try:
                item = read_json(path)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
            if isinstance(item, dict) and not item.get("external_source") and item.get("status") == "approved" and (not plan_id or item.get("plan_id") == plan_id):
                plans.append(item)
        plan = max(plans, key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""), default=None)
        if not plan:
            raise ValueError("explain-video requires an approved plan; create and approve the plan first")
        requirement_id = plan.get("requirement_id")
        if not isinstance(requirement_id, str) or not requirement_id:
            raise ValueError("explain-video requires an approved plan linked to a clarified requirement")
        requirement = read_json(root / "requirements" / f"{safe_id(requirement_id, 'requirement_id')}.json")
        if not isinstance(requirement, dict) or requirement.get("status") != "clarified":
            raise ValueError(f"explain-video requires clarified requirement: {requirement_id}")
        task_ids = set(plan.get("task_ids", []))
        tasks = [task for task in _task_records(root) if task.get("task_id") in task_ids]
        request = {
            "schema_version": 1,
            "request_id": command["command_id"],
            "workspace": command["workspace"],
            "source": {"requirement_id": requirement_id, "plan_id": plan.get("plan_id")},
            "language": language,
            "voice": voice,
            "bgm": bgm,
            "spec": requirement,
            "plan": plan,
            "tasks": tasks,
            "state": "queued",
            "created_at": now(),
        }
        request_path = queue_root(root) / "video-requests" / f"{command['command_id']}.json"
        task = video_task(root, request, request_path)
        with assignment_lock(root):
            atomic_write(request_path, request)
            task_path = root / "tasks" / f"{task['task_id']}.json"
            if not task_path.exists():              # a retried command keeps the first task
                atomic_write(task_path, task)
        return {"video_request": request, "task_id": task["task_id"]}
    raise ValueError(f"unsupported orchestrator command: {verb}")


def video_copy_dir(workspace: Path) -> str | None:
    """agent-context.json temporary_dirs.videos: a folder where people watch the videos (optional).

    Checked like the context's reference paths: `~`/variables expanded, relative to the workspace,
    no credential folders, outside the workspace only with allow_external_nonsecret, must exist.
    A Windows path (C:\\temp\\videos, /c:/temp/videos) is turned into its WSL path (/mnt/c/temp/videos).
    An unusable value is ignored (no copy), never passed to the agent.
    """
    from .context import check_path, expand_path
    try:
        context = json.loads((workspace / "agent-context.json").read_text(encoding="utf-8"))
        value = context.get("temporary_dirs", {}).get("videos")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(value, str) or not value.strip() or any(ch in value for ch in "\r\n\t\0"):
        return None
    value = value.strip()
    drive = re.match(r"^/?([A-Za-z]):[\\/]*(.*)$", value)
    if drive:
        value = f"/mnt/{drive.group(1).lower()}/" + drive.group(2).replace("\\", "/").strip("/")
    try:
        path = expand_path(value, workspace.resolve())
        check_path(path, workspace.resolve(), allow_external=bool(context.get("allow_external_nonsecret")))
    except (OSError, ValueError):
        return None
    return str(path) if path.is_dir() else None


def video_task(root: Path, request: dict[str, Any], request_path: Path) -> dict[str, Any]:
    """A ready task that the monitor assigns to an idle agent: make the plan's explainer video.

    The agent uses the product-intro-video skill in plan mode (install it with `agent-workflow skills install`).
    The video and its work files stay under the state folder; nothing is committed.
    """
    plan_id = str(request["source"]["plan_id"])
    task_id = safe_id(f"video-{plan_id}"[:60] + "-" + str(request["request_id"])[:8], "task_id")
    out_dir = root / "videos" / task_id
    # The plan's docs live in a repository of the workspace (or its -workflow-<plan_id> worktree).
    workspace = Path(str(request["workspace"]))
    # Same places the docs PR uses: each plan task's repo_dir, the workspace itself, then its repositories.
    from .context import expand_path
    roots: list[Path] = []
    for item in request.get("tasks", []):
        try:
            if item.get("repo_dir"):
                roots.append(expand_path(str(item["repo_dir"]), workspace))   # relative = from the workspace
        except (OSError, ValueError):
            continue
    try:
        roots += [workspace, *sorted(p for p in workspace.iterdir() if p.is_dir())]
    except OSError:
        roots.append(workspace)                    # unreadable workspace: the request JSON is used
    docs = next((root_dir / "docs" / "workflows" / plan_id for root_dir in roots
                 if (root_dir / "docs" / "workflows" / plan_id / "plan.md").is_file()), None)
    copy_dir = video_copy_dir(workspace)
    options = ", ".join(f"{key}={request[key]}" for key in ("language", "voice", "bgm") if request.get(key))
    return {
        "task_id": task_id,
        "plan_id": plan_id,
        "purpose_key": task_id,                    # its own work folder; never reuse the plan's worktree
        "task_kind": "video",                      # no repo/branch/PR: prompt, resume, cleanup and monitor know
        "summary": f"計画の説明動画: {plan_id}",
        "goal": (f"Make a short video that explains the core of approved plan {plan_id} with the "
                 f"product-intro-video skill in plan mode (scripts/plan-scenes.mjs, references/plan-explainer.md). "
                 + (f"Plan documents: {docs}. " if docs else f"No plan.md was found: use the plan and tasks in {request_path}. ")
                 + f"Options: {options or 'defaults'}. "
                 f"Work and write the video only in {out_dir}; commit nothing. No personal data, no secrets."
                 + (f" When done, also copy plan.mp4 to {copy_dir}/{task_id}.mp4 for people to watch." if copy_dir else "")),
        "acceptance_criteria": [
            f"{out_dir}/plan.mp4 exists, 1.5-3 minutes, narrated, explains why / what changes / done when / tasks",
            "frames checked (no clipped text or black frames) and loudness about -16 LUFS",
            "the cards say only what the plan says",
            *([f"copied to {copy_dir}/{task_id}.mp4"] if copy_dir else []),
        ],
        "next_action": f"product-intro-video の plan mode で動画を作り、{out_dir}/plan.mp4 に置いて status end で完了にする",
        "video_request": str(request_path),
        "video_output": str(out_dir / "plan.mp4"),
        **({"video_copy": f"{copy_dir}/{task_id}.mp4"} if copy_dir else {}),
        "phase": "coding",
        "state": "idle",
        "task_status": "ready",
        "pipeline_managed": True,
        "created_at": now(),
        "updated_at": now(),
    }


def _expired(command: dict[str, Any]) -> bool:
    try:
        return float(command.get("lease_until", 0)) <= time.time()
    except (TypeError, ValueError, OverflowError):
        return True


def _process_identity(pid: int) -> tuple[str, str] | None:
    """Return Linux process state and start-time ticks to distinguish PID reuse."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    fields = stat[stat.rfind(")") + 1:].split()
    if len(fields) <= 19:
        return None
    return fields[0], fields[19]


def _processing_owner_alive(command: dict[str, Any]) -> bool:
    try:
        pid = int(command.get("processing_pid", 0))
        if pid < 1:
            return False
        identity = _process_identity(pid)
        if identity:
            state, start_time = identity
            if state == "Z":
                return False
            recorded_start = command.get("processing_pid_start")
            if recorded_start is not None and start_time != str(recorded_start):
                return False
        os.kill(pid, 0)
        return True
    except (TypeError, ValueError, OverflowError, ProcessLookupError):
        return False
    except PermissionError:
        return True


def _pipeline_event_for_command(command: dict[str, Any]) -> dict[str, Any] | None:
    verb = command.get("verb")
    params = command.get("params") if isinstance(command.get("params"), dict) else {}
    result = command.get("result") if isinstance(command.get("result"), dict) else {}
    action = params.get("action")
    if verb == "interview":
        event_action = {
            "ask": "question_added", "answer": "answer_recorded", "note": "context_noted",
            "close": "summary_ready", "confirm": "summary_confirmed",
        }.get(action, "interview_started")
        stage = "interview" if action != "confirm" else "plan"
    elif verb == "answer":
        event_action, stage = "interview_answered", "interview"
    elif verb == "review-ack":
        event_action, stage = "review_acknowledged", "plan_review"
    else:
        return None
    plan = result.get("plan") if isinstance(result.get("plan"), dict) else {}
    task = result.get("task") if isinstance(result.get("task"), dict) else {}
    requirement = result.get("requirement") if isinstance(result.get("requirement"), dict) else {}
    return {
        "actor": str(command.get("actor") or "unknown"),
        "stage": stage,
        "action": event_action,
        "status": str(command.get("state") or "unknown"),
        "command_id": command.get("command_id"),
        "plan_id": plan.get("plan_id") or params.get("plan_id"),
        "requirement_id": requirement.get("requirement_id") or params.get("requirement_id"),
        "task_id": task.get("task_id") or params.get("task_id"),
        "reason": command.get("error"),
        "source": "orchestrator",
    }


def process_once(root: Path, expected_workspace: Path | None = None) -> list[dict[str, Any]]:
    base = queue_root(root)
    commands = base / "commands"
    results = base / "results"
    idempotency = base / "idempotency"
    processed = []
    paths = sorted(commands.glob("*.json")) if commands.is_dir() else []
    for path in paths:
        command = None
        with assignment_lock(root):
            try:
                command = read_json(path)
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                quarantine = base / "quarantine"
                quarantine.mkdir(parents=True, exist_ok=True)
                path.rename(quarantine / path.name)
                continue
            try:
                if not isinstance(command, dict):
                    raise ValueError("command must be an object")
                command_id = safe_id(str(command.get("command_id") or ""), "command_id")
                safe_id(str(command.get("idempotency_key") or ""), "idempotency_key")
                if not isinstance(command.get("workspace"), str) or not isinstance(command.get("actor"), str):
                    raise ValueError("command requires workspace and actor")
                safe_id(command["actor"], "actor")
                if command_id != path.stem or command.get("schema_version") != 1 or command.get("verb") not in COMMANDS:
                    raise ValueError("malformed command envelope")
            except (ValueError, TypeError):
                quarantine = base / "quarantine"
                quarantine.mkdir(parents=True, exist_ok=True)
                path.rename(quarantine / path.name)
                continue
            if command.get("state") == "processing":
                if not _expired(command):
                    continue
                if _processing_owner_alive(command):
                    continue
                command["state"] = "queued"
            if command.get("state") != "queued":
                continue
            if expected_workspace is not None and Path(str(command.get("workspace"))).resolve() != expected_workspace.resolve():
                command["state"] = "failed"
                command["error"] = "command workspace does not match controller workspace"
                command["updated_at"] = now()
                atomic_write(path, command)
                atomic_write(results / f"{command['command_id']}.json", command)
                atomic_write(idempotency / f"{command['idempotency_key']}.json", {
                    "command_id": command["command_id"],
                    "payload_hash": command.get("payload_hash"),
                    "state": "failed",
                    "error": command["error"],
                })
                continue
            command["state"] = "processing"
            command["processing_at"] = time.time()
            command["lease_until"] = time.time() + 30
            command["processing_pid"] = os.getpid()
            process_identity = _process_identity(os.getpid())
            if process_identity:
                command["processing_pid_start"] = process_identity[1]
            command["processing_token"] = uuid.uuid4().hex
            command["updated_at"] = now()
            processing_token = command["processing_token"]
            atomic_write(path, command)
        try:
            result = {"state": "succeeded", "result": execute(root, command)}
        except (OSError, ValueError, TypeError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
            result = {"state": "failed", "error": str(exc)}
        with assignment_lock(root):
            command = read_json(path)
            if command.get("state") != "processing" or command.get("processing_token") != processing_token:
                continue
            command.update(result)
            command["state"] = result["state"]
            command.pop("lease_until", None)
            command.pop("processing_pid", None)
            command.pop("processing_pid_start", None)
            command.pop("processing_token", None)
            command["updated_at"] = now()
            atomic_write(path, command)
            atomic_write(results / f"{command['command_id']}.json", command)
            atomic_write(idempotency / f"{command['idempotency_key']}.json", {
                "command_id": command["command_id"],
                "payload_hash": command["payload_hash"],
                "state": command["state"],
                "result": command.get("result"),
                "error": command.get("error"),
            })
        event = _pipeline_event_for_command(command) if command.get("state") == "succeeded" else None
        if event:
            append_pipeline_event(root, event)
        processed.append(command)
    return processed


def run_controller(root: Path, expected_workspace: Path | None = None, once: bool = False, interval: float = 0.5,
                   tick_interval: float | None = None) -> None:
    """Process queued commands, and every tick_interval seconds run the @orch tick in the background.

    The tick (orch_tick.run_tick) moves plans and tasks forward even when no monitor is open.
    tick_interval None reads AGENT_WORKFLOW_ORCH_TICK_INTERVAL (default 60); 0 turns it off.
    """
    import threading

    from . import orch_tick

    period = orch_tick.tick_interval() if tick_interval is None else max(0.0, tick_interval)
    workspace = expected_workspace or root.parent.parent
    next_tick = 0.0
    worker: threading.Thread | None = None
    while True:
        process_once(root, expected_workspace=expected_workspace)
        now = time.monotonic()
        if period and now >= next_tick and (worker is None or not worker.is_alive()):
            next_tick = now + period
            worker = threading.Thread(
                target=orch_tick.run_tick, name="orch-tick", daemon=True,
                kwargs={"workspace": workspace, "root": root, "state_root": str(root),
                        "interval": period},
            )
            worker.start()
        if once:
            if worker is not None:
                worker.join()
            return
        time.sleep(interval)
