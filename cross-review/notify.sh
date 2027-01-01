#!/usr/bin/env bash
# notify.sh — inbox に未通知のレビューがあるエージェントへ、手すきのときだけ 1 行送る。
#
# 「手すき」= 作業中の表示が無く、入力欄が空（codex の薄字の placeholder は空とみなす）。
# 作業中・入力中・ダイアログ表示中は送らない。cron の watch.sh が数分おきに呼ぶので、
# 次の巡回で手すきになっていれば届く。送ったポインタには .notified（中身は送った先のエージェントの PID）を付けて
# 二度送らない。ただしその PID がもう無い（セッションを閉じた・再起動した）なら、新しいセッションに送り直す。
set -uo pipefail
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
# shellcheck source=config.sh
source "$here/config.sh"
log() { echo "[notify] $*" >&2; }
[[ "${NOTIFY:-1}" == 1 ]] || exit 0

# コマンド行の先頭（bash 経由なら次の語）が deepseek か。固定パスに依存しない。
is_deepseek_cmd() {
  local args="${1:-}" first rest
  # 解決済みの起動スクリプトと一致すれば確実（パスに空白があっても効く）
  if [[ -n "${DEEPSEEK_LAUNCHER:-}" && "$args" == *"$DEEPSEEK_LAUNCHER"* ]]; then
    return 0
  fi
  read -r first rest <<<"$args"
  case "${first##*/}" in
    bash|sh|dash|zsh|node|python|python3|perl|ruby) read -r first rest <<<"${rest:-}" ;;
  esac
  [[ "${first##*/}" == deepseek ]]
}

is_codex_cmd() {
  local args="${1:-}" first rest
  read -r first rest <<<"$args"
  case "${first##*/}" in
    bash|sh|dash|zsh|node|python|python3|perl|ruby) read -r first rest <<<"${rest:-}" ;;
  esac
  [[ "${first##*/}" == codex || "${first##*/}" == codex.js ]]
}

# DeepSeek's launcher intentionally replaces itself with Claude Code, so the
# executable name alone is not enough to identify the provider. Read only the
# provider identity variables from the child environment; never log the values.
process_provider() {
  local pid="$1" entry env_root="${NOTIFY_PROC_ROOT:-/proc}"
  [[ -r "$env_root/$pid/environ" ]] || return 1
  while IFS= read -r -d '' entry; do
    case "$entry" in
      CROSS_REVIEW_AGENT=?*|AGENT_WORKFLOW_PROVIDER=?*) echo "${entry#*=}"; return 0 ;;
    esac
  done < "$env_root/$pid/environ"
  return 1
}

# エージェントのプロセス（pane のシェルの子）を探し、"pane_id agent_pid" を出す
panes_of() {
  local want="$1"
  tmux list-panes -a -F '#{pane_id} #{pane_pid} #{@aw_role}' 2>/dev/null | while read -r id spid role; do
    # The orchestrator has its own provider panes; inbox notices belong to workers.
    [[ "$role" == provider || "$role" == orchestrator || "$role" == monitor ]] && continue
    ps -o pid=,args= --ppid "$spid" 2>/dev/null | while read -r cpid args; do
      provider="$(process_provider "$cpid" || true)"
      case "$want" in
        codex)    if [[ -n "$provider" ]]; then [[ "$provider" == codex ]] && echo "$id $cpid"; elif is_codex_cmd "$args"; then echo "$id $cpid"; fi ;;
        deepseek) if [[ -n "$provider" ]]; then [[ "$provider" == deepseek ]] && echo "$id $cpid"; elif is_deepseek_cmd "$args"; then echo "$id $(ps -o pid= --ppid "$cpid" | head -1 | tr -d ' ')"; fi ;;
        *)        if [[ -n "$provider" ]]; then [[ "$provider" == "$want" ]] && echo "$id $cpid"; elif [[ "$args" == "$want" || "$args" == "$want "* ]]; then echo "$id $cpid"; fi ;;
      esac
    done
  done
}

# 0 = 手すき（送ってよい）
pane_is_idle() {
  tmux capture-pane -e -p -t "$1" 2>/dev/null | python3 -c '
import re, sys
raw = sys.stdin.read().splitlines()
ansi = re.compile(r"\x1b\[[0-9;]*m")
plain = [ansi.sub("", l) for l in raw]
# 入力行 = 最後の › (codex) か ❯ (Claude Code) か "> " (gemini) で始まる行
idx = max((i for i, l in enumerate(plain) if l.lstrip().startswith(("›", "❯", "> "))), default=-1)
if idx < 0:
    sys.exit(1)                      # 入力欄が見えない（ダイアログ中など）
# 入力欄の中身: 薄字（ESC[2m … ESC[0m/22m）の placeholder を除いてから空か判定
line = re.sub(r"\x1b\[2m.*?(\x1b\[0m|\x1b\[22m|$)", "", raw[idx])
text = ansi.sub("", line).strip()[1:].strip()
if text.startswith("Type your message or @path/to/file"):   # gemini の placeholder（色が薄字でないこともある）
    text = ""
if text:
    sys.exit(1)                      # 人が入力中
around = "\n".join(plain[max(0, idx - 5):])
if "esc to interrupt" in around or "esc to cancel" in around:   # codex / 旧 Claude Code / gemini の作業中表示
    sys.exit(1)
if re.search(r"…\s*\((\d+[hms]\s*)+", around):   # Claude Code の作業中スピナー「…(39s ·」
    sys.exit(1)
sys.exit(0)
'
}

# repo の pane を選ぶ: repo のあるフォルダ（repo と worktree の親 = その project）の中にいる pane だけ。
# パスは実パス（symlink 解決済み）で比べる。cwd を読めない pane・repo の分からない通知は送らない
# （別 project の pane へ届かないように。届かないものは保留して次の巡回で再試行）。
repo_src() {
  local entry n s
  for entry in "${REPOS[@]}"; do IFS='|' read -r n _ s _ <<<"$entry"; [[ "$n" == "$1" ]] && { echo "$s"; return; }; done
}
pick_pane() {
  local agent="$1" repo="$2" best="" src scope cwd id pid
  src="$(repo_src "$repo")"
  [[ -n "$src" ]] || return 0
  src="$(readlink -f "$src" 2>/dev/null || echo "$src")"
  scope="$(dirname "${src%/}")/"
  while read -r id pid; do
    [[ -n "$id" ]] || continue
    cwd="$(readlink -e "${NOTIFY_PROC_ROOT:-/proc}/$pid/cwd" 2>/dev/null || true)"
    [[ -n "$cwd" && "$cwd/" == "$scope"* ]] || continue
    [[ -z "$best" ]] && best="$id $pid"
    if [[ "$cwd/" == "$src/"* ]]; then best="$id $pid"; break; fi   # repo の中にいる pane を優先
  done < <(panes_of "$agent")
  echo "$best"
}

# ポインタ名 "<repo>-pr<N>-..." の repo（REPOS の名前で一番長く一致するもの）
repo_of_pointer() {
  local base entry n found=""
  base="$(basename "$1")"
  for entry in "${REPOS[@]}"; do IFS='|' read -r n _ _ _ <<<"$entry"
    [[ "$base" == "$n-pr"* && ${#n} -gt ${#found} ]] && found="$n"
  done
  echo "$found"
}

# 送ってよいポインタ: まだ送っていない、または送った先のエージェントのプロセスがもう無い
needs_notice() {
  local f="$1" pid
  [[ -e "$f.notified" ]] || return 0
  pid="$(cat "$f.notified" 2>/dev/null)"
  [[ "$pid" =~ ^[0-9]+$ && ! -d "/proc/$pid" ]]   # 中身が空（以前の形式）は送り済みとみなす
}

# shellcheck source=../agent-notify/providers.sh
source "$here/../agent-notify/providers.sh"
for agent in $(provider_names); do
  dir="$INBOX_DIR/$agent"; [[ -d "$dir" ]] || continue
  mapfile -t fresh < <(find "$dir" -maxdepth 1 -name '*.txt' 2>/dev/null | sort | while read -r f; do needs_notice "$f" && echo "$f"; done)
  [[ ${#fresh[@]} -gt 0 ]] || { rm -f "$STATE_DIR/notify-$agent-missing-pane"*; continue; }
  # repo ごとに分け、その repo の project の pane にだけ、その repo の分を送る
  declare -A by_repo=()
  for f in "${fresh[@]}"; do r="$(repo_of_pointer "$f")"; by_repo["${r:-?}"]+="$f"$'\n'; done
  for repo in "${!by_repo[@]}"; do
    mapfile -t group < <(printf '%s' "${by_repo[$repo]}" | sed '/^$/d')
    missing_state="$STATE_DIR/notify-$agent-missing-pane-${repo//[^A-Za-z0-9_.-]/_}"
    pane=""; agent_pid=""
    [[ "$repo" == "?" ]] || read -r pane agent_pid <<<"$(pick_pane "$agent" "$repo")"
    if [[ -z "$pane" ]]; then
      # Report a stable missing pane once per 30 minutes, or when the pending count changes.
      # The inbox pointers remain untouched so a later worker session can receive them.
      mkdir -p "$STATE_DIR"
      prior_count=""; prior_time=0
      [[ ! -f "$missing_state" ]] || read -r prior_count prior_time < "$missing_state" || true
      now="$(date +%s)"
      if [[ "$prior_count" != "${#group[@]}" || ! "$prior_time" =~ ^[0-9]+$ || $((now - prior_time)) -ge 1800 ]]; then
        if [[ "$repo" == "?" ]]; then
          log "$agent: REPOS に無い repo のレビュー — 保留 ${#group[@]} 件（config.local.sh の REPOS を確認）"
        else
          log "$agent: $repo の project に pane が見つからない（起動していない）— 保留 ${#group[@]} 件"
        fi
        printf '%s %s\n' "${#group[@]}" "$now" > "$missing_state"
      fi
      continue
    fi
    rm -f "$missing_state"
    if ! pane_is_idle "$pane"; then log "$agent ($pane): 作業中か入力中 — 次の巡回で再試行"; continue; fi
    msg="cross-review: ${INBOX_DIR/#$HOME/~}/$agent/ にレビューが ${#group[@]} 件届きました。主taskを維持し、作業の区切りで ${CROSS_REVIEW_HOME/#$HOME/~}/PROTOCOL.md の「レビューを受け取る」に従って対応してください。"
    tmux send-keys -t "$pane" -l "$msg"
    sleep "${SENDTMUX_DELAY_SECONDS:-1}"
    tmux send-keys -t "$pane" Enter
    for f in "${group[@]}"; do echo "$agent_pid" > "$f.notified"; done
    log "$agent ($pane): 通知しました（${#group[@]} 件）"
  done
  unset by_repo
done
