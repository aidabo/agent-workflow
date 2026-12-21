#!/usr/bin/env bash
# tmux-agent-helper.sh — tmux.conf.local のキーから呼ぶ、スクショ・ファイルの受け渡し
#
#   clip-img  <pane>  クリップボードの画像を PNG に保存し、そのパスをペインに入力
#   win-shot  <pane>  Windows の Screenshots フォルダから fzf で選び、コピーしてパスを入力
#   pick-file <pane>  今のフォルダの下のファイルを fzf で選び、絶対パスを入力
#   open-dir          保存フォルダをエクスプローラーで開く
#
# 環境変数（すべて省略できる）
#   TMUX_SHOT_DIR        画像を置くフォルダ（既定 /mnt/c/temp/images、WSL でなければ ~/.cache/tmux-shots）
#   TMUX_SHOT_KEEP_DAYS  この日数より古いファイルを TMUX_SHOT_DIR の直下から消す（既定 3、0 で消さない。画像以外も対象）
#   TMUX_WIN_SCREENSHOTS Windows の Screenshots フォルダ（WSL のパス。既定は自動で探す）
set -uo pipefail

ACTION="${1:-}"
TARGET_PANE="${2:-}"

is_wsl() { [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qi microsoft /proc/version 2>/dev/null; }

if is_wsl; then
  SHOT_DIR="${TMUX_SHOT_DIR:-/mnt/c/temp/images}"
else
  SHOT_DIR="${TMUX_SHOT_DIR:-$HOME/.cache/tmux-shots}"
fi
KEEP_DAYS="${TMUX_SHOT_KEEP_DAYS:-3}"

msg() { tmux display-message -d "${2:-4000}" "$1"; }

# Windows の .exe を探す。WSL の設定で Windows の PATH を足していなくても動くように、
# PATH に無ければ決まった場所を見る。
win_exe() {
  local name="$1" p
  p=$(command -v "$name" 2>/dev/null) && { echo "$p"; return 0; }
  for p in \
    "/mnt/c/Windows/System32/$name" \
    "/mnt/c/Windows/$name" \
    "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/$name"; do
    [ -x "$p" ] && { echo "$p"; return 0; }
  done
  return 1
}

# Windows のコマンドを C:\ から動かす（WSL のフォルダから動かすと cmd.exe が UNC の警告を出す）
run_win() { (cd /mnt/c 2>/dev/null || true; "$@"); }

powershell() {
  local ps
  ps=$(win_exe powershell.exe) || return 127
  run_win "$ps" -NoProfile -NonInteractive -STA -Command "$1" 2>/dev/null | tr -d '\r'
}

need() {
  command -v "$1" >/dev/null 2>&1 && return 0
  msg "$1 がありません: sudo apt install $2" 6000
  exit 0
}

prepare_shot_dir() {
  mkdir -p "$SHOT_DIR" || { msg "フォルダを作れません: $SHOT_DIR"; exit 0; }
  if [ "$KEEP_DAYS" -gt 0 ] 2>/dev/null; then
    find "$SHOT_DIR" -maxdepth 1 -type f -mtime +"$KEEP_DAYS" -delete 2>/dev/null || true
  fi
}

notify_and_paste() {
  local filepath="$1" fname
  fname=$(basename "$filepath")
  tmux send-keys -t "$TARGET_PANE" -l "$filepath "
  tmux set-option -p -t "$TARGET_PANE" @last_shot "📷 $fname"
  msg "貼付完了: $fname" 5000
}

# WSLg の Wayland が生きていれば wl-paste を使う。WSLg が起きていない環境もあるので、
# だめなら Windows の PowerShell でクリップボードの画像を保存する。
wayland_ready() {
  command -v wl-paste >/dev/null 2>&1 || return 1
  local rt="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" disp="${WAYLAND_DISPLAY:-wayland-0}"
  [ -S "$rt/$disp" ] || return 1
  export XDG_RUNTIME_DIR="$rt" WAYLAND_DISPLAY="$disp"
}

save_clip_wayland() {
  local file="$1"
  wayland_ready || return 1
  if wl-paste --type image/png >"$file" 2>/dev/null && [ -s "$file" ]; then return 0; fi
  if command -v convert >/dev/null 2>&1 &&
     wl-paste --type image/bmp 2>/dev/null | convert bmp:- "$file" 2>/dev/null && [ -s "$file" ]; then return 0; fi
  if command -v ffmpeg >/dev/null 2>&1 &&
     wl-paste --type image/bmp 2>/dev/null | ffmpeg -y -loglevel error -f bmp_pipe -i pipe:0 "$file" 2>/dev/null && [ -s "$file" ]; then return 0; fi
  rm -f "$file"
  return 1
}

save_clip_powershell() {
  local file="$1" winfile out
  is_wsl || return 1
  winfile=$(wslpath -w "$file" 2>/dev/null) || return 1
  winfile=${winfile//\'/\'\'}
  out=$(powershell "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; \$img = [System.Windows.Forms.Clipboard]::GetImage(); if (\$img) { \$img.Save('$winfile', [System.Drawing.Imaging.ImageFormat]::Png); 'OK' } else { 'NOIMAGE' }")
  [ "$out" = "OK" ] && [ -s "$file" ]
}

paste_clipboard_image() {
  prepare_shot_dir
  local file="$SHOT_DIR/shot_$(date +%Y%m%d_%H%M%S_%N).png"
  if save_clip_wayland "$file" || save_clip_powershell "$file"; then
    notify_and_paste "$file"
  else
    rm -f "$file"
    msg "クリップボードに画像がありません (Win+Shift+S で撮り直してください)"
  fi
}

detect_win_screenshots_dir() {
  if [ -n "${TMUX_WIN_SCREENSHOTS:-}" ] && [ -d "$TMUX_WIN_SCREENSHOTS" ]; then
    echo "$TMUX_WIN_SCREENSHOTS"; return 0
  fi
  local pics dir win_user cmd
  # 「ピクチャ」の本当の場所（OneDrive に移っていても）を Windows に聞く
  pics=$(powershell "[Environment]::GetFolderPath('MyPictures')")
  if [ -n "$pics" ]; then
    pics=$(wslpath -u "$pics" 2>/dev/null || true)
    for dir in "$pics/Screenshots" "$pics/スクリーンショット"; do
      [ -d "$dir" ] && { echo "$dir"; return 0; }
    done
  fi
  cmd=$(win_exe cmd.exe) && win_user=$(run_win "$cmd" /c "echo %USERNAME%" 2>/dev/null | tr -d '\r')
  for dir in \
    "/mnt/c/Users/${win_user:-$USER}/OneDrive/Pictures/Screenshots" \
    "/mnt/c/Users/${win_user:-$USER}/OneDrive/画像/スクリーンショット" \
    "/mnt/c/Users/${win_user:-$USER}/Pictures/Screenshots"; do
    [ -d "$dir" ] && { echo "$dir"; return 0; }
  done
  return 1
}

pick_win_screenshot() {
  need fzf fzf
  prepare_shot_dir
  local win_dir selected fname local_copy
  win_dir=$(detect_win_screenshots_dir || true)
  if [ -z "$win_dir" ]; then
    msg "Screenshots フォルダが見つかりません (TMUX_WIN_SCREENSHOTS で指定できます)"
    exit 0
  fi
  selected=$(ls -t "$win_dir"/*.png "$win_dir"/*.jpg 2>/dev/null | head -n 30 |
    fzf --prompt="スクショ選択 > " --height=100% --reverse || true)
  [ -n "$selected" ] || exit 0
  fname=$(basename "$selected" | tr ' ' '_')
  local_copy="$SHOT_DIR/$fname"
  cp "$selected" "$local_copy" && notify_and_paste "$local_copy"
}

pick_project_file() {
  need fzf fzf
  local selected abs_path
  selected=$(find . -maxdepth 4 -not -path '*/.*' -not -path '*/node_modules/*' -type f 2>/dev/null |
    fzf --prompt="ファイルパス送信 > " --height=100% --reverse || true)
  [ -n "$selected" ] || exit 0
  abs_path=$(realpath "$selected")
  tmux send-keys -t "$TARGET_PANE" -l "$abs_path "
  msg "パス送信: $(basename "$abs_path")"
}

open_shots_dir() {
  prepare_shot_dir
  local explorer
  if is_wsl && explorer=$(win_exe explorer.exe); then
    # explorer.exe は開けても終了コード 1 を返すので、結果は見ない
    run_win "$explorer" "$(wslpath -w "$SHOT_DIR")" >/dev/null 2>&1 || true
    msg "エクスプローラーで開きました: $SHOT_DIR" 3000
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$SHOT_DIR" >/dev/null 2>&1 &
    msg "開きました: $SHOT_DIR" 3000
  else
    msg "フォルダを開く手段がありません: $SHOT_DIR"
  fi
}

case "$ACTION" in
  clip-img)  paste_clipboard_image ;;
  win-shot)  pick_win_screenshot ;;
  pick-file) pick_project_file ;;
  open-dir)  open_shots_dir ;;
  *)
    echo "Usage: $0 {clip-img|win-shot|pick-file|open-dir} [pane_id]" >&2
    exit 1
    ;;
esac
