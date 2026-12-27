# GitHub App Phase 0: Webhook と Installation token

状態: 設計案。GitHub App の登録、Installation、secret 発行、Webhook endpoint の公開、認証方式の切替は行わない。2026-12-27 に GitHub 公式資料を確認した。

## 二つの経路

Webhook は GitHub から変更を知らせる受信経路であり、Installation access token は特定 Installation の権限で API を呼ぶ認証経路である。Webhook を受信しても API 権限は得られない。必要な現在状態を API で取得するときだけ、対象 Installation・repository・permission に制限した token を使う。token は約 1 時間で失効する。リポジトリと permission を指定しないと Installation に許可された範囲を継承するため、将来の broker は両方を明示的に狭める。[Installation 認証](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation)。

```mermaid
sequenceDiagram
  participant GH as GitHub
  participant RX as Webhook receiver
  participant Q as Durable event queue
  participant R as Tenant/repo resolver
  participant C as Canonical cache/state
  participant B as Installation token broker
  participant API as GitHub API
  participant O as monitor / @orch
  GH->>RX: event + raw body + signature + delivery ID
  RX->>RX: HMAC-SHA256 over raw body; event/action allowlist
  alt invalid signature or unsupported scope
    RX-->>GH: reject; no state mutation or API call
  else valid and authorized scope
    RX->>Q: durable enqueue (installation ID, delivery ID)
    RX-->>GH: 2xx within 10 seconds
    Q->>R: resolve installation ID + repository ID
    R->>C: deduplicate delivery; mark affected repo/PR stale
    opt payload lacks trusted current head/review details
      C->>B: request scoped short-lived token
      B->>API: fetch current PR/head/review state
      API-->>C: authoritative current state
    end
    C-->>O: notify change; schedule work
  end
```

GitHub は受信側が 10 秒以内に 2xx を返すことを推奨する。したがって署名・スコープ確認後の永続 queue 受理までを応答前に行い、API 取得と state 更新は別 worker で行う。[Webhook best practices](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)。

## 信頼境界と重複処理

1. 受信した **raw body** を変換前に `X-Hub-Signature-256` の HMAC-SHA256 と定数時間比較する。署名なし・不一致・body 改変は拒否し、state 更新も API 呼出しもしない。[署名検証](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)。
2. 署名だけで tenant 許可を決めない。App のイベントなら `installation.id` を取り、repository ID を workspace の許可済み repository と照合する。`full_name` は改名可能な表示情報として扱う。対象外イベント・action、欠けた installation/repository、未知の tenant は隔離して監査する。[Webhook event payload](https://docs.github.com/en/webhooks/webhook-events-and-payloads)。
3. `(installation_id, X-GitHub-Delivery)` を受信・処理の冪等キーとして永続化する。redelivery は元と同じ delivery ID を持つため、再送で同じ状態遷移を二重適用しない。受理後に worker が失敗した場合は同じ queue item を再試行できる状態にし、単に「既処理」として捨てない。[Webhook best practices](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)。
4. payload は変更の通知として扱い、review 判定や head SHA の最終判断は現行 GitHub API と既存 cross-review head gate で再確認する。token 値、private key、Webhook secret、raw payload の機密項目を task/checkpoint/log/review へ保存しない。

## 欠落・失敗と polling の併用

GitHub は失敗した delivery を自動再送しない。delivery の失敗を検出して手動または API による再送を行う運用が必要である。receiver 停止中や対象イベント未購読など、delivery の存在自体が分からない場合もあるため、定期的な低頻度 reconciliation poll は残す。[失敗 delivery の扱い](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries)。

| ケース | 次の処理 | API 使用 |
| --- | --- | --- |
| 正常な event、payload だけで対象特定可能 | 対象 repo/PR の cache を無効化し、必要な現在状態だけ取得 | 必要時のみ |
| redelivery / replay | 同じ delivery ID の処理結果を再利用し、状態遷移を再実行しない | 原則なし |
| 署名失敗・許可外 tenant/repo | 拒否・監査。token を作らない | なし |
| queue 処理失敗 | 同一 item を再試行し、失敗理由と遅延を監視 | 必要時のみ |
| delivery 欠落・receiver 停止 | 定期 reconciliation poll で head/review 差分を補完 | 既存 cooldown と request budget 内 |

Webhook を加えただけでは request 削減は確定しない。Phase 0 の API 発生源計測を baseline に、イベント受信数、イベントから発生した API 呼出し数、従来 poll の削減数、reconciliation poll 数、delivery 失敗・再送数を同じ期間で比較する。Installation token の REST quota は Installation ごとに扱い、repo や machine ごとに独立した枠があると仮定しない。レート制限時は既存の共有 cooldown と `Retry-After` / reset 時刻に従う。[REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)。

## Phase 0 の確認項目と後続判断

- 署名なし・改変 body・未知 installation/repo・未対応 action を拒否する設計テストがある。
- 同一 delivery ID の再送、queue 障害後の再試行、古い head の event を後から受けた場合に、現行 head の review を上書きしない設計テストがある。
- Webhook 単独、polling 単独、併用の request 数・遅延・運用費用を `gh-limit-source-inventory` の測定値で比較する。測定値がない段階で削減率を断定しない。
- 導入を選ぶ場合は receiver 公開、secret 管理、token broker、権限・repository の最小化、quota 共有、障害復旧を別の high-risk 計画で承認する。見送り時は既存 polling/cache/cooldown の改善を続ける。

## 設計 cross-review への質問

1. 複数 machine で同じ Installation/repository の event を処理する場合、delivery dedupe と lease をどこに永続化すべきか。
2. current head を取り違えずに webhook から cross-review を起動する最小イベント集合は何か。
3. receiver と reconciliation poll のどちらが停止した場合でも、欠落を検出する監視指標と復旧手順は十分か。
