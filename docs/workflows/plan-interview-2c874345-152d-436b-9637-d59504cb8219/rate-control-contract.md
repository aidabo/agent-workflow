# monitor / @orch の GitHub rate-limit 停止・再開契約

2026-12-28 の Phase 0 設計。これは **表示・制御の実装契約** であり、共有 gate、応答 header の取得、分散 lease は未実装。GitHub App の作成、認証切替、production の停止・再開操作はこの task に含めない。利用者による「t01 machine は現在停止中」という申告と、以前から記録された「cw110 を人が手動停止」は別の出来事として記録する。どちらも t01 の live 設定は確認できていない。

## Verification ID

| ID | 確認内容 | evidence |
|---|---|---|
| GH-RATE-01 | gateとtask lifecycleを分け、停止理由・scope・cache・再試行・復旧担当を表示し、手動停止を自動解除しない | 本資料の「正本となる状態と表示」「応答からの待機期限と再開」「検証と後続実装の境界」。Phase 0では設計cross-reviewのみ |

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

GitHub の **rate-limit gate**、**権限 block**、**手動停止**、**task lifecycle** を別のレコードにする。[GitHub の認証別 quota 仕様](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) に合わせ、rate-limit gate の key は PAT/ユーザー access token なら `GitHub host + 認証 user + rate-limit resource`、Installation token なら `GitHub host + installation_id + rate-limit resource` とする。token の値や hash で分けず、認証主体はその request に実際に使われる環境変数・`gh` 設定の優先順位を反映した account（`gh auth status` 等で照合）と検証済み設定から解決し、不明なら送信せず `identity_unknown` と表示する。repo と operation は監査・表示の属性であり、この **quota gate の抑止範囲を狭めない**。同じ主体を使う machine は同じ gate を参照する。Installation/repository の budget と cache は同じ主体・対象 repo で共有し、より広い主体/resource gate があれば優先する。権限 403/404 は `認証主体 + repo + operation` 単位の permission block に記録し、他 repo・operation は継続する。401 など認証主体全体の失敗だけを主体全体の `blocked` にする。tenant の task/review/secret 状態は共有しない。複数 machine を跨ぐ実装では共有 store と atomic lease が必要で、現行 `CR_STATE_DIR` だけでは満たせない。

手動停止は `manual_pause(scope=machine/process/repo/task, actor, reason, paused_at, resume_policy)` の独立レコードにする。task の `paused` はその task 自体の lifecycle、task を持たない cron/watch の停止は machine/process/repo を scope にする。送信許可の条件は **該当する手動停止なし、permission block なし、credential 認証 block なし、かつ rate-limit gate が `open`（または正当な `probing` lease 保持者）**。広い scope の停止を狭い scope の再開操作で解除しない。共有 store に接続できないときは GitHub 送信を止め、ローカル cache・task 追跡を続け、`gate_store_unavailable` と表示する。

| 属性 | 値・意味 | monitor と `@orch status` / `@orch task` の表示 |
|---|---|---|
| `gate_state` | `open / cooldown / probing / blocked` | `GitHub: 稼働 / 自動待機 / 1件確認中 / credential復旧待ち`。task の `state` や permission block と混同しない |
| `reason` | gate は `primary_rate_limit / secondary_rate_limit / request_timeout / auth_failure / unknown`、別レコードに `permission_denied / manual_pause / gate_store_unavailable / identity_unknown` | 「何が止まったか」と理由を一行で表示。単なる 403 だけで rate limit と断定しない |
| `scope` | quota gate は認証主体と rate resource、permission block は認証主体+repo+operation。repo/operation は gate event の表示属性 | 対象を `repo: operation` で表示。認証主体 ID は必要な範囲だけ表示し secret は伏せる |
| `retry_at` | UTC の絶対時刻、または `unknown` | JST など UI の時刻と残り秒を併記。期限不明なら「時刻未取得・安全な backoff 中」と表示 |
| `cache` | snapshot の取得時刻、age、source、欠損 repo | `cache: 何分前 / 取得なし`。stale data を現行 PR head の証拠として review/label 更新しない |
| `recovery` | `auto_after_reset / auto_after_retry_after / bounded_backoff / human` | 次の実行者を `bot / 人` と明示し、具体的な操作を表示 |
| `last_event` | 検出・抑止・probe・再開・手動操作の時刻と結果 | monitor 詳細と `@orch task` で確認可能にする |

表示例: `GitHub 自動待機 · primary_rate_limit · aidabo/agent-workflow: PR一覧GET · cache 4分前 · 10:07 JST再試行 · 次=botが1件probe→成功なら再開`。手動停止なら `手動停止 · t01/cw110 · 次=人が停止理由と再開可否を確認` と表示し、API cooldown の `retry_at` を作らない。権限 block なら `権限不足 · repo: label更新のみ停止 · 他repo継続 · 次=人が権限を確認`。cache がない場合は「取得なし」と表示し、空の PR 一覧や残量0と誤表示しない。

task の lifecycle は以下を維持する。rate limit による GitHub 部分の自動待機だけなら task は `continue` のままで、`next_action` には再試行後の作業を残す。`paused` は人が明示した一時停止、`blocked` は認証・権限・情報不足など自動再開できない停止、`cancelled` と `done` は終端。手動停止を rate limit 解消で自動的に覆さない。task が `paused/blocked/cancelled/done` なら gate が開いても、その task の GitHub 操作を勝手に再開しない。

## 応答からの待機期限と再開

[GitHub の REST rate-limit 仕様](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) と [REST の運用推奨](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api) を基準にする。GitHub は primary / secondary 制限に 403 または 429 を返し得る。`x-ratelimit-remaining: 0` なら `x-ratelimit-reset` の UTC epoch 秒まで送信しない。secondary 制限で `Retry-After` があればその秒数を待ち、なければ `remaining=0` の reset、どちらもなければ少なくとも60秒待つ。繰り返す場合は bounded exponential backoff と試行上限を使う。両方の期限があるときは遅い方を採用し、時計誤差の安全余裕を加える。`x-ratelimit-*` は変動し得るため残量の厳密な連番に依存しない。

**429 は rate-limit 系として** header がなくても `secondary_rate_limit / unknown` の cooldown に入れ、少なくとも60秒と上限付き backoff を使う。**403 は** `remaining=0`、`Retry-After`、GitHub の rate-limit error 等の積極的証拠がある場合だけ rate-limit cooldown とし、証拠がない 403/404 はその repo/operation の permission block にして無限 retry しない。401 など認証主体全体の失敗だけを credential 全体の `blocked` にする。timeout は別の一時失敗として bounded backoff を適用する。reset/header が欠ける・不正な場合は `unknown` と記録し、上記の安全な待機と上限付き再試行を使う。response header・status は秘匿値を除いて記録し、本文や Authorization を log に残さない。

```mermaid
stateDiagram-v2
    [*] --> open
    open --> cooldown: 制限/timeoutを検出
    open --> blocked: credential認証失敗
    cooldown --> cooldown: 新しい待機期限ならmax(retry_at)
    cooldown --> probing: retry_at到来・共有lease取得
    probing --> open: 1件成功・lease検証
    probing --> cooldown: 再制限/timeout・期限更新
    probing --> cooldown: lease失効・世代更新
    probing --> blocked: credential認証失敗/上限超過
    blocked --> cooldown: 人が修正・明示再試行・期限が残る
    blocked --> probing: 人が修正・明示再試行・期限切れ・lease取得
```

待機中もローカル state の heartbeat、plan/task 進行表示、monitor 画面描画、cache 読取は続ける。送信を止めるのは同じ scope の PR 一覧/詳細取得、review に必要な取得、comment/label 同期などの GitHub 操作だけ。個々の repo/operation は pending のまま保持し、期限到来時は共有 lease の勝者が **1件だけ** probe する。成功を確認したら gate を開き、同じ PR/head の重複送信を idempotency key で防いで順次再開する。失敗時は deadline を延ばし、他 worker は再送しない。lease 保持者が落ちたら期限と世代を確認して `cooldown` に戻し、送信済みか不明な write は GitHub の現状態を照合してから再試行する。GitHub への複数同時 probe や cache だけを根拠にした review を許さない。

## 手動復旧と監査

- 手動停止は独立レコードを、task 自体の `paused` は lifecycle を、停止した人が目的・対象・理由を記録して再開可否を確認するまで維持する。t01/cw110 の手動停止も独立レコードで表し、machine 停止中の時間を API request 0 と数えない。
- credential `blocked` と repo/operation permission block は、権限修正・credential 更新・設定修正を確認した後、権限を持つ人が**対象 scope の明示再試行**を指示する。まだ有効な reset/`Retry-After` 期限は消さず、期限前なら `cooldown` へ移り送信しない。`cancelled/done` task は復旧操作の対象外。
- gate 更新は `scope + generation` で比較交換し、同時 rate-limit 報告では期限を短縮せず `max(retry_at)` を保持する。probe の lease には期限と fencing token を付け、古い worker の成功で新しい cooldown を解除しない。複数回の同じ event と手動再試行は同じ idempotency key で一回の状態遷移にする。
- 監査は `event_id, UTC時刻, machine, actor, credential/Installation識別子, repo, operation, status分類, reason, header有無, retry_at, gate世代, lease保持者, cache取得時刻, outcome` を保存する。token、secret、Authorization、query、本文、PR本文は保存しない。抑止 request と実送信 request は別計数する。

## 検証と後続実装の境界

| ケース | 期待する gate / task / 表示・副作用 |
|---|---|
| primary 403/429 + remaining=0 + reset | `cooldown`、reset 後に1 probe。task `continue` と cache 表示は継続 |
| secondary 403/429 + Retry-After、または header のない 429 | 指定秒数、または少なくとも60秒と backoff。期限不明は明示。早期再送なし |
| rate-limit の証拠がない 403/404 | 対象 repo/operation だけ permission block。他 repo/operation は継続 |
| 同時 machine で別期限を検出 | 共有 gate の期限は最大値。1 probe だけ送信し古い成功で解除しない |
| timeout と repo A の単なる権限403 | 前者は別 reason の bounded backoff、後者は repo A/operation の permission block。repo B は継続 |
| cache あり / なし | 前者は age を示して表示継続、後者は「取得なし」。どちらも stale head で review/label 更新しない |
| 手動停止と API cooldown が重なる | task `paused` を優先し、自動期限到来でも手動停止の対象を再開しない |
| task を持たない watch の手動停止中に gate が開く | machine/process/repo の手動停止が残り、watch は再開しない |
| lease 保持者が送信前・送信後に落ちる | `probing → cooldown` とし、送信済みか不明な write は照合後に再試行 |
| `retry_at` 前の手動再試行 | `blocked → cooldown` とし、既存の期限まで GitHub へ送信しない |
| 共有 store 障害 | GitHub 送信だけ停止し、`gate_store_unavailable` と cache age を表示。復旧後に期限と lease を再検証 |
| reset epoch が過去/極端に未来、machine 間の時計差 | 過去時刻で一斉再送せず安全余裕と bounded backoff を適用。異常値は表示と監査へ記録し、極端に未来なら人の確認待ち |
| 再起動・重複 event・lease 失効 | `retry_at` と pending operation が残り、重複送信・無限 retry・lost wakeup がない |

Phase 0 はこの契約を docs と fixture でレビューする。実装は (1) 同一 machine の guard で header と `retry_at` を取得・表示、(2) guard 外の `gh` を統合、(3) machine 間の共有 store/lease、の順に検証する。各段階で送信数・早期再送・review 到達遅延を前後比較し、早期再送や手動停止の誤解除があれば撤退する。(3) が未完成の間は machine 間で共有できていると表示しない。上表の競合・再起動・時計ずれを fixture にしてテストする。後続の GitHub App token broker はこの制御契約を再利用し、App 認証の Go 判断を先取りしない。

## 設計 cross-review で求める提案

誤りは `## 指摘`、任意の改善案は `## 提案` に分ける。特に gate の scope、header が欠けた場合の待機、probe の lease、手動停止との優先順位、monitor 表示の情報量、共有 store 導入の最小段階について、代案と手間の目安を求める。
