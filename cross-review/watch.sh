#!/usr/bin/env bash
# watch.sh — 開いている PR を 1 巡して、未レビューの head だけ cross-review.sh に渡す。
# cross-review.sh はPRごとにworktree/lockを持つため、同じrepoの独立PRも並列に進む。
# 常駐はしない。cron / systemd timer から数分おきに呼ぶ（README 参照）。
set -uo pipefail
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
# shellcheck source=config.sh
source "$here/config.sh"
# cron は PATH が最小なので、gh / claude / codex(nvm) / node を明示する
if [[ -z "$EXTRA_PATH" ]]; then
  EXTRA_PATH="$(ls -d "$HOME"/.nvm/versions/node/*/bin 2>/dev/null | sort -V | tail -1)"
fi
export PATH="$HOME/.local/bin${EXTRA_PATH:+:$EXTRA_PATH}:/usr/local/bin:/usr/bin:/bin:$PATH"
mkdir -p "$STATE_DIR"
export CR_STATE_DIR="$STATE_DIR"
exec 8>"$STATE_DIR/watch.lock"
flock -n 8 || { echo "[watch] another pass is running"; exit 0; }

cooldown="$(python3 "$here/pr_metadata.py" --cooldown-remaining 2>/dev/null || echo 0)"
if [[ "$cooldown" =~ ^[1-9][0-9]*$ ]]; then
  cooldown_reason="$(python3 "$here/pr_metadata.py" --cooldown-reason 2>/dev/null || echo github_api)"
  case "$cooldown_reason" in
    rate_limit) cooldown_label="rate-limit" ;;
    request_timeout) cooldown_label="request-timeout" ;;
    *) cooldown_label="" ;;
  esac
  if [[ -n "$cooldown_label" ]]; then
    echo "[watch] GitHub API $cooldown_label cooldown active (${cooldown}s); PR polling suppressed"
  else
    echo "[watch] GitHub API cooldown active (${cooldown}s); PR polling suppressed"
  fi
  "$here/notify.sh" || true
  exit 0
fi

for entry in "${REPOS[@]}"; do
  IFS='|' read -r name gh_repo _ _ <<<"$entry"
  declare -A seen_prs=()
  while read -r pr; do
    [[ "$pr" =~ ^[0-9]+$ ]] || continue
    seen_prs["$pr"]=1
    # Do not keep watch.lock until the AI reviewers finish. cross-review.sh owns
    # the per-PR lock and bounded global review slots; the next cron pass can
    # therefore discover newly opened PRs immediately.
    "$here/cross-review.sh" "$name" "$pr" 8>&- &
  done < <(python3 "$here/pr_list.py" "$gh_repo" open --exclude-drafts --exclude-label no-cross-review)
  # A PR can close or advance to a new head while its review comment is pending.
  # Local markers let the saved report be delivered even though it is no longer
  # present in the open-PR list. cross-review.sh handles only the pending post.
  for pending in "$STATE_DIR/$name-"*-*.comment-pending; do
    [[ -f "$pending" ]] || continue
    pending_key="${pending##*/}"
    pending_key="${pending_key#"$name-"}"
    pending_pr="${pending_key%%-*}"
    [[ "$pending_pr" =~ ^[0-9]+$ && -z "${seen_prs[$pending_pr]:-}" ]] || continue
    seen_prs["$pending_pr"]=1
    "$here/cross-review.sh" "$name" "$pending_pr" 8>&- &
  done
  unset seen_prs
done

# 未通知のレビューを、手すきのエージェントに届ける（前の巡回で作業中だった分も）
"$here/notify.sh" || true
