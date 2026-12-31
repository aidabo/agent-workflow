"""AI CLIs (providers) a workspace can run in its panes.

One place to add a provider (e.g. gemini): its name in agents.yaml `cli:`, the command to find on PATH,
and an env var that may point at its launcher instead. Other parts still list providers on their own
(start-agents.sh, cross-review); adding one means updating those too until they read this table.
"""

from __future__ import annotations

import os
import shutil

# name -> (command on PATH, env var naming a launcher script)
PROVIDERS: dict[str, tuple[str, str | None]] = {
    "claude": ("claude", None),
    "codex": ("codex", None),
    "deepseek": ("deepseek", "DEEPSEEK_LAUNCHER"),
}


def installed_providers() -> list[str]:
    """Providers whose CLI this machine can start, in table order."""
    found = []
    for name, (command, launcher_env) in PROVIDERS.items():
        launcher = os.environ.get(launcher_env or "", "")
        if shutil.which(command) or (launcher and os.path.isfile(launcher)):
            found.append(name)
    return found
