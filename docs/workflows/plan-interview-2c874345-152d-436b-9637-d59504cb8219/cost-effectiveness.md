# GitHub App の費用対効果: Phase 0 判断表

状態: **判断保留（Phase 0 の実測・削減実験が未完了）**。2026-12-28 時点で t01 と他 machine の実設定、24時間以上の経路別 HTTP 件数、変更前後の検知遅延、App の実運用費が未取得である。[API 発生源の棚卸し](api-request-inventory.md) の試算を実測として使わない。本資料は Phase 0 の判断枠組みと同一基準の比較表であり、導入・見送り・段階導入の結論はまだ出さない。Phase 0 では App 作成、Installation、private key / Webhook secret の発行、認証切替、本番変更を行わない。

入力の正本: 計測列と削減試算は [api-request-inventory.md](api-request-inventory.md)、停止・再開は [rate-control-contract.md](rate-control-contract.md)、Webhook / Installation token は [webhook-theory.md](webhook-theory.md)、tenant・review lease・quota 境界は [tenant-review-boundaries.md](tenant-review-boundaries.md)、gate は [decision-record.md](decision-record.md)。AC-07 の [verification matrix](verification-matrix.md) 行は本資料を evidence として更新済み。

次の一手は、G0 前必須の通常時・review中の遅延上限、最大検知確認遅延、`review_events_missed` 上限、marker到達期限、unarrived/incomplete上限、source coverage最低値と観測窓除外条件、request budget余裕率を人が記入し、その後PATのまま24時間以上計測すること。

## 判断の順序（現在地と次の一手）

1. **G0 gateを先に確定する**: 通常時・review中の遅延上限、検知確認期限、missed上限、marker到達期限、unarrived/incomplete上限、source coverage最低値と観測窓除外条件、budget余裕率を記入する。未記入なら実測を開始しない。
2. **測る（AC-01/02）**: 全 machine・全経路の24時間以上（稼働分）の実測と、PAT のままの削減実験を同じ観測窓で行う。ここが未完了なら、以下の表は意思決定に使わない（現時点の判定は「判断保留」）。
3. **PAT のまま削減できるかを先に試す**: monitor 間隔、共有 snapshot TTL、重複 GET の削減を一つずつ試し、送信数と review 検知遅延を比較する。予算・品質を満たすなら**見送り（PAT 維持＋削減）**を採る。machine 間の共有 cooldown は設定実験と同列にせず、全呼出し元の計測後に共有 store・atomic lease の設計 gate（[rate-control-contract.md](rate-control-contract.md)）を通す実装候補として別に扱う。
4. **不足する場合だけ App token を段階導入**: token broker、shared quota/cache/cooldown、tenant 境界、rollback を満たした限定 repo から始める。Webhook なしでも polling は残るため、App 化そのものを削減効果と数えない。
5. **Webhook は必要時だけ併用**: event 起点で polling の一部を置き換えられるかを、delivery・必要時 API 取得・reconciliation poll・receiver 運用を含めて実測する。delivery は API quota と別で数える。

## 共通の比較基準

比較の単位は `認証主体 × rate-limit resource × UTC hour` とし、repo、machine、process、operation、open PR 数帯、review target head を内訳として保持する。各 machine で同じ24時間以上の観測窓を取り、稼働分数、repo 数、open PR 数帯、`review_events_actual` を揃える。review target の actual/detected/missed、検知遅延、marker comment 到達遅延の定義は [API 発生源の棚卸し](api-request-inventory.md) を正本とし、ここでは再定義しない。検知遅延は照合済み `(event_key, machine, process)` ごとの値から process 別 p50/p95 と標本数を記録する。手動停止した t01/cw110 は稼働中の分母へ入れず、未観測を 0 件としない。`gh_calls` と `sent_http`、Webhook delivery と API request、一次枠と二次制限を混ぜない。計測 schema は [API 発生源の棚卸し](api-request-inventory.md) を正本とする。

| 入力 | 記録方法 | 未取得時の扱い |
|---|---|---|
| 現行 PAT の要求量 | 主体・resource・時刻別 `sent_http`、成功、失敗、cooldown 抑止、retry、ページ数、稼働時間 | Request budget の Go 判定を保留 |
| 削減実験 | watch/monitor 間隔、cache、重複 GET の変更を一つずつ適用し、同じ負荷帯の送信数と review 検知遅延を比較 | 削減率を「試算」と表示し、実測効果に算入しない |
| App の容量 | 対象 Installation、repo、必要な権限、rate-limit resource と予想 request 分布 | App なら足りると推定しない。公式仕様と対象組織の条件を導入計画時に再確認 |
| 運用費 | 初期実装・監査・secret 保管・鍵更新・障害復旧・receiver/queue・跨 machine 共有 store の担当時間と月次費用 | 金額を空欄にし、安価と判定しない |
| 品質と安全 | 検知遅延、review 到達率、手動停止維持、権限失効、tenant 分離、rollback 所要時間 | 削減数だけで採用しない |

**表記の区別:** `実測` は観測窓の記録、`試算` は設定値からの理論値（例: 1分ごとの一覧取得）、`見積り` は設計工数・運用負荷の概算、`未取得` は空欄とする。未取得を 0 や安価として扱わない。

**比較の式（同じ観測窓）:**

- 分子の `sent_http` は対象範囲の fact 行を合計する。分母は `(machine, process, UTC hour)` の一意キー別表の `observed_running_minutes` を、fact 行と `(machine, process, UTC hour)` で結合して求める。repo・operation 行ごとに分母を重複加算しない。結合する稼働分キーが存在しない（未取得）区間だけを分割比較から外す（fact 行に稼働分の列がないことは欠損ではない）。
- machine/process 別の延べ稼働時間 = `Σ unique(machine, process, UTC hour).observed_running_minutes ÷ 60`（時間）。認証主体×rate-limit resource の実時間は、棚卸しの process interval 表に記録された running 区間を UTC hour ごとに切り詰めて和集合を取る（同時刻の重複は1回）。区間の境界は `[start, end)`。正確な interval がない場合や resource が未対応の場合は実時間率を算出せず、延べ分母と UTC hour ごとの `sent_http` 合計（平均・ピーク）だけを比較する。
- 送信率（request/時） = `sent_http 合計 ÷ 採用した分母（延べ稼働時間または実時間）`
- 記入例（架空値）: 同じUTC hourに process A が `10:00Z–10:40Z`、B が `10:20Z–11:00Z` 稼働した場合、延べは `40 + 40 = 80分`、実時間の和集合は `10:00Z–11:00Z = 60分`。境界をまたぐ区間は hour bucket ごとに切り分けて和集合を取る。2 process が各600 `sent_http` を送った場合、合計1,200を実時間1時間で割った主体×resource の送信率は **1,200 request/時**。延べ2時間で割ったり各 process の数を平均したりしない。正確な区間表がない場合は実時間率を算出しない。
- 削減率 = `(baseline 送信率 - 案の送信率) / baseline 送信率`（baseline が 0 または未取得、または両辺の分母の定義・単位が違う場合は算出しない）
- review target head の計測定義は [API 発生源の棚卸し](api-request-inventory.md) を正本とする。負荷帯は `review_events_actual`、品質は `review_events_missed` / late / `review_events_unarrived` / `review_events_incomplete`、machine/process 別 `review_detection_lag_s` の p50/p95、および `review_first_arrival_lag_s` / `review_all_arrived_lag_s` で比較する。
- API 削減量（Webhook 併用時） = 現行 polling の API request 数 −（Webhook 起点の必要時 API request 数 + reconciliation poll の API request 数）
- 品質は review target 検知遅延の p50/p95、検知 missed/late、marker comment unarrived/incomplete、失敗率、手動停止の維持で別に比較する。

## 選択肢の判断表（同一基準）

「見送り」は **App に移行せず PAT を維持する案**（削減なしの baseline と、PAT のまま request 削減・cache/cooldown 改善を行う案の両方を含む）。表では両者を別行に分ける。「段階導入」は限定 repo から App token（必要なら Webhook）へ広げる案を指す。一括導入は比較用の参考行で、採用候補は段階導入とする。

| 案 | 効果（request budget・品質） | 初期実装コスト（概算） | 継続運用コスト（概算） | secret 管理 | 権限最小化 | quota 共有・拡張性 | 主な risk | 採用条件・撤退条件 |
|---|---|---|---|---|---|---|---|---|
| 見送り: PAT 維持（削減なし baseline） | 削減なし。現行 `sent_http` と検知遅延が baseline。t07 の一覧のみの試算は 10 repo・watch 60秒・monitor 30秒で 1,800 request/時（実測ではない） | 0 人日（既存運用） | 既存運用 + rate-limit 対応・手動停止の調査工数。月次額は未取得 | 共有 PAT の保管・権限・ローテーション責任を棚卸し。新しい鍵は増やさない | PAT user の既存 repo 権限全体。repo/operation 単位に絞れない | PAT 主体の枠を全 repo・利用者で共有。machine 間の共有 gate は未実装 | PAT 漏洩時の影響範囲が広い。枠超過・手動停止・復旧負荷が残る | 実測で予算・品質を満たすなら採用。枠超過や検知遅延・復旧負荷が許容外なら再評価 |
| 見送り: PAT 維持 + request 削減 + cooldown/cache | 削減候補を個別に実測。棚卸しの試算では watch 120秒 + monitor 60秒で 1,800 → 900 request/時（50.0%減、理論値）。品質は遅延で判定 | 設定実験 0.1〜0.5 人日/種、TTL 独立化 0.5〜1 人日、最小の共有 gate 実装 1〜3 人日（lease/fencingや複数tenant対応を含まない概算） | 設定監視 0.1〜0.5 人日/月 + 共有 gate を実装した場合の保守（概算）。インフラ実費は未取得 | PAT のまま。追加 secret なし。既存 PAT の保管改善は別途 | PAT の権限は現行のまま。secret の露出面は減らない | machine 内 cooldown・cache は現行。共有 gate は設計・実装後に host+認証主体+resource で共有 | 間隔延長で検知遅延・review 未実行が起きる。削減だけでは権限・漏洩 risk は減らない | **最初に試す標準案**。予算・品質を満たせば採用。遅延・未到達・鮮度悪化が出た変更は元に戻す |
| App token を段階導入（Webhook なし） | polling は残るため App 化自体の request 削減は限定的。削減は上記 PAT 施策が主。Installation の枠（最小 5,000/時、条件で増）を実測負荷で検証 | token broker・allowlist/tenant 解決・shared store/lease・secret 保管/更新・監査・rollback を含め 10〜25 人日（概算） | 0.5〜2 人日/月 + shared store・secret 保管の実費（概算、実費未取得）。鍵更新・障害対応・監査を含む | App private key と broker の secret を新たに保管・ローテーション。Installation token は約1時間で失効し、値を状態・ログに保存しない | App の permissions と `repositories`/`repository_ids` を最小化。broker が操作ごとに scope を絞る。PAT への自動 fallback はしない | `host + app_id + installation_id + resource` で machine・repo・tenant 間の gate/cache/cooldown を共有。repo 増でも Installation の枠は repo 数倍にならない | broker/shared store 障害で GitHub 操作が止まる。移行・rollback の複雑化。鍵漏洩時の影響 | PAT 削減で不足し、[decision record](decision-record.md) の Identity/Security/Rollback を満たす限定 repo から開始。認証障害・費用超過・rollback 失敗なら人が停止し PAT へ戻す（cache/cooldown は維持） |
| App + Webhook を段階導入 | polling の一部を delivery で代替できる可能性。ただし delivery 数・必要時 API 取得・reconciliation poll は残る。削減量は `現行 polling − (Webhook 起点 API + reconciliation poll)` で実測 | 上記に receiver、署名検証、delivery 冪等化、queue、再送、監視を加え +5〜12 人日（概算） | 上記に +0.5〜1.5 人日/月 + receiver/queue の可用性監視・障害対応（概算）。実費未取得 | Webhook secret と Installation token を別管理。署名検証用 secret の保管・ローテーション。delivery の再送・監査 | receiver は署名検証と許可リストのみ。token broker の権限は上記と同じ最小権限 | delivery は API quota と別計上。API 取得は共有 gate を通し、reconciliation poll は低頻度で残す | delivery 欠落・失敗（GitHub は自動再送しない）・receiver 停止・replay・queue 遅延・運用負荷 | 実測で API 削減と検知遅延・欠落率が許容内、receiver 運用が許容内なら拡大。欠落・遅延・費用超過なら Webhook を止めて限定運用または polling へ戻す |
| 参考: App を一括導入（段階導入しない） | 効果は未実測。移行時に全 repo の認証が切り替わり、削減効果と障害影響が同時に最大化する | 上記の初期実装を一度に実施（概算 15〜37 人日、未検証） | 上記の継続運用が全 repo に同時に発生 | すべての key/secret と rollback 経路を一斉切替 | 権限設計の誤りが全 repo に及ぶ | 全 repo が同一 Installation 枠を共有し、障害時の切り分けが難しい | 段階導入より risk が大きく、rollback の検証機会がない | **採用候補外**。限定 repo の段階導入で gate を通過した後にだけ拡大する |

補足: 人日は設計上の粗い `見積り`（1人日=8時間）であり、実測工数ではない。インフラ・監視・鍵保管の月次金額はプロバイダ選定後に実費を記入し、未取得のまま「安価」と判定しない。

**人日見積りの内訳（概算、実績ではない）:**

| 作業 | App token 段階導入の目安 | Webhook 追加分の目安 |
|---|---:|---:|
| token broker・App 認証・token 発行/失効/監査 | 3〜7 人日 | 0 |
| tenant / repository allowlist と identity resolver | 2〜4 人日 | 0 |
| 共有 quota/cache/cooldown store・lease・fencing（複数machine/tenant向け共通基盤） | 2〜5 人日 | 0 |
| secret 保管・ローテーション・監査設計 | 1〜3 人日 | 0 |
| 段階 rollout・rollback 訓練・監視・テスト | 2〜6 人日 | 0 |
| receiver・署名検証・queue・delivery 冪等化 | 0 | 3〜6 人日 |
| 再送・reconciliation poll・receiver 監視・障害訓練 | 0 | 2〜6 人日 |
| 合計 | 10〜25 人日 | 5〜12 人日 |

前提: 既存の monitor/task state と同じ運用チームが担当し、新しい専用インフラは選定前。担当人数・既存 store の再利用可否・監査要件が変われば再見積りする。

### 案別の実測記入表（判断前に記入）

判断表の効果・コストは実測が入るまで「未取得」「見積り」のままにし、実測できた行だけをここへ記入する。値は [api-request-inventory.md](api-request-inventory.md) の schema で集計し、観測窓・担当・根拠データの置き場を併記する。

| 案 | 集計キー（`principal_alias × rate_limit_resource × machine/process` と UTC hour） | 観測窓 / 稼働時間（延べ・実時間） | `sent_http / 稼働時間` | `review_events_actual` | detected / missed / unarrived / incomplete | 検知遅延（process 別 p50/p95） | 失敗率・欠落率 | 月次実費・人時 | 根拠（集計・fixture） |
|---|---|---|---|---:|---|---|---|---|---|
| 見送り: 現行 PAT | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 |
| PAT 削減 + cooldown/cache（施策ごとに下の表へ） | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 |
| App token 段階導入（Webhook なし） | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 |
| App + Webhook 段階導入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 |
| 参考: App 一括導入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 |

schema 対応: 旧案の `review_count` は負荷帯として使う distinct review target 件数で、現 schema の `review_events_actual` に対応する。process の検知観測は actual 件数へ加算せず、`review_events_detected` / `review_events_missed` と検知遅延に分ける。marker comment の到達は `review_events_unarrived` / `review_events_incomplete` / `review_first_arrival_lag_s` / `review_all_arrived_lag_s` に分け、検知 missed と混ぜない。

### PAT 削減実験の記入表（施策を一つずつ適用）

同じ観測窓・同じ負荷帯（UTC hour、repo、`open_pr_count_band`、`review_events_actual`）で、変更を1つだけ適用した前後を記録する。

| 施策（例: watch 120秒、monitor 60秒、TTL 独立、重複 GET 削減、共有 gate） | baseline `sent_http / 稼働時間` | 変更後 `sent_http / 稼働時間` | 削減率 | 検知遅延（前→後） | missed / unarrived / incomplete（前→後） | 失敗率 | 採用/戻す |
|---|---|---|---|---|---|---|---|
| 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 | 未記入 |

## Installation / repository 単位の quota・cache・cooldown と拡張見積り

同一の認証主体・rate-limit resource では、複数 repo・machine・tenant の要求が同じ枠を消費する。Installation token の REST quota は **Installation 単位**（最小 5,000 request/時を起点に条件で加算、上限は条件付き。GitHub Enterprise Cloud は 15,000/時）で、repo や machine ごとに独立した枠があると仮定しない。token は最大 500 repository/request の制約があるが、これは token 発行の制約であり、製品全体の固定上限として扱わない。台帳の tenant キーと repository_id、cache のキー（`github_host`, `app_id`, credential principal, installation, repository ID, permission scope, endpoint/parameters, ETag, freshness）、cooldown のキー（`host + app_id + installation_id + resource`）は [tenant-review-boundaries.md](tenant-review-boundaries.md) と [rate-control-contract.md](rate-control-contract.md) に従う。cache を tenant 間で共有するときも、tenant 固有の注釈・private report は入れず、権限を再検査する。

**固定上限を置かない拡張モデル:** repo 数 `R`、open PR 数 `P`、開発者数 `D`、tenant 数 `T`、Installation 数 `I`、観測窓の稼働時間 `H`（時間）を入力にする。Phase 0 の実測後は次の式を実測値で置き換える。

- polling 一覧（試算）: watch `3600 / interval_watch × pages` + monitor `3600 / interval_monitor × pages` を repo ごとに合計する。t07 の10 repo・各一覧1ページ・取得時間0秒・cooldown なしの理論上限では baseline 1,800 request/時、watch 120秒 + monitor 60秒で 900 request/時。
- review 中 monitor の試算: 10秒周期は 10 repo で最大 3,600 request/時、30秒周期は 1,200 request/時（一覧のみ）。
- PR 詳細・label 同期: open PR が `P` 件あり、毎巡回2 GETなら最大 `120 × P` request/時（棚卸しの理論上限）。`P` は開発者数・活動量とともに増えるため、repo 数だけでは決まらない。
- 開発者数 `D` の増加は `open_pr_count_band` と `review_events_actual` の増加として記録し、PR 詳細 GET と review 処理数を再計算する。tenant 数 `T` の増加は API request の直接倍率ではないが、allowlist、tenant 分離された監査/review state、権限失効確認、共有 store の行数を増やすため、`T` あたりの権限管理・監査・障害切り分け工数を段階ごとに見積もる。
- quota 比較: 同じ Installation（または PAT 主体）に属する全 repo の上記合計 + workflow sweep + quota 表示 + retry + 書き込みを、観測した枠の残量・reset と比較する。`予測ピーク + retry 余裕 ≤ 実測の残り枠` を各ゲートで確認できなければ拡張を止め、polling/バッチ読取の削減を先に行う。

**repo 数増加の感度（すべて理論値、実測ではない）:**

| 同一 Installation/主体の repo 数 `R` | baseline 試算 `180 × R` request/時（watch 60秒 + monitor 30秒） | 削減試算 `90 × R` request/時（watch 120秒 + monitor 60秒） | 備考（含めていないもの） |
|---:|---:|---:|---|
| 10（t07 の現状） | 1,800 | 900 | PR 詳細 `120 × P`、workflow sweep、quota 表示、書き込み、retry、他 machine |
| 20 | 3,600 | 1,800 | 同上。`P` と `D` の増加は別に加算 |
| 40 | 7,200 | 3,600 | 同上。5,000/時を前述の未計測分なしで超え得る |

`R=40` の削減試算 3,600 も、PR 詳細 GET や review 中の monitor を含めると 5,000/時を超え得る。**同一 Installation 内では token・repo・machine を増やしても Installation の quota は増えない。** 別 Installation の枠は GitHub の適用条件（対象 organization/account と Installation の単位、permission）を確認する必要があり、Installation を分ければ自動的に枠が増えるとは仮定しない。拡張は repo 数だけで決めず、各段階で `sent_http / 稼働時間`、枠余裕、検知遅延、cache hit、cooldown 時間、運用担当工数を記録して判断する（[TEN-08](tenant-review-boundaries.md) の growth gate）。開発者・tenant が増えたときも Installation や token broker を増やすだけで枠が増えるとは仮定せず、権限・監査・共有 store の負荷を再評価する。

**運用負荷の増え方（固定上限なし）:** 秘密のローテーション回数と障害対応は Installation 数 `I`、Webhook receiver 数、鍵保管方式に比例する。token 発行・失効・再発行は broker の呼び出しと監査行を増やし、Webhook は delivery 数・queue・再送・receiver の可用性監視を増やす。tenant が増えると allowlist、監査分離、権限失効の確認対象が増える。いずれも「トークンを増やせば済む」とは扱わず、段階ごとに担当時間と月次費用を実測・見積りへ記入する。

## 判断基準（G0 前必須・G1 前）

結果を見てから基準を動かさないよう、**G0 前必須の基準は実測を始める前に、残りは G1 判断までに**記入する。G0 前必須の基準が未記入なら実測を始めない。未記入の項目が判断を左右する間は「判断保留」とする。

| 基準 | 記入時期 | 記入欄（判断者・日付） | 使い方 |
|---|---|---|---|
| 通常時・review 中の review 検知遅延の上限 | **G0 前（必須）** | 未記入（TBD） | 削減実験・App・Webhook の各案が満たすべき品質基準。G0 の変更を戻す判断にも使う |
| review target の最大検知確認遅延（`first_eligible_at_utc` からの期限） | **G0 前（必須）** | 未記入（TBD） | 期限までは pending、期限後に観測がなければ `review_events_missed`、期限後の検知は late として判定する |
| 許容する review target 検知 missed（`review_events_missed`）の上限 | **G0 前（必須）** | 未記入（TBD） | G0 の変更を戻す品質基準。検知できない review target を削減と見なさない。`review_events_unarrived`（0人到達）と `review_events_incomplete`（一部到達）は別列で報告する |
| marker comment の到達確認期限（0人到達=`review_events_unarrived`、一部到達=`review_events_incomplete`） | **G0 前（必須）** | 未記入（TBD） | 期限後に0人到達なら `review_events_unarrived`、1名以上到達したが全員は到達していない場合は `review_events_incomplete` とし、検知 missed とは分ける |
| 許容する marker comment 未到達・一部到達件数の上限 | **G0 前（必須）** | 未記入（TBD） | `review_events_unarrived` と `review_events_incomplete` を別々に集計し、G0 の変更を戻す品質基準とする |
| source coverage の最低値と未達観測窓の除外条件 | **G0 前（必須）** | 未記入（TBD） | 復元不能候補を低負荷扱いしない。定義は [api-request-inventory.md](api-request-inventory.md) を参照する |
| request budget の余裕率（ピーク + retry + reserve） | **G0 前（必須）** | 未記入（TBD） | `予測ピーク + 余裕 ≤ 実測の残り枠` を満たさなければ拡張しない |
| 月次運用コストの上限（人時・インフラ実費） | G1 前 | 未記入（TBD） | App / Webhook の継続運用・secret 管理・障害対応を含める |
| 許容する delivery 欠落の上限 | G1 前 | 未記入（TBD） | Webhook 併用時の品質 gate。欠落時は reconciliation poll で補完できても記録する |
| rollback の目標時間と訓練成功の条件 | G1 前 | 未記入（TBD） | 手動操作で PAT に戻し、cache/cooldown を維持できること（[decision record](decision-record.md)） |
| 判断者・判断日・対象 machine/repo/tenant | G1 前 | 未記入（TBD） | 決定時に decision record へ記録する |

検知遅延の分布は、照合済み `(event_key, machine, process)` の値を process ごとに集計し、p50・p95・標本数を併記する。期限後に検知した late も遅延分布に含め、late件数・割合を別表示する。未照合・pending・期限後も未検知のmissedだけを分布標本から外し、別に報告する。G0 前に記入する上限はこの同じ単位と集計方法で判定する。

## 段階導入・撤退条件

| 段階 | 開始条件 | 確認する証拠 | 次へ進む条件 / 撤退条件 |
|---|---|---|---|
| G0 計測・削減実験（PAT） | **G0 の開始条件の正本。** Phase 0 の観測窓・担当・計測 schema の列定義と取得手段（稼働分・review event の別表を含む）が決まり、上表の **G0 前（必須）** の判断基準（検知遅延・最大検知確認遅延・`review_events_missed`・marker comment 到達確認期限・unarrived/incomplete上限・source coverage最低値と除外条件・request budget 余裕率）を人が記入済みである | AC-01/02 の実測、削減前後の `sent_http / 稼働時間`、検知遅延分布（lateを含む）、marker comment 到達、失敗率、`review_events_missed` / `review_events_unarrived` / `review_events_incomplete` | 全 machine・経路の実測が揃う。G0 前基準を超える遅延・missed・鮮度悪化が出た変更は元に戻す |
| G1 判断（見送り / App 評価へ） | G0 完了、上表の **G1 前** の判断基準を記入済み | 本表の各案、実測値、月次費用見積り、decision record の4 gate | PAT 削減で予算・品質を満たせば**見送り**。不足し Identity/Security/Rollback を満たせれば G2。未知が残れば判断保留 |
| G2 限定 App token 導入 | 人が段階導入を選び、high-risk 計画を承認。手順・担当・訓練計画を設計レビューし、**本番認証を切り替える前に** rollback 訓練が成功している | token broker、権限表、tenant 解決、shared store/lease、監査、rollback 訓練結果 | 限定 repo で送信数・遅延・失敗率・監査が基準内なら G3。認証障害・権限逸脱・rollback 失敗・費用超過なら限定停止し PAT へ戻す |
| G3 複数 runner / tenant へ拡張 | G2 の限定運用が基準を満たす | shared quota/cache/cooldown、tenant 分離、TEN-01〜09 相当の検証 | 枠余裕・検知遅延・運用負荷が基準内で次の repo/tenant を追加。枠超過や cross-tenant の漏れ・障害があれば G2 の限定運用へ戻す |
| G4 Webhook 併用（必要な場合だけ） | polling の削減だけでは不足し、delivery 運用の余力がある | delivery 数、必要時 API 取得、reconciliation poll、欠落・再送、receiver 負荷 | API 削減と品質・欠落率が基準内なら拡大。欠落・receiver 障害・費用超過なら Webhook を止めて polling へ戻す |
| 拡張（organization repo） | 各段階の証拠と容量確認 | `R`・`P`・`D`・`T` 増加時の request/時、枠余裕、監査・運用工数 | 固定上限を仮定せず段階ごとに再評価。超過時は拡張を保留し、polling 削減・batch 読み取りを先に検討する。quota を独立させる必要がある場合も、Installation を分ければ枠が増えるとは仮定せず、GitHub の適用条件と管理境界を確認してから設計する |

**即時撤退・停止の条件（いずれか）:** 早期再送・手動停止の誤解除、review/comment/label の欠落や重複 publish、権限逸脱または tenant 境界違反、secret 漏洩疑い、共有 store 障害で GitHub 送信が制御できない、rollback 訓練の失敗、判断基準を超える遅延・費用・失敗率。停止中も monitor・@orch・task 追跡・cache 表示は継続し、GitHub 操作だけを止める（[rate-control-contract.md](rate-control-contract.md)）。

## 検証観点（GH-COST）

| ID | 確認すること | 証拠・期待結果 |
|---|---|---|
| GH-COST-01 | 見送り（PAT 維持・PAT 削減）、App token 段階導入、App+Webhook 段階導入、一括導入（参考）を、効果・初期/継続コスト・secret 管理・権限最小化・quota 共有・risk・拡張性の同一基準で比較している | 本資料「選択肢の判断表」。未取得は空欄・判断保留で、試算を実測と書かない |
| GH-COST-02 | Installation/認証主体単位の quota/cache/cooldown の共有と、repo 数 `R`・open PR `P`・開発者 `D`・tenant `T` 増加時の費用・運用負荷を固定上限なしで見積もり、段階導入・撤退条件を示している | 本資料の拡張モデル・感度表・G0〜G4・即時撤退条件。各段階で実測値に置き換える |
| GH-COST-03 | Phase 0 では App・Installation・secret を作らず、判断は AC-01/02 の実測と decision record の gate 後に行い、導入時は token broker・権限・tenant 境界・段階 rollout を別の high-risk 計画へ引き継ぐ | 本資料「判断基準」「高リスク本実装計画への引き継ぎ条件」、`decision-record.md` の Decision log |

## 未決事項と判断根拠

**現時点で未決（判断保留の理由）:**

- t01 と他 machine の live 設定・停止 pane・共有 PAT の他用途、24時間以上の経路別 HTTP 実測（AC-01/02）。
- 変更前後の削減率と review 検知遅延の実測。棚卸しの 1,800→900 request/時などはすべて `試算`。
- Installation の実 quota（最小 5,000/時は条件で変わる）、対象 organization の権限、Webhook delivery 量の実測。
- token broker / shared store / secret 保管 / receiver / queue の採用方式と月次実費。
- 判断基準（検知遅延、余裕率、月次費用、欠落率、rollback 目標）、判断者と判断日。
- 高-risk 計画へ移す場合の権限表、tenant の初期 allowlist、段階 rollout の対象 repo/tenant、訓練手順。

**判断根拠の記録:** 判断した人は decision record に判断日、観測窓、対象 machine/repo/tenant、選んだ案、未取得をどう扱ったか、しきい値、残余 risk、撤退条件を記録する。設計 PR の承認や merge は実測の代わりにならない。

**案別の実測記録（Phase 0 完了時に記入）:** 未取得の値は空欄のままにし、証拠へのリンクと計測 schema の列を使って追跡する。

| 案 | 観測窓・対象 machine/repo/主体 | 分母の種類（実時間 / 延べ）と稼働分数 | `review_events_actual` | `review_events_detected` / `missed` | `sent_http` | 送信率（request/時） | 検知遅延・first/all到達・unarrived/incomplete | 月次費用（人時・実費） | evidence |
|---|---|---|---:|---:|---:|---:|---|---|---|
| 見送り: PAT baseline | 未取得 | 未取得 |  |  |  |  |  |  |  |
| 見送り: PAT + request 削減 | 未取得 | 未取得 |  |  |  |  |  |  |  |
| App token 段階導入 | 未取得（Phase 0 では認証変更なし） | 未取得 |  |  |  |  |  |  |  |
| App + Webhook 段階導入 | 未取得（Phase 0 では認証変更なし） | 未取得 |  |  |  |  |  |  |  |

記入例（架空値）: 稼働分の別表 `machine/process/hour = 60分`、`sent_http=1,000`、分母を「延べ」とする → 送信率 1,000 request/時。review target は actual 2件（head H1/H2）。H1 は watch が複数回、monitor が1回検知しても event 単位の detected は1件、H2 に照合観測がなければ `review_events_detected=1`, `review_events_missed=1`。H1 の marker comment 到達は `review_events_unarrived` と検知 missed に混ぜず別記録する。結合した `observed_running_minutes` が空欄または0なら送信率を算出しない。

`review_events_actual` / `review_events_detected` / `review_events_missed` は実測ファクト表の列合計ではなく、[API 発生源の棚卸し](api-request-inventory.md) の actual head event と事後照合した detection observation から観測窓全体で算出する。到達 comment は `review_events_unarrived` / `review_events_incomplete` と `review_first_arrival_lag_s` / `review_all_arrived_lag_s` に別記する。

## 高リスク本実装計画への引き継ぎ条件

導入（段階導入を含む）を選ぶ場合は、次の条件が揃ってから**別の high-risk 計画**を作り、人の承認を得る。Phase 0 では GitHub App の作成、Installation、private key / Webhook secret の発行、Webhook 登録、本番認証の切替をしない。

1. AC-01/02 の全 machine・全経路の実測と削減実験が完了し、実測値が本資料の「案別の実測記録」へ反映されている。
2. 判断基準を人が記入し、[decision-record.md](decision-record.md) の Request budget / Identity / Security / Rollback の gate を通過し、decision record に判断を記録している。
3. high-risk 計画に次を含める:
   - **token broker**: App JWT / private key の保管、Installation token の最短有効期限（最大1時間）と cache/更新、repository/permission scope の明示、token を状態・ログ・review に保存しないこと、失効・失効検知・監査。
   - **権限最小化の表**: PR 読取、review 投稿、label 更新など操作ごとの permissions と repository 範囲。Installation に与えられた権限をそのまま使わない。
   - **tenant 境界**: `(github_host, app_id, installation_id, repository_id, workflow_namespace)` からの `tenant_id`、allowlist、task/review/secret の分離、cache の権限再検査（[tenant-review-boundaries.md](tenant-review-boundaries.md)）。
   - **共有 quota / cache / cooldown**: `host + app_id + installation_id + resource` の共有 store、CAS/lease/fencing、手動停止との分離、store 障害時の GitHub 送信停止、cache と cooldown の維持（[rate-control-contract.md](rate-control-contract.md)）。
   - **段階 rollout と撤退**: G0〜G4 の開始/終了条件、対象 repo/tenant の順序、rollback 訓練、指標（`sent_http`、遅延、欠落、コスト）の監視。
   - **Webhook を選ぶ場合**: signature 検証、delivery ID の冪等化、queue、10秒以内の応答、失敗 delivery の手動再送、reconciliation poll、secret ローテーション、tenant/repo 解決（[webhook-theory.md](webhook-theory.md)）。
   - **検証**: TEN-01〜09 と rate-control のケース、cost の実測置換、監査ログ・秘密非混入のテスト。
4. **見送り**を選んだ場合は App を作らず、PAT の削減・cache・cooldown 改善を継続し、枠超過・遅延・コストの再評価トリガーを decision record に残す。

本資料の成果物は AC-07（費用対効果判断表）、AC-05（tenant/quota 境界の入力）、AC-09（high-risk 計画への引き継ぎ条件）に対応する。実測と実運用費が入るまで、Go/No-go を確定しない。
