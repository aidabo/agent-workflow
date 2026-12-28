# Verification matrix

| ID | Acceptance criterion | Test ID | Fixture | Expected result | Evidence path | Owner | Release gate |
|---|---|---|---|---|---|---|---|
| AC-01 | API発生源をmachine・process・repo・operation別に測定できる | GH-INV-01 | t07 の cron、REPOS、monitor pane と API 呼出し箇所。t01・他 machine は未取得 | 24時間以上の HTTP 件数を machine/process/repo/operation 別に集計し、手動停止・観測外を分離する | [api-request-inventory.md](api-request-inventory.md) の現状棚卸し。実測と t01 は未完了 | `gh-limit-source-inventory` | t01・他 machine の実設定と全経路の実測が揃うまで未達 |
| AC-02 | polling/cache/cooldownによるリクエスト削減量を比較できる | GH-INV-02 | t07 の10 repo・各一覧1ページ・60分稼働という固定条件 | baseline と変更案ごとに送信 request/時・削減率・review 到達遅延を比較する | [api-request-inventory.md](api-request-inventory.md) の同一条件試算。実測比較は未完了 | `gh-limit-source-inventory` | 送信 HTTP 数、抑止数、PR 数帯、遅延の前後実測が揃うまで未達 |
| AC-03 | monitor/@orchの停止理由、対象、次回再試行、復旧方法の表示契約が定義される | GH-RATE-01 | primary/secondary 403・429、timeout、権限403、cache欠損、手動停止、重複machine/lease | gateとtask lifecycleを分け、対象repo/operation、原因、cache age、絶対再試行時刻・実行者を表示し、手動停止を自動再開しない | [rate-control-contract.md](rate-control-contract.md) の状態・表示・遷移・検証表 | `monitor-rate-control` | 設計cross-reviewの APPROVE 後。共有gate・header取得・分散leaseの実装試験は後続gate |
| AC-04 | tenant識別子 + repo + PR + head SHA + workflow目的でcross-review重複防止の設計と検証観点が定義される | TEN-01〜TEN-05、TEN-09 | 同一PRへの別machine race、machine label欠落/相違、別tenant、別purpose、policy版相違、head更新、force再レビュー | binding照合と正本 intent/reviewer key が重複を防ぎ、別tenantは分離。期限切れleaseはfencingで旧workerを拒否 | [tenant-review-boundaries.md](tenant-review-boundaries.md) の identity/lease 契約とfixture | `tenant-aware-cross-review` | Phase 0設計レビュー。共有store・移行・競合テストは後続実装 gate |
| AC-05 | tenantごとのtask/review/secret境界とInstallation/repo quota共有がdiagram化される | TEN-02、TEN-06、TEN-07 | 二tenant同一repo、permission失効、Installation resource cooldown | tenant間データ非共有、quota/cooldownは実際のInstallation/resourceで共有、cacheは権限再検査 | [tenant-review-boundaries.md](tenant-review-boundaries.md) の Mermaid diagram と境界表 | `tenant-aware-cross-review` | Phase 0設計レビュー。token broker・隔離・revocation テストは後続実装 gate |
| AC-06 | repo数・開発者数の増加を固定上限なしで段階検証できる | TEN-08 | 1 repo→複数runner→別tenant→組織repoの段階追加 | 毎段階で権限/予算/cache/cooldown/遅延/monitorを測り、容量不足なら拡張を保留 | [tenant-review-boundaries.md](tenant-review-boundaries.md) の growth gate | `tenant-aware-cross-review` | Phase 0設計レビュー。実測と段階導入は後続実装 gate |
| AC-07 | GitHub App導入・見送り・段階導入の費用対効果判断表がある | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-08 | 成果物をworkflow docs PRとしてcross-reviewできる | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-09 | Phase 0完了後に本実装のhigh-risk計画へ明示的に引き継げる | TBD | TBD | TBD | TBD | TBD | TBD |
