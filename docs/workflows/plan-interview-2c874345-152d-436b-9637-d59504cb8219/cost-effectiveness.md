# GitHub App の費用対効果: Phase 0 判断表

状態: 判断枠組み。**導入・見送り・段階導入の結論は未決**。2026-12-28 時点で t01 と他 machine の実設定、24時間以上の経路別 HTTP 件数、変更前後の検知遅延が未取得である。[API 発生源の棚卸し](api-request-inventory.md) の試算を実測として使わない。AC-07 の [verification matrix](verification-matrix.md) への反映は tenant 設計の PR #245 統合後に行う。Phase 0 では App 作成、Installation、secret 発行、認証切替を行わない。

## 同じ条件で比較する

比較の単位は `認証主体 × rate-limit resource × UTC hour` とし、repo、machine、process、operation を内訳として保持する。各 machine で同じ24時間以上の観測窓を取り、稼働時間、repo 数、open PR 数帯、review 件数を揃える。手動停止した t01/cw110 は稼働中の分母へ入れず、未観測を 0 件としない。`gh_calls` と `sent_http`、Webhook delivery と API request、一次枠と二次制限を混ぜない。計測 schema は [API 発生源の棚卸し](api-request-inventory.md) を正本とする。

| 入力 | 記録方法 | 未取得時の扱い |
|---|---|---|
| 現行 PAT の要求量 | 主体・resource・時刻別 `sent_http`、成功、失敗、cooldown 抑止、retry、ページ数、稼働時間 | Request budget の Go 判定を保留 |
| 削減実験 | watch/monitor 間隔、cache、重複 GET の変更を一つずつ適用し、同じ負荷帯の送信数と review 検知遅延を比較 | 削減率を「試算」と表示し、実測効果に算入しない |
| App の容量 | 対象 Installation、repo、必要な権限、rate-limit resource と予想 request 分布 | App なら足りると推定しない。公式仕様と対象組織の条件を導入計画時に再確認 |
| 運用費 | 初期実装・監査・secret 保管・鍵更新・障害復旧・receiver/queue・跨 machine 共有 store の担当時間と月次費用 | 金額を空欄にし、安価と判定しない |
| 品質と安全 | 検知遅延、review 到達率、手動停止維持、権限失効、tenant 分離、rollback 所要時間 | 削減数だけで採用しない |

同じ主体/resource で複数 repo が共有する quota は repo 数倍に増やさない。App 案でも Installation/resource ごとに負荷を合算し、repo ごとの cache と権限の境界を別に確認する。[停止・再開契約](rate-control-contract.md) の shared gate と、[Webhook 理論](webhook-theory.md) の delivery・reconciliation poll を費用に含める。tenant/review lease 設計は [PR #245](https://github.com/aidabo/agent-workflow/pull/245) の統合と再レビュー後に正本として参照する。

## 選択肢の判断表

| 案 | Request budget と効果 | 初期・継続運用 | secret / 権限 / quota 境界 | 採用条件と撤退条件 |
|---|---|---|---|---|
| 現行 PAT を維持 | 現行 `sent_http` と失敗・遅延を baseline とする。削減なし | 既存運用を継続。rate-limit 対応と複数 machine の調査は残る | 現行 PAT 主体の枠を利用者間で共有する。既存権限と保管責任を棚卸し | 実測で予算・品質を満たすなら App 移行を見送る。枠超過や復旧負荷が許容外なら再評価 |
| PAT のまま要求を削減 | [棚卸しの候補](api-request-inventory.md) を個別実験。送信数と検知遅延の前後実測で効果を評価 | 設定変更を先行。TTL 分離や共有 gate は必要な場合だけ実装・保守 | PAT の権限・共有範囲は現行のまま。手動停止と自動 cooldown は分ける | budget と品質を満たすなら優先。review 到達率や鮮度が悪化した変更は戻す |
| App token を段階導入、Webhook なし | 現行 polling は残る。Installation/resource ごとの予算を実測負荷で検証 | token broker、鍵・secret、更新、失効、共有 gate、監査、rollback の費用が増える | 最小権限と Installation/repo 境界を設計・試験。PAT 自動 fallback はしない | 削減策だけでは不足し、権限・運用・rollback gate を満たす限定 repo から開始。認証障害や費用超過なら人が停止・戻す |
| App と Webhook を段階導入 | delivery で polling の一部を代替できる可能性。欠落補完の poll と必要時 GET は残す | 上記に receiver、署名検証、delivery 冪等化、queue、再送、監視を追加 | Webhook secret と Installation token の管理主体を分離。delivery を API quota と同一視しない | 変更後の送信数・遅延・欠落率が改善し、receiver 運用が許容範囲なら拡大。欠落や復旧負荷が許容外なら限定運用へ戻す |

## 計算と判断の順序

各案で `送信 HTTP/稼働時間`、`抑止要求/稼働時間`、`review 検知遅延` を同じ負荷帯で比較する。削減率は `(baseline 送信率 - 案の送信率) / baseline 送信率`。baseline が 0 または未取得なら算出しない。repo・開発者を増やす際は固定上限を仮定せず、追加 repo ごとの PR 活動量と API 経路を足し、認証主体/resource のピーク時余裕、障害時の再試行、監視・secret・receiver の担当時間を再評価する。

1. [AC-01/02](verification-matrix.md) の全 machine・全経路の実測と削減実験を揃える。t01 の停止理由と対象期間、PAT の他用途、monitor workflow sweep の重複、reset/`Retry-After` の実応答を確認する。
2. [decision record](decision-record.md) の Request budget、Identity、Security、Rollback gate を評価し、上表の各案へ効果・初期費用・継続費用・残余リスクを記入する。未知の値が判断を左右するなら「判断保留」にする。
3. 人が導入・見送り・段階導入を決め、判断日、観測窓、対象 machine/repo/tenant、採否理由、担当者、撤退条件を decision record に残す。導入を選んだ場合だけ、token broker、共有 gate、tenant lease、Webhook receiver、段階 rollout を別の high-risk 計画へ引き継ぐ。

現時点では 1 が未完了なので、App の費用対効果を結論づけない。設計 PR の承認や merge は実測の代わりにならない。
