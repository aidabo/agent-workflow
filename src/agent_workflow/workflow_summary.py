"""Render a human-readable summary from the canonical workflow artifacts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .status import read_json, safe_id


def _review_detail_lines(plan: dict[str, Any]) -> list[str]:
    """Stop reason, missing reviewers, and docs PR that the monitor list omits."""
    from .monitor_data import stop_reason_ja, workflow_docs_location

    lines: list[str] = []
    automation = plan.get("workflow_automation") if isinstance(plan.get("workflow_automation"), dict) else {}
    blocked = automation.get("blocked") if isinstance(automation.get("blocked"), dict) else {}
    reason = blocked.get("reason")
    if isinstance(reason, str) and reason.strip():
        translated = stop_reason_ja(reason)
        lines.append(f"- 停止理由: {translated}（{reason}）" if translated else f"- 停止理由: {reason}")
    review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
    missing = review.get("missing_reviewers")
    if isinstance(missing, list) and missing:
        lines.append(f"- 未完了review: {', '.join(str(value) for value in missing)}")
    lines.append(f"- docs PR: {workflow_docs_location(plan)}")
    return lines


def _read_record(path: Path, label: str) -> dict[str, Any]:
    record = read_json(path)
    if not isinstance(record, dict) or not record:
        raise ValueError(f"{label} is not a JSON object: {path.name}")
    return record


def _choose_plan(root: Path, plan_id: str | None) -> dict[str, Any]:
    if plan_id:
        safe_id(plan_id, "plan_id")
        plan = _read_record(root / "plans" / f"{plan_id}.json", "plan")
        if plan.get("external_source"):
            raise ValueError(f"external adopted plan has no workflow summary: {plan_id}")
        return plan
    plans = []
    for path in sorted((root / "plans").glob("*.json")) if (root / "plans").is_dir() else []:
        plan = read_json(path)
        if isinstance(plan, dict) and plan and not plan.get("external_source"):
            plans.append(plan)
    if not plans:
        raise ValueError("workflow summary requires a plan")
    if len(plans) > 1:
        raise ValueError("workflow summary requires --plan-id when multiple plans exist")
    return plans[0]


def _bullet(values: Any) -> str:
    if not isinstance(values, list) or not values:
        return "- なし"
    return "\n".join(f"- {value}" for value in values)


def _depends_on(task: dict[str, Any]) -> str:
    values = task.get("depends_on")
    if not isinstance(values, list):
        return "なし"
    return ", ".join(str(item) for item in values if item) or "なし"


def render_workflow_summary(root: Path, plan_id: str | None = None) -> dict[str, Any]:
    plan = _choose_plan(root, plan_id)
    resolved_plan_id = safe_id(str(plan.get("plan_id") or ""), "plan_id")
    raw_requirement_id = plan.get("requirement_id")
    if raw_requirement_id:
        requirement_id = safe_id(str(raw_requirement_id), "requirement_id")
        requirement = _read_record(root / "requirements" / f"{requirement_id}.json", "requirement")
        requirement_line = f"- requirement: `{requirement_id}` ({requirement.get('status', 'unknown')})"
    else:
        requirement_id = None
        requirement = {"problem": plan.get("requirement"), "desired_outcome": plan.get("title")}
        requirement_line = "- requirement: 未連携（plan作成時の記述を表示）"
    task_ids = plan.get("task_ids") or []
    if not isinstance(task_ids, list):
        raise ValueError(f"plan has invalid task_ids: {resolved_plan_id}")
    tasks = []
    for task_id in task_ids:
        safe_id(str(task_id), "task_id")
        task = _read_record(root / "tasks" / f"{task_id}.json", "task")
        tasks.append(task)
    lines = [
        f"# Workflow summary: {plan.get('title') or resolved_plan_id}",
        "",
        requirement_line,
        f"- plan: `{resolved_plan_id}` ({plan.get('status', 'unknown')})",
        "",
        "## 仕様",
        "",
        f"- 背景: {requirement.get('background') or '未記載'}",
        f"- 問題: {requirement.get('problem') or '未記載'}",
        f"- 期待結果: {requirement.get('desired_outcome') or '未記載'}",
        f"- リスク: {requirement.get('risk_level') or '未記載'}",
        "",
        "### 対象",
        "",
        _bullet(requirement.get("scope")),
        "",
        "### 対象外",
        "",
        _bullet(requirement.get("non_goals")),
        "",
        "### 現在のreview状態",
        "",
        f"- status: `{(plan.get('ai_review') or {}).get('status', 'not_started') if isinstance(plan.get('ai_review'), dict) else 'not_started'}`",
        *_review_detail_lines(plan),
        "",
        "### 制約",
        "",
        _bullet(requirement.get("constraints")),
        "",
        "### 完了条件",
        "",
        _bullet(requirement.get("acceptance_criteria")),
        "",
        "## Task",
        "",
    ]
    if not tasks:
        lines.append("- task未作成")
    for index, task in enumerate(tasks, 1):
        lines.extend([
            f"### {index}. `{task.get('task_id')}` — {task.get('summary') or '未記載'}",
            "",
            f"- goal: {task.get('goal') or '未記載'}",
            f"- next action: {task.get('next_action') or '未記載'}",
            f"- depends_on: {_depends_on(task)}",
            f"- agent: {task.get('agent') or '未割当'}",
            f"- status: {task.get('phase', 'unknown')} / {task.get('state', 'unknown')} / {task.get('task_status', 'unknown')}",
            "- acceptance criteria:",
            _bullet(task.get("acceptance_criteria")),
            "",
        ])
    return {
        "plan_id": resolved_plan_id,
        "requirement_id": requirement_id,
        "task_count": len(tasks),
        "markdown": "\n".join(lines).rstrip() + "\n",
    }
