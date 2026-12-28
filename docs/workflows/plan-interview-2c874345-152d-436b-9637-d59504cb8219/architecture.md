# GitHub App Phase 0 architecture and boundaries

Phase 0は設計・計測だけを行う。GitHub Appの作成、Installation、private keyやsecretの発行、既存PATの切替、本番Webhook endpointの実装は後続のhigh-risk計画で人が承認してから行う。

tenant の識別、machine を診断情報として扱う理由、複数 runner の review lease、tenant ごとの秘密・task・review と共有 quota/cache の境界は [tenant-aware cross-review design](tenant-review-boundaries.md) に記録する。現行の同一 repo 複数 machine review はローカル lock では安全にならないため、この設計の実装・検証までは単一 runner を維持する。

## Authentication and event boundary

Webhook の署名・再送・tenant 解決と Installation token の境界、公式仕様の引用、polling 併用図、費用対効果評価への input は [Phase 0 Webhook 理論と sequence diagram](webhook-theory.md) に詳述する。

```mermaid
flowchart LR
  GH[GitHub App installation]
  WH[Webhook delivery]
  V[Signature verification\nX-Hub-Signature-256]
  D[Delivery ID idempotency\nX-GitHub-Delivery]
  T[Tenant/repository resolver\ninstallation_id + repository]
  C[Canonical state/cache\nplan/task/review/head]
  B[Token broker\nshort-lived installation token]
  API[GitHub REST/GraphQL\nPR/review/label operations]
  M[monitor / @orch]
  GH --> B --> API
  WH --> V
  V -->|valid| D --> T --> C
  V -->|invalid: reject + audit only| X[No state update\nNo API fetch]
  C --> M
  C -. event payload is incomplete or stale .-> API
  API --> C
```

- Webhook受信とInstallation tokenは別の境界である。Webhookはイベント通知、Installation tokenはGitHub API操作の認証に使う。
- 受信時はraw bodyを保持して署名を検証し、delivery IDを冪等性キーとしてredeliveryを重複適用しない。
- tenantの正本識別子は`installation_id + repository_id`を起点にし、`repository.full_name`は改名可能な表示用として扱い、workflow目的・plan/taskを加える。machine名はlease保持者・監視・診断用であり、重複防止の正本キーにはしない。
- 署名失敗または対象外repoは拒否・監査記録のみとし、状態更新もAPI取得も行わない。Webhookが欠落した場合、および署名検証済みイベントの情報が不足する場合だけ、deliveryとは独立した定期pollまたは必要時API取得へフォールバックする。いずれもrate limit/cooldown契約を経由し、token値は状態・ログ・reviewへ保存しない。

## Pollingとの比較

| 観点 | 現行 polling | 将来のWebhook併用 |
|---|---|---|
| 起点 | monitor/cross-reviewの定期取得 | GitHub event、必要時だけAPI取得 |
| API削減 | cache/list取得/cooldownで削減 | eventで変更検知し、変更のないpollを削減 |
| 失敗 | timeout/rate limit後に共有cooldown | 署名失敗・対象外repoは拒否/監査のみ。delivery欠落は監査し、deliveryとは独立した定期pollで補完 |
| tenant | repo設定とmachine診断情報 | installation/repositoryを正本に解決 |
| Phase 0 | 現行発生源と削減量を計測 | event契約と導入コストを設計のみ |

## 参照仕様（2026-12-27 確認）

GitHub Docs の各ページに版番号・改訂日の表示はないため、URL と確認日を記録する。詳細な引用と確認した事実は [webhook-theory.md](webhook-theory.md) の「公式仕様の根拠」にある。

- [Authenticating as a GitHub App installation](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation)
- [Validating webhook deliveries](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)
- [Best practices for using webhooks](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)
- [Handling failed webhook deliveries](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries)
- [Webhook events and payloads](https://docs.github.com/en/webhooks/webhook-events-and-payloads)
- [Rate limits for the REST API](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
