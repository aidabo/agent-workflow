# Orchestrator commandの入口

人・orchestrator・workerの責務分担は[orchestrator role](orchestrator-role.md)を参照する。`@orch status`、`tasks`、`task`、`command`、`summary`はcontroller sessionなしで直接読み取り、`@orch cancel`も停止中に即時処理する。cancel以外の変更commandはcontrollerのqueueへ送る。

最初の複数agent tmux構成では、既存のJSON workflow stateを正本として使う。
各provider paneは、他のagent paneへ直接書き込まず、正規commandを送信できる。

```bash
agent-workflow orchestrator command \
  --workspace "$WORKSPACE" --actor codex \
  --idempotency-key "codex-$(date +%s%N)" --verb status
```

provider paneではshell adapterの`@orch`も使える。`command`と`cancel`はcontroller停止中に必要なため`@orch` adapterから直接実行する。`agent-workflow orchestrator command`はcontroller経由のworkflow commandをqueueするCLIである。

```bash
@orch help
@orch status
@orch tasks --state busy
@orch adopt --project 30-social-push-relay --task-id sns-relay-phase0
@orch interview
@orch assign task-001 codex
@orch plan "検索結果をCSVでexportする"
@orch plan --requirement-id req-001 --title "仕様から実装計画を作成"
@orch plan approve plan-req-001   # 手動の予備（ふだんは docs PR のマージで bot が承認）
@orch explain-video --lang ja --voice voicevox:84
```

`interview`はproviderを省略すると、開いているpaneの`CROSS_REVIEW_AGENT`／agent名をdefaultとして使う。利用者向けの入口は`@orch interview`だけとし、その後の質問・回答・履歴保存はprovider agentが内部処理する。利用者はrun IDやquestion IDを入力せず、自然文で回答する。summaryをcloseした後は、agentが内容を人間向けに表示して確認を求め、明示確認後にplanへ進む。`@orch help`はqueueへ登録せず、利用可能な形式を表示する。

内部ではinteractive run、質問、回答、自由発言をfile-backed stateへ保存する。これらの内部command形式は利用者向けAPIではない。
interactive runは回答後も継続し、agentが次の質問を追加できる。仕様が固まった時点でagentが内部closeを実行して`awaiting_confirmation`にし、summaryを表示する。利用者の明示確認後に`confirmed`になる。
状態遷移は`interactive ⇄ awaiting_answer → awaiting_confirmation（summary表示）→ confirmed（agentが利用者の明示確認を記録）`。close後のask／note／answerと、確認前のplanは受け付けない。既存の`confirmation_status`なしのrequirementは後方互換でplanできる。
close時のsummaryはagentの要約としてrunに保存され、次のrequirement／plan生成へ渡す。
close summaryは構造化JSONで、background／users／problem／desired_outcome／scope／non_goals／constraints／acceptance_criteria／open_questions／assumptions／risk_levelを含める。open_questionsは空、acceptance_criteriaは1件以上必要で、成功すると`requirements/interview-<run_id>.json`が`status: clarified`で作成される。
型はbackground／problem／desired_outcomeが文字列、その他の項目（risk_levelを除く）が文字列配列、risk_levelが`low`／`medium`／`high`。summary内の余分なキーはrequirementへ保存しない（runの原文履歴には保持する）。同じrunが途中失敗後に再closeする場合だけ、自分のrequirementを更新できる。

`tasks --state STATE`はtask一覧を絞り込む。`status`は全体集計専用で、引数なしで使う。引数なしの`@orch`はhelpをstderrへ表示して終了コード2で終了する。

`@orch command COMMAND_ID`はqueue内または完了済みcommandのstate/resultを読み取る。`@orch cancel COMMAND_ID`はqueued commandか、lease期限が切れて処理ownerが停止しているprocessing commandだけを取り消す。処理ownerがまだ動いているcommandはcancelできず、cancelは利用者が明示した場合だけ実行する。`@orch status`の`queue_summary`は5分以上queuedのcommandとlease期限切れprocessing commandを示す。`expired_processing_command_ids`にあり`stale_processing_command_ids`に無いcommandはownerが動いているため待ち、`stale_processing_command_ids`にあるcommandは`@orch command ID`で確認して必要ならcancelする。

`adopt`は`docs/plan.md`がapprovedと示すproject taskだけをworkflow stateへ明示採用する。source文書は変更せず、採用後もtaskは未割当で残る。source metadataが変わっても再実行は既存taskを変更せず、`source_changed`と現行source情報を返す。adopted planはworkflow summary/videoのinterview plan候補には含めない。

`explain-video`は、`requirements/<requirement_id>.json`が`status: clarified`で、`requirement_id`に紐づくapproved planが存在する場合だけ、spec／plan／plan所属taskをまとめたvideo request manifestを作成する。`--plan-id`でplanを指定でき、省略時は最新のapproved planを使う。`--lang`は`ja`／`en`／`zh`／`zh-TW`、`--voice`は`voicevox:84`のような形式、`--bgm`はworkspace相対の公開済みassetだけを指定する。出力は`.agent-workflow/state/orchestrator/video-requests/<command-id>.json`。動画runnerの実行は別境界で行い、未確定仕様から動画を生成しない。

`@orch plan TEXT`はTEXTをtask説明兼planタイトルにする簡易構文である。plan内容の元になるclarified requirementは別途必要で、未作成なら先に`@orch interview`で要件を確認する。clarified requirementが複数ある場合は`--requirement-id`が必須で、黙って選択しない。plan IDを省略すると`plan-<requirement_id>`が使われ、同じ`plan_id`・同じrequirementの既存draft／approved planは再利用する。別のrequirement、または別statusの既存planに同じIDを使う場合は拒否する。planは`workflow_contract: "v1"`付きのdraftとして生成され（interview確認から作るplanと同じ）、docs PR → cross-review → docs PRのマージ（=承認）の通常フローに乗る。承認まではtask assignや実装へ進まない。titleが`approve`で始まる場合は引用符で囲み、`approve`だけのtitleは`--title approve`で指定する。
ふだんの承認は、人が計画のdocs PRをマージすること。botが次の見回り（60秒以内）でplan approveして割り当てへ進める。`@orch plan approve PLAN_ID`はbotの承認が使えないときの手動の予備で、人が内容を確認した後だけ実行する。approveはtask依存関係とclarified requirementを検証し、`ai_review`がある場合はapproved状態かつ未解決findingがないことも検証する。workflow成果物フォルダがあるplanでは、紐づくdocs PRのGitHub状態も確認し、MERGEDでなければ承認しない。成功後にassign可能になる。
この人の承認境界は現在、provider promptと運用で守る信頼境界である。`@orch`のactor値は自己申告なので、agentが人間を名乗ることをコードだけでは防げない。強い承認が必要なrepositoryでは、内容確認後にprovider pane外の人間terminalから次を実行する。

```bash
bin/agent-status plan-approve --workspace "$WORKSPACE" --state-root "$WORKSPACE/.agent-workflow/state" --plan-id plan-001
```

plan draftへのtask追加はagent内部の`task-draft` handoffで行う。現行CLIではtaskは作成時点で`task_status: ready`になり、plan approve後にassign可能になる。controller経由の`@orch plan approve`はworkflow成果物のdocs PR merge状態を検証し、承認成功後は`auto_assign.state=waiting_for_idle_pane`を返す。実際の自動割当はmonitorが一意にidleなworker paneを確認してから行う。`AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS=codex,claude,deepseek`があれば候補に使い、無ければ`AGENTS_YAML`、workspaceの`agents.yaml`、同梱`agent-notify/agents.yaml`の順に候補を探す。ただし`AGENTS_YAML`を明示した場合はそのファイルだけを使い、存在しない・読めない場合はfallbackしない。`<state-root>/auto-assign.disabled`は自動割当を停止する。providerを解決できない場合はmonitorに表示された`@orch assign`を人が実行する。人のassign操作は手動運用・例外対応として残す。

`@orch start`／`@orch up`と`@orch stop`／`@orch down`は専用tmux orchestrator sessionをローカル操作する。
workflow mutationをqueueへ送るcommandではない。`bin/agent-workflow agent orch`はorchestratorをdetach起動してからworker sessionを起動し、orchestratorを起動できない場合もwarningを出してworkerの起動を続ける。

controller経由の変更commandは次の場所へ保存される（read-only commandは保存しない）。

```text
<workspace>/.agent-workflow/state/orchestrator/
  commands/<command-id>.json
  idempotency/<key>.json
  results/<command-id>.json
```

`agent-orchestrator-controller`がqueue内のcommandを処理する。同じidempotency keyとpayloadで再実行すると元のcommand IDを返し、異なるpayloadで同じkeyを再利用すると拒否する。既存のassignment lockがJSON mutationを直列化するため、複数paneから同時にqueueへ送信できる。

読み取りcommandは`status`、`tasks`、`task`、`command`、`summary`で、adapterがstate JSONを直接読み取るためcontroller sessionが止まっていても応答する。`cancel`もcontroller停止中に実行し、利用者の明示指示がある場合にqueued commandかowner停止済みprocessing commandを取り消す。その他の変更commandはcontroller停止中も受け付けるが、`queued`は実行完了を意味しない。出力されたcommand_idを保持し、controller起動後にresultを確認する。`interview`と`answer`はfile-based interview run recordを変更し、`assign`は既存のstatus／plan／dependency／notification gateへ委譲する。SQLite化とprovider UI内のnative hookは後段のcontrol-plane課題であり、現在の正規fallbackは`@orch` shell adapterである。

`bin/agent-workflow orchestrator start`はcontroller pane、`agents.yaml`で設定したprovider pane、monitor paneを構成する。`start-orchestrator`は1 paneの互換commandとして残る。

provider-native startup adapterはClaudeの追加system promptとCodexのinitial promptに対応する。DeepSeekは`bin/agent-orchestrator-deepseek`を使い、実行時に`DEEPSEEK_API_KEY`を必須とし、launcherへkeyを保存しない。旧credential入りlauncherは無効化してから置き換える。限定的なprovider smokeは`scripts/orchestrator-provider-e2e.sh`で実行でき、DeepSeekは明示指定時だけ含まれる。
例：`ORCH_E2E_PROVIDERS=claude,codex scripts/orchestrator-provider-e2e.sh`。完全なlocal smokeは`ORCH_E2E_PROVIDERS=claude,codex,deepseek scripts/orchestrator-provider-e2e.sh`で実行し、新規発行した`DEEPSEEK_API_KEY`を必要とする。harnessが初期commandとして受け付けるのは読み取り専用の`@orch status`だけである。利用者向けの起動・終了手順は[operator guide](operator-guide.md)にまとめる。
`@orch status`には、完了したplan-work reviewの未消費返却を`review_returns`として最大20件表示する。返却には`kind=review`、task/plan、checkpoint由来の`next_action`・`resume_note`・review結果が含まれる。保存先は`<state-root>/returns/orchestrator/`で、worker用`notifications/<agent>/`とは分離する。planが承認済みで、返却の完了時刻が承認時刻以前の解決済み返却は、ackしなくても表示から自動除外する。承認後に完了した返却や時刻不明の返却は除外せず、orchestratorが結果を確認してから必要な場合だけ人間へ自然文で確認する。

`@orch status`の`next_instruction`は`actor`、`action`、`command`、`requires_human`を返す。優先順位は(1)未確認review返却、(2)stale/停止中task、(3)workflow警告、(4)summary確認、(5)人のplan操作、(6)agent/自動処理待ち。人の操作をagent待ちより先に案内する。`actor`は`human`/`agent`/`orchestrator`で、`command`は該当しなければ`null`。`requires_human=true`ならproviderはcommandを実行しない。review返却のackは内容とcheckpointを確認してから行い、plan承認の代用にしない。providerは各結果の後にstatusを読み直して短く案内し、monitorは常時表示を更新する。providerが無入力のまま新しい発言を自発的に送信する仕組みは、この段階には含まれない。

確認後は`@orch review ack <event_id>`で消費済みにする。`event_id`は`@orch status`の`review_returns[].event_id`を使う。
