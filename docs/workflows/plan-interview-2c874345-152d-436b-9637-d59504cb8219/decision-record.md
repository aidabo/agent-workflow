# Decision record: GitHub App Phase 0

## Decision

まず現行PAT運用のrequest発生源・削減効果・停止/再開・tenant境界を計測し、GitHub Appはその結果を基に「導入」「見送り」「段階導入」のいずれかを人が決める。Phase 0では本番認証を変更しない。

## Rationale

- Appへ移行しても、複数machine・repo・pollingが不要なrequestを発生させればrate limit問題は残る。
- Installation単位の権限・quota境界、token broker、secret運用、Webhook endpointの継続運用コストを先に比較する必要がある。
- rate limit中もmonitor/@orch・task追跡・cache表示を継続し、GitHub操作だけをcooldownする既存契約を維持する。

## Go / no-go gate

| Gate | 導入へ進む条件 | 見送り/延期条件 |
|---|---|---|
| Request budget | 現行計測でPAT共有が将来規模の予算を超え、削減だけでは不足 | 削減・cache・cooldownで予算内に収まる |
| Identity | installation/repository/tenantの正本とreview leaseが定義済み | machine labelに依存している、またはtenant境界が曖昧 |
| Security | 最小権限、short-lived token、secret保管、失敗時停止/復旧が検証可能 | private key/secretの保管責任や復旧手順が未確定 |
| Rollback | 明示的PATへの人手ロールバックとcache/cooldown維持が検証済み | 認証障害時にGitHub操作だけを止められない |

## Release boundary

Phase 0の成果物は設計・計測・検証matrix・diagram・判断記録のみ。導入を選択した場合は、token broker、monitor/@orch control plane、Webhook receiver、段階rolloutを別のhigh-risk計画として作成し、各taskのdocs/diagram・テスト・rollback evidenceをreviewしてから実装する。
