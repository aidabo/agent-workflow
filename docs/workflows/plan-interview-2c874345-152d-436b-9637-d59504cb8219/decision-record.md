# Decision record: GitHub App Phase 0

## Decision

まず現行PAT運用のrequest発生源・削減効果・停止/再開・tenant境界を計測し、GitHub Appはその結果を基に「導入」「見送り」「段階導入」のいずれかを人が決める。Phase 0では本番認証を変更しない。

## Rationale

- 費用対効果の同一基準の比較表、拡張見積り、撤退条件、high-risk 計画への引き継ぎ条件は [cost-effectiveness.md](cost-effectiveness.md) に記録する。
- Appへ移行しても、複数machine・repo・pollingが不要なrequestを発生させればrate limit問題は残る。
- Installation単位の権限・quota境界、token broker、secret運用、Webhook endpointの継続運用コストを先に比較する必要がある。
- rate limit中もmonitor/@orch・task追跡・cache表示を継続し、GitHub操作だけをcooldownする既存契約を維持する。

## Go / no-go gate

| Gate ID | Gate | 導入へ進む条件 | 見送り/延期条件 |
|---|---|---|---|
| P0-GATE-01 | Phase 0完了・high-risk planへの引き継ぎ | AC-01/02の全machine・全経路の実測が揃い、G0前の判断基準は計測前に、G1前の判断基準はG1判断前にすべて記入済み。人が判断ログに判断者・日付・観測窓・採用案・しきい値・残余risk・撤退条件を記録し、以下4 gateを確認する | 測定範囲・基準・decision log・いずれかのgateが未完了なら判断保留。Phase 0から本実装へ自動移行しない |
|  | Request budget | 現行計測でPAT共有が将来規模の予算を超え、削減だけでは不足 | 削減・cache・cooldownで予算内に収まる |
|  | Identity | installation/repository/tenantの正本とreview leaseが定義済み | machine labelに依存している、またはtenant境界が曖昧 |
|  | Security | 最小権限、short-lived token、secret保管、失敗時停止/復旧が検証可能 | private key/secretの保管責任や復旧手順が未確定 |
|  | Rollback | G1→G2 前に、明示的 PAT へ戻す手順・担当・cache/cooldown 維持方法と訓練計画が設計レビュー済み。G2 の本番認証切替前に訓練を成功させ、G3 へ進む前にも結果を確認する | 手順・担当・訓練計画が未確定、GitHub 操作だけを停止できない、または本番認証切替前の訓練に失敗 |


## Decision log

未記入（判断保留）。[cost-effectiveness.md](cost-effectiveness.md) の「判断基準」のうち G0 前必須の基準を実測前に、残りを G1 判断前に記入し、判断者・判断日・観測窓・対象 machine/repo/tenant・採用案・しきい値・残余 risk・撤退条件を記録する。

## Release boundary

Phase 0の成果物は設計・計測・検証matrix・diagram・判断記録のみ。導入を選択した場合は、token broker、monitor/@orch control plane、Webhook receiver、段階rolloutを別のhigh-risk計画として作成し、各taskのdocs/diagram・テスト・rollback evidenceをreviewしてから実装する。
