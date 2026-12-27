# GitHub App Phase 0: Webhook と Installation token

状態: 設計案（Phase 0 の理論・費用対効果評価の input。実装しない）。2026-12-27 に GitHub 公式資料を確認した。

**Phase 0 の境界:** GitHub App の作成・Installation、private key / Webhook secret の発行、Webhook の登録・endpoint の公開、認証方式の切替、production 環境・コードの変更は行わない。以下は比較と設計のための理論であり、導入判断は `gh-limit-source-inventory` の実測と [decision record](decision-record.md) の gate を経て人が行う。

## 公式仕様の根拠（2026-12-27 確認）

GitHub Docs の各ページに版番号・改訂日の表示はなかったため、URL と確認日を記録する。REST API の例では `X-GitHub-Api-Version: 2026-03-10` が示されている。

| 公式ページ | URL | この設計で根拠にする事実 |
| --- | --- | --- |
| Validating webhook deliveries | https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries | `X-Hub-Signature-256` は HMAC-SHA256、`sha256=` で始まる。payload と header を変更せず検証し、UTF-8 として扱う。比較は定数時間（タイミング攻撃対策）で行い、`==` を使わない。secret は高エントロピーの乱数を安全に保存し、コードやリポジトリに置かない。 |
| Best practices for using webhooks | https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks | 受信側は 10 秒以内に 2XX を返す。queue で非同期処理する。`X-GitHub-Event` と payload の `action` を確認する。`X-GitHub-Delivery` は配送ごとに一意で、redelivery では元と同じ値になる。必要な event だけ購読し、HTTPS と IP allow list を使える。 |
| Handling failed webhook deliveries | https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries | 10 秒を超える・server が応答できない場合、delivery は失敗になる。GitHub は失敗した delivery を自動再送しない。手動または GitHub App webhook の delivery 一覧・redeliver API で再送できる。 |
| Webhook events and payloads | https://docs.github.com/en/webhooks/webhook-events-and-payloads | `X-GitHub-Event` は event 名、`X-GitHub-Delivery` は GUID、`X-GitHub-Hook-ID` は webhook の ID。payload は JSON またはフォーム形式で 25 MB まで。GitHub App 向け payload には `installation`、リポジトリの活動には `repository` が含まれる。`sender` は ghost account のことがある。 |
| Authenticating as a GitHub App installation | https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation | Installation access token は `POST /app/installations/{installation_id}/access_tokens` で JWT（Bearer）と交換して作る。token は 1 時間で失効する。`repositories` / `repository_ids`（最大 500）と `permissions` で scope を狭められるが、Installation に付与された以上の権限・repo は付けられない。Webhook payload に `installation` ID が含まれる。 |
| Rate limits for the REST API | https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api | Primary limit は `x-ratelimit-limit` / `remaining` / `used` / `reset`（UTC epoch 秒）/ `resource` で判断する。超過時は 403 または 429、`x-ratelimit-remaining: 0`。Secondary limit は `retry-after` があればその秒数待つ。Installation access token の quota は Installation 単位が基準（最小 5,000 request/時、条件で加算、上限 12,500/時。GitHub Enterprise Cloud は 15,000/時）。 |

## 二つの経路（通知と認証）

Webhook は GitHub から変更を **知らせる受信経路**（GitHub → receiver）であり、Installation access token は receiver から GitHub API を呼ぶための **認証経路**（receiver → GitHub）である。Webhook を受信しても API 権限は得られない。必要な現在状態を API で取得するときだけ、対象 Installation・repository・permission に制限した短期 token を使う。

| 観点 | Webhook delivery | Installation access token |
| --- | --- | --- |
| 向き | GitHub → 受信 endpoint | 受信側 / worker → GitHub API |
| 運ぶもの | event payload と配送 header（通知） | API 呼出しの認証資格 |
| 検証 | `X-Hub-Signature-256` の HMAC-SHA256 | JWT で token を発行し、token を `Authorization` に付ける |
| 権限 | API 権限は付与しない | Installation の permissions / repositories に限定 |
| 寿命 | delivery ごと（redelivery は同じ delivery ID） | 約 1 時間（応答の `expires_at`） |
| Phase 0 | 契約・図・コストの設計のみ | token broker の境界設計のみ（発行しない） |

将来の token broker は `repositories` / `repository_ids` と `permissions` を明示的に指定し、Installation に許可された範囲を継承しない。token の値は状態・ログ・review・task に保存しない。Installation の REST quota は Installation ごとに共有され、repository や machine ごとに独立した枠があると仮定しない。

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
  GH->>RX: POST event: X-GitHub-Event, action, X-GitHub-Delivery, X-Hub-Signature-256, raw body
  RX->>RX: Verify HMAC-SHA256(secret, raw body) with timing-safe compare
  alt invalid or missing signature
    RX-->>GH: 4xx, audit only, no state mutation or API call
  else valid signature
    RX->>RX: Check event and top-level action allowlist
    alt unsupported event or action
      RX-->>GH: 2xx, audit only
    else supported event
      RX->>R: Extract installation.id and repository.id, resolve tenant
      alt unknown tenant, missing id, or unauthorized repository
        R-->>RX: quarantine, no token, no state update
        RX-->>GH: 2xx, audit and quarantine
      else authorized scope
        RX->>Q: Durable enqueue keyed by installation_id + X-GitHub-Delivery
        RX-->>GH: 2xx within 10 seconds
        Q->>C: Deduplicate delivery ID and mark affected repo/PR stale
        opt current head or review decision is required
          C->>B: Request token scoped to repo + minimum permissions
          B->>API: POST /app/installations/{installation_id}/access_tokens (JWT)
          API-->>B: Short-lived token (expires after 1 hour)
          B->>API: Fetch current PR, head SHA, review state
          API-->>C: Authoritative current state
        end
        C-->>O: Notify change and schedule work
      end
    end
  end
```

GitHub は受信側が 10 秒以内に 2XX を返すことを推奨する。したがって受信時に署名と installation / repository の許可を確認し、永続 queue に受理した後で応答する。API 取得と state 更新は別 worker で行う。署名不正は 4xx、署名済みでも購読対象外の event / action または許可外 tenant / repo は 2xx で監査・隔離し、token を作らない。後者を再送対象の通信失敗と混同しない。queue に受理できない場合は 2XX を返さず、GitHub が失敗 delivery として記録できるようにする。

## 信頼境界と重複処理

1. **署名検証（raw body が正）**: 受信した **raw body** を parse・変換する前に、`X-Hub-Signature-256` の `sha256=<hex>` を Webhook secret との HMAC-SHA256 で計算し、定数時間比較する（`==` は使わない）。proxy / load balancer が payload や header を書き換えない構成にする。署名なし・不一致・body 改変は拒否し、state 更新も API 呼出しもしない（4xx と監査）。secret は高エントロピーの乱数として安全に保管し、ログ・review・task へ出さない。secret 未設定の Webhook には署名 header が付かないため、署名なしを許可する設定にしない。
   - 根拠: [Validating webhook deliveries](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)
2. **event / action と tenant 境界**: `X-GitHub-Event` と payload の top-level `action` を allowlist で確認してから処理する。署名だけで tenant の許可を決めない。GitHub App のイベントは `installation.id` を取り、`repository.id` を workspace の許可済み repository と照合してから queue に入れる。`repository.full_name` は改名可能な表示情報として扱い、正本キーには使わない。`organization` と `sender` は監査に使うが、`sender` は ghost account になり得るため認可の正本にしない。`installation` / `repository` が欠けた event、対象外 event / action、未知の tenant は監査・隔離し、token 発行も canonical state 更新も行わない。
   - 根拠: [Webhook events and payloads](https://docs.github.com/en/webhooks/webhook-events-and-payloads)、[Best practices](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)
3. **delivery ID による idempotency**: `(installation_id, X-GitHub-Delivery)` を受信・処理の冪等キーとして永続化する。`X-GitHub-Delivery` は配送ごとに一意な GUID で、redelivery は元と同じ ID を持つ。同じ delivery ID の再送では完了済みの結果を再利用し、同じ状態遷移を二重適用しない。受理後に worker が失敗した場合は「既処理」として捨てず、同じ queue item を再試行できる状態（attempt / lease / 失敗理由）にする。受信済み・処理済み・隔離を分けて記録する。delivery ID は payload の署名対象ではないため、同じ body と署名に別の delivery ID を付けた replay はこのキーだけでは防げない。canonical state の head gate、repo / PR 単位の API 取得集約と頻度制限でも重複効果を抑える。
   - 根拠: [Best practices](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)
4. **payload は通知、正本は API**: payload の head SHA / review 状態は変更時点の情報であり、最終判断には使わない。review 判定や head SHA の最終確認は現行 GitHub API と既存 cross-review head gate で行う。token 値、private key、Webhook secret、raw payload の機密項目を task / checkpoint / log / review へ保存しない。

## 欠落・失敗と polling の併用

GitHub は失敗した delivery を自動再送しない。受信側が 10 秒以内に 2XX を返せない、または server が応答できない場合は delivery が失敗として記録される。失敗を検出して手動または GitHub App webhook の delivery 一覧・redeliver API で再送する運用が必要である。receiver 停止中や対象 event が未購読など、delivery の存在自体が分からない場合もあるため、定期的な低頻度 reconciliation poll は残す。[失敗 delivery の扱い](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries)。

例えば PR に新しい commit が push された場合、polling のみなら次の定期取得で新 head を検知する。Webhook 併用なら delivery を受理して対象の cache を無効化し、cross-review 判定前に API で現行 head を確認する。delivery が欠落した場合は reconciliation poll が新 head を検知する。どの経路も必要な API 呼出しを計測し、検知遅延と削減数は `gh-limit-source-inventory` の実測後に比較する。

### event-driven と reconciliation poll の併用図

```mermaid
flowchart LR
  EVENT[GitHub event] --> RX[Webhook receiver<br/>verify signature + allowlist]
  RX -->|valid + allowed| Q[Durable queue<br/>dedupe installation_id + delivery ID]
  RX -->|invalid| REJECT[4xx reject + audit<br/>no token / no state]
  RX -->|unknown tenant or unsupported action| QUAR[2xx audit + quarantine<br/>no token / no state]
  Q --> STALE[Mark affected repo / PR stale<br/>invalidate cache]
  STALE --> NEED{Current head or review state needed?}
  NEED -->|no| UI[monitor / @orch / canonical state]
  NEED -->|yes| GATE{Rate-limit gate<br/>cooldown / x-ratelimit-remaining / reset / Retry-After}
  POLL[Low-frequency reconciliation poll<br/>missing delivery / stale head check] --> GATE
  GATE -->|allowed| TOKEN[Installation token broker<br/>scoped repo + permissions]
  TOKEN --> API[GitHub REST / GraphQL<br/>fetch authoritative state]
  API --> UPDATE[Update canonical state<br/>head SHA / review / label]
  UPDATE --> UI
  API -. response headers / 403, 429 .-> GATE
  GATE -->|primary limit 403/429| WAIT[Record x-ratelimit-reset<br/>suppress API calls, keep cache visible]
  GATE -->|secondary limit| BACKOFF[Wait Retry-After or backoff<br/>suppress API calls]
  WAIT -->|window reset| RESUME[Resume reconciliation poll<br/>and queued webhook API fetches]
  BACKOFF -->|wait elapsed| RESUME
  RESUME --> GATE
```

- **Rate-limit gate を共通にする**: Webhook を契機にした API 取得も reconciliation poll も、同じ Installation / repository 単位の gate を通す。gate は API 応答の header と status（primary limit の `x-ratelimit-remaining` / `x-ratelimit-reset` UTC epoch 秒、403 / 429、secondary limit の `retry-after`）を読み、`remaining: 0` のときは reset まで API 呼出しを抑止する。secondary limit では `retry-after` があればその秒数、なければ少なくとも 1 分待ち、繰り返す場合は指数 backoff にする。抑止された Webhook 起点の取得は捨てずに queue item を保持し、gate 解除後に再試行する（取りこぼしは reconciliation poll が同じ stale 状態を補完する）。rate limit 中も monitor / @orch / task 追跡 / cache 表示は止めない。reset / Retry-After 後に自動再開する。
- **現行との差**: 現行の cross-review cooldown は machine 内で共有する指数 backoff（rate limit は既定 60 秒〜最大 30 分、gh timeout は既定 30 秒〜最大 5 分、`cross-review/gh_api_guard.py`）であり、応答の `Retry-After` や `x-ratelimit-reset` は読まず、machine 間でも共有しない。ヘッダー対応と Installation 単位の machine 間調整は `monitor-rate-control` または後続の high-risk 計画の未実装要件とする。
- **Webhook は API 呼出しを自動で減らさない**: Webhook は通知の受信経路であり、追加の API 取得（current head / review / label）を発生させ得る。Installation token の REST quota は Installation 単位なので、repo や machine ごとに独立した枠があると仮定しない。[REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)。

| ケース | 次の処理 | API 使用 |
| --- | --- | --- |
| 正常な event、payload だけで対象特定可能 | 対象 repo / PR の cache を無効化し、必要な現在状態だけ取得 | 必要時のみ |
| GitHub による redelivery | 同じ delivery ID の処理結果を再利用し、状態遷移を再実行しない | 原則なし |
| 別 ID を付けた同一 body の replay | head gate と repo / PR 単位の取得集約・頻度制限で重複効果を抑える | 上限内で必要時のみ |
| 署名失敗 | 4xx で拒否・監査。token を作らない | なし |
| 許可外 tenant / repo・未対応 event / action | 2xx で監査・隔離。token を作らない | なし |
| queue 処理失敗 | 同一 item を再試行し、失敗理由と遅延を監視 | 必要時のみ |
| delivery 欠落・receiver 停止 | 定期 reconciliation poll で head / review 差分を補完 | 既存 cooldown と request budget 内 |
| primary / secondary rate limit | reset 時刻または `Retry-After` まで API 呼出しを抑止し、cache 表示は継続 | 抑止中 0 |

## 費用対効果評価への input

`gh-limit-source-inventory` が現行 PAT 運用の baseline を実測し、その結果と本設計の Webhook 見積り・導入後計測値を `github-app-cost-effectiveness` が判断表へ渡す。Webhook delivery 数と GitHub API request 数、token 発行・broker の運用、receiver / queue の運用費を混ぜず、別列で比較する。Phase 0 では Webhook を実装しないため、Webhook 側の数値は「見積り」と明記し、導入後に同じ観測窓で実測して置き換える。測定値がない段階で削減率や Go 判定を断定しない。

| 入力 | 定義 / 測り方 | Phase 0 での入手方法 | 比較での使い方 |
| --- | --- | --- | --- |
| 現行 polling baseline | machine / process / repo / operation 別の送信 request 数、成功・失敗・timeout・cooldown 抑止・cache hit、review 到達遅延 | `gh-limit-source-inventory` が実測 | Webhook なしの現行コスト。同じ repo・稼働時間・PR 数帯で比較する |
| Webhook delivery 量 | event / action 別の受信 delivery 数、payload サイズ、署名失敗・隔離・重複数 | 導入後計測（Phase 0 は見積り） | 受信・検証・queue・監視の負荷と可用性コスト |
| Webhook 起点 API 呼出し | 受理した event のうち current head / review / label を API で取得した件数、API request 数、取得しなかった件数 | 導入後計測（Phase 0 は見積り） | 「Webhook で poll がどこまで置き換わったか」と、追加 API 呼出しの相殺 |
| token broker | token 発行回数、再利用期間（1 時間以内）、対象 repository / permissions の数、失敗・失効・再発行数 | 設計から見積り（導入後に計測） | token 運用・secret 管理・権限最小化のコストと risk |
| reconciliation poll | 低頻度 poll の回数、検知した欠落・stale head 数、検知遅延 | 導入後計測（Phase 0 は見積り） | Webhook 単独にしない場合の残余 polling コスト |
| 失敗・再送 | delivery 失敗数、手動 / API redelivery 数、検知から再送までの時間、queue 滞留・再試行数 | 導入後計測（Phase 0 は見積り） | 自動再送がないことによる運用負荷と検知遅延 |
| rate limit 影響 | primary / secondary の発生数、`x-ratelimit-reset` / `Retry-After` 待ち時間、抑止した API 呼出し数、reset 後の再開遅延 | 現行は `gh-limit-source-inventory`、Webhook 併用後は導入後計測 | 併用時の API 予算と stop / resume 契約の妥当性 |
| 固定・継続費用 | receiver / queue / dedupe store の運用、secret 保管・ローテーション、監視・障害対応、実装工数、教育 | 設計から見積り | 初期費用・継続費用・撤退条件の比較 |
| 拡張性 | repo 数・開発者数・Installation 数・所属 tenant 数を増やしたときの request / delivery / 運用の増分 | 設計から見積り | 固定上限を仮定せず段階導入を判断する |

**比較の式（同じ観測窓）:**

- API 削減量 = 現行 polling の API request 数 −（Webhook 起点 API request 数 + reconciliation poll の API request 数）
- 総コスト比較 = API request 数だけでなく、delivery 処理数 × receiver / queue の単価、token broker・secret 管理・監視の運用費、実装費、失敗時の復旧費を含める
- 判定は [decision record](decision-record.md) の Request budget・Identity・Security・Rollback の gate と、[verification matrix](verification-matrix.md) の AC-07 に渡す

**仮の計算例（実測値ではない）:** 同じ観測窓で現行 polling が 1,000 API requests、Webhook 併用で Webhook 起点の必要時取得が 300、reconciliation poll が 100 の場合、削減量は `1,000 − (300 + 100) = 600`。Webhook 起点の取得が 800 に増えれば `1,000 − (800 + 100) = 100`、900 に増えれば `1,000 − (900 + 100) = 0`、それ以上なら負になり、Webhook を入れただけでは API request は減らない。この数値は計算例であり、実測ではない。

## Phase 0 の確認項目と後続判断

- 署名なし・改変 body・`sha256=` 不一致を拒否し、未知 installation / repo・未対応 action は隔離する設計テストがある。
- 同一 delivery ID の再送（`X-GitHub-Delivery` が同じ）、別 ID での同一 body replay、enqueue 後の tenant 解決失敗、queue 障害後の再試行、古い head の event を後から受けた場合に、現行 head の review を上書きしない設計テストがある。
- Webhook 単独、polling 単独、併用の request 数・遅延・運用費用を `gh-limit-source-inventory` の測定値で比較する。測定値がない段階で削減率を断定しない。
- `rate limit reset` / `Retry-After` 中の API 抑止と cache 表示継続、reset 後の自動再開を設計テストの観点にする。
- 導入を選ぶ場合は receiver 公開、secret 管理、token broker、権限・repository の最小化、quota 共有、障害復旧を別の high-risk 計画で承認する。見送り時は既存 polling / cache / cooldown の改善を続ける。

この設計の evidence は [verification matrix](verification-matrix.md) の AC-05（tenant 境界）、AC-07（費用対効果）、AC-08（docs cross-review）に対応する。実装テストと測定値は未取得であり、この文書だけで Go 判定はしない。[decision record](decision-record.md) の Identity・Security・Request budget gate に引き継ぐ。

## 設計 cross-review への質問

1. 複数 machine で同じ Installation / repository の event を処理する場合、delivery dedupe と lease をどこに永続化すべきか。
2. current head を取り違えずに webhook から cross-review を起動する最小イベント集合は何か。
3. receiver と reconciliation poll のどちらが停止した場合でも、欠落を検出する監視指標と復旧手順は十分か。
