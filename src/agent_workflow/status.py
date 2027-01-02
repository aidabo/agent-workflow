from __future__ import annotations

import argparse
import contextlib
import io
import fcntl
from collections import deque
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
import tempfile
import shutil
from urllib.parse import quote, urlparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from .context import check_path, expand_path
from agent_workflow.monitor_data import blocks_plan_work_assignment, state_records
from .workflow_config import load_workspace_workflow_config
from .next_actor import stage_actor
from .providers import NAMES
from .task_lifecycle import (DESIGN_PHASES, LIFECYCLE_STATUSES, assignment_error, is_cross_review_task, lifecycle_error,
                             task_waits_for_decision)


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "cross-review"))
from gh_api_guard import RateLimitCooldown, run_gh  # noqa: E402

PHASES = {
    "docs", "docs_review", "docs_human_review", "assigned", "coding", "test",
    "code_review", "code_human_review", "done",
}
STATES = {"busy", "waiting_user", "blocked", "stale", "needs_human", "idle", "done"}
TASK_STATUSES = {"planned", "ready", "in_progress", "ready_for_review", "needs_human", "done"}
REVIEW_STATUSES = {"pending", "approved", "reviewed", "changes_requested", "needs_you"}
PLAN_REVIEW_STATUSES = {"pending", "approved", "reviewed", "changes_requested", "needs_human"}
ALLOWED_PHASE_STATUS = {
    "docs": {"planned", "ready", "in_progress", "ready_for_review"},
    "docs_review": {"in_progress", "ready_for_review"},
    "docs_human_review": {"ready_for_review"},
    "assigned": {"ready", "in_progress"},
    "coding": {"in_progress"},
    "test": {"in_progress"},
    "code_review": {"ready_for_review"},
    "code_human_review": {"ready_for_review"},
    "done": {"done"},
}
SAFE_ID = re.compile(r"^[A-Za-z0-9._-]+$")
SECRET_VALUE = re.compile(
    # sk-/rk- keys must not be preceded by an identifier character, so ids such as
    # "plan-work-review-..." (…wo"rk-") or "task_sk-..." are not mistaken for keys;
    # "sk-…" at the start, after "=", a space or a quote is still rejected.
    r"(AKIA[0-9A-Z]{16}|(?<![A-Za-z0-9_])(?:sk|rk)-[A-Za-z0-9_-]{20,}|"
    r"(?:gh[pousr]|github_pat|xox[baprs])_[A-Za-z0-9_-]{20,}|"
    r"https://[^\s/]+/api/webhooks/[A-Za-z0-9_/-]{20,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    # Keyword assignments accept short ASCII values, but only environment-style
    # uppercase suffixes; this avoids treating natural-language policy text as a secret.
    r"(?i:(?<![A-Za-z0-9])(?:password|passwd|secret|token|api[_-]?key))"
    r"[A-Z0-9_]*\s*[:=]\s*[\"']?[!-~]+[\"']?(?=\s|$))"
)


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def safe_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not value or value in {".", ".."} or not SAFE_ID.fullmatch(value):
        raise ValueError(f"invalid {label}: use only A-Z/a-z/0-9/._- and never . or ..")
    return value


def state_root(workspace: Path, explicit: str | None) -> Path:
    from_env = os.environ.get("AGENT_WORKFLOW_STATE_ROOT")
    env_workspace = os.environ.get("AGENT_WORKFLOW_WORKSPACE")
    if not explicit and from_env and env_workspace:
        # The env state root belongs to the session's workspace. A --workspace outside it
        # (another project, a test folder) must not silently write into that state.
        owner = Path(env_workspace).expanduser().resolve()
        target = Path(workspace).expanduser().resolve()
        if target != owner and owner not in target.parents:
            raise ValueError(
                f"AGENT_WORKFLOW_STATE_ROOT is for workspace {owner}, not {target}; "
                "pass --state-root, or unset AGENT_WORKFLOW_STATE_ROOT / AGENT_WORKFLOW_WORKSPACE for this workspace")
    configured = explicit or from_env
    root = Path(configured).expanduser() if configured else workspace / ".agent-workflow" / "state"
    return root.resolve()


def path_for(root: Path, kind: str, identifier: str) -> Path:
    safe_id(identifier, kind)
    candidate = (root / kind / f"{identifier}.json").resolve()
    if root not in candidate.parents:
        raise ValueError("state path escapes state root")
    return candidate


def plan_path(root: Path, plan_id: str) -> Path:
    return path_for(root, "plans", plan_id)


def requirement_path(root: Path, requirement_id: str) -> Path:
    return path_for(root, "requirements", requirement_id)


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write(path: Path, value: dict[str, Any]) -> None:
    root = path.parents[1]
    root.parent.mkdir(parents=True, exist_ok=True)
    if root.parent.name == ".agent-workflow":
        root.parent.chmod(0o700)
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    payload = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
        path.chmod(0o600)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def reject_secret(value: str | None, label: str) -> None:
    if value and SECRET_VALUE.search(value):
        raise ValueError(f"secret-like value is not allowed in {label}")


def reject_secret_values(value: Any, label: str) -> None:
    if isinstance(value, str):
        reject_secret(value, label)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            reject_secret_values(item, f"{label}[{index}]")
    elif isinstance(value, dict):
        for key, item in value.items():
            reject_secret_values(item, f"{label}.{key}")


def active_task_owners(root: Path, task_id: str) -> list[str]:
    owners: list[str] = []
    for path in sorted((root / "agents").glob("*.json")):
        try:
            record = read_json(path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        active_task_ids = record.get("active_task_ids") if isinstance(record, dict) else None
        if isinstance(active_task_ids, list) and task_id in active_task_ids:
            owners.append(str(record.get("agent") or path.stem))
    return owners


def replaceable_task(existing: dict[str, Any], root: Path, task_id: str) -> bool:
    return (
        existing.get("pipeline_managed") is True
        and existing.get("task_status") == "ready"
        and existing.get("state") == "idle"
        and not existing.get("agent")
        and not active_task_owners(root, task_id)
    )


def _command_plan_create_impl(args: argparse.Namespace) -> int:
    plan_id = safe_id(args.plan_id, "plan_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    requirement = None
    if args.requirement_id:
        requirement_id = safe_id(args.requirement_id, "requirement_id")
        requirement = read_object(requirement_path(root, requirement_id), "requirement")
        if requirement.get("status") != "clarified":
            raise ValueError(f"requirement {requirement_id} must be clarified before plan creation")
        if requirement.get("confirmation_status") == "pending":
            raise ValueError(f"requirement {requirement_id} requires interview summary confirmation before plan creation")
    if not args.requirement and requirement is None:
        raise ValueError("plan-create requires --requirement or --requirement-id")
    source = requirement or {}
    values = {
        "plan_id": plan_id,
        "title": args.title,
        "requirement": args.requirement or source.get("desired_outcome"),
        "requirement_id": args.requirement_id,
        "background": source.get("background", ""),
        "problem": source.get("problem", ""),
        "users": args.users or source.get("users", []),
        "acceptance_criteria": args.acceptance_criteria or source.get("acceptance_criteria", []),
        "scope": args.scope or source.get("scope", []),
        "non_goals": args.non_goals or source.get("non_goals", []),
        "constraints": args.constraints or source.get("constraints", []),
        "open_questions": args.open_questions or source.get("open_questions", []),
        "assumptions": args.assumptions or source.get("assumptions", []),
        "task_ids": [],
        "risk_level": args.risk_level or source.get("risk_level", "medium"),
        "interview": source.get("interview", {}),
        "status": "draft",
        "created_at": now(),
        "updated_at": now(),
    }
    if not args.requirement_id:
        values.pop("requirement_id")
    for key, value in values.items():
        reject_secret_values(value, key)
    path = plan_path(root, plan_id)
    if path.exists():
        existing = read_json(path)
        if not args.force:
            raise ValueError(f"plan already exists: {plan_id} (use --force to replace draft)")
        if not isinstance(existing, dict) or existing.get("status") != "draft":
            raise ValueError("--force can replace draft plans only")
        existing_task_ids = existing.get("task_ids")
        if isinstance(existing_task_ids, list):
            values["task_ids"] = existing_task_ids
        if "ai_review" in existing:
            existing_review = existing["ai_review"]
            if isinstance(existing_review, dict):
                values["ai_review"] = {**existing_review, "status": "pending", "updated_at": now()}
            else:
                raise ValueError("cannot replace a plan with malformed ai_review")
    atomic_write(path, values)
    print(json.dumps(values, ensure_ascii=False, indent=2))
    return 0


def _command_task_create_impl(args: argparse.Namespace) -> int:
    task_id = safe_id(args.task_id, "task_id")
    plan_id = safe_id(args.plan_id, "plan_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    plan_path_value = plan_path(root, plan_id)
    if not plan_path_value.is_file():
        raise ValueError(f"plan does not exist: {plan_id}")
    plan = read_json(plan_path_value)
    if not isinstance(plan, dict) or plan.get("status") != "draft":
        raise ValueError("task drafts can be added to draft plans only")
    agent = safe_id(args.agent, "agent") if args.agent else None
    depends_on = [safe_id(dep, "depends_on") for dep in args.depends_on]
    if task_id in depends_on:
        raise ValueError("task cannot depend on itself")
    if len(set(depends_on)) != len(depends_on):
        raise ValueError("depends_on must be unique")
    values = {
        "task_id": task_id,
        "plan_id": plan_id,
        "agent": agent,
        "summary": args.summary,
        "goal": args.goal,
        "next_action": args.next_action or args.goal,
        "lifecycle_status": args.lifecycle_status or "continue",
        "repo": args.repo,
        "repo_dir": args.repo_dir,
        "branch": args.branch,
        "base_branch": args.base_branch,
        "purpose_key": args.purpose_key or plan.get("requirement_id") or plan_id,
        "acceptance_criteria": args.acceptance_criteria,
        "depends_on": depends_on,
        "phase": "docs",
        "state": "idle",
        "task_status": "ready",
        "pipeline_managed": True,
        "created_at": now(),
        "updated_at": now(),
    }
    if plan.get("workflow_contract") == "v1" and values.get("repo_dir"):
        target_dir = expand_path(str(values["repo_dir"]), workspace)
        if target_dir == workspace or workspace not in target_dir.parents:
            raise ValueError("workflow task repo_dir must identify a repository inside workspace")
    for key, value in values.items():
        reject_secret_values(value, key)
    path = path_for(root, "tasks", task_id)
    if path.exists():
        existing = read_json(path)
        if not args.force:
            raise ValueError(f"task already exists: {task_id} (use --force to replace draft)")
        if not isinstance(existing, dict) or not replaceable_task(existing, root, task_id):
            raise ValueError("--force can replace only idle, unassigned pipeline-managed ready tasks")
    else:
        existing = None
    old_plan_id = existing.get("plan_id") if isinstance(existing, dict) else None
    old_plan_path = plan_path(root, old_plan_id) if old_plan_id and old_plan_id != plan_id else None
    old_plan = None
    if old_plan_path is not None:
        old_plan = read_json(old_plan_path)
        if not isinstance(old_plan, dict) or old_plan.get("status") != "draft":
            raise ValueError("--force cannot move a task out of a non-draft plan")
    task_ids = plan.get("task_ids") if isinstance(plan, dict) else None
    if not isinstance(task_ids, list):
        task_ids = []
    if task_id not in task_ids:
        plan["task_ids"] = [*task_ids, task_id]
    if plan.get("workflow_contract") == "v1":
        targets = []
        incomplete = []
        for linked_id in plan["task_ids"]:
            linked = (values if linked_id == task_id
                      else read_json(path_for(root, "tasks", safe_id(str(linked_id), "task_id"))))
            if not isinstance(linked, dict) or not linked.get("repo") or not linked.get("repo_dir"):
                incomplete.append(str(linked_id))
                continue
            target_dir = expand_path(str(linked["repo_dir"]), workspace)
            if target_dir != workspace and workspace not in target_dir.parents:
                raise ValueError("workflow target repository must stay inside workspace")
            targets.append((str(linked["repo"]), str(target_dir)))
        unique_targets = sorted(set(targets))
        if incomplete:
            plan.pop("repo", None)
            plan.pop("repo_dir", None)
            plan["workflow_target"] = {"state": "needs_human", "reason": f"task repository metadata is missing: {', '.join(incomplete)}"}
        elif len(unique_targets) == 1:
            plan["repo"], plan["repo_dir"] = unique_targets[0]
            plan["workflow_target"] = {"state": "ready"}
        elif len(unique_targets) > 1:
            plan.pop("repo", None)
            plan.pop("repo_dir", None)
            plan["workflow_target"] = {"state": "needs_human", "reason": "plan tasks target multiple repositories"}
    atomic_write(path, values)
    plan["updated_at"] = now()
    atomic_write(plan_path_value, plan)
    if old_plan is not None:
        old_task_ids = old_plan.get("task_ids")
        if isinstance(old_task_ids, list) and task_id in old_task_ids:
            old_plan["task_ids"] = [item for item in old_task_ids if item != task_id]
            old_plan["updated_at"] = now()
            atomic_write(old_plan_path, old_plan)
    print(json.dumps(values, ensure_ascii=False, indent=2))
    return 0


def command_task_list(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    records = []
    for path in sorted((root / "tasks").glob("*.json")):
        try:
            record = read_json(path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if not isinstance(record, dict):
            continue
        if args.plan_id and record.get("plan_id") != args.plan_id:
            continue
        records.append(record)
    print(json.dumps(records, ensure_ascii=False, indent=2))
    return 0


def dependency_is_done(task_id: str, records: dict[str, dict[str, Any]], visiting: set[str]) -> bool:
    if task_id in visiting:
        return False
    task = records.get(task_id)
    if not isinstance(task, dict) or task.get("_load_error"):
        return False
    if task.get("pr_outcome") == "closed_unmerged":
        replacement = task.get("superseded_by")
        return (dependency_is_done(replacement, records, visiting | {task_id})
                if isinstance(replacement, str) else False)
    if task.get("task_status") == "done" or task.get("state") == "done":
        has_unmerged_pr = isinstance(task.get("pr"), int) and not task.get("merged_at")
        if task.get("merge_waiting") is True and not task.get("merged_at"):
            has_unmerged_pr = True
        if not has_unmerged_pr:
            return True
    superseded_by = task.get("superseded_by")
    if isinstance(superseded_by, str):
        return dependency_is_done(superseded_by, records, visiting | {task_id})
    return False


def revision_review_block(task: dict[str, Any]) -> str | None:
    """Return an assignment blocker for a revision awaiting re-review."""
    if not task.get("previous_task_id"):
        return None
    review = task.get("revision_review")
    if not isinstance(review, dict):
        return "revision review is pending"
    if review.get("status") != "approved":
        return f"revision review is {review.get('status', 'missing')}"
    for key in ("critic_findings", "verifier_findings"):
        findings = review.get(key, [])
        if not isinstance(findings, list) or not all(isinstance(item, str) for item in findings):
            return f"revision review has malformed {key}"
        if findings:
            return f"revision review has unresolved {key}"
    return None


def inherit_execution_context(root: Path, task: dict[str, Any]) -> None:
    """Reuse one unambiguous active worktree for a same-purpose task."""
    if task.get("repo_dir") and task.get("branch"):
        return
    purpose_key = task.get("purpose_key") or task.get("plan_id")
    if not isinstance(purpose_key, str) or not purpose_key:
        return
    contexts: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
    for path in sorted((root / "tasks").glob("*.json")):
        if path.stem == task.get("task_id"):
            continue
        try:
            other = read_object(path, "task")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if other.get("state") == "done" or other.get("task_status") == "done":
            continue
        if other.get("superseded_by"):
            continue
        if (other.get("purpose_key") or other.get("plan_id")) != purpose_key:
            continue
        if task.get("repo") and other.get("repo") != task.get("repo"):
            continue
        context = (other.get("repo"), other.get("repo_dir"), other.get("branch"))
        if context[1] and context[2]:
            contexts[context] = other
    if len(contexts) > 1:
        raise ValueError(f"multiple active worktrees exist for purpose {purpose_key}; human selection required")
    if not contexts:
        return
    context = next(iter(contexts))
    source = contexts[context]
    for field in ("repo", "repo_dir", "branch"):
        if not task.get(field) and source.get(field):
            task[field] = source[field]
    task["execution_context_reused_from"] = source.get("task_id")


def command_assign_ready(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    max_merge_waiting = load_workspace_workflow_config(workspace)["max_merge_waiting_prs"]
    agents = [safe_id(agent, "agent") for agent in args.agent]
    if len(set(agents)) != len(agents):
        raise ValueError("agents must be unique")
    with assignment_lock(root):
        task_records: dict[str, dict[str, Any]] = {}
        for path in sorted((root / "tasks").glob("*.json")):
            try:
                record = read_object(path, "task")
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                waiting_id = path.stem
                task_records[waiting_id] = {"task_id": waiting_id, "_load_error": str(exc)}
                continue
            task_id = record.get("task_id", path.stem)
            if not isinstance(task_id, str) or not SAFE_ID.fullmatch(task_id):
                task_records[path.stem] = {"task_id": path.stem, "_load_error": "invalid task_id"}
                continue
            task_records[task_id] = record
        merge_waiting_count = count_merge_waiting_prs(task_records.values())
        merge_waiting_cap_reached = merge_waiting_count >= max_merge_waiting
        agent_records: dict[str, dict[str, Any]] = {}
        free_agents: list[str] = []
        for agent in agents:
            record = read_json(path_for(root, "agents", agent))
            if not isinstance(record, dict):
                record = {"agent": agent, "active_task_ids": []}
            agent_records[agent] = record
            if not active_ids(record):
                free_agents.append(agent)
        # Least recently used first, so work spreads over idle panes instead of always the first one.
        free_agents.sort(key=lambda name: str(agent_records[name].get("updated_at") or ""))
        candidates = []
        waiting = []
        for task_id in sorted(task_records):
            task = task_records[task_id]
            if not isinstance(task_id, str) or not SAFE_ID.fullmatch(task_id):
                continue
            if args.plan_id and task.get("plan_id") != args.plan_id:
                continue
            if task.get("_load_error"):
                waiting.append({"task_id": task_id, "reason": "malformed_task", "error": task["_load_error"]})
                continue
            if task.get("pipeline_managed") is not True or task.get("agent"):
                continue
            indexed_owners = active_task_owners(root, task_id)
            if indexed_owners:
                waiting.append({"task_id": task_id, "reason": "indexed_by_other_agent", "agents": indexed_owners})
                continue
            if task.get("state") not in {None, "idle"} or task.get("task_status") not in {None, "planned", "ready"}:
                continue
            lifecycle_block = assignment_error(task)
            if lifecycle_block:
                waiting.append({"task_id": task_id, "reason": lifecycle_block})
                continue
            plan_id = task.get("plan_id")
            plan = read_json(plan_path(root, plan_id)) if isinstance(plan_id, str) else {}
            if plan.get("status") != "approved":
                waiting.append({"task_id": task_id, "reason": "plan_not_approved"})
                continue
            if plan.get("on_hold"):
                waiting.append({"task_id": task_id, "reason": "plan_on_hold"})
                continue
            revision_block = revision_review_block(task)
            if revision_block:
                waiting.append({"task_id": task_id, "reason": "revision_review", "detail": revision_block})
                continue
            dependencies = task.get("depends_on", [])
            if not isinstance(dependencies, list) or not all(isinstance(dep, str) for dep in dependencies):
                raise ValueError(f"task {task_id} has malformed depends_on")
            incomplete = [dep for dep in dependencies if not dependency_is_done(dep, task_records, set())]
            if incomplete:
                closed_dependencies = [dep for dep in incomplete
                                       if task_records.get(dep, {}).get("pr_outcome") == "closed_unmerged"]
                waiting.append({
                    "task_id": task_id,
                    "reason": "dependency_closed_unmerged" if closed_dependencies else "dependencies",
                    "depends_on": incomplete,
                })
                continue
            try:
                inherit_execution_context(root, task)
            except ValueError as exc:
                waiting.append({"task_id": task_id, "reason": "ambiguous_execution_context", "detail": str(exc)})
                continue
            candidates.append(task)
        if merge_waiting_cap_reached:
            eligible_followups = []
            for task in candidates:
                if isinstance(task.get("review_followup"), dict):
                    eligible_followups.append(task)
                else:
                    waiting.append({"task_id": task["task_id"], "reason": "merge_waiting_cap",
                                    "count": merge_waiting_count, "limit": max_merge_waiting})
            candidates = eligible_followups
        assigned = []
        for task in candidates:
            if not free_agents:
                waiting.append({"task_id": task["task_id"], "reason": "no_free_agent"})
                continue
            agent = free_agents.pop(0)
            record = agent_records[agent]
            task["agent"] = agent
            task["phase"] = "assigned"
            task["state"] = "busy"
            task["task_status"] = "in_progress"
            task["assigned_at"] = now()
            task["assignment_id"] = uuid.uuid4().hex
            task["assignment_contract"] = 2
            task["updated_at"] = now()
            task["heartbeat_at"] = task["updated_at"]
            task.pop("stale_at", None)
            task.pop("previous_state", None)
            ids = sorted(set(active_ids(record) + [task["task_id"]]))
            record.update({"agent": agent, "active_task_ids": ids, "current_task_id": task["task_id"], "heartbeat_at": now(), "updated_at": now()})
            write_assignment_record(path_for(root, "tasks", task["task_id"]), task)
            write_assignment_record(path_for(root, "agents", agent), record)
            write_assignment_notification(root, agent, task)
            assigned.append({"task_id": task["task_id"], "agent": agent})
    for assignment in assigned:
        task = read_json(path_for(root, "tasks", safe_id(str(assignment["task_id"]), "task_id")))
        record_pipeline_event(root, {
            "actor": assignment["agent"], "stage": "implementation", "action": "task_assigned",
            "status": task.get("task_status") or "unknown", "plan_id": task.get("plan_id"),
            "task_id": assignment["task_id"], "repo": task.get("repo"), "branch": task.get("branch"),
            "source": "assign_ready",
        })
    print(json.dumps({"assigned": assigned, "waiting": waiting}, ensure_ascii=False, indent=2))
    return 0


def count_merge_waiting_prs(tasks: Any) -> int:
    """Count unique unmerged PRs whose tasks are released pending human merge."""
    keys = set()
    for task in tasks:
        if not isinstance(task, dict) or task.get("merge_waiting") is not True or task.get("merged_at"):
            continue
        repo, pr = task.get("repo"), task.get("pr")
        if isinstance(repo, str) and isinstance(pr, int):
            keys.add((repo, pr))
    return len(keys)


def command_assign_plan_work(args: argparse.Namespace) -> int:
    """Assign one draft-plan preparation/review task without approving implementation."""
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    max_review_rounds = load_workspace_workflow_config(workspace)["max_plan_review_rounds"]
    agents = [safe_id(agent, "agent") for agent in args.agent]
    waiting: list[dict[str, str]] = []
    selected: str | None = None
    task_id: str | None = None
    with assignment_lock(root):
        for plan_file in sorted((root / "plans").glob("*.json")):
            try:
                plan = read_object(plan_file, "plan")
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                waiting.append({"plan_id": plan_file.stem, "reason": "malformed_plan"})
                continue
            if plan.get("status") != "draft":
                continue
            requirement_id = plan.get("requirement_id")
            if not isinstance(requirement_id, str) or not SAFE_ID.fullmatch(requirement_id):
                waiting.append({"plan_id": plan_file.stem, "reason": "invalid_requirement_id"})
                continue
            try:
                requirement = read_json(requirement_path(root, requirement_id))
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                waiting.append({"plan_id": plan_file.stem, "reason": "malformed_requirement"})
                continue
            if (not isinstance(requirement, dict) or requirement.get("status") != "clarified"
                    or requirement.get("confirmation_status") == "pending"
                    or requirement.get("open_questions")):
                continue
            review = plan.get("ai_review")
            review_status = review.get("status") if isinstance(review, dict) else None
            if review_status == "changes_requested":
                review_history = review.get("history", []) if isinstance(review, dict) else []
                if not isinstance(review_history, list):
                    waiting.append({"plan_id": plan_file.stem, "reason": "malformed_review_history"})
                    continue
                review_round = len(review_history) + 1
                if review_round >= max_review_rounds:
                    reason = f"max_plan_review_rounds reached ({max_review_rounds})"
                    findings = review.get("critic_findings", [])
                    findings = [value for value in findings if isinstance(value, str)] if isinstance(findings, list) else []
                    if reason not in findings:
                        findings.append(reason)
                    plan["ai_review"] = {**review, "status": "needs_human", "critic_findings": findings, "updated_at": now()}
                    automation = dict(plan.get("workflow_automation")) if isinstance(plan.get("workflow_automation"), dict) else {}
                    automation["blocked"] = {
                        "reason": reason, "head_sha": review.get("reviewed_head") or review.get("head_sha"),
                        "source": "plan_review", "no_docs_pr": False, "retryable": True, "blocked_at": now(),
                    }
                    plan["workflow_automation"] = automation
                    plan["updated_at"] = now()
                    write_assignment_record(plan_file, plan)
                    waiting.append({"plan_id": plan_file.stem, "reason": reason})
                    continue
                kind = "review"
                next_action = "既存plan・task草案・AI review findingsを確認し（1つのplanは1つのrepoだけ）、指摘を解消してplanとtask草案をまとめて再レビューする。plan承認・実装task割当は行わない"
            elif not plan.get("task_ids") and review_status in {None, "not_started"}:
                kind = "draft"
                next_action = "確認済み要件と既存planを読み、task草案を作り（1つのplanは1つのrepoだけ。別repoのtaskは別planにする）、planとtask草案をまとめてreviewへ出す。人のplan承認・実装task割当は行わない"
            else:
                continue
            try:
                plan_id = safe_id(plan.get("plan_id"), "plan_id")
            except (ValueError, TypeError):
                waiting.append({"plan_id": plan_file.stem, "reason": "invalid_plan_id"})
                continue
            active_plan_work = False
            for path in (root / "tasks").glob("plan-work-*.json"):
                try:
                    value = read_json(path)
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    waiting.append({"plan_id": plan_id, "reason": f"malformed_plan_task:{path.stem}"})
                    continue
                if isinstance(value, dict) and value.get("plan_id") == plan_id and blocks_plan_work_assignment(value):
                    active_plan_work = True
            if active_plan_work:
                continue
            revision = (review.get("updated_at") if isinstance(review, dict) else None) or plan.get("updated_at") or "initial"
            digest = hashlib.sha256(str(revision).encode()).hexdigest()[:8]
            task_id = safe_id(f"plan-work-{kind}-{plan_id}-{digest}", "task_id")
            task_path = path_for(root, "tasks", task_id)
            try:
                existing = read_json(task_path)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                waiting.append({"plan_id": plan_id, "reason": "malformed_plan_task"})
                continue
            if (isinstance(existing, dict) and existing.get("plan_work") is True
                    and existing.get("state") == "stale"):
                previous_agent = existing.get("agent")
                if isinstance(previous_agent, str) and previous_agent:
                    previous_record = None
                    try:
                        previous_path = path_for(root, "agents", previous_agent)
                        previous_record = read_json(previous_path)
                    except (OSError, ValueError, TypeError, json.JSONDecodeError):
                        waiting.append({"plan_id": plan_id, "reason": f"malformed_agent:{previous_agent}"})
                    else:
                        if not isinstance(previous_record, dict):
                            waiting.append({"plan_id": plan_id, "reason": f"malformed_agent:{previous_agent}"})
                            previous_record = None
                    if isinstance(previous_record, dict):
                        previous_record["active_task_ids"] = [
                            value for value in active_ids(previous_record) if value != task_id
                        ]
                        current = current_task_for(previous_record, previous_record["active_task_ids"])
                        if current is None:
                            previous_record.pop("current_task_id", None)
                        else:
                            previous_record["current_task_id"] = current
                        previous_record["updated_at"] = now()
                        write_assignment_record(previous_path, previous_record)
                existing.update({
                    "agent": None, "phase": "docs", "state": "idle", "task_status": "ready",
                    "unassigned_at": now(), "updated_at": now(), "heartbeat_at": now(),
                })
                existing.pop("assignment_id", None)
                existing.pop("stale_at", None)
                existing.pop("previous_state", None)
                write_assignment_record(task_path, existing)
            if existing and not (isinstance(existing, dict) and existing.get("plan_work") is True
                                 and not existing.get("agent") and existing.get("state") == "idle"):
                continue
            free = []
            for agent in agents:
                try:
                    index = read_json(path_for(root, "agents", agent))
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    waiting.append({"plan_id": plan_id, "reason": f"malformed_agent:{agent}"})
                    continue
                if not isinstance(index, dict) or not active_ids(index):
                    free.append(agent)
            if not free:
                waiting.append({"plan_id": plan_id, "reason": "no_free_agent"})
                break
            task = {
                "task_id": task_id, "plan_id": plan_id, "agent": None,
                "summary": f"plan {plan_id} の{kind}作業", "goal": "人が判断できる計画とreview結果を整える",
                "next_action": next_action, "lifecycle_status": "continue", "repo_dir": str(workspace),
                "review_findings": ([*review.get("critic_findings", []), *review.get("verifier_findings", [])]
                                    if kind == "review" and isinstance(review, dict) else []),
                "purpose_key": plan.get("requirement_id") or plan_id,
                "acceptance_criteria": ["指摘と対応を記録する", "人の承認境界を維持する"],
                "phase": "docs", "state": "idle", "task_status": "ready",
                "plan_work": True,
                "pipeline_managed": False, "created_at": now(), "updated_at": now(),
            }
            if not existing:
                write_assignment_record(task_path, task)
            selected = free[0]
            break
    assigned = []
    if selected and task_id:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                command_assign(argparse.Namespace(workspace=str(workspace), state_root=args.state_root,
                                                  task_id=task_id, agent=selected))
            assigned.append({"task_id": task_id, "agent": selected})
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            waiting.append({"plan_id": plan_id, "reason": f"assignment_failed:{type(exc).__name__}"})
    print(json.dumps({"assigned": assigned, "waiting": waiting}, ensure_ascii=False, indent=2))
    return 0


def link_pr_by_branch(task: dict[str, Any]) -> tuple[int | None, str | None]:
    """Return one safe PR match for a task, or a warning for unsafe responses."""
    repo = task.get("repo")
    branch = task.get("branch")
    if not isinstance(repo, str) or not repo or not isinstance(branch, str) or not branch:
        return None, None
    task_started_at = task.get("assigned_at") or task.get("started_at") or task.get("created_at")
    if not isinstance(task_started_at, str):
        return None, "task has no assignment/start timestamp for PR linking"
    try:
        owner = repo.split("/", 1)[0]
        head = quote(f"{owner}:{branch}", safe=":")
        result = run_gh(
            ["gh", "api", f"repos/{repo}/pulls?state=all&head={head}&per_page=10"],
            capture_output=True, text=True, check=False, timeout=10,
        )
        if result.returncode != 0:
            return None, "GitHub PR lookup failed"
        raw_response = json.loads(result.stdout)
    except RateLimitCooldown:
        return None, "GitHub PR lookup suppressed during API cooldown"
    except (OSError, RuntimeError, ValueError, TypeError, json.JSONDecodeError, subprocess.TimeoutExpired):
        return None, "invalid GitHub PR lookup response"
    if not isinstance(raw_response, list):
        return None, "invalid GitHub PR lookup response"
    response = []
    for item in raw_response:
        if not isinstance(item, dict):
            continue
        head_info = item.get("head") or {}
        head_repo = head_info.get("repo") or {}
        base_info = item.get("base") or {}
        base_repo = base_info.get("repo") or {}
        owner_info = head_repo.get("owner") or {}
        merged_at = item.get("merged_at")
        response.append({
            "number": item.get("number"),
            "headRefName": head_info.get("ref"),
            "headRepositoryOwner": owner_info,
            "isCrossRepository": head_repo.get("full_name") != base_repo.get("full_name"),
            "createdAt": item.get("created_at"),
            "state": "MERGED" if merged_at else str(item.get("state", "")).upper(),
        })
    try:
        started = parse_time(task_started_at)
    except ValueError:
        return None, "task has invalid assignment/start timestamp for PR linking"
    matches = []
    for match in response:
        if not isinstance(match, dict) or match.get("headRefName") != branch:
            continue
        if match.get("isCrossRepository") is not False:
            continue
        head_owner = match.get("headRepositoryOwner")
        if not isinstance(head_owner, dict) or head_owner.get("login") != owner:
            continue
        if match.get("state") not in {"OPEN", "MERGED"}:
            continue
        created_at = match.get("createdAt")
        if not isinstance(created_at, str):
            continue
        try:
            if parse_time(created_at) < started:
                continue
        except ValueError:
            continue
        if isinstance(match.get("number"), int):
            matches.append(match["number"])
    if not matches:
        return None, None
    if len(matches) != 1:
        return None, f"PR lookup by branch returned {len(matches)} safe matches"
    return matches[0], None


def _merge_waiting_followup_exists(root: Path, repo: str, pr: int, head: str) -> bool:
    for path in sorted((root / "tasks").glob("*.json")):
        try:
            task = read_object(path, "task")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        followup = task.get("review_followup")
        if (task.get("repo") == repo and isinstance(followup, dict)
                and followup.get("pr") == pr and followup.get("head") == head):
            return True
    return False


def _finalize_pr_task(root: Path, workspace: Path, task_path: Path, task_id: str, pr: int,
                      warnings: list[str], merged_data: dict[str, Any] | None = None,
                      review_status: str | None = None, merge_waiting_limit: int = 30) -> tuple[dict[str, Any] | None, str | None]:
    """Finish task work after review while retaining the PR until merge is observed."""
    final_agent = None
    checkpoint_agent = None
    with assignment_lock(root):
        current = read_object(task_path, "task")
        already_done = current.get("state") == "done" or current.get("task_status") == "done"
        if already_done and current.get("merge_waiting") and review_status:
            return None, None
        if review_status:
            if already_done and current.get("merge_waiting"):
                return None, None
            records = []
            for path in sorted((root / "tasks").glob("*.json")):
                try:
                    records.append(read_object(path, "task"))
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    continue
            waiting_count = count_merge_waiting_prs(records)
            if waiting_count >= merge_waiting_limit:
                return None, f"merge-waiting PR cap reached ({waiting_count}/{merge_waiting_limit})"
            completed_at = now()
            current.update({
                "phase": "done", "state": "done", "task_status": "done",
                "completed_at": current.get("completed_at") or completed_at,
                "merge_waiting": True, "review_completed_at": completed_at,
                "review_status_at_completion": review_status,
                "reviewed_head": (current.get("review") or {}).get("head_sha"),
                "updated_at": completed_at,
            })
            checkpoint_agent = current.get("agent")
            if not already_done:
                final_agent = checkpoint_agent
        else:
            merged_at = (merged_data or {}).get("mergedAt")
            current.update({
                "phase": "done", "state": "done", "task_status": "done",
                "completed_at": current.get("completed_at") or merged_at or now(),
                "merged_at": merged_at,
                "merge_commit": ((merged_data or {}).get("mergeCommit") or {}).get("oid"),
                "merge_waiting": False, "updated_at": now(),
            })
            checkpoint_agent = current.get("agent")
            if not already_done:
                final_agent = checkpoint_agent
        write_assignment_record(task_path, current)
        if isinstance(checkpoint_agent, str):
            next_action = "continue with the next task; this PR remains open for human merge" if review_status else "task completed after PR merge"
            resume_note = (f"PR #{pr} reached review state {review_status} and is waiting for human merge; continue with other tasks"
                           if review_status else f"PR #{pr} merged; this task does not need to be resumed")
            try:
                save_checkpoint(
                    path_for(root, "checkpoints", task_id), current,
                    task_id=task_id, agent=checkpoint_agent, workspace=workspace,
                    next_action=next_action, resume_note=resume_note, allow_done=True,
                )
            except (OSError, ValueError) as exc:
                warnings.append(f"{task_id}: final checkpoint failed: {exc}")
        if isinstance(final_agent, str):
            agent_path = path_for(root, "agents", final_agent)
            record = read_json(agent_path)
            if isinstance(record, dict):
                ids = [value for value in active_ids(record) if value != task_id]
                record["active_task_ids"] = ids
                current_id = current_task_for(record, ids)
                if current_id is None:
                    record.pop("current_task_id", None)
                else:
                    record["current_task_id"] = current_id
                record["updated_at"] = now()
                write_assignment_record(agent_path, record)
    return {"task_id": task_id, "pr": pr, "agent": final_agent,
            "agent_released": not already_done}, None


def _close_unmerged_pr_task(root: Path, task_path: Path, task_id: str, pr: int,
                            pr_data: dict[str, Any]) -> dict[str, Any] | None:
    with assignment_lock(root):
        current = read_object(task_path, "task")
        already_done = current.get("state") == "done" or current.get("task_status") == "done"
        if current.get("merged_at"):
            return None
        if not already_done:
            # An unassigned task outside any plan whose PR was closed unmerged has nothing left to do:
            # the bot ends it with the reason instead of leaving it on the person's list (2026-12-30).
            # Only design tasks, which task-track can resume; once per PR, so a person's resume sticks.
            if (current.get("plan_id") or current.get("agent") or current.get("phase") not in DESIGN_PHASES
                    or current.get("lifecycle_status") == "cancelled" or current.get("closed_pr_cancelled") == pr):
                return None
            current.update({
                "lifecycle_status": "cancelled",
                "next_action": (f"PR #{pr} がマージされずに閉じられ、計画にも属していないため bot が終了。再開: agent-status task-track "
                                f"--task-id {task_id} --lifecycle-status continue --next-action <次にやること>"),
                "closed_at": pr_data.get("closedAt") or now(),
                "closed_pr_cancelled": pr,
                "updated_at": now(),
            })
            write_assignment_record(task_path, current)
            return {"task_id": task_id, "pr": pr, "lifecycle_status": "cancelled"}
        current.update({
            "merge_waiting": False,
            "closed_at": pr_data.get("closedAt") or now(),
            "pr_outcome": "closed_unmerged",
            "updated_at": now(),
        })
        write_assignment_record(task_path, current)
    return {"task_id": task_id, "pr": pr, "pr_outcome": "closed_unmerged"}


def repo_from_git_remote(repo_dir: Any, workspace: Path) -> str | None:
    """owner/name from the origin of a GitHub checkout (https or ssh), else None."""
    if not isinstance(repo_dir, str) or not repo_dir:
        return None
    try:
        result = subprocess.run(["git", "-C", str(expand_path(repo_dir, workspace)), "remote", "get-url", "origin"],
                                capture_output=True, text=True, check=False, timeout=10)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/\s]+/[^/\s]+?)(?:\.git)?/?",
                         result.stdout.strip()) if result.returncode == 0 else None
    return match.group(1) if match else None


def command_advance(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    config = load_workspace_workflow_config(workspace)
    merge_waiting_limit = config["max_merge_waiting_prs"]
    advanced = []
    released = []
    closed = []
    linked = []
    warnings = []
    for path in sorted((root / "tasks").glob("*.json")):
        try:
            task = read_object(path, "task")
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            warnings.append(f"{path.name}: {exc}")
            continue
        already_done = task.get("state") == "done" or task.get("task_status") == "done"
        needs_pr_reconciliation = (
            isinstance(task.get("pr"), int) and not task.get("merged_at")
            and task.get("pr_outcome") != "closed_unmerged"
        )
        if already_done and not task.get("merge_waiting") and not needs_pr_reconciliation:
            continue
        pr = task.get("pr")
        repo = task.get("repo")
        if not isinstance(repo, str) or not repo:
            if isinstance(pr, int):
                warnings.append(f"{task.get('task_id', path.stem)}: repo が無いので PR #{pr} を追えない"
                                "（status update --repo owner/name）")
            continue
        if (pr is not None and task.get("closed_pr_cancelled") == pr
                and task.get("lifecycle_status") == "cancelled"):
            continue  # ended by the bot for this closed PR; once resumed, the PR is followed again (reopen → merge)
        if not isinstance(pr, int):
            if task.get("phase") not in {"code_human_review", "code_review"} and task.get("task_status") != "ready_for_review":
                continue
            pr, link_warning = link_pr_by_branch(task)
            if link_warning:
                warnings.append(f"{task.get('task_id', path.stem)}: {link_warning}")
            if not isinstance(pr, int):
                continue
            with assignment_lock(root):
                current = read_object(path, "task")
                if current.get("pr") is None:
                    current["pr"] = pr
                    current["pr_synced_at"] = now()
                    current["updated_at"] = now()
                    write_assignment_record(path, current)
                    linked.append({"task_id": task.get("task_id", path.stem), "pr": pr})
        try:
            result = run_gh(
                ["gh", "api", f"repos/{repo}/pulls/{pr}"],
                capture_output=True, text=True, check=False, timeout=10,
            )
            if result.returncode != 0:
                warnings.append(f"{task.get('task_id', path.stem)}: GitHub PR lookup failed")
                continue
            raw_pr_data = json.loads(result.stdout)
            if not isinstance(raw_pr_data, dict):
                raise ValueError("PR response is not an object")
            pr_data = {
                "state": "MERGED" if raw_pr_data.get("merged_at") else str(raw_pr_data.get("state", "")).upper(),
                "mergedAt": raw_pr_data.get("merged_at"),
                "closedAt": raw_pr_data.get("closed_at"),
                "mergeCommit": {"oid": raw_pr_data.get("merge_commit_sha")} if raw_pr_data.get("merge_commit_sha") else None,
                "headRefOid": ((raw_pr_data.get("head") or {}).get("sha")),
            }
        except RateLimitCooldown as exc:
            warnings.append(f"{task.get('task_id', path.stem)}: {exc}")
            continue
        except (OSError, RuntimeError, ValueError, TypeError, json.JSONDecodeError, subprocess.TimeoutExpired):
            warnings.append(f"{task.get('task_id', path.stem)}: invalid GitHub PR response")
            continue
        task_id = task.get("task_id", path.stem)
        if pr_data.get("state") == "MERGED" and pr_data.get("mergedAt"):
            finalized, reason = _finalize_pr_task(root, workspace, path, task_id, pr, warnings, merged_data=pr_data,
                                                  merge_waiting_limit=merge_waiting_limit)
            if finalized and finalized.get("agent_released") and finalized.get("agent") is None:
                warnings.append(f"{task_id}: final checkpoint skipped: task has no assigned agent")
            if finalized:
                advanced.append(finalized)
            continue
        if pr_data.get("state") == "CLOSED":
            closed_task = _close_unmerged_pr_task(root, path, task_id, pr, pr_data)
            if closed_task:
                closed.append(closed_task)
            continue
        if pr_data.get("state") != "OPEN" or not config["continue_after_review"]:
            continue
        review = task.get("review") if isinstance(task.get("review"), dict) else {}
        review_status = review.get("status")
        terminal = review_status in {"approved", "reviewed", "needs_you", "changes_requested"}
        if (not terminal or review.get("head_sha") != pr_data.get("headRefOid")
                or review.get("pr_state") != "OPEN" or review.get("missing_reviewers")):
            continue
        if review_status == "changes_requested" and not _merge_waiting_followup_exists(root, repo, pr, str(pr_data.get("headRefOid") or "")):
            continue
        finalized, reason = _finalize_pr_task(root, workspace, path, task_id, pr, warnings,
                                              review_status=review_status, merge_waiting_limit=merge_waiting_limit)
        if reason:
            warnings.append(f"{task_id}: {reason}")
        if finalized:
            released.append({**finalized, "review_status": review_status})
    # Keep retrying dependency-ready assignments on every monitor pass. A PR
    # may have been marked done before GitHub reports MERGED, or every worker
    # may have been busy on the first merged tick. assign-ready is idempotent
    # and applies the approved-plan/dependency/free-worker gates each time.
    assigned = bool(args.assign_agent and (advanced or released))
    assignments = []
    waiting = []
    if args.assign_agent:
        captured = io.StringIO()
        try:
            with contextlib.redirect_stdout(captured):
                command_assign_ready(argparse.Namespace(
                    workspace=args.workspace, state_root=args.state_root, plan_id=None, agent=args.assign_agent,
                ))
            assignment_result = json.loads(captured.getvalue())
            if not isinstance(assignment_result, dict):
                warnings.append("assign-ready returned invalid JSON")
            else:
                assignments = assignment_result.get("assigned", [])
                waiting = assignment_result.get("waiting", [])
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            warnings.append("assign-ready failed because workflow task or worker state is invalid")
    for completed_task in advanced:
        task_id = completed_task.get("task_id")
        task = read_json(path_for(root, "tasks", safe_id(str(task_id), "task_id"))) if isinstance(task_id, str) else {}
        record_pipeline_event(root, {
            "actor": "monitor", "stage": "done", "action": "task_pr_merged",
            "status": "done", "plan_id": task.get("plan_id") if isinstance(task, dict) else None,
            "task_id": task_id, "pr": completed_task.get("pr"),
            "reason": "implementation PR merged", "source": "advance",
        })
    for completed_task in released:
        task_id = completed_task.get("task_id")
        task = read_json(path_for(root, "tasks", safe_id(str(task_id), "task_id"))) if isinstance(task_id, str) else {}
        record_pipeline_event(root, {
            "actor": "monitor", "stage": "done", "action": "task_review_complete",
            "status": "done", "plan_id": task.get("plan_id") if isinstance(task, dict) else None,
            "task_id": task_id, "pr": completed_task.get("pr"),
            "reason": f"review reached {completed_task.get('review_status')}; PR remains open for human merge",
            "source": "advance",
        })
    for closed_task in closed:
        task_id = closed_task.get("task_id")
        task = read_json(path_for(root, "tasks", safe_id(str(task_id), "task_id"))) if isinstance(task_id, str) else {}
        record_pipeline_event(root, {
            "actor": "monitor", "stage": "done", "action": "task_pr_closed_unmerged",
            "status": "closed", "plan_id": task.get("plan_id") if isinstance(task, dict) else None,
            "task_id": task_id, "pr": closed_task.get("pr"),
            "reason": ("PR closed without merge; unplanned design task cancelled"
                       if closed_task.get("lifecycle_status") == "cancelled"
                       else "PR closed without merge; merge-waiting slot released"), "source": "advance",
        })
    print(json.dumps({"advanced": advanced, "released": released, "closed": closed, "linked": linked, "assigned": assigned,
                      "assignments": assignments, "waiting": waiting, "warnings": warnings},
                     ensure_ascii=False, indent=2))
    return 0


def command_worker_poll(args: argparse.Namespace) -> int:
    agent = safe_id(args.agent, "agent")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    directory = root / "notifications" / agent
    events = []
    warnings = []
    ack_paths = []
    with assignment_lock(root):
        for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
            try:
                event = read_object(path, "notification")
                task_id = event.get("task_id")
                if not isinstance(task_id, str) or not SAFE_ID.fullmatch(task_id):
                    raise ValueError("notification has invalid task_id")
                current_task = read_object(path_for(root, "tasks", task_id), "task")
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                warnings.append(f"{path.name}: {exc}")
                continue
            if args.assignment_id and event.get("assignment_id") != args.assignment_id:
                continue
            if event.get("delivered_at"):
                if args.ack:
                    ack_paths.append(path)
                continue
            assignment_matches = (
                event.get("assignment_id") == current_task.get("assignment_id")
                if event.get("assignment_id") is not None
                else current_task.get("assigned_at") == event.get("assigned_at")
            )
            if (
                current_task.get("agent") != agent
                or not assignment_matches
                or current_task.get("task_status") == "done"
                or current_task.get("phase") != "assigned"
            ):
                if args.ack:
                    ack_paths.append(path)
                continue
            events.append(event)
            if args.ack:
                ack_paths.append(path)
        output = json.dumps({"agent": agent, "events": events, "warnings": warnings}, ensure_ascii=False, indent=2)
        print(output)
        sys.stdout.flush()
        for path in ack_paths:
            path.unlink(missing_ok=True)
    return 0


def command_worker_delivered(args: argparse.Namespace) -> int:
    agent = safe_id(args.agent, "agent")
    assignment_id = safe_id(args.assignment_id, "assignment_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    path = root / "notifications" / agent / f"{assignment_id}.json"
    with assignment_lock(root):
        event = read_object(path, "notification")
        if event.get("agent") != agent or event.get("assignment_id") != assignment_id:
            raise ValueError("notification assignment does not match")
        event["delivered_at"] = now()
        event["delivered_pane"] = args.pane_id
        atomic_write(path, event)
    pipeline_event = {
        "actor": agent, "stage": "implementation", "action": "task_delivered",
        "status": "delivered", "plan_id": event.get("plan_id"),
        "task_id": event.get("task_id"), "source": "worker-delivered",
    }
    if re.fullmatch(r"%[0-9]+", args.pane_id):
        pipeline_event["pane_id"] = args.pane_id
    append_pipeline_event(root, pipeline_event)
    print(json.dumps(event, ensure_ascii=False, indent=2))
    return 0


def command_plan_review(args: argparse.Namespace) -> int:
    plan_id = safe_id(args.plan_id, "plan_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    with assignment_lock(root):
        path = plan_path(root, plan_id)
        plan = read_object(path, "plan")
        if plan.get("status") != "draft":
            raise ValueError("plan-review can update draft plans only")
        reject_secret_values(args.critic_finding, "critic_finding")
        reject_secret_values(args.verifier_finding, "verifier_finding")
        if args.clear_findings and (args.critic_finding or args.verifier_finding):
            raise ValueError("--clear-findings cannot be combined with new findings")
        if args.review_status == "approved" and (args.critic_finding or args.verifier_finding):
            raise ValueError("approved review cannot include new findings; use --clear-findings after resolution")
        raw_previous = plan.get("ai_review")
        if raw_previous is not None and not isinstance(raw_previous, dict):
            raise ValueError("plan has malformed ai_review")
        previous = raw_previous if isinstance(raw_previous, dict) else {}
        for key in ("critic_findings", "verifier_findings"):
            if key in previous and (not isinstance(previous[key], list) or not all(isinstance(item, str) for item in previous[key])):
                raise ValueError(f"plan has malformed ai_review.{key}")
        if args.clear_findings:
            critic_findings = []
            verifier_findings = []
        else:
            critic_findings = args.critic_finding if args.critic_finding is not None else previous.get("critic_findings", [])
            verifier_findings = args.verifier_finding if args.verifier_finding is not None else previous.get("verifier_findings", [])
        if args.review_status == "approved" and [*critic_findings, *verifier_findings]:
            raise ValueError("clear findings with --clear-findings before approving the plan")
        plan["ai_review"] = {
            **previous,
            "status": args.review_status,
            "critic_findings": critic_findings,
            "verifier_findings": verifier_findings,
            "updated_at": now(),
        }
        plan["updated_at"] = now()
        write_assignment_record(path, plan)
    record_pipeline_event(root, actor=os.environ.get("CROSS_REVIEW_AGENT") or "reviewer",
                          stage="plan_review", action="plan_review_updated",
                          status=args.review_status or "pending", plan_id=plan_id, source="status")
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


def command_plan_review_import(args: argparse.Namespace) -> int:
    plan_id = safe_id(args.plan_id, "plan_id")
    workspace = Path(args.workspace).expanduser().resolve()
    input_path = (workspace / args.input).resolve()
    if workspace not in input_path.parents or any(part.startswith(".") for part in input_path.relative_to(workspace).parts):
        raise ValueError("input must be a visible workspace-relative file")
    aggregate = read_object(input_path, "fanout aggregate")
    if aggregate.get("schema_version") != 1 or aggregate.get("operation") not in {"critic", "verifier"}:
        raise ValueError("fanout aggregate requires schema_version 1 and critic/verifier operation")
    findings = aggregate.get("findings")
    if not isinstance(findings, list) or not findings:
        raise ValueError("fanout aggregate requires non-empty findings")
    if aggregate.get("status") not in {"pending", "needs_human"}:
        raise ValueError("fanout aggregate status must be pending or needs_human")
    if aggregate.get("provider_count") != len(findings):
        raise ValueError("fanout aggregate provider_count does not match findings")
    reject_secret_values(aggregate, "fanout aggregate")
    review_key = "critic_findings" if aggregate["operation"] == "critic" else "verifier_findings"
    rendered: list[str] = []
    for finding in findings:
        if not isinstance(finding, dict) or not isinstance(finding.get("provider"), str):
            raise ValueError("fanout finding requires a provider")
        payload = {
            "provider": finding["provider"],
            "operation": finding.get("operation"),
            "request_head": finding.get("request_head"),
        }
        if "result" in finding:
            payload["result"] = finding["result"]
        elif "error" in finding:
            payload["error"] = finding["error"]
        else:
            raise ValueError("fanout finding requires result or error")
        rendered.append(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    workspace_root = state_root(workspace, args.state_root)
    with assignment_lock(workspace_root):
        path = plan_path(workspace_root, plan_id)
        plan = read_object(path, "plan")
        if plan.get("status") != "draft":
            raise ValueError("plan-review-import can update draft plans only")
        raw_prior = plan.get("ai_review")
        if raw_prior is not None and not isinstance(raw_prior, dict):
            raise ValueError("plan has malformed ai_review")
        prior = raw_prior if isinstance(raw_prior, dict) else {}
        current = prior.get(review_key, [])
        other_key = "verifier_findings" if review_key == "critic_findings" else "critic_findings"
        other = prior.get(other_key, [])
        if not isinstance(current, list) or not all(isinstance(item, str) for item in current):
            raise ValueError(f"plan has malformed ai_review.{review_key}")
        if not isinstance(other, list) or not all(isinstance(item, str) for item in other):
            raise ValueError(f"plan has malformed ai_review.{other_key}")
        review_status = "changes_requested" if aggregate.get("status") == "needs_human" else "pending"
        plan["ai_review"] = {
            **prior,
            "status": review_status,
            "critic_findings": rendered if review_key == "critic_findings" else other,
            "verifier_findings": rendered if review_key == "verifier_findings" else other,
            "fanout": {
                "operation": aggregate["operation"],
                "status": aggregate.get("status"),
                "head_changed": bool(aggregate.get("head_changed")),
                "provider_count": aggregate.get("provider_count"),
            },
            "updated_at": now(),
        }
        plan["updated_at"] = now()
        write_assignment_record(path, plan)
    record_pipeline_event(workspace_root, actor=os.environ.get("CROSS_REVIEW_AGENT") or "reviewer",
                          stage="plan_review", action="plan_review_imported",
                          status=review_status, plan_id=plan_id, source="status")
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


def command_planner_fixture(args: argparse.Namespace) -> int:
    requirement_id = safe_id(args.requirement_id, "requirement_id")
    plan_id = safe_id(args.plan_id, "plan_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    input_path = (workspace / args.input).resolve()
    if input_path.is_absolute() and workspace not in input_path.parents and input_path != workspace:
        raise ValueError("fixture input must be workspace-relative")
    if ".." in Path(args.input).parts:
        raise ValueError("fixture input must not escape workspace")
    with assignment_lock(root):
        requirement = read_object(requirement_path(root, requirement_id), "requirement")
        if requirement.get("status") != "clarified":
            raise ValueError(f"requirement {requirement_id} must be clarified")
        try:
            fixture = json.loads(input_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid planner fixture: {exc}") from exc
        if not isinstance(fixture, dict) or not isinstance(fixture.get("tasks"), list) or not fixture["tasks"]:
            raise ValueError("planner fixture requires a non-empty tasks list")
        reject_secret_values(fixture, "fixture")
        plan_file = plan_path(root, plan_id)
        if plan_file.exists():
            raise ValueError(f"plan already exists: {plan_id}")
        if not isinstance(fixture.get("title", plan_id), str):
            raise ValueError("planner fixture title must be a string")
        fixture_risk = fixture.get("risk_level", requirement.get("risk_level", "medium"))
        if not isinstance(fixture_risk, str) or fixture_risk not in {"low", "medium", "high"}:
            raise ValueError("planner fixture risk_level must be low, medium, or high")
        tasks = []
        for item in fixture["tasks"]:
            if not isinstance(item, dict):
                raise ValueError("planner fixture tasks must be objects")
            raw_task_id = item.get("task_id")
            if not isinstance(raw_task_id, str):
                raise ValueError("planner fixture task_id must be a string")
            task_id = safe_id(raw_task_id, "task_id")
            if any(task["task_id"] == task_id for task in tasks):
                raise ValueError(f"duplicate fixture task: {task_id}")
            if not isinstance(item.get("summary"), str) or not isinstance(item.get("goal"), str):
                raise ValueError("planner fixture task summary and goal must be strings")
            for field in ("repo", "repo_dir", "branch", "base_branch", "purpose_key"):
                if item.get(field) is not None and not isinstance(item[field], str):
                    raise ValueError(f"planner fixture {field} must be a string")
            if item.get("next_action") is not None and not isinstance(item["next_action"], str):
                raise ValueError("planner fixture next_action must be a string")
            criteria = item.get("acceptance_criteria", [])
            if not isinstance(criteria, list) or not all(isinstance(value, str) for value in criteria):
                raise ValueError("planner fixture acceptance_criteria must be a list of strings")
            depends_on = item.get("depends_on", [])
            if not isinstance(depends_on, list) or not all(isinstance(value, str) for value in depends_on):
                raise ValueError("planner fixture depends_on must be a list of strings")
            depends_on = [safe_id(value, "depends_on") for value in depends_on]
            if task_id in depends_on:
                raise ValueError(f"task {task_id} cannot depend on itself")
            if len(set(depends_on)) != len(depends_on):
                raise ValueError(f"task {task_id} depends_on must be unique")
            task_path = path_for(root, "tasks", task_id)
            if task_path.exists():
                raise ValueError(f"task already exists: {task_id}")
            tasks.append({
                "task_id": task_id, "plan_id": plan_id, "agent": None,
                "summary": item.get("summary", ""), "goal": item.get("goal", ""),
                "next_action": item.get("next_action") or item.get("goal"),
                "repo": item.get("repo"), "repo_dir": item.get("repo_dir"),
                "branch": item.get("branch"), "base_branch": item.get("base_branch"),
                "purpose_key": item.get("purpose_key") or requirement_id,
                "acceptance_criteria": criteria,
                "depends_on": depends_on,
                "phase": "docs", "state": "idle", "task_status": "ready",
                "lifecycle_status": item.get("lifecycle_status") or "continue",
                "pipeline_managed": True, "created_at": now(), "updated_at": now(),
            })
        if any(not task["summary"] or not task["goal"] for task in tasks):
            raise ValueError("fixture tasks require summary and goal")
        plan = {
            "plan_id": plan_id, "requirement_id": requirement_id,
            "title": fixture.get("title", plan_id),
            "requirement": requirement.get("desired_outcome"),
            "users": requirement.get("users", []),
            "acceptance_criteria": fixture.get("acceptance_criteria", requirement.get("acceptance_criteria", [])),
            "scope": requirement.get("scope", []), "non_goals": requirement.get("non_goals", []),
            "constraints": requirement.get("constraints", []), "open_questions": [],
            "assumptions": requirement.get("assumptions", []),
            "task_ids": [task["task_id"] for task in tasks],
            "risk_level": fixture_risk,
            "status": "draft", "created_at": now(), "updated_at": now(),
        }
        for key, value in plan.items():
            reject_secret_values(value, key)
        for task in tasks:
            for key, value in task.items():
                reject_secret_values(value, key)
            atomic_write(path_for(root, "tasks", task["task_id"]), task)
        atomic_write(plan_file, plan)
    print(json.dumps({"plan": plan, "tasks": tasks}, ensure_ascii=False, indent=2))
    return 0


def _command_requirement_create_impl(args: argparse.Namespace) -> int:
    requirement_id = safe_id(args.requirement_id, "requirement_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    path = requirement_path(root, requirement_id)
    if args.round < 1:
        raise ValueError("round must be at least 1")
    status = "needs_clarification" if args.open_questions or not args.acceptance_criteria else "clarified"
    interview = {"mode": args.interview_mode, "round": args.round}
    interview["completed_at" if status == "clarified" else "recorded_at"] = now()
    values = {
        "requirement_id": requirement_id, "status": status,
        "background": args.background, "users": args.users, "problem": args.problem,
        "desired_outcome": args.desired_outcome, "scope": args.scope,
        "non_goals": args.non_goals, "constraints": args.constraints,
        "acceptance_criteria": args.acceptance_criteria,
        "open_questions": args.open_questions, "assumptions": args.assumptions,
        "risk_level": args.risk_level,
        "interview": interview,
        "created_at": now(), "updated_at": now(),
    }
    for key, value in values.items():
        reject_secret_values(value, key)
    existing = None
    if path.exists() and not args.force:
        raise ValueError(f"requirement already exists: {requirement_id} (use --force to replace)")
    if path.exists():
        existing = read_json(path)
        if not isinstance(existing, dict):
            raise ValueError("cannot replace a malformed requirement")
        if existing.get("status") in {"approved", "clarified"}:
            raise ValueError("--force cannot replace an approved or clarified requirement")
        if existing.get("created_at"):
            values["created_at"] = existing["created_at"]
    atomic_write(path, values)
    print(json.dumps(values, ensure_ascii=False, indent=2))
    return 0


def command_revision_review(args: argparse.Namespace) -> int:
    task_id = safe_id(args.task_id, "task_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    reject_secret_values(args.critic_finding, "critic_finding")
    reject_secret_values(args.verifier_finding, "verifier_finding")
    if args.clear_findings and (args.critic_finding or args.verifier_finding):
        raise ValueError("--clear-findings cannot be combined with new findings")
    if args.review_status == "approved" and (args.critic_finding or args.verifier_finding):
        raise ValueError("approved revision review cannot include new findings")
    with assignment_lock(root):
        path = path_for(root, "tasks", task_id)
        task = read_object(path, "task")
        if not task.get("previous_task_id"):
            raise ValueError(f"task {task_id} is not a revision task")
        previous = task.get("revision_review")
        if previous is not None and not isinstance(previous, dict):
            raise ValueError(f"task {task_id} has malformed revision_review")
        previous = previous if isinstance(previous, dict) else {}
        if args.clear_findings:
            critic_findings = []
            verifier_findings = []
        else:
            critic_findings = args.critic_finding if args.critic_finding is not None else previous.get("critic_findings", [])
            verifier_findings = args.verifier_finding if args.verifier_finding is not None else previous.get("verifier_findings", [])
        if args.review_status == "approved" and [*critic_findings, *verifier_findings]:
            raise ValueError("clear revision findings before approving the revision")
        task["revision_review"] = {
            **previous,
            "status": args.review_status,
            "critic_findings": critic_findings,
            "verifier_findings": verifier_findings,
            "updated_at": now(),
        }
        task["updated_at"] = now()
        write_assignment_record(path, task)
    print(json.dumps(task, ensure_ascii=False, indent=2))
    return 0


def command_revision_create(args: argparse.Namespace) -> int:
    source_id = safe_id(args.source_task_id, "source_task_id")
    task_id = safe_id(args.task_id, "task_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    with assignment_lock(root):
        source = read_object(path_for(root, "tasks", source_id), "source task")
        closed_unmerged = source.get("pr_outcome") == "closed_unmerged"
        if (source.get("state") == "done" or source.get("task_status") == "done") and not closed_unmerged:
            raise ValueError("cannot create a revision from a completed task")
        if source.get("pipeline_managed") is not True:
            raise ValueError("revision tasks require a pipeline-managed source task")
        if source.get("task_status") not in {"ready_for_review", "needs_human"} and not closed_unmerged:
            raise ValueError("revision source must be awaiting review, human verification, or a closed unmerged PR")
        if source.get("superseded_by"):
            raise ValueError(f"task {source_id} already has revision {source['superseded_by']}")
        target = path_for(root, "tasks", task_id)
        if target.exists():
            raise ValueError(f"task already exists: {task_id}")
        plan_id = source.get("plan_id")
        plan = read_object(plan_path(root, plan_id), "plan") if isinstance(plan_id, str) else {}
        if plan.get("status") != "approved":
            raise ValueError(f"plan {plan_id} must be approved before creating a revision")
        revision = source.get("revision", 0)
        if not isinstance(revision, int) or revision < 0:
            raise ValueError("source task has invalid revision")
        values = {
            "task_id": task_id, "plan_id": plan_id, "agent": None,
            "summary": args.summary, "goal": args.goal, "next_action": args.next_action or args.goal,
            "lifecycle_status": source.get("lifecycle_status") or "continue",
            "acceptance_criteria": source.get("acceptance_criteria", []), "phase": "docs",
            "depends_on": source.get("depends_on", []),
            "state": "idle", "task_status": "ready", "pipeline_managed": True,
            "revision": revision + 1, "previous_task_id": source_id,
            "failure_reason": args.failure_reason, "previous_evidence": args.previous_evidence,
            "repo": source.get("repo"), "repo_dir": source.get("repo_dir"),
            "branch": source.get("branch"), "purpose_key": source.get("purpose_key") or plan.get("requirement_id") or plan_id,
            "revision_review": {
                "status": "pending", "critic_findings": [], "verifier_findings": [], "updated_at": now(),
            },
            "created_at": now(), "updated_at": now(),
        }
        for key, value in values.items():
            reject_secret_values(value, key)
        write_assignment_record(target, values)
        source["superseded_by"] = task_id
        source["updated_at"] = now()
        write_assignment_record(path_for(root, "tasks", source_id), source)
        task_ids = plan.get("task_ids") if isinstance(plan.get("task_ids"), list) else []
        plan["task_ids"] = [*task_ids, task_id]
        plan["updated_at"] = now()
        write_assignment_record(plan_path(root, plan_id), plan)
    print(json.dumps(values, ensure_ascii=False, indent=2))
    return 0


@contextmanager
def assignment_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    if root.parent.name == ".agent-workflow":
        root.parent.mkdir(parents=True, exist_ok=True)
        root.parent.chmod(0o700)
    lock_path = root / "assignment.lock"
    with open(lock_path, "a+", encoding="utf-8") as lock_stream:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_stream.fileno(), fcntl.LOCK_UN)


def append_pipeline_event(root: Path, event: dict[str, Any], *, locked: bool = False) -> dict[str, Any]:
    """Append a compact, secret-checked workflow transition event."""
    record = {
        "schema_version": 1,
        "event_id": uuid.uuid4().hex,
        "occurred_at": now(),
        **event,
    }
    try:
        for key in ("actor", "plan_id", "requirement_id", "task_id", "command_id"):
            if record.get(key) is not None:
                safe_id(str(record[key]), key)
        reject_secret_values(record, "pipeline event")
    except ValueError:
        print("agent-status: pipeline event warning: rejected unsafe event", file=os.sys.stderr)
        return None
    path = root / "pipeline" / "events.jsonl"
    try:
        with (contextlib.nullcontext() if locked else assignment_lock(root)):
            if path.parent.is_symlink() or path.is_symlink():
                raise ValueError("pipeline event path must not be a symlink")
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.parent.chmod(0o700)
            fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
            try:
                os.fchmod(fd, 0o600)
                payload = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                with os.fdopen(fd, "ab", closefd=False) as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(fd)
            finally:
                os.close(fd)
    except (OSError, ValueError) as exc:
        print(f"agent-status: pipeline event warning: {type(exc).__name__}", file=os.sys.stderr)
        return None
    return record


def record_pipeline_event(root: Path, event: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any] | None:
    """Accept positional records and keyword fields for transition call sites."""
    return append_pipeline_event(root, {**(event or {}), **fields})


def command_pipeline_events(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    limit = args.limit
    if not 1 <= limit <= 500:
        raise ValueError("pipeline event limit must be between 1 and 500")
    path = root / "pipeline" / "events.jsonl"
    events: deque[dict[str, Any]] = deque(maxlen=limit)
    with assignment_lock(root):
        if not path.parent.is_symlink() and path.is_file() and not path.is_symlink():
            with path.open("r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except (ValueError, TypeError, json.JSONDecodeError):
                        continue
                    if isinstance(event, dict) and event.get("schema_version") == 1:
                        events.append(event)
    print(json.dumps({"events": list(events), "count": len(events)}, ensure_ascii=False, indent=2))
    return 0


def command_requirement_create(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    with assignment_lock(root):
        return _command_requirement_create_impl(args)


def command_requirement_show(args: argparse.Namespace) -> int:
    requirement_id = safe_id(args.requirement_id, "requirement_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    record = read_object(requirement_path(root, requirement_id), "requirement")
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0


def command_requirement_list(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    records = []
    for path in sorted((root / "requirements").glob("*.json")):
        try:
            record = read_json(path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if not isinstance(record, dict):
            continue
        if args.status and record.get("status") != args.status:
            continue
        records.append(record)
    print(json.dumps(records, ensure_ascii=False, indent=2))
    return 0


def command_requirement_interview(args: argparse.Namespace) -> int:
    requirement_id = safe_id(args.requirement_id, "requirement_id")
    workspace = Path(args.workspace).expanduser().resolve()
    input_path = (workspace / args.input).resolve()
    if ".." in Path(args.input).parts or workspace not in input_path.parents:
        raise ValueError("interview input must be workspace-relative")
    try:
        answers = json.loads(input_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid interview answers: {exc}") from exc
    if not isinstance(answers, dict):
        raise ValueError("interview answers must be an object")
    required = ("background", "problem", "desired_outcome")
    if any(not isinstance(answers.get(key), str) or not answers[key].strip() for key in required):
        raise ValueError("interview answers require background, problem, and desired_outcome")
    list_fields = ("users", "scope", "non_goals", "constraints", "acceptance_criteria", "open_questions", "assumptions")
    for field in list_fields:
        value = answers.get(field, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"interview answer {field} must be a list of strings")
    risk_level = answers.get("risk_level", "medium")
    if not isinstance(risk_level, str) or risk_level not in {"low", "medium", "high"}:
        raise ValueError("interview answer risk_level must be low, medium, or high")
    values = argparse.Namespace(
        workspace=args.workspace, state_root=args.state_root, requirement_id=requirement_id,
        background=answers["background"], users=answers.get("users", []), problem=answers["problem"],
        desired_outcome=answers["desired_outcome"], scope=answers.get("scope", []),
        non_goals=answers.get("non_goals", []), constraints=answers.get("constraints", []),
        acceptance_criteria=answers.get("acceptance_criteria", []), open_questions=answers.get("open_questions", []),
        assumptions=answers.get("assumptions", []), risk_level=risk_level,
        interview_mode=args.interview_mode, round=args.round, force=args.force,
    )
    return command_requirement_create(values)


def write_assignment_record(path: Path, record: dict[str, Any]) -> None:
    lock_path = path.with_suffix(path.suffix + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock_stream:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
        try:
            atomic_write(path, record)
        finally:
            fcntl.flock(lock_stream.fileno(), fcntl.LOCK_UN)


def write_assignment_notification(root: Path, agent: str, task: dict[str, Any]) -> None:
    event_id = task.get("assignment_id") or uuid.uuid4().hex
    path = root / "notifications" / safe_id(agent, "agent") / f"{safe_id(event_id, 'event_id')}.json"
    atomic_write(path, {
        "event": "task_assigned", "agent": agent, "task_id": task.get("task_id"), "assignment_id": event_id,
        "plan_id": task.get("plan_id"), "summary": task.get("summary"),
        "goal": task.get("goal"), "next_action": task.get("next_action"),
        "plan_work": task.get("plan_work") is True,
        "task_kind": task.get("task_kind"),
        "repo": task.get("repo"), "project": task.get("project"),
        "repo_dir": task.get("repo_dir"), "branch": task.get("branch"),
        "purpose_key": task.get("purpose_key"), "acceptance_criteria": task.get("acceptance_criteria", []),
        "review_findings": task.get("review_findings", []),
        "phase": task.get("phase"), "assigned_at": task.get("assigned_at"), "created_at": now(),
    })


def write_review_return_notification(root: Path, task: dict[str, Any]) -> None:
    """Return completed review/verifier work to the orchestrator channel."""
    task_id = safe_id(str(task.get("task_id") or "review"), "task_id")
    completed_at = str(task.get("completed_at") or now())
    completed_key = hashlib.sha256(completed_at.encode("utf-8")).hexdigest()[:12]
    path = root / "returns" / "orchestrator" / f"review-{task_id}-{completed_key}.json"
    try:
        checkpoint = read_json(path_for(root, "checkpoints", task_id))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        checkpoint = {}
    if not isinstance(checkpoint, dict):
        checkpoint = {}
    atomic_write(path, {
        "event": "review_result", "event_id": path.stem, "kind": "review", "return_to": "orchestrator",
        "task_id": task.get("task_id"), "plan_id": task.get("plan_id"),
        "summary": task.get("summary"), "review": task.get("review") or checkpoint.get("review"),
        "next_action": checkpoint.get("next_action") or task.get("next_action"),
        "resume_note": checkpoint.get("resume_note"), "completed_at": task.get("completed_at"),
    })


def read_object(path: Path, label: str) -> dict[str, Any]:
    record = read_json(path)
    if not record:
        raise ValueError(f"{label} does not exist: {path.stem}")
    if not isinstance(record, dict):
        raise ValueError(f"{label} is not an object: {path.name}")
    return record


def active_ids(record: dict[str, Any]) -> list[str]:
    values = record.get("active_task_ids")
    if not isinstance(values, list):
        return []
    return sorted({value for value in values if isinstance(value, str) and SAFE_ID.fullmatch(value)})


def current_task_for(agent_record: dict[str, Any], task_ids: list[str]) -> str | None:
    current = agent_record.get("current_task_id")
    if isinstance(current, str) and current in task_ids:
        return current
    return task_ids[-1] if task_ids else None


def validate_plan_dependencies(root: Path, plan_id: str, task_ids: list[Any]) -> None:
    for task_id in task_ids:
        if not isinstance(task_id, str) or not SAFE_ID.fullmatch(task_id):
            raise ValueError(f"plan {plan_id} has invalid task_id")
    task_set = set(task_ids)
    graph: dict[str, list[str]] = {}
    for task_id in task_ids:
        task = read_object(path_for(root, "tasks", task_id), "task")
        if task.get("plan_id") != plan_id:
            raise ValueError(f"task {task_id} does not belong to plan {plan_id}")
        dependencies = task.get("depends_on", [])
        if not isinstance(dependencies, list) or not all(isinstance(dep, str) and SAFE_ID.fullmatch(dep) for dep in dependencies):
            raise ValueError(f"task {task_id} has invalid depends_on")
        if task_id in dependencies:
            raise ValueError(f"task {task_id} cannot depend on itself")
        # 別の plan の task への依存は、その task があればよい（repo ごとに分けた plan どうし）
        missing = [dep for dep in dependencies if dep not in task_set and not path_for(root, "tasks", dep).is_file()]
        if missing:
            raise ValueError(f"task {task_id} depends on task outside plan: {', '.join(missing)}")
        graph[task_id] = dependencies
    visiting: set[str] = set()
    visited: set[str] = set()
    def deps_of(task_id: str) -> list[str]:
        # 別の plan の task も、その依存をたどって循環を見る
        if task_id not in graph:
            try:
                other = read_object(path_for(root, "tasks", task_id), "task").get("depends_on", [])
            except (OSError, ValueError):
                other = []
            graph[task_id] = [dep for dep in other if isinstance(dep, str) and SAFE_ID.fullmatch(dep)] if isinstance(other, list) else []
        return graph[task_id]
    def visit(task_id: str) -> None:
        if task_id in visiting:
            raise ValueError(f"plan {plan_id} has a dependency cycle")
        if task_id in visited:
            return
        visiting.add(task_id)
        for dependency in deps_of(task_id):
            visit(dependency)
        visiting.remove(task_id)
        visited.add(task_id)
    for task_id in list(task_ids):
        visit(task_id)


def workflow_plan_auto_risk(root: Path, plan: dict[str, Any]) -> str:
    """Return the higher declared plan/requirement risk; missing data is unknown."""
    requirement_id = plan.get("requirement_id")
    if not isinstance(requirement_id, str) or not SAFE_ID.fullmatch(requirement_id):
        return "unknown"
    try:
        requirement = read_object(requirement_path(root, requirement_id), "requirement")
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return "unknown"
    levels = {"low": 0, "medium": 1, "high": 2}
    plan_risk = plan.get("risk_level")
    requirement_risk = requirement.get("risk_level")
    if plan_risk not in levels or requirement_risk not in levels:
        return "unknown"
    return max((plan_risk, requirement_risk), key=levels.__getitem__)


def command_plan_approve(args: argparse.Namespace) -> int:
    plan_id = safe_id(args.plan_id, "plan_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    automatic = getattr(args, "automatic", False) is True
    merged_by_human = getattr(args, "merged_by_human", False) is True
    path = plan_path(root, plan_id)
    with assignment_lock(root):
        plan = read_object(path, "plan")
        if plan.get("status") != "draft":
            raise ValueError(f"plan {plan_id} is not draft: {plan.get('status')}")
        ai_review = plan.get("ai_review")
        if plan.get("workflow_contract") == "v1" and not isinstance(ai_review, dict):
            raise ValueError(f"plan {plan_id} requires cross-review before approval")
        if ai_review is not None and not isinstance(ai_review, dict):
            raise ValueError(f"plan {plan_id} has malformed ai_review")
        if isinstance(ai_review, dict) and ai_review.get("status") != "approved":
            raise ValueError(f"plan {plan_id} AI review is not approved: {ai_review.get('status', 'missing')}")
        if isinstance(ai_review, dict):
            for finding_key in ("critic_findings", "verifier_findings"):
                findings = ai_review.get(finding_key, [])
                if not isinstance(findings, list) or not all(isinstance(item, str) for item in findings):
                    raise ValueError(f"plan {plan_id} has malformed ai_review.{finding_key}")
                if findings:
                    raise ValueError(f"plan {plan_id} has unresolved {finding_key}")
        if automatic:
            config = load_workspace_workflow_config(workspace)
            if plan.get("workflow_contract") != "v1":
                raise ValueError("automatic plan approval requires workflow_contract=v1")
            if not config.get("auto_plan_to_assign"):
                raise ValueError("automatic plan approval is disabled")
            if workflow_plan_auto_risk(root, plan) not in {"low", "medium"}:
                raise ValueError("automatic plan approval requires low or medium risk")
            reviewed_head = ai_review.get("reviewed_head") if isinstance(ai_review, dict) else None
            review_head = ai_review.get("head_sha") if isinstance(ai_review, dict) else None
            expected_reviewers = ai_review.get("expected_reviewers") if isinstance(ai_review, dict) else None
            missing_reviewers = ai_review.get("missing_reviewers") if isinstance(ai_review, dict) else None
            if (not isinstance(reviewed_head, str) or not re.fullmatch(r"[0-9a-f]{40}", reviewed_head)
                    or review_head != reviewed_head
                    or not isinstance(expected_reviewers, list) or not expected_reviewers
                    or not isinstance(missing_reviewers, list) or missing_reviewers
                    or ai_review.get("pr_state") not in {"OPEN", "MERGED"}):
                raise ValueError("automatic plan approval requires complete current-head cross-review")
        _verify_workflow_docs_pr(workspace, root, plan, args.target_workspace, allow_unmerged=automatic,
                                 merged_by_human=merged_by_human)
        requirement_id = plan.get("requirement_id")
        if requirement_id is not None:
            if not isinstance(requirement_id, str) or not SAFE_ID.fullmatch(requirement_id):
                raise ValueError(f"plan {plan_id} has invalid requirement_id")
            requirement = read_object(requirement_path(root, requirement_id), "requirement")
            if requirement.get("status") != "clarified":
                raise ValueError(f"requirement {requirement_id} must be clarified before approving plan {plan_id}")
            if requirement.get("confirmation_status") == "pending":
                raise ValueError(f"requirement {requirement_id} requires interview summary confirmation before plan approval")
            open_questions = requirement.get("open_questions", [])
            if not isinstance(open_questions, list) or not all(isinstance(item, str) for item in open_questions):
                raise ValueError(f"requirement {requirement_id} has malformed open_questions")
            if open_questions:
                raise ValueError(f"requirement {requirement_id} has unresolved open questions")
        task_ids = plan.get("task_ids")
        if not isinstance(task_ids, list):
            raise ValueError(f"plan {plan_id} has invalid task_ids")
        if not task_ids:
            raise ValueError(f"plan {plan_id} has no tasks to approve")
        validate_plan_dependencies(root, plan_id, task_ids)
        for task_id in task_ids:
            if not isinstance(task_id, str) or not SAFE_ID.fullmatch(task_id):
                raise ValueError(f"plan {plan_id} has invalid task_id")
            task = read_object(path_for(root, "tasks", task_id), "task")
            if task.get("plan_id") != plan_id:
                raise ValueError(f"task {task_id} does not belong to plan {plan_id}")
        plan["status"] = "approved"
        plan["approved_at"] = now()
        plan["updated_at"] = now()
        write_assignment_record(path, plan)
    append_pipeline_event(root, {
        "actor": "orchestrator" if automatic or merged_by_human else os.environ.get("CROSS_REVIEW_AGENT") or "operator",
        "stage": "assign", "action": "plan_approved", "status": "approved",
        "plan_id": plan_id, "requirement_id": plan.get("requirement_id"),
        "source": "auto_plan_to_assign" if automatic else "docs_pr_merge" if merged_by_human else "status",
    })
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


def _verify_workflow_docs_pr(workspace: Path, root: Path, plan: dict[str, Any], explicit_target: str | None,
                             allow_unmerged: bool = False, merged_by_human: bool = False) -> None:
    """Require the generated docs PR to be merged before approving a workflow plan."""
    plan_id = safe_id(str(plan.get("plan_id") or ""), "plan_id")
    contract_required = plan.get("workflow_contract") == "v1"
    targets: list[Path] = []
    if explicit_target:
        targets = [expand_path(explicit_target, workspace)]
    else:
        task_ids = plan.get("task_ids") if isinstance(plan.get("task_ids"), list) else []
        repo_dirs = []
        for task_id in task_ids:
            if not isinstance(task_id, str) or not SAFE_ID.fullmatch(task_id):
                continue
            task = read_json(path_for(root, "tasks", task_id))
            if isinstance(task, dict) and isinstance(task.get("repo_dir"), str) and task["repo_dir"]:
                repo_dirs.append(expand_path(task["repo_dir"], workspace))
        targets = [Path(value) for value in sorted({str(path) for path in repo_dirs})]
        if len(targets) > 1:
            if any(
                (target / "docs" / "workflows" / plan_id / "workflow.json").is_file()
                or (target.parent / f"{target.name}-workflow-{plan_id}").is_dir()
                for target in targets
            ):
                raise ValueError(f"plan {plan_id} docs PR target is ambiguous; use --target-workspace")
            return
        if not targets:
            targets = [workspace]
    manifest_candidates: list[tuple[Path, Path, dict[str, Any]]] = []
    for target in targets:
        candidate_roots = [target]
        workflow_worktree = target.parent / f"{target.name}-workflow-{plan_id}"
        if workflow_worktree != target and workspace in workflow_worktree.parents:
            candidate_roots.append(workflow_worktree)
        for candidate_root in candidate_roots:
            if not candidate_root.is_dir():
                continue
            manifest_path = candidate_root / "docs" / "workflows" / plan_id / "workflow.json"
            if manifest_path.is_file():
                check_path(candidate_root, workspace)
                if manifest_path.is_symlink():
                    raise ValueError(f"workflow manifest must not be a symlink: {manifest_path}")
                manifest_candidates.append((candidate_root, manifest_path, read_object(manifest_path, "workflow manifest")))
            elif candidate_root == workflow_worktree and candidate_root.is_dir():
                check_path(candidate_root, workspace)
                raise ValueError(f"plan {plan_id} workflow worktree exists but its manifest is missing")
    if not manifest_candidates:
        if contract_required:
            raise ValueError(f"plan {plan_id} requires a workflow docs manifest and merged docs PR")
        if any((target.parent / f"{target.name}-workflow-{plan_id}").is_dir() for target in targets):
            raise ValueError(f"plan {plan_id} workflow docs manifest is missing; docs PR status cannot be verified")
        return
    candidates_with_pr = [item for item in manifest_candidates if isinstance(item[2].get("docs_pr"), dict) and item[2].get("docs_pr")]
    if not candidates_with_pr:
        if contract_required:
            raise ValueError(f"plan {plan_id} requires a workflow docs PR before approval")
        raise ValueError(f"plan {plan_id} requires a docs PR before approval")
    for pr_repo, manifest_path, manifest in candidates_with_pr:
        docs_pr = manifest.get("docs_pr")
        if not isinstance(docs_pr, dict) or not docs_pr.get("number"):
            raise ValueError(f"plan {plan_id} requires a docs PR before approval")
        number = docs_pr.get("number")
        if isinstance(number, bool) or (not isinstance(number, int) and not (isinstance(number, str) and number.isdigit())) or int(number) <= 0:
            raise ValueError(f"plan {plan_id} has invalid docs PR number")
        pr_url = docs_pr.get("url")
        parsed_url = urlparse(pr_url) if isinstance(pr_url, str) else None
        if not parsed_url or parsed_url.scheme != "https" or parsed_url.netloc != "github.com" or not re.fullmatch(r"/[^/]+/[^/]+/pull/[1-9][0-9]*", parsed_url.path):
            raise ValueError(f"plan {plan_id} has invalid docs PR URL")
        url_match = re.fullmatch(r"/([^/]+)/([^/]+)/pull/([1-9][0-9]*)", parsed_url.path)
        remote = subprocess.run(["git", "-C", str(pr_repo), "remote", "get-url", "origin"], capture_output=True, text=True, check=False)
        remote_match = re.search(r"github\.com[/:]([^/]+)/([^/]+?)(?:\.git)?\s*$", remote.stdout.strip()) if remote.returncode == 0 else None
        if not url_match or not remote_match or (url_match.group(1), url_match.group(2)) != (remote_match.group(1), remote_match.group(2)) or int(url_match.group(3)) != int(number):
            raise ValueError(f"plan {plan_id} docs PR URL does not belong to target repository")
        gh = shutil.which("gh")
        if not gh:
            raise ValueError("gh CLI is required to verify the workflow docs PR")
        repo_slug = f"{url_match.group(1)}/{url_match.group(2)}"
        try:
            completed = run_gh([gh, "api", f"repos/{repo_slug}/pulls/{number}"], cwd=str(pr_repo), capture_output=True, text=True, check=False, timeout=15)
        except RateLimitCooldown as exc:
            raise ValueError(f"GitHub API cooldown while verifying workflow docs PR #{number}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ValueError(f"timed out verifying workflow docs PR #{number}") from exc
        if completed.returncode != 0:
            raise ValueError(completed.stderr.strip() or "could not verify workflow docs PR")
        try:
            raw_status = json.loads(completed.stdout)
            if not isinstance(raw_status, dict):
                raise ValueError("response is not an object")
            status = {
                "state": "MERGED" if raw_status.get("merged_at") else str(raw_status.get("state", "")).upper(),
                "url": raw_status.get("html_url"),
                "headRefOid": ((raw_status.get("head") or {}).get("sha")),
            }
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("workflow docs PR returned invalid metadata") from exc
        valid_state = isinstance(status, dict) and (
            status.get("state") == "MERGED" or allow_unmerged and status.get("state") == "OPEN"
        )
        if not valid_state or status.get("url") != pr_url:
            requirement = "open with a reviewed head or merged" if allow_unmerged else "merged"
            raise ValueError(f"plan {plan_id} docs PR #{docs_pr['number']} must be {requirement} before approval")
        if merged_by_human and status.get("state") != "MERGED":
            raise ValueError(f"plan {plan_id} docs PR #{docs_pr['number']} is not merged")
        if contract_required and not merged_by_human:  # a human merge approves the merged head itself
            review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
            reviewed_head = review.get("reviewed_head")
            merged_head = status.get("headRefOid")
            if not isinstance(reviewed_head, str) or not re.fullmatch(r"[0-9a-f]{40}", reviewed_head) or merged_head != reviewed_head:
                raise ValueError(f"plan {plan_id} docs PR head differs from the approved cross-review head")
        return


def command_assign(args: argparse.Namespace) -> int:
    task_id = safe_id(args.task_id, "task_id")
    agent = safe_id(args.agent, "agent")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    task_path = path_for(root, "tasks", task_id)
    agent_path = path_for(root, "agents", agent)
    with assignment_lock(root):
        task = read_object(task_path, "task")
        if task.get("state") in {"done", "stale"} or task.get("task_status") == "done":
            raise ValueError(f"cannot assign {task_id}: task is {task.get('state') or task.get('task_status')}")
        if task.get("superseded_by"):
            raise ValueError(f"task {task_id} was superseded by {task['superseded_by']}")
        existing_agent = task.get("agent")
        if existing_agent and existing_agent != agent:
            raise ValueError(f"task {task_id} is already assigned to {existing_agent}")
        indexed_owners = active_task_owners(root, task_id)
        if any(owner != agent for owner in indexed_owners):
            raise ValueError(f"task {task_id} is already indexed by {', '.join(indexed_owners)}")
        lifecycle_block = assignment_error(task)
        if lifecycle_block:
            raise ValueError(f"cannot assign {task_id}: {lifecycle_block}")
        if task.get("pipeline_managed") is True:
            plan_id = task.get("plan_id")
            plan = read_object(plan_path(root, plan_id), "plan") if isinstance(plan_id, str) else {}
            if plan.get("status") != "approved":
                raise ValueError(f"plan {plan_id} must be approved before assigning tasks")
            if plan.get("on_hold"):
                raise ValueError(f"plan {plan_id} is on hold (plan-hold --resume to continue)")
            revision_block = revision_review_block(task)
            if revision_block:
                raise ValueError(f"cannot assign {task_id}: {revision_block}")
            inherit_execution_context(root, task)
        if task.get("state") not in {None, "idle"} or task.get("task_status") not in {None, "planned", "ready"}:
            raise ValueError(f"task {task_id} is not waiting for assignment")
        agent_record = read_json(agent_path)
        if not isinstance(agent_record, dict):
            agent_record = {}
        other_tasks = [value for value in active_ids(agent_record) if value != task_id]
        if other_tasks:
            raise ValueError(f"agent {agent} is busy with {', '.join(other_tasks)}; finish or release that task before assignment")
        task["agent"] = agent
        task["phase"] = "assigned"
        task["state"] = "busy"
        task["task_status"] = "in_progress"
        task["assigned_at"] = now()
        task["assignment_id"] = uuid.uuid4().hex
        task["assignment_contract"] = 2
        task["updated_at"] = now()
        task["heartbeat_at"] = task["updated_at"]
        task.pop("stale_at", None)
        task.pop("previous_state", None)
        ids = sorted(set(active_ids(agent_record)) | {task_id})
        agent_record.update({
            "agent": agent,
            "active_task_ids": ids,
            "current_task_id": task_id,
            "heartbeat_at": now(),
            "updated_at": now(),
        })
        write_assignment_record(task_path, task)
        write_assignment_record(agent_path, agent_record)
        write_assignment_notification(root, agent, task)
    append_pipeline_event(root, {
        "actor": agent, "stage": "implementation", "action": "task_assigned",
        "status": task.get("task_status") or "unknown", "plan_id": task.get("plan_id"),
        "task_id": task_id, "repo": task.get("repo"), "branch": task.get("branch"), "source": "status",
    })
    print(json.dumps({"task": task, "agent": agent_record}, ensure_ascii=False, indent=2))
    return 0


def requires_tracking(task: dict[str, Any]) -> bool:
    """Only unfinished, non-review design tasks carry a continue/stop decision."""
    return (task.get("phase") in DESIGN_PHASES and not is_cross_review_task(task)
            and task.get("task_status") != "done" and task.get("state") != "done")


def command_task_track(args: argparse.Namespace) -> int:
    """Fill the continue/stop decision of an unassigned (often older) design task so it can move again."""
    task_id = safe_id(args.task_id, "task_id")
    next_action = args.next_action.strip()
    if not next_action:
        raise ValueError("--next-action must not be empty")
    reject_secret(next_action, "next_action")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    task_path = path_for(root, "tasks", task_id)
    with assignment_lock(root):
        task = read_object(task_path, "task")
        if task.get("agent"):
            raise ValueError(f"task {task_id} is assigned to {task['agent']}; that agent records it with status update")
        if not requires_tracking(task):
            raise ValueError(f"task {task_id} is not an unfinished design task (phase {task.get('phase')})")
        task["lifecycle_status"] = args.lifecycle_status
        task["next_action"] = next_action
        task["updated_at"] = now()
        write_assignment_record(task_path, task)
    print(json.dumps({"task": task}, ensure_ascii=False, indent=2))
    return 0


def command_plan_hold(args: argparse.Namespace) -> int:
    """Undo for an approval made by mistake: stop the plan's not-started tasks, or (--resume) let them go again.

    The plan stays approved (its docs PR is merged, so going back to draft would only be re-approved).
    Tasks without an agent become paused with the reason; tasks an agent already works on are listed
    for the person to stop by hand. --resume restores exactly what plan-hold changed.
    """
    plan_id = safe_id(args.plan_id, "plan_id")
    reason = args.reason.strip()
    reject_secret(reason, "reason")
    if not args.resume and not reason:
        raise ValueError("--reason is required (why the plan is held)")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    path = plan_path(root, plan_id)
    held, resumed, running = [], [], []
    with assignment_lock(root):
        plan = read_object(path, "plan")
        if plan.get("status") != "approved":
            raise ValueError(f"plan {plan_id} is not approved: {plan.get('status')}")
        for task_path in sorted((root / "tasks").glob("*.json")):
            try:
                task = read_object(task_path, "task")
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
            if (task.get("plan_id") != plan_id or task.get("plan_work") is True or task.get("task_status") == "done"
                    or task.get("state") == "done"):
                continue
            task_id = task.get("task_id") or task_path.stem
            if is_cross_review_task(task):
                # Review follow-ups are kept from assignment by the plan's on_hold; one already running is listed.
                if not args.resume and task.get("agent"):
                    running.append({"task_id": task_id, "agent": task.get("agent")})
                continue
            if args.resume:
                if not isinstance(task.get("held_from"), dict):
                    continue
                before = task.pop("held_from")
                task["lifecycle_status"] = before.get("lifecycle_status")
                task["next_action"] = before.get("next_action")
                resumed.append(task_id)
            elif task.get("lifecycle_status") in {"cancelled", "done"}:
                continue                                    # already ended: nothing to hold
            else:
                if not isinstance(task.get("held_from"), dict):   # held again: keep the first saved state
                    task["held_from"] = {"lifecycle_status": task.get("lifecycle_status"),
                                         "next_action": task.get("next_action"), "at": now()}
                # Paused even when an agent works on it, so an unassign later does not make it assignable again.
                task["lifecycle_status"] = "paused"
                task["next_action"] = f"計画を人が止めた: {reason}（再開: plan-hold --plan-id {plan_id} --resume）"
                if task.get("agent"):
                    running.append({"task_id": task_id, "agent": task.get("agent")})
                held.append(task_id)
            task["updated_at"] = now()
            write_assignment_record(task_path, task)
        if args.resume:
            plan.pop("on_hold", None)
        else:
            plan["on_hold"] = {"reason": reason, "at": now()}
        plan["updated_at"] = now()
        write_assignment_record(path, plan)
    print(json.dumps({"plan_id": plan_id, "held": held, "resumed": resumed, "running_left_to_person": running},
                     ensure_ascii=False, indent=2))
    return 0


def command_plan_findings_ack(args: argparse.Namespace) -> int:
    """The person has looked at the findings left when the docs PR was merged: stop showing the notice."""
    plan_id = safe_id(args.plan_id, "plan_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    path = plan_path(root, plan_id)
    with assignment_lock(root):
        plan = read_object(path, "plan")
        review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else None
        if (not review or not review.get("findings_at_merge") or plan.get("status") != "approved"
                or review.get("approved_by") != "docs_pr_merge"):
            raise ValueError(f"plan {plan_id} was not approved by a merge with findings left")
        review["findings_acknowledged_at"] = now()
        plan["updated_at"] = now()
        write_assignment_record(path, plan)
    print(json.dumps({"plan_id": plan_id, "findings_acknowledged_at": review["findings_acknowledged_at"]},
                     ensure_ascii=False, indent=2))
    return 0


def decide_waiting_task(root: Path, task_id: str, answer: str) -> dict[str, Any]:
    """Record a person's decision on a task stopped for it, and let the bot assign it again.

    The decision goes first in next_action (the agent reads it when it starts); the earlier
    next_action and blocked_reason stay in human_decisions so nothing is lost.
    """
    task_id = safe_id(task_id, "task_id")
    answer = answer.strip()
    if not answer:
        raise ValueError("the decision must not be empty")
    reject_secret(answer, "decision")
    path = path_for(root, "tasks", task_id)
    with assignment_lock(root):
        task = read_object(path, "task")
        if not task_waits_for_decision(task):
            raise ValueError(f"task {task_id} is not waiting for a person's decision")
        decision = {"at": now(), "answer": answer, "lifecycle_status": task.get("lifecycle_status"),
                    "previous_next_action": task.get("next_action"), "blocked_reason": task.get("blocked_reason")}
        history = task.get("human_decisions") if isinstance(task.get("human_decisions"), list) else []
        task["human_decisions"] = [*history, decision]
        task["lifecycle_status"] = "continue"
        task["next_action"] = (f"人の判断（{decision['at']}）: {answer}"
                               f" ／ この判断に従って進める。前の記録: {task.get('next_action') or ''}")
        task.pop("blocked_reason", None)
        if task.get("state") in {"blocked", "waiting_user", "needs_human"} or task.get("task_status") == "needs_human":
            # Stopped without an agent: back to the queue so assign-ready can pick it up.
            task.update({"state": "idle", "task_status": "ready"})   # keep its phase: same stage of work
        task["updated_at"] = now()
        write_assignment_record(path, task)
    record_pipeline_event(root, {"actor": "human", "stage": "task", "action": "decision_recorded",
                                 "status": "continue", "task_id": task_id, "source": "monitor_o_key"})
    return task


def command_task_decide(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    task = decide_waiting_task(state_root(workspace, args.state_root), args.task_id, args.answer)
    print(json.dumps({"task_id": task.get("task_id"), "lifecycle_status": task.get("lifecycle_status"),
                      "next_action": task.get("next_action")}, ensure_ascii=False, indent=2))
    return 0


def command_unassign(args: argparse.Namespace) -> int:
    task_id = safe_id(args.task_id, "task_id")
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    task_path = path_for(root, "tasks", task_id)
    with assignment_lock(root):
        task = read_object(task_path, "task")
        agent = task.get("agent")
        if not isinstance(agent, str) or not agent:
            raise ValueError(f"task {task_id} is not assigned")
        stale = task.get("state") == "stale"
        if task.get("phase") != "assigned" and not stale:
            raise ValueError(f"cannot unassign active task {task_id}; phase is {task.get('phase')}")
        agent_path = path_for(root, "agents", agent)
        agent_record = read_json(agent_path)
        if not isinstance(agent_record, dict):
            agent_record = {"agent": agent}
        ids = [value for value in active_ids(agent_record) if value != task_id]
        task["agent"] = None
        task.pop("assignment_id", None)
        if stale:
            # The agent stopped mid-work: keep branch/worktree/checkpoint so the next agent resumes from them.
            task["released_from"] = {"agent": agent, "phase": task.get("phase"), "at": now()}
            task.pop("stale_at", None)
            task.pop("previous_state", None)
        task["phase"] = "docs"
        task["state"] = "idle"
        task["task_status"] = "ready"
        task["unassigned_at"] = now()
        task["updated_at"] = now()
        agent_record["agent"] = agent
        agent_record["active_task_ids"] = ids
        current_task_id = current_task_for(agent_record, ids)
        if current_task_id is None:
            agent_record.pop("current_task_id", None)
        else:
            agent_record["current_task_id"] = current_task_id
        agent_record["updated_at"] = now()
        write_assignment_record(task_path, task)
        write_assignment_record(agent_path, agent_record)
    print(json.dumps({"task": task, "agent": agent_record}, ensure_ascii=False, indent=2))
    return 0


def command_reconcile(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    changed_tasks: list[str] = []
    changed_agents: list[str] = []
    warnings: list[str] = []
    with assignment_lock(root):
        tasks: dict[str, dict[str, Any]] = {}
        for path in sorted((root / "tasks").glob("*.json")):
            try:
                record = read_json(path)
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                warnings.append(f"invalid task {path.name}: {exc}")
                continue
            if isinstance(record, dict):
                tasks[path.stem] = record
            else:
                warnings.append(f"task {path.name} is not an object")
        agents: dict[str, dict[str, Any]] = {}
        claims: dict[str, list[str]] = {}
        for path in sorted((root / "agents").glob("*.json")):
            try:
                record = read_json(path)
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                warnings.append(f"invalid agent {path.name}: {exc}")
                continue
            if not isinstance(record, dict):
                warnings.append(f"agent {path.name} is not an object")
                continue
            name = record.get("agent") if isinstance(record.get("agent"), str) else path.stem
            agents[name] = record
            for task_id in active_ids(record):
                claims.setdefault(task_id, []).append(name)
        for task_id, task in tasks.items():
            owners = sorted(set(claims.get(task_id, [])))
            owner = task.get("agent") if isinstance(task.get("agent"), str) else None
            if owner and owner not in agents:
                agents[owner] = {"agent": owner}
            if not owner and task.get("assignment_contract") == 2 and task.get("assignment_id") is not None:
                task.pop("assignment_id", None)
                task["updated_at"] = now()
                write_assignment_record(path_for(root, "tasks", task_id), task)
                changed_tasks.append(task_id)
                warnings.append(f"task {task_id} revoked an unowned assignment ID")
            if (not owner and task.get("assignment_contract") == 2
                    and task.get("state") != "done" and task.get("task_status") != "done"
                    and (task.get("state") not in {None, "idle"}
                         or task.get("task_status") not in {None, "planned", "ready"})):
                warnings.append(f"task {task_id} is unowned but not assignable"
                                f" ({task.get('phase')}/{task.get('state')}/{task.get('task_status')});"
                                f" inspect its checkpoint and task history, then repair tasks/{task_id}.json"
                                " to phase=docs, state=idle, task_status=ready before explicit assign")
            can_restore_pipeline_owner = index_owner_is_truth(task)
            if not owner and len(owners) == 1 and task.get("state") != "done" and can_restore_pipeline_owner:
                owner = owners[0]
                task["agent"] = owner
                task["updated_at"] = now()
                write_assignment_record(path_for(root, "tasks", task_id), task)
                changed_tasks.append(task_id)
            elif not owner and len(owners) == 1 and not can_restore_pipeline_owner:
                warnings.append(f"task {task_id} keeps task-side unassignment; removing stale index owner {owners[0]}")
            if len(owners) > 1 and not owner:
                warnings.append(f"task {task_id} has multiple indexed owners: {', '.join(owners)}")
        desired: dict[str, list[str]] = {name: [] for name in agents}
        for task_id, task in tasks.items():
            owner = task.get("agent")
            if isinstance(owner, str) and owner in desired and task.get("state") != "done":
                desired[owner].append(task_id)
        for name, record in agents.items():
            ids = sorted(desired.get(name, []))
            current = current_task_for(record, ids)
            if active_ids(record) != ids or record.get("current_task_id") != current:
                record["agent"] = name
                record["active_task_ids"] = ids
                record["current_task_id"] = current
                record["updated_at"] = now()
                write_assignment_record(path_for(root, "agents", name), record)
                changed_agents.append(name)
    result = {"changed_tasks": sorted(set(changed_tasks)), "changed_agents": sorted(set(changed_agents)), "warnings": warnings}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def command_plan_create(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    with assignment_lock(root):
        result = _command_plan_create_impl(args)
    record_pipeline_event(root, actor=os.environ.get("CROSS_REVIEW_AGENT") or "operator",
                          stage="plan", action="plan_created", status="draft",
                          plan_id=args.plan_id, requirement_id=args.requirement_id, source="status")
    return result


def command_task_create(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    with assignment_lock(root):
        result = _command_task_create_impl(args)
    record_pipeline_event(root, actor=args.agent or os.environ.get("CROSS_REVIEW_AGENT") or "planner",
                          stage="plan", action="task_drafted", status="ready",
                          plan_id=args.plan_id, task_id=args.task_id, repo=args.repo,
                          branch=args.branch, source="status")
    return result


def validate_enum(value: str | None, values: set[str], label: str) -> None:
    if value is not None and value not in values:
        raise ValueError(f"invalid {label}: {value}")


def validate_combination(phase: str | None, state: str | None, task_status: str | None) -> None:
    if phase is not None and task_status is not None and task_status != "needs_human":
        allowed = ALLOWED_PHASE_STATUS.get(phase)
        if allowed is None or task_status not in allowed:
            raise ValueError(f"invalid phase/task_status combination: {phase}/{task_status}")
    if phase == "done" and task_status != "done":
        raise ValueError("phase=done requires task_status=done")
    if phase == "done" and state not in {None, "done"}:
        raise ValueError("phase=done requires state=done")
    if task_status == "done" and phase != "done":
        raise ValueError("task_status=done requires phase=done")
    if task_status == "done" and state not in {None, "done"}:
        raise ValueError("task_status=done requires state=done")
    if state == "done" and (phase != "done" or task_status != "done"):
        raise ValueError("state=done requires phase=done and task_status=done")
    if task_status == "needs_human" and state not in {None, "needs_human", "blocked", "waiting_user", "stale"}:
        raise ValueError("task_status=needs_human requires a human-escalation state")
    if state in {"blocked", "stale"}:
        return
    if phase in {"docs_human_review", "code_human_review"} and state not in {None, "waiting_user", "needs_human"}:
        raise ValueError(f"human-review phase requires waiting_user state: {phase}/{state}")
    if state == "idle" and task_status not in {None, "planned", "ready"}:
        raise ValueError("state=idle requires task_status=planned or ready")
    if phase == "done" and state not in {None, "done"}:
        raise ValueError("phase=done requires state=done")


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def latest_review(checkpoint: Any, task: Any) -> dict[str, Any] | None:
    candidates = [value for value in (checkpoint, task) if isinstance(value, dict)]
    if not candidates:
        return None
    return max(candidates, key=lambda value: str(value.get("updated_at") or ""))


def resume_prompt(candidate: dict[str, Any]) -> str:
    """Build the complete handoff that is sent to an agent after a restart."""
    if candidate.get("resume_kind") == "start":
        opening = "これは新しく割り当てられたtaskです。task状態を確認して作業を開始してください。"
    else:
        opening = "これは再起動後のtask再開です。checkpointから前回の状態を復元してください。"
    lines = [
        opening,
        f"task_id: {candidate.get('task_id') or '(unknown)' }",
        f"phase/status: {candidate.get('phase') or '(unknown)'}/{candidate.get('task_status') or '(unknown)' }",
        f"branch: {candidate.get('branch') or '(not recorded)' }",
        f"purpose: {candidate.get('purpose_key') or '(not recorded)' }",
        f"worktree: {candidate.get('repo_dir') or '(not recorded)' }",
        f"PR: {candidate.get('pr') or '(none)' }",
        f"head: {candidate.get('head_sha') or '(not recorded)' }",
        f"next action: {candidate.get('next_action') or '(checkpointに未記録)' }",
    ]
    if candidate.get("checkpoint_at"):
        lines.append(f"checkpoint_at: {candidate['checkpoint_at']}")
    if candidate.get("test"):
        lines.append(f"last test: {json.dumps(candidate['test'], ensure_ascii=False, sort_keys=True)}")
    if candidate.get("review"):
        lines.append(f"last review: {json.dumps(candidate['review'], ensure_ascii=False, sort_keys=True)}")
    lines.extend([
        "同じworkspace・branchの未完了作業から続けてください。",
        "前のセッションで担当していた作業内容と未完了のnext actionを確認してから続けてください。",
        "自分が担当したPR、commit、review結果、未push変更の履歴を確認し、現在のHEADとの差分を確認してください。",
        "対象workspaceのdocs/**とAGENTS.mdなどの作業ルール文書を確認してください。",
        "agent-context.jsonが存在する場合はread-onlyのcontext設定として解決結果を確認し、ファイル自体は編集しないでください。",
        "task JSON、checkpoint、PR、review、docs/**、agent-context.jsonの内容が矛盾する場合は、作業を進めずneeds_humanとして報告してください。",
        "既存の変更、PR、レビュー結果を確認し、新しいtask/PRや重複pushを作らないでください。",
        "branch、PR、head、未commit変更に矛盾があれば、作業を止めて警告してください。",
        "作業開始後は通常どおりstatus heartbeat/test/checkpoint/endを更新してください。",
        "同じrepository・目的・PR系列の後続taskがある場合は既存branch/worktreeを再利用し、taskごとに新しいフォルダを増やさないでください。",
        "目的・PR・担当・依存関係が異なる場合だけbranch/worktreeを分離してください。",
        "task完了後はPRのmerge/close、未push変更、他task・worktreeの利用を確認し、不要なら専用branchを整理してください。",
        "未merge・未push・他task利用中、またはremote保持方針が不明なら削除せずneeds_humanとして報告してください。",
    ])
    if candidate.get("assignment_id"):
        lines.insert(2, f"assignment_id: {candidate['assignment_id']}")
    if candidate.get("assignment_contract") == 2:
        lines.append(f"statusとcheckpointには毎回 --assignment-id {candidate.get('assignment_id') or '<通知の値>'} を指定してください。")
    return "\n".join(lines)


def sweep_stale(root: Path, stale_after_seconds: int, heartbeat_interval_seconds: int = 60, current: datetime | None = None) -> list[str]:
    if heartbeat_interval_seconds <= 0 or stale_after_seconds < heartbeat_interval_seconds * 10:
        raise ValueError("stale_after_seconds must be at least 10 times heartbeat_interval_seconds")
    current = current or datetime.now(timezone.utc)
    changed: list[str] = []
    for path in sorted((root / "tasks").glob("*.json")):
        lock_path = path.with_suffix(path.suffix + ".lock")
        with open(lock_path, "a+", encoding="utf-8") as lock_stream:
            os.chmod(lock_path, 0o600)
            fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
            try:
                try:
                    record = read_json(path)
                except (OSError, ValueError, TypeError, UnicodeError, json.JSONDecodeError):
                    continue                                # one unreadable task must not stop the sweep
                if not isinstance(record, dict):
                    continue
                heartbeat = record.get("heartbeat_at")
                # Only active work can become stale. Human/blocked/ready states must
                # remain visible and must never be reassigned by the monitor sweep.
                if (record.get("state") != "busy"
                        or record.get("task_status") not in {None, "in_progress"}
                        or not heartbeat):
                    continue
                if (current - parse_time(heartbeat)).total_seconds() >= stale_after_seconds:
                    record["previous_state"] = record.get("state")
                    record["state"] = "stale"
                    record["stale_at"] = current.replace(microsecond=0).isoformat()
                    record["updated_at"] = current.replace(microsecond=0).isoformat()
                    atomic_write(path, record)
                    changed.append(record.get("task_id", path.stem))
            finally:
                fcntl.flock(lock_stream.fileno(), fcntl.LOCK_UN)
    return changed


def merge_record(path: Path, updates: dict[str, Any], *, reset: bool = False, clear_fields: set[str] | None = None, lock: bool = False) -> dict[str, Any]:
    lock_path = path.with_suffix(path.suffix + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_stream = open(lock_path, "a+", encoding="utf-8") if lock else None
    try:
        if lock_stream:
            os.chmod(lock_path, 0o600)
            fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
        record = {} if reset else read_json(path)
        for field in clear_fields or set():
            record.pop(field, None)
        for key, value in updates.items():
            if value is None:
                continue
            if key == "review" and isinstance(value, dict):
                previous_review = record.get("review") if isinstance(record.get("review"), dict) else {}
                merged_review = {"status": "pending", **previous_review, **{k: v for k, v in value.items() if v is not None}}
                record[key] = merged_review
            else:
                record[key] = value
        record["updated_at"] = now()
        atomic_write(path, record)
        return record
    finally:
        if lock_stream:
            fcntl.flock(lock_stream.fileno(), fcntl.LOCK_UN)
            lock_stream.close()


def save_checkpoint(path: Path, task: dict[str, Any], *, task_id: str, agent: str,
                    workspace: Path, next_action: str | None = None,
                    resume_note: str | None = None, allow_done: bool = False) -> dict[str, Any]:
    lock_path = path.with_suffix(path.suffix + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock_stream:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
        try:
            previous = read_json(path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            print(f"agent-status: checkpoint warning: {exc}", file=os.sys.stderr)
            previous = {}
        checkpoint = build_checkpoint(
            task, task_id=task_id, agent=agent, workspace=workspace,
            next_action=next_action, resume_note=resume_note,
            previous=previous, allow_done=allow_done,
        )
        atomic_write(path, checkpoint)
        fcntl.flock(lock_stream.fileno(), fcntl.LOCK_UN)
        return checkpoint


def build_checkpoint(task: dict[str, Any], *, task_id: str, agent: str, workspace: Path,
                     next_action: str | None = None, resume_note: str | None = None,
                     previous: dict[str, Any] | None = None, allow_done: bool = False) -> dict[str, Any]:
    if task.get("agent") != agent:
        raise ValueError(f"task belongs to agent {task.get('agent', '?')}, not {agent}")
    if not allow_done and (task.get("task_status") == "done" or task.get("state") == "done"):
        raise ValueError("cannot checkpoint a completed task")
    references = task.get("references", [])
    if not isinstance(references, list):
        raise ValueError("references must be a list")
    for reference in references:
        if not isinstance(reference, str):
            raise ValueError("references must contain strings")
        reject_secret(reference, "reference")
        ref_path = Path(reference)
        if ref_path.is_absolute() or ".." in ref_path.parts:
            raise ValueError("references must be workspace-relative paths")
    previous = previous if isinstance(previous, dict) else {}
    checkpoint = {
        "schema_version": 1,
        "task_id": task_id,
        "agent": agent,
        "workspace": str(workspace),
        "checkpoint_at": now(),
        "phase": task.get("phase"),
        "task_status": task.get("task_status"),
        "state": task.get("state"),
        "goal": task.get("goal"),
        "repo": task.get("repo"),
        "repo_dir": task.get("repo_dir"),
        "branch": task.get("branch"),
        "purpose_key": task.get("purpose_key"),
        "head_sha": task.get("commit"),
        "pr": task.get("pr"),
        "test": task.get("test"),
        "review": task.get("review"),
        "next_action": next_action or task.get("next_action") or previous.get("next_action") or task.get("goal"),
        "resume_note": resume_note or task.get("resume_note") or previous.get("resume_note"),
        "references": references,
    }
    if task.get("merged_at"):
        checkpoint["merged_at"] = task.get("merged_at")
    if task.get("merge_commit"):
        checkpoint["merge_commit"] = task.get("merge_commit")
    return checkpoint


def command_checkpoint(args: argparse.Namespace) -> int:
    agent = safe_id(args.agent, "agent")
    task_id = safe_id(args.task_id, "task_id")
    for label, value in vars(args).items():
        if isinstance(value, str):
            reject_secret(value, label)
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    task_path = path_for(root, "tasks", task_id)
    with assignment_lock(root):
        task = read_json(task_path)
        if not task:
            raise ValueError(f"task does not exist: {task_id}")
        validate_assignment(task, agent, args.assignment_id)
        checkpoint = save_checkpoint(
            path_for(root, "checkpoints", task_id), task, task_id=task_id, agent=agent,
            workspace=workspace, next_action=args.next_action, resume_note=args.resume_note,
        )
    print(json.dumps(checkpoint, ensure_ascii=False, indent=2))
    return 0


def command_resume(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    task_paths = sorted((root / "tasks").glob("*.json"))
    candidates = []
    errors = []
    for task_path in task_paths:
        try:
            task = read_json(task_path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            errors.append({"path": str(task_path), "warning": f"invalid task file: {exc}"})
            continue
        if not isinstance(task, dict):
            errors.append({"path": str(task_path), "warning": "task file is not an object"})
            continue
        if not task or task.get("state") == "done":
            continue
        task_id = task.get("task_id", task_path.stem)
        if not isinstance(task_id, str) or not SAFE_ID.fullmatch(task_id):
            errors.append({"path": str(task_path), "warning": "invalid task_id"})
            continue
        if args.task_id and task_id != args.task_id:
            continue
        try:
            checkpoint = read_json(path_for(root, "checkpoints", task_id))
            if not isinstance(checkpoint, dict):
                checkpoint = {}
                errors.append({"task_id": task_id, "warning": "checkpoint file is not an object"})
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            checkpoint = {}
            errors.append({"task_id": task_id, "warning": f"invalid checkpoint: {exc}"})
        warning = []
        resume_kind = "resume" if checkpoint else "start"
        if task.get("superseded_by"):
            warning.append(f"task was superseded by {task.get('superseded_by')}; do not resume")
        if task.get("state") in {"stale", "needs_human", "blocked"}:
            warning.append(f"task state is {task.get('state')}; human confirmation required")
        if task.get("phase") in {"docs_human_review", "code_human_review"} or task.get("task_status") == "needs_human":
            warning.append("human review is pending; do not auto-resume")
        if task.get("phase") == "assigned" and task.get("task_status") == "ready" and task.get("state") in {None, "idle"}:
            warning.append("task assignment is pending; there is no agent work to resume")
        if (task.get("phase") in {"coding", "test", "code_review", "code_human_review"} and task.get("task_kind") != "video"
                and not (checkpoint.get("branch") or task.get("branch"))):
            warning.append("active task has no recorded branch; human confirmation required")
        if not checkpoint and not (
            task.get("phase") == "assigned"
            and task.get("task_status") == "in_progress"
            and task.get("state") == "busy"
        ):
            warning.append("no checkpoint for current task")
        if checkpoint.get("workspace") and checkpoint.get("workspace") != str(workspace):
            warning.append("checkpoint workspace differs from current workspace")
        for label, checkpoint_value, task_value in (
            ("branch", checkpoint.get("branch"), task.get("branch")),
            ("pr", checkpoint.get("pr"), task.get("pr")),
            ("head_sha", checkpoint.get("head_sha"), task.get("commit")),
        ):
            if checkpoint_value and task_value and checkpoint_value != task_value:
                warning.append(f"checkpoint {label} differs from current task")
        review = latest_review(checkpoint.get("review"), task.get("review"))
        if isinstance(review, dict) and review.get("head_sha") and task.get("commit") and review["head_sha"] != task["commit"]:
            warning.append("review head differs from current task head; re-review required")
        candidate = {
            "task_id": task_id,
            "agent": task.get("agent"),
            "assignment_id": task.get("assignment_id"),
            "assignment_contract": task.get("assignment_contract"),
            "phase": task.get("phase"),
            "task_status": task.get("task_status"),
            "state": task.get("state"),
            "branch": checkpoint.get("branch") or task.get("branch"),
            "purpose_key": checkpoint.get("purpose_key") or task.get("purpose_key"),
            "repo_dir": checkpoint.get("repo_dir") or task.get("repo_dir"),
            "pr": checkpoint.get("pr") or task.get("pr"),
            "head_sha": checkpoint.get("head_sha") or task.get("commit"),
            "test": checkpoint.get("test") or task.get("test"),
            "review": review,
            "revision": task.get("revision", 0),
            "previous_task_id": task.get("previous_task_id"),
            "superseded_by": task.get("superseded_by"),
            "next_action": checkpoint.get("next_action") or task.get("next_action") or task.get("goal"),
            "checkpoint_at": checkpoint.get("checkpoint_at"),
            "warning": warning,
            "resume_kind": resume_kind,
        }
        candidate["auto_resume"] = not warning and candidate.get("agent") not in {None, ""}
        candidate["prompt"] = resume_prompt(candidate)
        candidates.append(candidate)
    print(json.dumps({"workspace": str(workspace), "resume_candidates": candidates, "errors": errors}, ensure_ascii=False, indent=2))
    return 0


def command_checkpoint_prune(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    match = re.fullmatch(r"(\d+)([smhd])", args.older_than)
    if not match:
        raise ValueError("--older-than must look like 30d, 12h, 60m, or 30s")
    amount, unit = int(match.group(1)), match.group(2)
    seconds = amount * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    cutoff = datetime.now(timezone.utc).timestamp() - seconds
    def prunable(path: Path) -> tuple[bool, int]:
        try:
            stat = path.stat()
            if stat.st_mtime >= cutoff:
                return False, 0
            task = read_json(root / "tasks" / path.name)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return False, 0
        if not isinstance(task, dict) or task.get("state") != "done":
            return False, 0
        return True, stat.st_size

    candidates = []
    candidate_bytes = {}
    for path in sorted((root / "checkpoints").glob("*.json")):
        eligible, size = prunable(path)
        if eligible:
            candidates.append(str(path))
            candidate_bytes[str(path)] = size
    removed = []
    removed_bytes = 0
    if args.apply:
        for name in candidates:
            path = Path(name)
            lock_path = path.with_suffix(path.suffix + ".lock")
            with open(lock_path, "a+", encoding="utf-8") as lock_stream:
                fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
                try:
                    eligible, size = prunable(path)
                    if eligible:
                        path.unlink()
                        removed.append(name)
                        removed_bytes += size
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    pass
                finally:
                    fcntl.flock(lock_stream.fileno(), fcntl.LOCK_UN)
    print(json.dumps({"dry_run": not args.apply, "removed": removed,
                      "candidates": candidates, "count": len(removed) if args.apply else len(candidates),
                      "bytes": removed_bytes if args.apply else sum(candidate_bytes.values())},
                     ensure_ascii=False, indent=2))
    return 0


def common_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--agent", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--assignment-id")
    parser.add_argument("--repo")
    parser.add_argument("--repo-dir")
    parser.add_argument("--phase")
    parser.add_argument("--state")
    parser.add_argument("--task-status")
    parser.add_argument("--lifecycle-status", choices=sorted(LIFECYCLE_STATUSES))
    parser.add_argument("--review-status", choices=sorted(REVIEW_STATUSES))
    parser.add_argument("--review-summary")
    parser.add_argument("--goal")
    parser.add_argument("--next-action")
    parser.add_argument("--branch")
    parser.add_argument("--base-branch")
    parser.add_argument("--purpose-key")
    parser.add_argument("--commit")
    parser.add_argument("--pr", type=int)
    parser.add_argument("--test-status")
    parser.add_argument("--test-summary")
    parser.add_argument("--event")
    parser.add_argument("--blocked-reason")
    parser.add_argument("--clear-blocked", action="store_true")


def plan_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--requirement")
    parser.add_argument("--requirement-id")
    parser.add_argument("--users", action="append", default=[])
    parser.add_argument("--acceptance-criteria", action="append", default=[])
    parser.add_argument("--scope", action="append", default=[])
    parser.add_argument("--non-goals", action="append", default=[])
    parser.add_argument("--constraints", action="append", default=[])
    parser.add_argument("--open-questions", action="append", default=[])
    parser.add_argument("--assumptions", action="append", default=[])
    parser.add_argument("--risk-level", choices=("low", "medium", "high"))
    parser.add_argument("--force", action="store_true")


def requirement_create_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--requirement-id", required=True)
    parser.add_argument("--background", required=True)
    parser.add_argument("--users", action="append", default=[])
    parser.add_argument("--problem", required=True)
    parser.add_argument("--desired-outcome", required=True)
    parser.add_argument("--scope", action="append", default=[])
    parser.add_argument("--non-goals", action="append", default=[])
    parser.add_argument("--constraints", action="append", default=[])
    parser.add_argument("--acceptance-criteria", action="append", default=[])
    parser.add_argument("--open-questions", action="append", default=[])
    parser.add_argument("--assumptions", action="append", default=[])
    parser.add_argument("--risk-level", choices=("low", "medium", "high"), default="medium")
    parser.add_argument("--interview-mode", choices=("skip", "targeted", "full"), default="targeted")
    parser.add_argument("--round", type=int, default=1)
    parser.add_argument("--force", action="store_true")


def requirement_show_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--requirement-id", required=True)


def requirement_list_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--status", choices=("needs_clarification", "clarified"))


def requirement_interview_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--requirement-id", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--interview-mode", choices=("targeted", "full"), default="targeted")
    parser.add_argument("--round", type=int, default=1)
    parser.add_argument("--force", action="store_true")


def planner_fixture_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--requirement-id", required=True)
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--input", required=True)


def task_create_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--summary", required=True)
    parser.add_argument("--goal", required=True)
    parser.add_argument("--next-action")
    parser.add_argument("--lifecycle-status", choices=sorted(LIFECYCLE_STATUSES), default="continue")
    parser.add_argument("--acceptance-criteria", action="append", default=[])
    parser.add_argument("--depends-on", action="append", default=[])
    parser.add_argument("--agent")
    parser.add_argument("--repo")
    parser.add_argument("--repo-dir")
    parser.add_argument("--branch")
    parser.add_argument("--base-branch")
    parser.add_argument("--purpose-key")
    parser.add_argument("--force", action="store_true")


def revision_create_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--source-task-id", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--summary", required=True)
    parser.add_argument("--goal", required=True)
    parser.add_argument("--next-action")
    parser.add_argument("--failure-reason", required=True)
    parser.add_argument("--previous-evidence", action="append", default=[])


def revision_review_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--review-status", choices=sorted(PLAN_REVIEW_STATUSES), required=True)
    parser.add_argument("--critic-finding", action="append")
    parser.add_argument("--verifier-finding", action="append")
    parser.add_argument("--clear-findings", action="store_true")


def assignment_parser(parser: argparse.ArgumentParser, *, require_agent: bool = False) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--task-id", required=True)
    if require_agent:
        parser.add_argument("--agent", required=True)


def plan_review_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--review-status", choices=sorted(PLAN_REVIEW_STATUSES), default="pending")
    parser.add_argument("--critic-finding", action="append")
    parser.add_argument("--verifier-finding", action="append")
    parser.add_argument("--clear-findings", action="store_true")


def plan_review_import_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--state-root")
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--input", required=True)


def validate_assignment(task: dict[str, Any], agent: str, assignment_id: str | None) -> None:
    owner = task.get("agent")
    if task.get("assignment_contract") == 2 and owner is None:
        raise ValueError("task has no current owner; stop and check the latest assignment notification or resume output")
    if owner and owner != agent:
        raise ValueError(f"task belongs to agent {owner}, not {agent}")
    current_id = task.get("assignment_id")
    if assignment_id is not None:
        safe_id(assignment_id, "assignment_id")
    if task.get("assignment_contract") == 2 and (not assignment_id or assignment_id != current_id):
        raise ValueError("current --assignment-id is required; check the latest assignment notification or resume output, and stop if reassigned")
    if assignment_id and assignment_id != current_id:
        raise ValueError("assignment_id does not match current task assignment")


def split_plan_by_repo(root: Path, plan_id: str) -> list[str]:
    """Split a draft plan whose tasks target several repos into one draft plan per repo (call under the lock).

    The docs PR and cross-review need one target repo per plan. New ids are `<plan>-<repo name>`; the plan
    fields are copied, each task moves with its fields unchanged except plan_id, and the original becomes
    `superseded` with `superseded_by`. Returns the new plan ids, or [] when nothing was split.
    """
    path = plan_path(root, plan_id)
    plan = read_json(path)
    if not isinstance(plan, dict) or plan.get("status") != "draft":
        return []
    task_ids = plan.get("task_ids")
    if not isinstance(task_ids, list) or not task_ids:
        return []
    groups: dict[str, list[tuple[Path, dict[str, Any]]]] = {}
    for task_id in task_ids:
        task_file = path_for(root, "tasks", safe_id(str(task_id), "task_id"))
        task = read_json(task_file)
        if not isinstance(task, dict) or not isinstance(task.get("repo"), str) or not task.get("repo"):
            return []
        groups.setdefault(task["repo"], []).append((task_file, task))
    if len(groups) < 2:
        return []
    new_ids = {}
    for repo in groups:
        short = re.sub(r"[^A-Za-z0-9_.-]+", "-", repo.rsplit("/", 1)[-1]).strip("-.").lower()
        new_id = f"{plan_id}-{short}"
        if not short or not SAFE_ID.fullmatch(new_id) or plan_path(root, new_id).exists() or new_id in new_ids.values():
            return []
        new_ids[repo] = new_id
    for repo, tasks in groups.items():
        new_plan = {key: value for key, value in plan.items() if key not in {"ai_review", "workflow_automation"}}
        new_plan.update({
            "plan_id": new_ids[repo], "task_ids": [task["task_id"] for _, task in tasks],
            "split_from": plan_id, "repo": repo, "repo_dir": tasks[0][1].get("repo_dir"),
            "created_at": now(), "updated_at": now(),
        })
        if plan.get("workflow_contract") == "v1":
            incomplete = [task["task_id"] for _, task in tasks if not task.get("repo_dir")]
            new_plan["workflow_target"] = ({"state": "needs_human", "reason": f"task repository metadata is missing: {', '.join(incomplete)}"}
                                           if incomplete else {"state": "ready"})  # task-create と同じ
        if not new_plan.get("repo_dir"):
            new_plan.pop("repo_dir")
        atomic_write(plan_path(root, new_ids[repo]), new_plan)
        for task_file, task in tasks:
            task["plan_id"] = new_ids[repo]
            task["updated_at"] = now()
            atomic_write(task_file, task)
    plan["status"] = "superseded"
    plan["superseded_by"] = list(new_ids.values())
    plan["updated_at"] = now()
    atomic_write(path, plan)
    return list(new_ids.values())


def command_status(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    with assignment_lock(root):
        return _command_status_locked(args, workspace, root)


def _command_status_locked(args: argparse.Namespace, workspace: Path, root: Path) -> int:
    agent = safe_id(args.agent, "agent")
    task_id = safe_id(args.task_id, "task_id")
    validate_enum(args.phase, PHASES, "phase")
    validate_enum(args.state, STATES, "state")
    validate_enum(args.task_status, TASK_STATUSES, "task_status")
    validate_enum(args.review_status, REVIEW_STATUSES, "review_status")
    validate_enum(args.lifecycle_status, LIFECYCLE_STATUSES, "lifecycle_status")
    for label, value in vars(args).items():
        if isinstance(value, str):
            reject_secret(value, label)

    timestamp = now()
    state = args.state
    task_status = args.task_status
    if args.command == "begin":
        if not args.phase:
            raise ValueError("begin requires --phase")
        # Refuse only a name that is neither this pane's provider nor its real LLM (an agent renaming itself).
        # The task keeps the pane's name, which assignment uses; the PR author label follows the LLM.
        from .llm_identity import pane_tag, resolve
        owner, reason = resolve(agent, os.environ, pane_tag(os.environ))
        if owner is None and "mismatch" in reason:
            raise ValueError(f"begin --agent {agent}: {reason}")
        state = state or "busy"
        task_status = task_status or "in_progress"
    elif args.command == "heartbeat":
        state = state or "busy"
    elif args.command == "end":
        args.phase = "done"
        state = state or "done"
        task_status = task_status or "done"
    task_path = path_for(root, "tasks", task_id)
    agent_path = path_for(root, "agents", agent)
    previous_task = read_json(task_path)
    validate_assignment(previous_task, agent, args.assignment_id)
    previous_agent = read_json(agent_path)
    if args.command == "heartbeat" and args.state is None:
        state = previous_task.get("state") or "busy"
        if state == "stale":
            state = previous_task.get("previous_state") or "busy"
    if args.command != "end" and previous_task.get("task_status") == "done":
        raise ValueError("cannot update a completed task; begin a new task_id")
    effective_phase = args.phase if args.phase is not None else previous_task.get("phase")
    effective_task_status = task_status if task_status is not None else previous_task.get("task_status")
    effective_state = state if state is not None else previous_task.get("state")
    validate_combination(effective_phase, effective_state, effective_task_status)
    effective_lifecycle = args.lifecycle_status if args.lifecycle_status is not None else previous_task.get("lifecycle_status")
    effective_next_action = args.next_action if args.next_action is not None else previous_task.get("next_action")
    tracking = {**previous_task, "phase": effective_phase, "lifecycle_status": effective_lifecycle,
                "next_action": effective_next_action}
    if lifecycle_error(tracking):
        raise ValueError(f"design task requires lifecycle_status and next_action: {task_id}")

    repo_value = args.repo
    effective_pr = args.pr if args.pr is not None else previous_task.get("pr")
    if isinstance(effective_pr, int) and not (repo_value or previous_task.get("repo")):
        repo_value = repo_from_git_remote(args.repo_dir or previous_task.get("repo_dir"), workspace)
        # 止めるのは --pr を新しく渡したときだけ。heartbeat / end は古い repo 無し task でも通す（閉じられるように）
        if not repo_value and args.pr is not None:
            raise ValueError(f"PR #{effective_pr} を追うには --repo owner/name が要る（repo_dir の origin から分からない）")
    task_updates = {
        "task_id": task_id, "agent": agent, "repo": repo_value, "repo_dir": args.repo_dir,
        "purpose_key": args.purpose_key, "phase": args.phase, "state": state, "task_status": task_status, "goal": args.goal,
        "lifecycle_status": args.lifecycle_status, "next_action": args.next_action,
        "pr": args.pr, "branch": args.branch, "base_branch": args.base_branch, "commit": args.commit,
        "test": ({"status": args.test_status, "summary": args.test_summary}
                  if args.test_status or args.test_summary else None),
        "last_event": args.event, "blocked_reason": args.blocked_reason, "heartbeat_at": timestamp,
        "started_at": timestamp if args.command == "begin" else None,
        "created_at": timestamp if not previous_task else None,
        "updated_at": timestamp,
    }
    if args.command == "end":
        task_updates["completed_at"] = previous_task.get("completed_at") or timestamp
    if args.review_status or args.review_summary:
        task_updates["review"] = {
            "status": args.review_status,
            "summary": args.review_summary,
            "head_sha": args.commit or previous_task.get("commit"),
            "updated_at": timestamp,
        }
    previous_active = set(previous_agent.get("active_task_ids", []))
    if args.command == "end":
        previous_active.discard(task_id)
    else:
        previous_active.add(task_id)
    current_task_id = previous_agent.get("current_task_id")
    if args.command != "end":
        current_task_id = task_id
    elif current_task_id == task_id:
        current_task_id = sorted(previous_active)[-1] if previous_active else None
    elif current_task_id not in previous_active:
        current_task_id = sorted(previous_active)[-1] if previous_active else None
    agent_updates = {
        "agent": agent, "active_task_ids": sorted(previous_active), "current_task_id": current_task_id,
        "heartbeat_at": timestamp, "updated_at": timestamp,
    }
    task = merge_record(
        task_path, task_updates,
        clear_fields={"blocked_reason"} if args.clear_blocked else set(),
        lock=True,
    )
    agent_record = merge_record(
        agent_path, agent_updates,
        clear_fields=(({"current_task_id"} if current_task_id is None else set())
                      | ({"blocked_reason"} if args.clear_blocked else set())),
        lock=True,
    )
    checkpoint_event = args.command in {"begin", "test", "end"} or any(
        value is not None for value in (
            args.repo, args.repo_dir, args.phase, args.state, args.task_status, args.goal,
            args.branch, args.commit, args.pr, args.test_status, args.test_summary,
            args.event, args.blocked_reason, args.lifecycle_status, args.next_action,
            args.review_status, args.review_summary,
        )
    )
    if checkpoint_event:
        checkpoint_path = path_for(root, "checkpoints", task_id)
        try:
            save_checkpoint(
                checkpoint_path, task, task_id=task_id, agent=agent, workspace=workspace,
                allow_done=args.command == "end",
            )
        except (OSError, ValueError) as exc:
            print(f"agent-status: checkpoint warning: {exc}", file=os.sys.stderr)
    if (args.command == "end" and task.get("plan_work") is True
            and str(task.get("task_id") or "").startswith("plan-work-review-")):
        write_review_return_notification(root, task)
    if args.command == "end" and task.get("plan_work") is True and isinstance(task.get("plan_id"), str):
        try:
            split_ids = split_plan_by_repo(root, safe_id(task["plan_id"], "plan_id"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            split_ids = []
            print(f"agent-status: plan split warning: {exc}", file=os.sys.stderr)
        if split_ids:
            append_pipeline_event(root, {
                "actor": agent, "stage": "plan", "action": "plan_split_by_repo", "status": "superseded",
                "plan_id": task.get("plan_id"), "task_id": task_id, "split_into": split_ids, "source": "task_status",
            }, locked=True)
    if args.command in {"begin", "test", "end"} or any(
        value is not None for value in (args.phase, args.state, args.task_status, args.pr, args.review_status)
    ):
        phase = str(task.get("phase") or "")
        stage = "plan_review" if task.get("plan_work") is True else (
            "implementation_review" if phase in {"code_review", "code_human_review"} else phase or "task"
        )
        action = {"begin": "task_started", "test": "task_tested", "end": "task_completed"}.get(args.command, "task_state_updated")
        append_pipeline_event(root, {
            "actor": agent, "stage": stage, "action": action,
            "status": task.get("task_status") or task.get("state") or "unknown",
            "plan_id": task.get("plan_id"), "task_id": task_id,
            "repo": task.get("repo"), "branch": task.get("branch"), "pr": task.get("pr"),
            "source": "task_status",
        }, locked=True)
    print(json.dumps({"task": task, "agent": agent_record}, ensure_ascii=False, indent=2))
    return 0


def index_owner_is_truth(task: dict[str, Any]) -> bool:
    """For an unowned task, whether the agent index (not the task) holds the real owner (legacy records)."""
    return (
        task.get("assignment_contract") != 2
        and (task.get("pipeline_managed") is not True
             or (task.get("phase") == "assigned" and task.get("state") == "busy"
                 and task.get("task_status") == "in_progress"))
    )


def fix_agent_index_drift(root: Path) -> list[dict[str, Any]]:
    """Drop task ids an agent record still holds although the task says otherwise (call under the lock).

    A person editing a task by hand (agent cleared, task finished) can leave the agent record busy, so
    assign-ready keeps skipping that agent. The task record is the truth: an id is dropped only when its
    task file exists and names another agent (or none) or is done. Missing or unreadable tasks are kept.
    """
    fixed = []
    for agent_path in sorted((root / "agents").glob("*.json")) if (root / "agents").is_dir() else []:
        try:
            record = read_object(agent_path, "agent")
        except (OSError, ValueError, TypeError, UnicodeError, json.JSONDecodeError):
            continue
        agent = record.get("agent") if isinstance(record.get("agent"), str) else agent_path.stem
        ids = active_ids(record)
        dropped = []
        for task_id in ids:
            try:
                task = read_object(path_for(root, "tasks", task_id), "task")
            except (OSError, ValueError, TypeError, UnicodeError, json.JSONDecodeError):
                continue                                    # unknown task: keep, never guess
            owner = task.get("agent")
            finished = task.get("state") == "done" or task.get("task_status") == "done"
            if finished or (owner and owner != agent) or (not owner and not index_owner_is_truth(task)):
                dropped.append(task_id)                     # same rule as reconcile: legacy unowned tasks keep the index
        if not dropped:
            continue
        kept = [value for value in ids if value not in dropped]
        record["active_task_ids"] = kept
        current_task_id = current_task_for(record, kept)
        if current_task_id is None:
            record.pop("current_task_id", None)
        else:
            record["current_task_id"] = current_task_id
        record["updated_at"] = now()
        write_assignment_record(agent_path, record)
        fixed.append({"agent": agent, "dropped": dropped})
    return fixed


HUMAN_WAIT_LIFECYCLES = {"paused", "blocked"}


def release_agents_waiting_for_human(root: Path) -> list[dict[str, Any]]:
    """An agent that stopped its task for a person's decision should not stay held by it (call under the lock).

    Only tasks without a PR whose lifecycle the agent set to paused/blocked: the task keeps its reason,
    branch and checkpoint, returns to the queue as paused (not reassigned), and the agent becomes free.
    The person resumes it with task-track --lifecycle-status continue.
    """
    released = []
    for task_path in sorted((root / "tasks").glob("*.json")):
        try:
            task = read_object(task_path, "task")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        agent = task.get("agent")
        task_id = task.get("task_id") if isinstance(task.get("task_id"), str) else task_path.stem
        if (not isinstance(agent, str) or not agent or task.get("pr") is not None
                or task.get("lifecycle_status") not in HUMAN_WAIT_LIFECYCLES
                or task.get("state") not in {"blocked", "needs_human", "waiting_user"}
                or task.get("task_status") == "done" or task.get("plan_work") is True
                or is_cross_review_task(task)):              # review work: task-track cannot resume it
            continue
        try:
            agent_path = path_for(root, "agents", agent)
            agent_record = read_json(agent_path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue                                        # one broken record must not stop the sweep
        if not isinstance(agent_record, dict):
            agent_record = {"agent": agent}
        ids = [value for value in active_ids(agent_record) if value != task_id]
        task["released_from"] = {"agent": agent, "phase": task.get("phase"), "state": task.get("state"),
                                 "reason": "waiting for a person's decision", "at": now()}
        task["agent"] = None
        task.pop("assignment_id", None)
        task.update({"phase": "docs", "state": "idle", "task_status": "ready",
                     "unassigned_at": now(), "updated_at": now()})
        agent_record["agent"] = agent
        agent_record["active_task_ids"] = ids
        current_task_id = current_task_for(agent_record, ids)
        if current_task_id is None:
            agent_record.pop("current_task_id", None)
        else:
            agent_record["current_task_id"] = current_task_id
        agent_record["updated_at"] = now()
        write_assignment_record(task_path, task)
        write_assignment_record(agent_path, agent_record)
        released.append({"task_id": task_id, "agent": agent, "lifecycle_status": task.get("lifecycle_status")})
    return released


def command_sweep(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    with assignment_lock(root):
        changed = sweep_stale(root, args.stale_after_seconds, args.heartbeat_interval_seconds, parse_time(args.now) if args.now else None)
        released = release_agents_waiting_for_human(root)
        drift = fix_agent_index_drift(root)
    print(json.dumps({"stale_tasks": changed, "released_for_human": released, "agent_index_fixed": drift},
                     ensure_ascii=False, indent=2))
    return 0


def command_context(args: argparse.Namespace) -> int:
    from .context import resolve_context

    result = resolve_context(Path(args.context_file).expanduser().resolve(), args.project, args.task_file)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def command_workspace_inspect(args: argparse.Namespace) -> int:
    from .workspace_inspect import inspect_workspace

    workspace = Path(args.workspace).expanduser().resolve()
    result = inspect_workspace(
        workspace,
        args.docs_dir,
        state_root(workspace, args.state_root),
        args.max_files,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def command_summary(args: argparse.Namespace) -> int:
    from .workflow_summary import render_workflow_summary

    workspace = Path(args.workspace).expanduser().resolve()
    result = render_workflow_summary(state_root(workspace, args.state_root), args.plan_id)
    if args.output:
        output = (workspace / args.output).resolve()
        if workspace not in output.parents or any(part.startswith(".") for part in output.relative_to(workspace).parts):
            raise ValueError("summary output must be a visible workspace-relative path")
        if output.exists() and not args.force:
            raise ValueError(f"summary output already exists: {output} (use --force to replace)")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(result["markdown"], encoding="utf-8")
        result["output"] = str(output)
    if args.markdown:
        print(result["markdown"])
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _workflow_stage(plan: dict[str, Any], tasks: list[dict[str, Any]]) -> tuple[str, str]:
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    if plan.get("ai_review") is not None and not isinstance(plan.get("ai_review"), dict):
        raise ValueError("plan has malformed ai_review")
    if plan.get("status") != "approved":
        if review.get("status") == "approved":
            return "plan_human_review", "docs PRをmerge後にplan approve"
        if review.get("status") == "needs_human":
            if review.get("cross_review_status") == "reviewed":
                return "plan_human_review", "blockingなしCOMMENTを確認後、planを人が承認"
            return "plan_human_review", "review停止理由を人が確認"
        if any(task.get("phase") == "docs_human_review" for task in tasks):
            return "plan_human_review", "docs PRを確認・merge"
        return ("plan_review", "review結果を待つ") if review.get("status") in {"pending", "changes_requested"} else ("plan_draft", "plan/task草案を完成させる")
    if any(task.get("phase") == "done" or task.get("task_status") == "done" for task in tasks):
        if all(task.get("phase") == "done" or task.get("task_status") == "done" for task in tasks):
            return "done", "次のworkflowへ"
    if any(task.get("phase") == "code_human_review" for task in tasks):
        return "code_human_review", "PRを確認・merge"
    if any(task.get("phase") == "code_review" or task.get("task_status") == "ready_for_review" for task in tasks):
        return "implementation_review", "review結果を待つ"
    if any(task.get("state") == "busy" or task.get("task_status") == "in_progress" for task in tasks):
        return "implementation", "agentのPRを待つ"
    return "implementation_assign", "空きagentへassign"


def _write_workflow_file(path: Path, content: str, force: bool) -> bool:
    if path.is_symlink():
        raise ValueError(f"workflow artifact refuses symlink: {path.name}")
    if path.exists() and not force:
        return False
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)
    return True


def command_workflow_artifacts(args: argparse.Namespace) -> int:
    """Materialize canonical workflow state into the target docs folder."""
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    plan_id = safe_id(args.plan_id, "plan_id")
    plan = read_object(plan_path(root, plan_id), "plan")
    requirement_id = safe_id(str(plan.get("requirement_id") or ""), "requirement_id")
    requirement = read_object(requirement_path(root, requirement_id), "requirement")
    task_ids = plan.get("task_ids") if isinstance(plan.get("task_ids"), list) else []
    tasks = [read_object(path_for(root, "tasks", safe_id(str(task_id), "task_id")), "task") for task_id in task_ids]
    target = expand_path(args.target_workspace, workspace) if args.target_workspace else None
    if target is None:
        repo_dirs = [expand_path(task["repo_dir"], workspace) for task in tasks if isinstance(task.get("repo_dir"), str) and task.get("repo_dir")]
        unique = sorted({str(path) for path in repo_dirs})
        if len(unique) > 1:
            raise ValueError("multiple task repositories require --target-workspace")
        target = Path(unique[0]) if unique else workspace
    if not target.is_dir() or (workspace not in target.parents and target != workspace):
        raise ValueError("target workspace must be an existing directory inside workspace")
    check_path(target, workspace)
    artifact_dir = target / "docs" / "workflows" / plan_id
    for component in (target / "docs", target / "docs" / "workflows", artifact_dir, artifact_dir / "review"):
        if component.exists() and component.is_symlink():
            raise ValueError(f"workflow artifact path must not be a symlink: {component}")
    if target not in artifact_dir.resolve().parents:
        raise ValueError("workflow artifact directory escapes target workspace")
    artifact_dir.mkdir(parents=True, exist_ok=True)
    from .workflow_summary import render_workflow_summary
    (artifact_dir / "review").mkdir(exist_ok=True)
    summary = render_workflow_summary(root, plan_id)["markdown"]
    plan_md = "\n".join([
        f"# Plan: {plan.get('title') or plan_id}", "",
        f"- plan_id: `{plan_id}`", f"- requirement_id: `{requirement_id}`",
        f"- status: `{plan.get('status', 'unknown')}`", f"- review: `{plan.get('ai_review', {}).get('status', 'not_started') if isinstance(plan.get('ai_review'), dict) else ('not_started' if plan.get('ai_review') is None else 'invalid')}`",
        "", "## 目的", "", str(plan.get("requirement") or requirement.get("desired_outcome") or "未記載"), "",
        "## 完了条件", "", "\n".join(f"- {item}" for item in plan.get("acceptance_criteria", []) or ["未記載"]), "",
    ])
    def dependency_text(task: dict[str, Any]) -> str:
        values = task.get("depends_on")
        if not isinstance(values, list):
            return "なし"
        return ", ".join(str(item) for item in values if item) or "なし"
    task_md = "\n".join(["# Task plan", "", *[
        f"## {task.get('task_id')}\n\n- summary: {task.get('summary') or '未記載'}\n- goal: {task.get('goal') or '未記載'}\n- next_action: {task.get('next_action') or '未記載'}\n- depends_on: {dependency_text(task)}\n- status: {task.get('phase', 'unknown')} / {task.get('state', 'unknown')} / {task.get('task_status', 'unknown')}"
        for task in tasks], ""])
    criteria = plan.get("acceptance_criteria") or requirement.get("acceptance_criteria") or []
    def matrix_cell(value: object) -> str:
        return " ".join(str(value or "").replace("|", "\\|").splitlines())
    matrix = "# Verification matrix\n\n| ID | Acceptance criterion | Test ID | Fixture | Expected result | Evidence path | Owner | Release gate |\n|---|---|---|---|---|---|---|---|\n" + "\n".join(
        f"| AC-{index:02d} | {matrix_cell(item)} | TBD | TBD | TBD | TBD | TBD | TBD |" for index, item in enumerate(criteria, 1)
    ) + "\n"
    stage, next_action = _workflow_stage(plan, tasks)
    owner = next((task.get("agent") for task in tasks if task.get("agent")), None)
    existing_manifest = {}
    manifest_path = artifact_dir / "workflow.json"
    if manifest_path.is_file() and not manifest_path.is_symlink():
        try:
            existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            if not args.force:
                raise ValueError("existing workflow.json is invalid; use --force to replace")
            existing_manifest = {}
        if not isinstance(existing_manifest, dict):
            if not args.force:
                raise ValueError("existing workflow.json must contain an object; use --force to replace")
            existing_manifest = {}
    default_artifacts = {"summary": "summary.md", "plan": "plan.md", "task_plan": "task-plan.md", "verification_matrix": "verification-matrix.md", "reviews": []}
    prior_artifacts = existing_manifest.get("artifacts") if isinstance(existing_manifest.get("artifacts"), dict) else {}
    artifacts = {**prior_artifacts, **default_artifacts}
    manifest = {
        "workflow_id": plan_id, "requirement_id": requirement_id, "plan_id": plan_id,
        "stage": stage, "owner": owner,
        "artifacts": artifacts,
        "docs_pr": existing_manifest.get("docs_pr"), "implementation_tasks": [task.get("task_id") for task in tasks],
        "next_action": next_action,
        # S4: who moves this stage next and how long it may wait
        **{key: value for key, value in stage_actor(stage).items() if key != "label"},
        "human_gate": "plan approve",
    }
    review_dir = artifact_dir / "review"
    manifest["artifacts"]["reviews"] = sorted(f"review/{path.name}" for path in review_dir.glob("*.md") if not path.is_symlink())
    for name, content in (("summary.md", summary), ("plan.md", plan_md), ("task-plan.md", task_md), ("verification-matrix.md", matrix)):
        path = artifact_dir / name
        _write_workflow_file(path, content, args.force)
    if manifest_path.is_symlink():
        raise ValueError("workflow.json must not be a symlink")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest_path.chmod(0o600)
    print(json.dumps({"workflow_id": plan_id, "target": str(artifact_dir), "stage": stage}, ensure_ascii=False, indent=2))
    return 0


def workflow_docs_manifest_path(workspace: Path, repo_dir: str, plan_id: str) -> Path:
    target = expand_path(repo_dir, workspace)
    if target == workspace or workspace not in target.parents:
        raise ValueError("workflow docs repository must stay inside workspace")
    check_path(target, workspace)
    docs_worktree = target.parent / f"{target.name}-workflow-{plan_id}"
    candidates = [
        docs_worktree / "docs" / "workflows" / plan_id / "workflow.json",
        target / "docs" / "workflows" / plan_id / "workflow.json",
    ]
    for manifest_path in candidates:
        if manifest_path.is_file() and not manifest_path.is_symlink():
            return manifest_path
    return candidates[0]


def comment_review_counts_as_approved(workspace: Path, root: Path, plan: dict[str, Any], review: dict[str, Any]) -> bool:
    """A non-blocking COMMENT review stands in for approval only under automatic plan approval."""
    if (root / "automation.disabled").exists():
        return False
    if not load_workspace_workflow_config(workspace).get("auto_plan_to_assign"):
        return False
    if workflow_plan_auto_risk(root, plan) not in {"low", "medium"}:
        return False
    # A docs PR merged before its reviews finished stays a human decision.
    if review.get("pr_state") != "OPEN":
        return False
    reports = review.get("reviews")
    expected = review.get("expected_reviewers")
    if (not isinstance(reports, dict) or not reports or review.get("missing_reviewers")
            or not isinstance(expected, list) or not expected or set(expected) - set(reports)):
        return False
    # Same rules as cross-review's report_has_blocking_findings, plus: only known verdicts.
    for report in reports.values():
        if not isinstance(report, dict):
            return False
        severity = report.get("sev") if isinstance(report.get("sev"), dict) else {}
        if (report.get("verdict") not in {"APPROVE", "COMMENT"} or report.get("tests_failed") or report.get("secrets")
                or severity.get("高", 0) or (report.get("verdict") != "APPROVE" and severity.get("中", 0))):
            return False
    return True


def command_workflow_review_sync(args: argparse.Namespace) -> int:
    """Import cross-review results for the workflow docs PR's current head."""
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    plan_id = safe_id(args.plan_id, "plan_id")
    with assignment_lock(root):
        plan_path_value = plan_path(root, plan_id)
        plan = read_object(plan_path_value, "plan")
        if plan.get("status") != "draft" or plan.get("workflow_contract") != "v1":
            raise ValueError("workflow review sync requires a draft plan with workflow_contract=v1")
        repo = plan.get("repo")
        repo_dir = plan.get("repo_dir")
        manifest = None
        if isinstance(repo_dir, str) and repo_dir:
            manifest_path = workflow_docs_manifest_path(workspace, repo_dir, plan_id)
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass
        docs_pr = manifest.get("docs_pr") if isinstance(manifest, dict) else None
        if not isinstance(repo, str) or "/" not in repo or not isinstance(docs_pr, dict) or not isinstance(docs_pr.get("number"), int):
            raise ValueError(f"plan {plan_id} needs a unique repo/repo_dir and workflow docs PR before review sync")
    try:
        completed = subprocess.run(
            ["bash", str(ROOT / "cross-review" / "status.sh"), repo, str(docs_pr["number"]), "--json"],
            capture_output=True, text=True, timeout=25, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"cross-review status lookup failed: {type(exc).__name__}") from exc
    if completed.returncode != 0:
        raise ValueError(completed.stderr.strip() or "cross-review status lookup failed")
    try:
        review = json.loads(completed.stdout)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("cross-review status returned invalid JSON") from exc
    if not isinstance(review, dict) or review.get("github_repo") != repo or review.get("number") != docs_pr["number"]:
        raise ValueError("cross-review status does not match the workflow docs PR")
    head = review.get("head_sha")
    cross_review_status = review.get("status")
    if (not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)
            or cross_review_status not in PLAN_REVIEW_STATUSES):
        raise ValueError("cross-review status is missing a valid head or review state")
    status = cross_review_status
    human_review_reason = None
    if cross_review_status == "reviewed":
        # S3 (2026-12-30): with automatic plan approval on, a low/medium-risk plan whose reviews are all
        # APPROVE/COMMENT without blocking findings counts as approved. Otherwise a person decides.
        if comment_review_counts_as_approved(workspace, root, plan, review):
            status = "approved"
        else:
            status = "needs_human"
            human_review_reason = "cross-review completed with non-blocking COMMENT; human plan approval is required"
    findings = []
    for provider, result in sorted((review.get("reviews") or {}).items()):
        if isinstance(result, dict):
            findings.append(json.dumps({
                "provider": provider, "verdict": result.get("verdict"),
                "severity_counts": result.get("sev", {}),
                "tests_failed": bool(result.get("tests_failed")), "secrets": bool(result.get("secrets")),
                "report": result.get("report"),
            }, ensure_ascii=False, sort_keys=True))
    reason = human_review_reason or review.get("reason")
    if status == "needs_human" and reason:
        findings.append(str(reason))
    with assignment_lock(root):
        plan = read_object(plan_path_value, "plan")
        previous = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
        automation = dict(plan.get("workflow_automation")) if isinstance(plan.get("workflow_automation"), dict) else {}
        blocked = automation.get("blocked") if isinstance(automation.get("blocked"), dict) else None
        plan_review_block = (blocked is not None and not blocked.get("no_docs_pr")
                             and is_plan_review_block(blocked))
        resolved_review_block = status == "approved" and plan_review_block
        if blocked and not plan_review_block and (
                blocked.get("no_docs_pr") or blocked.get("head_sha") is None or blocked.get("head_sha") == head):
            print(json.dumps({
                "plan_id": plan_id, "review": previous, "blocked": blocked, "unchanged": True,
            }, ensure_ascii=False, indent=2))
            return 0
        if blocked and (not plan_review_block or resolved_review_block or blocked.get("head_sha") != head):
            automation.pop("blocked", None)
        history = previous.get("history", [])
        if not isinstance(history, list):
            history = []
        previous_head = previous.get("reviewed_head")
        if previous_head and previous_head != head and previous.get("head_sha") != head:
            history = [*history, {key: value for key, value in previous.items() if key != "history"}]
        next_review = {
            **previous,
            "status": status,
            "cross_review_status": cross_review_status,
            "human_review_reason": human_review_reason,
            "critic_findings": findings if status in {"changes_requested", "needs_human"} else [],
            "verifier_findings": [],
            "head_sha": head,
            "reviewed_head": head if cross_review_status in {"approved", "reviewed", "changes_requested"} else previous_head,
            "expected_reviewers": review.get("expected_reviewers", []),
            "missing_reviewers": review.get("missing_reviewers", []),
            "pr_state": review.get("pr_state"),
            "history": history,
            "round": len(history) + 1,
            "updated_at": now(),
        }
        if status == "needs_human":
            blocked_reason = reason or "cross-review requires human attention"
            same_review_block = (plan_review_block and blocked.get("head_sha") == head
                                 and blocked.get("reason") == blocked_reason)
            automation["blocked"] = {
                "reason": blocked_reason,
                "source": "plan_review", "head_sha": head,
                "no_docs_pr": False, "retryable": False,
                "blocked_at": blocked.get("blocked_at") if same_review_block and blocked.get("blocked_at") else now(),
            }
        elif plan_review_block and status != "approved":
            missing = review.get("missing_reviewers") if isinstance(review.get("missing_reviewers"), list) else []
            pending_reason = (f"cross-review incomplete; missing reviewers: {', '.join(str(value) for value in missing)}"
                              if missing else f"cross-review status requires human follow-up: {cross_review_status}")
            automation["blocked"] = {
                **(blocked or {}), "reason": reason or pending_reason, "source": "plan_review",
                "head_sha": head, "no_docs_pr": False, "retryable": False,
                "blocked_at": (blocked or {}).get("blocked_at") or now(),
            }
        review_keys = (
            "status", "cross_review_status", "human_review_reason", "critic_findings", "verifier_findings",
            "head_sha", "reviewed_head", "round", "expected_reviewers", "missing_reviewers", "pr_state", "history",
        )
        review_unchanged = all(previous.get(key) == next_review.get(key) for key in review_keys)
        if not review_unchanged or automation != (plan.get("workflow_automation") or {}):
            plan["ai_review"] = next_review
            plan["workflow_automation"] = automation
            plan["updated_at"] = now()
            write_assignment_record(plan_path_value, plan)
        else:
            next_review = previous
    print(json.dumps({"plan_id": plan_id, "review": next_review}, ensure_ascii=False, indent=2))
    return 0


def is_plan_review_block(blocked: dict) -> bool:
    if "source" in blocked:
        return blocked["source"] == "plan_review"
    reason = str(blocked.get("reason") or "")
    # Compatibility for plan records written before block sources were saved.
    return (
        reason.startswith("cross-review ")
        or reason in {
            "docs PR merged before cross-review was fully approved",
            "docs PR is closed without merge",
        }
        or re.fullmatch(r"max_plan_review_rounds reached \(\d+\)", reason) is not None
    )


def mark_workflow_plan_needs_human(root: Path, path: Path, reason: str,
                                   head_sha: str | None = None, no_docs_pr: bool = False,
                                   retryable: bool = True, *, source: str | None = None) -> None:
    with assignment_lock(root):
        current = read_object(path, "plan")
        prior = current.get("ai_review") if isinstance(current.get("ai_review"), dict) else {}
        findings = prior.get("critic_findings", [])
        findings = [value for value in findings if isinstance(value, str)] if isinstance(findings, list) else []
        if reason not in findings:
            findings.append(reason)
        current["ai_review"] = {**prior, "status": "needs_human", "critic_findings": findings, "updated_at": now()}
        automation = current.get("workflow_automation") if isinstance(current.get("workflow_automation"), dict) else {}
        automation["blocked"] = {
            "reason": reason, "head_sha": head_sha, "no_docs_pr": no_docs_pr,
            "retryable": retryable,
            "blocked_at": (automation.get("blocked", {}).get("blocked_at")
                           if isinstance(automation.get("blocked"), dict)
                           and automation["blocked"].get("reason") == reason
                           and automation["blocked"].get("head_sha") == head_sha
                           else now()),
        }
        if source:
            automation["blocked"]["source"] = source
        current["workflow_automation"] = automation
        current["updated_at"] = now()
        write_assignment_record(path, current)


def clear_workflow_plan_block(root: Path, path: Path) -> bool:
    """Clear one plan's explicit stop marker after a safe retry condition."""
    with assignment_lock(root):
        current = read_object(path, "plan")
        automation = dict(current.get("workflow_automation")) if isinstance(current.get("workflow_automation"), dict) else {}
        if "blocked" not in automation:
            return False
        automation.pop("blocked", None)
        current["workflow_automation"] = automation
        current["updated_at"] = now()
        write_assignment_record(path, current)
        return True


def sync_workflow_task_reviews(workspace: Path, root: Path, task_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy current-head cross-review status onto active implementation tasks."""
    synced = []
    considered = 0
    for task in sorted(task_records, key=lambda item: str(item.get("updated_at") or ""), reverse=True):
        if task.get("task_status") == "done" or task.get("state") == "done":
            continue
        if task.get("phase") not in {"code_review", "code_human_review"} and task.get("task_status") != "ready_for_review":
            continue
        repo = task.get("repo")
        pr = task.get("pr")
        if not isinstance(repo, str) or "/" not in repo or not isinstance(pr, int):
            continue
        if considered >= 6:
            break
        considered += 1
        try:
            result = subprocess.run(
                ["bash", str(ROOT / "cross-review" / "status.sh"), repo, str(pr), "--json"],
                capture_output=True, text=True, timeout=25, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode != 0:
            continue
        try:
            payload = json.loads(result.stdout)
        except (ValueError, TypeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict) or payload.get("github_repo") != repo or payload.get("number") != pr:
            continue
        head = payload.get("head_sha")
        statuses = {"pending": "pending", "approved": "approved", "reviewed": "reviewed",
                    "changes_requested": "changes_requested", "needs_human": "needs_you"}
        status = statuses.get(payload.get("status"))
        if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head) or not status:
            continue
        reviewers = payload.get("reviews") if isinstance(payload.get("reviews"), dict) else {}
        summary = "; ".join(
            f"{provider}: {value.get('verdict', '?')}" for provider, value in sorted(reviewers.items())
            if isinstance(value, dict)
        )
        missing = payload.get("missing_reviewers") if isinstance(payload.get("missing_reviewers"), list) else []
        if missing:
            summary = f"{summary}; 待ち={','.join(str(value) for value in missing)}" if summary else f"待ち={','.join(str(value) for value in missing)}"
        if payload.get("reason"):
            summary = f"{summary}; {payload['reason']}" if summary else str(payload["reason"])
        current_review = task.get("review") if isinstance(task.get("review"), dict) else {}
        if current_review.get("head_sha") == head and current_review.get("status") == status and current_review.get("summary") == summary:
            continue
        task_path = path_for(root, "tasks", safe_id(str(task.get("task_id") or ""), "task_id"))
        with assignment_lock(root):
            current = read_object(task_path, "task")
            current["review"] = {
                "status": status, "summary": summary, "head_sha": head,
                "expected_reviewers": payload.get("expected_reviewers", []),
                "missing_reviewers": missing, "pr_state": payload.get("pr_state"),
                "updated_at": now(),
            }
            current["updated_at"] = now()
            write_assignment_record(task_path, current)
        synced.append({"task_id": task.get("task_id"), "status": status, "head_sha": head})
    return synced


def command_workflow_pipeline_advance(args: argparse.Namespace) -> int:
    """Create/update workflow docs PRs and import their cross-review state."""
    workspace = Path(args.workspace).expanduser().resolve()
    root = state_root(workspace, args.state_root)
    config = load_workspace_workflow_config(workspace)
    max_review_rounds = config["max_plan_review_rounds"]
    if args.retry and not args.plan_id:
        raise ValueError("--retry requires --plan-id")
    if args.retry:
        retry_plan_id = safe_id(args.plan_id, "plan_id")
        retry_plan = read_json(plan_path(root, retry_plan_id))
        if (not isinstance(retry_plan, dict) or retry_plan.get("plan_id") != retry_plan_id
                or retry_plan.get("status") != "draft" or retry_plan.get("workflow_contract") != "v1"):
            raise ValueError(f"--retry target must be an existing draft workflow plan: {retry_plan_id}")
        retry_block = (retry_plan.get("workflow_automation", {}).get("blocked")
                       if isinstance(retry_plan.get("workflow_automation"), dict) else None)
        if isinstance(retry_block, dict) and retry_block.get("retryable") is False:
            raise ValueError(f"plan {retry_plan_id} is blocked for a human decision and cannot be retried automatically")
    plans_dir = root / "plans"
    task_records = []
    for task_path in sorted((root / "tasks").glob("*.json")):
        try:
            task_records.append(read_object(task_path, "task"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
    results = close_plan_work_of_approved_plans(root, task_records) if not args.plan_id else []
    if not args.plan_id:
        results += shelve_long_waits(root, config["human_wait_shelve_days"])
        results += publish_shelved_records(root)
    for path in sorted(plans_dir.glob("*.json")) if plans_dir.is_dir() else []:
        try:
            plan = read_object(path, "plan")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if plan.get("status") != "draft" or plan.get("workflow_contract") != "v1":
            continue
        plan_id = safe_id(str(plan.get("plan_id") or path.stem), "plan_id")
        if args.plan_id and args.plan_id != plan_id:
            continue
        merged = approve_plan_merged_by_human(workspace, root, path, plan_id, retry=bool(getattr(args, "retry", False)))
        if merged is not None:
            results.append(merged)
            continue
        plan_tasks = [task for task in task_records if task.get("plan_id") == plan_id]
        plan_work = [task for task in plan_tasks if task.get("plan_work") is True]
        draft_done = max((task for task in plan_work
                          if str(task.get("task_id") or "").startswith("plan-work-draft-")
                          and (task.get("state") == "done" or task.get("task_status") == "done")),
                         key=lambda task: str(task.get("completed_at") or task.get("updated_at") or ""), default=None)
        review_done = max((task for task in plan_work
                           if str(task.get("task_id") or "").startswith("plan-work-review-")
                           and (task.get("state") == "done" or task.get("task_status") == "done")),
                          key=lambda task: str(task.get("completed_at") or task.get("updated_at") or ""), default=None)
        repo_dir = plan.get("repo_dir")
        repo = plan.get("repo")
        try:
            manifest_path = workflow_docs_manifest_path(workspace, repo_dir, plan_id) if isinstance(repo_dir, str) and repo_dir else None
        except (OSError, ValueError) as exc:
            reason = str(exc)
            mark_workflow_plan_needs_human(root, path, reason, no_docs_pr=True)
            results.append({"plan_id": plan_id, "state": "needs_human", "reason": reason})
            continue
        manifest = {}
        if manifest_path and manifest_path.is_file() and not manifest_path.is_symlink():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                manifest = {}
        docs_pr = manifest.get("docs_pr") if isinstance(manifest, dict) else None
        review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
        automation = dict(plan.get("workflow_automation")) if isinstance(plan.get("workflow_automation"), dict) else {}
        blocked = automation.get("blocked") if isinstance(automation.get("blocked"), dict) else None
        review_history = review.get("history", [])
        if not isinstance(review_history, list):
            reason = "plan review history is malformed"
            mark_workflow_plan_needs_human(root, path, reason, head_sha=review.get("head_sha"), retryable=False)
            results.append({"plan_id": plan_id, "state": "needs_human", "reason": reason})
            continue
        review_round = len(review_history) + 1 if review.get("status") in {"pending", "approved", "changes_requested", "needs_human"} else 0
        if review.get("status") == "changes_requested" and review_round >= max_review_rounds:
            reason = f"max_plan_review_rounds reached ({max_review_rounds})"
            mark_workflow_plan_needs_human(root, path, reason,
                                           head_sha=review.get("reviewed_head") or review.get("head_sha"),
                                           source="plan_review")
            results.append({"plan_id": plan_id, "state": "needs_human", "reason": reason})
            continue
        if blocked and args.retry:
            clear_workflow_plan_block(root, path)
            automation.pop("blocked", None)
            blocked = None
        if blocked and blocked.get("no_docs_pr") and not docs_pr:
            results.append({"plan_id": plan_id, "state": "needs_human", "reason": blocked.get("reason")})
            continue
        if blocked and blocked.get("no_docs_pr") and docs_pr:
            clear_workflow_plan_block(root, path)
            automation.pop("blocked", None)
        refresh_review_task = (
            docs_pr and review.get("status") == "changes_requested" and review_done
            and automation.get("processed_review_task") != review_done.get("task_id")
        )
        create_docs_pr = not docs_pr and draft_done is not None
        if create_docs_pr or refresh_review_task:
            task = review_done if refresh_review_task else draft_done
            if create_docs_pr and not plan.get("task_ids"):
                reason = "plan-work draft completed without creating implementation tasks"
                mark_workflow_plan_needs_human(root, path, reason, no_docs_pr=True)
                results.append({"plan_id": plan_id, "state": "needs_human", "reason": reason})
                continue
            if not isinstance(repo, str) or "/" not in repo or not isinstance(repo_dir, str) or not repo_dir:
                reason = plan.get("workflow_target", {}).get("reason") if isinstance(plan.get("workflow_target"), dict) else "target repository is missing or ambiguous"
                mark_workflow_plan_needs_human(root, path, str(reason), no_docs_pr=not bool(docs_pr))
                results.append({"plan_id": plan_id, "state": "needs_human", "reason": str(reason)})
                continue
            target = Path(repo_dir).expanduser().resolve()
            if workspace not in target.parents or not target.is_dir():
                reason = "target repository is outside workspace or missing"
                mark_workflow_plan_needs_human(root, path, reason, no_docs_pr=not bool(docs_pr))
                results.append({"plan_id": plan_id, "state": "needs_human", "reason": reason})
                continue
            actor = task.get("agent") if isinstance(task, dict) else None
            if actor not in NAMES:
                reason = "plan-work task has no cross-review provider identity"
                mark_workflow_plan_needs_human(root, path, reason, no_docs_pr=not bool(docs_pr))
                results.append({"plan_id": plan_id, "state": "needs_human", "reason": reason})
                continue
            command = [
                str(ROOT / "bin" / "agent-workflow-docs-pr"), "--workspace", str(workspace),
                "--state-root", str(root), "--target-repo", str(target), "--plan-id", plan_id, "--force",
            ]
            env = dict(os.environ, CROSS_REVIEW_AGENT=actor, AGENT_WORKFLOW_PROVIDER=actor)
            try:
                completed = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False, env=env)
            except (OSError, subprocess.TimeoutExpired) as exc:
                completed = None
                failure = type(exc).__name__
            else:
                failure = "docs PR creation failed" if completed.returncode != 0 else ""
                if completed.returncode != 0:
                    detail = " ".join(line.strip() for line in (completed.stderr or completed.stdout).splitlines() if line.strip())[:800]
                    if detail and not SECRET_VALUE.search(detail):
                        failure = f"{failure}: {detail}"
            if completed is None or completed.returncode != 0:
                mark_workflow_plan_needs_human(root, path, failure, no_docs_pr=not bool(docs_pr))
                results.append({"plan_id": plan_id, "state": "needs_human", "reason": failure})
                continue
            if refresh_review_task:
                with assignment_lock(root):
                    current = read_object(path, "plan")
                    current["workflow_automation"] = {
                        **(current.get("workflow_automation") if isinstance(current.get("workflow_automation"), dict) else {}),
                        "processed_review_task": review_done.get("task_id"), "updated_at": now(),
                    }
                    write_assignment_record(path, current)
        if docs_pr:
            sync = subprocess.run(
                [str(ROOT / "bin" / "agent-status"), "workflow-review-sync", "--workspace", str(workspace),
                 "--state-root", str(root), "--plan-id", plan_id],
                capture_output=True, text=True, timeout=35, check=False,
            )
            if sync.returncode != 0:
                results.append({"plan_id": plan_id, "state": "pending", "reason": "cross-review result is not available yet"})
                continue
            try:
                sync_result = json.loads(sync.stdout)
            except (ValueError, TypeError, json.JSONDecodeError):
                results.append({"plan_id": plan_id, "state": "pending", "reason": "cross-review sync returned invalid data"})
                continue
            synced_review = sync_result.get("review", {}) if isinstance(sync_result, dict) else {}
            if refresh_review_task and synced_review.get("head_sha") == review.get("reviewed_head"):
                reason = "plan-work review ended without updating workflow artifacts; inspect its result before retrying"
                mark_workflow_plan_needs_human(root, path, reason, head_sha=review.get("reviewed_head") or synced_review.get("head_sha"))
                results.append({"plan_id": plan_id, "state": "needs_human", "reason": reason})
                continue
            synced_status = synced_review.get("status", "pending")
            synced_history = synced_review.get("history", [])
            if not isinstance(synced_history, list):
                reason = "plan review history is malformed"
                mark_workflow_plan_needs_human(root, path, reason, head_sha=synced_review.get("head_sha"), retryable=False)
                results.append({"plan_id": plan_id, "state": "needs_human", "reason": reason})
                continue
            synced_round = len(synced_history) + 1
            if synced_status == "changes_requested" and synced_round >= max_review_rounds:
                reason = f"max_plan_review_rounds reached ({max_review_rounds})"
                mark_workflow_plan_needs_human(root, path, reason,
                                               head_sha=synced_review.get("reviewed_head") or synced_review.get("head_sha"),
                                               source="plan_review")
                results.append({"plan_id": plan_id, "state": "needs_human", "reason": reason})
                continue
            if config["auto_plan_to_assign"] and synced_status == "approved":
                results.append(auto_approve_and_assign_plan(workspace, root, path, plan_id))
            else:
                results.append({"plan_id": plan_id, "state": synced_status})
    task_reviews = sync_workflow_task_reviews(workspace, root, task_records)
    print(json.dumps({"task_reviews": task_reviews, "workflows": results}, ensure_ascii=False, indent=2))
    return 0


def close_plan_work_of_approved_plans(root: Path, task_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A plan's draft/review work that nobody took is pointless once the plan is approved: the bot ends it."""
    approved = set()
    for path in sorted((root / "plans").glob("*.json")) if (root / "plans").is_dir() else []:
        try:
            plan = read_object(path, "plan")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if plan.get("status") == "approved" and isinstance(plan.get("plan_id"), str):
            approved.add(plan["plan_id"])

    def closable(task: dict[str, Any]) -> bool:
        # Untaken (no agent, not started) or abandoned (its agent went stale): never finished or running work.
        untaken = not task.get("agent") and task.get("state") in {None, "idle"}
        return (task.get("plan_work") is True and isinstance(task.get("plan_id"), str)
                and task["plan_id"] in approved and task.get("task_status") != "done"
                and ((untaken and task.get("task_status") in {None, "planned", "ready"})
                     or task.get("state") == "stale"))           # stale keeps in_progress from sweep

    closed = []
    for task in task_records:
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not SAFE_ID.fullmatch(task_id) or not closable(task):
            continue
        path = path_for(root, "tasks", task_id)
        with assignment_lock(root):
            try:
                current = read_object(path, "task")
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue                                    # gone or broken meanwhile: skip, keep the pass going
            if not closable(current):
                continue                                    # taken or finished meanwhile: leave it
            agent = current.get("agent")
            current["previous_state"] = {key: current.get(key) for key in ("phase", "state", "task_status", "agent")}
            if isinstance(agent, str) and SAFE_ID.fullmatch(agent):   # stale: free the agent too
                agent_path = path_for(root, "agents", agent)
                try:
                    agent_record = read_json(agent_path)
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    agent_record = None                     # broken agent record: still close the task
                if isinstance(agent_record, dict):
                    ids = [value for value in active_ids(agent_record) if value != task_id]
                    agent_record["active_task_ids"] = ids
                    current_task_id = current_task_for(agent_record, ids)
                    if current_task_id is None:
                        agent_record.pop("current_task_id", None)
                    else:
                        agent_record["current_task_id"] = current_task_id
                    agent_record["updated_at"] = now()
                    write_assignment_record(agent_path, agent_record)
                current["agent"] = None
            current.update({"phase": "done", "state": "done", "task_status": "done", "lifecycle_status": "cancelled",
                            "next_action": "計画はもう承認済みのため、この計画作業は不要。bot が終了", "updated_at": now()})
            write_assignment_record(path, current)
        record_pipeline_event(root, {"actor": "orchestrator", "stage": "done", "action": "plan_work_closed",
                                     "status": "cancelled", "plan_id": current.get("plan_id"), "task_id": task_id,
                                     "reason": "plan already approved", "source": "workflow_pipeline_advance"})
        closed.append({"task_id": task_id, "state": "cancelled", "reason": "plan already approved"})
    return closed


SHELVE_INTERVIEW_STATES = {"awaiting_answer", "awaiting_confirmation"}


def shelve_long_waits(root: Path, days: int, at: datetime | None = None) -> list[dict[str, Any]]:
    """Items that waited `days` for a person are shelved: off あなたの番, nothing deleted, o key resumes them.

    A task waiting for a decision and an interview waiting for an answer get `shelved` (kept only while the
    record is unchanged, so an answer unshelves it). A plan's "merged with findings" notice is acknowledged
    by the bot. Each one is written to <state root>/shelved/<YYYY-MM>.md so a person can check what happened.
    `updated_at` is not touched: it still says when the person was last asked.
    """
    from .monitor_data import merged_with_findings
    from .task_lifecycle import shelved_now
    if days <= 0:
        return []
    current = at or datetime.now(timezone.utc)

    def waited(record: dict[str, Any]) -> bool:
        try:
            return (current - parse_time(str(record.get("updated_at") or ""))).total_seconds() >= days * 86400
        except (TypeError, ValueError):
            return False

    targets: list[tuple[str, Path]] = []
    for kind, folder in (("task", "tasks"), ("plan", "plans"), ("interview", "orchestrator/runs")):
        directory = root / folder
        if directory.is_dir() and not directory.is_symlink():
            targets += [(kind, path) for path in sorted(directory.glob("*.json")) if not path.is_symlink()]
    shelved = []
    for kind, path in targets:
        with assignment_lock(root):
            try:
                record = read_object(path, kind)
            except (OSError, ValueError, TypeError, UnicodeError, json.JSONDecodeError):
                continue
            if kind == "task":
                due = task_waits_for_decision(record) and not shelved_now(record)
                what = f"判断待ちの task {path.stem}（{record.get('summary') or ''}）"
            elif kind == "interview":
                due = record.get("state") in SHELVE_INTERVIEW_STATES and not shelved_now(record)
                what = f"interview {path.stem}（{'回答待ち' if record.get('state') == 'awaiting_answer' else '要件の確認待ち'}）"
            else:
                due = record.get("status") == "approved" and merged_with_findings(record)
                what = f"計画 {path.stem} の「指摘ありでマージ」の確認"
            if not due or not waited(record):
                continue
            note = f"{days} 日、人の答えがなかったため bot が棚上げ"
            if kind == "plan":
                review = record["ai_review"]
                review["findings_acknowledged_at"] = now()
                review["findings_acknowledged_by"] = f"bot（{days} 日確認なし）"
                how = "指摘の知らせを bot が確認済みにした（指摘は findings_at_merge に残る）"
            else:
                record["shelved"] = {"at": now(), "since": record.get("updated_at"), "reason": note}
                how = "あなたの番から外した。monitor の o キーで答えれば再開する"
            atomic_write(path, record)                     # updated_at stays: when the person was last asked
        entry = {"kind": kind, "id": path.stem, "what": what, "how": how, "since": record.get("updated_at"),
                 "plan_id": path.stem if kind == "plan" else record.get("plan_id") if kind == "task" else None}
        append_shelved_record(root, entry)
        record_pipeline_event(root, {"actor": "orchestrator", "stage": kind, "action": "shelved", "status": "shelved",
                                     "source": "human_wait_shelve", "reason": note,
                                     **({"task_id": path.stem} if kind == "task" else
                                        {"plan_id": path.stem} if kind == "plan" else {})})
        shelved.append(entry)
    return shelved


def _append_private(path: Path, text: str) -> bool:
    """Append to a state file without following links (mode 0600, folder 0700)."""
    if path.parent.is_symlink() or path.is_symlink():
        return False
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _outbox_lock(path.parent):                         # the outbox rewrite takes the same lock
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as stream:
            stream.write(text)
    return True


@contextmanager
def _outbox_lock(folder: Path):
    fd = os.open(folder / ".lock", os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def shelved_row(entry: dict[str, Any], stamp: str) -> str:
    cells = [stamp, entry["what"], str(entry.get("since") or ""), entry["how"]]
    return "| " + " | ".join(cell.replace("|", "/").replace("\n", " ").replace("\t", " ") for cell in cells) + " |"


def append_shelved_record(root: Path, entry: dict[str, Any]) -> Path:
    """One readable line per shelved item, by month, for the person to check later.

    Items of a plan are also queued (shelved/outbox.jsonl) for a docs PR in the plan's repository.
    """
    stamp = now()
    path = root / "shelved" / f"{stamp[:7]}.md"
    header = "" if path.exists() else (
        f"# bot が棚上げしたもの（{stamp[:7]}）\n\n"
        "人の答えを待ったまま期限（workflow.yaml の human_wait_shelve_days）を過ぎたもの。"
        "消してはいない。monitor の o キーで答えれば再開する。\n\n"
        "| 日時 (UTC) | 何が | 最後に人へ聞いた日時 | どうしたか |\n|---|---|---|---|\n")
    _append_private(path, header + shelved_row(entry, stamp) + "\n")
    if isinstance(entry.get("plan_id"), str) and SAFE_ID.fullmatch(entry["plan_id"]):
        _append_private(root / "shelved" / "outbox.jsonl",
                        json.dumps({"plan_id": entry["plan_id"], "row": shelved_row(entry, stamp)}, ensure_ascii=False) + "\n")
    return path


def publish_shelved_records(root: Path, runner: Any = subprocess.run, budget: float = 150.0) -> list[dict[str, Any]]:
    """Send queued shelve records to docs/workflows/<plan_id>/shelved.md, one daily docs PR per repository.

    A line leaves the outbox only after its repository's PR step succeeded. Lines whose plan or repository
    cannot be found yet, or whose PR step failed, stay and are retried an hour later (the script skips rows
    already written, so a retry does not duplicate them).
    """
    import time
    outbox = root / "shelved" / "outbox.jsonl"
    if outbox.is_symlink() or not outbox.is_file():
        return []
    lines = outbox.read_text(encoding="utf-8", errors="replace").splitlines()
    current = now()
    later = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(microsecond=0).isoformat()
    done: set[str] = set()
    retry: dict[str, str] = {}
    by_repo: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = {}
    for line in lines:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            done.add(line)                                   # unreadable: drop (the monthly record has it)
            continue
        if not isinstance(item, dict) or str(item.get("retry_after") or "") > current:
            continue
        try:
            plan_id = safe_id(item["plan_id"], "plan_id")
            plan = read_object(plan_path(root, plan_id), "plan")
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            plan = {}
        repo_dir = plan.get("repo_dir")
        if not isinstance(repo_dir, str) or not Path(repo_dir).is_dir():
            retry[line] = "plan or repo_dir not found"
            continue
        base = os.environ.get("AGENT_WORKFLOW_BASE_BRANCH") or "main"
        for task_file in sorted((root / "tasks").glob("*.json")):
            try:
                task = json.loads(task_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(task, dict) and task.get("plan_id") == plan_id and isinstance(task.get("base_branch"), str):
                base = task["base_branch"]
                break
        by_repo.setdefault((repo_dir, base), []).append((line, item))
    sent = []
    started = time.monotonic()
    for (repo_dir, base), items in by_repo.items():
        left = budget - (time.monotonic() - started)
        if left < 20:
            break                                           # the rest stay for the next tick
        try:
            result = runner([str(ROOT / "bin" / "agent-workflow-record-pr"), "--repo-dir", repo_dir, "--base-branch", base],
                            input="".join(f"{item['plan_id']}\t{item['row']}\n" for _line, item in items),
                            text=True, capture_output=True, timeout=left, check=False)
            ok, error = result.returncode == 0, (result.stderr or "")[-300:]
        except (OSError, subprocess.SubprocessError) as exc:
            ok, error = False, str(exc)[-300:]
        for line, _item in items:
            if ok:
                done.add(line)
            else:
                retry[line] = error
        if ok:
            sent.append({"repo_dir": repo_dir, "records": len(items)})
    if done or retry:
        # Under the lock appends take: read the current file, write a temp file, replace (atomic).
        with _outbox_lock(outbox.parent):
            out = []
            for line in outbox.read_text(encoding="utf-8", errors="replace").splitlines():
                if line in done:
                    continue
                if line in retry:
                    item = json.loads(line)
                    line = json.dumps({"plan_id": item.get("plan_id"), "row": item.get("row"),
                                       "retry_after": later, "error": retry[line]}, ensure_ascii=False)
                out.append(line)
            tmp = outbox.with_name("outbox.jsonl.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write("".join(l + "\n" for l in out))
            os.replace(tmp, outbox)
    return sent

def approve_plan_merged_by_human(workspace: Path, root: Path, plan_path_value: Path,
                                 plan_id: str, retry: bool = False) -> dict[str, Any] | None:
    """A person merged the plan's docs PR: that merge is the human approval (2026-12-30).

    The bot then runs plan approve so the tasks are assigned, instead of leaving the plan draft
    waiting for a second human command. Review findings at merge time are kept for the record.
    """
    plan = read_object(plan_path_value, "plan")
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    if plan.get("status") != "draft" or review.get("pr_state") != "MERGED":
        return None
    with assignment_lock(root):
        plan = read_object(plan_path_value, "plan")
        review = dict(plan.get("ai_review")) if isinstance(plan.get("ai_review"), dict) else {}
        if plan.get("status") != "draft" or review.get("pr_state") != "MERGED":
            return None
        automation = dict(plan.get("workflow_automation")) if isinstance(plan.get("workflow_automation"), dict) else {}
        blocked = automation.get("blocked") if isinstance(automation.get("blocked"), dict) else {}
        if blocked.get("source") == "docs_pr_merge" and not retry:
            # A failed approval waits for a person (fix the cause, then --retry); do not retry every tick.
            return {"plan_id": plan_id, "state": "needs_human", "reason": blocked.get("reason")}
        # Keep what the review said at the first merge-approval attempt; later attempts never overwrite it.
        review.setdefault("status_at_merge", review.get("status"))
        kept = review.setdefault("findings_at_merge", {})
        for key in ("critic_findings", "verifier_findings"):
            if review.get(key):
                kept.setdefault(key, review[key])
            review[key] = []
        if not kept:
            review.pop("findings_at_merge")
        review["status"] = "approved"
        review["approved_by"] = "docs_pr_merge"
        plan["ai_review"] = review
        automation.pop("blocked", None)
        plan["workflow_automation"] = automation
        plan["updated_at"] = now()
        atomic_write(plan_path_value, plan)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            command_plan_approve(argparse.Namespace(
                workspace=str(workspace), state_root=str(root), plan_id=plan_id,
                target_workspace=None, automatic=False, merged_by_human=True,
            ))
    except (OSError, ValueError, TypeError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        reason = str(exc).splitlines()[0][:300] or type(exc).__name__
        if SECRET_VALUE.search(reason):
            reason = "approval after docs PR merge failed safely"
        mark_workflow_plan_needs_human(root, plan_path_value, f"docs PR merged but approval failed: {reason}",
                                       head_sha=None, retryable=True, source="docs_pr_merge")
        return {"plan_id": plan_id, "state": "needs_human", "reason": reason}
    return {"plan_id": plan_id, "state": "approved", "approved_by": "docs_pr_merge"}


def auto_approve_and_assign_plan(workspace: Path, root: Path, plan_path_value: Path,
                                 plan_id: str) -> dict[str, Any]:
    """Advance only fully reviewed, low/medium-risk plans under explicit opt-in."""
    plan = read_object(plan_path_value, "plan")
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    risk = workflow_plan_auto_risk(root, plan)
    if risk not in {"low", "medium"}:
        reason = f"automatic plan approval requires low or medium risk (found {risk if risk in {'high', 'low', 'medium'} else 'unknown'})"
        reviewed_head = review.get("reviewed_head")
        head_sha = reviewed_head if isinstance(reviewed_head, str) and re.fullmatch(r"[0-9a-f]{40}", reviewed_head) else None
        mark_workflow_plan_needs_human(root, plan_path_value, reason, head_sha=head_sha, retryable=False)
        return {"plan_id": plan_id, "state": "needs_human", "reason": reason}
    if review.get("status") != "approved":
        return {"plan_id": plan_id, "state": review.get("status") or "pending"}
    expected = review.get("expected_reviewers")
    missing = review.get("missing_reviewers")
    if (not isinstance(expected, list) or not expected or not isinstance(missing, list) or missing
            or review.get("head_sha") != review.get("reviewed_head")
            or not isinstance(review.get("reviewed_head"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", review["reviewed_head"])):
        reason = "automatic plan approval requires complete current-head cross-review"
        review_head = review.get("head_sha")
        head_sha = review_head if isinstance(review_head, str) and re.fullmatch(r"[0-9a-f]{40}", review_head) else None
        mark_workflow_plan_needs_human(root, plan_path_value, reason, head_sha=head_sha, retryable=True)
        return {"plan_id": plan_id, "state": "needs_human", "reason": reason}
    plan_work = [task for task in state_records("tasks", root)
                 if task.get("plan_id") == plan_id and task.get("plan_work") is True
                 and task.get("state") != "done" and task.get("task_status") != "done"]
    stopped_plan_work = [task for task in plan_work
                         if task.get("state") in {"stale", "blocked", "waiting_user", "needs_human"}
                         or task.get("task_status") == "needs_human"]
    if stopped_plan_work:
        reason = "plan-work task is stopped and needs human review"
        reviewed_head = review.get("reviewed_head")
        head_sha = reviewed_head if isinstance(reviewed_head, str) and re.fullmatch(r"[0-9a-f]{40}", reviewed_head) else None
        mark_workflow_plan_needs_human(root, plan_path_value, reason, head_sha=head_sha, retryable=True)
        return {"plan_id": plan_id, "state": "needs_human", "reason": reason}
    if plan_work:
        return {"plan_id": plan_id, "state": "pending", "reason": "plan-work task is still active"}
    agents: list[str] = []
    try:
        config = load_workspace_workflow_config(workspace)
        if not config.get("auto_plan_to_assign"):
            return {"plan_id": plan_id, "state": "pending", "reason": "auto_plan_to_assign is disabled"}
        if not config.get("auto_assign") or (root / "auto-assign.disabled").exists():
            raise ValueError("automatic assignment is disabled")
        from .orchestrator_queue import resolve_auto_assign_agents
        agents = resolve_auto_assign_agents(root, str(workspace))
        if not agents:
            raise ValueError("no automatic assignment providers are configured")
        with contextlib.redirect_stdout(io.StringIO()):
            command_plan_approve(argparse.Namespace(
                workspace=str(workspace), state_root=str(root), plan_id=plan_id,
                target_workspace=None, automatic=True,
            ))
    except (OSError, ValueError, TypeError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        latest = read_json(plan_path_value)
        if isinstance(latest, dict) and latest.get("status") == "approved":
            # A concurrent monitor pass may have won approval; never bypass failed dispatch guards.
            return {"plan_id": plan_id, "state": "approved_waiting",
                    "reason": "plan was approved concurrently; retry assignment only after verifying its configuration"}
        else:
            reason = str(exc).splitlines()[0][:300] or type(exc).__name__
            if SECRET_VALUE.search(reason):
                reason = "automatic plan approval failed safely"
            reviewed_head = review.get("reviewed_head")
            head_sha = reviewed_head if isinstance(reviewed_head, str) and re.fullmatch(r"[0-9a-f]{40}", reviewed_head) else None
            mark_workflow_plan_needs_human(root, plan_path_value, reason, head_sha=head_sha, retryable=True)
            return {"plan_id": plan_id, "state": "needs_human", "reason": reason}
    # The pipeline does not own pane state. The monitor assigns ready tasks on
    # its next pass after checking that each destination pane is idle.
    return {"plan_id": plan_id, "state": "approved", "auto_assign": {
        "state": "waiting_for_idle_pane", "agents": agents,
    }}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-status")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("begin", "update", "heartbeat", "test", "end"):
        command = sub.add_parser(name)
        common_parser(command)
    sweep = sub.add_parser("sweep")
    sweep.add_argument("--workspace", default=".")
    sweep.add_argument("--state-root")
    sweep.add_argument("--heartbeat-interval-seconds", type=int, default=60)
    sweep.add_argument("--stale-after-seconds", type=int, default=600)
    sweep.add_argument("--now")
    context = sub.add_parser("context")
    context.add_argument("--context-file", required=True)
    context.add_argument("--project")
    context.add_argument("--task-file")
    workspace_inspect = sub.add_parser("workspace-inspect")
    workspace_inspect.add_argument("--workspace", default=".")
    workspace_inspect.add_argument("--state-root")
    workspace_inspect.add_argument("--docs-dir", default="docs")
    workspace_inspect.add_argument("--max-files", type=int, default=200)
    summary = sub.add_parser("summary")
    summary.add_argument("-w", "--workspace", default=".")
    summary.add_argument("-s", "--state-root")
    summary.add_argument("-p", "--plan-id")
    summary.add_argument("--output")
    summary.add_argument("--force", action="store_true")
    summary.add_argument("-m", "--markdown", action="store_true")
    workflow_artifacts = sub.add_parser("workflow-artifacts")
    workflow_artifacts.add_argument("--workspace", default=".")
    workflow_artifacts.add_argument("--state-root")
    workflow_artifacts.add_argument("--plan-id", required=True)
    workflow_artifacts.add_argument("--target-workspace")
    workflow_artifacts.add_argument("--force", action="store_true")
    workflow_review_sync = sub.add_parser("workflow-review-sync")
    workflow_review_sync.add_argument("--workspace", default=".")
    workflow_review_sync.add_argument("--state-root")
    workflow_review_sync.add_argument("--plan-id", required=True)
    workflow_pipeline_advance = sub.add_parser("workflow-pipeline-advance")
    workflow_pipeline_advance.add_argument("--workspace", default=".")
    workflow_pipeline_advance.add_argument("--state-root")
    workflow_pipeline_advance.add_argument("--plan-id")
    workflow_pipeline_advance.add_argument("--retry", action="store_true")
    pipeline_events = sub.add_parser("pipeline-events")
    pipeline_events.add_argument("--workspace", default=".")
    pipeline_events.add_argument("--state-root")
    pipeline_events.add_argument("--limit", type=int, default=20)
    plan_create = sub.add_parser("plan-create")
    plan_parser(plan_create)
    requirement_create = sub.add_parser("requirement-create")
    requirement_create_parser(requirement_create)
    requirement_show = sub.add_parser("requirement-show")
    requirement_show_parser(requirement_show)
    requirement_list = sub.add_parser("requirement-list")
    requirement_list_parser(requirement_list)
    requirement_interview = sub.add_parser("requirement-interview")
    requirement_interview_parser(requirement_interview)
    planner_fixture = sub.add_parser("planner-fixture")
    planner_fixture_parser(planner_fixture)
    task_create = sub.add_parser("task-create")
    task_create_parser(task_create)
    revision_create = sub.add_parser("revision-create")
    revision_create_parser(revision_create)
    revision_review = sub.add_parser("revision-review")
    revision_review_parser(revision_review)
    task_list = sub.add_parser("task-list")
    task_list.add_argument("--workspace", default=".")
    task_list.add_argument("--state-root")
    task_list.add_argument("--plan-id")
    assign_ready = sub.add_parser("assign-ready")
    assign_ready.add_argument("--workspace", default=".")
    assign_ready.add_argument("--state-root")
    assign_ready.add_argument("--plan-id")
    assign_ready.add_argument("--agent", action="append", required=True)
    assign_plan_work = sub.add_parser("assign-plan-work")
    assign_plan_work.add_argument("--workspace", default=".")
    assign_plan_work.add_argument("--state-root")
    assign_plan_work.add_argument("--agent", action="append", required=True)
    advance = sub.add_parser("advance")
    advance.add_argument("--workspace", default=".")
    advance.add_argument("--state-root")
    advance.add_argument("--assign-agent", action="append", default=[])
    worker_poll = sub.add_parser("worker-poll")
    worker_poll.add_argument("--workspace", default=".")
    worker_poll.add_argument("--state-root")
    worker_poll.add_argument("--agent", required=True)
    worker_poll.add_argument("--ack", action="store_true")
    worker_poll.add_argument("--assignment-id")
    worker_delivered = sub.add_parser("worker-delivered")
    worker_delivered.add_argument("--workspace", default=".")
    worker_delivered.add_argument("--state-root")
    worker_delivered.add_argument("--agent", required=True)
    worker_delivered.add_argument("--assignment-id", required=True)
    worker_delivered.add_argument("--pane-id", required=True)
    plan_approve = sub.add_parser("plan-approve")
    plan_approve.add_argument("--workspace", default=".")
    plan_approve.add_argument("--state-root")
    plan_approve.add_argument("--plan-id", required=True)
    plan_approve.add_argument("--target-workspace")
    assign = sub.add_parser("assign")
    assignment_parser(assign, require_agent=True)
    plan_review = sub.add_parser("plan-review")
    plan_review_parser(plan_review)
    plan_review_import = sub.add_parser("plan-review-import")
    plan_review_import_parser(plan_review_import)
    unassign = sub.add_parser("unassign")
    assignment_parser(unassign)
    task_track = sub.add_parser("task-track")
    assignment_parser(task_track)
    task_track.add_argument("--lifecycle-status", required=True, choices=sorted(LIFECYCLE_STATUSES))
    task_track.add_argument("--next-action", required=True)
    plan_hold = sub.add_parser("plan-hold")
    plan_hold.add_argument("--workspace", default=".")
    plan_hold.add_argument("--state-root")
    plan_hold.add_argument("--plan-id", required=True)
    plan_hold.add_argument("--reason", default="")
    plan_hold.add_argument("--resume", action="store_true")
    task_decide = sub.add_parser("task-decide")
    task_decide.add_argument("--workspace", default=".")
    task_decide.add_argument("--state-root")
    task_decide.add_argument("--task-id", required=True)
    task_decide.add_argument("--answer", required=True)
    findings_ack = sub.add_parser("plan-findings-ack")
    findings_ack.add_argument("--workspace", default=".")
    findings_ack.add_argument("--state-root")
    findings_ack.add_argument("--plan-id", required=True)
    reconcile = sub.add_parser("reconcile")
    reconcile.add_argument("--workspace", default=".")
    reconcile.add_argument("--state-root")
    checkpoint = sub.add_parser("checkpoint")
    checkpoint.add_argument("--workspace", default=".")
    checkpoint.add_argument("--state-root")
    checkpoint.add_argument("--agent", required=True)
    checkpoint.add_argument("--task-id", required=True)
    checkpoint.add_argument("--assignment-id")
    checkpoint.add_argument("--next-action")
    checkpoint.add_argument("--resume-note")
    resume = sub.add_parser("resume")
    resume.add_argument("--workspace", default=".")
    resume.add_argument("--state-root")
    resume.add_argument("--task-id")
    prune = sub.add_parser("checkpoint-prune")
    prune.add_argument("--workspace", default=".")
    prune.add_argument("--state-root")
    prune.add_argument("--older-than", required=True)
    prune.add_argument("--apply", action="store_true")
    try:
        args = parser.parse_args(argv)
        if args.command == "context":
            return command_context(args)
        if args.command == "workspace-inspect":
            return command_workspace_inspect(args)
        if args.command == "summary":
            return command_summary(args)
        if args.command == "workflow-artifacts":
            return command_workflow_artifacts(args)
        if args.command == "workflow-review-sync":
            return command_workflow_review_sync(args)
        if args.command == "workflow-pipeline-advance":
            return command_workflow_pipeline_advance(args)
        if args.command == "pipeline-events":
            return command_pipeline_events(args)
        if args.command == "plan-create":
            return command_plan_create(args)
        if args.command == "requirement-create":
            return command_requirement_create(args)
        if args.command == "requirement-show":
            return command_requirement_show(args)
        if args.command == "requirement-list":
            return command_requirement_list(args)
        if args.command == "requirement-interview":
            return command_requirement_interview(args)
        if args.command == "planner-fixture":
            return command_planner_fixture(args)
        if args.command == "task-create":
            return command_task_create(args)
        if args.command == "revision-create":
            return command_revision_create(args)
        if args.command == "revision-review":
            return command_revision_review(args)
        if args.command == "task-list":
            return command_task_list(args)
        if args.command == "assign-ready":
            return command_assign_ready(args)
        if args.command == "assign-plan-work":
            return command_assign_plan_work(args)
        if args.command == "advance":
            return command_advance(args)
        if args.command == "worker-poll":
            return command_worker_poll(args)
        if args.command == "worker-delivered":
            return command_worker_delivered(args)
        if args.command == "plan-approve":
            return command_plan_approve(args)
        if args.command == "assign":
            return command_assign(args)
        if args.command == "plan-review":
            return command_plan_review(args)
        if args.command == "plan-review-import":
            return command_plan_review_import(args)
        if args.command == "unassign":
            return command_unassign(args)
        if args.command == "task-track":
            return command_task_track(args)
        if args.command == "plan-hold":
            return command_plan_hold(args)
        if args.command == "task-decide":
            return command_task_decide(args)
        if args.command == "plan-findings-ack":
            return command_plan_findings_ack(args)
        if args.command == "reconcile":
            return command_reconcile(args)
        if args.command == "sweep":
            return command_sweep(args)
        if args.command == "checkpoint":
            return command_checkpoint(args)
        if args.command == "resume":
            return command_resume(args)
        if args.command == "checkpoint-prune":
            return command_checkpoint_prune(args)
        return command_status(args)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"agent-status: {exc}", file=os.sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
