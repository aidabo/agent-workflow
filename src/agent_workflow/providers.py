"""AI CLIs (providers) a workspace can run in its panes.

The list lives in agent-notify/providers.conf (AGENT_WORKFLOW_PROVIDERS_CONF may name another file):
name in agents.yaml `cli:`, the command to find on PATH, an env var that may point at its launcher
instead, and its skill folder. This module is the only reader; shell scripts call it through
agent-notify/providers.sh (`python3 providers.py names` / `reviewers <author>`).
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

CONF = Path(os.environ.get("AGENT_WORKFLOW_PROVIDERS_CONF")
            or Path(__file__).resolve().parents[2] / "agent-notify" / "providers.conf")


def read_conf(path: Path = CONF) -> dict[str, tuple[str, str | None, str | None]]:
    """name -> (command on PATH, env var naming a launcher script, skill folder under HOME), in file order."""
    table: dict[str, tuple[str, str | None, str | None]] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        cols = line.split()
        if not cols or cols[0].startswith("#"):        # blank, or first non-space character is #
            continue
        if len(cols) != 4:
            raise ValueError(f"{path}:{number}: need 4 columns (name command launcher-env skills), got {len(cols)}")
        name, command, launcher_env, skills = cols
        table[name] = (command, None if launcher_env == "-" else launcher_env, None if skills == "-" else skills)
    return table


TABLE = read_conf()
NAMES: tuple[str, ...] = tuple(TABLE)
# name -> (command on PATH, env var naming a launcher script)
PROVIDERS: dict[str, tuple[str, str | None]] = {name: (cmd, env) for name, (cmd, env, _) in TABLE.items()}
SKILL_HOMES: dict[str, str] = {name: skills for name, (_, _, skills) in TABLE.items() if skills}


# Reviewers an author's PR gets by default: everyone but the author, in conf order. Kept from before:
# deepseek's PRs go to codex first.
REVIEW_ORDER = {"deepseek": ("codex", "claude")}
# Reviewers that join only when their command is on PATH, so a machine without them reviews as before.
ONLY_IF_INSTALLED = ("gemini",)


def reviewers_for(author: str) -> list[str]:
    """Default cross-reviewers for a PR by `author` (unknown: everyone), cut to max_reviewers() (default 2)."""
    first = [name for name in REVIEW_ORDER.get(author, ()) if name in TABLE]
    names = first + [name for name in NAMES if name != author and name not in first]
    # 一時的にレビューから外す CLI（例: 契約前の gemini）。pane や作者の見分けはそのまま使える。
    skip = set(os.environ.get("AGENT_WORKFLOW_SKIP_REVIEWERS", "").replace(",", " ").split())
    chosen = [name for name in names if name not in skip
              and (name not in ONLY_IF_INSTALLED or shutil.which(PROVIDERS[name][0]))]
    return chosen[:max_reviewers()]


DEFAULT_MAX_REVIEWERS = 2


def max_reviewers() -> int:
    """How many reviewers a PR gets at most (AGENT_WORKFLOW_MAX_REVIEWERS, default 2; bad values → default)."""
    try:
        value = int(os.environ.get("AGENT_WORKFLOW_MAX_REVIEWERS", "") or DEFAULT_MAX_REVIEWERS)
    except ValueError:
        return DEFAULT_MAX_REVIEWERS
    return value if value > 0 else DEFAULT_MAX_REVIEWERS


def main(argv: list[str]) -> int:
    if argv[:1] == ["names"] or not argv:
        print("\n".join(NAMES))
    elif argv[:1] == ["reviewers"] and len(argv) == 2:
        print(" ".join(reviewers_for(argv[1])))
    else:
        print("usage: providers.py names | reviewers <author>", file=sys.stderr)
        return 64
    return 0


def installed_providers() -> list[str]:
    """Providers whose CLI this machine can start, in table order."""
    found = []
    for name, (command, launcher_env) in PROVIDERS.items():
        launcher = os.environ.get(launcher_env or "", "")
        if shutil.which(command) or (launcher and os.path.isfile(launcher)):
            found.append(name)
    return found


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
