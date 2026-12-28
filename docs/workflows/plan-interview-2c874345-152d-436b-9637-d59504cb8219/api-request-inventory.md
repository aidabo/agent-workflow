# GitHub API 発生源と削減試算（Phase 0）

調査日: 2026-12-28。ここでは **確認した設定・コード**、**稼働観測**、**同じ条件での試算**を区別する。下表は HTTP request の実測ではない。`gh` の一実行は pagination や retry により複数 request になり得るため、後述の計測が終わるまで quota 消費や GitHub App の要否を確定しない。

- 判明: t07 には10 repo の毎分 watch と2つの monitor がある。PR 一覧の共有 snapshot は既に成功時 TTL を持つ。
- 未確認: t01 の実設定・手動停止の現状、他 machine、経路別 HTTP request 数と取得時間。
- 次: t01 の接続先を確認し、まず設定だけで変えられる monitor 周期を同じ観測窓で比較する。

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

**計測 schema の定義と各列の取得手段を用意してから観測を始める。** 計測後に値が欠けた bucket は unknown として記録し、その値を使う比較から除外する。欠測値を 0 や推定値で補わない。schema は次の3種類の記録で構成する。

| 記録 | 主な列 | 粒度・取得方法 |
|---|---|---|
| API request 集計 | `machine, process, principal_alias, rate_limit_resource, repo, operation, UTC hour, run_interval_id, open_pr_count_band, gh_calls, sent_http, sent_success, sent_error, sent_timeout, sent_rate_limited, suppressed_cooldown, watch_pass_suppressed, lock_timeout, cache_hit, retry, page_count, fetch_duration_s` | machine/process/repo/operation/UTC hour ごとの集計。`gh_calls` と HTTP request 数を分ける。`principal_alias` は PAT user または Installation を示す運用担当の非秘匿 alias、`rate_limit_resource` は response header の値。不明なら空欄とし、GitHub username、Installation ID、token 値は記録しない。|
| 稼働 interval | `machine, process, principal_alias, rate_limit_resource, run_interval_id, start_utc, end_utc, run_state, stop_reason` | 連続した実稼働区間と、手動停止・cron 未登録・pane 未起動の停止区間を1行ずつ記録する。部分区間も実際に観測した開始・終了時刻で記録し、`run_state` は稼働/停止、`stop_reason` は停止理由を表す。API 集計行は対応する `run_interval_id` を参照する。`rate_limit_resource` は0送信の稼働区間でも設定または同一主体の既知resourceから割り当てる。観測中に特定できない場合は空欄を残し、その bucket の送信率を unknown とする。|
| review target 照合 | `github_host, repo, repository_id, pr_number, head_sha, review_event_key, event_time_utc, event_time_source, arrival_comment_at_utc, detected_by_machine_process, first_detected_at_utc, watch_first_detected_at_utc` | PR作成・head push・draft解除で新たにreview対象になったheadごとに1行。PR timeline（head更新・ready_for_review）とpull request commitsを照合し、中間headを含めて列挙する。key は `(github_host, repository_id, pr_number, head_sha)`。`event_time_utc` はPR作成時刻、head更新時刻、draft解除時刻のいずれか、`event_time_source` は `pr_created_at` / `timeline_head_update` / `ready_for_review` / `commit_committer_date_approx`。push時刻がtimelineに無い場合のみcommit committer dateを近似値として記録する。`detected_by_machine_process` はmachine/processと初回検知時刻の組、`first_detected_at_utc` はその最小時刻、`watch_first_detected_at_utc` はwatch検知の最小時刻とする。到達は cross-review report comment の `- head:` 行にfull SHAが一致するcommentを探し、marker付きissue commentの投稿時刻を記録する（reviewerが複数なら最初のcomment時刻）。本文やusernameは保存しない。|

主体/resource/hour 別の `sent_http` は API request 集計行を合計する。分母の稼働時間は、同じ `principal_alias + rate_limit_resource + UTC hour` に属する `run_state` が稼働の interval の時間範囲の和集合（overlap を1回だけ数える）から算出し、repo/operation/request 行に繰り返される process 稼働分数を足し合わせない。停止区間は分母に入れず、観測外として記録に残す。分母が欠測または0なら送信率を出さない。

review target の負荷はGitHub上で確認できたdistinct `review_event_key` 数とする。`未検知 = target head 数 - watchが検知したdistinct head数`。検知遅延は `watch_first_detected_at_utc - event_time_utc`、到達遅延は `arrival_comment_at_utc - watch_first_detected_at_utc`、未到達数は到達時刻が空欄のtarget数とする。watch/monitorの重複検知はhead数に二重計上しない。source照合できないbucketは品質比較から除く。

`review_count` は cross-review のローカル完了 report を数える。取得元は `.agent-workflow/reviews/<repo>-pr<N>-<sha8>-<reviewer>.md` と cross-review state の `.done` marker。単位は `(github_host, repository_id, pr_number, head_sha, reviewer_provider)` ごとに1件とし、reviewer_provider は `claude` / `codex` / `deepseek` 等の agent provider label から取得する。API request 行には重複記録せず、比較用に UTC hour・repo・head ごとの完了件数を集計する。

`gh api rate_limit` の開始・終了差分は同一 token の全利用者合計であり、process 別の証拠にはならない。quota 表示と観測窓後の review target 照合は API request 集計に別 operation の監査負荷として記録し、観測窓内の polling baseline に混ぜない。計測項目の名前・取得手段が揃った状態で G0 を開始し、個々の実測値は収集後に比較可能な bucket ごとに記入する。


| 候補 | Phase 0 の扱い | 根拠・確認 gate |
|---|---|---|
| 壊れた t07 の5分 `observe` cron | 無効設定として整理候補 | 現在は `not found`。運用目的と正しいパスを確認するまで「API 削減」として計上しない |
| review 済み PR の詳細・label 再 GET | 削減実験候補 | watch に一覧取得済みデータがある。head/label の鮮度と review 再実行を壊さない回帰試験が必要 |
| monitor の通常/review 中の間隔 | **最初の設定実験候補** | 既存共有 snapshot の TTL は interval と同じ。まず30→60秒、review 中10→30秒を個別に試し、画面鮮度・task進行と review 到達の遅延を測る。遅延が運用許容値を超えたら元に戻す |
| monitor 一覧の成功 cache TTL を interval から分離 | 設定実験の後の実装候補 | 既存 snapshot を利用するが TTL の独立設定は未実装。通常の間隔変更だけで足りるなら実装しない |
| machine 共有 cooldown / reset・`Retry-After` 待ち | 設計候補 | 現行は machine 内のみ、直接 `gh` 経路もある。全呼出し元の計測と再開時刻の確認後に判断 |
| t01 cw110 | **手動停止を維持して記録** | 自動 rate-limit 停止とは別。t01 の live config/操作者による停止事実の確認まで再開・削減効果を主張しない |

未解決 gate: t01 と他 machine の接続先・実設定、停止 pane と PAT の他用途、24時間の HTTP 実測、複数 monitor の workflow sweep 重複、reset/`Retry-After` の実応答。この資料はその不足を明示した棚卸しであり、[verification matrix](verification-matrix.md) の AC-01/02 を完了扱いにはしない。
