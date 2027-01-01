"""`agent-workflow skills install`: make the workspace's skills available to every agent CLI.

Finds `skills/<name>/SKILL.md` in the git repositories directly inside the workspace (e.g. 90-ghost-skill)
and links each skill folder into the skill folder of each installed CLI (~/.claude/skills, ~/.codex/skills).
Links, not copies: improving a skill in its repository takes effect at once. Shows the plan before
writing; a skill of the same name that is not a link into this workspace is left alone.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

# CLI -> its user skill folder. Add a CLI here when it reads SKILL.md folders.
SKILL_HOMES = {"claude": ".claude/skills", "codex": ".codex/skills"}


def workspace_skills(workspace: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for repo in sorted(p for p in workspace.iterdir() if (p / ".git").is_dir()):
        for skill_md in sorted(repo.glob("skills/*/SKILL.md")):
            found.setdefault(skill_md.parent.name, skill_md.parent)    # first repository wins
    return found


def plan_links(skills: dict[str, Path], home: Path, workspace: Path) -> list[tuple[str, Path, Path, str]]:
    """(name, link, target, action) where action is add / ok / update / skip."""
    rows = []
    for cli, rel in SKILL_HOMES.items():
        if not shutil.which(cli):
            continue
        folder = home / rel
        for name, target in skills.items():
            link = folder / name
            if link.is_symlink():
                current = link.resolve()
                if current == target.resolve():
                    action = "ok"
                elif current.is_relative_to(workspace):
                    action = "update"              # our older link (another repository of this workspace)
                else:
                    action = "skip"                # the user's own link elsewhere
            elif link.exists():
                action = "skip"                    # the user's own skill of that name
            else:
                action = "add"
            rows.append((name, link, target, action))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-workflow skills install", description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", default=os.environ.get("AGENT_WORKFLOW_WORKSPACE") or ".")
    parser.add_argument("--yes", action="store_true", help="write without asking")
    parser.add_argument("--quiet", action="store_true",
                        help="for `agent` start: add/update links without asking, print only what changed")
    args = parser.parse_args(argv)
    workspace = Path(args.workspace).expanduser().resolve()
    skills = workspace_skills(workspace)
    rows = plan_links(skills, Path.home(), workspace)
    if args.quiet:
        todo = [row for row in rows if row[3] in {"add", "update"}]
        for _, link, target, _ in todo:
            link.parent.mkdir(parents=True, exist_ok=True)
            if link.is_symlink():
                link.unlink()
            link.symlink_to(target, target_is_directory=True)
        if todo:
            names = sorted({row[0] for row in todo})
            print(f"[agent-workflow] skill を {len(names)} 個入れました（{', '.join(names)}）。起動する CLI から使えます。")
        return 0
    print(f"workspace: {workspace}")
    print(f"skill: {len(skills)} 個（{', '.join(skills) or 'なし'}）")
    labels = {"add": "入れる", "update": "付け替える", "ok": "入っている", "skip": "同じ名前の別の skill があるので変えない"}
    for name, link, target, action in rows:
        print(f"  {labels[action]}: {link} → {target}")
    todo = [row for row in rows if row[3] in {"add", "update"}]
    if not todo:
        print("やることはありません。")
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            print("書くには --yes を付けて実行してください。")
            return 1
        if input("この内容で入れますか？ [y/N] ").strip().lower() not in {"y", "yes"}:
            print("何も変えませんでした。")
            return 1
    for _, link, target, _ in todo:
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink():
            link.unlink()
        link.symlink_to(target, target_is_directory=True)
    print(f"{len(todo)} 件入れました。CLI を起動し直すと使えます。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
