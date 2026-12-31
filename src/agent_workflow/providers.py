"""AI CLIs (providers) a workspace can run in its panes.

The list lives in agent-notify/providers.conf (shell scripts read it too): name in agents.yaml `cli:`,
the command to find on PATH, an env var that may point at its launcher instead, and its skill folder.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

CONF = Path(__file__).resolve().parents[2] / "agent-notify" / "providers.conf"


def read_conf(path: Path = CONF) -> dict[str, tuple[str, str | None, str | None]]:
    """name -> (command on PATH, env var naming a launcher script, skill folder under HOME), in file order."""
    table: dict[str, tuple[str, str | None, str | None]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        cols = line.split()
        if not cols or cols[0].startswith("#"):
            continue
        name, command, launcher_env, skills = cols[:4]
        table[name] = (command, None if launcher_env == "-" else launcher_env, None if skills == "-" else skills)
    return table


TABLE = read_conf()
NAMES: tuple[str, ...] = tuple(TABLE)
# name -> (command on PATH, env var naming a launcher script)
PROVIDERS: dict[str, tuple[str, str | None]] = {name: (cmd, env) for name, (cmd, env, _) in TABLE.items()}
SKILL_HOMES: dict[str, str] = {name: skills for name, (_, _, skills) in TABLE.items() if skills}


def main() -> int:
    print("\n".join(NAMES))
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
    raise SystemExit(main())
