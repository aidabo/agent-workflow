# monitor / @orch の GitHub rate-limit 停止・再開契約

2026-12-28 の Phase 0 設計。これは **表示・制御の実装契約** であり、共有 gate、応答 header の取得、分散 lease は未実装。GitHub App の作成、認証切替、production の停止・再開操作はこの task に含めない。t01 machine は利用者の申告では現在停止中で、cw110 の従前の手動停止とは別の事実として扱う。t01 の live 設定は未確認。

## 現行経路と不足

| 経路 | 確認した動作 | 契約との差 |
|---|---|---|
| `cross-review/gh_api_guard.py:61-166` | 同じ machine の `CR_STATE_DIR` に lock と `gh-rate-limit.json` を置く。stderr/stdout の語句で rate limit を検出し、60～1800秒の指数 backoff。timeout は別に30～300秒。cooldown 中は `run_gh` を送信前に拒否する | HTTP status/header、`Retry-After`、`x-ratelimit-reset` を読まない。別 machine・別認証主体を共有しない。直接 `gh` は通らない |
| `cross-review/watch.sh:19-46` | cooldown 中は PR 一覧巡回を抑止し、理由と残り秒を log に出す | repo/operation、絶対再試行時刻、cache 鮮度はこの log にない |
| `cross-review/status.py:657-729` | GitHub 取得失敗・cooldown 中も repo 別 PR cache で表示し、cache の最古 age と欠損 repo を表示する | machine 間の gate、対象 operation、再開条件は表示されない。cache は review 実行の正本にはしない |
| `agent-notify/status.py:59-99,714-779,827-849,1241-1342` | monitor 間で PR 一覧 snapshot と poll lock を共有。`gh api rate_limit` 表示は process ごとに300秒 cache。workflow sweep も各 process で起動 | quota 表示は guard 外。snapshot は PR 一覧だけで、全 GitHub 操作の共有 gate ではない |
| `src/agent_workflow/status.py:746,1935`、`bin/agent-pr-create` | task / docs PR 確認や PR 作成に GitHub 呼出しがある | guard 内外が混在。GitHub 呼出し失敗を task lifecycle の手動停止と同一視しない |

現行実装の `retry_after` は **ローカルに計算した待機終了時刻**で、GitHub の `Retry-After` header 値ではない。以下の header による待機は後続実装の要求である。対象 API 一覧と t07 の実設定は [API 発生源棚卸し](api-request-inventory.md) を参照する。

## 正本となる状態と表示

GitHub gate と task lifecycle を別のレコードにする。gate の key は `credential/Installation 識別子 + rate-limit resource` を基本とし、repo と operation を監査・表示に残す。PAT を共有する machine は同じ credential scope の gate を参照する。Installation / repository 単位の budget と cache は同じ scope 内で共有し、より広い credential/resource gate があれば優先する。tenant の task/review/secret 状態は共有しない。credential の**値**や token は保存せず、不透明な識別子だけを記録する。複数 machine を跨ぐ実装では共有 store と atomic lease が必要で、現行 `CR_STATE_DIR` だけでは満たせない。

| 属性 | 値・意味 | monitor と `@orch status` / `@orch task` の表示 |
|---|---|---|
| `gate_state` | `open / cooldown / probing / blocked` | `GitHub: 稼働 / 自動待機 / 1件確認中 / 人の復旧待ち`。task の `state` と混同しない |
| `reason` | `primary_rate_limit / secondary_rate_limit / request_timeout / auth_or_permission / manual_pause / unknown` | 「何が止まったか」と理由を一行で表示。単なる 403 だけで rate limit と断定しない |
| `scope` | credential または Installation ID、rate resource、repo、operation | 対象を `repo: operation` で表示。credential ID は必要な範囲だけ表示し secret は伏せる |
| `retry_at` | UTC の絶対時刻、または `unknown` | JST など UI の時刻と残り秒を併記。期限不明なら「時刻未取得・安全な backoff 中」と表示 |
| `cache` | snapshot の取得時刻、age、source、欠損 repo | `cache: 何分前 / 取得なし`。stale data を現行 PR head の証拠として review/label 更新しない |
| `recovery` | `auto_after_reset / auto_after_retry_after / bounded_backoff / human` | 次の実行者を `bot / 人` と明示し、具体的な操作を表示 |
| `last_event` | 検出・抑止・probe・再開・手動操作の時刻と結果 | monitor 詳細と `@orch task` で確認可能にする |

表示例: `GitHub 自動待機 · primary_rate_limit · aidabo/agent-workflow: PR一覧GET · cache 4分前 · 10:07 JST再試行 · 次=botが1件probe→成功なら再開`。手動停止なら `手動停止 · t01/cw110 · 次=人が停止理由と再開可否を確認` と表示し、API cooldown の `retry_at` を作らない。cache がない場合は「取得なし」と表示し、空の PR 一覧や残量0と誤表示しない。

task の lifecycle は以下を維持する。rate limit による GitHub 部分の自動待機だけなら task は `continue` のままで、`next_action` には再試行後の作業を残す。`paused` は人が明示した一時停止、`blocked` は認証・権限・情報不足など自動再開できない停止、`cancelled` と `done` は終端。手動停止を rate limit 解消で自動的に覆さない。task が `paused/blocked/cancelled/done` なら gate が開いても、その task の GitHub 操作を勝手に再開しない。

## 応答からの待機期限と再開

[GitHub の REST rate-limit 仕様](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) と [REST の運用推奨](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api) を基準にする。GitHub は primary / secondary 制限に 403 または 429 を返し得る。`x-ratelimit-remaining: 0` なら `x-ratelimit-reset` の UTC epoch 秒まで送信しない。secondary 制限で `Retry-After` があればその秒数を待ち、なければ `remaining=0` の reset、どちらもなければ少なくとも60秒待つ。繰り返す場合は bounded exponential backoff と試行上限を使う。両方の期限があるときは遅い方を採用し、時計誤差の安全余裕を加える。`x-ratelimit-*` は変動し得るため残量の厳密な連番に依存しない。

403/429 のうち rate limit と判定できない応答は `auth_or_permission` 等として `blocked` にし、無限 retry しない。timeout は別の一時失敗として bounded backoff を適用する。reset/header が欠ける・不正な場合は `unknown` と記録し、上記の安全な待機と上限付き再試行を使う。response header・status は秘匿値を除いて記録し、本文や Authorization を log に残さない。

```mermaid
stateDiagram-v2
    [*] --> open
    open --> cooldown: 制限/timeoutを検出
    open --> blocked: 認証・権限など自動復旧不能
    cooldown --> cooldown: 新しい待機期限ならmax(retry_at)
    cooldown --> probing: retry_at到来・共有lease取得
    probing --> open: 1件成功・lease検証
    probing --> cooldown: 再制限/timeout・期限更新
    probing --> blocked: 認証・権限/上限超過
    blocked --> probing: 人が原因修正を確認・明示再試行
```

待機中もローカル state の heartbeat、plan/task 進行表示、monitor 画面描画、cache 読取は続ける。送信を止めるのは同じ scope の PR 一覧/詳細取得、review に必要な取得、comment/label 同期などの GitHub 操作だけ。個々の repo/operation は pending のまま保持し、期限到来時は共有 lease の勝者が **1件だけ** probe する。成功を確認したら gate を開き、同じ PR/head の重複送信を idempotency key で防いで順次再開する。失敗時は deadline を延ばし、他 worker は再送しない。GitHub への複数同時 probe や cache だけを根拠にした review を許さない。

## 手動復旧と監査

- 手動の `paused` は停止した人が目的・対象・理由を記録し、再開可否を確認するまで維持する。t01/cw110 の手動停止も同じ扱いとし、machine 停止中の時間を API request 0 と数えない。
- `blocked` は権限修正・credential 更新・設定修正を確認した後、権限を持つ人が対象 scope の **明示再試行**を指示する。まだ有効な reset/`Retry-After` 期限は消さない。`cancelled/done` task は復旧操作の対象外。
- gate 更新は `scope + generation` で比較交換し、同時 rate-limit 報告では期限を短縮せず `max(retry_at)` を保持する。probe の lease には期限と fencing token を付け、古い worker の成功で新しい cooldown を解除しない。複数回の同じ event と手動再試行は同じ idempotency key で一回の状態遷移にする。
- 監査は `event_id, UTC時刻, machine, actor, credential/Installation識別子, repo, operation, status分類, reason, header有無, retry_at, gate世代, lease保持者, cache取得時刻, outcome` を保存する。token、secret、Authorization、query、本文、PR本文は保存しない。抑止 request と実送信 request は別計数する。

## 検証と後続実装の境界

| ケース | 期待する gate / task / 表示・副作用 |
|---|---|
| primary 403/429 + remaining=0 + reset | `cooldown`、reset 後に1 probe。task `continue` と cache 表示は継続 |
| secondary 403/429 + Retry-After、または header 欠落 | 指定秒数、または少なくとも60秒と backoff。期限不明は明示。早期再送なし |
| 同時 machine で別期限を検出 | 共有 gate の期限は最大値。1 probe だけ送信し古い成功で解除しない |
| timeout と単なる権限403 | 前者は別 reason の bounded backoff、後者は人の修正待ち `blocked` |
| cache あり / なし | 前者は age を示して表示継続、後者は「取得なし」。どちらも stale head で review/label 更新しない |
| 手動停止と API cooldown が重なる | task `paused` を優先し、自動期限到来でも手動停止の対象を再開しない |
| 再起動・重複 event・lease 失効 | `retry_at` と pending operation が残り、重複送信・無限 retry・lost wakeup がない |

Phase 0 はこの契約を docs と fixture でレビューする。実装段階ではまず全 GitHub 呼出し元を共有 gate に通し、header を構造化して取得し、分散 store/lease と cache 表示を追加してから、上表の競合・再起動・時計ずれをテストする。後続の GitHub App token broker はこの制御契約を再利用し、App 認証の Go 判断を先取りしない。

## 設計 cross-review で求める提案

誤りは `## 指摘`、任意の改善案は `## 提案` に分ける。特に gate の scope、header が欠けた場合の待機、probe の lease、手動停止との優先順位、monitor 表示の情報量、共有 store 導入の最小段階について、代案と手間の目安を求める。
