#!/usr/bin/env bash
# tmux/install.sh — agent-workflow 向けの tmux 設定を入れる
#
#   bash tmux/install.sh          入れる（Oh my tmux が無ければ入れ、2 つのファイルにリンクを張る）
#   bash tmux/install.sh --check  何も変えず、足りないものだけを表示する
#
# 環境変数
#   OH_MY_TMUX_DIR  Oh my tmux を clone する場所（既定 ~/.local/share/oh-my-tmux）
#   OH_MY_TMUX_REPO clone 元（既定 https://github.com/gpakosz/.tmux.git）
#   HELPER_BIN_DIR  ヘルパーを置く場所（既定 ~/.local/bin。tmux.conf.local はここを呼ぶ）
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
check_only=0
case "${1:-}" in
  --check) check_only=1 ;;
  "") ;;
  -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
  *) echo "unknown option: $1" >&2; exit 2 ;;
esac

omt_dir="${OH_MY_TMUX_DIR:-$HOME/.local/share/oh-my-tmux}"
omt_repo="${OH_MY_TMUX_REPO:-https://github.com/gpakosz/.tmux.git}"
bin_dir="${HELPER_BIN_DIR:-$HOME/.local/bin}"
missing_pkgs=()
problems=0

ok()   { printf '  [OK]   %s\n' "$*"; }
warn() { printf '  [WARN] %s\n' "$*"; problems=$((problems + 1)); }
info() { printf '  [..]   %s\n' "$*"; }

is_wsl() { [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qi microsoft /proc/version 2>/dev/null; }

# ファイルを置き換える前に、リンクでない既存のファイルを .bak-日時 に退避する
link() {
  local src="$1" dst="$2"
  if [ -L "$dst" ] && [ "$(readlink -f "$dst")" = "$(readlink -f "$src")" ]; then
    ok "$dst -> $src"
    return
  fi
  if [ "$check_only" = 1 ]; then
    warn "$dst がリポジトリのファイルを指していません（bin/agent-workflow tmux install でリンクを張ります）"
    return
  fi
  mkdir -p "$(dirname "$dst")"
  if [ -e "$dst" ] || [ -L "$dst" ]; then
    local bak
    bak="$dst.bak-$(date +%Y%m%d%H%M%S)"
    mv "$dst" "$bak"
    info "元の $dst は $bak に退避しました"
  fi
  ln -s "$src" "$dst"
  ok "$dst -> $src"
}

echo "== tmux"
if command -v tmux >/dev/null 2>&1; then
  ver="$(tmux -V | sed -E 's/^[^0-9]*([0-9]+)\.([0-9]+).*/\1 \2/')"
  read -r major minor <<<"$ver"
  if [ "$major" -gt 3 ] || { [ "$major" -eq 3 ] && [ "$minor" -ge 2 ]; }; then
    ok "$(tmux -V)"
  else
    warn "$(tmux -V): 3.2 以上が要ります（ポップアップと太い枠線のため）"
  fi
else
  warn "tmux がありません"
  missing_pkgs+=(tmux)
fi

if [ "$check_only" = 1 ]; then
  if [ -n "${TMUX:-}" ] && command -v tmux >/dev/null 2>&1; then
    active_binding="$(tmux list-keys -T prefix L 2>/dev/null || true)"
    if [[ "$active_binding" =~ (^|[[:space:]])switch-client[[:space:]]+-l([[:space:]]|$) ]]; then
      ok "動いている tmux の Prefix + L は switch-client -l です"
    else
      warn "動いている tmux の Prefix + L が switch-client -l ではありません（Prefix + r で設定を読み直してください）"
    fi
  else
    info "動いている tmux がないため Prefix + L は確認できません"
  fi
fi

echo "== Oh my tmux (~/.tmux.conf)"
if [ -f "$HOME/.tmux.conf" ] && grep -q 'Oh my tmux' "$HOME/.tmux.conf"; then
  ok "~/.tmux.conf は Oh my tmux です（そのまま使います）"
elif [ "$check_only" = 1 ]; then
  warn "~/.tmux.conf が Oh my tmux ではありません（bin/agent-workflow tmux install で入れます）"
else
  if [ -d "$omt_dir/.git" ]; then
    info "$omt_dir はもうあります"
  else
    git clone --depth 1 "$omt_repo" "$omt_dir"
  fi
  link "$omt_dir/.tmux.conf" "$HOME/.tmux.conf"
fi

echo "== このリポジトリのファイル"
link "$here/tmux.conf.local" "$HOME/.tmux.conf.local"
link "$here/tmux-agent-helper.sh" "$bin_dir/tmux-agent-helper.sh"

echo "== 使う道具"
for pair in "fzf:fzf" "perl:perl" "lsof:lsof"; do
  cmd="${pair%%:*}"; pkg="${pair#*:}"
  if command -v "$cmd" >/dev/null 2>&1; then ok "$cmd"; else warn "$cmd がありません"; missing_pkgs+=("$pkg"); fi
done
if is_wsl; then
  ps=""
  for p in "$(command -v powershell.exe 2>/dev/null || true)" /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe; do
    [ -n "$p" ] && [ -x "$p" ] && { ps="$p"; break; }
  done
  if [ -n "$ps" ]; then
    ok "powershell.exe（クリップボードの画像を読む）: $ps"
  else
    warn "powershell.exe が見つかりません（WSL の interop が切れていないか確認）"
  fi
  if command -v wl-paste >/dev/null 2>&1; then
    ok "wl-paste（WSLg が動いているときに先に使う。無くても PowerShell で動く）"
  else
    info "wl-paste はありません（無くても PowerShell で動きます）"
  fi
  command -v wslpath >/dev/null 2>&1 && ok "wslpath" || warn "wslpath がありません"
else
  for pair in "wl-paste:wl-clipboard"; do
    cmd="${pair%%:*}"; pkg="${pair#*:}"
    if command -v "$cmd" >/dev/null 2>&1; then ok "$cmd"; else warn "$cmd がありません（画像の貼り付けに要ります）"; missing_pkgs+=("$pkg"); fi
  done
fi

if [ "${#missing_pkgs[@]}" -gt 0 ]; then
  echo
  echo "足りないものは次で入れられます:"
  echo "  sudo apt install ${missing_pkgs[*]}"
fi

if [ "$check_only" = 0 ] && [ -n "${TMUX:-}" ]; then
  tmux source-file "$HOME/.tmux.conf" && echo && echo "動いている tmux に読み込みました。"
elif [ "$check_only" = 0 ]; then
  echo
  echo "tmux の中で Prefix + r を押すか、tmux を起動し直すと反映されます。"
fi

[ "$problems" -eq 0 ]
