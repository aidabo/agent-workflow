#!/usr/bin/env bash
# install.sh — cross-review をこのマシンで動かす準備をする。何度実行してもよい。
#
#   install.sh              cron の巡回（2 分ごとに watch.sh、CR_WATCH_CRON_MINUTES）を入れ、足りないものを確認して表示する
#   install.sh --check      確認だけ（何も変えない）
#   install.sh --uninstall  cron の巡回を外す（レビュー結果・設定は残す）。agent 起動時の自動登録も止まる
#   install.sh --ensure     agent 起動時に使う: この clone の巡回行があれば何もしない（分の設定は変えない）。無ければ入れる
#
# パスの設定は要らない: この install.sh の場所から watch.sh の場所を決める（どこに clone してもよい）。
# このruntimeのmarker付き行と、このcloneの旧watch.sh行だけを更新する。別runtimeのcron行は触らない。
# 変える前のcrontabは ~/.cache/agent-workflow/cross-review/crontab.bak.<日時> に残す。
set -uo pipefail
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
mode="install"
cron_failed=0
case "${1:-}" in
  "") ;;
  --check) mode="check" ;;
  --uninstall) mode="uninstall" ;;
  --ensure) mode="ensure" ;;     # agent start: quiet when the exact line is there, else install
  -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
  *) echo "unknown option: $1 (use --check, --ensure or --uninstall)" >&2; exit 1 ;;
esac

if [[ -t 1 ]]; then G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; B=$'\e[1m'; Z=$'\e[0m'; else G=""; Y=""; R=""; B=""; Z=""; fi
ok()   { echo "  ${G}✓${Z} $*"; }
warn() { echo "  ${Y}!${Z} $*"; problems=$((problems + 1)); }
bad()  { echo "  ${R}✗${Z} $*"; problems=$((problems + 1)); }
problems=0

cache="$HOME/.cache/agent-workflow/cross-review"
log="$cache/watch.log"
cron_marker="# agent-workflow-cross-review-watch"
cron_path="${here/#$HOME/\$HOME}/watch.sh"
cron_path_abs="$here/watch.sh"
if [[ "$here" == *"'"* ]]; then
  bad "cross-review path contains a single quote; move the checkout before installing cron"
  exit 1
fi
# $HOME の下なら "$HOME/..." と書く（cron の sh が展開する。ホームの場所が変わっても読みやすく、同じ行になる）
# cron does not read .profile/.bashrc. Use a login shell so user-scoped
# provider credentials and PATH configuration are available without copying
# secrets into crontab.
# 巡回の間隔（分）。毎分だと 10 repo の PR 一覧で 1 時間 600 回になるので、既定は 2 分（agent-workflow #260 の計画 S1）
watch_minutes="${CR_WATCH_CRON_MINUTES:-2}"
if ! [[ "$watch_minutes" =~ ^[1-9][0-9]?$ ]] || (( watch_minutes > 59 )); then
  bad "CR_WATCH_CRON_MINUTES must be 1-59 (got: $watch_minutes)"
  exit 1
fi
if (( watch_minutes == 1 )); then cron_minute="*"; else cron_minute="*/$watch_minutes"; fi
cron_line="$cron_minute * * * * bash -lic '${here/#$HOME/\$HOME}/watch.sh >> \$HOME/.cache/agent-workflow/cross-review/watch.log 2>&1' $cron_marker"

# ── cron ─────────────────────────────────────────────────────
current_crontab() { crontab -l 2>/dev/null || true; }
without_own_cron() {
  current_crontab | grep -vF "$cron_marker" | grep -vF "$cron_path" | grep -vF "$cron_path_abs" || true
}
if [[ "$mode" == "ensure" ]]; then
  # Same clone's watch.sh with our marker: keep it, whatever minutes CR_WATCH_CRON_MINUTES gave it.
  if current_crontab | grep -F "$cron_marker" | grep -Fq "${here/#$HOME/\$HOME}/watch.sh"; then exit 0; fi
  mode="install"
  echo "[agent-workflow] cross-review の cron が無いか古いので入れ直します（元の crontab は $cache に保存）"
fi
write_crontab() {   # stdin → crontab（crontab <file> は長いパスを切り詰めるので stdin で渡す）
  mkdir -p "$cache"
  current_crontab > "$cache/crontab.bak.$(date +%Y%m%d%H%M%S)"
  crontab -
}

if [[ "$mode" == "uninstall" ]]; then
  echo "${B}cross-review: uninstall${Z}"
  mkdir -p "$HOME/.cache/agent-workflow" && touch "$HOME/.cache/agent-workflow/cron-off"   # agent start no longer re-installs it
  if current_crontab | grep -qF "$cron_marker" || current_crontab | grep -qF "$cron_path" || current_crontab | grep -qF "$cron_path_abs"; then
    without_own_cron | write_crontab && ok "agent-workflowのcron巡回を外しました（前のcrontabは $cache/crontab.bak.* ）"
  else
    ok "cron に巡回は入っていません"
  fi
  echo "  レビュー結果・設定（config.local.sh）・状態（$cache）はそのまま残しています。"
  exit 0
fi

echo "${B}cross-review: ${mode}${Z}  ($here)"

echo "${B}cron${Z}"
if ! command -v crontab >/dev/null 2>&1; then
  bad "crontab がありません（Debian/Ubuntu: sudo apt install cron）"; cron_failed=1
elif current_crontab | grep -qxF "$cron_line"; then
  ok "巡回は入っています: $cron_line"
elif [[ "$mode" == "check" ]]; then
  if current_crontab | grep -qF "$cron_marker"; then
    warn "agent-workflowの巡回行が古い／別の場所を指しています（install.sh で入れ直せます）: $(current_crontab | grep -F "$cron_marker")"
  elif current_crontab | grep -qF "$cron_path" || current_crontab | grep -qF "$cron_path_abs"; then
    warn "markerなしの旧agent-workflow巡回行があります（install.shで入れ直せます）: $(current_crontab | grep -F "$cron_path" || current_crontab | grep -F "$cron_path_abs")"
  else
    warn "巡回が入っていません（install.sh で入ります）"
  fi
else
  mkdir -p "$cache"
  { without_own_cron; echo "$cron_line"; } | write_crontab \
    && ok "巡回を入れました（${watch_minutes} 分ごと）: $cron_line" || { bad "crontab に書けませんでした"; cron_failed=1; }
  rm -f "$HOME/.cache/agent-workflow/cron-off"
fi
if pgrep -x cron >/dev/null 2>&1 || pgrep -x crond >/dev/null 2>&1; then
  ok "cron は動いています"
else
  bad "cron が動いていません（sudo service cron start。WSL は /etc/wsl.conf の [boot] systemd=true で自動起動）"
fi
if grep -qi microsoft /proc/version 2>/dev/null && ! grep -Eq '^\s*systemd\s*=\s*true' /etc/wsl.conf 2>/dev/null; then
  warn "WSL: /etc/wsl.conf に [boot] systemd=true が無いので、WSL を起動し直すと cron が止まったままになります"
fi

# ── 設定 ─────────────────────────────────────────────────────
echo "${B}設定${Z}"
if [[ ! -f "$here/config.local.sh" ]]; then
  if [[ "$mode" == "install" ]]; then
    cp "$here/config.local.example.sh" "$here/config.local.sh"
    warn "config.local.sh を作りました（ひな形）。対象リポジトリ（REPOS）とテストを書いてください: $here/config.local.sh"
  else
    warn "config.local.sh がありません（install.sh でひな形が作られます）"
  fi
fi
# shellcheck source=config.sh
source "$here/config.sh"
if [[ ${#REPOS[@]} -eq 0 ]]; then
  bad "REPOS が空です（config.local.sh）"
fi
reviewers_used=""
for entry in "${REPOS[@]}"; do
  IFS='|' read -r name gh_repo src wt <<<"$entry"
  if [[ "$gh_repo" == me/* ]]; then
    warn "$name: ひな形のままです（config.local.sh の REPOS を書き換えてください）"
  elif [[ ! -d "$src/.git" && ! -f "$src/.git" ]]; then
    bad "$name: 作業ツリーがありません: $src"
  else
    ok "$name ($gh_repo) — 作業ツリー $src、結果は $(report_dir_for "$src")"
  fi
done
# shellcheck source=../agent-notify/providers.sh
source "$here/../agent-notify/providers.sh"
for a in $(provider_names) unknown; do reviewers_used+=" $(reviewers_for "$a")"; done

# ── 道具とログイン ─────────────────────────────────────────────
echo "${B}道具とログイン${Z}"
for cmd in git gh python3 flock tmux timeout; do
  command -v "$cmd" >/dev/null 2>&1 && ok "$cmd" || bad "$cmd がありません"
done
if command -v gh >/dev/null 2>&1; then
  gh auth status >/dev/null 2>&1 && ok "gh にログイン済み" || bad "gh にログインしていません（gh auth login）"
fi
# cron は PATH が最小なので、watch.sh と同じ PATH で探す
cron_path="$HOME/.local/bin${EXTRA_PATH:+:$EXTRA_PATH}"
[[ -z "$EXTRA_PATH" ]] && cron_path+=":$(nvm_default_bin)"
cron_path+=":/usr/local/bin:/usr/bin:/bin"
for r in claude codex gemini; do
  [[ " $reviewers_used " == *" $r "* ]] || continue
  if PATH="$cron_path" command -v "$r" >/dev/null 2>&1; then
    ok "$r（cron からも見つかる）"
  elif command -v "$r" >/dev/null 2>&1; then
    if [[ -z "$EXTRA_PATH" ]]; then hint="nvm なら nvm alias default をその版にする。ほかは config.local.sh の EXTRA_PATH に $(dirname "$(command -v "$r")") を足す"
    else hint="config.local.sh の EXTRA_PATH に $(dirname "$(command -v "$r")") を足す"; fi
    warn "$r は今のシェルにはあるが cron からは見つからない（$hint）"
  else
    bad "$r がありません（レビュアーに使っています）"
  fi
done
if [[ " $reviewers_used " == *" deepseek "* ]]; then
  # cron（watch.sh）と同じ PATH で config.sh を読み直し、そこで解決できるか確かめる。
  # 今のシェルの DEEPSEEK_LAUNCHER（.bashrc などで export したもの）は cron には無いので、
  # 引き継がせない。cron と同じく config.local.sh と PATH だけで判断する。
  cron_launcher="$(env -u DEEPSEEK_LAUNCHER PATH="$cron_path" bash -c '
    set -u
    source "$1/config.sh"
    printf "%s" "${DEEPSEEK_LAUNCHER:-}"
  ' _ "$CROSS_REVIEW_HOME" 2>/dev/null)"
  if [[ -n "$cron_launcher" && -f "$cron_launcher" ]]; then
    ok "deepseek の起動スクリプト: $cron_launcher（cron からも見つかる）"
  elif [[ -n "${DEEPSEEK_LAUNCHER:-}" && -f "$DEEPSEEK_LAUNCHER" ]]; then
    warn "deepseek は今のシェルにはあるが cron からは見つからない（config.local.sh の EXTRA_PATH に $(dirname "$DEEPSEEK_LAUNCHER") を足すか、DEEPSEEK_LAUNCHER を絶対パスで指定）"
  else
    warn "deepseek の起動スクリプトが見つかりません（PATH に deepseek を置くか、config.local.sh で DEEPSEEK_LAUNCHER=/path/to/deepseek を指定。使わないなら reviewers_for から外す）"
  fi
fi
echo "  （claude・codex・gemini のログイン状態は確認できないので、それぞれ一度起動してログインしておいてください）"

echo
if [[ $problems -eq 0 ]]; then
  echo "${G}${B}準備できています。${Z} 状態は status.sh、監視セッションは agent-notify/monitor.sh（yarn monitor）で見られます。"
else
  echo "${Y}${B}確認が必要なものが ${problems} 件あります（上の ! と ✗）。${Z}"
fi
exit $cron_failed   # 1 only when the cron line could not be written
