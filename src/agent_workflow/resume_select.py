"""Select one unsent resume candidate for a configured agent pane."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any


def select_candidate(data: dict[str, Any], aliases: set[str], state_root: Path,
                     excluded_ids: set[str]) -> dict[str, Any] | None:
    current_ids = set()
    for alias in aliases:
        try:
            agent = json.loads((state_root / "agents" / f"{alias}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        current = agent.get("current_task_id") if isinstance(agent, dict) else None
        if isinstance(current, str):
            current_ids.add(current)
    candidates = sorted(
        data.get("resume_candidates", []),
        key=lambda item: (item.get("task_id") not in current_ids, str(item.get("checkpoint_at") or "")),
    )
    for candidate in candidates:
        task_id = candidate.get("task_id")
        prompt = candidate.get("prompt")
        if (
            candidate.get("auto_resume")
            and candidate.get("agent") in aliases
            and isinstance(task_id, str)
            and task_id not in excluded_ids
            and isinstance(prompt, str)
            and prompt.strip()
        ):
            return candidate
    return None


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) < 6:
        return 2
    resume_file, state_root, excluded, *raw_aliases = args
    aliases = {value for value in raw_aliases if value and value != "none"}
    try:
        data = json.loads(Path(resume_file).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return 1
    candidate = select_candidate(data, aliases, Path(state_root), {value for value in excluded.split(",") if value})
    if candidate is None:
        return 1
    prompt = base64.b64encode(candidate["prompt"].encode("utf-8")).decode("ascii")
    print(f"{candidate['task_id']}\t{prompt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
