# cross-review の設定（bash から source される）。
# ここは どのマシン・プロジェクトでも同じ既定値だけ。対象リポジトリ（REPOS）・テスト・置き場所などの
# 固有の値は config.local.sh に書く（git に入れない。config.local.example.sh を写して使う）。
# CROSS_REVIEW_CONFIG で別のファイルを指定することもできる。

# このツールの置き場所（PROTOCOL.md・inbox の場所をエージェントに伝えるのに使う）
CROSS_REVIEW_HOME="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# レビュー結果の置き場（人が読む・作者エージェントに渡すファイル）。空なら report_dir_for がリポジトリごとに決める。
REPORT_DIR=""
# 同じ PR head × レビュアーを二度レビューしないための記録
STATE_DIR="${CROSS_REVIEW_STATE_DIR:-$HOME/.cache/agent-workflow/cross-review/state}"
# 10-agent-toolsから移行する前の完了履歴をmonitorで表示するための読み取り専用fallback。
# 値はconfig.local.shをsourceした後に既定値を補う。旧履歴を止めるときはLEGACY_FALLBACK=0を使う。
# 作者エージェントへの受け渡し箱（inbox/<agent>/ にレビューへのポインタを置く）
INBOX_DIR="$CROSS_REVIEW_HOME/inbox"

# 対象リポジトリ: 名前|GitHub repo|作者の作業ツリー（worktree の親・node_modules の借り元）|レビュー用 worktree
# レビュー用 worktree は作業ツリーと同じ階層に置く — 相対 symlink がそのまま解決するように。
REPOS=()

# テスト（AI ではなくスクリプトが走らせる）。1 行 1 コマンド、worktree のルートで実行。空ならテストしない。
# {HOST_FILES} = apps/host 配下の変更ファイル、{PKG_DIRS} = tsconfig.json を持つ変更トップディレクトリ
# （どちらもクォート済みで埋め込まれる）。
test_cmds_for() { :; }

# 作者 → レビュアー（作者以外の全員。並列に動く）。作者が分からないときは unknown — 3 人とも入るが、
# cross-review.sh は作者を特定できた場合だけ同じagentを外す。unknownでは自己reviewを保証しない。
reviewers_for() {
  case "$1" in
    claude)   echo "codex deepseek" ;;
    codex)    echo "claude deepseek" ;;
    deepseek) echo "codex claude" ;;
    *)        echo "claude codex deepseek" ;;
  esac
}

# レビューしてよい PR の作者（GitHub login、スペース区切り）。空なら各リポジトリの owner だけ。
# fork からの PR はここに関係なく扱わない（PR のコードを実行し、レビューは公開されるため）。
TRUSTED_AUTHORS=""

# 1 つの PR を自動でレビューする回数の上限（初回 + 再レビュー）。超えたら止めて、ユーザーの判断を待つ
# （ボードは NEEDS YOU、作者には止めるよう通知）。続けるときは cross-review.sh <repo> <PR> --force。
MAX_ROUNDS=4
# deepseek でレビューするときの思考量（起動スクリプトの CLAUDE_CODE_EFFORT_LEVEL を上書き。pane の deepseek は変えない）
DEEPSEEK_REVIEW_EFFORT="high"
# Optional review-only model override. When empty, keep the model selected by the host launcher.
DEEPSEEK_MODEL="${DEEPSEEK_MODEL:-}"
apply_deepseek_model_override() {
  if [[ -n "$DEEPSEEK_MODEL" ]]; then
    export ANTHROPIC_MODEL="$DEEPSEEK_MODEL"
  fi
}

# 作者の pane に「レビューが届きました」を送るか（1=送る）。テストでは 0 にする（本物の pane に送らないように）
NOTIFY=1

# レビュー結果を PR コメントにも出すか（1=出す）
POST_COMMENT=1
# PRへworkflow review状態labelを同期するか（1=同期）。同期失敗はreview結果を失敗させない。
SYNC_GITHUB_LABELS="${SYNC_GITHUB_LABELS:-1}"
# レビューとテストの優先度（nice。大きいほど低い）。pane で動いているエージェントの作業を先にする
REVIEW_NICE=10
# 同時に走らせるPRレビュー数。PR内のcodex/deepseek並列とは別の上限。
MAX_PARALLEL_REVIEWS=4
# 同じrepositoryで同時に走らせるテスト数。重いfrontend suiteは1を推奨。
# マシンのCPU・メモリを測定して安全ならconfig.local.shで2へ上書きできる。
TEST_MAX_PARALLEL_PER_REPO=1
# レビュアー 1 人あたりの上限秒
REVIEW_TIMEOUT=1500
# テスト 1 コマンドあたりの上限秒
TEST_TIMEOUT=900
# DeepSeek（Claude Code + DeepSeek API）の起動スクリプト。export 行だけを読む。
# 固定パスは持たない: DEEPSEEK_LAUNCHER が未指定なら PATH から解決する（下で）。
DEEPSEEK_LAUNCHER="${DEEPSEEK_LAUNCHER:-}"
# cron から呼ばれたときに PATH の先頭へ足すディレクトリ（: 区切り）。空なら nvm の default の node（無ければ最新）を使う。
EXTRA_PATH=""

# node の bin（codex など npm の CLI）: nvm の default（nvm alias default）を使う。
# バージョンを書かないので、nvm で切り替えても設定を直さなくてよい。nvm が無ければ一番新しい版。
nvm_default_bin() {
  local dir="${NVM_DIR:-$HOME/.nvm}" bin=""
  if [[ -s "$dir/nvm.sh" ]]; then
    bin="$(NVM_DIR="$dir" bash -c '. "$NVM_DIR/nvm.sh" --no-use >/dev/null 2>&1; nvm which default 2>/dev/null' || true)"
    bin="${bin:+$(dirname "$bin")}"
  fi
  [[ -d "$bin" ]] || bin="$(ls -d "$dir"/versions/node/*/bin 2>/dev/null | sort -V | tail -1)"
  printf '%s' "$bin"
}

# レビュー結果の置き場: REPORT_DIR があればそれ。無ければリポジトリのワークスペース（作業ツリーから上へたどって
# agents.yaml がある所、例 ~/work/legacy）の .agent-workflow/reviews/。どれでもなければ
# ~/.cache/agent-workflow/cross-review/reports。
report_dir_for() {  # <作者の作業ツリー>
  if [[ -n "$REPORT_DIR" ]]; then echo "$REPORT_DIR"; return; fi
  local d="$1"
  while [[ -n "$d" && "$d" != "/" && "$d" != "." ]]; do
    if [[ -f "$d/agents.yaml" ]]; then echo "$d/.agent-workflow/reviews"; return; fi
    d="$(dirname "$d")"
  done
  echo "$HOME/.cache/agent-workflow/cross-review/reports"
}

_cross_review_local="${CROSS_REVIEW_CONFIG:-$CROSS_REVIEW_HOME/config.local.sh}"
# shellcheck source=/dev/null
[[ -f "$_cross_review_local" ]] && source "$_cross_review_local"
unset _cross_review_local

# Make custom state paths visible to status/agent-workflow subprocesses too.
export CROSS_REVIEW_STATE_DIR="$STATE_DIR"

if [[ -z "${LEGACY_STATE_DIR+x}" ]]; then
  LEGACY_STATE_DIR="${CROSS_REVIEW_LEGACY_STATE_DIR:-$HOME/.cache/cross-review/state}"
fi
if [[ -z "${LEGACY_REPORT_DIR+x}" ]]; then
  LEGACY_REPORT_DIR="${CROSS_REVIEW_LEGACY_REPORT_DIR:-}"
fi
LEGACY_FALLBACK="${LEGACY_FALLBACK:-1}"

# deepseek の起動スクリプトを PATH から解決する（EXTRA_PATH も見る）。
# cron は PATH が最小なので、置き場所は config.local.sh の EXTRA_PATH に足すか、
# DEEPSEEK_LAUNCHER で絶対パスを指定する。見つからなければ空のまま。
if [[ -z "$DEEPSEEK_LAUNCHER" ]]; then
  DEEPSEEK_LAUNCHER="$(PATH="${EXTRA_PATH:+$EXTRA_PATH:}$PATH" command -v deepseek 2>/dev/null || true)"
fi
