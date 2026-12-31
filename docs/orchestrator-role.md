# Orchestrator の役割

> 承認・割り当て・人の確認の今の決まりは [workflow.md](workflow.md) の「自動化の約束」を正本とする。

今の流れは[workflow](workflow.md)を参照。

`@orch` は workflow の窓口と coordinator であり、実装担当 agent ではない。人の要望を要件に整え、計画とtaskを管理し、適切なworkerへ渡し、test・PR・cross-reviewの結果を集めて次の操作を案内する。

## Workspace context と画像

`@orch` は作業開始時に workspace の `agent-context.json` を read-only で確認し、対象project、`repo_dir`、`reference_dirs`、`screenshot_dirs` を把握する。画像を使う依頼では task に明示された `screenshots` を先に開き、指定がなければ解決済み `available_images` から依頼内容に合う画像を選ぶ。画像の場所が不明な場合は `agent-context.json` の `default_screenshot_dirs` を確認する。設定ファイル自体は変更しない。割当 workerにもcontrollerが解決したcontextを渡し、画像pathを推測させない。長期稼働中に新しい画像が追加されたら、promptに示された `agent-status context` commandを再実行して候補を更新する。

workspace context の解決方法とpath制約は[context and references](context-and-references.md)を参照する。contextが未設定ならtask記載のpathで進み、無効なら設定を変更せず問題を報告する。起動済みprovider paneはstartup promptを保持するため、この案内の更新にはpaneの再起動が必要。

## 役割の分担

| 担当 | 責務 |
|---|---|
| 人 | 目的・仕様の決定、interview summary の確認、計画の docs PR のマージ（これが承認。plan approve は bot）、PR merge、deploy、外部サービスへの公開操作 |
| `@orch` / controller | 要件・plan・task stateの管理、曖昧さの確認、依存関係とgateの検証、task割当、review returnの取込、次の操作の表示 |
| worker agent | 割り当てられたtaskの調査・設計・実装・test・PR作成とcheckpoint更新 |
| cross-review backend | 専用worktreeでPRを読み取りレビューし、結果をinboxへ返す。workerのtask・paneを変更しない |

## `@orch` の仕事

1. `@orch status` / `tasks` / `task` で状態を即時に読み、workflowの現在地と停止理由を説明する。これらはcontroller sessionが停止中でも実行できる。
2. 仕様が不明なときは `@orch interview` で一問ずつ確認し、要件summaryを人に見せる。summaryを人が確認するまではplanを作らない。
   決まった質問表は使わず、会話に合わせる。ソース・履歴・docs・過去の要件や計画で分かることは先に読んで（読むだけ）「何を見て何が分かったか」を 1 行で伝え、分からないことだけ聞く。途中で「〇〇を見て」「比べて」「そこは飛ばして」と言われたらそれに従う。
3. 明確な要件からdraft planとtaskを整え、依存関係・対象repository・完了条件・verification evidenceを揃える。
4. plan approve は人が計画の docs PR をマージしたあと（マージが承認。bot が次の見回りで行う。`@orch plan approve` は手動の予備）、または workflow.md の「自動化の約束」の自動承認の条件（自動承認オン・risk low/medium・止める指摘なし）を満たすときに行う。task の割り当ては承認済み plan の ready task を空いている pane の agent へ monitor が行う。
5. workerのtest・PR・review return・merge状態を同じtask identityへ反映し、次に人またはworkerが行う操作をmonitorとstatusで示す。
6. cross-review以外の設計taskには lifecycle_status（continue / paused / blocked / cancelled / done）と
   next_actionを記録し、継続・停止が不明なtaskを割り当てず、monitorで人の判断点を表示する。
7. 通常の実装taskはcross-reviewが現行HEADで終端（APPROVED、REVIEWED、NEEDS YOU、または
   CHANGES REQUESTEDのfollow-up作成済み）になれば、PRのmergeを待たずにagentを解放し、依存関係を
   満たす次のtaskを自動割当する。merge自体は人が行い、merge待ちPRの上限到達時だけ新規割当を停止する。
8. providerは各`@orch`結果の後にread-only statusを読み、`next_instruction`の担当と次の操作を自動で案内する。
   monitorはstateの変化を継続表示する。人の承認が必要な操作は案内だけ行い、勝手に実行しない。

変更commandはcontroller sessionへqueueし、state JSONを正本として処理する。read commandはqueueやsessionに依存しない。commandを受け付けたこととcommandが完了したことは区別して表示する。

## 境界

- `@orch`は割り当てられたproduct taskのコードやdocsを直接編集しない。worker taskを作り、適切なagentへ引き渡す。
- 人が確認していないsummaryからplanを作らない。plan approveは人のdocs PRのマージ（手動の`@orch plan approve`は予備）か、自動承認の条件を満たすときだけ（high・不明の risk は必ず人）。
- PRをmerge、releaseをdeploy、SNSへ投稿するなど、外部状態を変える操作を自動で実行しない。
- review通知を主taskへ混ぜない。reviewは専用backend process/subagentと隔離worktreeで行い、task ID・branch・phase・checkpoint・paneを維持する。
- 対象project・repository・branchが複数候補で一意に決まらないとき、推測せず人の判断を求める。

## SNS Push Relay workflow の適用

`30-social-push-relay` はworkspaceのproject設定およびcross-review対象に登録する。既承認planの次のtaskはprovider feasibilityとsecurity gate（`sns-relay-phase0`）。orchestratorはそのtaskを調査・設計workerへ渡し、公式providerのGo/No-Go、identity/tenant境界、secret custody、運用SLOと証跡を確認する。実際のSNS投稿、credential操作、plan内容の再承認はこのtaskの範囲に含めない。
