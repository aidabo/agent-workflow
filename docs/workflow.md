# workflowの状態機械

summary確認後の成果物集約、plan/task docs review、plan approve、実装task assignの契約は
[workflow artifact lifecycle](workflow-artifacts-lifecycle.md)を参照する。

## 自動化の約束（2026-12-30〜、ここが正本）

人の通常の確認は、interview で要件を答えて確かめることのほかは、**計画の承認** と **PR のマージ** の 2 つ。ほかは @orch（controller の tick、60 秒ごと）と agent が進める。

### 人が止めて判断するとき

次のときは、そこで止まって人が判断する。

- レビューに COMMENT の指摘が残り、自動承認の条件（下の「COMMENT の自動承認」）を満たさない。
- 計画の risk が high・不明。
- 止まった理由が出ている（monitor の「あなたの番」）。

### 計画の承認 = docs PR のマージ

- **人が計画の docs PR をマージしたら、それを人の承認とみなし、bot が plan approve して割り当てへ進める**（レビューが途中でも。2026-12-30〜）。
- そのときのレビューの状態と指摘は `ai_review.status_at_merge`・`findings_at_merge` に残る。
- 止めたい計画は docs PR をマージしない。

### 閉じられた設計 task の PR

- 計画に属さず担当 agent もいない設計段階の task の PR が、マージされずに閉じられたら、bot が `lifecycle_status=cancelled` にして理由を `next_action` に残し、monitor では完了に移す（PR ごとに 1 回）。
- 再開は `agent-status task-track --task-id <id> --lifecycle-status continue --next-action <次にやること>`。

### interview の未応答の照合

- interview で人の最後のメッセージに bot がまだ応えていないときは、monitor が担当の @orch bot の pane（同じ provider・同じ workspace に 1 つだけ、入力待ちのとき）へ「回答記録を照合して summary か次の質問を」と 1 回だけ送る。
- 送ったら `reconcile_requested_for` に人のメッセージの `command_id`（無い古い記録は `created_at`）を記録する。
- pane が作業中・お知らせ画面・1 つに決まらないときは送らず、「あなたの番」に残したまま次の見回りで再び試す。

### 計画作業の後片付け

- 計画が承認されたあと、誰も取っていないその計画の計画作業（draft・review の plan-work task）は、bot が見回りで終了にする（`lifecycle_status=cancelled`、理由を `next_action` に残す）。
- agent が作業中のものは触らない。

### 人の判断待ちの agent の解放・記録のずれ

- agent が人の判断を待つために task を止めた（`lifecycle_status` が paused・blocked、状態が blocked・needs_human・waiting_user、PR なし、cross-review の task でない）ときは、bot が見回りでその agent を task から外して次の作業に使えるようにする。
- task は理由・branch・`lifecycle_status` をそのまま残して待つ（前の担当は `released_from`）。人が `agent-status task-track --task-id <id> --lifecycle-status continue --next-action <次にやること>` で再開する。
- 人が task を手で書き換えて、agent の記録だけ「担当中」のまま残ったときは、bot が見回りで agent の記録を task に合わせて直す（task の記録が正。task が見つからないものは残す）。

### 間違えて承認した計画を止める

- 間違えて承認（マージ）した計画は `agent-status plan-hold --plan-id <id> --reason <理由>` で止める。
- 計画に保留の印（`on_hold`）が付き、bot はその計画の task を割り当てない（あとから増えた task・review の続きも）。
- 未完了の task には paused と理由を付ける（元の値は `held_from`）。
- agent が作業中の task は止まらないので、出力の一覧を見て人が止める（その agent の pane で止めるよう伝え、`agent-status unassign` してもよい。paused は残る）。
- `--resume` で元に戻す。

### 棚上げ

- 人の答えを待ったまま `human_wait_shelve_days`（workflow.yaml、既定 3 日、0 で無効）たったもの（判断待ちの task、回答・確認待ちの interview、「指摘ありでマージ」の知らせ）は、bot が見回りで棚上げする。消さない。
- task と interview は「あなたの番」から外れて「待ち」に `棚上げ中（o キーで再開）` と出る。`o` で答えれば再開する。
- 知らせは bot が確認済みにする（指摘は `findings_at_merge` に残る）。
- 棚上げしたものは `<state root>/shelved/<YYYY-MM>.md` に 1 行ずつ記録する。
- 計画に属するもの（task・計画）は、その計画の repo の `docs/workflows/<plan_id>/shelved.md` にも書き、repo ごとに 1 日 1 本の docs PR（branch `docs/bot-records-<日付>`、開いていればそこへ足す）にする（`bin/agent-workflow-record-pr`）。PR が作れなかったときは 1 時間あけて再び試す。
- 計画に属さない interview は state の記録だけ。

### 自動化を止める

- `<state root>/automation.disabled` を置く。
- controller の tick、monitor の自動の割り当て・pane への自動送信、COMMENT の自動承認が止まる。スイッチを確かめられないときも止まる。
- 人が monitor の `i` で送る入力文は止まらない。

| 段階 | きっかけ | 動く者 | 人の確認 | 終わり |
|---|---|---|---|---|
| 要件（interview） | 人の `@orch interview` | bot が質問、人が答える | 要件の確認 | 要件が clarified で summary を人が confirm 済み |
| 計画の草案 | 要件が clarified・confirm 済み | agent（plan-work） | なし | docs PR を出す |
| 計画のレビュー | docs PR の新しい HEAD | cross-review（cron 2 分ごと） | なし | 全員の判定がそろう |
| 計画の承認 | レビュー完了 | **人**が docs PR をマージ（それが承認。bot が plan approve する。レビュー途中・risk high でも）。自動承認オン・risk low/medium・止める指摘なしならマージ前に自動 | **あり** | plan が approved |
| 割り当て | plan approved・依存 task が done | monitor が空いている pane の agent に | なし | task が in_progress |
| 実装 | 割り当て | agent | なし | PR を出す |
| 実装のレビュー | PR の新しい HEAD | cross-review | なし | レビューが終端（APPROVED・REVIEWED・NEEDS YOU・follow-up 付き CHANGES REQUESTED）で agent を解放。依存の無い次の task はマージを待たずに割り当て |
| マージ | レビュー終端 | **人** | **あり** | MERGED → その task に依存する task が割り当てられる |

段階ごとの次に動く者と待てる時間は `src/agent_workflow/next_actor.py`、monitor の見方は [monitor.md](monitor.md)。
設計の歴史の文書は削除した。承認・割り当ての境界は [orchestrator-role](orchestrator-role.md) にもあるが、今の動きと違うところはこの表を正とする。

## workflow全体

```mermaid
flowchart TD
  R[人の要望] --> I["@orch interview"]
  I -->|summaryをclose| S[awaiting_confirmation]
  S -->|人がsummaryを確認・confirm| P[requirement confirmed<br/>controllerがplan.status=draftを自動作成]
  P -->|plan-work完了| DPR[workflow単位のdocs PR<br/>state=OPEN]
  DPR --> CR[現行HEADのcross-review<br/>ai_review.status=pending<br/>label=workflow:review-pending]
  CR -->|HEAD変更| WAIT[新HEADのreport待ち<br/>古いHEADの判定は再利用しない]
  WAIT --> CR
  CR -->|全員APPROVE| GATE{自動承認gateを満たす?}
  CR -->|全report完了・COMMENTあり| COMMENT[ai_review.status=needs_human<br/>cross_review_status=reviewed<br/>label=workflow:reviewed<br/>人が指摘を確認<br/>自動承認の条件を満たせばapproved]
  COMMENT -->|承認可能| HUMAN_REVIEW[人がCOMMENT/findingとriskを確認]
  HUMAN_REVIEW -->|PRがOPEN| RHM[人がdocs PRをmerge]
  HUMAN_REVIEW -->|PRがMERGED| HUMAN_APPROVE[bot: mergeを承認とみなす]
  RHM -->|PRがMERGED| HUMAN_APPROVE
  HUMAN_APPROVE --> PA[botがplan approve]
  COMMENT -->|修正が必要| FIX[plan-work follow-up<br/>同じdocs PRを更新]
  CR -->|CHANGES_REQUESTED| FIX
  FIX -->|新HEAD| CR
  GATE -->|auto=false| DH[人がdocs PRをmerge<br>PR label=workflow:approved<br>cross-reviewのみ完了; plan gateは別]
  DH --> PA
  GATE -->|auto=true| RISK{risk low/medium?}
  RISK -->|yes| AP[controller plan approve]
  RISK -->|no: high/unknown| RH[NEEDS_HUMAN<br/>retryable=false<br/>PR label=workflow:approvedはcross-reviewのみ<br/>risk/Phase 0 Goを人が確認]
  RH --> HUMAN_REVIEW
  PA --> TL[approved planのtaskがready]
  AP --> TL
  CR -->|人がPRをmerge（review途中でも）| MA[mergeを人の承認とみなす<br/>bot が plan approve<br/>status_at_merge・findings_at_merge を記録]
  MA --> TL
  CR -->|bot の承認が失敗| H[plan.status=draft / NEEDS YOU<br/>原因を直して --retry]
  H -->|summary確認・merged HEADをread-only review| RR[不足review reportを受け取る]
  RR --> SYNC[review metadataを同期]
  SYNC -->|全員APPROVE・現行HEAD一致| GATE
  SYNC -->|不足/指摘あり| H
  SYNC -->|全report完了・COMMENTあり| COMMENT
  H -->|保留| HOLD[plan=draft<br/>task未割当・自動retryなし]
  CR -->|review上限・判定不能| H
  TL --> C[coding]
  C --> T[test]
  T --> PR[code PR]
  PR --> REV[cross-review]
  REV -->|APPROVE| CH[人のcode確認・merge]
  REV -->|CHANGES_REQUESTED| C
  REV -->|NEEDS YOU / max rounds| CODEH[人の判断]
  CODEH -->|修正・再レビュー| C
  C -.重要イベント.-> CP[checkpoint]
  CP -->|再起動後| RS[resume prompt]
  RS --> C
  P -->|approved| V[仕様説明video request]
  TL --> V
  V --> REM[Remotion runner]
```

**COMMENT の自動承認**（2026-12-30〜）: docs PR が OPEN、`auto_plan_to_assign: true`、計画の risk が low・medium、全reviewerの判定が `APPROVE` か `COMMENT`、`[高]`・APPROVE でない `[中]`・`tests✗`・`secrets✗` がなく、`automation.disabled` も無いときだけは、`reviewed` を `approved` と同じに扱う（そのあとは自動承認の流れ）。それ以外は人の判断で、人がdocs PRをmergeすればそれが承認になりbotがplan approveする。PRのlabelはcross-review結果の表示であり、planのrisk gateやmerge protectionを代替しない。

summary／plan／taskはstate JSONだけで完了とせず、対象repositoryの`docs/**`成果物としてworkflow単位の1つのdocs PRにする。
同じdocs PRをClaude・DeepSeek・Codexのcross-reviewに通し、指摘があればfollow-up修正後のHEADを再レビューする。全員の現行HEAD reviewが揃うまでmerge・承認へ進まない。
既定では人がdocs PRをmergeし、それを承認としてbotがplanをapproveする。`workflow:approved` labelは現HEADのcross-review完了だけを示し、docs PRをmergeできる状態の案内であって、plan approveやrisk gate通過を示さない。`auto_plan_to_assign: true`では、low/medium riskかつ現HEADの全員APPROVE・findingsなしのplanだけcontrollerがapproveしてassign-readyへ進める。high/unknown riskとreview上限で未解決の指摘が残る場合は人が判断する。
この図は別々のstatus欄を一つのenumとして扱わない。requirement confirmation、`plan.status`、`plan.ai_review.status`、docs PR state、task statusはそれぞれ独立する。`NEEDS YOU`はmonitorの表示ラベルであり、plan statusそのものではない。状態の詳細な組み合わせと復旧手順は[workflow artifact lifecycle](workflow-artifacts-lifecycle.md)を参照する。

人がdocs PRをmergeした場合（レビュー完了前でも、COMMENTが残っていても、risk highでも）、mergeを人の承認とみなし、次の見回りでbotがplan approveして割り当てへ進める（2026-12-30〜）。そのときのreviewの状態と指摘は`ai_review.status_at_merge`・`findings_at_merge`に残り、pipeline eventは`source=docs_pr_merge`。承認できない理由（要件未確認・task不正・GitHubでMERGEDでない等）があれば`blocked.source=docs_pr_merge`で止め、毎分は再試行しない。原因を直してから`agent-status workflow-pipeline-advance --retry --plan-id <plan-id>`。止めたい計画はdocs PRをmergeしない。`@orch summary --plan-id <plan-id>`は状態を確認する読み取りcommandである。

仕様説明用の動画は、interviewとplanが確定した後に`@orch explain-video`で明示的に作成する。動画生成はtask実行の代替ではなく、spec／plan／taskを説明する成果物である。
図の動画線は、実線を「承認済みplanから生成開始」、点線を「spec／plan／taskを説明材料として参照」とする。

`checkpoint`はtaskの進行を表す`phase/state/task_status`とは別の復元用metadataである。`resume`は候補とpromptを表示し、`agent`/`start`の新規session起動時は安全条件を満たす候補を該当paneへ自動投入する。branch・PR・未commit変更などに警告があるtaskは人の確認を待つ。

**pane の役目と再起動後の再開**: worker pane は CLI や LLM ではなく役目（`agents.yaml` の `cli:`＝task の担当名 claude・codex・deepseek）で見分ける。`start` が pane に tmux の印（`@aw_role=worker`・`@aw_provider=<役目>`・`@aw_name=<pane名>`）を付け、monitor はこの印で pane を探す（同じ claude CLI が別の LLM で別の仕事をしていても取り違えない）。monitor はこの workspace の中の pane だけを見て、CLI の pid を `@aw_cli_pid` に覚える。初めて見た pane は覚えるだけ（`start` が自分で送るため）。pid が変わったら（CLI が落ちて起こし直した、pane を作り直して CLI を起動した）その役目の `resume` 候補を 1 回だけ、CLI が入力待ちになってから、pane 送信の lock の下で選び直して送る。送ったら pane に `@aw_resumed=<CLI pid>:<task>` を付け、同じ役目の別 pane や別の monitor が同じ task を送らない。警告のない候補だけ送る。agent が止まったために stale になっただけの task は、同じ役目の pane が戻ったので送る。それ以外の警告がある task は送らず「あなたの番」に残る。閉じた pane は `@orch pane-restore [役目か pane 名]`（`agent-workflow pane-restore` と同じ。worker セッションの中で即時に動く）で作り直す: `agents.yaml` にあって `@aw_name`（無ければ start が付けた title）で見つからない pane を、印と CLI 付きで作る。印の無い古い pane があって判断できないときは、役目を指定するよう案内する。手で pane を作ったときは、その pane で `agent-workflow tag-pane <役目>` を打ってから CLI を起動する。自動の停止（`automation.disabled`）中は送らない。

## 主taskとレビューの分離

レビュー担当agentはreview結果を人間へ直接質問しない。結果は元依頼者のorchestratorへ返し、orchestratorが
自動修正・再レビュー・人間確認のどれかを選ぶ。人間へ質問するのはrepo選択、仕様判断、merge、plan approveなど、
agentだけでは決められない場合に限る。

レビュー通知や別agentの調査は、現在の主taskを置き換えない。リーダーは先に主taskの`task_id`、branch、next action、phaseをcheckpointから再確認し、レビューは副作業として別subagentまたはreview専用worktreeへ委任する。レビュー開始・完了を理由に、主taskの`current_task_id`、phase、state、担当paneを変更してはいけない。plan-workのreview完了は`returns/orchestrator/review-*.json`へ返却され、orchestratorの`@orch status`に`review_returns`として表示する。worker/reviewer paneから人間へ直接質問しない。

レビュー対応の順序は次のとおりとする。

1. 主taskのnext actionを維持したまま、review inboxと現在headを確認する。
2. レビュー本文を別subagentに読ませ、修正必須・提案・人判断待ちを分類する。
3. 修正が必要な場合だけ、主taskと同じ目的のbranch／worktreeへ反映する。
4. review処理後に、主taskのcheckpoint／task state／branch／PRを再照合する。

別プロジェクトのレビューは主taskの実装作業へ混ぜず、独立したtask／worktree／subagentとして扱う。レビューのために主taskを中断したり、レビュー結果だけを見て主taskを`done`にしてはいけない。

レビュー後継続を使う場合は、workspaceの`workflow.yaml`に次を設定する。

```yaml
continue_after_review: true
review_followup_mode: blocking
max_merge_waiting_prs: 30
auto_plan_to_assign: false
max_plan_review_rounds: 3
```

`continue_after_review: true`では、実装PRの現HEADについて必要なreviewが揃い、状態が`approved`、`reviewed`、`needs_you`または`changes_requested`になった時点で、そのtaskをagentから解放する。PRはOPENのまま人のmergeを待ち、merge前でも依存関係の満たされた独立taskへ進める。`changes_requested`はblocking follow-up taskが作られてから解放する。新規割当と解放は、未mergeでmerge待ちのPRが`max_merge_waiting_prs`件に達すると止める。上限は1〜30で既定30。merge後はmonitorがtaskをmerge済みとして記録する。自動mergeはしない。

これら3項目の既定値は`continue_after_review: true`、`review_followup_mode: blocking`、`max_merge_waiting_prs: 30`。workspaceに`workflow.yaml`がない場合もこの既定値を使う。以前の逐次動作を維持するには、`continue_after_review: false`と`review_followup_mode: none`を明示する。

`auto_plan_to_assign`は既定でfalse、`max_plan_review_rounds`は3。`auto_plan_to_assign: true`の場合、controllerはworkflow docs PRの現HEADが全reviewerに承認され、findingsがなく、PRがOPENまたはMERGEDであることを確認した後にplanを承認して`assign-ready`へ進める。OPENのdocs PRはcross-review済みならmerge待ちにせずplan workの根拠として使うため、docs PR自体は未mergeで残る場合がある。承認時点のdocs PR headをplanの根拠として固定する。後からdocs PRをpush/closeしても既に割り当てたtaskは書き換えず、仕様変更はrevisionとして扱う。自動承認はlow/medium riskだけを対象にし、high/unknown riskや不完全なreviewは`needs_human`で止める。high riskを人が引き受ける場合は、riskを確認してdocs PRをmergeする（mergeが承認。botがplan approveする）。設定・worker stateの問題は`needs_human`へ記録し、修正後に`agent-status workflow-pipeline-advance --retry --plan-id <id>`で再開できる。`auto_plan_to_assign: false`では人がworkflow docs PRをmergeし、それを承認としてbotがplan approveする。実装taskのPR mergeは引き続き人が行う。

docs PRの全reviewerがblocking指摘なしのCOMMENTを返した場合、cross-review状態は`reviewed`になる。上の条件を満たさない限り、planは自動承認せず`needs_human`として表示する。人が指摘を確認してdocs PRをmergeすれば、それが承認になりbotがplan approveする（追加のcommandは不要）。

`max_plan_review_rounds`はplan docs PRのcross-review/revision往復の上限である。上限で指摘が残ると`needs_human`になり、自動再割当を止める。人が追加roundを許可する場合はworkflow.yamlの上限を増やし、対象planだけを`agent-status workflow-pipeline-advance --retry --plan-id <id>`で再開する。`auto_continue_after_merge`は現時点では設定値の読み込みだけで、merge後dispatchへの実行時効果はない。
現HEADの全reviewerがAPPROVEし、テスト失敗・秘密・高指摘が無ければ、review同期時にreview由来の停止を解除する。たとえば、cross-reviewやplan reviewの上限で停止した場合や、docs PRがmergeされた後に承認が揃った場合に自動で復旧する。これは`--retry`の可否とは別の復旧条件である。docs PRのmerge後も、承認済みHEADとplanの`reviewed_head`を一致させてからplan承認へ進む。

`blocking`はCHANGES_REQUESTED、[高]指摘、APPROVE以外のreportにある[中]指摘、テスト失敗、秘密値検出をfollow-up対象にする。たとえば、APPROVE reportの「[中] 前回の指摘は解消」という記載だけでは、review同期での承認を妨げず、blocking follow-upも作成しない。`all`はこれに加えてreviewerの提案も対象にする。既存taskがある場合はtaskを上書きせず、欠けたfollow-up eventだけを補修する。

## worker完了とorchestratorの関係

workerは完了時に専用の対話メッセージをorchestratorへ送るのではなく、次の状態更新を行う。

```text
worker: status test / checkpoint
worker: status end
        ↓
.agent-workflow/state/tasks/<task-id>.json
.agent-workflow/state/checkpoints/<task-id>.json
.agent-workflow/state/agents/<agent>.json
        ↓
monitor / advance / resume が再読込
```

`status end` はtaskを`done`にし、agentのactive taskから外す。その後のplan/docs reviewは次のように進む。

- 1つのplanは1つのrepoだけを対象にする（docs PRとcross-reviewは対象repoが1つ必要）。draft agentへの指示にもそう書く。それでもplan-work taskの`status end`時にplanのtaskが2つ以上のrepoにまたがっていれば、自動でrepoごとのdraft planに分ける（2027-01-02〜）。新しいplan idは`<plan>-<repo名>`（例: `plan-x-ghost`、`plan-x-jibunsee-react`）、要件・plan欄・`workflow_contract`はコピー、taskはplan_id以外そのまま移す（taskをまたぐ`depends_on`はtask idなのでそのまま動く）。元planは`status: superseded`、`superseded_by`に新plan idの一覧、pipeline eventは`plan_split_by_repo`。taskにrepoが無い、または新idが既にあるときは分けず、従来どおり`needs_human`になる。既存planのデータは書き換えない。
- plan-work draft完了後、monitor/controllerがtask targetを検証し、専用docs worktreeでsummary・plan・taskをmaterializeしてPRを作成する。
- cross-review watcherがreviewし、controllerは現行PR headの全reviewer reportを`plan.ai_review`へ同期する。report待ちの間はpending。
- 指摘があればplan-work review taskを割り当て、修正後は同じdocs PRを更新する。修正taskがdocsを更新せずに終わる、対象repoが曖昧、PR作成に失敗するなどの場合は`needs_human`で停止し、同じheadの自動再割当を繰り返さない。修正後に再開する場合は対象planを指定して`agent-status workflow-pipeline-advance --retry --plan-id <id>`を使う。
- 停止状態は`workflow_automation.blocked`に記録する。`no_docs_pr`はmanifestにPRが現れると解除、head指定付きblockは新headで解除、head不明のblockは人が確認した後に`agent-status workflow-pipeline-advance --retry --plan-id <id>`で対象planだけ再試行する。

| block | retryable | 解除条件 |
|---|---|---|
| `no_docs_pr=true` | true | docs PR manifestが現れる、または原因修正後に対象planを`--retry --plan-id <id>`で再試行 |
| `head_sha=<sha>` | true | PR headが変わる、またはartifact修正後に対象planを明示して再試行 |
| `head_sha=null` | true | 原因を解決し、対象planを明示して再試行 |
| plan reviewの上限到達 | true | 指摘が残る場合は人が上限を変更して対象planを明示して再試行。現HEADが全員APPROVEになればreview同期で自動解除 |
| cross-reviewの回数上限 | false | `--retry`では解除できない。現HEADが全員APPROVEになればreview同期で自動解除。それ以外は人がPR状況を確認（docs PRをmergeすればそれが承認） |
| docs PR merge後のbot承認の失敗（`source=docs_pr_merge`） | true | mergeは人の承認。botがplan approveする。失敗時は`blocked.source=docs_pr_merge`で止まり、原因を直して`--retry`で再開 |
- `auto_plan_to_assign: false`では人がdocs PRをmergeし、botがそれを承認としてplan approveする。`true`では条件を満たすlow/medium risk planをcontrollerが自動承認できるが、docs PRのmergeは人が行う。実装taskはPRの現行head reviewを`task.review`へ反映し、merge後はmonitorがmerge commitをtaskとfinal checkpointへ記録する。

## monitorの計画・設計欄

計画・設計欄はplanの履歴一覧ではなくworkflowの現在地カードである。blocking指摘なしのCOMMENTを受けたplanは「COMMENT確認・人のapprove待ち」と表示する。plan-work実行中は
`現在: plan/taskレビュー中 | 担当=<agent> | 次=完了後にreview確認 | 計画=<title> (<id>) | 入力=自動`、
review完了後は`現在: review確認待ち | 担当=<agent> | 次=人がreview結果を確認 | 計画=<title> (<id>)`となる。
plan操作待ちは`現在: <label> | 計画=<title> (<id>)`形式で表示し、次操作はlabel内の`人:`／`agent:`で示す。titleを先頭に置き、計画IDを後ろに残す。titleは表示幅に合わせて省略する。docs PRのmerge状態はplan guidanceには出さず、`workflow-artifacts`で確認する。完了条件欄はまだ表示しない。
独立した`docs確認待ち`という現在行はまだ実装していないため、docs PR merge待ちはplan guidanceの次操作で確認する。

幅160列以上のmonitorでは、この欄は1件1行の「計画・設計・タスク」一覧（`状態 | ID | 内容 | 段階 | 次にやること`、`あなたの番`には`→ <command>`を1行）になる。停止理由や入力文は一覧に出さず`@orch summary --plan-id …`で確認する。詳細は[monitor](monitor.md)を参照する。

大型端末のFLOW工程図と要件/plan/task表は同じ現在planを表示する。plan-work taskが動いている間は、そのtaskが属するdraft planを優先する。task一覧には選択中planのtaskだけを表示し、別planのtaskは混ぜない。

レビュー指摘のfollow-up taskはreviewed HEADを`base_head`として作成し、通常の`assign-ready`／worker notification経路へ渡す。元のPRへ追加pushはしない。レビュー完了したtaskは元PRのmerge待ちとして記録しつつagentを解放するため、別taskの割当を妨げない。merge待ちPR数が上限に達した場合は通常のtask割当を保留するが、既存PRのblocking指摘を解消するreview follow-upは割り当てる。依存taskは依存元PRのmerge完了まで待機する。`merge_waiting: true`でmerge未確認ならmerge待ち、`merged_at`があればmerge済み、`pr_outcome: closed_unmerged`なら未mergeでclose済みである。close済みPRを依存に持つtaskは人の判断待ちになり、自動再開しない。代替実装が必要なら、`bin/agent-status revision-create --workspace . --source-task-id <closed-task> --task-id <replacement-task> --summary <summary> --goal <goal> --failure-reason <reason>`で置換taskを作り、通常のreview・割当を通す。依存元PRのあるtaskは、そのPRのmergeが確認されるまで依存完了にならない。上限到達時はmergeするか、継続不要なPRをcloseすると枠が空く。`auto_continue_after_merge`はmerge後の自動dispatch互換設定であり、このレビュー後の継続とは別の設定である。

## task_statusの遷移

下の図は`task_status`だけを表す。`phase`と`state`は直交するmetadataであり、図のnode名に
混ぜない。

```mermaid
stateDiagram-v2
  [*] --> planned
  planned --> ready: docsの目的・完了条件を確定
  ready --> in_progress: agentへ割当
  in_progress --> ready_for_review: testとPR完了
  ready_for_review --> in_progress: blocking findingを同じtaskで修正
  ready_for_review --> done: worker/review責務が完了
  ready_for_review --> needs_human: review上限・権限・仕様判断
  needs_human --> ready: docs taskの停止理由を解消し人が再開
  needs_human --> in_progress: coding taskの停止理由を解消し人が再開
  done --> [*]
```

`task_status=done`はtaskの担当作業が完了したことを表し、PR mergeを意味しない。PRのmerge待ちは`merge_waiting=true`、merge済みは`merged_at`で別に追跡し、依存taskはmerge確認まで待機する。`phase`、`state`、`task_status`は別欄なので、次の表の組み合わせで読む。

## phaseとstateの組み合わせ

| phase | task_status | 通常のstate | 説明 |
|---|---|---|---|
| `docs` / `docs_review` | `in_progress` / `ready_for_review` | `busy` | docsを作成・review中 |
| `docs_human_review` | `ready_for_review` | `waiting_user` | docsの人確認待ち |
| `assigned` / `coding` | `in_progress` | `busy` | 実装taskを進めている |
| `test` | `in_progress` | `busy` / `blocked` | test中または失敗で停止 |
| `code_review` | `ready_for_review` | `busy` / `waiting_user` | code PRのreview中 |
| `code_human_review` | `ready_for_review` | `waiting_user` | merge前の人確認 |
| any | `needs_human` | `needs_human` | review上限・権限・仕様判断 |
| `done` | `done` | `done` | task担当作業が完了。PR mergeは`merge_waiting` / `merged_at`で別管理 |

## metadataの意味

`phase`、`state`、`task_status`を混ぜない。

| key | 例 | 意味 |
|---|---|---|
| `phase` | `docs`, `docs_review`, `docs_human_review`, `assigned`, `coding`, `test`, `code_review`, `code_human_review`, `done` | 作業の段階 |
| `state` | `busy`, `waiting_user`, `blocked`, `stale`, `needs_human`, `idle`, `done` | agent/taskの現在状態 |
| `task_status` | `planned`, `ready`, `in_progress`, `ready_for_review`, `needs_human`, `done` | taskの進行状態 |

通常の人確認待ちは`waiting_user`、レビュー上限・権限・仕様判断のエスカレーションは
`needs_human`とする。`needs_human`から再開する場合は、docs taskなら`ready`、coding taskなら
`in_progress`へ戻す。表にないphase/state/task_statusの組み合わせはschemaで拒否する。
`idle`は未割当の`planned`/`ready` taskに使い、`blocked`/`stale`は他のphase/statusへ重畳する。

### 設計taskの継続判断

cross-reviewのfollow-up task（review-next-* または review_followup を持つtask）を除き、
docs、docs_review、docs_human_review、detailed_design、design_review のtaskには
lifecycle_status と next_action を必ず記録する。lifecycle_status は continue、paused、blocked、
cancelled、done のいずれかとする。paused は再開条件、blocked は阻害要因と解消操作、
cancelled/done は終了理由を next_action に残す。新規pipeline taskは lifecycle_status=continue を初期値にする。
欠落したlegacy taskは読み取り可能だが、assign-readyでは tracking=missing として割り当てず、
monitorに記録不備を表示する。

## stale状態

初期設定:

```yaml
heartbeat_interval_seconds: 60
stale_after_seconds: 600
```

`stale_after_seconds`はheartbeat intervalの10倍以上でなければならず、設定読み込み時に
拒否する。599秒はstaleではなく、600秒以上でstaleになる境界testを持つ。

## 次に動く者（2026-12-30〜、#260）

段階ごとに、次に動く者と待てる時間を `src/agent_workflow/next_actor.py` の表 1 つで決める。`workflow.json` に `next_actor`・`limit_hours` を書く。人が動くのは 2 つの段階だけ。

| 段階 | 次に動く者 | 待てる時間 |
|---|---|---|
| plan_draft | agent（計画・task 草案） | 24 時間 |
| plan_review | bot（cross-review） | 6 時間 |
| plan_human_review | **人**（docs PR を確認・マージ、計画を承認） | 48 時間 |
| implementation_assign | bot（空いた agent に割り当て） | 1 時間 |
| implementation | agent（実装・試験・PR） | 24 時間 |
| implementation_review | bot（cross-review） | 6 時間 |
| code_human_review | **人**（PR を確認・マージ） | 48 時間 |
| done | bot（次の workflow） | なし |

`_workflow_stage` に段階を足したら、この表にも足す（足さないと `tests/test_next_actor.py` が落ちる）。時間を過ぎたものを monitor に出すのは次の PR。
