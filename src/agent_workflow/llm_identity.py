"""Which LLM provider is really behind this process (the PR author), not which CLI runs it.

The same CLI can run different LLMs: the claude CLI runs DeepSeek's model when its launcher points
ANTHROPIC_BASE_URL at DeepSeek. A model running inside the claude CLI also tends to call itself
"claude", so a provider name typed in a command (CROSS_REVIEW_AGENT=claude ...) is not trusted on its own.

Sources, strongest first:
  1. the LLM endpoint this process inherited from its CLI (ANTHROPIC_BASE_URL / ANTHROPIC_MODEL, CODEX_*)
  2. the pane's job tag (@aw_provider, set by `agent-workflow start` / `tag-pane`)
  3. AGENT_WORKFLOW_PROVIDER (exported into the pane by start)
A name given by the caller (CROSS_REVIEW_AGENT or --agent) must agree with whichever of these exist.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Mapping

KNOWN = ("claude", "codex", "deepseek")


def llm_from_env(env: Mapping[str, str]) -> str | None:
    base_url = env.get("ANTHROPIC_BASE_URL", "").lower()
    model = env.get("ANTHROPIC_MODEL", "").lower()
    if "deepseek" in base_url or model.startswith("deepseek"):
        return "deepseek"
    if any(key.startswith("CODEX_") for key in env) and not env.get("CLAUDECODE"):
        return "codex"
    if env.get("CLAUDECODE") and (not base_url or "anthropic.com" in base_url):
        return "claude"
    return None


def pane_tag(env: Mapping[str, str]) -> str | None:
    pane = env.get("TMUX_PANE")
    if not pane:
        return None
    try:
        value = subprocess.run(["tmux", "show-options", "-p", "-t", pane, "-v", "@aw_provider"],
                               capture_output=True, text=True, timeout=5, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return value or None


def resolve(claimed: str | None, env: Mapping[str, str], tag: str | None) -> tuple[str | None, str]:
    """(provider, "") or (None, reason). `claimed` is what the caller said it is."""
    sources = [("LLM endpoint", llm_from_env(env)), ("pane tag @aw_provider", tag),
               ("AGENT_WORKFLOW_PROVIDER", env.get("AGENT_WORKFLOW_PROVIDER") or None)]
    found = [(label, value) for label, value in sources if value]
    if not found:
        if claimed in KNOWN:
            return claimed, ""                              # outside any agent pane: the caller's word only
        return None, "provider unknown: run inside an agent pane, or set CROSS_REVIEW_AGENT=claude|codex|deepseek"
    provider = found[0][1]
    disagree = [f"{label}={value}" for label, value in found if value != provider]
    if claimed and claimed != provider:
        disagree.append(f"claimed={claimed}")
    if disagree:
        return None, (f"provider mismatch: {found[0][0]}={provider}, " + ", ".join(disagree)
                      + ". The PR author is the LLM, not the CLI; do not override CROSS_REVIEW_AGENT/--agent.")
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
