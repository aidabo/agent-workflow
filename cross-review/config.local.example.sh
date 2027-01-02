# cross-review のマシン・プロジェクト固有の設定。config.local.sh に写して書き換える
# （config.sh の後に source される。config.local.sh は git に入れない）。

# レビュー結果の置き場。既定はリポジトリのワークスペース（agents.yaml がある上位フォルダ）の .agent-workflow/reviews/。
# 1 か所に固定したいときだけ書く。
# REPORT_DIR="$HOME/work/reviews/cross"

# このマシンでcross-reviewを担当するrepositoryだけを登録する。
# machine:<name> labelはPR作成元の表示情報であり、review runnerの選別には使わない。
# 複数マシンでcronを動かす場合はREPOSをrepository単位で分担する。同じrepositoryを重複登録すると、
# ローカルのreview state/lockが共有されず同じPRを重複レビューする可能性がある。
# reviewerはREPOSのGit cloneからorigin経由でPRの正確なhead SHAをfetchし、専用worktreeでレビューする。
# 対象リポジトリ: 名前|GitHub repo|作者の作業ツリー|レビュー用 worktree（作業ツリーの隣に作られる）
# ワークスペース（~/work/legacy のように複数リポジトリをまとめたフォルダ）が複数あっても、担当範囲をここに並べる。
REPOS=(
  "my-backend|me/my-backend|$HOME/work/myws/backend|$HOME/work/myws/backend-agent-workflow-review"
  "my-frontend|me/my-frontend|$HOME/work/myws/frontend|$HOME/work/myws/frontend-agent-workflow-review"
)

# スクリプトが走らせるテスト（1 行 1 コマンド、worktree のルートで実行）
test_cmds_for() {
  case "$1" in
    my-backend)
      echo "npm run typecheck"
      ;;
    my-frontend)
      echo "npm run typecheck"
      ;;
  esac
}

# legacy workspace の共有テスト設定を使う場合は、上の test_cmds_for より後で読み込む。
# source "$CROSS_REVIEW_HOME/profiles/legacy-workspace.sh"

# cron で node / gh / deepseek が見つからないとき（PATH に置き場所を足す）
# EXTRA_PATH="$HOME/.nvm/versions/node/v20.19.0/bin:$HOME/claw"

# deepseek の起動スクリプトが PATH に無いときだけ、絶対パスで指定する（通常は不要）
# DEEPSEEK_LAUNCHER="$HOME/claw/deepseek"

# レビューだけDeepSeek modelを変える場合はここ（paneのDeepSeekには影響しない）。
# paneも含めて環境全体の既定を変える場合は環境変数 DEEPSEEK_MODEL を設定する。
# config.local.sh の値は環境変数より優先される。
# DEEPSEEK_MODEL=deepseek-chat

# GitHub PRへ色付きworkflow review状態labelを同期しない場合だけ0にする。
# workflow:review-pending / changes-requested / reviewed / approved / needs-you
# SYNC_GITHUB_LABELS=0

# GitHub rate limit応答後は、monitor・watch・cross-reviewのAPI要求を共有cooldown中止する。
# 初回60秒、解除後も再びrate limitになれば待ち時間を倍にし、最大30分まで延ばす。
# 使い切ったときは GitHub が戻す時刻まで待つ（上限 CR_GH_RATE_LIMIT_RESET_MAX_SECONDS、既定3600秒）。
# CR_GH_RATE_LIMIT_RESET_MAX_SECONDS=3600
# ghコマンド実行中にtimeoutした場合も、初回30秒・最大5分の別cooldownで再試行の集中を抑える。
# 通常のmonitor/watch更新間隔は変えず、monitorは最後に取得したPR一覧cacheを表示する。
# ghコマンド実行と直列化lock待ちのtimeout（既定12秒）。lock待ちtimeoutはAPI cooldownにしない。
# export CR_GH_TIMEOUT=12
# label同期はAPI取得を塞がないよう、共有lockの待機を既定1秒で打ち切り、次回巡回で再試行する。
# export CR_GH_LABEL_LOCK_WAIT_SECONDS=1
# export CR_GH_RATE_LIMIT_BACKOFF_SECONDS=60
# export CR_GH_RATE_LIMIT_BACKOFF_MAX_SECONDS=1800
# export CR_GH_TIMEOUT_BACKOFF_SECONDS=30
# export CR_GH_TIMEOUT_BACKOFF_MAX_SECONDS=300

# 一時的にレビュー担当から外す CLI（スペース区切り。例: 契約前で API キーの料金を抑えたい gemini）。
# pane・作者の見分けはそのまま。戻すときはこの行を消す。
# export AGENT_WORKFLOW_SKIP_REVIEWERS="gemini"

# agent-workflow の PR をマージしたあと、この checkout を自動で origin/main に早送りする（既定は手動で git pull）。
# AGENT_WORKFLOW_SELF_UPDATE=1

# 1 つの PR のレビュー担当の最大数（既定 2。providers.conf の順で先の人から）。
# export AGENT_WORKFLOW_MAX_REVIEWERS=3
