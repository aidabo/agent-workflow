# GitHub App Phase 0: 実測と段階導入の実行案

2026-12-26 時点の設計レビュー資料。2026-12-28 の t07 実設定と各経路の追加棚卸しは [API 発生源と削減試算](api-request-inventory.md) に記録した。同じディレクトリの `plan.md` / `workflow.json` は review 中に生成した snapshot であり、現在の workflow state と照合してから作業する。ここに示す呼び出し数は計算例であり、実測値ではない。t01 の live 状態、他 machine、停止済み pane、共有 PAT の他用途は未確認である。

## 目的と判定

GitHub App への認証切替を目的に API 呼び出しを増やさない。まず同一の観測窓で PAT 運用の発生源、成功・失敗・cooldown 抑止数、repo ごとの要求数を測り、削減策の前後を比べる。GitHub App の導入判断は [decision record](decision-record.md) の gate に従い、権限、運用費、rollback を含めて人が行う。

GitHub の公式仕様では Installation token は 1 時間で失効し、使える API は endpoint と権限に依存する。Installation の rate limit は通常 5,000 request/時を起点に条件で拡張される。App に替えるだけで不要な polling が消えるわけではない。根拠: [Installation 認証](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation)、[REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)。

## この checkout で確認した発生源

| 発生源 | 起点と要求 | 現在わかる頻度 | 未確認事項 |
|---|---|---|---|
| `cross-review/watch.sh` | `pr_list.py` が repo ごとに open PR 一覧を取得。各 open PR について `cross-review.sh` が PR 詳細を取得 | `install.sh` の標準 cron は毎分。PR 一覧は 100 件/ページ | 実際の crontab、各 machine の `REPOS`、開いている PR 数 |
| `cross-review.sh` | 各 open PR の詳細 GET。label 同期は `sync_labels.py` で同じ PR を再び GET する。初回 commit、review comment は条件付き | `SYNC_GITHUB_LABELS=1` の既定なら、review 済み PR も巡回ごとに PR 詳細 GET が計 2 回 | 再試行・失敗・重複起動の実数 |
| monitor の cross-review 表示 | `status.py` が all PR 一覧を取得し cache を表示 | monitor の refresh 設定に依存 | pane 数、cache hit/miss、取得間隔 |
| workflow status | PR の branch 照合、merge 観測、docs PR の確認で `gh api` | task/plan 遷移に依存 | machine/process 別実行回数 |
| `gh_api_guard.py` | Python 呼び出し元と一部 CLI の machine 内直列化、rate limit/timeout cooldown | 抑止中の要求は GitHub に送信しない | machine 間の重複、guard 経由の HTTP request 数 |
| guard 外の `bin/agent-pr-create` | `gh label create` 3 回と `gh pr create` 1 回を直接実行 | PR 作成ごと | 別計測が必要。共有 cooldown の対象外 |
| guard 外の `agent-notify/status.py` | monitor の `gh api rate_limit` を直接実行 | 既定の cache 更新間隔は 300 秒 | 別計測が必要。共有 cooldown の対象外 |

同じ repo が複数 machine の `REPOS` に入っていると review state と lock は共有されない。重複の有無は設定と観測で確認する。t01 の cw110 手動停止を自動 rate limit 停止として集計しない。

## 計測契約

1. 各 machine で 24 時間以上、`machine / process / repo / operation / UTC hour / outcome` ごとに件数を集計する。列の正本は [API 発生源と削減試算](api-request-inventory.md) の「実測の収集と Phase 0 の判断」とする。outcome は `sent_success`, `sent_error`, `sent_timeout`, `sent_rate_limited`, `suppressed_cooldown`, `watch_pass_suppressed`, `lock_timeout`, `cache_hit` とし、送信数と抑止数を混ぜない。guard の実行回数と GitHub の HTTP request 数も別列にする。`--paginate` の 1 回の CLI 実行が複数 request になり得る。token、PR 本文、URL query、payload、ユーザー名は記録しない。
2. 手動停止、cron 未登録、pane 未起動を別列に記録する。稼働していない期間は「0 requests」ではなく「観測外」とし、前後比較の分母から外す。
3. 同じ repo、同じ稼働時間、同じ PR 数帯で baseline と削減策を比較する。`削減率 = (baseline 送信数 - after 送信数) / baseline 送信数`。baseline が 0 の窓は率を算出しない。障害率と review 到達遅延も同時に比較する。
4. まず `watch` の PR 詳細再取得と label 照合の重複 GET、monitor の cache miss、重複 machine polling を分類する。最初の削減実験候補は、巡回で取得済みの PR 情報を label 同期へ渡して 2 回目の GET を省くこと。review 後に label 状態が変わる場合は再取得を残す。変更は一度に一種類とし、見かけの削減が手動停止や review 未実行によるものではないことを確認する。

毎分 cron の場合、repo ごとの open PR 一覧だけで 1 ページなら計算上 60 request/時、2 ページなら最大 120 request/時になる。open PR が 1 件で label 同期が有効なら、さらに詳細 GET が計算上 120 request/時かかる。これは **仮定に基づく計算例** であり、現行環境の実測値ではない。monitor、書き込み操作などは含まない。

集計例（架空値）:

- 実測ファクト表（repo・operation 行）: `t01 | watch | owner/repo | PR詳細GET | 2026-12-26T10:00Z | sent_success=80 | sent_timeout=1 | HTTP request=81`（この行に稼働分は書かない）
- 稼働分の記録（一意キー別表）: `t01 | watch | 2026-12-26T10:00Z | observed_running_minutes=60`
- 実時間の和集合を計算するときは process interval 表にも UTC の `[start, end)` 区間を記録し、UTC hour 境界で切り分ける。例: `watch | 10:00Z | 10:40Z | running` と `monitor | 10:20Z | 11:00Z | running` は延べ80分・実時間60分。`10:50Z–11:10Z` の区間は `10:50Z–11:00Z` の10分と `11:00Z–11:10Z` の10分へ分けて集計する。正確な区間がない場合は延べ稼働時間だけを使い、実時間率は未算出とする。停止区間は `run_state=stopped` と理由を残し、分母へ加えない。
- 結合して `HTTP request 81 ÷ (60 / 60) = 81 request/時`。同じ `(machine, process, UTC hour)` の repo・operation 行が複数あっても稼働分は1回だけ数える。同じ形式の baseline / after 表を [verification matrix](verification-matrix.md) の AC-01 / AC-02 evidence に結び付ける。

## 段階と停止条件

| 段階 | 成果物 | 次へ進む条件 |
|---|---|---|
| P0a 発生源 | machine/process/repo/operation 別の実測表、停止理由、観測外期間 | t01/t07 等の運用担当範囲が埋まり、PAT の他用途と重複 repo が確認済み |
| P0b 削減 | polling 間隔・cache・cooldown・retry を個別に比較した request/時、review 到達遅延、失敗率 | 変更前後が同じ条件で比較でき、review を落としていない |
| P0c 判断 | PAT 継続、App 導入、段階導入の費用・権限・運用・rollback 比較 | decision record の gate と verification matrix に証拠が入り、設計 cross-review を通過 |
| P1 本実装 | 別の high-risk plan、Installation token broker、権限表、secret 保管、tenant 分離、rollback 試験 | 人の plan 承認後に開始。App 登録・Installation・credential 発行・本番認証切替は P0 に含めない |

## orch / monitor と合わせる改善

GitHub 操作だけの停止・再開、手動停止との優先順位、cache と次回試行の表示契約は [monitor / @orch rate-control 契約](rate-control-contract.md) を正本とする。

- worker 状態更新と checkpoint に現在の `assignment_id` を要求し、旧割り当ての書き込みを拒否する。新規割り当てだけ contract v2 とし、稼働中の旧 task は互換扱いにする。ID は排他制御用であり認証 secret ではない。
- monitor で stale を実行中の件数から分け、task ID、担当、checkpoint 確認という次の操作を表示する。stale の自動再割当はしない。
- 効果確認は「失効した worker の heartbeat/end/checkpoint が状態を変えない」回帰テストと、stale 1 件が実行中 0 件として表示される frame テストで行う。稼働中の割り当てが停止しないことも確認する。

## 設計 cross-review で求める助言

誤った事実や欠けた gate は `## 指摘` に、次の改善候補は `## 提案` に分ける。特に、計測窓の偏り、未計測の GitHub API 経路、Installation/repository の quota と tenant 境界、App なしで達成できる削減、token broker の最小権限と rollback、orch の割り当て ID の移行手順について、根拠と手間の目安を求める。

## 番号と workflow docs の見つけやすさ

interview 作成時は `INN`、その plan は `INN-PNN`、その task は `INN-PNN-TNNN` と表示する。`NN` と `NNN` はそれぞれ採番された数字の例で、桁数や枯渇時の拡張方法はレビューで決める。既存の UUID や任意の `plan_id` / `task_id` が state、queue、docs、PR の参照に使われているため、初期案は**正本 ID を保持して表示用別名を追加**する。短い番号から `@orch task` などで正本へ解決する場合は、曖昧一致を拒否し、同時作成でも重複しない採番と旧データの表示規則を先に検証する。正式 ID の一括置換は別の migration 設計として扱う。

GitHub の `docs/workflows/` 一覧では現行の `plan-interview-<UUID>` だけでは内容が判別できない。新規のフォルダ名は、短い番号を先頭に、内容を示す短い slug を後ろに置く。例: `I02-P01-github-app-phase0/`、`I03-P01-project-page-visibility/`。slug は初回の docs 生成時に固定し、plan の題名変更でフォルダを増殖させない。`workflow.json` には正本 `plan_id`、表示番号、slug を併記する。既存フォルダは即時一括 rename せず、参照元と未完了 PR を確認し、移行 PR で旧パスから新パスへの案内を残す。`agent-workflow-docs-pr`、artifacts 再生成、review evidence のパス解決も同じ変更で検証する。

この命名案は、画面に UUID フォルダが二つ並び何の interview か判断できないという実例に対応する。cross-review には、番号の採番単位、slug の言語・長さ・衝突、旧パスの維持期間について代案を求める。
