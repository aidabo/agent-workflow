# cross-review — エージェント同士のローカル PR レビュー

GitHub Actions を使わず、この PC 上で「作者とは別のエージェント」に PR をレビューさせる。
GitHub の課金は発生しない（gh API は無料）。レビューは各エージェントのサブスク／API の枠を使う
（claude = Claude サブスク、codex = ChatGPT/Codex プラン、deepseek = DeepSeek API の従量）。

## 使い方

```bash
# 1 本だけ（作者を推定して相手方がレビュー）。repo は config.local.sh の REPOS の名前
./cross-review.sh <repo> <PR番号>
# レビュアーを指定 / テストなし / コメントを出さない / 同じ head でもやり直す
./cross-review.sh <repo> <PR番号> --reviewer claude --reviewer deepseek --no-test --no-post --force

# 開いている PR を 1 巡（未レビューの head だけ）
./watch.sh
```

## 状態を見る

監視セッション（`agent-notify/monitor.sh`）の上の pane が PR 一覧（`status.sh`）、下の pane がレビューの実況（`live.sh`）:
巡回の流れ（どの PR・テスト・レビュー開始・完了・コメント・通知）と、実行中のレビューの一歩一歩
（`▸` ツール実行、`✎` 書いた文、`⚠` 断られた操作、`✓` 完了）。レビュー自体は cron が動かすので、pane を閉じても止まらない。

```bash
./status.sh                       # GitHub の PR 一覧のように 1 PR 1 行、新しい順
./status.sh <repo> <PR番号>       # その PR のレビューの全回（時刻・head・各レビュアーの判定）と、最後のレポートの場所
```

止めた（NEEDS YOU）・スキップした PR は、最新の head にレビューが無くても、最後のレビュー結果
（`last <sha>: claude ✗ 中1 …`）と「全員 APPROVE だった最後の head」を一覧に出す。マージするかを決めるときは
`status.sh <repo> <PR>` で全回を見る。

```
 Open
  ● CHANGES REQUESTED business-libs  #16  test ~  Harden estate ViewModel …   3m ago  codex → claude ✗ 高1 中1  → codex fixing
  ● APPROVED          jibunsee-react #390 test ✓ Connect editor …            8m ago  claude → codex ✓ 低1  → merge on GitHub
  ● CHANGES REQUESTED jibunsee-react #470 test ✖ docs(mcp): 元データの …      2m ago  claude → codex ✓ tests✗  deepseek ✓ tests✗  → APPROVED  → claude fixing · tests✗: see the reports
 Done (last 24h)
  ✓ MERGED            business-libs  #15  Expose hazard metadata …   20m ago  codex → claude ✓ 低3
```

状態: WAITING（次の巡回でレビュー）→ IN REVIEW → CHANGES REQUESTED（作者が直して push すると WAITING に戻る）/
NEEDS YOU（回数の上限で止めた。マージするかはあなたが決める）/
REVIEWED（コメントだけ）/ APPROVED（GitHub でマージしてよい）。SKIPPED は draft・`no-cross-review`・fork・信頼外の作者。

review状態はGitHub PRにも色付きlabelとして同期する。`workflow:review-pending`（薄紫）、
`workflow:changes-requested`（赤）、`workflow:reviewed`（橙）、`workflow:approved`（青）、
`workflow:needs-you`（黄）を相互排他的に付ける。`workflow:reviewed`はCOMMENTを含む全report完了で、人の判断が必要な状態を示し、承認ではない。各labelの説明にもmerge判断の意味を表示する。既に存在するrepository labelの色・説明は自動で更新されないため、設定変更時はGitHubのLabels設定または`gh label edit`で既存labelも更新する。labelは状態案内であり、GitHubのmerge protectionではない。agent/人が別branchのfollow-upを開始した場合は`workflow:followup-active`（紫）を使用する。`continue_after_review: true`を有効にした場合、review reportと`.done` markerが揃ったheadから別task／branchのfollow-upを冪等生成する。
同期を止める場合は`config.local.sh`で`SYNC_GITHUB_LABELS=0`を設定する。
同じPRに必要なlabelが既に付いていれば再作成せず、PR metadataの読み取りだけで確認する。label同期が共有API lockを1秒以内に取得できなかった場合は次の巡回へ譲り、review本体を失敗扱いにしない。回数上限のmarkerが残っていても現HEADの全reviewerがAPPROVE済みならreview状態はapprovedを優先する。

```text
review-pending → changes-requested → review-pending → approved
               ├→ reviewed（COMMENTを含む）
               └→ needs-you（review上限）
```

GitHubだけで状態を探す例:

```bash
gh pr list --label workflow:approved
gh pr list --label workflow:needs-you
```

monitor用PR一覧cacheは`$STATE_DIR/status-cache/`へrepository別・0600で保存する。GitHub取得がtimeoutするか失敗した場合だけstale cacheを使用し、黄色い`GitHub stale cache`行を表示する。rate-limit cooldown中は残り時間と自動再試行、cacheがある場合は最古データの経過時間を表示し、cacheを使うrepositoryごとのGitHub API呼び出しを行わない。残り時間が0になるとmonitorの次回pollで再取得し、watchも次回cron巡回で再開する。timeoutは既定12秒で`CR_GH_TIMEOUT`、cache期限は既定24時間で`CROSS_REVIEW_CACHE_MAX_AGE_SECONDS`から変更できる。

定期監視・status表示・merge gate のPR読み取りはGitHub REST APIを使う。PRコメント投稿もRESTを使い、cronによるGraphQL API枠の消費を避ける。REST APIにもGitHubの利用制限がある。rate limit応答を受けたら、共有state (`$STATE_DIR/gh-rate-limit.json`) にcooldownを記録し、monitor・watch・merge gate・label/comment同期からのGitHub要求を止める。初回は60秒待ち、解除後に再度制限された場合は待ち時間を指数的に延ばす（既定最大30分）。使い切ったとき（core・graphql・search の remaining が 0）は、GitHub が戻す時刻まで待つ（上限`CR_GH_RATE_LIMIT_RESET_MAX_SECONDS`、既定3600秒＝60分）。ghコマンド実行中にtimeoutした場合も、rate limitとは別の短い共有cooldownを設定する（初回30秒、既定最大5分）。monitorは取得済みPR一覧cacheを表示し、watchはPR一覧の再取得を飛ばす。通常のmonitor/watch更新間隔は変わらず、正常時の定期確認は遅らせない。`CR_GH_RATE_LIMIT_BACKOFF_SECONDS`・`CR_GH_RATE_LIMIT_BACKOFF_MAX_SECONDS`・`CR_GH_RATE_LIMIT_RESET_MAX_SECONDS` でrate limit待機を、`CR_GH_TIMEOUT_BACKOFF_SECONDS` と `CR_GH_TIMEOUT_BACKOFF_MAX_SECONDS` で実行timeout時の待機を調整できる。

cooldown状態はローカルmachineのstate directory単位で共有する。複数machineが同じGitHub accountを使う場合、各machineは自身で最初のrate limit応答またはgh実行timeoutを受けた後にcooldownへ入る。残り秒数と理由の確認は`CR_STATE_DIR="$STATE_DIR" python3 "$CROSS_REVIEW_HOME/pr_metadata.py" --cooldown-remaining`と`--cooldown-reason`を使う。`gh_api_guard.py -- gh ...` 経由の呼び出しはcooldown中に終了コード75を返す。手動解除は原因が解消したことを確認した後に`rm "$STATE_DIR/gh-rate-limit.json"`。

GitHub API要求はstate directory内の`gh-api.lock`で直列化する。lock取得待ちは各API要求に渡されたtimeoutと同じ秒数で、通常は`CR_GH_TIMEOUT`の既定12秒、label同期は`CR_GH_LABEL_LOCK_WAIT_SECONDS`の既定1秒。lock待ちがtimeoutした場合はロック取得失敗として記録し、GitHub API timeout cooldownには入らない（その時点でネットワーク要求は未実行）。lock取得後のghコマンド自体がtimeoutした場合は共有cooldownに入り、他プロセスからの要求を抑える。PR一覧は100件ごとに別のAPI要求として取得し、ページ間ではlockを解放して他のGitHub操作を通す。

monitorは`monitor-review-poll.lock`で同一マシンの重複pollを抑止し、`monitor-review-status.txt`のsnapshotを共有する。label同期は`CR_GH_LABEL_LOCK_WAIT_SECONDS`（既定1秒）だけ共有lockを待ち、競合時は次回巡回へ譲ってPR一覧取得を塞がない。

レビュー本文の投稿に失敗した場合、レビュー自体は完了扱いのまま保存し、`*.comment-pending` markerで投稿だけを保留する。次のwatch巡回で保存済み本文を再投稿し、成功時にmarkerを削除するため、reviewerを再実行しない。headが進んだPRやclose/merge済みPRのpending markerも、watchがローカルstateから見つけて投稿を試す。コメントには本文SHA-256由来のHTML識別markerを付け、再試行時は既存コメント照合のGitHub GETが1回追加される。POST成功後の応答timeoutでもmarkerが一致するため重複投稿しない。本文を変更した場合はmarkerも変わり、別コメントとして扱う。

label同期で削除対象が並行更新により先に消えていた場合、HTTP 404は同期済みとして扱う。
残量を調べるには`gh api rate_limit --jq '.resources | {core: .core.remaining, graphql: .graphql.remaining}'`を実行する。

最後に同期した値は`$STATE_DIR/<repo>-<pr>.workflow-review-label`へ`<head> <state>`形式で保存する。cacheを削除すると次回巡回でGitHub labelを再同期できる。
PR番号の直後に現行HEADのテスト状態を短く表示する。`test ✓` はcross-reviewが実行した全テストが成功、`test ✖` は1件以上失敗、`test ~` は未実行・未設定・一部省略・未確認、または作者申告なしを表す。作者申告が無い場合と旧形式で作者テスト状態が不明な場合は、cross-reviewのテストが成功していても `test ~` とする。作者申告のHEAD不一致・SHA未記載・解析エラーは記号に影響しない。作者申告だけでは `test ✓` にしない。詳細は各review reportで確認する。レビュアーごとの `tests✓` / `tests✗` は残す。
PR作者は本文に `## Author test report` を置き、対象HEADの40桁SHA、実行コマンドと結果、未実行なら理由を記す。既存PRでは `## Author tests` / `## Test report` / `## Test results` / `## Tests` / `## Testing` / `## Verification` / `## Validation` / `## テスト` / `## テスト結果` / `## テスト結果（作者申告）` / `## テスト結果 (作者申告)` / `## 確認結果` / `## 検証` / `## 作者のテスト情報` も取り込む。正規見出しを優先し、コードフェンス内のコメント・小見出しで節を切らない。申告見出しは独立した節として置く（別の見出しの下に入れ子にした場合は認識しない）。作者テストのHEAD一致・不一致・SHA未記載・レポートなし・解析エラーはreview reportに記録する。作者申告はcross-review実行結果とは別で、`test ✓` の根拠にはしない。PR本文のコマンドは自動実行せず、テスト実行は設定済みの `test_cmds_for` に従う。
`config.local.sh` で `test_cmds_for() { :; }` のままなら、レビューはテストを実行せずmonitorには `test ~` と表示する。実際のテスト結果を得るには、各リポジトリのテストコマンドを同関数に設定する。
legacy workspace では `cross-review/profiles/legacy-workspace.sh` に確認済みのコマンドを置いている。`config.local.sh` の末尾（既存の `test_cmds_for` 定義より後）で `source "$CROSS_REVIEW_HOME/profiles/legacy-workspace.sh"` を指定すると使える。ひな形の `test_cmds_for` は削除してもよい。各マシンの依存関係は別途準備する。

| リポジトリ | 自動テストの範囲 |
|---|---|
| `01-ghost-front` | host の typecheck と変更した host ファイルに関連する Vitest。`{HOST_FILES}` が無いときは Vitest だけスキップ |
| `07-ghost-content` | S3 storage adapter の Node テスト |
| `11-business` | estate contract テスト |
| `12-family-history-chart` | `yarn test` |
| `11-agent-workflow` / `13-agent-workflow` | `make check` |

この profile に無いリポジトリはmonitorで `test ~` と表示する。profile を取り込む前の review 結果も変わらない。
テストが失敗した PR は CHANGES REQUESTED。そのときでもレビュアー全員が APPROVE なら、行の後ろに `→ APPROVED`（最後の判定）が付く。
tests✗ が今回の変更のせいか（main で前から落ちているだけか）は、レポートを見て決める。NEEDS YOU の行の `→ APPROVED @<sha> (head … not reviewed)` は、
その前の head での判定で、いまの head は誰も見ていない。
表示の決まりの試験: `python3 -m unittest cross-review/test_status.py`（偽の state・レポートで classify を確かめる）。下の Done は最近マージ・クローズした PR（`CROSS_REVIEW_DONE_DAYS`、既定 3 日）。件数は、監視ボードでは pane の高さに収まるだけ（ボードが空き行数を `CR_MAX_LINES` で渡す）、手で実行したときは `CROSS_REVIEW_DONE_MAX`（既定 15）。
各行の `作者 → レビュアー ✓/✗/~ 指摘数` の作者は `author:` label か、レポートの author 行。
`~ コメント` は `COMMENT` 判定で、テストが成功していても承認（`✓`）ではない。判定を解析できない場合は `~ 判定不明` と表示する。
IN REVIEW の行には、いま何をしているかが出る: `running tests 0:42`、または
`claude Read index.ts · 12 steps · active · 2:15`（最後の操作・ツール実行数・45 秒以内に動きがあれば active、無ければ quiet と経過）。

レビューはPRごとに専用worktree（`<configured-worktree>-pr<N>`）とlockを使う。同じリポジトリに複数の未レビューPRがある場合も、PR同士は並列に進み、同じPRの重複起動だけを抑止する。レビュー完了時に専用worktreeは削除する。
元は cross-review.sh がレビュー用 worktree の `.cross-review/` に書く `phase` と `<reviewer>.events.jsonl`
（claude は `--output-format stream-json`、codex は `--json`）。
読むだけで、レビューは走らせない。`agent-notify/monitor.sh` の監視セッションにも同じ内容が出る。

## 設定（別のプロジェクトで使う）

`config.sh` は既定値だけ。対象リポジトリ（`REPOS`）・テストコマンド・レビュー結果の置き場は `config.local.sh` に書く。
ワークスペース（`~/work/legacy` のように複数リポジトリをまとめたフォルダ）がいくつあっても、設定はこの 1 つに並べる
（`REPOS` はフルパスなので、どのワークスペースのリポジトリでも書ける）。cron の巡回・状態ボードも全部まとめて見る
（git に入れない）。初めてなら `cp config.local.example.sh config.local.sh` して書き換える。
`CROSS_REVIEW_CONFIG=/path/to/file` で別の設定ファイルも使える。

複数マシンでcronを動かす場合は、各マシンの `config.local.sh` の `REPOS` をrepository単位で分担する。
`machine:<name>` labelはPR作成元の表示情報であり、review runnerの選別には使わない。reviewerは設定された
cloneからGitHubのPR head SHAをfetchし、専用worktreeでレビューする。review state/lockはマシン間で共有されないため、
同じrepositoryを複数マシンに登録すると重複レビューが起きる可能性がある。

## 何をするか

1. GitHub REST APIで head SHA を取り、**レビュー用 worktree**（`01-ghost-front-agent-workflow-review` など、作業ツリーの隣）に
   detach で展開する。作者のツリー・共用ツリーのブランチは動かさない。node_modules と `apps/*/.env*` は作者の
   ツリーへの symlink（読むだけ）。
2. **テストはスクリプトが走らせる**（`config.local.sh` の `test_cmds_for`。host は typecheck と変更ファイルに関係する
   vitest、business-libs は変更パッケージの tsc）。AI には結果とログだけ渡す。
   同じ repository のテストは `TEST_MAX_PARALLEL_PER_REPO`（既定1）の semaphore で直列化する。
   上限に達したPRはglobal review slotを占有せず、次のcron巡回で再試行する。別repositoryは並列に進む。
   lockは `$STATE_DIR/test-slots/<repo>-N.lock` にあり、worktree準備後からテスト終了まで保持し、レビュアー実行前に解放する。
3. 作者以外のエージェントが **読み取り専用** でレビューする。claude/deepseek は `--restricted`（コマンド実行系ツールを外し、
   ユーザー・プロジェクトの設定ファイルの許可ルールや hook を読まず、ファイル操作を worktree の中に限る）＋
   `--permission-mode dontAsk` で、使えるのは Read/Grep/Glob と `git diff/log/show` だけ。MCP も使わない。
   codex は `--sandbox read-only`。複数レビュアーは並列。
4. 結果を `REPORT_DIR/<repo>-pr<N>-<sha8>-<reviewer>.md` に保存し、PR コメントにも出す（`POST_COMMENT`）。
5. 作者の `inbox/<agent>/` にポインタを置き、`notify.sh` が作者の pane に **手すきのときだけ** 1 行送る
   （作業中の表示が無く、入力欄が空のとき。codex の薄字の placeholder は空とみなす）。作業中なら送らず、
   cron の次の巡回で再試行する。送ったポインタには `.notified`（中身は送った先のエージェントの PID）が付く。
   そのエージェントのセッションが閉じた・再起動したら、新しいセッションに送り直す。作者は `PROTOCOL.md` に従って直す。
   作業用 pane が無い間はポインタを保持し、保留件数が変わるか30分経つまで同じ警告を繰り返さない。
   `@aw_role` が `provider` / `orchestrator` / `monitor` の pane は通知先に使わない（設定元: `bin/agent-orchestrator-session`）。

同じ PR head × レビュアーは二度レビューしない（`~/.cache/agent-workflow/cross-review/state/`）。push で head が変われば再レビュー。

## 秘密の値の検査

レビューの前に、スクリプトが PR の **足した行** から秘密の値を探す（`secret_scan.py`。AI に任せず必ず走る）:
AWS のアクセスキー・秘密鍵、GitHub / Slack / OpenAI / Anthropic / Google / Stripe のトークン、Slack・Discord の webhook、
JWT、`password=` / `api_key=` などへの実値の代入、認証情報入りの URL、`.env`・`*.pem`・`id_rsa` などのファイルの追加。

- 見つかったら、値は **伏せて**（`AKIA****(20 chars)`）レポートの頭（`- secrets: N found`）とレビュアーへの指示に入れる。
  レビュアーは、ダミー・例だと確かめられない限り [高] で CHANGES_REQUESTED にする。値そのものは書かない
  （レビューは PR コメントで公開されるので、検出で二度漏らさない）。
- ボードではその PR が `secrets✗` 付きの CHANGES REQUESTED になる。
- 例・ダミー（`example` `dummy` `your-…` `${VAR}` `$VAR` `process.env…` など）と `.env.example` は数えない。
  わざと置くテスト用の値は、その行に `secret-scan: allow` と書く。
- 単体で試す: `python3 secret_scan.py <diff.patch>`（見つかれば exit 1）。

## 終わらないレビューを防ぐ

- **再レビューは前回の続き。** 前回レビューした head があれば、前回のレビューと前回からの差分（`since-last.patch`）を
  レビュアーに渡し、「前回の指摘が直ったか」と「前回からの変更で壊れたところ」だけを見させる。前回からあった部分への
  新しい指摘は [高] だけ。直すたびに新しい中・低の指摘が出て終わらない、を防ぐ。
- **回数の上限。** 1 つの PR の自動レビューは `MAX_ROUNDS`（既定 4 = 初回 + 再レビュー 3 回）まで。超えたら止めて、
  ボードに `◆ NEEDS YOU` を出し、作者には修正・push をやめるよう 1 回だけ通知する（`*-limit.txt`）。
  続けるときは `cross-review.sh <repo> <PR> --force`、またはそのまま GitHub でマージする。
- **全員が APPROVE なら作者は push しない**（`PROTOCOL.md`）。低の指摘は PR コメントで「後で」と書くだけ。

## pane の作業を邪魔しない

- レビューは pane の外の別プロセス（`claude -p` / `codex exec`）で動く。pane に入力しない（サブエージェントと同じ考え方）。
- 作者への通知は、その pane が手すき（作業中の表示が無く、入力欄が空）のときだけ 1 行送る。
- テストとレビュアーは `nice`（`REVIEW_NICE`、既定 10）で動かし、pane で動いているエージェントの CPU を先にする。
- deepseek でレビューするときは思考量を `DEEPSEEK_REVIEW_EFFORT`（既定 high）にする。pane の deepseek（max）は変えない。
- DeepSeek review model は `DEEPSEEK_MODEL` で任意に指定できる。未指定なら起動スクリプトが選んだ `ANTHROPIC_MODEL` を維持する。`config.local.sh` の値は環境変数より優先され、cross-reviewだけに適用される。環境変数は `bin/agent-orchestrator-deepseek` も読むためpane側のモデルにも影響する。reviewだけ変更する例は `config.local.sh` に `DEEPSEEK_MODEL=deepseek-chat`、paneも含める例はlogin shell環境に `export DEEPSEEK_MODEL=deepseek-chat` を設定する。API key は login shell の環境変数として渡し、crontabやrepositoryへ値を書かない。
- テストで動かすときは `NOTIFY=0` にする（本物の pane に通知を送らないように）。

## 信頼できる PR だけ

PR のコードはこの PC でテストとして実行され（`.env` も見える）、レビュアーはファイルを読めて、結果は PR コメントで公開される。
そのため **fork からの PR** と、**`TRUSTED_AUTHORS` にいない人の PR**（空なら各リポジトリの owner だけ）は、`--force` を付けても
レビューしない。`status.sh` では「対象外」と出る。

## 履歴と、止まったときのこと

| 何 | どこ |
|---|---|
| レビュー結果（本文） | `<ワークスペース>/.agent-workflow/reviews/<repo>-pr<N>-<sha8>-<reviewer>.md`（ワークスペース = 作業ツリーから上へたどって `agents.yaml` がある所。`REPORT_DIR` を書けば 1 か所に固定）と、同じ内容の PR コメント |
| テストのログ | 同じ場所の `<repo>-pr<N>-<sha8>-tests.log` |
| レビュー済みの印 | `~/.cache/agent-workflow/cross-review/state/<repo>-<N>-<sha8>-<reviewer>.done` |
| 作者への受け渡し | `inbox/<agent>/*.txt`（作者が対応したら消す）、`.notified` |
| 巡回のログ | `~/.cache/agent-workflow/cross-review/watch.log` |
| 実行中の様子 | レビュー用 worktree `<configured-worktree>-pr<N>` の `.cross-review/`（`phase`、`<reviewer>.events.jsonl`。レビュー完了時に削除） |

旧10-agent-toolsの完了履歴は、MERGED/CLOSED行と`status.sh <repo> <PR>`の履歴表示に限り読み取り専用でfallbackする。workspaceごとの`.agent-tools/reviews/`を自動検出し、`LEGACY_STATE_DIR` / `LEGACY_REPORT_DIR`で上書きできる。`LEGACY_FALLBACK=0`で無効化できる。新規reviewの判定には使わない。

すべてこの PC のファイル（と GitHub の PR コメント）で、agent-tools のリポジトリには入れない（公開リポジトリなので、
private リポジトリのコードを引用するレビューを載せない）。エージェントのセッションが切れても、PC・WSL を再起動しても残る。cron が 2 分ごとに見直すので、
途中で止まったレビュー（`.done` が無い）は次の巡回でやり直し、作者が対応していない inbox は新しいセッションに送り直す。

## 作者の判定（→ レビュアー）

明示した `--author` > PR の label `author:claude|codex|deepseek` > 無ければ `unknown` です。
DeepSeek は Claude Code wrapperで動くため、`Co-Authored-By: Claude` はprovider判定に使いません。
PR 作成時の author label は実際の LLM で決まります（CLI から受け継いだ `ANTHROPIC_BASE_URL` など → 無ければ `AGENT_WORKFLOW_PROVIDER`）。`CROSS_REVIEW_AGENT` を pane と違う名前に変えると PR 作成は止まります。
labelが無い場合にClaudeと推測せず、3 providerを候補にしますが、作者inboxへの自動通知は行いません。
PR作成時は `bin/agent-pr-create`（または`start-agents.sh`が提供する`gh pr create` wrapper）を使ってください。`gh pr create` wrapper は `start-agents.sh` で起動した pane の中だけで有効です。
この経路が `author:<CROSS_REVIEW_AGENT>`、`provider:<provider>`、`base:<branch>` を自動付与します。
再実行時は決定した作者と異なる `author:*` / `provider:*` ラベルを同期処理が削除します。作者を直す場合は古い作者ラベルを外すか、`cross-review.sh <repo> <PR> --author <provider>` を指定してください。作者ラベルが複数ある場合は自動判定せず、`--author` の指定を促します。
label値は `claude`、`codex`、`deepseek` のいずれかに限定されます。
作者を特定できた場合は、同じエージェントをレビュアーから外します。`unknown` の場合は3 providerを候補にするため、自己reviewを保証できません。
対応表は `config.sh` の `reviewers_for`（claude→codex+deepseek、codex→claude+deepseek、deepseek→codex+claude、不明→3 人とも。`config.local.sh` で上書きできる）。
`no-cross-review` label の PR と draft は watch が飛ばす。

## インストール（cron の巡回）

```bash
./install.sh              # 2 分ごと（CR_WATCH_CRON_MINUTES）の巡回（watch.sh）を cron に入れ、足りないものを確認して表示する
./install.sh --check      # 確認だけ（何も変えない）
./install.sh --uninstall  # 巡回を外す（レビュー結果・設定は残す。agent 起動時の自動登録も止まる）
./install.sh --ensure     # agent 起動時に使う: この clone の巡回行が無いときだけ入れる（書けなければ exit 1）
# jibunsee-react などの package.json からは: yarn cross-review:install
```

- パスの設定は要らない。install.sh の場所から watch.sh の場所を決めるので、どこに clone してもよい。
  11-agent-workflow自身のmarker付きcron行と、このcloneの旧watch.sh行だけを更新する。10-agent-toolsのcron行は変更しない。変える前のcrontabは
  `~/.cache/agent-workflow/cross-review/crontab.bak.<日時>` に残る。何度実行してもよい。
- 確認すること: cron が動いているか（WSL は `/etc/wsl.conf` の `[boot] systemd=true`）、`config.local.sh`
  （無ければひな形を作る）と `REPOS` の作業ツリー、`git gh python3 flock tmux timeout`、`gh` のログイン、
  レビュアーの `claude` / `codex` / `deepseek` が cron の PATH から見えるか（見えなければ `EXTRA_PATH` に足す）。
  deepseek の起動スクリプトは PATH から解決する（固定パスは持たない）。見つからないときは `DEEPSEEK_LAUNCHER` で指定する。
  既存の `config.local.sh` を使っている場合、deepseek を `~/claw` など PATH の外に置いているなら
  `EXTRA_PATH` にそのディレクトリを足すか、`DEEPSEEK_LAUNCHER` を絶対パスで指定する（以前はソースに固定パスがあったため不要だった）。
  cronの巡回はlogin + interactive shell（`bash -lic`）で起動し、ユーザーの `.profile` / `.bashrc` にあるprovider環境を読み込む。DeepSeek API model は `DEEPSEEK_MODEL` でマシンごとに上書きできます。
  秘密値をcrontabの行へ直接書かない。
- `claude` / `codex` のログインは確かめられないので、新しいマシンではそれぞれ一度起動してログインしておく。

入る行（例）:

```
* * * * * bash -lic '$HOME/path/to/agent-workflow/cross-review/watch.sh >> $HOME/.cache/agent-workflow/cross-review/watch.log 2>&1' # agent-workflow-cross-review-watch
```

## 各エージェントへの指示

`PROTOCOL.md` が共通の決まり。`~/.claude/CLAUDE.md`・`~/.codex/AGENTS.md` から参照し、DeepSeek は起動スクリプトで
`CROSS_REVIEW_AGENT=deepseek` を設定する（CLAUDE.md を claude と共用するため）。

### 旧メモ

> 作業前に `<clone>/inbox/<自分>/` を確認し、レビューの指摘を直してから次へ進む。
> 読んだポインタは消す。
