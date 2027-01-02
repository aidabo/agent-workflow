# Cross-review の決まり（claude / codex / deepseek 共通）

同じ tmux セッションで並んで作業する AI エージェントが、互いの PR を自動でレビューし合うための決まり。
人が毎回指示しなくても回ることが目的。仕組みは同じフォルダの README.md。

## 0. 自分の名前と役割

- 名前（provider identity）の正本は環境変数 `CROSS_REVIEW_AGENT`（起動済みpaneでは `AGENT_WORKFLOW_PROVIDER` も同じ値）です。無ければ Claude Code は `claude`、Codex は `codex`。
  DeepSeek は Claude Code の上で動くが、起動スクリプトが `CROSS_REVIEW_AGENT=deepseek` を設定する。
- **重要:** 実行CLI名や `Co-Authored-By` は provider identity ではありません（DeepSeek は claude CLI の上で動く）。PR作者は **実際に動いている LLM** です。`agent-pr-create` は、CLI から受け継いだ LLM の行き先（`ANTHROPIC_BASE_URL` など）で決め、分からなければ pane の `AGENT_WORKFLOW_PROVIDER` を使います。task の担当は割り当てに使う pane の名前のままです。
- コマンドで `CROSS_REVIEW_AGENT` や `--agent` を pane と違う名前に変えてはいけません（止まります）。pane の値をそのまま使ってください。
- この決まりは clone した agent-workflow の `cross-review/PROTOCOL.md`。pane では `start-agents.sh` が
  `CROSS_REVIEW_HOME`（= `<clone>/cross-review`）と `AGENT_WORKFLOW_HOME` を export する。
  下の `<clone>` はその値、手元ではこのファイルと同じフォルダ。
- `CROSS_REVIEW_ROLE=reviewer` のときは **レビュアーとして呼ばれている**。この決まりの 1〜3 は行わない
  （inbox を見ない、PR を作らない、ファイルを変更しない）。頼まれたレビューを返すだけ。

## 1. PR を作るとき

- `bin/agent-pr-create` を使う。`CROSS_REVIEW_AGENT`から`author:<provider>` labelを付け、
  `provider:<provider>` labelと、`AGENT_WORKFLOW_BASE_BRANCH`から`base:<branch>` labelを付ける。
  さらに `machine:<name>` label（マシン名は英小文字・数字・ハイフンに正規化して先頭8文字）を付ける。
  `AGENT_WORKFLOW_MACHINE` があればその値、なければ `hostname -s` を使う。空なら `machine:unknown`。
  provider labelはレビュアーの振り分け、base labelはmerge対象、machine labelは作成マシンの識別に使う。
  （claude の PR → codex と deepseek、codex の PR → claude と deepseek、deepseek の PR → codex と claude）。
  `Co-Authored-By` や実行CLI名（DeepSeek wrapperの内部はClaude Code）はprovider判定に使わない。
  作者を特定できた場合は同じエージェントをレビュアーから外す。labelが無いと作者を特定できず、候補（一覧の先の 2 人）から
  自己reviewを除外できないため、labelは必ず付ける。
- `machine:<name>` はPRを作成した環境の識別用で、review runnerとの一致条件ではない。別マシンのPRでも、
  `config.local.sh` の対象repository cloneから `origin` 経由でGitHub上のPR head SHAをfetchし、そのSHAの
  detached review worktreeを作ってレビューする。ローカルの作業branchをレビュー元にしない。
- 複数マシンでcross-review cronを動かす場合は、各マシンの `REPOS` をrepository単位で分担する。同じGitHub
  repositoryを複数マシンに登録すると、review stateとlockが共有されず同じPRを重複レビューする可能性がある。
- 変更の要（壊れると困る振る舞い）にはテストを付ける。直しを外すと失敗するものにする。網羅のためだけのテストは要らない。レビュアーは作者のテストも読み、要にテストが無ければ [中] で指摘する（あると良い程度なら提案）。
- PR 本文には、必ず `## Author test report` を置く。現在の PR head SHA、実行したコマンドと結果（成功／失敗）、
  未実行なら理由を書く。例:
  ```markdown
  ## Author test report
  - Head: `0123456789abcdef0123456789abcdef01234567`
  - `make check` — PASS
  - `npm test` — NOT RUN（依存関係未導入）
  ```
  Headには省略記号のない40桁SHAを書く。headが変わったらこの欄も更新する。既存PRの `## Author tests` / `## Test report` /
  `## Test results` / `## Tests` / `## Testing` / `## Verification` / `## Validation` / `## テスト` / `## テスト結果` /
  `## テスト結果（作者申告）` / `## テスト結果 (作者申告)` / `## 確認結果` / `## 検証` / `## 作者のテスト情報` も受け付ける。
  正規見出しがあれば他のテスト節より優先する。申告見出しは独立した節として置く（別見出しの下に入れ子にした場合は認識しない）。
  cross-reviewは申告内容をレビューの参考にし、head SHAが一致するかを記録する。コードフェンス内のコメントや小見出しは節を終わらせない。
  作者の申告とcross-reviewが実行したテストは別々に扱い、申告したコマンドをPR本文から自動実行しない。
- レビューは自動で始まる（cron が 2 分ごと（`CR_WATCH_CRON_MINUTES`）に、未レビューの PR を探す）。急ぐときだけ自分で
  `<clone>/cross-review.sh <repo> <PR番号>` を実行してよい。
  repo は `cross-review/config.local.sh` の `REPOS` にある名前（ボードに出ている名前）。
  テストを走らせるかは `config.local.sh` の `test_cmds_for` で決まる（無ければレビューだけ）。
  設定されたコマンドは変更内容に合う範囲で実行し、各終了コードと対象外にしたコマンドを記録する。
  各レビュアー欄の `tests✓` / `tests✗` はcross-reviewが実行したテストだけを表す。PR行の `test ✓` は全テスト成功、`test ✖` は失敗あり、`test ~` は未実行・未設定・一部省略・未確認、または作者申告なしを表す。作者申告が無い場合と旧形式で作者テスト状態が不明な場合は、テストが成功していても `test ~` とする。作者申告の詳細はreview reportで確認する。
- draft の PR と `no-cross-review` label の PR はレビューされない。

## 2. レビューを受け取る

- 「cross-review: … にレビューが N 件届きました」という 1 行が届いたら、または作業の開始時・
  タスクの区切りに、`<clone>/inbox/<自分の名前>/` を見る。
- 中の `*.txt` の 1 行目 = レビュー結果のファイル。読んで、
  - **正しい指摘** → その PR のブランチで直して push する（head が変わると自動で再レビューされる）。
  - **同意しない指摘** → 理由を PR コメントに書く（黙って無視しない）。
  - 判定が APPROVE で指摘が無ければ、直す必要はない（ただし提案があれば、下のとおりユーザーに報告する）。
  - **提案（`## 提案` の [補足]・[改善]・[魅力]）は直す義務がない。** 判定にも影響しない。作者は読んで、
    その PR の目的の中で小さく済むものだけ、全員の APPROVE より前なら取り入れてよい。それ以外は、
    **ユーザーへの報告に「レビュアーの提案」として短くまとめて渡す**（採るかどうかはユーザーが決める）。黙って捨てない。
  - 処理したら、その `*.txt` と `*.txt.notified` を消す。
- **ユーザーの現在の指示を優先する。** 別の作業中に届いたら、区切りで対応する。
- **主taskをレビューで置き換えない。** review通知は副作業として処理し、作業開始時に主taskの`task_id`・branch・next action・phaseを再確認する。レビューの開始・完了で`current_task_id`、phase/state、担当paneを変更せず、必要ならreview専用subagent/worktreeへ委任する。レビュー後は主taskのcheckpoint／PR／headを再照合する。
- 人がmonitorの`i`メニューで「不足review」文面と宛先を明示選択した場合だけ、同一repo内の一意なidle paneへ送信できる。宛先providerにcurrent taskがある場合は送らず、送信直前にtask所有とpane状態を再確認する。通常のcross-review通知・自動処理はこの例外を使わず、引き続き専用backend/subagentとreview worktreeで実施する。
- **秘密の値（`secrets✗`）の指摘は必ず直す。** 値をコードから消すだけでなく、その鍵・パスワードは漏れたものとして
  ユーザーに伝え、無効化と再発行を頼む（git の履歴と公開された PR に残るため）。
- **全員が APPROVE なら、もう push しない。** 低（[低]）の指摘は直さず、必要なら「後で対応」と PR コメントに書くだけ
  （push すると head が変わって全員の再レビューが始まり、終わらなくなる）。
- merge待ちせず次へ進む設定の場合も、APPROVE済みPRへ追加pushしない。`workflow.yaml`の
  `continue_after_review: true`により継続するときは、レビュー済みHEADをbaseに**別branch・別task**を作る。
  `review_followup_mode`は`none`（作らない）、`blocking`（未解決指摘だけ）、`all`（非blocking提案も含む）
  から選び、元PRのmerge追跡はそのまま維持する。runtimeはreview reportと`.done` markerが全件そろった後、
  reviewed HEADからfollow-up task／worktreeを冪等生成し、既存のassign-ready経路へ渡す。既定は生成しない。
- **再レビューは前回の続き。** レビュアーは前回の指摘が直ったかと、前回からの差分で壊れたところだけを見る。
- **回数の上限。** 1 つの PR の自動レビューは `MAX_ROUNDS`（既定 4 = 初回 + 再レビュー 3 回）まで。超えると
  `*-limit.txt` が届く。届いたらその PR への修正・push をやめ、ユーザーの判断を待つ（ポインタは消す）。
  ボードには NEEDS YOU と出る。
- マージはしない（マージはユーザーが画面で行う）。

## 3. してはいけないこと

- 他のエージェントの tmux pane に send-keys しない（ただし上記の人が明示選択するmonitor `i` の不足review依頼を除く）。通常の連絡は inbox と PR コメントで行う
  （通知の 1 行は notify.sh が、相手が手すきのときだけ送る）。
- **進行中taskをレビューで中断しない。** cross-reviewはreview専用worktree上のsubagentまたは
  background processで実行し、通常のagent作業paneをreviewerへ切り替えたり、review promptを
  `send-keys`したりしない。monitor `i` の例外でもcurrent taskを持つprovider paneは除外する。
  結果はinboxへ保存し、作業paneへの通知はidle時だけにする。
- 計画・設計のdocs PRも同じreview backendを使う。plan-workのworker taskや、人がpaneへ入力した主taskの
  `current_task_id`・checkpoint・paneをreview開始/終了で変更しない。
- cross-reviewの開始・完了を理由に、agent indexの`current_task_id`や進行taskのphase/stateを
  reviewer taskへ切り替えない。review状態は対象PR/taskのreview metadataとして記録する。
- レビュー用 worktree（`REPOS` の 4 列目。作業ツリーの隣に作られる `*-review`）で作業しない。スクリプトが毎回上書きする。
- 他のエージェントのブランチ・作業ツリーを切り替えない。そこに commit しない。
- ユーザーの作業ツリー（`REPOS` の 3 列目。main のまま開発サーバーが動いている）で commit しない・ブランチを切り替えない。
  作業は自分の worktree で、`git fetch origin` のあと**最新の `origin/main` から**新しいブランチを作って行う
  （手元の main からは作らない。手元の main に GitHub に無いコミットがあると、それが PR に入る）。例:
  `git -C <ユーザーの作業ツリー> fetch origin && git -C <ユーザーの作業ツリー> worktree add ../<repo>-<名前> -b <branch> origin/main`
  main の上で commit すると、PR がマージされたあともユーザーの `git pull` が早送りできず、手元だけのマージが毎回できる。
  ユーザーの main がGitHubと分かれているのに気づいたら自分でresetせず、`git log origin/main..main`と
  `git diff --stat origin/main main`の結果を見せてユーザーに決めてもらう。
- レビュー結果のファイル（`<ワークスペース>/.agent-workflow/reviews/`）を書き換えない。
