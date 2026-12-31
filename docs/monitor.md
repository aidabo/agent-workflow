# monitor設計

## 画面構成

既存cross-reviewの表示は残し、その下または横にagent/task metadataを表示する。monitor paneの
workspaceは`AGENT_WORKFLOW_WORKSPACE`で渡し、未指定時だけ現在のcwdを使う。

```text
┌─────────────────────────────────────────────────────────────┐
│ cross-review: PR / WAITING / IN REVIEW / APPROVED / NEEDS YOU │
├─────────────────────────────────────────────────────────────┤
│ agent   phase       task       PR     test    heartbeat repo  │
│ codex   test        runner-01  #783   passed  12:10     front │
│ codex   coding      stack-042  —      running 12:09     front │
│ claude  code_review docs-014   #793   waiting 12:08     front │
├─────────────────────────────────────────────────────────────┤
│ review live: current reviewer / event / last update           │
└─────────────────────────────────────────────────────────────┘
```

## 情報源の優先順位

1. agent-workflow status JSON: task、phase、heartbeat、test
2. Git: branch、commit、dirty
3. GitHub PR: PR、review、merge state
4. tmux pane: busy/attention/typing/idleの補助情報

更新間隔の初期値は、tmux/statusを3秒、GitHub/cross-reviewを通常60秒、レビュー実行中30秒とする（2026-12-30にGitHubのrate limit対策で30秒・10秒から延ばした。agent-workflow #260）。
`AGENT_WORKFLOW_MONITOR_REVIEW_INTERVAL`と`AGENT_WORKFLOW_MONITOR_BUSY_REVIEW_INTERVAL`で秒数を上書きできる。
例えば`AGENT_WORKFLOW_MONITOR_REVIEW_INTERVAL=45`、`AGENT_WORKFLOW_MONITOR_BUSY_REVIEW_INTERVAL=15`と設定する。
GitHub APIが遅い間も
local task/heartbeat表示は更新する。screenshot/referenceのdirectory scanはtask開始または
設定変更時だけ行い、毎フレーム全folderを走査しない。

GitHub REST APIがrate limitを返した場合、cross-reviewは`$STATE_DIR/gh-rate-limit.json`へ共有cooldownを記録し、
monitor・watch・label/comment同期からのGitHub要求を抑止する。ghコマンドの実行自体がtimeoutした場合も、別設定の短いcooldownを適用して同じtimeoutの連続を抑える。lock取得待ちだけがtimeoutした場合はネットワーク要求が未実行のため、API cooldownにしない。monitorの描画周期は維持し、PR一覧は既存cacheから表示して
stale状態とcooldown残秒数を示す。API要求はstate directory内で直列化し、lock取得待ちはそのAPI要求のtimeoutと同じ長さとする（通常は`CR_GH_TIMEOUT`の既定12秒、label同期は`CR_GH_LABEL_LOCK_WAIT_SECONDS`の既定1秒）。lock待ち後のAPI要求にもその要求の実行timeoutが適用される。
待機は既定60秒から始まり、再試行後も制限が続く場合は指数的に延長し、最大30分で止める。使い切ったとき（core・graphql・search の remaining が 0）は、GitHub が戻す時刻まで待つ（上限`CR_GH_RATE_LIMIT_RESET_MAX_SECONDS`、既定3600秒＝60分）。
`CR_GH_RATE_LIMIT_BACKOFF_SECONDS`・`CR_GH_RATE_LIMIT_BACKOFF_MAX_SECONDS`・`CR_GH_RATE_LIMIT_RESET_MAX_SECONDS`でrate limit待機を変更できる。gh実行timeout時のcooldownは既定30秒から始まり最大5分で、`CR_GH_TIMEOUT_BACKOFF_SECONDS`と`CR_GH_TIMEOUT_BACKOFF_MAX_SECONDS`で変更できる。通常のmonitor/watch更新間隔には影響しない。

同じマシンでmonitorを複数起動してもGitHubポーリングは重複させない。`monitor-review-poll.lock`で同時取得を防ぎ、取得結果と実取得時刻を`monitor-review-status.txt`へ共有する。通常60秒、レビュー実行中30秒の有効期間内は他のmonitorもsnapshotを表示する。期限切れではlock内で再確認し、先に取得したmonitorがいればその結果を使う。`r`と`--once`は再取得を要求する。snapshotには幅制限をかけず、各paneの描画時に幅を合わせる。

monitorは定期更新時に`agent-status advance`を呼ぶ。`code_review`、`code_human_review`、または`ready_for_review`のtaskが`repo`と`branch`を持ち`pr`が未記録なら、GitHubから同じhead branchのPRを一意に検出してtaskへ記録する。自動紐付けは同一repository、非fork、OPEN/MERGED、taskのassign/start後に作成されたPRだけを対象にする。0件・曖昧な複数件は紐付けず、必要ならagentが`status update --pr <number>`で明示する。記録済みPRがMERGEDなら、未完了taskをphase/stateに関係なくdoneへ進める（stale/blockedを含む）。設計・契約docs taskもこの経路で完了する。PRを自動検出して紐付ける対象は従来どおりreview待ちの実装taskに限る。merge操作は行わない。

`workflow-pipeline-advance`はレビュー中の実装taskについてcross-reviewの現行head判定を読み、結果をtaskの`review`へ保存する。古いheadのreportは現行判定として使わない。plan docs PRの結果も`plan.ai_review`へ同期する。docs PR が MERGED なら、`auto_plan_to_assign` やレビューの完了に関係なく、人の merge を承認として bot が plan approve する（`approve_plan_merged_by_human`）。`auto_plan_to_assign` が true のときは、merge 前でも現HEADの全員APPROVE後、low/medium-risk planを自動approveし、monitorの次巡回でidle paneを確認してassignする。OPENのdocs PRはmerge待ちにしない。high/unknown riskなどの停止理由は`needs_human`として示す。

monitorのadvance周期ごとに、plan docs PRと更新の新しい実装review taskを確認する。実装review PRの同期は1周期あたり最大6件とし、GitHub APIが遅い場合は自動処理threadだけが待機してmonitor描画を止めない。

大型端末のFLOW欄は、未完了のplan-work task（実行中または割当待ち）が属するdraft planを優先し、現在行・工程図・artifact表で同じplanを表示する。artifact表にはそのplanの未完了taskとplan IDを持たない未完了legacy/error taskを表示し、完了taskは既定表示から省く。完了taskは`a`の全task表示で確認する。別planのtaskは混ぜない。

`AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS=codex,claude,deepseek`を設定した場合は、空きworkerへ依存関係を
満たした次taskも割り当てる。`agent`起動時はagents.yamlのCLI一覧をこの値へ自動設定する。手動で
monitorだけ起動した場合もworkspaceの`agents.yaml`を自動検出して同じ一覧を使うため、MERGED検出後に
人が「進んでください」と入力しなくても次taskへ継続する。`AGENT_WORKFLOW_AUTO_ADVANCE=0`または
`start-agents.sh --no-assign`で明示的に無効化でき、この設定はstate rootのmarkerへ保存されるためmonitorを
再起動しても維持される。merge操作自体は行わない。
割当通知はworker別のstate eventとして保存され、workerは`status worker-poll --agent <name>`で取得する。自動割当のpane配送条件と`AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS=0`の扱いは、このmonitor仕様を正本とする。

monitorはassignment eventを定期確認し、`AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS`に明示されたagentだけを配送対象にする。対象agentのpaneが`idle`で、taskの`repo_dir`配下またはworkspace rootに一意に特定できる場合に限り、task promptをbracketed literal pasteしてEnterを送る。送信成功はeventへ`delivered_at`とpane IDを記録してから対象`assignment_id`だけをackする。ack失敗時も配送済みeventは再送しない。paneがbusy・確認待ち・別workspace・複数存在・不在の場合はeventを削除せず、次周期までqueueへ残す。`AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS=0`で自動配送を無効化できる。確認済み要件に紐づくdraft planの草案作成・指摘対応は、実装taskと別の計画taskとして空きagentへ自動割当する。割当結果・不正なstateの待機理由は計画欄に表示する。担当agentは`status begin/heartbeat/test/checkpoint/end`で計画taskを更新し、完了時に`end`を記録する。

`agent orch` / `@orch up` が作るorchestrator sessionはworker sessionから独立して稼働する。session内の`orchestrator`と`provider` role paneはbot用に予約し、worker assignmentの配送先から除外する。monitorのagent欄には`orch bot/<provider>`とcontrollerの稼働状態を表示する。worker paneで別taskを開始しても、専用sessionのcontrollerとbot paneはそのまま継続する。

cross-reviewは進行中agent paneを使用せず、review専用worktree上のsubagent/background processで実行する。review結果はinboxへ保存し、作業paneがbusyの間は通知も保留する。reviewのためにagentの`current_task_id`を切り替えない。
レビュー進捗の`remaining:`には、現行HEADですでに結果を記録したreviewerを再掲しない。DeepSeekはClaude CLIを内部で使用していても、reviewer identityは`deepseek`のまま扱う。

`AGENT_WORKFLOW_AUTO_ADVANCE=0`はMERGED検出と次taskの自動assignだけを止め、既にqueueにあるassignment eventの配送は止めない。配送も止める場合は`AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS=0`を併用する。`AGENT_WORKFLOW_ASSIGNMENT_SEND_DELAY`はpaste後にEnterを送るまでの0以上の秒数で、既定は`0.3`である。

paneのcurrent pathがtaskの`repo_dir`配下なら配送対象になる。汎用workerとしてworkspace rootにいるpaneも許可するが、workspace内の別repositoryにいるpaneへは配送しない。workspace rootとtask repositoryの両方に同じagentのidle paneがある場合は一意でないためqueueを保持する。

`agent-status advance`はmonitorの各巡回で`assign-ready`を再試行する。依存taskがdoneでも空きworkerがいない間はready taskを保持し、次の巡回で再評価する。`assigned`は`--assign-agent`が指定され、同じ巡回でMERGED taskを検出したときだけtrueになる後方互換booleanである。後続巡回で新たに割り当てられたtaskは`assignments: [{task_id, agent}]`で確認する。割当不能の理由は`waiting`に含まれ、壊れたtask/worker stateは`warnings`へ記録する。assignment eventはworker通知queueへ置き、agentのpaneがidleかつworkspace/repositoryに一意に一致した巡回でdeliveryする。

同じagentの複数taskはtaskごとに別行で表示する。cross-reviewのreview stateは対象PRのtaskだけに
紐付け、別taskを`blocked`へ変更しない。task間の依存がある場合だけ`blocked_by`を表示する。

task欄はpane高さから表示行数を計算し、最大8件まで表示する（省略行を除く）。通常は既存互換の
「割当・進行中」表示で、未割当pipeline taskを除外し、完了taskをactive taskの後に更新日時の新しい順で表示する。
完了行には`end`またはPR merge時に記録した`completed_at`をローカル日付で表示する。古いtaskにこの値が無い場合だけ`updated_at`を使う。PRのmergeだけでtask stateがdoneになっていなければ、完了行には現れない。
`a`で「全task」表示へ切り替えると、未割当・pending・active・完了・errorを含めて同じtask欄を
閲覧できる。`j`/`k`または上下矢印で1行ずつスクロールし、`g`/`G`で先頭・末尾へ移動する。
表示位置は`表示 N-M / 全件数 task`として示す。pane状態行はprovider行に表示し、低いpaneでは
task詳細を先に減らす。

monitorのヘッダーは短縮表示する。`a`は表示切替、`j/k`または上下矢印は上下移動、`g/G`は端へ移動、
`r`は更新、`q`は終了、`tmux:prefix+L`は前のtmux sessionへ戻る操作である。標準tmuxではprefixが
`Ctrl-b`なので、`Ctrl-b`を押してから`Shift-l`を押す。prefixは環境により変更できる。

monitorの1行目にはGitHub Core APIの使用量を
`gh: used/limit graphql used/limit remaining N reset YYYY-MM-DD HH:MM:SS TZ`形式で表示する（core と graphql。remaining・reset は残りの少ないほう）。取得は既定15分間隔で
キャッシュし、`AGENT_WORKFLOW_MONITOR_GH_LIMIT_INTERVAL`（秒）で変更できる。取得失敗時は
`gh: unavailable`と表示し、monitorの描画は継続する。

cross-reviewのPR行は、boardの横幅全体を使ってタイトルとreviewer結果を表示する。`q`でboardを終了すると、
同じmonitor session内の`review — live` paneも終了する。

計画欄は、計画ID、次の操作、状態、review、task数を短い列として表示する。例えば
`計画 plan-x 次=人:内容確認→approve draft review=approved task= 2` のように表示する。次の操作を
plan IDの直後に置き、担当が人かagentかを明記する。agentがtask草案やreview指摘へ対応する段階は
`案内:`行でprovider paneへの依頼内容と、人が確認するタイミングを示す。実行可能な`@orch ...`は、計画行とは別の`コマンド:`行へ完全な形で表示し、
省略されないコピー用の情報を確保する。これはmonitorから直接入力するのではなく、表示された
指示をprovider paneまたは利用者のworkflow入口で実行する。
幅120列以上・高さ28行以上のpaneでは`PLAN`と`TASK`の見出し行を付け、`│`で列を区切る。
計画はplan ID／次の担当・操作／状態／review／task数、未割当taskはtask ID／次のステップ／状態／待機理由を表示する。
未割当一覧では、極端に短縮された内容列を省き、内容の詳細は`a`の全task表示で確認する。狭いpaneでは見出し行を省き、従来の短い形式を使う。

計画・設計欄は履歴一覧ではなく、workflowの現在地カードである。実例は`現在: plan/taskレビュー中 | 担当=codex | 次=完了後にreview確認 | 計画=計画名 (plan-x) | 入力=自動`、
review完了後は`現在: review確認待ち | 担当=... | 次=人がreview結果を確認 | 計画=計画名 (plan-x)`と表示する。plan操作待ちは
`現在: 人:内容確認→approve | 計画=計画名 (plan-x)`のように表示し、次操作はlabel内の`人:`／`agent:`で示す。題名を先頭に置き、後ろに計画IDを残す。題名は表示幅に合わせて省略する。完了条件欄はまだ表示しない。
artifact表とtask件数は根拠の詳細であり、現在地の代替ではない。review結果の返却はorchestratorの`@orch status`で確認し、
確認後は`@orch review ack <event_id>`で消費する。`event_id`は`@orch status`の`review_returns[].event_id`から取得する。ackしない返却は未消費として次回statusにも残るが、planが承認済みで、返却の完了時刻が承認時刻以前の解決済み返却は表示から自動除外する。承認時刻や完了時刻を判定できない返却は安全側で表示を残す。

高さ28行以上・幅112列以上で計画が存在し、ワイド一覧の条件（幅160列以上・高さ32行以上）を満たさない場合、現在行の下に`FLOW interview(要件) ━━━▶ plan(計画) ━━━▶ task ━━━▶ provider`を表示する。その下に要件・plan・taskを同じ列位置で表示し、複数taskは有効なものを優先して最大2行表示する。幅112列未満では表を省略して既存の計画・task表示を優先する。確認済みの工程は緑、現在の工程は黄色、次に進む矢印だけをblinkで強調する。端末やtmuxがblinkに対応しない場合も、工程名と状態文字は残る。

`人:`／`人が`を含む人向けの操作案内は黄色太字、実行可能な`コマンド:`行と確認欄内の`@orch ...`／`agent-status ...`はマゼンタ太字で表示する。実行commandを案内文から色でも判別でき、文字列のラベルも残る。
monitorの警告行は幅に関係なく`⚠ WARNING | plan=<短い題名> (<id>) | <理由> | 次=plan-work再開`と短縮する。理由が省略された場合は`@orch status`の`workflow_warning`で全文を確認できる。

人の操作が必要な停止点では、monitorに自然文の案内と短い安全な確認commandを同じ行で表示する。例えば
`人の操作: agent完了後に内容確認 | 確認: @orch status` のように表示する。
この停止中にapprove commandは表示しない。agentの修正完了後、計画行に表示されるapprove commandを、内容確認後だけ実行する。
JSONの内部state操作を直接覚える必要はない。

draft planのAI reviewが`needs_human`／`changes_requested`、fanoutが`needs_human`、またはcritic/verifierの指摘が残っている場合は、計画欄に赤太字の
`⚠ WARNING`を表示する。`不足=...`が付く場合は、不足しているevidenceファイルを示す。これは「待機」ではなく、指摘を確認して
plan-workを再開する停止点である。対象repo/worktreeが原因の場合は、monitorには短い理由と再開操作を表示する。dirty file・予定docs worktree/branchなどの詳細は`@orch status`の`workflow_warning`で確認する。

未割当taskは状態、待機理由、次のステップを順に表示する。例えば `plan=draft` のtaskは
`次=planレビュー/承認後に割当`と表示し、計画欄でagentか人の担当を確認できるようにする。

幅100列以上のtask行は `agent  phase  task  state  内容  次=...` の空白区切り列で表示する。
例: `  codex  coding  task-1  busy  内容=monitor修正  次=testを実行`
最後の列にPR、test、revisionをまとめ、端末幅に合わせて各列を省略する。
taskのstateと`test=`は既存ANSI色で強調するが、色なしでも文字列だけで状態を判断できる。
通常のTASK行ではPR番号とtest結果をtaskの実行情報として表示し、PRのreview判定は上のcross-review欄を正本として一度だけ表示する。
計画・設計欄はorchestratorが進めるrequirement/plan/taskの現在地・担当・次の操作を示し、TASK欄は個々の実行taskと担当agentの状態を示す。
既定の`割当・進行中`表示では完了taskを省き、`a`で`全task`へ切り替えたときだけ完了taskも一覧へ含める。空いた行はcross-reviewのDone欄から最近のMERGED/CLOSED PRを最大2件表示するために先に確保する。
短いboardは上から時刻ヘッダー、`provider` pane状態、`PR・コードレビュー`、`計画・設計 | plan / review / 次`の順に表示する。
要件・plan・taskのartifact表に選択planのtask名・state・agentとplan IDなしのlegacy/error taskをまとめ、端末幅に合わせて列を右へ広げる。別planのtaskは現在の表へ混ぜない。通常表示は選択中planのtaskをj/kでスクロールする。`a`で全task表示にするとFLOWカードをtask一覧へ切り替え、広いpaneでも全planのtaskを確認できる。狭いpaneでは従来のTASK行へfallbackする。完了taskは件数行で確認し、taskの次の操作はFLOWとplan guidanceまたはTASK行で確認する。
完了task・待機pane・成功済みtest/reviewは緑色を使わず、通常の薄い表示にして、確認待ち・失敗・警告を優先する。
review-live paneは既定で画面高の20%を使い、残りをboardの状態集計へ割り当てる。必要なら
`AGENTS_MONITOR_REVIEW_LIVE_PERCENT=30` のように10〜50の範囲で上書きできる。monitorを再起動した
場合は既存sessionのreview-live高さも設定値へ再調整する。
boardではcross-review行を優先し、40行以上のpaneでは最大10行分の領域を先に確保する。40行未満では画面高の約4分の1（最低3行）を先に確保し、plan操作行を残す。残りの空き行はreviewへ戻すため、task/plan詳細が少ない場合は確保数を超えてreviewが表示される。例えば30行paneではplan操作行を守りながら最大7行分を先に確保する。

幅160列以上・高さ32行以上のboardは、計画・設計・taskを1件1行の一覧「計画・設計・タスク」で表示する。見出しは`計画・設計・タスク  あなたの番 N · 進行中 N · 待ち N · 完了 N`。列は`状態 | ID | 内容 | 段階 | 次にやること`で、planの親行とtask行を同時に表示する。cross-review行を先に確保し、残りを一覧に使う。`a`で完了と未承認planのtaskを含む全件表示へ切り替え、`j/k`でスクロールする。幅・高さが足りない場合は従来の短い表示を使う。

- **状態**: `あなたの番`（人の操作待ち）、`進行中`、`待ち`（依存・review・空きagent待ち）、`完了`。
- **ID**: 短い表示ID（`I11`、`I02-P01`、`I02-P01-T001`）。`plan-interview-…`のような完全IDは行に出さない。
- **内容**: title。agentが実際に割り当てられている場合だけ`[codex]`のように末尾へ付ける。
- **段階**: `要件›計画›レビュー›承認›作業›PR`のうち現在地を`[ ]`で囲み強調する。幅150列未満では`③レビュー`の短縮形にする。
- **次にやること**: `あなた: 計画を承認`、`bot: 次の作業を準備中`、`codex: 作業中`のように「誰が・何を」を短い日本語1句で示す。

`あなたの番`の行の直下には、次の操作を`→ <command>`で表示する（`@orch plan approve <plan-id>（内容確認後）`、`@orch task <task-id>`、`@orch assign <task-id> <agent>`、`agent-status workflow-pipeline-advance --retry --plan-id <plan-id>`など。計画の `@orch plan approve` は予備で、通常は docs PR をマージすれば bot が承認するので打たなくてよい）。完全IDを使い、幅を超える場合は空白で、空白がなければ文字単位で字下げした継続行へ折り返す（IDは省略しない）。docs PRのURLは幅に収まる場合だけ`→`行に付ける。planでは`詳細: @orch summary --plan-id <plan-id>`も付け、収まらなければ次の行に出す。docs PR未作成のplanは`agent-status summary -w <workspace> -p <plan-id> -m`（別state rootなら`-s <state-root>`付き）を`→`行に出す。

停止理由・未完了reviewer・判断・入力文（paneへ貼る長い指示文）は一覧に出さない（docs PR URLだけは上記のとおり幅に収まれば`→`行に付く）。monitorはtmux内でキー操作なしに読まれる前提のため、これらはread-onlyの`@orch summary --plan-id …`（停止理由を日本語訳＋原文、未完了review、docs PRを表示）や`@orch task …`で確認する。英語の停止理由は短い日本語に置き換え（例: `docs PR merged before cross-review was fully approved` → `レビュー完了前に docs PR がマージされた`）、対応表にないものは原文のまま示す。narrow幅の案内行も同じ日本語訳を使う。

staleなplan-work taskは、draft planとreviewが実際の自動再割当条件を満たす場合だけbot待ちにし、その他は人の確認対象とする。自動割当が無効ならready実装taskを`あなたの番`にして`→ @orch assign <task-id> <agent>`を表示し、有効ならbot待ちとして表示する。未回答のInterviewは`あなたの番`（`→ monitor で o キー → 質問を見て回答を入力`）、置換済みtaskは通常一覧から外す。所有者/planが不明なtaskは`あなた: 所有者と計画を確認`とし、判明するまで割り当てない。警告、計画task通知、pipeline eventはこの一覧に表示しない。

**o キー（質問に回答）**: interview の質問があなたの番のとき、monitor で `o` を押すと、monitor の画面に質問の全文と入力欄が出る。回答を打って Enter で、担当の @orch bot の pane へ送る（画面は切り替わらない）。Esc でそのまま monitor に戻り、何も送らない。回答待ちが複数なら番号で選ぶ。bot が作業中やお知らせ画面のときは送らずに理由を出すので、少し待って `o` で再送する。（bot の pane で直接答えるときは、Esc を押すと Claude Code の作業が中断されるので注意。）

**o キー（判断待ちの task）**: agent が人の判断を待って止めた task（担当なし・`lifecycle_status` が paused/blocked・PR なし。`plan-hold` で止めたものは除く）は、行に `あなた: 判断待ち（o キーで答える）` と出る。`o` で、止まった理由・agent が残した次にやること・前の task（依存先）が残したことが出る。判断を打って Enter で、task に記録して（`human_decisions` に前の記録も残す）止めた印を外し、bot が空いた agent に割り当てる。agent は `next_action` の先頭の「人の判断」に従って進める。コマンドでは `agent-status task-decide --task-id <id> --answer <判断>`。

**pane の印と棚上げ**: monitor は worker pane を並び順ではなく tmux の印（`@aw_role=worker`・`@aw_provider`・`@aw_name`）で見分ける。CLI が起こし直されたら、その役目の再開文（resume）を 1 回送る。閉じた pane は `@orch pane-restore [役目]` で作り直す。人の答えを `human_wait_shelve_days`（既定 3 日）待ったものは棚上げされ、「待ち」に `棚上げ中（o キーで再開）` と出る。詳しくは [workflow.md](workflow.md)。

docs PR が MERGED の draft plan は、人の merge を承認として次の見回り（60 秒以内）で bot が plan approve する。それまでの短い間は「あなた: 計画を承認」（`→ @orch plan approve …`）などが見えることがあるが、人の操作は不要。bot の承認が失敗したときだけ止まり、原因を直して `agent-status workflow-pipeline-advance --retry --plan-id <id>`。

```text
計画・設計・タスク  あなたの番 2 · 進行中 1 · 待ち 0 · 完了 0
状態        ID                内容                             段階                                次にやること
あなたの番  I01-P01           対象repoだけに最小権限で動かす   要件›計画›レビュー›[承認]›作業›PR   あなた: 計画を承認
    → @orch plan approve plan-interview-e6ee7a3b-…（内容確認後）   詳細: @orch summary --plan-id plan-interview-e6ee7a3b-…
あなたの番  I02-P01           Phase 0のdocsと計測              要件›計画›[レビュー]›承認›作業›PR   あなた: 不足レビューの対応
    → monitorで i キー → 不足レビューを依頼（保留なら詳細を見て判断）   詳細: @orch summary --plan-id plan-interview-052fca37-…
進行中      I02-P01-T001      Webhook 受信 [codex]             要件›計画›レビュー›承認›[作業]›PR   codex: 作業中
```

`summary -m`を実行すると、`# Workflow summary: ...`から始まる仕様、現在のreview状態、task一覧をMarkdownで表示する。

| 表示 | 人が次にすること |
| --- | --- |
| `あなたの番`・質問に回答 | monitor で `o` キーを押し、質問を読んで答える（担当の @orch bot の pane へ送られる）。`@orch status` は質問本文を表示するコマンドではない。最後の発言が人なのに回答記録が未反映なら、再回答せず担当 agent に記録の照合を依頼する |
| `あなたの番`・不足レビューの対応 | `@orch summary --plan-id <plan-id>` で不足 reviewer と docs PR を確認する。monitorの`i`キーで「入力文・不足review」を待機paneへ送り、merge済みHEADへのread-only reviewと結果同期を依頼するか、保留を指示してdraft/needs_human・task未割当のまま止める。review結果が同期されるまで docs PR のマージや `--retry` をしない |
| `あなたの番`・レビュー指摘を確認 | review reportとCOMMENTを確認する。承認可能ならdocs PRをmergeする（plan approve は bot がする）。修正が必要ならfollow-up修正・再レビューを依頼する |
| `CHANGES_REQUESTED`・docs PRが未merge | 指摘対応のplan-workを待つ。修正後のHEADでreviewをやり直し、全reviewerの結果を確認してからmergeへ進む |
| `あなた: 所有者と計画を確認` | `@orch task <task-id>` で所有者と plan を確認する。正本が決まるまで割り当てない |
| 別の project の pane | monitor は workspace（`AGENT_WORKFLOW_WORKSPACE`、無ければ monitor のフォルダ）の中にいる pane だけを agent として数え、割り当て・送信する（上の provider 行は確認用に全 session を出す）。cross-review の通知は repo ごとに、repo のあるフォルダ（repo と worktree の親）の中の pane にだけ、その repo の分だけ送る。パスは実パスで比べる。中に無い・cwd を読めない・REPOS に無い repo のときは送らず保留し、次の巡回で再試行 |
| stale task | `@orch task <task-id>` と checkpoint、担当 pane を照合し、元の task の復旧か終了を判断する。agent が止まったままなら `agent-workflow status unassign --workspace . --task-id <task-id>` で割り当て待ちに戻す（branch・worktree・checkpoint は残り、次の agent がそこから続ける）。自動では戻さない |

不足 review が現行 HEAD で承認された場合は `agent-status workflow-review-sync --plan-id <plan-id>` で plan の review 状態を同期し、停止が解除されたことを再確認する。同じHEADのreview結果がCOMMENTや未完了reviewを示す場合も、同期でreviewer一覧と指摘を更新し、全員APPROVEになるまでは停止を維持する。高リスク plan は review が揃っても Phase 0 の実測と Go 判断が終わるまで承認しない。

```mermaid
flowchart TD
  D[plan.status=draft] --> P[docs PR OPEN<br/>ai_review=pending<br/>workflow:review-pending]
  P -->|all current-head APPROVE| A[ai_review=approved<br/>workflow:approved]
  P -->|全report完了・COMMENTあり| C[ai_review=needs_human<br/>cross_review_status=reviewed<br/>workflow:reviewed<br/>人がfinding確認<br/>自動承認の条件を満たせばapproved]
  P -->|指摘あり| F[plan-work follow-up<br/>workflow:changes-requested<br/>同じdocs PRの新HEAD]
  F --> P
  P -->|人がPRをMERGE（review途中でも）| A2[botがmergeを承認とみなしplan approve]
  C -->|人がdocs PRをmerge| A2
  A2 -->|失敗| H[NEEDS YOU: 原因を直して --retry]
  A --> G{auto_plan_to_assign=true?}
  G -->|no| HM[人がdocs PRをmerge → botがplan-approve]
  G -->|yes| RISK{risk low/medium?}
  RISK -->|yes| AP[controller plan approve]
  RISK -->|no: high/unknown| HH[NEEDS_HUMAN<br/>blocked.retryable=false<br/>label=workflow:approvedはreviewのみ]
  HH --> HR[人がrisk/必要なGo判断を確認]
  HR -->|引き受ける| HM
```

PRの`workflow:*` labelはcross-review結果を示す。`workflow:reviewed`はCOMMENTが残るため未承認、`workflow:approved`はreviewer全員が現行HEADを承認した状態である。labelは表示用でGitHubのmerge protectionではなく、`workflow:approved`でもhigh/unknown-risk planの人によるrisk判断・plan approvalを省略できない。review結果に応じてPR labelも更新される。状態ごとのfieldとcommandは[workflow artifact lifecycle](workflow-artifacts-lifecycle.md)の表を正本とする。

`Ixx-Pnn`は表示用IDなので、`@orch summary`などには`→`／`詳細:`行にある完全plan IDを使う。現在`@orch Ixx-Pnn review again`という直接commandはない。`@orch summary`は状態確認のみで、review起動やretryではない。`@orch review ack <event-id>`もplan-work review returnのack専用であり、docs PR reviewを再実施しない。manual merged-HEAD reviewを依頼する場合は、`i`キーの「入力文・不足review」を使い、reportが同期されるまではdocs PRをmergeしない。

通常幅の案内行は `人の操作: 確認: @orch summary --plan-id … | 次=…` の形で表示する。ワイド一覧には入力文を表示しない。入力文（「入力文・不足review」「入力文・保留」など）は`i`キーの送信メニューと`plan_review_input_prompts`が保持し、前者は不足したproviderのreviewをmerged HEADでread-only実施し、結果をplanへ同期する依頼、後者は現在のdraft/needs_human状態を維持し、task割当・retry・approveを止める依頼とする。入力文の表示は送信・状態変更を伴わない。

interactive monitorでは `i` で不足reviewerが1名のplanの送信メニューを開き、番号キーでplanと宛先reviewer paneを選ぶ。選択した文面だけを同じrepoにある一意な待機paneへ貼り付けて送信する。review metadata・task所有・pane状態を送信直前に再確認し、いずれかが変わっていれば送らない。active taskはagent indexの`current_task_id`が指すtaskが`done`または`stale`でない場合を指す。複数monitor間の送信は`monitor-pane-send.lock`で直列化し、2秒以内に取得できなければ未送信として戻る。busy・不在・複数一致のpaneも対象外。送信だけではあなたの番表示は消えず、review結果のplan metadata同期後に更新される。`Esc` または `q` でメニューを閉じる。通常の `@orch` 操作や保留指示はこのキーでは送信しない。

| 状態 | 自動割当 | 次の実行者・案内 |
| --- | --- | --- |
| approved plan の ready 実装task | 有効 | bot が空きworkerを評価・割当 |
| approved plan の ready 実装task | 無効 | 人が担当を選び `@orch assign <task-id> <agent>` |
| draft plan の復旧可能な stale plan-work | 有効 | bot が旧claimを解放して再割当 |
| 上記以外の stale plan-work | 無効または復旧条件外 | 人が `@orch task <task-id>` で停止理由を確認 |
| review済みでtask草案のないdraft plan | どちらも | 人がagentへtask草案を依頼し内容を確認 |

自動割当が有効な場合、`bot · ready taskを評価`はmonitorの各巡回で`assign-ready`を呼ぶ処理を指す。`bot · 空きagentへ割当`は、所有taskがなく、配送先paneもidleと確認できるworkerへの割当・通知を指す。自動割当が無効な場合は人による担当選択と`@orch assign`を示す。paneで主taskを実行中のproviderに別taskを渡す背景subagent workerは現行の割当対象ではない。将来追加する場合は、背景workerを別identity、別worktree、別checkpointで登録し、provider paneの`current_task_id`を触らずに割当・通知・復旧を行う。計画docsと実装taskが同じファイルを編集するときは同時実行を避ける。この背景worker経路は設計案としてcross-reviewで評価する。

一覧の`I01-P01-T001`形式は既存のrequirement、plan、taskを作成時刻順に並べた表示用IDである。操作コマンドとstate fileは従来の完全IDを使う。過去データを後から取り込んだ場合は表示番号が変わり得るため、永続的な短いIDの採番・逆引きは別のstate契約として実装する。
短いboardでも最低3行（summary、Open、PR）を確保し、task詳細を先に省略する。
100列未満は短い従来形式へ切り替える。monitorのboardとreview-liveは異常終了時に
終了コードが0以外なら3秒後から段階的に再起動する（最大30秒間隔）。
`q`やCtrl-Cによる正常終了（終了コード0）は再起動しない。再起動ループを止める場合は
`tmux kill-session -t agent-workflow-monitor` を使う。

pane状態行には、agent paneの`作業中`、`確認待ち`、`入力途中`、`待機`などの状態を表示する。
cross-reviewのbackground workerが実行中の場合は、該当providerを`レビュー中`として表示する。review-liveの活動が終わると、pane本体の状態（通常は`待機`）へ戻る。
taskのstateとは別に扱い、確認待ちのpaneを見落とさない。taskがある場合は計画セクション内のartifact表で
task summary、state、agentを確認できる。次の操作と未割当理由は狭いpaneのTASK fallback行またはplan guidance行で確認できる。provider行はboardヘッダー直下に1行で表示する。

タスク欄の`現在の作業task未登録`は、paneの作業内容を推測していない状態を示す。
手動作業の内容を表示するには、task stateを登録し、agent indexの`current_task_id`を更新する。

取得失敗は`unknown`と表示し、推測で`done`にしない。GitHub APIが遅くてもpane stateの更新を
止めない。

## orchestrator状態表示

monitorはlocal workflow stateから次を計画セクション内に表示する。

- requirementの`needs_clarification` / `clarified`件数
- planの`draft` / `approved`等の件数
- taskの未割当、割当済み・実行中、完了件数
- 未割当taskのsummaryと待機理由
- draft planのplan_id、ai_review状態、task数

高さ24行以上・幅100列以上のpaneでは、計画・設計欄に`Active / Pending`と`Recent Pipeline Events`を追加する。案件行はrequirement/plan/taskの同じ系列をまとめ、Interviewの回答待ち・残質問数、PlanReviewのround・上限、Assignedのtask/provider、Queueの未割当件数・待機理由を表示する。plan/taskが完了した系列はActive一覧から外し、完了件数に含める。

pipelineイベント欄は`<state-root>/pipeline/events.jsonl`の直近2件から、時刻、既知のstage/actionラベル、安全なtask/plan/requirement IDだけを表示する。配送完了eventでは検証済みのproviderとtmux pane IDも表示する。イベント欄では自由記述のreason、会話本文、provider promptを表示しない。Activeカードと現在の計画・警告は題名の後に識別用IDを表示する。生成された`plan-interview-<UUID>`は`plan:<先頭8桁>`、`interview-<UUID>`および単独Interviewのrun UUIDは`interview:<先頭8桁>`と表示する。独自ID、状態ファイル、操作コマンド内の完全なIDは変更しない。単独Interviewの題名は要件、runのsummary、最初の質問文の順に取得し、どれも無ければIDだけを表示する。質問文のみを使い、回答本文は表示しない。Queue待機理由はtask stateから短く表示する。不正なJSONやsymbolic linkは無視する。terminalの空き行が少ない場合はActive行とイベント行を減らし、current actionやcross-reviewを優先する。高さ24行未満または幅100列未満では新しい欄を隠し、従来の短いmonitor表示を維持する。

```text
計画・設計 | plan / review / 次 | pipeline (未割当:2 / 実行中:1 / 完了:4)
  Active / Pending
  pipeline: 課金フロー | req-004  Interview: 回答待ち R2 残質問2件
  pipeline: 通知機能 | plan-002  PlanReview 2/3 (critic/verifier確認中)
  pipeline: 自律workflow設定 | plan-001  Assigned plan-001 → task-a (codex 実行中)
  Recent Pipeline Events
  event: 23:35:02 Interview req-004 — 回答を記録
```

artifact表の「未割当」は`pipeline_managed=true`かつagent未割当のtaskを指す。ERRORレコードと
plan IDを持たないpipeline管理外のlegacy taskは、広いpaneのartifact表または狭いpaneのTASK fallback行に表示する。別planのtaskは現在のFLOW表から除外し、`a`の全task表示で確認する。未割当理由と次の操作は狭いpaneのTASK行またはplan guidanceで表示する。

未割当理由はassign-readyの判定順に合わせ、状態不一致、`plan=<status|missing>`、`revision-review=<status|unresolved>`、`依存待ち=<task-id>`、`execution-context=ambiguous`、`空きagent待ち`を表示する。内容と待機理由は端末幅に合わせて短縮する。判定は同じlocal state snapshotに基づく。未割当・割当済み・実行中taskをartifact表に表示し、同じpipeline taskを重複表示しない。

| 表示 | 対応 |
|---|---|
| `状態=<state>/<task_status>` | task状態を修復または人判断へ戻す |
| `plan=missing` / `plan=<status>` | plan作成・review・approveを完了する |
| `revision-review=...-invalid` | revision review JSONを修復する |
| `revision-review=...-unresolved` | findingを解消して再reviewする |
| `依存待ち=<task-id>` | 依存taskの完了を待つ |
| `execution-context=ambiguous` | 使用するrepo/worktreeをtaskへ明示する |
| `空きagent待ち` | agentが空けば自動assignされる |

`割当済みtaskなし（未割当 N件）`は実行担当がまだ決まっていない状態を示す。端末高さ・幅により表示を省略する場合も、可能な範囲で`… 他 N 未割当: task-id(reason)`としてtask IDと待機理由を表示する。

設計taskの行には life=<continue|paused|blocked|cancelled|done> と 次=<next_action> を表示する。
life または next_action が欠落した非cross-reviewの設計taskは tracking=missing として割当待ちにし、
計画欄の次操作を lifecycle_statusとnext_actionを記録 にする。設計だけ作られて継続・停止が不明な
課題（例: Social Push Relay）をmonitorから消さず、再開・停止の判断を追跡する。
記録は `agent-status task-track --workspace <ws> --task-id <id> --lifecycle-status continue|paused|blocked|cancelled|done --next-action '<次の行動>'` で書く（割り当て前の task だけ。monitor の行にこのコマンドを出す）。continue にすれば割り当て対象に戻る。

## 表示すべき状態

| 表示 | 意味 |
|---|---|
| `作業中` | heartbeatが有効でagentが実行中 |
| `人確認待ち` | 通常の確認・選択待ち |
| `BLOCKED` | 外部依存、権限、他taskで停止 |
| `STALE` | 設定された`stale_after_seconds`以上heartbeatなし（既定600秒） |
| `NEEDS YOU` | review上限、仕様判断、merge判断 |
| `APPROVED` | cross-reviewは完了、人のmerge待ち |

## monitorがしないこと

- monitorは一般的なpane操作を行わない。自動配送は、設定済みagentの一意なidle paneへの検証済みassignment eventだけとする。人が`i`メニューで不足review文面と宛先を明示選択した場合に限り、同一repo内の一意なidle reviewer paneへ手動送信できる。current taskを持つproviderは候補から除外し、送信直前にも再確認する。手動送信とassignment配送はmonitor間共有の`monitor-pane-send.lock`で直列化し、lock取得は2秒で打ち切る。再起動時のresume prompt投入はlauncherが担当する。
- PRを自動mergeしない
- taskを人の承認なしにcodingへ進めない
- screenshotを外部APIへ自動uploadしない

## @orch tick（2026-12-30〜）

流れを進める 3 つ（`sweep`・`advance`・`workflow-pipeline-advance`）は、`agent-orchestrator-controller` が
`AGENT_WORKFLOW_ORCH_TICK_INTERVAL` 秒（既定 60、0 で止める）ごとに行う。monitor を閉じていても進む。

- 同時に 2 つが走らないよう、`<state root>/orch-tick.lock` を取る。取れなければその回は飛ばす。
- monitor が進めるときも同じ `run_tick`（同じ lock）を通る。lock が取られていればその回は飛ばす。
- 結果は `<state root>/orch-tick.json`。controller が間隔の 3 倍以内に進めていれば、monitor は
  この 3 つを行わず表示だけにする（pipeline の欄に「controller が進めています」）。
- tmux の pane の空きを見る割り当て（`assign-plan-work`・割り当ての通知）は、当面 monitor に残す。
- `<state root>/automation.disabled` を置くと、tick はすべて止まる。
- controller の `advance` には割り当て先を渡さない（pane が空いているかは tmux を見る monitor にしか分からない）。controller が進めている間、monitor は空いている pane の agent だけで `assign-ready` を行う。
- `automation.disabled` を置くと、monitor の `assign-ready`・自分で進める tick も止まる。

「あなたの番」の項目が、人の待てる時間（`next_actor.py` の表、48 時間）を過ぎると、次にやることの前に `N日待ち` と出る
（例: `3日待ち · あなた: PRを確認してマージ`）。時刻は停止した時（`blocked_at`）、無ければ最後の更新（`updated_at`）から数える。
