from __future__ import annotations

import json
import hashlib
import os
import re
import shlex
import shutil
import unicodedata
from datetime import datetime
from pathlib import Path
from .workflow_config import load_workspace_workflow_config
from .task_lifecycle import DESIGN_PHASES, shelved_now, tracking_missing, task_waits_for_decision


WORKFLOW_SEPARATOR = " ━━━▶ "
WORKFLOW_TABLE_MIN_WIDTH = 112

SAFE_ID = re.compile(r"^[A-Za-z0-9._-]+$")
SAFE_TEXT_AT = re.compile(r"^[0-9T:+.Z-]{10,40}$")
UUID_ID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
GENERATED_WORKFLOW_ID = re.compile(rf"^(?:(plan-interview|interview)-)?({UUID_ID})$")
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
TASK_COLUMN_GAP = "  "


def short_text(value: object, limit: int = 64) -> str:
    text = CONTROL_CHARS.sub("", str(value or ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def auto_plan_to_assign_enabled(workspace: Path | None = None) -> bool:
    root = workspace or Path(os.environ.get("AGENT_WORKFLOW_WORKSPACE", os.getcwd())).expanduser()
    try:
        return load_workspace_workflow_config(root).get("auto_plan_to_assign") is True
    except (OSError, ValueError, TypeError):
        return False


def copyable_id(value: object) -> str:
    """Remove unsafe control/spacing characters without truncating a command ID."""
    return short_text(value, 1_000_000)


def display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def truncate_display(text: str, limit: int) -> str:
    if display_width(text) <= limit:
        return text
    out: list[str] = []
    used = 0
    for char in text:
        char_width = 2 if unicodedata.east_asian_width(char) in "WF" else 1
        if used + char_width > max(0, limit - 1):
            break
        out.append(char)
        used += char_width
    return "".join(out) + "…"


def truncate_display_tail(text: str, limit: int) -> str:
    if display_width(text) <= limit:
        return text
    out: list[str] = []
    used = 1
    for char in reversed(text):
        char_width = display_width(char)
        if used + char_width > limit:
            break
        out.append(char)
        used += char_width
    return "…" + "".join(reversed(out))


def state_root() -> Path:
    explicit = os.environ.get("AGENT_WORKFLOW_STATE_ROOT")
    if explicit:
        return Path(explicit).expanduser()
    workspace = Path(os.environ.get("AGENT_WORKFLOW_WORKSPACE", os.getcwd())).expanduser()
    return workspace / ".agent-workflow" / "state"


def task_records(root: Path | None = None) -> list[dict]:
    directory = root or state_root()
    records: list[dict] = []
    for path in sorted((directory / "tasks").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            records.append({"task_id": path.stem, "state": "unknown", "error": True})
            continue
        if not isinstance(record, dict):
            records.append({"task_id": path.stem, "state": "unknown", "error": True})
            continue
        record.setdefault("task_id", path.stem)
        records.append(record)
    return sorted(records, key=lambda item: (item.get("updated_at", ""), item.get("task_id", "")), reverse=True)


def state_records(kind: str, root: Path | None = None) -> list[dict]:
    directory = (root or state_root()) / kind
    records = []
    for path in sorted(directory.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def interview_run_records(root: Path) -> list[dict]:
    """Read recent interview runs without following an untrusted runs symlink."""
    directory = root / "orchestrator" / "runs"
    if not directory.is_dir() or directory.is_symlink():
        return []
    records = []
    for path in sorted(directory.glob("*.json"))[-200:]:
        if path.is_symlink():
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if isinstance(record, dict) and isinstance(record.get("run_id"), str) and SAFE_ID.fullmatch(record["run_id"]):
            records.append(record)
    return records


def status_summary(records: list[dict], field: str = "status") -> str:
    counts: dict[str, int] = {}
    for record in records:
        value = record.get(field)
        key = short_text(value, 24) if isinstance(value, str) and value else "unknown"
        counts[key] = counts.get(key, 0) + 1
    return " ".join(f"{key}={counts[key]}" for key in sorted(counts)) or "0"


def task_dependency_done(task_id: str, by_id: dict[str, dict], seen: set[str] | None = None) -> bool:
    seen = seen or set()
    if task_id in seen:
        return False
    task = by_id.get(task_id)
    if not isinstance(task, dict):
        return False
    if task.get("pr_outcome") == "closed_unmerged":
        replacement = task.get("superseded_by")
        return isinstance(replacement, str) and task_dependency_done(replacement, by_id, seen | {task_id})
    if task.get("state") == "done" or task.get("task_status") == "done":
        has_unmerged_pr = isinstance(task.get("pr"), int) and not task.get("merged_at")
        if task.get("merge_waiting") is True and not task.get("merged_at"):
            has_unmerged_pr = True
        if not has_unmerged_pr:
            return True
    successor = task.get("superseded_by")
    return isinstance(successor, str) and task_dependency_done(successor, by_id, seen | {task_id})


def revision_review_reason(task: dict) -> str | None:
    if not task.get("previous_task_id"):
        return None
    review = task.get("revision_review")
    if not isinstance(review, dict):
        return "revision-review=pending"
    status = review.get("status", "missing")
    if status != "approved":
        return f"revision-review={status}"
    for key in ("critic_findings", "verifier_findings"):
        findings = review.get(key, [])
        if not isinstance(findings, list) or not all(isinstance(item, str) for item in findings):
            return f"revision-review={key}-invalid"
        if findings:
            return f"revision-review={key}-unresolved"
    return None


def execution_context_reason(task: dict, records: list[dict]) -> str | None:
    if task.get("repo_dir") and task.get("branch"):
        return None
    purpose_key = task.get("purpose_key") or task.get("plan_id")
    contexts = set()
    for other in records:
        if other is task or other.get("state") == "done" or other.get("task_status") == "done" or other.get("superseded_by"):
            continue
        if (other.get("purpose_key") or other.get("plan_id")) != purpose_key:
            continue
        if task.get("repo") and other.get("repo") != task.get("repo"):
            continue
        if other.get("repo_dir") and other.get("branch"):
            contexts.add((other.get("repo"), other.get("repo_dir"), other.get("branch")))
    return "execution-context=ambiguous" if len(contexts) > 1 else None


def unassigned_reason(task: dict, by_id: dict[str, dict], plans: dict[str, dict], records: list[dict]) -> str:
    if task.get("state") not in {None, "idle"} or task.get("task_status") not in {None, "planned", "ready"}:
        return f"状態={task.get('state', '?')}/{task.get('task_status', '?')}"
    if tracking_missing(task):
        return "tracking=missing"
    lifecycle = task.get("lifecycle_status")
    if task.get("phase") in DESIGN_PHASES and lifecycle not in {None, "continue"}:
        # task-track で止めた設計 task は割当候補にしない
        return f"lifecycle={lifecycle}: {short_text(str(task.get('next_action') or ''), 40)}"
    plan_id = task.get("plan_id")
    plan = plans.get(plan_id) if isinstance(plan_id, str) else None
    if not isinstance(plan, dict):
        return "plan=missing"
    if plan.get("status") != "approved":
        return f"plan={plan.get('status', 'unknown')}"
    revision_reason = revision_review_reason(task)
    if revision_reason:
        return revision_reason
    dependencies = task.get("depends_on", [])
    if isinstance(dependencies, list):
        incomplete = [value for value in dependencies if isinstance(value, str) and not task_dependency_done(value, by_id)]
        if incomplete:
            closed = [value for value in incomplete if closed_unmerged_dependency(value, by_id)]
            if closed:
                return "依存PR未mergeでclose=" + ",".join(closed)
            return "依存待ち=" + ",".join(incomplete)
    context_reason = execution_context_reason(task, records)
    if context_reason:
        return context_reason
    return "空きagent待ち"


def closed_unmerged_dependency(task_id: str, by_id: dict[str, dict]) -> bool:
    """Find a closed PR at the end of a revision chain, including malformed links."""
    seen: set[str] = set()
    current = task_id
    while current not in seen:
        seen.add(current)
        record = by_id.get(current)
        if not isinstance(record, dict):
            return False
        successor = record.get("superseded_by")
        if not isinstance(successor, str) or successor not in by_id:
            return record.get("pr_outcome") == "closed_unmerged"
        current = successor
    return True


def recoverable_stale_plan_work(task: dict, plan: dict, requirement: dict,
                                auto_assign_enabled: bool) -> bool:
    """Match the plan-work path that assign-plan-work can actually revisit."""
    if not auto_assign_enabled or plan.get("status") != "draft":
        return False
    if (requirement.get("status") != "clarified"
            or requirement.get("confirmation_status") == "pending"
            or requirement.get("open_questions")):
        return False
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    review_status = review.get("status")
    if review_status == "changes_requested":
        history = review.get("history", [])
        if not isinstance(history, list):
            return False
        try:
            max_rounds = load_workspace_workflow_config(
                Path(os.environ.get("AGENT_WORKFLOW_WORKSPACE", os.getcwd())))["max_plan_review_rounds"]
        except (OSError, ValueError, TypeError, KeyError):
            return False
        if len(history) + 1 >= max_rounds:
            return False
        kind = "review"
    elif not plan.get("task_ids") and review_status in {None, "not_started"}:
        kind = "draft"
    else:
        return False
    revision = review.get("updated_at") or plan.get("updated_at") or "initial"
    digest = hashlib.sha256(str(revision).encode()).hexdigest()[:8]
    return task.get("task_id") == f"plan-work-{kind}-{plan.get('plan_id')}-{digest}"


def is_pipeline_unassigned(record: dict) -> bool:
    return (
        record.get("pipeline_managed") is True
        and not record.get("agent")
        and record.get("state") != "done"
        and record.get("task_status") != "done"
    )


def is_active_plan_work(task: dict) -> bool:
    """Return true only after a planning task was assigned and started for display."""
    return (
        task.get("plan_work") is True
        and task.get("state") == "busy"
        and task.get("task_status") == "in_progress"
    )


def blocks_plan_work_assignment(task: dict) -> bool:
    """Keep a non-finished assigned/stopped plan task from being duplicated."""
    return (
        task.get("plan_work") is True
        and task.get("state") not in {"done", "stale"}
        and task.get("task_status") != "done"
        and (task.get("agent") or task.get("state") != "idle")
    )


def plan_user_action(plan: dict, tasks: list[dict]) -> str | None:
    """Return the next human-visible action for a pipeline plan."""
    plan_id = copyable_id(plan.get("plan_id", "?"))
    status = plan.get("status")
    review = plan.get("ai_review")
    review_status = review.get("status") if isinstance(review, dict) else None
    plans = {value.get("plan_id"): value for value in tasks if isinstance(value.get("plan_id"), str)}
    plans[plan.get("plan_id")] = plan
    by_id = {value.get("task_id"): value for value in tasks if isinstance(value.get("task_id"), str)}
    plan_tasks = [task for task in tasks if task.get("plan_id") == plan.get("plan_id") and task.get("plan_work") is not True]
    plan_work_tasks = [task for task in tasks
                       if task.get("plan_id") == plan.get("plan_id") and task.get("plan_work") is True]
    latest_plan_work = max(plan_work_tasks, key=lambda task: str(task.get("updated_at") or ""), default=None)
    active_plan_work = is_active_plan_work(latest_plan_work) if latest_plan_work else False
    stopped_plan_work = bool(latest_plan_work and (latest_plan_work.get("state") in {"needs_human", "blocked", "waiting_user"}
                            or latest_plan_work.get("task_status") == "needs_human"))
    pending_plan_work = bool(latest_plan_work and latest_plan_work.get("state") == "idle"
                             and latest_plan_work.get("task_status") == "ready" and not latest_plan_work.get("agent"))
    ready_tasks = [
        task for task in plan_tasks
        if is_pipeline_unassigned(task)
        and task.get("state") in {None, "idle"}
        and task.get("task_status") in {None, "planned", "ready"}
        and unassigned_reason(task, by_id, plans, tasks) == "空きagent待ち"
    ]

    if status == "draft":
        if stopped_plan_work:
            return f"人:plan作業の停止理由を確認（plan={plan_id}）"
        if active_plan_work:
            active_task = latest_plan_work
            kind = "task草案作成中" if active_task and str(active_task.get("task_id", "")).startswith("plan-work-draft-") else "plan/taskレビュー中"
            return f"agent:{kind}→完了待ち（plan={plan_id}）"
        if pending_plan_work:
            return f"agent:計画task割当待ち（plan={plan_id}）"
        if latest_plan_work and latest_plan_work.get("task_status") == "ready_for_review":
            return f"人:plan/taskのreview結果を確認（plan={plan_id}）"
        if review_status == "needs_human":
            if review.get("cross_review_status") == "reviewed":
                return f"人:COMMENT指摘を確認してplanをapprove（plan={plan_id}）"
            return f"人がreview停止理由を確認（plan={plan_id}）"
        if review_status == "changes_requested":
            return f"指摘を確認・修正し再レビュー（plan={plan_id}）"
        if review_status == "pending":
            return f"plan review待ち（plan={plan_id}）"
        if plan.get("workflow_contract") == "v1" and review_status != "approved":
            return f"plan review準備中（plan={plan_id}）"
        if plan.get("workflow_contract") == "v1" and auto_plan_to_assign_enabled():
            return f"agent:review済みplanの自動approve/assign待ち（plan={plan_id}）"
        if plan.get("workflow_contract") == "v1" and review.get("pr_state") != "MERGED":
            return f"人:docs PR merge待ち（plan={plan_id}）"
        if not plan_tasks and not plan.get("task_ids"):
            return f"taskを作成してから内容確認（plan={plan_id}）"
        return f"@orch plan approve {plan_id}（内容確認後）"
    if status == "approved" and ready_tasks:
        task_id = copyable_id(ready_tasks[0].get("task_id", "?"))
        if plan.get("workflow_contract") == "v1" and auto_plan_to_assign_enabled():
            return f"agent:assign-ready待ち（task={task_id}）"
        return f"@orch assign {task_id} <agent>"
    return None


def plan_action_label(action: str | None) -> str:
    """Compress a plan action for the monitor table without changing its meaning."""
    if not action:
        return "-"
    if action.startswith("@orch plan approve"):
        return "人:内容確認→approve"
    if action.startswith("@orch assign"):
        return "人:担当を選びassign"
    if action.startswith("taskを作成"):
        return "agent:task草案→人確認"
    if action.startswith("人がreview停止理由を確認"):
        return "人:review停止理由を確認"
    if action.startswith("人:docs PR merge待ち"):
        return "人:docs PRをmerge"
    if action.startswith("agent:task草案作成中"):
        return "agent:task草案作成中→完了待ち"
    if action.startswith("agent:plan/taskレビュー中"):
        return "agent:plan/taskレビュー中→完了待ち"
    if action.startswith("人:plan作業の停止理由を確認"):
        return "人:plan作業の停止理由を確認"
    if action.startswith("agent:計画task割当待ち"):
        return "agent:計画task割当待ち"
    if "再レビュー" in action:
        return "人:指摘対応を依頼→再レビュー" if action.startswith("人:") else "agent:指摘修正→再レビュー"
    if action.startswith("plan review待ち"):
        return "agent:review結果待ち"
    if action.startswith("plan review準備中"):
        return "agent:plan review準備中"
    return action


def plan_action_command(action: str | None) -> str | None:
    """Return the full copyable command when a plan action has one."""
    if not isinstance(action, str) or not action.startswith("@orch "):
        return None
    # plan_user_action adds a human-facing note to the approve action; keep
    # that note in the label but never put it in the executable command.
    return action.split("（", 1)[0].rstrip()


def plan_guidance(action: str | None) -> str | None:
    """Tell the operator where to ask the agent when no @orch command applies."""
    if not action:
        return None
    if action.startswith("taskを作成"):
        return "  入力: agentへのtask草案依頼文をprovider paneへ貼付して送信。草案後に人が内容確認"
    if action.startswith("人がreview停止理由を確認"):
        return "  案内: 人がreview結果とproviderエラーを確認し、解消方法を判断"
    if action.startswith("人:docs PR merge待ち"):
        return "  案内: cross-reviewのAPPROVEとdocs PRを確認し、PRをmergeしてからplan approveへ進む"
    if action.startswith("agent:task草案作成中"):
        return "  入力: 自動送信済み。agentがtask草案を作成中。完了後にplan/taskを確認"
    if action.startswith("agent:plan/taskレビュー中"):
        return "  入力: 自動送信済み。agentがplan/taskレビュー中。完了後にreview結果を確認"
    if action.startswith("人:plan作業の停止理由を確認"):
        return "  案内: 人が停止理由とagent paneを確認し、再開または修正を判断"
    if action.startswith("agent:計画task割当待ち"):
        return "  入力: 空きagent待ち。割当後に自動送信"
    if "再レビュー" in action:
        return "  入力: agentへの指摘修正・再レビュー依頼文をprovider paneへ貼付して送信。人は結果を確認"
    if action.startswith("plan review待ち"):
        return "  案内: agentのreview結果待ち。結果が出たら内容を確認"
    if action.startswith("plan review準備中"):
        return "  案内: plan/task作成、docs PR作成、cross-review開始を待つ"
    return None


def unassigned_next_step(reason: str) -> str:
    """Translate an assignment blocker into the action visible to the operator."""
    if reason == "plan=missing":
        return "planの作成/登録"
    if reason == "tracking=missing":
        return "lifecycle_statusとnext_actionを記録"
    if reason.startswith("plan="):
        return "planレビュー/承認後に割当"
    if reason.startswith("revision-review=") and reason.endswith("-invalid"):
        return "review記録を修復"
    if reason.startswith("revision-review=") and reason.endswith("-unresolved"):
        return "指摘を解消→再レビュー"
    if reason.startswith("revision-review="):
        return "revision再レビュー後に割当"
    if reason.startswith("依存待ち="):
        return "依存task完了待ち"
    if reason.startswith("依存PR未mergeでclose="):
        return "依存PRの後継taskを作成/確認"
    if reason == "空きagent待ち":
        return "空きagentへ割当"
    return "停止理由を確認"


def table_cell(value: object, width: int) -> str:
    """Pad by terminal display width so Japanese labels form stable columns."""
    rendered = truncate_display(short_text(value, 128), width)
    return rendered + " " * max(0, width - display_width(rendered))


def workflow_table_widths(columns: int | None = None) -> tuple[int, int, int]:
    """Expand requirement, plan, and task columns into available terminal width."""
    columns = columns or shutil.get_terminal_size((120, 24)).columns
    extra = max(0, columns - WORKFLOW_TABLE_MIN_WIDTH)
    share = extra // 4
    return 28 + share, 28 + share, 40 + extra - share * 2


def workflow_selected_plan(plan_records: list[dict], records: list[dict]) -> dict:
    """Select one plan consistently for the current line, flow, and artifact table."""
    plan_by_id = {p.get("plan_id"): p for p in plan_records
                  if p.get("status") in {"draft", "approved"} and not p.get("external_source")}
    work = [t for t in records if t.get("plan_work") is True and t.get("plan_id") in plan_by_id
            and plan_by_id[t.get("plan_id")].get("status") == "draft"
            and t.get("state") not in {"done", "stale"} and t.get("task_status") != "done"]
    latest_work = max(work, key=lambda t: str(t.get("updated_at") or ""), default=None)
    if latest_work:
        return plan_by_id[latest_work.get("plan_id")]
    actionable = [p for p in plan_by_id.values() if plan_user_action(p, records)]
    candidates = actionable or list(plan_by_id.values())
    return max(candidates, key=lambda p: str(p.get("updated_at") or ""), default={})


def workflow_display_id(value: object, limit: int = 24, kind: str = "") -> str:
    """Shorten generated IDs only in labels; state and action IDs stay complete."""
    value = short_text(value, 1_000_000)
    match = GENERATED_WORKFLOW_ID.fullmatch(value)
    if match:
        prefix = "plan" if match.group(1) == "plan-interview" else kind or "interview"
        return f"{prefix}:{match.group(2)[:8]}"
    return short_text(value, limit)


def workflow_plan_label(plan: dict, limit: int = 48, id_limit: int = 22) -> str:
    """Put the plan's purpose before its ID so narrow monitors remain readable."""
    plan_id = workflow_display_id(plan.get("plan_id") or "?", id_limit, "plan")
    title = plan.get("title") or plan.get("requirement") or plan.get("desired_outcome")
    if not title:
        return truncate_display(plan_id, limit)
    # Normalize without a character limit first; truncate_display owns the
    # terminal-column budget so CJK titles do not consume twice the space.
    title_limit = limit - display_width(plan_id) - 3
    if title_limit < 2:
        return truncate_display(plan_id, limit)
    return f"{truncate_display(short_text(title, 1_000_000), title_limit)} ({plan_id})"


def workflow_compact_ids(requirements: list[dict], plans: list[dict], tasks: list[dict]) -> dict[str, str]:
    """Build display-only parent IDs from the current artifact order."""
    ordered_requirements = sorted(requirements, key=lambda row: (str(row.get("created_at") or ""), str(row.get("requirement_id") or "")))
    requirement_ids = {row.get("requirement_id"): f"I{index:02d}"
                       for index, row in enumerate(ordered_requirements, 1)}
    ordered_plans = sorted(plans, key=lambda row: (str(row.get("created_at") or ""), str(row.get("plan_id") or "")))
    plan_ids: dict[str, str] = {}
    plan_numbers: dict[str, int] = {}
    for plan in ordered_plans:
        parent = requirement_ids.get(plan.get("requirement_id"))
        if not parent or not isinstance(plan.get("plan_id"), str):
            continue
        plan_numbers[parent] = plan_numbers.get(parent, 0) + 1
        plan_ids[plan["plan_id"]] = f"{parent}-P{plan_numbers[parent]:02d}"
    ordered_tasks = sorted(tasks, key=lambda row: (str(row.get("created_at") or ""), str(row.get("task_id") or "")))
    task_ids: dict[str, str] = {}
    task_numbers: dict[str, int] = {}
    for task in ordered_tasks:
        parent = plan_ids.get(task.get("plan_id"))
        if not parent or not isinstance(task.get("task_id"), str):
            continue
        task_numbers[parent] = task_numbers.get(parent, 0) + 1
        task_ids[task["task_id"]] = f"{parent}-T{task_numbers[parent]:03d}"
    return {**requirement_ids, **plan_ids, **task_ids}


def pr_review_wait(task: dict) -> tuple[str, str, str] | None:
    """(group, badge, next_step) for a waiting PR task by its cross-review; None = no review record."""
    review = task.get("review")
    if not (task.get("state") == "waiting_user" and task.get("task_status") == "ready_for_review" and task.get("pr")):
        return None
    if not isinstance(review, dict) or not review.get("status"):
        # レビューの記録が無い（cross-review を通らない・手で登録した）: マージとは言わず、待ちにもしない
        return "Needs you", "◆ NEEDS YOU", "人 · レビューの状態を確認"
    status = review.get("status")
    missing = review.get("missing_reviewers") if isinstance(review.get("missing_reviewers"), list) else []
    if status == "needs_you":
        return "Needs you", "◆ NEEDS YOU", "人 · レビューが止まった→判断（@orch task で確認）"
    if status == "changes_requested":
        return "Active", "● IN PROGRESS", "agent · レビュー指摘を修正"
    if status == "approved" and not missing:
        return "Needs you", "◆ NEEDS YOU", "人 · PRのレビュー結果を見てマージ"
    if status == "reviewed" and not missing:
        return "Needs you", "◆ NEEDS YOU", "人 · レビュー結果を見て判断"
    names = missing or (review.get("expected_reviewers") if isinstance(review.get("expected_reviewers"), list) else [])
    return "Queued", "○ WAIT", "bot · レビュー待ち" + (f"（{'・'.join(str(name) for name in names)}）" if names else "")


def workflow_list_lines(requirements: list[dict], plans: list[dict], tasks: list[dict],
                        width: int, max_lines: int, offset: int = 0,
                        show_all: bool = False, runs: list[dict] | None = None,
                        auto_assign_enabled: bool = True,
                        human_details: dict[tuple[str, str], list[str]] | None = None,
                        actions: dict[tuple[str, str], dict[str, str]] | None = None) -> tuple[list[str], int]:
    """Render concurrent workflows as a bounded, scrollable status list.

    One row per item; あなたの番 rows get one `→ command` line (plus a `詳細:`
    line for plans when it does not fit). ``human_details`` is accepted for
    compatibility but no longer rendered: details live in `@orch summary`/`@orch task`.
    """
    if actions is None:
        actions = workflow_attention_actions(requirements, plans, tasks, auto_assign_enabled, runs)
    compact_ids = workflow_compact_ids(requirements, plans, tasks)
    ordered_requirements = sorted(requirements, key=lambda row: (str(row.get("created_at") or ""), str(row.get("requirement_id") or "")))
    ordered_plans = sorted(plans, key=lambda row: (str(row.get("created_at") or ""), str(row.get("plan_id") or "")))
    plans_by_id = {plan.get("plan_id"): plan for plan in ordered_plans}
    requirements_by_id = {requirement.get("requirement_id"): requirement for requirement in requirements}
    ordered_tasks = sorted(tasks, key=lambda row: (str(row.get("created_at") or ""), str(row.get("task_id") or "")))
    tasks_by_id = {task.get("task_id"): task for task in tasks if isinstance(task.get("task_id"), str)}
    runs_by_id = {run.get("run_id"): run for run in (runs or []) if isinstance(run.get("run_id"), str)}

    groups: dict[str, list[tuple[str, str, str, str, str, str, tuple[str, str]]]] = {
        "Needs you": [], "Active": [], "Queued": [], "Done": [],
    }
    linked = {plan.get("requirement_id") for plan in plans}
    for requirement in ordered_requirements:
        if requirement.get("requirement_id") in linked:
            continue
        status = str(requirement.get("status") or "draft")
        interview = requirement.get("interview") if isinstance(requirement.get("interview"), dict) else {}
        run = runs_by_id.get(interview.get("run_id"), {})
        needs_answer = status == "needs_clarification" or run.get("state") == "awaiting_answer"
        needs_confirmation = requirement.get("confirmation_status") == "pending" or run.get("state") == "awaiting_confirmation"
        group = "Needs you" if needs_answer or needs_confirmation else "Active"
        if group == "Needs you" and shelved_now(run):
            group = "Queued"                                  # shelved by the bot: still answerable with o
        if status in {"done", "approved"}:
            group = "Done"
        identity = compact_ids.get(requirement.get("requirement_id"), workflow_display_id(requirement.get("requirement_id"), 18))
        title = short_text(requirement.get("title") or requirement.get("desired_outcome") or requirement.get("problem"), 200)
        next_step = ("人 · 棚上げ→o キー" if shelved_now(run) and (needs_answer or needs_confirmation) else
                     "人 · 担当agentに回答記録の照合を依頼" if needs_answer and interview_answer_needs_reconciliation(run) else
                     "人 · 質問に回答" if needs_answer else "人 · 要件summaryを確認"
                     if group == "Needs you" else "bot · 計画を作成")
        groups[group].append(("◆ CONFIRM" if group == "Needs you" else "● INTERVIEW", identity, title, "orch", "—", next_step,
                              ("requirement", str(requirement.get("requirement_id") or ""))))
    linked_runs = {requirement.get("interview", {}).get("run_id") for requirement in requirements
                   if isinstance(requirement.get("interview"), dict)}
    for index, run in enumerate(sorted((runs or []), key=lambda row: (str(row.get("created_at") or ""), str(row.get("run_id") or ""))), len(ordered_requirements) + 1):
        if run.get("run_id") in linked_runs or run.get("state") not in {"interactive", "awaiting_answer", "answered", "awaiting_confirmation"}:
            continue
        group = "Needs you" if run.get("state") in {"awaiting_answer", "awaiting_confirmation"} else "Active"
        if interview_answer_needs_reconciliation(run) and interview_reconcile_requested(run):
            group = "Active"  # the monitor bot asked the run's agent; waiting for its reply
        elif group == "Needs you" and shelved_now(run):
            group = "Queued"                                  # shelved by the bot: still answerable with o
        questions = run.get("questions") if isinstance(run.get("questions"), list) else []
        first_question = questions[0].get("text") if questions and isinstance(questions[0], dict) else ""
        title = short_text(run.get("summary") or first_question or "Interview", 200)
        next_step = ("人 · 棚上げ→o キー" if group == "Queued" else
                     "bot · 担当agentに照合を依頼済み（返答待ち）" if interview_answer_needs_reconciliation(run)
                     and interview_reconcile_requested(run) else
                     "人 · 担当agentに回答記録の照合を依頼（bot が pane へ送れたら不要）" if interview_answer_needs_reconciliation(run) else
                     "人 · 質問に回答" if run.get("state") == "awaiting_answer" else
                     "人 · 要件summaryを確認" if group == "Needs you" else "bot · 次の質問を提示")
        groups[group].append(("◆ CONFIRM" if group == "Needs you" else "● INTERVIEW",
                              f"I{index:02d}", title, "orch", "—", next_step, ("run", str(run.get("run_id") or ""))))
    for plan in ordered_plans:
        plan_id = plan.get("plan_id")
        if not isinstance(plan_id, str):
            continue
        status = plan.get("status")
        review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
        automation = plan.get("workflow_automation") if isinstance(plan.get("workflow_automation"), dict) else {}
        blocked = automation.get("blocked") if isinstance(automation.get("blocked"), dict) else {}
        unfinished = any(task.get("plan_id") == plan_id and task.get("state") != "done"
                         and task.get("task_status") != "done" and not task.get("superseded_by") for task in tasks)
        ready_for_manual = not auto_assign_enabled and any(
            task.get("plan_id") == plan_id and task.get("plan_work") is not True
            and is_pipeline_unassigned(task)
            and unassigned_reason(task, tasks_by_id, plans_by_id, tasks) == "空きagent待ち"
            for task in tasks
        )
        action = plan_user_action(plan, tasks)
        human_action = bool(action and action.startswith(("人", "@orch plan approve", "taskを作成")))
        if status == "approved" and ready_for_manual:
            group, badge, next_step = "Needs you", "◆ NEEDS YOU", "人 · 担当を選び@orch assign"
        elif status == "approved" and unfinished and merged_with_findings(plan):
            # Merge = approval even with findings left: work goes on, but tell the person once more.
            group, badge, next_step = "Needs you", "◆ NEEDS YOU", "人 · 指摘ありでマージ→docs PRの指摘を確認"
        elif status == "approved" and unfinished:
            group, badge, next_step = "Active", "● APPROVED", "bot · ready taskを評価"
        elif status == "approved" and merged_with_findings(plan):
            # Finished, but the findings were never looked at: keep the row visible until acknowledged.
            group, badge, next_step = "Needs you", "◆ NEEDS YOU", "人 · 指摘ありでマージ→docs PRの指摘を確認"
        elif status == "approved":
            group, badge, next_step = "Done", "✓ APPROVED", "bot · 完了"
        elif blocked or human_action or review.get("status") == "needs_human":
            group, badge = "Needs you", "◆ NEEDS YOU"
            label = plan_action_label(action) if action else "review指摘を確認"
            next_step = ("人 · 不足review確認→判断（承認保留）: 再実施 / 保留を選択" if merged_before_review_complete(plan) else
                         "人 · review指摘/COMMENT確認（承認保留）: 承認 / 修正判断" if review.get("pr_state") == "MERGED" and review.get("status") == "needs_human" else
                         "人 · dirty worktree確認→retry" if blocked.get("no_docs_pr") and "dirty" in str(blocked.get("reason") or "").lower() else
                         "人 · docs PR未生成→停止理由確認" if blocked.get("no_docs_pr") else
                         "人 · 停止理由を確認" if blocked else
                         "人 · docs確認→@orch plan approve" if action and action.startswith("@orch plan approve") else
                         "人 · docs PR確認→merge" if action and action.startswith("人:docs PR merge") else
                         "人 · agentへtask草案を依頼→内容確認" if action and action.startswith("taskを作成") else
                         "人 · " + label.removeprefix("人:").removeprefix("人が"))
        elif review.get("status") in {"in_review", "reviewing", "pending"}:
            group, badge, next_step = "Active", "◇ IN REVIEW", "bot · 設計reviewを取り込む"
        else:
            group, badge = "Queued", "○ DRAFT"
            next_step = "bot · " + plan_action_label(action).removeprefix("agent:") if action else "bot · plan-workを割当"
        identity = compact_ids.get(plan_id, workflow_display_id(plan_id, 18, "plan"))
        title = short_text(plan.get("title") or plan.get("requirement"), 200)
        stream = short_text(plan.get("workstream"), 10) if plan.get("workstream") else ""
        groups[group].append((badge, identity, title, f"orch/{stream}" if stream else "orch", "—", next_step,
                              ("plan", plan_id)))
    for task in ordered_tasks:
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or task.get("superseded_by"):
            continue
        status = task.get("state")
        progress = task.get("task_status")
        done_with_unmet_evidence = ((status == "done" or progress == "done")
                                    and task.get("lifecycle_status") == "blocked" and task.get("blocked_reason"))
        parent_plan = plans_by_id.get(task.get("plan_id"), {})
        unapproved = bool(parent_plan) and parent_plan.get("status") != "approved" and not task.get("plan_work")
        if (unapproved and not show_all and not done_with_unmet_evidence
                and status not in {"stale", "blocked", "waiting_user", "needs_human"}):
            continue
        if done_with_unmet_evidence:
            group, badge, next_step = "Needs you", "◆ NEEDS YOU", "人 · PR完了≠証拠未達、task詳細を確認"
        elif status == "done" or progress == "done":
            group, badge, next_step = "Done", "✓ DONE", "bot · 次taskを評価"
        elif task.get("lifecycle_status") == "cancelled" and task.get("closed_pr_cancelled"):
            group, badge, next_step = "Done", "✕ CANCELLED", f"bot · PR #{task.get('closed_pr_cancelled')} が閉じたため終了"
        elif (status == "stale" and task.get("plan_work") is True
              and recoverable_stale_plan_work(task, parent_plan,
                  requirements_by_id.get(parent_plan.get("requirement_id"), {}), auto_assign_enabled)):
            group, badge, next_step = "Queued", "○ RECOVER", "bot · stale claim解放→再割当"
        elif task_waits_for_decision(task) and shelved_now(task):
            group, badge, next_step = "Queued", "○ SHELVED", "人 · 棚上げ→o キー"
        elif task_waits_for_decision(task):        # before the generic stop rows: o key answers it
            group, badge, next_step = "Needs you", "◆ NEEDS YOU", "人 · 判断待ち→o キー"
        elif pr_review_wait(task):         # PR のレビュー状況で出し分ける（マージは全員 approved のときだけ）
            group, badge, next_step = pr_review_wait(task)
        elif status in {"stale", "blocked", "waiting_user", "needs_human"} or progress == "needs_human":
            group, badge = "Needs you", "◆ NEEDS YOU"
            next_step = ("人 · @orch taskで割当を確認" if status == "stale" else
                         # PR を出してレビュー・マージを待っている task は止まっていない
                         "人 · PRのレビュー結果を見てマージ" if status == "waiting_user" and progress == "ready_for_review" and task.get("pr") else
                         "人 · @orch taskで停止理由を確認")
        elif task.get("lifecycle_status") == "blocked" and task.get("blocked_reason"):
            group, badge, next_step = "Needs you", "◆ NEEDS YOU", "人 · 停止理由を確認"
        elif task.get("agent") or status == "busy" or progress == "in_progress":
            group, badge = "Active", "● IN PROGRESS"
            next_step = ("agent · 計画docs・review" if task.get("plan_work") else
                         "agent · 説明動画を作成" if task.get("task_kind") == "video" else "agent · 実装・test → PR")
        else:
            group, badge = "Queued", "○ PLANNED" if unapproved else "○ READY"
            if unapproved:
                next_step = "人 · plan承認待ち"
            elif task.get("plan_work"):
                next_step = "bot · plan-workを割当"
            elif not task.get("pipeline_managed"):
                group, badge, next_step = "Needs you", "◆ UNTRACKED", "人 · 所有者/planを確認（割当禁止）"
            else:
                reason = unassigned_reason(task, tasks_by_id, plans_by_id, tasks)
                step = unassigned_next_step(reason)
                if reason == "空きagent待ち":
                    if auto_assign_enabled:
                        next_step = "bot · " + step
                    else:
                        group, badge, next_step = "Needs you", "◆ NEEDS YOU", "人 · 担当を選び@orch assign"
                elif reason.startswith(("依存待ち=", "revision-review=pending", "plan=draft")):
                    badge, next_step = "○ WAIT", "bot · " + step
                else:
                    group, badge, next_step = "Needs you", "◆ NEEDS YOU", "人 · " + step
        identity = compact_ids.get(task_id, workflow_display_id(task_id, 19, "task"))
        title = short_text(task.get("summary") or task.get("goal") or task_id, 200)
        agent = short_text(task.get("agent") or "—", 12)
        stream = short_text(parent_plan.get("workstream"), 10) if parent_plan.get("workstream") else ""
        groups[group].append((badge, identity, title, f"orch/{stream}" if stream else "orch", agent, next_step,
                              ("task", task_id)))

    groups["Queued"].sort(key=lambda item: (0 if item[0] == "○ READY" else 1, item[1]))

    counts = {name: len(values) for name, values in groups.items()}
    header = (f"計画・設計・タスク  あなたの番 {counts['Needs you']} · 進行中 {counts['Active']}"
              f" · 待ち {counts['Queued']} · 完了 {counts['Done']}")
    records = {("plan", key): value for key, value in plans_by_id.items()}
    records.update({("task", key): value for key, value in tasks_by_id.items()})
    # For "N日待ち" only: requirement and interview-run rows wait on a person too
    waited_records = {**records,
                      **{("requirement", str(key)): value for key, value in requirements_by_id.items() if key},
                      **{("run", key): value for key, value in runs_by_id.items()}}
    compact_stage = width < 150
    stage_width = 12 if compact_stage else 34
    next_width = max(26, min(40, width // 4))
    title_width = max(10, width - (10 + 2 + 16 + 2 + stage_width + 2 + next_width + 2))

    def cell(value: str, size: int) -> str:
        value = truncate_display(value, size)
        return value + " " * max(0, size - display_width(value))

    body: list[str] = []
    for name, values in groups.items():
        if not values or (name == "Done" and not show_all):
            continue
        for badge, identity, title, _bot, agent, next_step, source in values:
            stage = workflow_item_stage(source[0], records.get(source, {}), name, next_step)
            if agent and agent not in {"—", "-"}:
                title = f"{title} [{agent}]"
            next_label = workflow_next_label(next_step, agent)
            if name == "Needs you":
                waited = workflow_waited_hours(waited_records.get(source, {}))
                if waited is not None:
                    # past the human limit (48 h): short form so it survives truncation
                    next_label = f"{waited // 24}日待ち · {next_label}"
            body.append("  ".join((cell(WORKFLOW_GROUP_BADGES[name], 10), cell(identity, 16),
                                   cell(title, title_width), cell(workflow_stage_label(stage, compact_stage), stage_width),
                                   truncate_display(next_label, next_width))))
            if name != "Needs you" or actions is None:
                continue
            action = actions.get(source) or {}
            line = f"    → {action.get('command') or '@orch status'}"
            for extra in (action.get("url"), f"詳細: {action['detail']}" if action.get("detail") else ""):
                if not extra:
                    continue
                if display_width(line) + 3 + display_width(extra) <= width:
                    line = f"{line}   {extra}"
                elif extra.startswith("詳細"):
                    body.append(line)
                    line = f"      {extra}"
            body.append(line)
    body = [wrapped for line in body for wrapped in
            (workflow_wrap_command(line, width) if line.startswith("    → ") or line.startswith("      詳細:") else [line])]
    capacity = max(0, max_lines - 2)
    max_offset = max(0, len(body) - capacity)
    offset = min(max(0, offset), max_offset)
    column_header = "  ".join((cell("状態", 10), cell("ID", 16), cell("内容", title_width),
                               cell("段階", stage_width), "次にやること"))
    return ([header, column_header] + body[offset:offset + capacity])[:max_lines], max_offset


def workflow_wrap_command(line: str, width: int, indent: str = "      ") -> list[str]:
    """Wrap a `→` command line within width; prefer spaces, hard-break long IDs."""
    out: list[str] = []
    while display_width(line) > width:
        used, cut, space = 0, 0, 0
        for index, char in enumerate(line):
            used += display_width(char)
            if used > width:
                break
            cut = index + 1
            if char == " " and index > len(indent):
                space = index
        if cut <= len(indent):
            break
        split = space if space > len(indent) else cut
        out.append(line[:split].rstrip())
        line = indent + line[split:].lstrip()
    out.append(line)
    return out


WORKFLOW_GROUP_BADGES = {"Needs you": "あなたの番", "Active": "進行中", "Queued": "待ち", "Done": "完了"}


def workflow_waited_hours(record: dict, now: "datetime | None" = None) -> int | None:
    """Hours a あなたの番 item has waited, once it is past the human limit (S4 next_actor table); else None."""
    from datetime import datetime, timezone

    from .next_actor import HUMAN, STAGES, overdue

    limit = min(hours for actor, hours, _ in STAGES.values() if actor == HUMAN and hours)
    blocked = (record.get("workflow_automation") or {}).get("blocked") if isinstance(record.get("workflow_automation"), dict) else None
    since = (blocked or {}).get("blocked_at") if isinstance(blocked, dict) else None
    since = since or record.get("updated_at")
    if not isinstance(since, str) or not overdue(limit, since, now):
        return None
    started = datetime.fromisoformat(since.replace("Z", "+00:00"))
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return int(((now or datetime.now(timezone.utc)) - started).total_seconds() // 3600)
WORKFLOW_STAGES = ("要件", "計画", "レビュー", "承認", "作業", "PR")
WORKFLOW_STAGE_MARKS = "①②③④⑤⑥"


def workflow_item_stage(kind: str, record: dict, group: str, next_step: str) -> int:
    """Place an item on the 要件›計画›レビュー›承認›作業›PR flow (display only)."""
    if kind in {"requirement", "run"}:
        return 0
    if kind == "plan":
        review = record.get("ai_review") if isinstance(record.get("ai_review"), dict) else {}
        if record.get("status") == "approved":
            return 5 if group == "Done" else 4
        if ("plan approve" in next_step or "assign" in next_step or "docs PR確認→merge" in next_step
                or review.get("status") == "approved"):
            return 3
        if review.get("status") in {"in_review", "reviewing", "pending", "needs_human", "changes_requested"} \
                or "review" in next_step:
            return 2
        return 1
    if record.get("plan_work"):
        return 2 if str(record.get("task_id") or "").startswith("plan-work-review-") else 1
    if group == "Done" or record.get("pr"):
        return 5
    if "plan承認" in next_step:
        return 3
    return 4


def merged_with_findings(plan: dict) -> bool:
    """The plan was approved by merging its docs PR while review findings were still open."""
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    kept = review.get("findings_at_merge")
    return (review.get("approved_by") == "docs_pr_merge" and isinstance(kept, dict) and any(kept.values())
            and not review.get("findings_acknowledged_at"))


def workflow_stage_label(stage: int, compact: bool) -> str:
    if compact:
        return f"{WORKFLOW_STAGE_MARKS[stage]}{WORKFLOW_STAGES[stage]}"
    return "›".join(f"[{name}]" if index == stage else name for index, name in enumerate(WORKFLOW_STAGES))


WORKFLOW_NEXT_SHORT = (
    ("担当agentに回答記録の照合を依頼", "回答記録の照合を依頼"),
    ("質問に回答", "質問に回答"),
    ("要件summaryを確認", "要件を確認"),
    ("計画を作成", "計画を作成中"),
    ("次の質問を提示", "次の質問を準備中"),
    ("担当を選び@orch assign", "担当を選んで割当"),
    ("ready taskを評価", "次の作業を準備中"),
    ("指摘ありでマージ", "指摘ありでマージ→確認"),
    ("不足review確認", "不足レビューの対応"),
    ("review指摘/COMMENT確認", "レビュー指摘を確認"),
    ("dirty worktree確認", "未コミット変更を片付ける"),
    ("docs PR未生成", "docs PR未作成の理由を確認"),
    ("docs確認→@orch plan approve", "計画を承認"),
    ("docs PR確認→merge", "docs PRをマージ"),
    ("agentへtask草案を依頼", "agentにtask草案を依頼"),
    ("設計reviewを取り込む", "レビュー中"),
    ("PR完了≠証拠未達", "証拠不足を確認"),
    ("次taskを評価", "完了"),
    ("stale claim解放", "再割当中"),
    ("@orch taskで割当を確認", "割当を確認"),
    ("PRのレビュー結果を見てマージ", "PRを確認してマージ"),
    ("レビューが止まった→判断", "レビューが止まった→判断"),
    ("レビュー結果を見て判断", "レビュー結果を見て判断"),
    ("判断待ち→o キー", "判断待ち（o キーで答える）"),
    ("棚上げ→o キー", "棚上げ中（o キーで再開）"),
    ("@orch taskで停止理由を確認", "停止理由を確認"),
    ("停止理由を確認", "停止理由を確認"),
    ("計画docs・review", "計画作業中"),
    ("実装・test", "作業中"),
    ("plan承認待ち", "計画の承認待ち"),
    ("plan-workを割当", "計画担当を割当中"),
    ("所有者/planを確認", "所有者と計画を確認"),
    ("依存task完了待ち", "依存taskの完了待ち"),
    ("空きagentへ割当", "空きagent待ち"),
)


def workflow_next_label(next_step: str, agent: str = "") -> str:
    """Turn an internal next-step note into '<who>: <one short action>'."""
    actor, marker, action = next_step.partition(" · ")
    if not marker:
        actor, action = "", next_step
    who = {"人": "あなた", "bot": "bot"}.get(actor, agent if agent and agent not in {"—", "-"} else "agent")
    action = re.sub(r"\s*[（(]plan=[^）)]*[）)]\s*$", "", action)
    short = next((label for needle, label in WORKFLOW_NEXT_SHORT if needle in action), action)
    return f"{who}: {short}"


def workflow_docs_location(plan: dict) -> str:
    """Return the GitHub docs PR URL when its manifest records one."""
    plan_id = plan.get("plan_id")
    if not isinstance(plan_id, str) or not SAFE_ID.fullmatch(plan_id):
        return "docs PR未作成"
    relative = Path("docs") / "workflows" / plan_id / "workflow.json"
    repo_dir = plan.get("repo_dir")
    if isinstance(repo_dir, str) and repo_dir:
        target = Path(repo_dir).expanduser()
        worktree = target.parent / f"{target.name}-workflow-{plan_id}"
        for candidate in (worktree / relative, target / relative):
            if not candidate.is_file() or candidate.is_symlink():
                continue
            try:
                manifest = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            docs_pr = manifest.get("docs_pr") if isinstance(manifest, dict) else None
            url = docs_pr.get("url") if isinstance(docs_pr, dict) else None
            repo = plan.get("repo")
            if isinstance(url, str) and isinstance(repo, str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) \
                    and re.fullmatch(rf"https://github\.com/{re.escape(repo)}/pull/[0-9]+", url):
                return url
    return "docs PR未作成"


def merged_before_review_complete(plan: dict) -> bool:
    """A merged docs PR with missing review is a human decision, never a retry."""
    automation = plan.get("workflow_automation") if isinstance(plan.get("workflow_automation"), dict) else {}
    blocked = automation.get("blocked") if isinstance(automation.get("blocked"), dict) else {}
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    return (blocked.get("source") == "plan_review" and review.get("pr_state") == "MERGED"
            and review.get("status") == "needs_human" and bool(review.get("missing_reviewers")))


def plan_review_input_prompts(label: str, plan: dict, docs: str) -> list[tuple[str, str]]:
    """Return paste-ready pane prompts for review recovery decisions."""
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    plan_id = copyable_id(plan.get("plan_id", "?"))
    head = review.get("head_sha") or review.get("reviewed_head") or "merged HEAD"
    if merged_before_review_complete(plan):
        missing = review.get("missing_reviewers") if isinstance(review.get("missing_reviewers"), list) else []
        reviewers = ", ".join(str(value) for value in missing) or "不足reviewer"
        return [
            ("入力文・不足review",
             f"{label}: あなたは不足reviewer（{reviewers}）です。merge済みHEAD {head} をread-onlyでreviewし、review metadataだけplan {plan_id} に同期してください。PR・branch・docsを変更せず、merge・retry・approve・assignは行わないでください。"),
            ("入力文・保留",
             f"{label}: 計画 {plan_id} を保留してください。draft / needs_human とtask未割当を維持し、不足reviewの解消を人が指示するまでPR変更・retry・approve・assignを行わないでください。"),
        ]
    if review.get("pr_state") == "MERGED" and review.get("status") == "needs_human":
        return [
            ("入力文・review確認",
             f"{label}: {docs} のreview reportとCOMMENTを確認し、blocking指摘と受け入れ可能なCOMMENTを分けてplan {plan_id} の判断材料を報告してください。approve・retry・assignは行わないでください。"),
            ("入力文・修正依頼",
             f"{label}: merge済みdocs PR {docs} のreview指摘を解消するfollow-up docs taskを作成し、merge済み内容を含む最新mainから専用branchと新しいPRを作ってください。修正後HEADを再レビューし、既存PR・branchの変更・merge・plan approveは行わないでください。"),
        ]
    return []


STOP_REASON_JA = {
    "docs PR merged before cross-review was fully approved": "レビュー完了前に docs PR がマージされた",
    "cross-review requires human attention": "レビューで人の判断が必要",
    "cross-review completed with non-blocking COMMENT; human plan approval is required": "レビューはコメント付きで完了。計画の承認が必要",
    "plan review history is malformed": "レビュー履歴が壊れている",
    "plan-work draft completed without creating implementation tasks": "計画作業が作業taskを作らずに終わった",
    "target repository is outside workspace or missing": "対象repoが見つからない（workspace外）",
    "plan-work task has no cross-review provider identity": "計画作業にレビュー担当が記録されていない",
    "plan-work review ended without updating workflow artifacts; inspect its result before retrying": "計画レビューが成果物を更新せずに終わった",
    "automatic plan approval requires complete current-head cross-review": "自動承認には最新版のレビュー完了が必要",
    "plan-work task is stopped and needs human review": "計画作業が止まっている",
    "automatic plan approval failed safely": "自動承認に失敗（安全に停止）",
    "repo_dir is not recorded": "対象repoが記録されていない",
    "multiple task repositories or missing repo_dir": "対象repoが複数または未記録",
    "plan tasks target multiple repositories": "taskの対象repoが複数ある",
}


def stop_reason_ja(reason: object) -> str | None:
    """Translate a recorded English stop reason; None when no mapping exists."""
    text = short_text(reason, 1_000_000).strip()
    if text in STOP_REASON_JA:
        return STOP_REASON_JA[text]
    if text.startswith("cross-review incomplete; missing reviewers:"):
        return "レビュー未完了（不足: " + text.split(":", 1)[1].strip() + "）"
    if text.startswith("cross-review status requires human follow-up"):
        return "レビュー状態の確認が必要"
    if text.startswith("task repository metadata is missing"):
        return "taskの対象repo情報が不足"
    if "dirty" in text.lower() or "uncommitted" in text.lower():
        return "作業ツリーに未コミットの変更がある"
    return None


def last_human_message_at(run: dict) -> str:
    messages = run.get("messages") if isinstance(run.get("messages"), list) else []
    last = messages[-1] if messages and isinstance(messages[-1], dict) else {}
    # The unique command_id identifies the message (two answers can share a created_at second);
    # older records without it fall back to the time.
    if last.get("role") != "human":
        return ""
    command_id = str(last.get("command_id") or "")
    if SAFE_ID.fullmatch(command_id):
        return command_id
    at = str(last.get("created_at") or last.get("at") or "")
    return at if SAFE_TEXT_AT.fullmatch(at) else ""


def interview_reconcile_requested(run: dict) -> bool:
    """The bot already asked the run's agent to reconcile this exact human message."""
    at = last_human_message_at(run)
    return bool(at) and run.get("reconcile_requested_for") == at


def first_unanswered_question(run: dict) -> str:
    """The question the person should answer now: the first one without an answer, else the last."""
    questions = run.get("questions") if isinstance(run.get("questions"), list) else []
    if not questions:
        return ""
    answers = run.get("answers") if isinstance(run.get("answers"), list) else []
    answered = {item.get("question_id") for item in answers if isinstance(item, dict)}
    question = next((item for item in questions
                     if isinstance(item, dict) and item.get("question_id") not in answered), questions[-1])
    text = question.get("text") if isinstance(question, dict) else ""
    return text if isinstance(text, str) else ""


def interview_answer_needs_reconciliation(run: dict) -> bool:
    """A human's last message is evidence to reconcile, not a new answer request."""
    messages = run.get("messages")
    return (run.get("state") == "awaiting_answer" and isinstance(messages, list)
            and bool(messages) and isinstance(messages[-1], dict)
            and messages[-1].get("role") == "human")


def workflow_attention_entry(label: str, kind: str, value: str, width: int) -> list[str]:
    """Wrap a GitHub URL or command without losing its final characters."""
    text = CONTROL_CHARS.sub("", f"  {label} {kind}: {value}")
    lines: list[str] = []
    while display_width(text) > width:
        used = 0
        split_at = 0
        for index, char in enumerate(text):
            used += display_width(char)
            if used > width:
                break
            split_at = index + 1
        if split_at == 0:
            break
        lines.append(text[:split_at])
        text = "  " + text[split_at:]
    lines.append(text)
    return lines


def interview_attention_lines(label: str, run: dict, width: int) -> list[str]:
    if interview_answer_needs_reconciliation(run):
        return workflow_attention_entry(label, "回答履歴あり", "再回答せず担当agentに回答記録の照合を依頼", width)
    if run.get("state") == "awaiting_answer":
        text = first_unanswered_question(run)
        if text.strip():
            entry = workflow_attention_entry(label, "質問", short_text(text, 90), width)
            entry.extend(workflow_attention_entry(label, "回答", "monitor で o キー → 質問全文を見て回答を入力", width))
            return entry
    if run.get("state") == "awaiting_confirmation":
        return workflow_attention_entry(label, "確認", "monitor で o キー → 要件のまとめを見て「確定」か直す点を入力", width)
    return workflow_attention_entry(label, "確認", "@orch status", width)


def monitor_state_args(workspace_flag: str, state_flag: str) -> str:
    """Absolute workspace (and a non-default state root) for commands people copy from the monitor."""
    workspace = Path(os.environ.get("AGENT_WORKFLOW_WORKSPACE", os.getcwd())).expanduser().resolve()
    args = f"{workspace_flag} {shlex.quote(str(workspace))}"
    if os.environ.get("AGENT_WORKFLOW_STATE_ROOT"):
        explicit_root = Path(os.environ["AGENT_WORKFLOW_STATE_ROOT"]).expanduser().resolve()
        if explicit_root != workspace / ".agent-workflow" / "state":
            args += f" {state_flag} {shlex.quote(str(explicit_root))}"
    return args


def workflow_attention_entries(requirements: list[dict], plans: list[dict], tasks: list[dict],
                               width: int, auto_assign_enabled: bool = True,
                               runs: list[dict] | None = None) -> dict[tuple[str, str], list[str]]:
    """Attach one copyable inspection line to each Needs you row."""
    ids = workflow_compact_ids(requirements, plans, tasks)
    entries: dict[tuple[str, str], list[str]] = {}
    tasks_by_id = {task.get("task_id"): task for task in tasks if isinstance(task.get("task_id"), str)}
    plans_by_id = {plan.get("plan_id"): plan for plan in plans if isinstance(plan.get("plan_id"), str)}
    requirements_by_id = {requirement.get("requirement_id"): requirement for requirement in requirements}
    runs_by_id = {run.get("run_id"): run for run in (runs or []) if isinstance(run.get("run_id"), str)}
    for requirement in requirements:
        requirement_id = requirement.get("requirement_id")
        interview = requirement.get("interview") if isinstance(requirement.get("interview"), dict) else {}
        run = runs_by_id.get(interview.get("run_id"), {})
        if isinstance(requirement_id, str) and (requirement.get("confirmation_status") == "pending"
                                                or requirement.get("status") == "needs_clarification"
                                                or run.get("state") in {"awaiting_answer", "awaiting_confirmation"}):
            if shelved_now(run):
                continue
            label = ids.get(requirement_id, workflow_display_id(requirement_id, 18))
            entries[("requirement", requirement_id)] = interview_attention_lines(label, run, width)
    linked_runs = {requirement.get("interview", {}).get("run_id") for requirement in requirements
                   if isinstance(requirement.get("interview"), dict)}
    for index, run in enumerate(sorted((runs or []), key=lambda row: (str(row.get("created_at") or ""), str(row.get("run_id") or ""))), len(requirements) + 1):
        run_id = run.get("run_id")
        if (not isinstance(run_id, str) or run_id in linked_runs or shelved_now(run)
                or run.get("state") not in {"awaiting_answer", "awaiting_confirmation"}):
            continue
        entries[("run", run_id)] = interview_attention_lines(f"I{index:02d}", run, width)
    for plan in plans:
        plan_id = plan.get("plan_id")
        if not isinstance(plan_id, str):
            continue
        action = plan_user_action(plan, tasks)
        label = ids.get(plan_id, workflow_display_id(plan_id, 18, "plan"))
        if plan.get("status") == "approved":
            command = plan_action_command(action)
            if not auto_assign_enabled and not (command and command.startswith("@orch assign")):
                ready = next((task for task in tasks if task.get("plan_id") == plan_id
                              and task.get("plan_work") is not True and is_pipeline_unassigned(task)
                              and unassigned_reason(task, tasks_by_id, plans_by_id, tasks) == "空きagent待ち"), None)
                if ready:
                    command = f"@orch assign {copyable_id(ready.get('task_id'))} <agent>"
            if command and command.startswith("@orch assign"):      # the row asks to assign: that comes first
                entries[("plan", plan_id)] = workflow_attention_entry(label, "操作", command, width)
            elif merged_with_findings(plan):
                # The command goes on its own → line under the row, so the row text can stay short.
                entries[("plan", plan_id)] = workflow_attention_entry(
                    label, "操作", f"agent-status plan-findings-ack --plan-id {copyable_id(plan_id)}", width)
            continue
        if plan.get("status") != "draft":
            continue
        automation = plan.get("workflow_automation") if isinstance(plan.get("workflow_automation"), dict) else {}
        blocked = automation.get("blocked") if isinstance(automation.get("blocked"), dict) else {}
        if not blocked and not (action and action.startswith(("人", "@orch plan approve", "taskを作成"))):
            continue
        docs = workflow_docs_location(plan)
        command = plan_action_command(action)
        merged_without_review = merged_before_review_complete(plan)
        if merged_without_review:
            command = None
        elif blocked.get("retryable") is True:
            command = f"agent-status workflow-pipeline-advance --retry --plan-id {copyable_id(plan_id)}"
        entry = []
        if blocked.get("reason"):
            translated = stop_reason_ja(blocked["reason"])
            entry.extend(workflow_attention_entry(label, "停止理由", translated or short_text(blocked["reason"], 1_000_000), width))
            if translated:
                entry.extend(workflow_attention_entry(label, "停止理由(原文)", short_text(blocked["reason"], 1_000_000), width))
        if merged_without_review:
            review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
            missing = review.get("missing_reviewers") if isinstance(review.get("missing_reviewers"), list) else []
            if missing:
                entry.extend(workflow_attention_entry(label, "未完了review", ", ".join(str(who) for who in missing), width))
        if docs == "docs PR未作成":
            inspect = f"agent-status summary {monitor_state_args('-w', '-s')} -p {copyable_id(plan_id)} -m"
            entry.extend(workflow_attention_entry(label, "docs PR未作成・内容確認", inspect, width))
        else:
            entry.extend(workflow_attention_entry(label, "GitHub docs", docs, width))
        if merged_without_review:
            entry.extend(workflow_attention_entry(label, "計画確認", f"@orch summary --plan-id {copyable_id(plan_id)}", width))
            if plan.get("risk_level") == "high" and any("先行 Phase 0" in str(value) for value in plan.get("constraints", [])):
                entry.extend(workflow_attention_entry(label, "判断", "不足reviewの再実施を手配するか計画を保留。Phase 0の実測とGo判断までは承認しない", width))
            else:
                entry.extend(workflow_attention_entry(label, "判断", "不足reviewの再実施を手配するか計画を保留。承認は保留", width))
        for prompt_label, prompt in plan_review_input_prompts(label, plan, docs):
            entry.extend(workflow_attention_entry(label, prompt_label, prompt, width))
        if command:
            entry.extend(workflow_attention_entry(label, "操作", command, width))
        entries[("plan", plan_id)] = entry
    for task in tasks:
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or task.get("superseded_by"):
            continue
        label = ids.get(task_id, workflow_display_id(task_id, 19, "task"))
        if task.get("state") == "stale" and task.get("plan_work") is True:
            plan = plans_by_id.get(task.get("plan_id"), {})
            requirement = requirements_by_id.get(plan.get("requirement_id"), {})
            if recoverable_stale_plan_work(task, plan, requirement, auto_assign_enabled):
                continue
        if task.get("state") == "stale":
            entry = workflow_attention_entry(label, "確認", f"@orch task {copyable_id(task_id)}", width)
            # agent が止まったまま: branch・checkpoint を残して割り当て待ちへ戻す
            entry.extend(workflow_attention_entry(
                label, "止まっていたら戻す", f"agent-status unassign {monitor_state_args('--workspace', '--state-root')} --task-id {copyable_id(task_id)}", width))
            entries[("task", task_id)] = entry
        elif task_waits_for_decision(task) and shelved_now(task):
            continue
        elif task_waits_for_decision(task):
            entries[("task", task_id)] = workflow_attention_entry(
                label, "確認", "monitor で o キー → 止まった理由を見て判断を入力、Enter で再開（Esc で戻る）", width)
        elif task.get("task_status") == "needs_human":
            entries[("task", task_id)] = workflow_attention_entry(label, "確認", f"@orch task {copyable_id(task_id)}", width)
        elif task.get("lifecycle_status") == "blocked" and task.get("blocked_reason"):
            entry = workflow_attention_entry(label, "未達理由", str(task["blocked_reason"]), width)
            entry.extend(workflow_attention_entry(label, "確認", f"@orch task {copyable_id(task_id)}", width))
            if task.get("pr") and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(task.get("repo") or "")):
                entry.extend(workflow_attention_entry(label, "成果物PR", f"https://github.com/{task['repo']}/pull/{task['pr']}", width))
            entries[("task", task_id)] = entry
        elif task.get("state") in {"blocked", "waiting_user", "needs_human"}:
            entries[("task", task_id)] = workflow_attention_entry(label, "確認", f"@orch task {copyable_id(task_id)}", width)
        elif task.get("plan_work") is not True and task.get("pipeline_managed") is True \
                and unassigned_reason(task, tasks_by_id, plans_by_id, tasks).startswith("依存PR未mergeでclose="):
            entries[("task", task_id)] = workflow_attention_entry(label, "確認", f"@orch task {copyable_id(task_id)}", width)
        elif not auto_assign_enabled and task.get("plan_work") is not True and is_pipeline_unassigned(task) \
                and unassigned_reason(task, tasks_by_id, plans_by_id, tasks) == "空きagent待ち":
            entries[("task", task_id)] = workflow_attention_entry(label, "操作", f"@orch assign {copyable_id(task_id)} <agent>", width)
        elif task.get("state") not in {"done", "busy"} and task.get("task_status") not in {"done", "in_progress"} \
                and not task.get("agent") and task.get("plan_work") is not True and not task.get("pipeline_managed"):
            entry = workflow_attention_entry(label, "確認", f"@orch task {copyable_id(task_id)}", width)
            entry.extend(workflow_attention_entry(label, "操作", "所有者とplanが判明するまで割り当てない", width))
            entries[("task", task_id)] = entry
        elif task.get("state") not in {"done", "busy"} and task.get("task_status") not in {"done", "in_progress"} \
                and not task.get("agent") and task.get("plan_work") is not True and task.get("pipeline_managed"):
            reason = unassigned_reason(task, tasks_by_id, plans_by_id, tasks)
            if reason == "tracking=missing":
                # 古い設計 task: 続けるか止めるかと次の行動を書けば、また割り当てられる
                workspace_path = Path(os.environ.get("AGENT_WORKFLOW_WORKSPACE", os.getcwd())).expanduser().resolve()
                where = f"--workspace {shlex.quote(str(workspace_path))}"
                if os.environ.get("AGENT_WORKFLOW_STATE_ROOT"):
                    explicit_root = Path(os.environ["AGENT_WORKFLOW_STATE_ROOT"]).expanduser().resolve()
                    if explicit_root != workspace_path / ".agent-workflow" / "state":
                        where += f" --state-root {shlex.quote(str(explicit_root))}"
                entries[("task", task_id)] = workflow_attention_entry(
                    label, "確認", f"agent-status task-track {where} --task-id {copyable_id(task_id)} "
                    "--lifecycle-status continue --next-action '次の行動'", width)
            elif reason != "空きagent待ち" and not reason.startswith(("依存待ち=", "revision-review=pending", "plan=draft")):
                entries[("task", task_id)] = workflow_attention_entry(label, "確認", f"@orch task {copyable_id(task_id)}", width)
    return entries


def workflow_attention_actions(requirements: list[dict], plans: list[dict], tasks: list[dict],
                               auto_assign_enabled: bool = True,
                               runs: list[dict] | None = None) -> dict[tuple[str, str], dict[str, str]]:
    """Pick the single command (and short URL) to show under each あなたの番 row."""
    unwrapped = workflow_attention_entries(requirements, plans, tasks, 1_000_000, auto_assign_enabled, runs)
    actions: dict[tuple[str, str], dict[str, str]] = {}
    for key, lines in unwrapped.items():
        fields: dict[str, str] = {}
        for line in lines:
            _label, _space, rest = line.strip().partition(" ")
            kind, marker, value = rest.partition(": ")
            if marker and kind not in fields:
                fields[kind] = value
        plan = next((p for p in plans if key == ("plan", p.get("plan_id"))), None)
        if plan is not None and merged_before_review_complete(plan):
            review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
            missing = review.get("missing_reviewers") if isinstance(review.get("missing_reviewers"), list) else []
            if len(missing) == 1:
                command = "monitorで i キー → 不足レビューを依頼（保留なら詳細を見て判断）"
            else:
                command = f"不足レビュー{len(missing)}件は人が手配（詳細: @orch summary --plan-id {copyable_id(key[1])}）"
        elif "操作" in fields and fields["操作"].startswith(("@orch", "agent-status")):
            command = fields["操作"]
        elif "docs PR未作成・内容確認" in fields:
            command = fields["docs PR未作成・内容確認"]
        elif "回答履歴あり" in fields:
            command = "orch paneで担当agentに回答記録の照合を依頼"
        elif "質問" in fields:
            command = "monitor で o キー → 質問を見て回答を入力、Enter で送信（Esc で戻る）"
        elif "確認" in fields:
            command = fields["確認"]
        elif "操作" in fields:
            command = fields["操作"]
        else:
            command = "@orch status"
        url = fields.get("GitHub docs") or fields.get("成果物PR") or ""
        detail = (f"@orch summary --plan-id {copyable_id(key[1])}" if key[0] == "plan"
                  else fields.get("止まっていたら戻す", ""))
        actions[key] = {"command": command, "url": url if url.startswith("https://") else "",
                        "detail": "" if detail in command else detail}
    return actions


def _current_workflow_text(plan_records: list[dict], records: list[dict], requirements: list[dict] | None = None,
                           root: Path | None = None) -> str:
    """Summarize concurrent workflow work and the next human decision."""
    requirements = requirements or []
    active_lines: list[str] = []
    plan_by_id = {plan.get("plan_id"): plan for plan in plan_records if not plan.get("external_source")}
    active_tasks = [task for task in records if task.get("plan_id") in plan_by_id
                    and task.get("plan_work") is not True
                    and (task.get("agent") or task.get("state") == "busy" or task.get("task_status") == "in_progress")
                    and task.get("state") not in {"done", "stale"}
                    and task.get("task_status") not in {"done", "needs_human"}
                    and task.get("state") not in {"blocked", "waiting_user", "needs_human"}]
    for task in sorted(active_tasks, key=lambda item: str(item.get("updated_at") or ""), reverse=True)[:3]:
        plan = plan_by_id.get(task.get("plan_id"), {})
        active_lines.append(f"task={short_text(task.get('task_id'), 22)} {short_text(task.get('task_status') or task.get('state'), 16)} {short_text(task.get('agent') or '未割当', 12)} 計画={workflow_plan_label(plan, 40)}")
    if active_lines:
        return "  現在: " + " | ".join(active_lines)

    pending = [item for item in requirements if item.get("status") == "clarified"
               and item.get("confirmation_status") == "pending"]
    if pending:
        requirement = max(pending, key=lambda item: str(item.get("updated_at") or ""))
        requirement_id = short_text(requirement.get("requirement_id"), 28)
        summary = short_text(requirement.get("desired_outcome") or requirement.get("problem"), 42)
        artifact = str((root or state_root()) / "requirements" / f"{requirement.get('requirement_id')}.json")
        return f"  現在: 人:summary確認待ち | {summary} | JSON={artifact} | 次=内容を確認してorchestratorへ回答"
    selected = workflow_selected_plan(plan_records, records)
    plan_by_id = {selected.get("plan_id"): selected} if selected else {}
    work = [t for t in records if selected.get("status") == "draft" and t.get("plan_work") is True and t.get("plan_id") in plan_by_id
            and t.get("state") not in {"done", "stale"} and t.get("task_status") != "done"]
    latest = max(work, key=lambda t: str(t.get("updated_at") or ""), default=None)
    if latest:
        plan_label = workflow_plan_label(selected)
        agent = short_text(latest.get("agent") or "未割当", 16)
        if latest.get("state") in {"needs_human", "blocked", "waiting_user"} or latest.get("task_status") == "needs_human":
            return f"  現在: 人が停止理由を確認 | 担当={agent} | 次=再開または修正 | 計画={plan_label}"
        if is_active_plan_work(latest):
            kind = "task草案作成" if str(latest.get("task_id", "")).startswith("plan-work-draft-") else "plan/taskレビュー"
            return f"  現在: {kind}中 | 担当={agent} | 次=完了後にreview確認 | 計画={workflow_plan_label(selected, 42)} | 入力=自動"
        if latest.get("task_status") == "ready_for_review":
            return f"  現在: review確認待ち | 担当={agent} | 次=人がreview結果を確認 | 計画={plan_label}"
        if latest.get("agent"):
            return f"  現在: 計画task着手待ち | 担当={agent} | 次=agentの作業開始 | 計画={plan_label}"
        return f"  現在: 計画task割当待ち | 次=空きagentへ自動送信 | 計画={plan_label}"
    for plan in sorted(plan_records, key=lambda p: str(p.get("updated_at") or ""), reverse=True):
        if plan.get("status") not in {"draft", "approved"} or plan.get("external_source"):
            continue
        action = plan_user_action(plan, records)
        if action:
            return f"  現在: {plan_action_label(action)} | 計画={workflow_plan_label(plan)}"
    return "  現在: workflow待機中"


def workflow_flow_line(requirements: list[dict], plan_records: list[dict], records: list[dict]) -> str:
    """Render the compact interview-to-provider workflow pipeline."""
    plan = workflow_selected_plan(plan_records, records)
    plan_id = plan.get("plan_id")
    requirement_id = plan.get("requirement_id")
    requirement = next((item for item in requirements if item.get("requirement_id") == requirement_id), None) if requirement_id else {}
    requirement = requirement or (max(requirements, key=lambda item: str(item.get("updated_at") or ""), default={}) if not plan else {})
    tasks = [item for item in records if plan_id is not None and item.get("plan_id") == plan_id and item.get("plan_work") is not True]
    active_tasks = [item for item in tasks if item.get("state") not in {"done", "stale"} and item.get("task_status") != "done" and not item.get("superseded_by")]
    task = max(active_tasks or tasks, key=lambda item: str(item.get("updated_at") or ""), default={})
    confirmation = short_text(requirement.get("confirmation_status") or requirement.get("status") or "未作成", 24)
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    plan_status = short_text(plan.get("status") or "未作成", 24)
    if review.get("status") and review.get("status") != "approved":
        plan_status = f"{plan_status}/{short_text(review['status'], 20)}"
    task_status = short_text(task.get("task_status") or ("" if not task else task.get("state") or "unknown"), 24)
    provider = short_text(task.get("agent") or "未割当", 20)
    if task.get("agent") and task.get("state"):
        provider = f"{provider}/{short_text(task['state'], 16)}"
    return (
        f"  FLOW interview(要件)[{confirmation}]{WORKFLOW_SEPARATOR}plan(計画)[{plan_status}] "
        f"{WORKFLOW_SEPARATOR.strip()} task[{task_status}] {WORKFLOW_SEPARATOR.strip()} provider[{provider}]"
    )


def workflow_artifact_tasks(plan_id: str, records: list[dict]) -> list[dict]:
    """Return active selected-plan and legacy tasks for the default artifact view."""
    current_tasks = [item for item in records if item.get("plan_id") == plan_id and item.get("plan_work") is not True]
    legacy_tasks = [item for item in records if not item.get("plan_id") and item.get("plan_work") is not True]
    active_tasks = [item for item in current_tasks if item.get("state") not in {"done", "stale"} and item.get("task_status") != "done" and not item.get("superseded_by")]
    active_legacy = [item for item in legacy_tasks if item.get("state") not in {"done", "stale"} and item.get("task_status") != "done" and not item.get("superseded_by")]
    active_tasks.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    active_legacy.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return active_tasks + active_legacy


def workflow_artifact_lines(requirements: list[dict], plan_records: list[dict], records: list[dict], max_tasks: int = 4, task_offset: int = 0) -> list[str]:
    """Show the concrete requirement, plan, and task artifacts for the active plan."""
    plan = workflow_selected_plan(plan_records, records)
    if not plan:
        return []
    plan_id = plan.get("plan_id")
    if not plan_id:
        return []
    requirement_id = plan.get("requirement_id")
    requirement = next((item for item in requirements if item.get("requirement_id") == requirement_id), None) if requirement_id else None
    requirement_name = (requirement or {}).get("desired_outcome") or (requirement or {}).get("title") or requirement_id or "未作成"
    plan_name = plan.get("title") or plan_id or "未作成"
    tasks = workflow_artifact_tasks(plan_id, records)
    requirement_width, plan_width, task_width = workflow_table_widths()
    header = f"  対象要件 {table_cell('要件名', requirement_width)}│ {table_cell('plan', plan_width)}│ {table_cell('task', task_width)}"
    if not tasks:
        return [header, f"  -        {table_cell(requirement_name, requirement_width)}│ {table_cell(plan_name, plan_width)}│ {table_cell('', task_width)}"]
    lines = [header]
    previous_group = None
    for row_index, task in enumerate(tasks[task_offset:task_offset + max_tasks]):
        task_name = task.get("summary") or task.get("task_id") or "未作成"
        task_state = task.get("task_status") or task.get("state") or ""
        task_agent = task.get("agent") or "未割当"
        lifecycle = task.get("lifecycle_status") or "tracking-missing"
        next_action = short_text(task.get("next_action") or "next_action未記載", 32)
        task_detail = f"{task_name} [{task_state}/{lifecycle}] {task_agent} 次={next_action}".strip()
        task_plan_id = task.get("plan_id")
        group = "current" if task_plan_id == plan_id else "legacy"
        group_changed = group != previous_group
        row_requirement = requirement_name if row_index == 0 and group == "current" else ""
        row_plan = (plan_name if group == "current" else "legacy") if group_changed else ""
        lines.append(f"  -        {table_cell(row_requirement, requirement_width)}│ {table_cell(row_plan, plan_width)}│ {table_cell(task_detail, task_width)}")
        previous_group = group
    remaining = max(0, len(tasks) - task_offset - max_tasks)
    if remaining > 0:
        lines.append(f"  -        {table_cell('', requirement_width)}│ {table_cell('', plan_width)}│ {table_cell(f'… 他 {remaining} task（j/kで表示）', task_width)}")
    return lines


def pipeline_event_lines(root: Path, limit: int = 3, events: list[dict] | None = None) -> list[str]:
    """Render a small allowlisted summary of recent persisted pipeline events."""
    stage_labels = {
        "interview": "Interview", "plan": "Plan", "plan_review": "PlanReview",
        "implementation": "実装", "done": "Done", "task": "Task",
        "coding": "Coding", "test": "Test", "code_review": "CodeReview",
    }
    action_labels = {
        "question_added": "質問を追加", "answer_recorded": "回答を記録",
        "context_noted": "補足を記録", "summary_ready": "要件要約を作成",
        "summary_confirmed": "要件を確認", "interview_answered": "回答を記録",
        "review_acknowledged": "reviewを確認", "plan_created": "planを作成",
        "task_drafted": "taskを作成", "plan_review_updated": "reviewを更新",
        "plan_review_imported": "review結果を反映", "plan_approved": "planを承認",
        "task_assigned": "taskを割当", "task_delivered": "paneへ配送完了", "task_started": "taskを開始",
        "task_tested": "test結果を記録", "task_completed": "taskを完了",
        "task_state_updated": "task状態を更新", "task_pr_merged": "PR mergeを検出",
    }
    rendered: list[str] = []
    history = events if events is not None else read_pipeline_events(root, limit)
    for event in reversed(history[-max(1, limit):]):
        stage = stage_labels.get(event.get("stage"), "Workflow")
        action = action_labels.get(event.get("action"), "状態を更新")
        target = next((event.get(key) for key in ("task_id", "plan_id", "requirement_id")
                       if isinstance(event.get(key), str) and SAFE_ID.fullmatch(event[key])), None)
        occurred_at = event.get("occurred_at")
        try:
            stamp = datetime.fromisoformat(str(occurred_at).replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
        except (TypeError, ValueError, OverflowError):
            stamp = "--:--:--"
        suffix = f" {target}" if target else ""
        delivery = ""
        if event.get("action") == "task_delivered":
            actor = event.get("actor")
            pane = event.get("pane_id")
            if isinstance(actor, str) and SAFE_ID.fullmatch(actor) and isinstance(pane, str) and re.fullmatch(r"%[0-9]+", pane):
                delivery = f" ({actor} pane {pane})"
        rendered.append(f"  event: {stamp} {stage}{suffix} — {action}{delivery}")
    return rendered


def _pipeline_subject_line(title: object, item_id: str, label: str, width: int) -> str:
    """Reserve the stage label and ID before spending columns on the subject."""
    prefix = "  pipeline: "
    identity = workflow_display_id(item_id, 24)
    fixed = f"{identity}  {label}"
    subject_width = width - display_width(prefix) - display_width(fixed) - 3
    if subject_width < 2:
        return truncate_display(f"{prefix}{fixed}", width)
    subject = truncate_display(short_text(title, 1_000_000), min(36, subject_width))
    return f"{prefix}{subject} | {fixed}" if subject else f"{prefix}{fixed}"


def _pipeline_active_items(root: Path, requirements: list[dict], plan_records: list[dict], records: list[dict],
                           max_review_rounds: int, event_history: list[dict], width: int) -> list[tuple[str, str]]:
    by_requirement = {
        item.get("requirement_id"): item for item in requirements
        if isinstance(item.get("requirement_id"), str) and SAFE_ID.fullmatch(item["requirement_id"])
    }
    task_by_plan: dict[str, list[dict]] = {}
    for task in records:
        if isinstance(task.get("plan_id"), str) and SAFE_ID.fullmatch(task["plan_id"]) and task.get("plan_work") is not True:
            task_by_plan.setdefault(task["plan_id"], []).append(task)
    run_records = {run["run_id"]: run for run in interview_run_records(root)}

    items: list[tuple[str, str]] = []
    seen_requirements: set[str] = set()
    seen_runs: set[str] = set()
    for plan in plan_records:
        plan_id = plan.get("plan_id")
        if not isinstance(plan_id, str) or not SAFE_ID.fullmatch(plan_id) or plan.get("status") not in {"draft", "approved"} or plan.get("external_source"):
            continue
        plan_display_id = workflow_display_id(plan_id, 30, "plan")
        requirement_id = plan.get("requirement_id")
        requirement = by_requirement.get(requirement_id) if isinstance(requirement_id, str) else None
        if requirement:
            seen_requirements.add(requirement_id)
            interview = requirement.get("interview") if isinstance(requirement.get("interview"), dict) else {}
            if isinstance(interview.get("run_id"), str):
                seen_runs.add(interview["run_id"])
        tasks = task_by_plan.get(plan_id, [])
        unfinished = [task for task in tasks if task.get("state") != "done" and task.get("task_status") != "done"]
        if tasks and not unfinished:
            continue
        title = short_text((requirement or {}).get("desired_outcome") or plan.get("title") or requirement_id or plan_id, 36)
        ai_review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
        unassigned = [task for task in unfinished if is_pipeline_unassigned(task)]
        running = [task for task in unfinished if task.get("agent") and not is_assignment_pending(task)]
        active_plan_work = [task for task in records if task.get("plan_id") == plan_id
                            and task.get("plan_work") is True
                            and task.get("state") != "done" and task.get("task_status") != "done"]
        if active_plan_work:
            task = active_plan_work[0]
            work_stage = "PlanReview" if "review" in str(task.get("task_id") or "") else "Plan"
            owner = short_text(task.get("agent") or "未割当", 12)
            progress = "作業中" if task.get("state") == "busy" else "割当待ち"
            label = f"{work_stage} {owner} {progress}"
        elif ai_review.get("status") == "needs_human" and ai_review.get("cross_review_status") == "reviewed":
            review_events = [event for event in event_history
                             if event.get("plan_id") == plan_id and event.get("stage") == "plan_review"
                             and event.get("action") == "plan_review_imported"]
            round_count = ai_review.get("round") if isinstance(ai_review.get("round"), int) else max(1, len(review_events))
            label = f"PlanReview {min(round_count, max_review_rounds)}/{max_review_rounds} (COMMENT確認・人のapprove待ち)"
        elif running:
            task = running[0]
            progress = "実行中" if task.get("state") == "busy" or task.get("task_status") == "in_progress" else "開始待ち"
            label = f"Assigned {plan_display_id} → {short_text(task.get('task_id'), 30)} ({short_text(task.get('agent'), 12)} {progress})"
        elif unassigned:
            by_id = {item.get("task_id"): item for item in records if isinstance(item.get("task_id"), str)}
            plans = {item.get("plan_id"): item for item in plan_records if isinstance(item.get("plan_id"), str)}
            reason = unassigned_reason(unassigned[0], by_id, plans, records)
            label = f"Queue {len(unassigned)}件 (理由: {short_text(reason, 38)})"
        elif ai_review.get("status") in {"pending", "changes_requested", "needs_human"}:
            review_events = [event for event in event_history
                             if event.get("plan_id") == plan_id and event.get("stage") == "plan_review"
                             and event.get("action") == "plan_review_imported"]
            round_count = ai_review.get("round") if isinstance(ai_review.get("round"), int) else max(1, len(review_events))
            label = f"PlanReview {min(round_count, max_review_rounds)}/{max_review_rounds} (critic/verifier確認中)"
        elif plan.get("status") == "draft":
            label = f"Plan {plan_display_id} (人のapprove待ち)" if ai_review.get("status") == "approved" else f"Plan {plan_display_id} (草案・review待ち)"
        elif unfinished:
            label = f"Queue {plan_display_id} (task割当待ち)"
        else:
            label = f"Plan {plan_display_id} (task未作成)"
        items.append((str(plan.get("updated_at") or ""), _pipeline_subject_line(title, plan_id, label, width)))

    for requirement in requirements:
        requirement_id = requirement.get("requirement_id")
        if not isinstance(requirement_id, str) or not SAFE_ID.fullmatch(requirement_id) or requirement_id in seen_requirements:
            continue
        if requirement.get("status") not in {"needs_clarification", "clarified"}:
            continue
        interview = requirement.get("interview") if isinstance(requirement.get("interview"), dict) else {}
        run = run_records.get(interview.get("run_id")) if isinstance(interview.get("run_id"), str) else None
        if run and isinstance(run.get("run_id"), str):
            seen_runs.add(run["run_id"])
        title = short_text(requirement.get("desired_outcome") or requirement.get("problem") or requirement_id, 36)
        stage = "Interview"
        if requirement.get("confirmation_status") == "pending":
            label = "summary確認待ち"
        elif run:
            questions = run.get("questions") if isinstance(run.get("questions"), list) else []
            answers = run.get("answers") if isinstance(run.get("answers"), list) else []
            remaining = max(0, len(questions) - len(answers))
            round_no = run.get("round") if isinstance(run.get("round"), int) else interview.get("round", 1)
            if run.get("state") == "awaiting_answer":
                label = f"回答待ち R{round_no} 残質問{remaining}件"
            elif run.get("state") == "awaiting_confirmation":
                label = "summary確認待ち"
            elif run.get("state") in {"confirmed", "completed", "clarified"}:
                stage = "Plan"
                label = "plan作成待ち"
            else:
                label = "対話中・次の質問待ち"
        else:
            stage = "Plan"
            label = "plan作成待ち"
        items.append((str(requirement.get("updated_at") or ""), _pipeline_subject_line(title, requirement_id, f"{stage}: {label}", width)))
    for run_id, run in run_records.items():
        if run_id in seen_runs or run.get("state") not in {"interactive", "awaiting_answer", "answered", "awaiting_confirmation"}:
            continue
        questions = run.get("questions") if isinstance(run.get("questions"), list) else []
        answers = run.get("answers") if isinstance(run.get("answers"), list) else []
        remaining = max(0, len(questions) - len(answers))
        round_no = run.get("round") if isinstance(run.get("round"), int) else 1
        if run.get("state") == "awaiting_confirmation":
            label = "summary確認待ち"
        elif run.get("state") == "awaiting_answer":
            label = f"回答待ち R{round_no} 残質問{remaining}件"
        else:
            label = "対話中・次の質問待ち"
        run_requirement_id = run.get("requirement_id")
        requirement = by_requirement.get(run_requirement_id) if isinstance(run_requirement_id, str) else None
        title = (requirement or {}).get("desired_outcome") or (requirement or {}).get("problem")
        if not title and isinstance(run.get("summary"), str):
            try:
                summary = json.loads(run["summary"])
            except (TypeError, ValueError, json.JSONDecodeError):
                summary = {}
            if isinstance(summary, dict):
                title = summary.get("desired_outcome") or summary.get("problem")
        if not title and questions and isinstance(questions[0], dict):
            title = questions[0].get("text")
        items.append((str(run.get("updated_at") or ""), _pipeline_subject_line(title, run_id, f"Interview: {label}", width)))
    items.sort(key=lambda item: item[0], reverse=True)
    return [(stamp, line) for stamp, line in items]


def read_pipeline_events(root: Path, limit: int = 20) -> list[dict]:
    """Read bounded event history without following state-root symlinks."""
    path = root / "pipeline" / "events.jsonl"
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return []
    try:
        size = path.stat().st_size
        with path.open("rb") as stream:
            stream.seek(max(0, size - 131_072))
            data = stream.read()
    except OSError:
        return []
    if size > len(data):
        data = data.split(b"\n", 1)[-1]
    events = []
    for raw in data.splitlines():
        try:
            event = json.loads(raw)
        except (ValueError, TypeError, json.JSONDecodeError):
            continue
        if isinstance(event, dict) and event.get("schema_version") == 1:
            events.append(event)
    return events[-max(1, limit):]


def workflow_pipeline_lines(root: Path, requirements: list[dict], plan_records: list[dict], records: list[dict], max_rows: int = 0,
                            width: int | None = None) -> list[str]:
    """Show active upstream work and a bounded, safe event timeline."""
    if max_rows <= 0:
        return []
    workspace = Path(os.environ.get("AGENT_WORKFLOW_WORKSPACE", str(root.parent.parent))).expanduser()
    try:
        max_review_rounds = load_workspace_workflow_config(workspace)["max_plan_review_rounds"]
    except (OSError, ValueError, TypeError):
        max_review_rounds = 3
    event_history = read_pipeline_events(root, 200)
    active = _pipeline_active_items(root, requirements, plan_records, records, max_review_rounds, event_history,
                                    width if width is not None else 120)
    events = pipeline_event_lines(root, 2, event_history)
    if not active and not events:
        return []
    lines: list[str] = []
    if not active:
        if max_rows == 1:
            return events[:1]
        return ["  Recent Pipeline Events", *events[:max_rows - 1]]
    event_count = min(len(events), 2)
    while event_count and max_rows - 1 - (event_count + 1) < 1:
        event_count -= 1
    lines.append("  Active / Pending")
    activity_slots = max(0, max_rows - 1 - (event_count + 1 if event_count else 0))
    visible = min(3, len(active), activity_slots)
    lines.extend(line for _, line in active[:visible])
    if len(active) > visible and len(lines) < max_rows - (event_count + 1 if event_count else 0):
        lines.append(f"  pipeline: … 他 {len(active) - visible}件")
    if event_count:
        lines.append("  Recent Pipeline Events")
        lines.extend(events[:event_count])
    return lines[:max_rows]


def current_workflow_line(plan_records: list[dict], records: list[dict], requirements: list[dict] | None = None,
                          root: Path | None = None) -> str:
    """Return the current action; the workflow pipeline is rendered on its own row."""
    return _current_workflow_text(plan_records, records, requirements, root)


def _workflow_warning_target(plan_records: list[dict]) -> tuple[dict, str] | None:
    evidence_names = ("verification-matrix.md", "provider-feasibility.md", "security-decision.md")
    plans = sorted((item for item in plan_records if item.get("status") == "draft"), key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    for plan in plans:
        review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
        findings: list[str] = []
        malformed_findings = False
        for key in ("critic_findings", "verifier_findings"):
            value = review.get(key)
            if value is None:
                continue
            if not isinstance(value, list):
                malformed_findings = True
                continue
            findings.extend(item for item in value if isinstance(item, str))
            malformed_findings = malformed_findings or any(not isinstance(item, str) for item in value)
        if review.get("status") not in {"needs_human", "changes_requested"} and not findings and not malformed_findings:
            continue
        automation = plan.get("workflow_automation") if isinstance(plan.get("workflow_automation"), dict) else {}
        blocked = automation.get("blocked") if isinstance(automation.get("blocked"), dict) else {}
        blocked_reason = blocked.get("reason")
        if isinstance(blocked_reason, str) and blocked_reason.strip():
            return plan, short_text(blocked_reason, 1_000_000)
        joined = " ".join(findings)
        missing = [name for name in evidence_names if name in joined]
        detail = f"不足={','.join(missing)}" if missing else (short_text(findings[0], 1_000_000) if findings else "review指摘・evidenceを確認")
        return plan, detail
    return None


def workflow_warning_line(plan_records: list[dict], width: int | None = None) -> str | None:
    """Explain why a draft plan cannot advance automatically."""
    target = _workflow_warning_target(plan_records)
    if not target:
        return None
    plan, detail = target
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    if merged_before_review_complete(plan):
        next_action = "不足review確認→判断"
    elif review.get("pr_state") == "MERGED" and review.get("status") == "needs_human":
        next_action = "review指摘/COMMENT確認→判断"
    else:
        next_action = ("docs PR再試行" if detail.startswith("docs PR creation failed") or "dirty_files=" in detail
                       else "plan-work再開")
    if width is None:
        verbose_action = "指摘を確認してplan-workを再開" if next_action == "plan-work再開" else next_action
        return f"  ⚠ WARNING 人の判断が必要 | plan={workflow_plan_label(plan, 72, id_limit=30)} | {detail} | 次={verbose_action}"
    prefix = "  ⚠ WARNING | plan="
    suffix = f" | 次={next_action}"
    available = max(1, width - display_width(prefix) - display_width(suffix) - 3)
    if available < 2:
        return truncate_display(f"{prefix}{suffix}", width)
    plan_budget = min(42, max(33, available - 22))
    plan_label = workflow_plan_label(plan, min(plan_budget, available - 1), id_limit=30)
    detail_budget = available - display_width(plan_label)
    reason = short_text(detail, 1_000_000)
    if display_width(reason) > detail_budget:
        if reason.startswith("docs PR creation failed: "):
            cause = reason.split(": ", 1)[-1]
            reason = (truncate_display(cause, detail_budget) if cause.startswith("dirty_files=")
                      else truncate_display_tail(cause, detail_budget))
        else:
            reason = truncate_display(reason, detail_budget)
    return f"{prefix}{plan_label} | {reason}{suffix}"


def workflow_human_action_line(plan_records: list[dict]) -> str | None:
    """Give safe copyable guidance while a human-stop warning is active."""
    target = _workflow_warning_target(plan_records)
    if not target:
        return None
    plan, _detail = target
    if merged_before_review_complete(plan):
        return (f"  人の操作: 確認: @orch summary --plan-id {copyable_id(plan.get('plan_id', '?'))}"
                " | 次=不足review補完 / 保留（approve・retryしない）")
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    if review.get("pr_state") == "MERGED" and review.get("status") == "needs_human":
        return (f"  人の操作: 確認: @orch summary --plan-id {copyable_id(plan.get('plan_id', '?'))}"
                " | 次=COMMENT確認 / follow-up修正")
    automation = plan.get("workflow_automation") if isinstance(plan.get("workflow_automation"), dict) else {}
    blocked = automation.get("blocked") if isinstance(automation.get("blocked"), dict) else {}
    if not blocked:
        return "  人の操作: agent完了後に内容確認 | 確認: @orch status"
    if blocked.get("retryable") is not True:
        return "  人の操作: cross-review停止理由を確認 | 確認: @orch status"
    plan_id = copyable_id(plan.get("plan_id", "?"))
    blocked_reason = str(blocked.get("reason") or "停止理由の解消")
    if "dirty_files=" in blocked_reason:
        return f"  人の操作: dirty fileをcommit/stashして再試行 | agent-status workflow-pipeline-advance --retry --plan-id {plan_id}"
    reason = short_text(stop_reason_ja(blocked_reason) or blocked_reason, 240)
    return f"  人の操作: {reason}の解消後に再試行 | agent-status workflow-pipeline-advance --retry --plan-id {plan_id}"


def format_orchestrator_lines(root: Path | None = None, records: list[dict] | None = None,
                              max_unassigned: int = 4, max_plan_details: int = 4,
                              include_guidance: bool = True, show_headers: bool = False,
                              include_flow: bool = True, task_offset: int = 0,
                              max_artifact_tasks: int = 4, requirements: list[dict] | None = None,
                              plan_records: list[dict] | None = None,
                              pipeline_lines: list[str] | None = None) -> list[str]:
    base = root or state_root()
    records = records if records is not None else task_records(base)
    requirements = requirements if requirements is not None else state_records("requirements", base)
    plan_records = plan_records if plan_records is not None else state_records("plans", base)
    plans = {record.get("plan_id"): record for record in plan_records if isinstance(record.get("plan_id"), str)}
    by_id = {record.get("task_id"): record for record in records if isinstance(record.get("task_id"), str)}
    unfinished = [record for record in records if record.get("state") != "done" and record.get("task_status") != "done"]
    unassigned = [record for record in unfinished if is_pipeline_unassigned(record)]
    stale = [record for record in unfinished if record.get("state") == "stale"]
    assigned = [record for record in unfinished if record.get("agent") and record.get("state") != "stale"
                and not is_assignment_pending(record)]
    completed = [record for record in records if record.get("state") == "done" or record.get("task_status") == "done"]
    width = shutil.get_terminal_size((120, 24)).columns
    lines = [
        f"  要件 {status_summary(requirements)} | 計画 {status_summary(plan_records)}",
        f"  task 未割当={len(unassigned)} 割当済/実行中={len(assigned)} stale={len(stale)} 完了={len(completed)}",
        current_workflow_line(plan_records, records, requirements, base),
    ]
    if stale:
        first = stale[0]
        lines.append(f"  stale: {short_text(first.get('task_id'), 32)} 担当={short_text(first.get('agent') or '?', 16)}"
                     f" | 次=checkpointと担当paneを確認して復旧 ({len(stale)}件)")
    if pipeline_lines:
        lines.extend(pipeline_lines)
    warning = workflow_warning_line(plan_records, width=width)
    if warning:
        lines.append(warning)
        action = workflow_human_action_line(plan_records)
        if action:
            lines.append(action)
    if include_flow:
        lines.append(workflow_flow_line(requirements, plan_records, records))
        lines.extend(workflow_artifact_lines(requirements, plan_records, records, max_tasks=max_artifact_tasks, task_offset=task_offset))
    lines = [truncate_display(line, width) for line in lines]
    # On short terminals the frame may have no row for unassigned details.
    # Keep the first task discoverable instead of showing only an aggregate
    # count that makes the task look as if it disappeared.
    if unassigned and max_unassigned == 0:
        task = unassigned[0]
        task_id = short_text(task.get("task_id", "?"), 24)
        reason = short_text(unassigned_reason(task, by_id, plans, records), 28)
        lines[1] = truncate_display(
            f"  task 未割当={len(unassigned)} 割当済/実行中={len(assigned)} stale={len(stale)} 完了={len(completed)} "
            f"先頭={task_id}({reason})",
            width,
        )
    visible_plans = [
        plan for plan in sorted(plan_records, key=lambda item: str(item.get("plan_id", "")))
        if plan.get("status") in {"draft", "approved"} and not plan.get("external_source")
        and plan_user_action(plan, records)
    ]
    if show_headers and visible_plans and max_plan_details:
        lines.append(truncate_display(
            "  PLAN " + " │ ".join((table_cell("plan ID", 30), table_cell("次の担当・操作", 30),
                                  table_cell("状態", 8), table_cell("review", 24), "task")), width))
    for plan in visible_plans[:max_plan_details]:
        review = plan.get("ai_review")
        review_status = review.get("status", "not_started") if isinstance(review, dict) else "not_started"
        task_count = len(plan.get("task_ids", [])) if isinstance(plan.get("task_ids"), list) else 0
        action = plan_user_action(plan, records)
        if show_headers:
            line = "  計画 " + " │ ".join((
                table_cell(plan.get("plan_id", "?"), 30),
                table_cell(f"次={plan_action_label(action)}", 30),
                table_cell(plan.get("status", "?"), 8),
                table_cell(f"review={review_status}", 24),
                f"task={task_count:>2}",
            ))
        else:
            line = (f"  計画 {short_text(plan.get('plan_id', '?'), 30):<30} "
                    f"次={plan_action_label(action)} "
                    f"{short_text(plan.get('status', '?'), 8):<8} "
                    f"review={short_text(review_status, 18):<18} task={task_count:>2}")
        lines.append(truncate_display(line, width))
        guidance = plan_guidance(action)
        if guidance and include_guidance:
            lines.append(truncate_display(guidance, width))
        command = plan_action_command(action)
        if command:
            lines.append(f"  コマンド: {command}")
    if len(visible_plans) > max_plan_details:
        lines.append(truncate_display(f"  … 他 {len(visible_plans) - max_plan_details} 計画", width))
    if show_headers and unassigned and max_unassigned:
        lines.append(truncate_display(
            "  TASK   " + " │ ".join((table_cell("task ID", 28), table_cell("次のステップ", 30),
                                  table_cell("状態", 10), "待機理由")), width))
    for task in unassigned[:max_unassigned]:
        task_id = short_text(task.get("task_id", "?"), 28)
        summary = task_summary(task, 38)
        full_reason = unassigned_reason(task, by_id, plans, records)
        reason = short_text(full_reason, 42)
        if show_headers:
            line = "  未割当 " + " │ ".join((
                table_cell(task_id, 28),
                table_cell(f"次={unassigned_next_step(full_reason)}", 30),
                table_cell(task.get("task_status", "?"), 10),
                f"待ち={reason}",
            ))
        else:
            line = (f"  未割当 {task_id} [{short_text(task.get('task_status', '?'), 12)}] "
                    f"次={unassigned_next_step(full_reason)} 待ち={reason}")
            if summary:
                line += f" 内容={summary}"
        lines.append(truncate_display(line, width))
    if len(unassigned) > max_unassigned:
        omitted = "、".join(
            f"{short_text(task.get('task_id', '?'), 24)}({short_text(unassigned_reason(task, by_id, plans, records), 28)})"
            for task in unassigned[max_unassigned:]
        )
        lines.append(truncate_display(f"  … 他 {len(unassigned) - max_unassigned} 未割当: {omitted}", width))
    return lines


def agent_current_tasks(root: Path | None = None, records: list[dict] | None = None) -> dict[str, dict]:
    """Resolve each agent's indexed current task from one state snapshot."""
    base = root or state_root()
    records = records if records is not None else task_records(base)
    by_id = {
        task_id: record
        for record in records
        if isinstance((task_id := record.get("task_id")), str) and task_id
    }
    current: dict[str, dict] = {}
    for path in sorted((base / "agents").glob("*.json")):
        try:
            index = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(index, dict):
            continue
        agent = str(index.get("agent") or path.stem)
        task_id = index.get("current_task_id")
        if not isinstance(task_id, str) or not task_id:
            continue
        record = by_id.get(task_id)
        if record and record.get("state") not in {"done", "stale"}:
            current[agent] = record
    return current


def is_assignment_pending(record: dict) -> bool:
    if record.get("placeholder") is True or record.get("assigned") is False:
        return True
    if str(record.get("assignment") or "").lower() in {"pending", "unassigned"}:
        return True
    return "task assignment pending" in short_text(record.get("goal"), 128).lower()


def task_summary(record: dict, limit: int = 48) -> str:
    for key in ("summary", "current_work", "description", "goal", "next_action", "task_id"):
        value = short_text(record.get(key), limit)
        if value:
            return value
    return ""


def completed_date(record: dict) -> str:
    """Prefer the completion timestamp and render it in the monitor's local time."""
    value = record.get("completed_at") or record.get("updated_at")
    if not isinstance(value, str) or not value:
        return "-"
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().date().isoformat()
    except ValueError:
        return short_text(value, 10)


def task_display_records(records: list[dict], include_unassigned: bool = True, include_pending: bool = False,
                         include_completed: bool = False) -> list[dict]:
    pending = [record for record in records if record.get("state") != "done" and is_assignment_pending(record)]
    active = [record for record in records if record.get("state") != "done" and not is_assignment_pending(record)]
    if not include_unassigned:
        active = [record for record in active if record.get("agent") or not is_pipeline_unassigned(record) or record.get("error")]
    completed = sorted(
        (record for record in records if record.get("state") == "done" and not is_assignment_pending(record)),
        key=lambda record: (short_text(record.get("completed_at") or record.get("updated_at"), 64),
                            short_text(record.get("task_id"), 64)),
        reverse=True,
    )
    return (pending if include_pending else []) + active + (completed if include_completed else [])


def format_task_lines(root: Path | None = None, max_rows: int = 8, records: list[dict] | None = None,
                      include_unassigned: bool = True, offset: int = 0, include_pending: bool = False,
                      include_review_status: bool = True, include_completed: bool = False) -> list[str]:
    """Format task rows; max_rows limits visible task records and may be zero."""
    records = records if records is not None else task_records(root)
    if not records:
        return ["  現在の作業task未登録（stateなし）"]
    pending = [record for record in records if record.get("state") != "done" and is_assignment_pending(record)]
    has_completed = any(record.get("state") == "done" and not is_assignment_pending(record) for record in records)
    displayable = task_display_records(records, include_unassigned, include_pending, include_completed)
    offset = min(max(0, offset), max(0, len(displayable) - max(1, max_rows)))
    if max_rows <= 0 and displayable:
        return [f"  … 他 {len(displayable)} task"]
    visible = displayable[max(0, offset):max(0, offset) + max_rows]
    lines = []
    width = max(1, shutil.get_terminal_size((120, 24)).columns)
    # Keep the action column last. Fixed columns shrink together on narrow panes.
    def checkpoint_warning(record: dict) -> str:
        task_id = record.get("task_id")
        if not isinstance(task_id, str) or not SAFE_ID.fullmatch(task_id):
            return ""
        try:
            if ((root or state_root()) / "checkpoints" / f"{task_id}.json").stat().st_size > 512 * 1024:
                return " checkpoint=large!"
        except OSError:
            pass
        return ""

    checkpoint_infos = [checkpoint_warning(record) for record in visible]

    def detail_width(record: dict, checkpoint_info: str) -> int:
        action = short_text(record.get("next_action"), 48) or "-"
        parts = [f"次={truncate_display(action, 8) if checkpoint_info else action}{checkpoint_info}"]
        if record.get("pr"):
            parts.append(f"PR=#{record['pr']}")
        test = record.get("test")
        if isinstance(test, dict) and test.get("status"):
            parts.append(f"test={short_text(test['status'], 24)}")
        review = record.get("review")
        if include_review_status and isinstance(review, dict) and review.get("status"):
            parts.append(f"review={short_text(review['status'], 20)}")
        if record.get("error"):
            parts.append("ERROR")
        if record.get("superseded_by"):
            parts.append(f"superseded→{short_text(record['superseded_by'], 24)}")
        elif record.get("revision"):
            parts.append(f"revision={short_text(record['revision'], 8)}")
        return display_width(" ".join(parts))

    detail_reserve = min(48, max([3, *(detail_width(record, info) for record, info in zip(visible, checkpoint_infos))]))
    separator_width = 2 + 5 * display_width(TASK_COLUMN_GAP)
    available = max(0, width - separator_width - detail_reserve)
    caps = (12, 16, 32, 12, 30)
    task_width = max(8, min(32, max((display_width(short_text(record.get("task_id", "?"), 32)) for record in visible), default=8)))
    minimums = (6, 6, task_width, 5, 8)
    column_widths = list(minimums)
    for index in (4, 2, 1, 0, 3):
        while sum(column_widths) < available and column_widths[index] < caps[index]:
            column_widths[index] += 1

    def cell(value: object, index: int) -> str:
        value = truncate_display(short_text(value, 128), column_widths[index])
        return value + " " * (column_widths[index] - display_width(value))

    for record, checkpoint_info in zip(visible, checkpoint_infos):
        test = record.get("test") or {}
        test_status = short_text((test.get("status") or "") if isinstance(test, dict) else "", 24)
        pr = f"#{record['pr']}" if record.get("pr") else "-"
        task_id = short_text(record.get("task_id", "?"), 32)
        goal = task_summary(record)
        if record.get("state") == "done":
            goal = f"完了={completed_date(record)} {goal}"
        next_action = short_text(record.get("next_action"), 48)
        detail_action = truncate_display(next_action or '-', 8) if checkpoint_info else next_action or '-'
        detail = f"次={detail_action}"
        if record.get("lifecycle_status"):
            detail += f" life={short_text(record.get('lifecycle_status'), 12)}"
        if checkpoint_info:
            detail += checkpoint_info
        if pr != "-":
            detail += f" PR={pr}"
        if test_status:
            detail += f" test={test_status}"
        if record.get("error"):
            detail += " ERROR"
        review = record.get("review")
        if include_review_status and isinstance(review, dict) and review.get("status"):
            detail += f" review={short_text(review.get('status'), 20)}"
        if record.get("superseded_by"):
            detail += f" superseded→{short_text(record.get('superseded_by'), 24)}"
        elif record.get("revision"):
            detail += f" revision={short_text(record.get('revision'), 8)}"
        if width < 100:
            line = (f"  {short_text(record.get('agent', '?'), 20)} "
                    f"[{short_text(record.get('phase', '?'), 24)}] {task_id} "
                    f"{short_text(record.get('state', '?'), 16)}{checkpoint_info}")
            if goal:
                line += f" 内容={goal}"
            if next_action and next_action != goal:
                line += f" 次={next_action}"
            detail_without_checkpoint = detail.replace(checkpoint_info, "") if checkpoint_info else detail
            extra = detail_without_checkpoint[len(f"次={detail_action}"):]
            line += extra
            lines.append(truncate_display(line, width))
            continue
        line = "  " + TASK_COLUMN_GAP.join((
            cell(record.get("agent") or "?", 0),
            cell(record.get("phase") or "?", 1),
            cell(task_id, 2),
            cell(record.get("state") or "?", 3),
            cell(f"内容={goal}" if goal else "内容=-", 4),
            detail,
        ))
        line = truncate_display(line, width)
        lines.append(line)
    if not visible:
        unassigned_count = len([
            record for record in records
            if is_pipeline_unassigned(record)
        ])
        if unassigned_count and not include_unassigned:
            return [f"  割当済みtaskなし（未割当 {unassigned_count}件）"]
        if has_completed and not include_completed:
            return ["  割当・進行中taskなし（aで全task表示）"]
        return [f"  現在の作業task未登録（agentの割当待ち {len(pending)}件）" if pending else "  現在の作業task未登録"]
    if offset:
        lines.append(f"  表示 {offset + 1 if visible else 0}-{offset + len(visible)} / {len(displayable)} task")
    elif len(displayable) > len(visible):
        lines.append(f"  … 他 {len(displayable) - len(visible)} task")
    return lines


def task_display_count(records: list[dict], include_unassigned: bool = False, include_pending: bool = False,
                       include_completed: bool = False) -> int:
    """Return the number of records eligible for the selected task view."""
    return len(task_display_records(records, include_unassigned, include_pending, include_completed))
