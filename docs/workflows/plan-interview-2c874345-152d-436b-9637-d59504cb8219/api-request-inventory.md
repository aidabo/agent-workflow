# GitHub API 発生源と削減試算（Phase 0）

調査日: 2026-12-28。ここでは **確認した設定・コード**、**稼働観測**、**同じ条件での試算**を区別する。下表は HTTP request の実測ではない。`gh` の一実行は pagination や retry により複数 request になり得るため、後述の計測が終わるまで quota 消費や GitHub App の要否を確定しない。

- 判明: t07 には10 repo の毎分 watch と2つの monitor がある。PR 一覧の共有 snapshot は既に成功時 TTL を持つ。
- 未確認: t01 の実設定・手動停止の現状、他 machine、経路別 HTTP request 数と取得時間。
- 次: t01 の接続先を確認し、まず設定だけで変えられる monitor 周期を同じ観測窓で比較する。

## Verification IDs

| ID | 確認内容 | evidence |
|---|---|---|
| GH-INV-01 | machine・process・repo・operation ごとのAPI発生源を棚卸しし、未確認範囲を0件扱いしない | 「観測範囲と machine」「process・repo・operation 別の発生源」および実測ファクト表 |
| GH-INV-02 | 同一条件でbaselineと変更案の送信request数、抑止数、検知遅延を比較する | 「同一条件の削減比較」と実測収集表。現時点の比較は試算で、実測は未完了 |

## 観測範囲と machine

| machine | 対象 repo | 起動・停止の証拠 | 確度と不足 |
|---|---|---|---|
| t07 | 実際の `cross-review/config.local.sh` に登録された下記10 repo | `crontab -l` で `watch.sh` 毎分、旧 watch はコメントアウト、`observe` は5分毎。`ps`/tmux で monitor `status.py` 2 process（orchestrator `%4`、board `%61`）と `review-live` `%62` を観測 | 現在の設定と一時点の process 観測。24時間の HTTP 件数、monitor 2 process の workflow sweep 重複実行量は未計測 |
| t01 | cw110 担当と t07 設定のコメントに記載 | [実行案](phase0-execution.md)に cw110 の**手動停止**を記録 | `ssh t01` は名前解決できず、現在の cron、repo 設定、停止した pane、共有 PAT の他用途、実リクエストは未確認。自動 rate-limit 停止と分類しない |
| その他の machine | 不明 | この checkout と t07 の設定には一覧がない | machine 台帳・接続先・cron を確認するまで「0件」としない |

t07 の `REPOS` は `aidabo/Ghost`、`aidabo/jibunsee-react`、`aidabo/ghost-compose`、`aidabo/Koenig`、`aidabo/stackpage`、`aidabo/ghost-content`、`aidabo/agent-workflow`、`aidabo/business-libs`、`aidabo/family-history-chart`、`aidabo/social-push-relay`。**cw110 は登録されていない**。t01 との重複設定を原因と仮定しない。両 machine の実設定が揃ってから、正規化した `owner/repo` ごとに突き合わせる。

## process・repo・operation 別の発生源

以下の `R` は各 machine に実際に登録された repo 集合。`R=t07 の10 repo` と書いた行以外は、実行時引数や workflow の対象 repo に依存する。周期は設定値であり、送信件数ではない。

| machine / process | repo / operation | 設定周期と呼出し条件 | 抑止・停止と evidence |
|---|---|---|---|
| t07 / cron `watch.sh` → `pr_list.py` | R=t07 の10 repo / open PR 一覧 GET | 毎分、repo ごとに最初の1 CLI 呼出し。100件以上ならページごとに追加 CLI 呼出し（100件ちょうどでも次ページを照会） | `watch.sh` の watch lock と `gh_api_guard.py` の machine 内 cooldown。実 crontab、`cross-review/watch.sh:19-46`、`cross-review/pr_metadata.py:54-95` |
| t07 / `cross-review.sh` と label 同期 | 上記 R の open PR / PR 詳細・head・commit GET、label の照合・作成・更新、review comment GET/POST | watch が発見した PR ごと。review 済みでも詳細照会が生じる経路あり | machine 内 cooldown。`cross-review/sync_labels.py:76-122`、`post_comment.py:16-47`。PR 件数と label 設定で変動 |
| t07 / monitor `status.py` → `cross-review/status.sh` | R=t07 の10 repo / all PR 一覧 GET（各40件取得、1ページ。画面表示は別の行数制限） | 通常30秒、review 中10秒 | board の共有 snapshot は成功時も interval 未満なら再利用し、machine 内 lock で同時取得を抑える。repo 別 PR cache は失敗・cooldown時の表示用。`agent-notify/status.py:714-779,1326-1342`、`cross-review/status.py:657-705` |
| t07 / monitor workflow sweep | 対象 task・docs PR の repo / PR 詳細、branch 別 PR 検索、review 状態 GET | monitor 周期に同期し、状態により条件付き | `agent-notify/status.py:1241-1290`、`src/agent_workflow/status.py:746,960,1935,3115,3287`。一覧取得の試算には含めない |
| t07 / monitor quota 表示 | API の rate-limit endpoint / GET | 各 process の cache 更新300秒ごと | `agent-notify/status.py:827-849` の直接 `gh api`。guard 外。2 monitor が毎回描画すれば計算上最大24 CLI 呼出し/時（1 monitor なら12）。実数は未計測 |
| t07 / `review-live` | ローカル log 読取 | 常時表示 | `cross-review/live.py` は GitHub polling を行わない。表示 process 自体の API request は0 |
| t07 / cron `agent-workflow observe` | R の open PR 一覧・merge gate の PR/変更ファイル GET（実行できた場合） | crontab 上は5分ごと | **実行不能**: cron の `/home/aidabo/work/11-agent-workflow/bin/agent-workflow` が存在せず、`observe.cron.log` に `/bin/sh: 1: …/bin/agent-workflow: not found`。現在の実行として送信件数を加算しない。現 checkout の `bin/agent-workflow` → `bin/agent-merge-observe:51-78` は別経路として棚卸しに残す |
| 全 machine / `agent-workflow check`・`gate`・`observe` | `gh auth status` の認証照会、続く操作に応じた PR 一覧・詳細等 | コマンド実行時 | `bin/agent-workflow:63,155`。auth status は guard 外。現 t07 observe cron はパス不在でこの経路に到達しない |
| 全 machine / docs PR・PR 作成 | 対象 repo / branch 別 PR GET、label create、PR create | task・docs PR 作成時だけ | `bin/agent-workflow-docs-pr:119-125`、`bin/agent-pr-create:33-38`。後者の label/PR 操作は guard 外 |
| t01・その他 / cron・watch・monitor・stopped pane | repo・operation とも未確定 | 未確定 | live config と起動履歴の取得待ち。停止済み期間は観測外として比較の分母から除外 |

`cross-review/gh_api_guard.py:74-163` は machine 内 lock、rate-limit 後の指数 backoff（初回60秒、最大1800秒）、timeout 後の指数 backoff（初回30秒、最大300秒）を実装する。t07 `watch.log` の過去記録には cooldown 中の polling 抑止がある。ただし `Retry-After` / reset 時刻を解釈して再開する実装はこの経路で確認できず、別の `gh` 直接呼出しには lock/cooldown が及ばない。machine 間でも共有しない。

2 monitor は同じ state dir の `monitor-review-poll.lock` と snapshot を使うため、正常時の **PR 一覧**取得は単純に2倍にはならない。一方 `advance_merged_tasks()` の lock は process 内のため、workflow sweep の API 呼出しが共有されるとは確認できない。rate-limit 表示の cache も process ごと。調査時の t07 guard state に cooldown ファイルはなく、過去の cooldown log を現在の停止と取り違えない。

## 同一条件の削減比較（試算）

比較対象を **t07 の10 repo、各一覧1ページ、60分連続稼働、cooldown なし、PR 数帯一定、monitor 1 logical snapshot** に固定する。watch の open PR 一覧と monitor の all PR 一覧だけを数える。PR 詳細・workflow sweep・quota 表示・他 machine・ページ追加は別列に計測する。下表は **取得時間を0秒と置いた理論上限**。実際の monitor 周期は `status.sh` の取得時間 + interval なので、60分の取得数は概ね `10 × 3600 / (取得秒数 + interval秒数)`。取得秒数を実測して再計算する。表示・review 検知の遅れも取得時間を加えて測り、表の秒数を実測上限と扱わない。

| ケース | watch 一覧 / 時 | monitor 一覧 / 時 | 合計 / 時 | baseline 比削減 | 検知間隔の目安 |
|---|---:|---:|---:|---:|---|
| baseline: watch 60秒、monitor 30秒 | 600 | 1,200 | 1,800 | 0% | watch 最大約60秒、画面最大約30秒 |
| watch 120秒 | 300 | 1,200 | 1,500 | 16.7% | watch 最大約120秒 |
| monitor 60秒 | 600 | 600 | 1,200 | 33.3% | 画面最大約60秒 |
| 共有 snapshot の成功 TTL を60秒、refresh 30秒のままにする | 600 | 600 | 1,200 | 33.3%（正常な定期取得の試算） | 表示更新は約60秒 + 取得時間 |
| watch 120秒 + monitor 60秒 | 300 | 600 | 900 | 50.0% | watch 約120秒、画面約60秒 |
| review 中 baseline: watch 60秒、monitor 10秒 | 600 | 3,600 | 4,200 | 0% | review 表示最大約10秒 |
| review 中 monitor interval を30秒にする | 600 | 1,200 | 1,800 | 57.1%（review 中 baseline 比、正常な定期取得の試算） | 表示更新は約30秒 + 取得時間 |

成功時の共有 snapshot TTL は **既存実装** で、現在は refresh interval と同値。通常30→60秒や review 中10→30秒は環境変数 `AGENT_WORKFLOW_MONITOR_REVIEW_INTERVAL` / `AGENT_WORKFLOW_MONITOR_BUSY_REVIEW_INTERVAL` の変更で試せる。TTL 60秒を refresh 30秒から独立させる行だけは実装変更が必要。取得時間や複数 process の位相により実際の件数は変わる。repo 別 PR cache は失敗・cooldown時用。watch と monitor の一覧は open/all・page size が違うため、同じ response を無条件に共有しない。PR 詳細と label 同期の GET は別経路で、label 同期が有効な open PR が `P` 件あり毎巡回2 GET なら `120 × P` GET/時の理論上限を追加する。head/label 状態により実数は変わる。

失敗時の比較は上表の正常時と混ぜない。**例として**同じ10 repo・60分・毎分の watch で、開始後に5分の rate-limit 待ちが必要となり、待機中の巡回50件を全て抑止できた場合、無抑止600試行→抑止後550送信で50件・8.3%減（抑止50件を別列に計上）。また同じ100件の失敗した操作に対し、各操作で初回+即時再試行2回の方針なら300送信、初回+reset後の再試行1回なら200送信で100件・33.3%減となる。これは **仮想条件** で、現在の guard の実測や retry 回数ではない。両方とも復旧成功率と review 遅延が同等とは限らない。失敗がない baseline では cooldown/retry 方針による削減は0。実際の rate-limit 窓では `抑止要求数` と `送信数` を別に数え、rate-limit reset / `Retry-After`、retry 間隔、review 遅延を記録してから削減率を算出する。失敗率上昇や review 未到達を伴う「削減」は採用しない。

## 実測の収集と Phase 0 の判断

各 machine の運用担当が、稼働していた24時間以上を対象に、次の3つの表を記録する。**下表の列一覧を計測 schema の正本**とし、[実行案](phase0-execution.md)の outcome 名はこの列に対応する。

**(1) 実測ファクト表（repo・operation 行）:** `machine, process, principal_alias, rate_limit_resource, repo, operation, UTC hour, run_state, open_pr_count_band, gh_calls, sent_http, sent_success, sent_error, sent_timeout, sent_rate_limited, suppressed_cooldown, watch_pass_suppressed, lock_timeout, cache_hit, retry, page_count, fetch_duration_s`

- `principal_alias`: PAT user または Installation を識別するために運用担当が割り当てる非秘匿の別名。GitHub のユーザー名・Installation ID・token 値は記録しない。
- `run_state` は実測ファクト行に紐づく状態を表す。`gh` 呼出し数と HTTP request 数を別にする。token、URL query、payload、ユーザー名は保存しない。取得できない列は空欄とし、0と書かない。開始・終了の `gh api rate_limit` 差分は同一 token の全利用者の合計であり、process 別の証拠にはならない。quota 表示の照会は一覧取得モデルの外で CLI/HTTP 負荷として別計上し、一次枠消費とは同一視しない。`review_detection_lag_s` は後述の review event 表で `detected_at_utc − first_eligible_at_utc` から算出し、ファクト表の repo・operation 行へ重複記録しない。

**(2) 稼働分の記録（`(machine, process, UTC hour)` の一意キー別表）:** `machine, process, UTC hour, observed_running_minutes`

- `observed_running_minutes` は、その UTC hour bucket の当該 machine/process が実際に稼働していた分数（0〜60、小数可）。この表の一意キー `(machine, process, UTC hour)` に1回だけ記録し、実測ファクト表の repo・operation 行にはこの列を持たせない（行がないことは欠損ではない）。
- 正確な実時間の和集合が必要な場合は、別の process interval 表に `machine, process, principal_alias, rate_limit_resource, interval_start_utc, interval_end_utc, run_state, stop_reason` を記録する。時刻は UTC の ISO-8601、区間は `[start, end)` とし、UTC hour 境界で分割する。`run_state` は `running` / `stopped`、停止区間の `stop_reason` は手動停止・cron 未登録・pane 未起動などを記録する。`principal_alias` は必須、送信がなく response header を得ていない場合の `rate_limit_resource` は `unknown` と記録する。停止区間は `sent_http` の分子にも稼働時間の分母にも含めない。
- machine/process 単位の延べ稼働時間 = `Σ unique(machine, process, UTC hour).observed_running_minutes ÷ 60`（時間）。主体×resource の実時間は、resource が判明した running interval を主体/resource ごと、UTC hour ごとに切り詰めて和集合を取り、重複を1回だけ数える。延べ稼働時間と実時間を混ぜない。正確な interval が未記録、または resource が未対応の区間を含む場合は、その主体/resource の実時間率を算出せず、延べ分母と UTC hour ごとの `sent_http` 合計（平均・ピーク）を比較する。推定で interval を補わない。
- 送信0件で response header がなく resource を特定できない running interval は、主体・process の延べ稼働時間の分母には含め、`rate_limit_resource=unknown` として追跡する。unknown 時間をどの resource bucket にも配賦しない。resource別の実時間率は unknown 区間が残る間は算出せず、全 resource を含む主体/process の `sent_http ÷ 延べ稼働時間` と unknown 時間を併記する。resourceを空欄にしたまま分母から落とさない。
- 実測ファクト表の各行は、この別表と `(machine, process, UTC hour)` で結合して評価する。除外判定はファクト行の空欄ではなく、**結合した稼働分キーが存在しない（未取得）場合**にだけ、その区間を主体/resource/PR 数帯別の比較から外す。稼働分が記録されている区間は、ファクト行に repo・operation が複数あっても同じ分母（1つの稼働分キー）を共有する。

**(3) review event の記録（実発生と検知を event_key で分ける別表）:**

| 表 | 列 | 記録方法 |
|---|---|---|
| review target 実発生（actual） | `event_key = (github_host, repo, PR number, full head SHA)`, `first_eligible_at_utc`, `source_ref`, `first_arrival_comment_at_utc`, `all_required_reviewers_arrived_at_utc`, `reconciled_at` | ready な PR の作成、draft PR の ready for review、または新しい head SHA への更新で review 対象になった時点を1 event とし、PR の履歴と head SHA を事後照合して記録する。同じ head への review 再依頼・再 open は現在の polling が区別できないため、新しい event にせず同じ target head にまとめる。`source_ref` は根拠にした PR create / ready_for_review / synchronize history record を示す。到達時刻は cross-review が投稿した marker 付き issue comment から取り、PR review record とは扱わない。 |
| review target 検知（detection observation） | `observation_id`, `github_host`, `repo`, `PR number`, `full head SHA`, `machine`, `process`, `detected_at_utc` | 各検知観測を1行ずつ保存する。watch の検知時刻は `cross-review.sh` が対象 head の処理を開始した時刻、monitor はPR status cacheに full `headRefOid` があり、`first_eligible_at_utc` 以降でその head を初めて観測した時刻とする。表示用 snapshot は SHA を持たず draft も含むため検知元に使わない。`observation_id` は各観測に付ける一意な非秘匿ID。event_kind は watch が取得しないので列に置かない。実発生 event との照合前に観測行を重複排除しない。 |

- 照合キーは `(github_host, repo, PR number, full head SHA)`。actual はこのキーごとに1行だけなので、same-head 再依頼や同じ PR history にある複数の source record で event 数を増やさない。検知観測はキーが一致し、`detected_at_utc >= first_eligible_at_utc` の行をその target head に対応付ける。複数観測はすべて同じ event への候補とし、照合後に `(event_key, machine, process)` ごとの最小 `detected_at_utc` を採用する。別の head SHA は別 event なので候補が曖昧にならない。
- source の取得候補は、保持済み GitHub `pull_request` webhook delivery（`opened`、`ready_for_review`、`synchronize` と head SHA）、PR timeline の履歴 item、PR commit history、repository activity API（push時刻・前後SHAの取得可否は未検証）とする。`source_ref` に元 record のIDを残す。timeline / commit history で中間 head と event 時刻を一意に復元できない場合、現 head や commit author/committer time から push を推定せず、その actual event を unknown とする。unknown 候補は `review_source_candidate_unknown` 別表へ記録し、`review_events_actual` / missed の分母に入れず、source coverage の欠測として別に報告する。
- 必須 reviewer 集合は event 発生時の実効 cross-review 設定 `reviewers` から作者を除いた集合とする。launcher が未設定または存在せず起動できない reviewer は集合から除外し（DeepSeek は launcher 不在なら除外）、集合を event に固定記録する。comment 本文の `- head: <full SHA>` と PR number で対象 event を特定し、report header の `by <reviewer>` で reviewer identity を特定する。`first_arrival_comment_at_utc` は必須 reviewer comments のうち最初、`all_required_reviewers_arrived_at_utc` は全必須 reviewer の一致 comment が揃った時刻とする。両方を保持し、first arrival と complete review の遅延を混ぜない。
- 検知遅延は各 `(event_key, machine, process)` で `detected_at_utc - first_eligible_at_utc` とする。watch と monitor の検知時刻は別々に残し、ひとつの `first_detected_at` にまとめない。machine/process別のp50、p95、標本数を記録する。
- 同じキーの actual が確認できない観測、または発生時刻より前の観測は `unmatched` に分け、detected/missed に数えない。source を確認できない候補は actual として確定せず、`review_source_candidate_unknown` 別表（`candidate_id`, `github_host`, `repo`, `PR number`, `observed_at_utc`, `source_ref`, `candidate_head_sha` nullable, `reason`）へ記録し、actual/missed 分母に入れない。観測窓は `[start, end)` とする。窓内 event は `end + max(最大検知確認遅延, marker comment 到達確認期限)` まで pending を許容し、その時刻を観測窓の照合打ち切り時刻として `reconciled_at` に記録する。窓内 event の検知確認期限は `first_eligible_at_utc +` G0 前に決めた最大検知遅延とする。期限前は pending、期限後に一致する観測がない event は missed とする。期限後に検知した event は detected として数え、late として別表示する。
- `review_first_arrival_lag_s = first_arrival_comment_at_utc − first_eligible_at_utc`、`review_all_arrived_lag_s = all_required_reviewers_arrived_at_utc − first_eligible_at_utc`（秒）は marker comment の到達指標として別々に集計する。review event の到達数や到達遅延を検知数と混ぜない。
- 観測窓全体の `review_events_actual` は distinct actual `event_key` 数、`review_events_detected` は1件以上の照合済み検知がある distinct `event_key` 数、`review_events_missed` は検知期限後も照合済み検知がない distinct `event_key` 数とする。`review_events_detected` は machine/process ごとの数を足さない。到達確認期限時点で必須 reviewer が0名到達なら `review_events_unarrived`、1名以上到達したが全員は到達していない場合は `review_events_incomplete` として別々に数える。全員到達済みの event だけ `review_all_arrived_lag_s` を算出する。負荷帯には `review_events_actual`、品質には missed・late・unarrived・incomplete と遅延分布を使う。

- 照合例（架空値）:
  - **一部到達:** 必須 reviewer が2名で1名だけが期限内に到達した event は、期限後に `review_events_incomplete=1`、`review_events_unarrived=0`、`review_all_arrived_lag_s` は未算出とする。
  - **resource不明:** 送信0件の running interval は `rate_limit_resource=unknown` とし、延べ分母に残すが resource別比較からだけ除く。
  - **同じheadへの再依頼:** PR #5 の head `H1` が10:00Zに review 対象になり、同じheadへの再依頼が11:00Zに起きても actual は `H1` の1 event のまま。watchの10:01Z・11:01Zとmonitorの10:02Zは同じevent keyに照合し、watch=10:01Z、monitor=10:02Zを保持する。`review_events_actual=1`, `review_events_detected=1`, `review_events_missed=0`。必須reviewer commentsが10:05Zと10:08Zなら `review_first_arrival_lag_s=300`、`review_all_arrived_lag_s=480`。別head `H2` は別event keyとする。
- 負荷帯を揃えるときは `review_events_actual`（実発生 event）を使い、`review_events_detected` / `review_events_missed` は品質指標（検知率・未到達）に使う。検知数だけで負荷を揃えない。

source coverage = 復元できた distinct actual event 数 ÷（復元できた distinct actual event 数 + distinct `review_source_candidate_unknown` 数）。eligible candidate は観測窓内のPR create、ready_for_review、synchronize履歴で確認した候補を指し、同一PR・同一full SHAは1件に重複排除する。unknown候補も分母に含める。最低値と未達観測窓を比較から除外する条件をG0前に記入する。

**(G0 の開始条件と欠損値の扱い):** G0 の開始条件は [cost-effectiveness.md](cost-effectiveness.md) の G0 行を正本とする。値の取得完了は開始条件ではない。個別区間で `principal_alias`・`open_pr_count_band` が空欄、または結合した稼働分キー・`review_events_actual` が未取得なら、その区間を主体/resource/PR 数帯別・review 負荷別の比較に使わない（実測自体は開始できる）。時間帯・repo・open PR 数帯・`review_events_actual` を揃え、各変更を一つずつ適用して前後の `sent_http / (結合した observed_running_minutes ÷ 60 または exact interval union)` と検知遅延を比較する。

| 候補 | Phase 0 の扱い | 根拠・確認 gate |
|---|---|---|
| 壊れた t07 の5分 `observe` cron | 無効設定として整理候補 | 現在は `not found`。運用目的と正しいパスを確認するまで「API 削減」として計上しない |
| review 済み PR の詳細・label 再 GET | 削減実験候補 | watch に一覧取得済みデータがある。head/label の鮮度と review 再実行を壊さない回帰試験が必要 |
| monitor の通常/review 中の間隔 | **最初の設定実験候補** | 既存共有 snapshot の TTL は interval と同じ。まず30→60秒、review 中10→30秒を個別に試し、画面鮮度・task進行と review 到達の遅延を測る。遅延が運用許容値を超えたら元に戻す |
| monitor 一覧の成功 cache TTL を interval から分離 | 設定実験の後の実装候補 | 既存 snapshot を利用するが TTL の独立設定は未実装。通常の間隔変更だけで足りるなら実装しない |
| machine 共有 cooldown / reset・`Retry-After` 待ち | 設計候補 | 現行は machine 内のみ、直接 `gh` 経路もある。全呼出し元の計測と再開時刻の確認後に判断 |
| t01 cw110 | **手動停止を維持して記録** | 自動 rate-limit 停止とは別。t01 の live config/操作者による停止事実の確認まで再開・削減効果を主張しない |

未解決 gate: t01 と他 machine の接続先・実設定、停止 pane と PAT の他用途、24時間の HTTP 実測、複数 monitor の workflow sweep 重複、reset/`Retry-After` の実応答。この資料はその不足を明示した棚卸しであり、[verification matrix](verification-matrix.md) の AC-01/02 を完了扱いにはしない。
