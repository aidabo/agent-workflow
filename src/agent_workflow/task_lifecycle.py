"""Explicit lifecycle tracking for non-review design work."""

from __future__ import annotations

from typing import Any


LIFECYCLE_STATUSES = frozenset({"continue", "paused", "blocked", "cancelled", "done"})
DESIGN_PHASES = frozenset({"docs", "docs_review", "docs_human_review", "detailed_design", "design_review"})


def is_cross_review_task(task: dict[str, Any]) -> bool:
    task_id = str(task.get("task_id") or "")
    return task_id.startswith("review-next-") or isinstance(task.get("review_followup"), dict)


def requires_lifecycle(task: dict[str, Any]) -> bool:
    """Design tasks need an explicit continuation decision; review follow-ups do not."""
    if task.get("phase") not in DESIGN_PHASES or is_cross_review_task(task):
        return False
    # New pipeline tasks are strict. A legacy record without either tracking key
    # remains readable until it is explicitly migrated, preserving old sessions.
    return (
        task.get("pipeline_managed") is True
        or task.get("lifecycle_status") is not None
        or task.get("next_action") is not None
    )


def lifecycle_error(task: dict[str, Any]) -> str | None:
    if not requires_lifecycle(task):
        return None
    status = task.get("lifecycle_status")
    if status not in LIFECYCLE_STATUSES:
        return "lifecycle_status is missing or invalid"
    next_action = task.get("next_action")
    if not isinstance(next_action, str) or not next_action.strip():
        return "next_action is missing"
    return None


def tracking_missing(task: dict[str, Any]) -> bool:
    """Strict monitor/adoption check, including legacy design records."""
    return (
        task.get("phase") in DESIGN_PHASES
        and not is_cross_review_task(task)
        and (
            task.get("lifecycle_status") not in LIFECYCLE_STATUSES
            or not isinstance(task.get("next_action"), str)
            or not task.get("next_action", "").strip()
        )
    )


def assignment_error(task: dict[str, Any]) -> str | None:
    """Return a stable assignment blocker for design work."""
    if task.get("phase") not in DESIGN_PHASES or is_cross_review_task(task):
        return None
    if tracking_missing(task):
        return "tracking_missing"
    status = task.get("lifecycle_status")
    if status != "continue":
        return f"lifecycle_{status}"
    return None


def task_waits_for_decision(task: dict[str, Any]) -> bool:
    """An unassigned task stopped (paused/blocked) until a person decides something.

    A task held with its plan (plan-hold) is resumed with plan-hold --resume instead.
    """
    return (not task.get("agent") and task.get("lifecycle_status") in {"paused", "blocked"}
            and task.get("state") not in {"done", "stale"} and task.get("task_status") != "done"
            and task.get("plan_work") is not True and not is_cross_review_task(task)
            and task.get("pr") is None                     # a PR's missing evidence is fixed in the PR, not decided
            and task.get("pipeline_managed") is True        # only tasks the bot can assign after the answer
            and not task.get("superseded_by")
            and not isinstance(task.get("held_from"), dict))


def shelved_now(record: dict[str, Any]) -> bool:
    """Shelved by the bot and untouched since: any later change (an answer, a decision) unshelves it."""
    shelved = record.get("shelved")
    return isinstance(shelved, dict) and bool(shelved.get("since")) and shelved.get("since") == record.get("updated_at")
