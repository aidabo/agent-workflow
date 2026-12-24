# Task plan

## tenant-aware-cross-review

- summary: machine・tenant対応のcross-review重複防止とtenant/quota境界の設計
- goal: tenant識別子を正本に別tenant・別workflow目的の同じrepository利用を分離し、repo + PR + head SHA + workflow目的（必要ならplan/task）の正本キーとreview lease/idempotencyで重複レビューを防ぎ、machine名は診断用に保持する。tenant間の秘密・task・review境界とInstallation/repo単位のquota/cache共有を設計する。
- next_action: 公式仕様と現行state/PR label/lease構造を確認し、tenant識別子（Installation・organization/repository・workflow plan/task）とmachine fieldの役割、重複防止の正本キー、review lease/idempotency、secret/task/review分離、quota/cache共有、repo/開発者増加時の段階拡張をdocs/diagramとverification観点でまとめる。
- status: docs / idle / ready
- depends_on: gh-limit-source-inventory
## gh-limit-source-inventory

- summary: APIリクエスト発生源の棚卸し・計測と削減効果の比較
- goal: 複数マシンのcron/watch/monitor/review-live・停止済みpane・重複取得を含むGitHub API利用をmachine/process/repo/operation別に可視化し、polling/cache/cooldown/retryの削減効果を比較可能な事実ベースで分類する
- next_action: t01/t07等の全マシンと現行設定・cron/watch/monitor/review-liveの実行源、repo、operation、間隔、cooldown/停止状態を一覧化し、t01のcw110手動停止と自動rate-limit停止を区別したうえで、polling間隔・一覧取得・cache TTL・共有cooldown・retry backoffごとの削減前後リクエスト数/削減率の計測表を作る
- status: docs / idle / ready
## monitor-rate-control

- summary: monitor/@orchのrate limit停止・再開制御契約
- goal: rate limit中も状態追跡とcache表示を継続し、GitHub取得・review・label同期だけを共有cooldownしてreset/Retry-After後に自動再開する表示・制御契約を設計する
- next_action: monitor/@orchの現行表示・cache・rate-limit検知経路を確認し、停止理由、対象repo/operation、reset/Retry-After、次回試行、cache鮮度、手動停止との区別、手動復旧方法、再開条件と冪等性の契約を設計する
- status: docs / idle / ready
## gh-limit-phase0-docs

- summary: Phase 0成果物の統合とworkflow docs PR
- goal: 計測・tenant/cross-review設計・停止再開・費用対効果・Webhook理論の成果物をdocs/diagram/decision record/verification matrixとして統合し、workflow docs PRでcross-review可能にし、Phase 0後の本実装high-risk計画への引き継ぎを明示する
- next_action: 先行5タスクの成果物を確認・統合し、既存workflow docs PR #219を更新する。summary/plan/task-plan/verification-matrix、diagram、decision record、費用対効果表、t01 cw110手動停止の現状とGitHub App未導入の境界をまとめ、各ACの担当・evidence・release gateを対応付けてcross-review状態を追跡できるようにする
- status: docs / idle / ready
- depends_on: gh-limit-source-inventory, tenant-aware-cross-review, monitor-rate-control, github-app-webhook-theory, github-app-cost-effectiveness
## github-app-cost-effectiveness

- summary: GitHub App導入の費用対効果評価と段階導入判断
- goal: 現行PATのままのrequest削減・cooldown運用とGitHub App導入/見送り/段階導入を、効果・実装/運用/secret管理コスト・quota共有・risk・拡張性の同一基準で比較し判断表を作る
- next_action: gh-limit-source-inventoryの計測とtenant-aware-cross-review・monitor-rate-control・github-app-webhook-theoryの設計を入力に、PAT/削減策/GitHub App各案のrequest budget、quota共有、token broker/権限最小化、運用負荷、初期/継続費用、risk、段階導入・撤退条件を比較し、費用対効果判断表とhigh-risk本実装計画への引き継ぎ条件をまとめる
- status: docs / idle / ready
- depends_on: gh-limit-source-inventory, tenant-aware-cross-review, monitor-rate-control, github-app-webhook-theory
## github-app-webhook-theory

- summary: GitHub AppのWebhookとInstallation tokenの理論・diagram
- goal: 公式仕様を根拠に、Webhookを使う場合と使わない場合の違いを説明し、polling/cooldown・Installation token・tenant識別・署名検証・再送を設計図で理解できるようにする
- next_action: GitHub公式ドキュメントのWebhook/Installation token/署名/delivery ID仕様を確認し、event→署名検証→delivery idempotency→tenant/repo/head更新→必要時API取得のsequence diagramと現行pollingとの比較・併用図、費用対効果評価へのinputをdocsへ追加する
- status: docs / idle / ready
