# Orchestrator commandの入口

最初の複数agent tmux構成では、既存のJSON workflow stateを正本として使う。
各provider paneは、他のagent paneへ直接書き込まず、正規commandを送信できる。

```bash
agent-workflow orchestrator command \
  --workspace "$WORKSPACE" --actor codex \
  --idempotency-key "codex-$(date +%s%N)" --verb status
```

provider paneではshell adapterの`@orch`も使える（正規CLIもfallbackとして残る）。

```bash
@orch help
@orch status
@orch tasks --state busy
@orch interview --question "現在のproviderへ質問"
@orch interview
@orch interview codex --question "利用者は誰ですか"
@orch interview deepseek --question "DeepSeekを候補providerとして記録"
@orch interview claude codex --question "provider候補を記録"
@orch answer run-001 q-1 "利用者はスタッフ"
@orch assign task-001 codex
@orch explain-video --lang ja --voice voicevox:84
```

`interview`はproviderを省略すると、開いているpaneの`CROSS_REVIEW_AGENT`／agent名をdefaultとして使う。初回質問を指定する場合は`--question`を付け、質問を省略するとinteractive runを開始する。`codex`、`claude`、または`claude codex`のように明示したprovider候補はrun recordへ記録できる。現状は複数providerへ質問を自動配送するfan-outではない。`@orch help`はqueueへ登録せず、利用可能な形式を表示する。

`@orch interview`は質問なしでinteractive runを開始する。agentは`@orch interview ask RUN_ID "質問"`で質問と履歴を追加し、人間側の補足や質問は`@orch interview note RUN_ID "内容"`で保存する。回答は既存の`@orch answer RUN_ID QUESTION_ID VALUE`を使う。

`tasks --state STATE`はtask一覧を絞り込む。`status`は全体集計専用で、引数なしで使う。引数なしの`@orch`はhelpをstderrへ表示して終了コード2で終了する。

`explain-video`は、`requirements/<requirement_id>.json`が`status: clarified`で、`requirement_id`に紐づくapproved planが存在する場合だけ、spec／plan／plan所属taskをまとめたvideo request manifestを作成する。`--plan-id`でplanを指定でき、省略時は最新のapproved planを使う。`--lang`は`ja`／`en`／`zh`／`zh-TW`、`--voice`は`voicevox:84`のような形式、`--bgm`はworkspace相対の公開済みassetだけを指定する。出力は`.agent-workflow/state/orchestrator/video-requests/<command-id>.json`。動画runnerの実行は別境界で行い、未確定仕様から動画を生成しない。

`@orch start`／`@orch up`と`@orch stop`／`@orch down`は専用tmux orchestrator sessionをローカル操作する。
workflow mutationをqueueへ送るcommandではない。`bin/agent-workflow agent orch`はorchestratorをdetach起動してからworker sessionを起動し、orchestratorを起動できない場合もwarningを出してworkerの起動を続ける。

commandは次の場所へ保存される。

```text
<workspace>/.agent-workflow/state/orchestrator/
  commands/<command-id>.json
  idempotency/<key>.json
  results/<command-id>.json
```

`agent-orchestrator-controller`がqueue内のcommandを処理する。同じidempotency keyとpayloadで再実行すると元のcommand IDを返し、異なるpayloadで同じkeyを再利用すると拒否する。既存のassignment lockがJSON mutationを直列化するため、複数paneから同時にqueueへ送信できる。

読み取りcommandは`status`、`tasks`、`task`である。`interview`と`answer`はfile-based interview run recordを変更し、`assign`は既存のstatus／plan／dependency／notification gateへ委譲する。SQLite化とprovider UI内のnative hookは後段のcontrol-plane課題であり、現在の正規fallbackは`@orch` shell adapterである。

`bin/agent-workflow orchestrator start`はcontroller pane、`agents.yaml`で設定したprovider pane、monitor paneを構成する。`start-orchestrator`は1 paneの互換commandとして残る。

provider-native startup adapterはClaudeの追加system promptとCodexのinitial promptに対応する。DeepSeekは`bin/agent-orchestrator-deepseek`を使い、実行時に`DEEPSEEK_API_KEY`を必須とし、launcherへkeyを保存しない。旧credential入りlauncherは無効化してから置き換える。限定的なprovider smokeは`scripts/orchestrator-provider-e2e.sh`で実行でき、DeepSeekは明示指定時だけ含まれる。
例：`ORCH_E2E_PROVIDERS=claude,codex scripts/orchestrator-provider-e2e.sh`。完全なlocal smokeは`ORCH_E2E_PROVIDERS=claude,codex,deepseek scripts/orchestrator-provider-e2e.sh`で実行し、新規発行した`DEEPSEEK_API_KEY`を必要とする。harnessが初期commandとして受け付けるのは読み取り専用の`@orch status`だけである。利用者向けの起動・終了手順は[operator guide](operator-guide.md)にまとめる。
