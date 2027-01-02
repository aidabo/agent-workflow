#!/usr/bin/env bash
# この checkout（cron が動かす agent-workflow）を origin/main に早送りする。
# main にいて、git 管理のファイルに手の変更が無いときだけ。それ以外は 1 行知らせて何もしない。
# 既定は手動（何もしない）。使うときだけ AGENT_WORKFLOW_SELF_UPDATE=1（config.local.sh）。observe（5 分ごとの cron）の最後に呼ばれる。
# 既定を手動にしているのは、agent がまちがって共有の checkout で作業した跡を、人が見て直せるようにするため。
set -uo pipefail

[[ "${AGENT_WORKFLOW_SELF_UPDATE:-}" == "1" ]] || exit 0
root="${1:-$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)}"
git -C "$root" rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 0

branch="$(git -C "$root" symbolic-ref --short -q HEAD || true)"
git -C "$root" fetch -q origin "+refs/heads/main:refs/remotes/origin/main" 2>/dev/null \
  || { echo "[self-update] origin main を取れない — 次の回に再試行"; exit 0; }
if ! behind="$(git -C "$root" rev-list --count HEAD..origin/main 2>/dev/null)"; then
  echo "[self-update] $root で origin/main と比べられない — 更新しない"; exit 0
fi
[[ "$behind" == "0" ]] && exit 0

if [[ "$branch" != "main" ]]; then
  echo "[self-update] $root は main でない（$branch）— 更新しない（main より $behind 件遅れ）"; exit 0
fi
if ! git -C "$root" diff --quiet || ! git -C "$root" diff --cached --quiet; then
  echo "[self-update] $root に手の変更がある — 更新しない（main より $behind 件遅れ。git status を見る）"; exit 0
fi
if ! git -C "$root" merge-base --is-ancestor HEAD origin/main; then
  echo "[self-update] $root を早送りできない（main に独自の commit がある）— 更新しない"; exit 0
fi
if err="$(git -C "$root" merge --ff-only -q origin/main 2>&1)"; then
  echo "[self-update] $root を更新しました（$behind 件、$(git -C "$root" log -1 --format=%h)）"
else
  echo "[self-update] $root を更新できない — $(printf '%s' "$err" | grep -v '^\s*$' | head -1)"
fi
exit 0
