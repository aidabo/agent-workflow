# Workflow summary: まずPhase 0でリクエスト発生源、削減効果、停止・再開、tenant分離、repo増加時の拡張性と費用対効果を計測・設計し、その結果でGitHub Appを導入・見送り・段階導入する。

- requirement: `interview-2c874345-152d-436b-9637-d59504cb8219` (clarified)
- plan: `plan-interview-2c874345-152d-436b-9637-d59504cb8219` (approved)

## 仕様

- 背景: 今後、複数開発者が同じrepositoryを別tenant・別workflow目的で利用し、対象repository数も増える可能性がある。現在はGitHub API rate limitが発生し、t01のcw110を手動停止している。
- 問題: GitHub APIリクエストの発生源と費用が見えないまま、複数マシン・複数repo・将来のtenant増加に対応しようとしている。GitHub App導入が本当に費用対効果に合うかも未検証である。
- 期待結果: まずPhase 0でリクエスト発生源、削減効果、停止・再開、tenant分離、repo増加時の拡張性と費用対効果を計測・設計し、その結果でGitHub Appを導入・見送り・段階導入する。
- リスク: medium

### 対象

- 全マシンのcron/watch/monitor/review-liveとAPI発生源の棚卸し
- polling・一覧取得・cache・共有cooldown・retryの効果測定
- monitor/@orchの停止理由・再開時刻・next_action表示
- tenant識別子を正本とし、machine名は監視・診断用に保持する作業追跡
- repo・PR・head SHA・workflow目的・review leaseによるcross-review重複防止
- GitHub Appの認証枠・権限・token brokerの設計と費用対効果比較
- docs/**・diagram・verification matrix・workflow docs PR

### 対象外

- Phase 0でGitHub Appを作成・installationすること
- secret/tokenを発行・切替すること
- 本番repositoryの認証変更
- webhook・自動merge・Contents write
- machine labelだけでtenant境界や重複を判定すること

### 制約

- t01のcw110は手動停止であり、自動停止と混同しない
- 現状に重複repository設定があると決めつけない
- 同じrepoを別tenantが使えるが、秘密・task・review状態は混ぜない
- API quotaとcacheはInstallation/repository単位で共有制御する
- rate limit中もmonitor・orch・task追跡とcache表示を継続する
- GitHub取得・review・label同期はcooldownし、reset/Retry-After後に再開する
- GitHub Appは費用対効果を確認してから判断する

### Phase 0 成果物の所在と担当

先行5 task の成果はすべて現在の `main` に取り込まれている（source inventory #243、rate control #244、tenant/cross-review #245、Webhook theory #238、cost effectiveness #248）。詳細なACごとのevidenceとrelease gateは [verification matrix](verification-matrix.md) を正本とする。

| 成果物 | 内容・証拠 | owner task |
|---|---|---|
| [api-request-inventory.md](api-request-inventory.md) | machine/process/repo/operation別の発生源、t01 cw110手動停止、比較schemaと計測条件（GH-INV-01/02） | `gh-limit-source-inventory` |
| [rate-control-contract.md](rate-control-contract.md) | 停止理由、対象operation、reset/Retry-After、cache表示、手動停止を維持する再開契約（GH-RATE-01） | `monitor-rate-control` |
| [tenant-review-boundaries.md](tenant-review-boundaries.md)、[architecture.md](architecture.md) | tenantとquota/cache/cooldownの境界、review identity/lease、Mermaid diagram（TEN-01〜09） | `tenant-aware-cross-review` |
| [cost-effectiveness.md](cost-effectiveness.md)、[decision-record.md](decision-record.md) | PAT削減/App/Webhook比較、費用・拡張モデル、Go/no-go・rollback gate（GH-COST-01〜03） | `github-app-cost-effectiveness` |
| [webhook-theory.md](webhook-theory.md) | 公式仕様、signature/delivery idempotency、pollingとの比較とsequence diagram | `github-app-webhook-theory` |
| [phase0-execution.md](phase0-execution.md) | Phase 0計測順序、観測窓、P0/P1境界と実施担当 | `gh-limit-phase0-docs` |
| [verification-matrix.md](verification-matrix.md) | AC-01〜09、担当task、evidence、release gate | `gh-limit-phase0-docs` |

### 現在のreview状態

- workflow docs PR #219 は `2b5f7a965f8d5a9e3a5c193083d042ca5e148529` を Claude / DeepSeek が APPROVE した後に merge 済み。plan state も `approved` / `cross_review_status=approved` / `pr_state=MERGED`、reviewed head は同じ40桁 SHA、missing reviewer は空である。
- #219 の review report と test report は workspace の `.agent-workflow/reviews/11-agent-workflow-pr219-2b5f7a96-{claude,deepseek}.md` に保存されている。`workflow.json` の `docs_pr` は #219 の履歴リンクである。
- `workflow.json` の `stage`・`docs_pr.state`・`next_action` は #219 materialize 時点のsnapshotで、現在のPR／plan状態を表さない。現行のfollow-up review状態はPR #256とcanonical task review metadataで確認する。
- PR #219 merge 後に見つかったAC-08/AC-09の証跡・release gate の記述を本資料で補完し、follow-up docs PR のreview状態はtask/PRの現headに対して追跡する。

以下のTask節は計画時点のtask草案snapshotである。先行taskの完了・merge状態はこの節の`status`欄ではなく、上記merge記録とcanonical task stateで確認する。

### 完了条件

- API発生源をmachine・process・repo・operation別に測定できる
- polling/cache/cooldownによるリクエスト削減量を比較できる
- monitor/@orchの停止理由、対象、次回再試行、復旧方法の表示契約が定義される
- tenant識別子 + repo + PR + head SHA + workflow目的でcross-review重複防止の設計と検証観点が定義される
- tenantごとのtask/review/secret境界とInstallation/repo quota共有がdiagram化される
- repo数・開発者数の増加を固定上限なしで段階検証できる
- GitHub App導入・見送り・段階導入の費用対効果判断表がある
- 成果物をworkflow docs PRとしてcross-reviewできる
- Phase 0完了後に本実装のhigh-risk計画へ明示的に引き継げる

## Task

### 1. `tenant-aware-cross-review` — machine・tenant対応のcross-review重複防止とtenant/quota境界の設計

- goal: tenant識別子を正本に別tenant・別workflow目的の同じrepository利用を分離し、repo + PR + head SHA + workflow目的（必要ならplan/task）の正本キーとreview lease/idempotencyで重複レビューを防ぎ、machine名は診断用に保持する。tenant間の秘密・task・review境界とInstallation/repo単位のquota/cache共有を設計する。
- next action: 公式仕様と現行state/PR label/lease構造を確認し、tenant識別子（Installation・organization/repository・workflow plan/task）とmachine fieldの役割、重複防止の正本キー、review lease/idempotency、secret/task/review分離、quota/cache共有、repo/開発者増加時の段階拡張をdocs/diagramとverification観点でまとめる。
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- tenant識別子はGitHub App Installation・organization/repository・workflow plan ID・task IDから決定し、machine名は監視・診断用の基本表示フィールドとして保持する
- machine labelだけでtenant境界や重複を判定せず、欠落・古い・異なるmachine labelでも正本キーで同一PRの二重reviewを防ぐ
- 重複防止の正本キーは tenant識別子 + repository + PR番号 + head SHA + workflow目的（必要ならplan/task）とし、machine labelはlease保持者・監視・診断用の付帯情報として扱う。review lease/idempotency keyで正当な別tenantの利用とreviewer setの一意性を両立する
- tenantごとのtask/review/secret境界と、Installation/repository単位で共有するAPI quota/cache/cooldownの境界をdiagram化する
- repo数・開発者数が増えても固定上限を埋め込まず、Installation対象repo・権限・request予算・cache/cooldown・monitor表示が段階的に追随する拡張手順を記述する

### 2. `gh-limit-source-inventory` — APIリクエスト発生源の棚卸し・計測と削減効果の比較

- goal: 複数マシンのcron/watch/monitor/review-live・停止済みpane・重複取得を含むGitHub API利用をmachine/process/repo/operation別に可視化し、polling/cache/cooldown/retryの削減効果を比較可能な事実ベースで分類する
- next action: t01/t07等の全マシンと現行設定・cron/watch/monitor/review-liveの実行源、repo、operation、間隔、cooldown/停止状態を一覧化し、t01のcw110手動停止と自動rate-limit停止を区別したうえで、polling間隔・一覧取得・cache TTL・共有cooldown・retry backoffごとの削減前後リクエスト数/削減率の計測表を作る
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- 全マシンのcron/watch/monitor/review-liveについて、machine・process・repo・operation・実行間隔・cooldown/停止状態別のAPI発生源一覧がある
- t01のcw110は手動停止であり自動rate-limit停止と混同せず、重複repository設定を原因と仮定せず実際の設定・実測で確認する
- polling/cache/cooldown/retryの変更案ごとに、削減前後の推定または実測リクエスト数と削減率を同一条件で比較できる
- 不要polling・重複取得・reset/Retry-After待ちの発生源を特定し、Phase 0で停止/維持する候補と根拠を記録する

### 3. `monitor-rate-control` — monitor/@orchのrate limit停止・再開制御契約

- goal: rate limit中も状態追跡とcache表示を継続し、GitHub取得・review・label同期だけを共有cooldownしてreset/Retry-After後に自動再開する表示・制御契約を設計する
- next action: monitor/@orchの現行表示・cache・rate-limit検知経路を確認し、停止理由、対象repo/operation、reset/Retry-After、次回試行、cache鮮度、手動停止との区別、手動復旧方法、再開条件と冪等性の契約を設計する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- monitor/@orchに停止理由、対象repo/operation、reset/Retry-After、次回試行時刻、cache鮮度、復旧方法が表示される契約が定義される
- 停止・制御状態はcontinue/paused/blocked/cancelled/doneとnext_actionで区別され、手動停止と自動rate-limit cooldownを混同しない
- rate limit中もmonitor・orch・task追跡・cache表示は継続し、GitHub取得・review・label同期だけを共有cooldownした後、reset/Retry-Afterで自動再開する
- 手動復旧条件、再開条件、reset時刻不明時の扱い、多重cooldown/再試行の冪等性と監査記録が明記される

### 4. `gh-limit-phase0-docs` — Phase 0成果物の統合とworkflow docs PR

- goal: 計測・tenant/cross-review設計・停止再開・費用対効果・Webhook理論の成果物をdocs/diagram/decision record/verification matrixとして統合し、workflow docs PRでcross-review可能にし、Phase 0後の本実装high-risk計画への引き継ぎを明示する
- next action: 先行5タスクの成果物を確認・統合し、既存workflow docs PR #219を更新する。summary/plan/task-plan/verification-matrix、diagram、decision record、費用対効果表、t01 cw110手動停止の現状とGitHub App未導入の境界をまとめ、各ACの担当・evidence・release gateを対応付けてcross-review状態を追跡できるようにする
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- Phase 0の計測・設計・費用対効果・Webhook理論の成果物の所在、各ACの担当task・evidence・release gate、現状課題（t01 cw110は手動停止）が1つのworkflow docsへ統合される
- GitHub AppはPhase 0の計測結果後に導入・見送り・段階導入を判断し、Phase 0では作成・installation・secret/token切替・本番認証変更・実装を行わないと明記される
- 成果物をworkflow docs PRとしてcross-reviewし、controller/monitorがreview状態を追跡できる
- Phase 0完了後に本実装を別high-risk計画へ引き継ぐ条件・未決事項・判断ログ・撤退条件が記録される

### 5. `github-app-cost-effectiveness` — GitHub App導入の費用対効果評価と段階導入判断

- goal: 現行PATのままのrequest削減・cooldown運用とGitHub App導入/見送り/段階導入を、効果・実装/運用/secret管理コスト・quota共有・risk・拡張性の同一基準で比較し判断表を作る
- next action: gh-limit-source-inventoryの計測とtenant-aware-cross-review・monitor-rate-control・github-app-webhook-theoryの設計を入力に、PAT/削減策/GitHub App各案のrequest budget、quota共有、token broker/権限最小化、運用負荷、初期/継続費用、risk、段階導入・撤退条件を比較し、費用対効果判断表とhigh-risk本実装計画への引き継ぎ条件をまとめる
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- 現行PAT+request削減・GitHub App導入・見送り・段階導入の各案を、効果・実装コスト・運用コスト・secret管理・権限最小化・risk・quota共有の同一基準で比較した判断表がある
- Installation/repository単位で共有されるAPI quota/cache/cooldownと、repo数・開発者数増加時の費用・運用負荷を固定上限なしで見積もり、段階導入・撤退条件を示す
- GitHub AppはPhase 0の計測結果で判断し、導入を選ぶ場合もtoken broker・権限・tenant境界・段階rolloutの設計境界を記録する（Phase 0ではApp作成・installation・secret発行をしない）
- 本実装を別high-risk計画へ引き継ぐ条件、未決事項、判断根拠を記録する

### 6. `github-app-webhook-theory` — GitHub AppのWebhookとInstallation tokenの理論・diagram

- goal: 公式仕様を根拠に、Webhookを使う場合と使わない場合の違いを説明し、polling/cooldown・Installation token・tenant識別・署名検証・再送を設計図で理解できるようにする
- next action: GitHub公式ドキュメントのWebhook/Installation token/署名/delivery ID仕様を確認し、event→署名検証→delivery idempotency→tenant/repo/head更新→必要時API取得のsequence diagramと現行pollingとの比較・併用図、費用対効果評価へのinputをdocsへ追加する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- 公式仕様（URL・版/日付）を根拠に、WebhookがGitHub Appの認証tokenとは別の受信経路であることを図で説明する
- X-Hub-Signature-256検証、delivery IDによるidempotency、installation_id/repository抽出、tenant識別、redelivery/replay、失敗時再試行の設計境界がある
- Webhook導入はPhase 0では理論・費用対効果評価のみで実装せず、secret発行・webhook登録・本番変更を行わないと明記される
- polling/cache/cooldownとevent-driven webhookの比較・併用案（必要時API取得・rate limit reset/Retry-Afterとの関係）がある
