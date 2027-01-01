"""Which LLM provider is really behind this process (the PR author), not which CLI runs it.

The same CLI can run different LLMs: the claude CLI runs DeepSeek's model when its launcher points
ANTHROPIC_BASE_URL at DeepSeek. A model running inside the claude CLI also tends to call itself
"claude" and type CROSS_REVIEW_AGENT=claude into a command, so a typed name is not trusted on its own.

Rule:
  - the pane's provider is what `start` exported (AGENT_WORKFLOW_PROVIDER), else the pane tag @aw_provider
  - a name given by the caller (CROSS_REVIEW_AGENT / --agent) that is neither the pane's provider nor the
    real LLM is refused: the agent overrode its own identity
  - the provider is then the LLM endpoint the process inherited (ANTHROPIC_BASE_URL / ANTHROPIC_MODEL,
    Codex's own variables) when it can be told, else the pane's provider, else the caller's name
    (outside any agent pane)
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Mapping

from .providers import NAMES

KNOWN = NAMES
CODEX_CHILD_ENV = ("CODEX_MANAGED_BY_NPM", "CODEX_MANAGED_PACKAGE_ROOT")   # set by the codex CLI for its children


def llm_from_env(env: Mapping[str, str]) -> str | None:
    base_url = env.get("ANTHROPIC_BASE_URL", "").lower()
    model = env.get("ANTHROPIC_MODEL", "").lower()
    if "deepseek" in base_url or model.startswith("deepseek"):
        return "deepseek"
    if env.get("CLAUDECODE"):
        return "claude" if not base_url or "anthropic.com" in base_url else None
    if any(env.get(key) for key in CODEX_CHILD_ENV):
        return "codex"
    if env.get("GEMINI_CLI") == "1":           # set by the gemini CLI for commands its shell tool runs
        return "gemini"
    return None


def pane_tag(env: Mapping[str, str]) -> str | None:
    """The pane's @aw_provider: `deepseek` on worker panes, `<name> — <cli>` on orchestrator panes."""
    pane = env.get("TMUX_PANE")
    if not pane:
        return None
    try:
        value = subprocess.run(["tmux", "show-options", "-p", "-t", pane, "-v", "@aw_provider"],
                               capture_output=True, text=True, timeout=5, check=False).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return None
    return value[-1] if value else None


def resolve(claimed: str | None, env: Mapping[str, str], tag: str | None) -> tuple[str | None, str]:
    """(provider, "") or (None, reason). `claimed` is what the caller said it is."""
    pane = env.get("AGENT_WORKFLOW_PROVIDER") or tag
    llm = llm_from_env(env)
    if claimed and pane and claimed != pane and claimed != llm:   # naming the real LLM is always fine
        return None, (f"provider mismatch: this pane is {pane} but the command says {claimed}. "
                      "The PR author is the LLM, not the CLI; do not override CROSS_REVIEW_AGENT/--agent.")
    if claimed and not pane and llm and claimed != llm:
        return None, f"provider mismatch: the LLM is {llm} but the command says {claimed}."
    provider = llm or pane or claimed
    if not provider:
        return None, "provider unknown: run inside an agent pane, or set CROSS_REVIEW_AGENT=" + "|".join(NAMES)
    if provider not in KNOWN:
        return None, f"unknown provider: {provider}"
    return provider, ""


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    claimed = args[0] if args and args[0] else None
    provider, reason = resolve(claimed, os.environ, pane_tag(os.environ))
    if provider is None:
        print(reason, file=sys.stderr)
        return 64
    print(provider)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
