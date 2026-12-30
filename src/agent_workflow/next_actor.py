"""Who moves each workflow stage next, and how long it may wait (plan #260 S4, 2026-12-30).

Every stage that `status._workflow_stage` can return must have a row here;
tests/test_next_actor.py fails when one is missing. `limit_hours` is how
long the stage may stay unchanged before it should be shown as NEEDS YOU (None = no limit).
"""

from __future__ import annotations

from datetime import datetime, timezone

HUMAN, BOT, AGENT = "human", "bot", "agent"
ACTOR_JA = {HUMAN: "人", BOT: "bot", AGENT: "agent"}

# stage → (next actor, limit in hours, short Japanese label)
STAGES: dict[str, tuple[str, float | None, str]] = {
    "plan_draft": (AGENT, 24, "agent が計画・task 草案を作る"),
    "plan_review": (BOT, 6, "cross-review の結果を待つ"),
    "plan_human_review": (HUMAN, 48, "人が docs PR を確認・マージし、計画を承認"),
    "implementation_assign": (BOT, 1, "空いた agent に割り当てる"),
    "implementation": (AGENT, 24, "agent が実装・試験して PR を出す"),
    "implementation_review": (BOT, 6, "cross-review の結果を待つ"),
    "code_human_review": (HUMAN, 48, "人が PR を確認・マージ"),
    "done": (BOT, None, "次の workflow へ"),
}

def stage_actor(stage: str) -> dict:
    """Return {next_actor, limit_hours, label} for a stage; KeyError for an unknown stage."""
    actor, limit, label = STAGES[stage]
    return {"next_actor": actor, "limit_hours": limit, "label": label}


def overdue(limit_hours: float | None, since: str | None, now: datetime | None = None) -> bool:
    """True when the stage has waited longer than its limit. Unknown / unparsable times are not overdue."""
    if limit_hours is None or not since:
        return False
    try:
        started = datetime.fromisoformat(since.replace("Z", "+00:00"))
    except ValueError:
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return (current - started).total_seconds() > limit_hours * 3600
