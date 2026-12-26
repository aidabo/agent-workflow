# 同じ agent の作業経路を分離する

## 判断

`codex` / `claude` / `deepseek` はprovider identityとして使う。主作業、orchestrator割当、cross-reviewを区別するためにagentを改名しない。作業の境界はtask ID、assignment ID、agent index、paneの状態、専用review backendで示す。paneの`role`文字列は表示用であり、割当権限の判定に使わない。

| 経路 | 実行場所 | 正本と所有権 | 終了・返却 |
| --- | --- | --- | --- |
| paneへ人が入力した主作業 | worker pane | 登録したtask IDとagent index。未登録の作業中はpane busyで一時的に保護する | task checkpoint/end。長く続く手入力作業は`agent-status begin`で登録する |
| `@orch`の計画・実装割当 | 一意にidleなworker pane | task JSON + assignment ID。同じagentに別のactive taskがあれば割り当てない | checkpoint/endからcontrollerへ返却し、次のready taskを評価する |
| 計画・設計のcross-review | docs PRのreview専用backend/worktree | PR/head/reviewerごとのreview report。workerのcurrent_task_idを変更しない | reportをorchestratorへ取り込み、人のplan承認へ進む |
| コードのcross-review | review専用backend/worktree | 同上 | 作者のinboxへ返し、主taskの区切りで処理する |
| `@orch` bot | provider pane | requirement/plan/taskの状態とcommand queue | 次の指示を表示。実装taskのworkerとして扱わない |

## 今回の安全条件

1. 既存worker sessionへの再接続では、起動スクリプトが先にtaskを割り当てない。新しいsessionでもmonitorがpaneのidle状態を見て割り当てる。
2. monitorの自動割当候補は、一意にidleなworker paneを持つagentだけ。paneがbusy、入力途中、確認dialog中、または候補が複数なら待機する。
3. `@orch assign`を含む直接割当も、agent indexに別のactive taskがあると拒否する。手入力taskの`begin`は複数taskを記録できるが、orchestratorはそのcurrent_task_idを奪わない。
4. `@orch plan approve`はtaskをreadyにするだけで、paneの状態を見ないcontrollerから即時割当しない。次のmonitor巡回でidleなpaneへ割り当てる。
5. cross-review通知は主taskの区切りで処理し、レビューbackendはworker paneとagent indexを変更しない。docs PRにも同じ規則を適用する。

## 確認方法と限界

- 登録済みの手入力taskを持つagentに`@orch assign`すると拒否され、既存の`current_task_id`とcheckpointが変わらないこと。
- busy/typing/attention paneが自動割当候補にならず、idle paneだけが候補になること。
- cross-reviewと計画docs reviewの実行中に主taskのtask ID・branch・paneが変わらないこと。
- 手入力作業をstateへ登録せず、agentが応答後にidleとなった場合、作業が継続中か完了済みかを機械だけで判別できない。継続する手入力作業は`agent-status begin`/checkpointで登録する。ここを完全自動化するにはpaneのprompt lifecycleと明示的な完了信号が必要であり、別途設計する。

## レビューへの依頼

計画・設計のcross-reviewも含め、主taskを保護できるか確認する。特にidle判定と割当の間の競合、手入力taskの登録方法、backend停止時の復旧について、代替案と助言を提案してもらう。
