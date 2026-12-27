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
  RX->>RX: Verify HMAC-SHA256 over raw body
  alt invalid or missing signature
    RX-->>GH: 4xx, no state mutation or API call
  else valid signature
    RX->>RX: Check event and action allowlist
    alt unsupported event or action
      RX-->>GH: 2xx, audit only
    else supported event
      RX->>R: Resolve installation ID and repository ID
      alt unknown tenant or unauthorized repository
        R-->>RX: quarantine, no token or state update
        RX-->>GH: 2xx, audit and quarantine
      else authorized scope
        RX->>Q: Durable enqueue by installation ID and delivery ID
        RX-->>GH: 2xx within 10 seconds
        Q->>C: Deduplicate and mark affected repo or PR stale
        opt current head or review decision is required
          C->>B: Request scoped short-lived token
          B->>API: Fetch current PR, head and review state
          API-->>C: Authoritative current state
        end
        C-->>O: Notify change and schedule work
      end
    end
  end
```

GitHub は受信側が 10 秒以内に 2xx を返すことを推奨する。したがって署名と installation/repository の許可を確認し、永続 queue に受理した後で応答する。API 取得と state 更新は別 worker で行う。署名不正は 4xx、署名済みでも購読対象外の event/action または許可外 tenant/repo は 2xx で監査・隔離し、token を作らない。後者を再送対象の通信失敗と混同しない。[Webhook best practices](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)。

## 信頼境界と重複処理

1. 受信した **raw body** を変換前に `X-Hub-Signature-256` の HMAC-SHA256 と定数時間比較する。署名なし・不一致・body 改変は拒否し、state 更新も API 呼出しもしない。[署名検証](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)。
2. 署名だけで tenant 許可を決めない。App のイベントなら `installation.id` を取り、repository ID を workspace の許可済み repository と照合してから queue に入れる。`full_name` は改名可能な表示情報として扱う。対象外イベント・action、欠けた installation/repository、未知の tenant は監査・隔離し、token 発行も canonical state 更新も行わない。[Webhook event payload](https://docs.github.com/en/webhooks/webhook-events-and-payloads)。
3. `(installation_id, X-GitHub-Delivery)` を受信・処理の冪等キーとして永続化する。GitHub による redelivery は元と同じ delivery ID を持つため、同じ状態遷移を二重適用しない。受理後に worker が失敗した場合は同じ queue item を再試行できる状態にし、単に「既処理」として捨てない。delivery ID は raw body の署名対象ではないため、同じ body と署名に別の ID を付けた replay はこのキーだけでは防げない。canonical state の head gate、repo/PR 単位の API 取得集約と頻度制限でも守る。[Webhook best practices](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)。
4. payload は変更の通知として扱い、review 判定や head SHA の最終判断は現行 GitHub API と既存 cross-review head gate で再確認する。token 値、private key、Webhook secret、raw payload の機密項目を task/checkpoint/log/review へ保存しない。

## 欠落・失敗と polling の併用

GitHub は失敗した delivery を自動再送しない。delivery の失敗を検出して手動または API による再送を行う運用が必要である。receiver 停止中や対象イベント未購読など、delivery の存在自体が分からない場合もあるため、定期的な低頻度 reconciliation poll は残す。[失敗 delivery の扱い](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries)。

例えば PR に新しい commit が push された場合、polling のみなら次の定期取得で新 head を検知する。Webhook 併用なら delivery を受理して対象の cache を無効化し、cross-review 判定前に API で現行 head を確認する。delivery が欠落した場合は reconciliation poll が新 head を検知する。どの経路も必要な API 呼出しを計測し、検知遅延と削減数は `gh-limit-source-inventory` の実測後に比較する。

| ケース | 次の処理 | API 使用 |
| --- | --- | --- |
| 正常な event、payload だけで対象特定可能 | 対象 repo/PR の cache を無効化し、必要な現在状態だけ取得 | 必要時のみ |
| GitHub による redelivery | 同じ delivery ID の処理結果を再利用し、状態遷移を再実行しない | 原則なし |
| 別 ID を付けた同一 body の replay | head gate と repo/PR 単位の取得集約・頻度制限で重複効果を抑える | 上限内で必要時のみ |
| 署名失敗 | 4xx で拒否・監査。token を作らない | なし |
| 許可外 tenant/repo・未対応 event/action | 2xx で監査・隔離。token を作らない | なし |
| queue 処理失敗 | 同一 item を再試行し、失敗理由と遅延を監視 | 必要時のみ |
| delivery 欠落・receiver 停止 | 定期 reconciliation poll で head/review 差分を補完 | 既存 cooldown と request budget 内 |

Webhook を加えただけでは request 削減は確定しない。Phase 0 の API 発生源計測を baseline に、イベント受信数、イベントから発生した API 呼出し数、従来 poll の削減数、reconciliation poll 数、delivery 失敗・再送数を同じ期間で比較する。Installation token の REST quota は Installation ごとに扱い、repo や machine ごとに独立した枠があると仮定しない。[REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)。現行の cross-review cooldown は machine 内で共有する固定 backoff であり、応答の `Retry-After` や reset 時刻を読まず、machine 間でも共有しない。ヘッダー対応と Installation 単位の machine 間調整は `monitor-rate-control` または後続の high-risk 計画の未実装要件とする。

## Phase 0 の確認項目と後続判断

- 署名なし・改変 body を拒否し、未知 installation/repo・未対応 action は隔離する設計テストがある。
- 同一 delivery ID の再送、別 ID での同一 body replay、enqueue 後の tenant 解決失敗、queue 障害後の再試行、古い head の event を後から受けた場合に、現行 head の review を上書きしない設計テストがある。
- Webhook 単独、polling 単独、併用の request 数・遅延・運用費用を `gh-limit-source-inventory` の測定値で比較する。測定値がない段階で削減率を断定しない。
- 導入を選ぶ場合は receiver 公開、secret 管理、token broker、権限・repository の最小化、quota 共有、障害復旧を別の high-risk 計画で承認する。見送り時は既存 polling/cache/cooldown の改善を続ける。

この設計の evidence は [verification matrix](verification-matrix.md) の AC-05（tenant 境界）、AC-07（費用対効果）、AC-08（docs cross-review）に対応する。実装テストと測定値は未取得であり、この文書だけで Go 判定はしない。[decision record](decision-record.md) の Identity・Security・Request budget gate に引き継ぐ。

## 設計 cross-review への質問

1. 複数 machine で同じ Installation/repository の event を処理する場合、delivery dedupe と lease をどこに永続化すべきか。
2. current head を取り違えずに webhook から cross-review を起動する最小イベント集合は何か。
3. receiver と reconciliation poll のどちらが停止した場合でも、欠落を検出する監視指標と復旧手順は十分か。
