"""`agent-workflow init`: set up a workspace in one step.

Looks at the workspace folder and prepares, showing everything before writing:
  1. cross-review targets (REPOS in cross-review/config.local.sh): the git repositories directly in the
     workspace whose origin is on GitHub. Missing ones are added; existing entries are kept.
  2. agents.yaml (the panes), when the workspace has none: one pane per AI CLI found on this machine,
     plus a shell pane.
Existing files are never overwritten (REPOS only gains lines). workflow.yaml is optional and not written:
its defaults are used until one is made.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

from .providers import installed_providers

ROOT = Path(__file__).resolve().parents[2]
GITHUB = re.compile(r"(?:^|[@/])github\.com(?::\d+)?[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$")
# config.local.sh is sourced by bash: only plain names and paths go into it (no quotes, $, backticks).
SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+\Z")
SAFE_GH = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\Z")
SAFE_PATH = re.compile(r"^[A-Za-z0-9._/ -]+\Z")
ENTRY = re.compile(r'^\s*"([^"|]*)\|([^"|]*)\|[^"]*"\s*$')


def home_relative(path: Path) -> str:
    home = str(Path.home())
    text = str(path)
    return "$HOME" + text[len(home):] if text == home or text.startswith(home + os.sep) else text


def workspace_repos(workspace: Path) -> list[dict[str, str]]:
    """Git clones directly in the workspace (worktrees and review worktrees are skipped)."""
    repos = []
    for child in sorted(p for p in workspace.iterdir() if p.is_dir()):
        if not (child / ".git").is_dir() or child.name.endswith("-agent-workflow-review"):
            continue                                   # a .git file means a worktree of another clone
        url = subprocess.run(["git", "-C", str(child), "remote", "get-url", "origin"],
                             capture_output=True, text=True, check=False).stdout.strip()
        match = GITHUB.search(url)
        if not match:
            continue
        if not (SAFE_NAME.match(child.name) and SAFE_GH.match(match.group(1)) and SAFE_PATH.match(str(child))):
            print(f"スキップ（名前やパスに使えない文字）: {child}", file=sys.stderr)
            continue
        if match:
            repos.append({"name": child.name, "gh": match.group(1), "path": child})
    return repos


def repos_block_span(text: str) -> tuple[int, int] | None:
    """(start, end) offsets of the lines inside `REPOS=(` ... `)`."""
    start = re.search(r"^REPOS=\(\s*$", text, re.M)
    if not start:
        return None
    end = re.search(r"^\)\s*$", text[start.end():], re.M)
    return (start.end() + 1, start.end() + end.start()) if end else None


def plan_config(config: Path, repos: list[dict[str, str]]) -> tuple[str | None, list[str]]:
    """New config text (None when nothing changes) and the REPOS lines to add."""
    example = ROOT / "cross-review" / "config.local.example.sh"
    text = config.read_text(encoding="utf-8") if config.is_file() else example.read_text(encoding="utf-8")
    span = repos_block_span(text)
    if span is None:
        raise SystemExit(f"REPOS=( ... ) が見つかりません: {config}")
    body = text[span[0]:span[1]]
    lines = body.splitlines()
    if not config.is_file():
        lines = []                                     # the example's me/... lines are only a template
    known = {m.group(2) for m in (ENTRY.match(line) for line in lines) if m}
    added = []
    for repo in repos:
        if repo["gh"] in known:
            continue
        path = home_relative(repo["path"])
        added.append(f'  "{repo["name"]}|{repo["gh"]}|{path}|{path}-agent-workflow-review"')
    if not added and (config.is_file() or not repos):
        return None, []                                # no GitHub repo and no config: write nothing
    new_body = "\n".join(lines + added) + "\n"
    return text[:span[0]] + new_body + text[span[1]:], added


def plan_agents_yaml(workspace: Path) -> str | None:
    if (workspace / "agents.yaml").exists():
        return None
    providers = installed_providers()
    panes = [f"  - name: pane{i}\n    cli: {name}\n" for i, name in enumerate(providers, 1)]
    panes.append(f"  - name: pane{len(providers) + 1}\n    cli: none\n    role: shell\n")
    return ("# agent-workflow の pane（agent-workflow init が作成）。cli: は claude・codex・deepseek・none\n"
            "agents:\n" + "".join(panes))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-workflow init", description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", default=".", help="workspace folder (default: current folder)")
    parser.add_argument("--yes", action="store_true", help="write without asking")
    args = parser.parse_args(argv)
    workspace = Path(args.workspace).expanduser().resolve()
    config = Path(os.environ.get("CROSS_REVIEW_CONFIG") or ROOT / "cross-review" / "config.local.sh")

    repos = workspace_repos(workspace)
    new_config, added = plan_config(config, repos)
    agents_yaml = plan_agents_yaml(workspace)

    print(f"workspace: {workspace}")
    print(f"GitHub の repo: {len(repos)} 個（{', '.join(r['name'] for r in repos) or 'なし'}）")
    if not repos and not config.is_file():
        print("cross-review の対象が無いので config.local.sh は作りません（GitHub の repo を workspace に clone してから再実行）")
    if new_config is not None:
        verb = "に足す" if config.is_file() else "を作る"
        print(f"\n[cross-review の対象] {config} {verb}:")
        print("\n".join(added) if added else "  （足す repo なし）")
    else:
        print("\n[cross-review の対象] 変更なし（全部登録済み）")
    if agents_yaml is not None:
        print(f"\n[pane] {workspace / 'agents.yaml'} を作る:\n{agents_yaml}")
    else:
        print("\n[pane] agents.yaml はあるので変えない")
    if new_config is None and agents_yaml is None:
        print("\nやることはありません。")
        return 0

    if not args.yes:
        if not sys.stdin.isatty():
            print("\n書くには --yes を付けて実行してください。")
            return 1
        if input("\nこの内容で書きますか？ [y/N] ").strip().lower() not in {"y", "yes"}:
            print("何も書きませんでした。")
            return 1
    if new_config is not None:
        config.write_text(new_config, encoding="utf-8")
        print(f"書きました: {config}")
    if agents_yaml is not None:
        (workspace / "agents.yaml").write_text(agents_yaml, encoding="utf-8")
        print(f"書きました: {workspace / 'agents.yaml'}")
    print("\n次: agent-workflow check → agent-workflow agent orch"
          "（テストを走らせたい repo は config.local.sh の test_cmds_for に書く）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
