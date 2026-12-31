# interviewから仕様・plan・task・動画まで

利用者は内部IDやqueue形式を入力しない。開始commandは`@orch interview`だけである。

## 利用者に見える次のステップ

workflowは前の段階が完了しても、次の段階へ進める条件と操作を利用者に示さなければならない。
monitorに状態だけを表示して「waiting」や「draft」で止めてはならない。停止理由と、利用者が
次に行う操作を日本語で表示する。

agent paneには、現在の段階と次のステップを必ず出力する。利用者が入力する必要がある場合は、
入力する文またはコマンドをそのpaneの案内に含める。taskをagentへ割り当てた場合は、assignment
notificationをagent paneの入力枠へ届け、taskの目的・完了条件・`next_action`を送信する。
monitorは同じ内容を一覧で確認するための画面であり、monitorだけを見ても「誰が、どこで、何を
入力し、何が終われば次へ進むか」が分かる必要がある。

確認済み要件のdraft planでtask草案が無い場合、またはplan reviewが`changes_requested`の場合、
orchestratorは計画・レビュー専用のtaskを一意に作り、同じworkspaceにいる空きagentへ割り当てる。
agentはplanとtask草案をまとめてreviewする。`needs_human`は自動割当せず、人の判断を待つ。
実装taskはplan承認前に割り当てない。同じreview版への重複割当はしない。

基本的な表示例は次の通りである。

| workflow状態 | agent pane / monitorに表示する利用者向け指示 |
| --- | --- |
| interview完了・summary確認待ち | 「仕様summaryを確認し、修正点がなければ確認してください」 |
| plan draft・review指摘あり | 「planの指摘を確認・修正し、再レビューを依頼してください」 |
| plan draft・承認待ち | 「planを確認し、よければdocs PRをmergeしてください（mergeが承認で、botがplan approveします）」 |
| task生成済み・assign待ち | 「設定時はcontrollerが自動assign。未設定時はtaskを確認し、`@orch assign <task-id> <agent>`を実行してください」 |
| assign済み・worker待ち | 「agent paneにtask指示を送信済み。workerの開始を待っています」 |
| worker完了・review待ち | 「成果物とテストを確認し、reviewまたは次の承認を行ってください」 |

`@orch`のmutationをagentが勝手に実行してはいけない承認境界では、paneに「人の操作待ち」と
明記する。逆に、承認後にcontrollerがassignment notificationを生成した場合は、通知を作るだけで
止めず、対象workspaceの正しいidle agent paneへ入力して送信し、送信結果をstateへ記録する。

```mermaid
flowchart TD
  U[人: 要望を自然文で入力] --> I[@orch interview<br/>interactive]
  I --> Q{聞き取りを続ける?}
  Q -->|質問・回答| I
  Q -->|summaryをclose| S[run=awaiting_confirmation<br/>requirement confirmation=pending]
  S -->|人がsummaryを確認してconfirm| C[run=confirmed<br/>requirement=confirmed]
  C --> P[controllerがconfirmed requirementからdraft planを自動作成]
  P --> PW[plan-workでtask草案・成果物を準備]
  PW --> DPR[workflow docs PRを作成・更新]
  DPR --> R[現行HEADのcross-review<br/>ai_review=pending<br/>PR label=workflow:review-pending]
  R -->|HEAD変更| R
  R -->|全員APPROVE| G{risk・auto_plan_to_assign gate}
  R -->|全report完了・COMMENTあり| CM[ai_review=needs_human<br/>cross_review_status=reviewed<br/>PR label=workflow:reviewed]
  R -->|CHANGES_REQUESTED| F[plan-work follow-upで修正<br/>PR label=workflow:changes-requested]
  F -->|同じdocs PRの新HEAD| R
  R -->|人がPRをmerge（review途中でも）| PAA[botがmergeを承認とみなしplan approve<br/>失敗時は原因を直して --retry]
  CM -->|承認可能| HR[人がdocs PRをmerge]
  HR --> PAA
  CM -->|修正が必要| F
  G -->|auto=false| DH[人がdocs PRをmerge → botがplan approve]
  G -->|auto=true| RG{risk low/medium?}
  RG -->|yes| PA[controllerがplan approve]
  RG -->|no: high/unknown| RH[NEEDS_HUMAN<br/>人がrisk/必要なGo判断を確認]
  RH --> HR
  PA --> T[approved planのtaskがready]
  DH --> T
  PAA --> T
  T -->|設定とidle paneが確認済み| AS[controllerが割当・通知]
  T -->|手動割当が必要| MA[人がtask-idとagentを指定して@orch assign]
  AS --> W[worker実行]
  MA --> W
  PA -. approved specを説明材料にする .-> V[@orch explain-video]
  T -. plan/taskを説明材料にする .-> V
  V --> M[video request manifest]
  M --> REM[Remotion runner]
```

`Ixx-Pnn`はmonitor上の表示IDで、`@orch`操作には完全なplan IDを使う。現在、`@orch Ixx-Pnn review again`という直接再レビューcommandはない。`@orch summary --plan-id <plan-id>`は状態確認用で、reviewを起動しない。merged docs PRの`needs_human`復旧は、monitor詳細の不足review promptをreviewerへ渡して実行する。状態の正本と復旧条件は[workflow status model](workflow.md)を参照する。

## Interviewからplan docs reviewまでの状態

```mermaid
stateDiagram-v2
  [*] --> interactive: @orch interview
  interactive --> awaiting_answer: agentが質問
  awaiting_answer --> interactive: 人が回答
  interactive --> awaiting_answer: 次の質問
  interactive --> awaiting_confirmation: agentがsummaryを保存してclose
  awaiting_answer --> awaiting_confirmation: agentがsummaryを保存してclose
  awaiting_confirmation --> confirmed: 利用者がsummaryを確認してconfirm
  confirmed --> draft_plan: controllerがdraft planを自動作成
  draft_plan --> plan_work: task草案・成果物の準備
  plan_work --> docs_pr_open: workflow docs PRを作成
  docs_pr_open --> review_pending: 現行HEADをcross-review
  review_pending --> review_pending: 新HEAD・report待ち
  review_pending --> review_approved: 全reviewer APPROVE
  review_pending --> review_commented: 全reviewer COMMENT
  review_pending --> review_changes: CHANGES_REQUESTED
  review_pending --> review_needs_human: review未完了のままmerge/上限
  review_changes --> plan_work: follow-up修正
  review_needs_human --> review_report_received: merged HEADのread-only reportを受領
  review_report_received --> review_approved: metadata同期・全員APPROVE・head一致
  review_report_received --> review_needs_human: metadata同期後も不足/COMMENT/指摘あり
  review_approved --> plan_approved: auto gateまたは人の承認
  review_commented --> plan_reviewed: report/findingを人が確認
  plan_reviewed --> plan_approved: 人がdocs PRをmerge（botが承認）
```

close時のsummaryは次の項目を持つJSONとして内部保存する。

```json
{
  "background": "なぜ必要か",
  "users": ["誰が使うか"],
  "problem": "現在の困りごと",
  "desired_outcome": "成功した状態",
  "scope": ["今回含めるもの"],
  "non_goals": ["今回含めないもの"],
  "constraints": ["守る条件"],
  "acceptance_criteria": ["検証できる完了条件"],
  "open_questions": [],
  "assumptions": [],
  "risk_level": "low|medium|high"
}
```

`open_questions`が空で、`acceptance_criteria`が1件以上ある場合だけ`clarified`になる。未確定の場合はplan／task／動画へ進めない。

利用者向けの仕様・plan・taskの最終確認は、canonical stateからsummaryを生成する。

```bash
bin/agent-workflow status summary --plan-id plan-001 --output docs/workflow-summary.md
```

summaryは会話履歴ではなく、clarified requirement・plan・task JSONを読み取って作るため、担当・状態・次の操作まで同じ正本から確認できる。

## 利用者が使うcommand

```bash
@orch interview
```

interview終了後、plan作成・承認・task割り当てを行う。確定した仕様を説明する場合だけ、明示的に動画requestを作る。

```bash
@orch explain-video --lang ja --voice voicevox:84 --bgm assets/bgm.mp3
```

`--plan-id`は任意で、省略時は最新のapproved planが使われる。動画は仕様・plan・plan所属taskを説明するためのもので、未確定仕様や未承認planからは作らない。workflow controllerはmanifestと一緒に「動画を作る」taskを作り、monitorが空いているagentへ割り当てる。agentは`product-intro-video` skillのplan mode（plan.mdから文字カードの下書きを作り、聞く人向けに書き直して声・描画・音量・画面確認）で動画を作り、`.agent-workflow/state/videos/<task-id>/plan.mp4`に置く（commitしない）。skillは`agent-workflow skills install`で各CLIに入れておく。`agent-context.json`の`temporary_dirs.videos`（画像の`temporary_dirs.screenshots`と同じ考え方。例: `/mnt/c/temp/videos`、`C:\temp\videos`はWSLのパスに直す）があれば、出来た動画をそこにも`<task-id>.mp4`でコピーする。plan作成・承認・task割り当ての詳細は[workflow](workflow.md)を参照する。

## レビュー後の継続

plan／docs／codeのPRレビューがAPPROVEになった場合、mergeを待つ必要がない後続taskは、レビュー済みHEADをbaseに別task／別worktreeで進める。元PRへ追加pushはしない。CHANGES_REQUESTED、review上限、テスト失敗、秘密値指摘がある場合は、該当PRの修正を優先して停止境界を守る。
