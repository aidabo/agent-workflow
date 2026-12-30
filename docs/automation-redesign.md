# @orch の自動化と GitHub の limit: 作り直しの計画（2026-12-30）

この文書は、@orch が interview → plan → task → assign → 作業 → PR → review を**自分で進める**ようにする作り直しと、
GitHub API の rate limit の対策を、1 つの計画にまとめたもの。担当は Claude（2026-12-30 から。codex は別タスク）。
状態機械の正本は引き続き [workflow.md](workflow.md)。この文書は「何をどの順に変えるか」の正本で、各段階が入ったら workflow.md・usage.md に写す。

## 1. いまの問題（2026-12-30 に docs とコードを読んで確かめたこと）

| # | 問題 | 根拠 |
|---|---|---|
| P1 | **@orch 自身は流れを進めない**。`run_controller` は列に入ったコマンドを処理するだけで、sweep・advance・pipeline-advance・assign は monitor（TUI）の繰り返しの中にしかない。monitor が止まると何も進まない | `src/agent_workflow/orchestrator_queue.py`（`run_controller`）、`agent-notify/status.py`（1503-1575 行あたり） |
| P2 | **自動の設定が 3 か所に分かれ、既定で止めているものがある**。`auto_plan_to_assign: false`（既定で無効）、`AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS`（`start-agents.sh` は agents.yaml から作るが、monitor を手で起動すると空になりうる）、`auto-assign.disabled`（`--no-assign` のときだけ）。理由は monitor の割当の行に小さく出るだけで、計画の行からは分かりにくい | `src/agent_workflow/workflow_config.py:21`、`agent-notify/start-agents.sh:8・248-261`、`src/agent_workflow/status.py:3578` |
| P3 | **人の操作が docs より多い**。docs は「`@orch interview` と `@orch plan approve` だけ」とするが、実際は docs PR のマージ・COMMENT だけのレビューの承認・assign・止まった task の解除など、少なくとも 6 つ多い | `workflow-artifacts-lifecycle.md:10-20` |
| P4 | **COMMENT だけのレビューも必ず `needs_human`**。中身に問題が無くても plan-review → merge → approve の 3 操作 | workflow.md「レビュー後継続」 |
| P5 | **人が直すまで抜けられない状態**がある。作業中（coding）の stale を戻す CLI が無い、空いている pane が 2 つあると assign を待ち続ける、tracking の無い古い task は assign されない | `orchestrator-concurrent-lanes.md`、`orchestrator-lane-isolation.md`、workflow.md「設計taskの継続判断」 |
| P6 | **docs が食い違う**。workflow.md は controller の自動承認を許し、orchestrator-improvement-plan は「自動で承認しない」 | |
| P7 | **きっかけが 3 種類**（cron・monitor のループ・コマンドの列）で、どれが本体か決まっていない | usage.md「cron」 |
| L1 | **GitHub の呼び出しが多い**。monitor が 10 repo の PR 一覧を 30 秒ごと（review 中は 10 秒）、cron の watch が 1 分ごと。全部 1 つの個人 PAT。見積もりで 1 時間に約 1,800 回（review 中 4,200 回） | `docs/workflows/plan-interview-2c874345-…/api-request-inventory.md` |
| L2 | **待つ時間の情報を読まない**。`gh_api_guard.py` は失敗のあと自分で待つ時間を延ばすが、GitHub の `Retry-After`・`x-ratelimit-reset` は読まない。monitor の `gh api rate_limit` は guard の外 | `cross-review/gh_api_guard.py`、`agent-notify/status.py:1074` |
| L3 | **GitHub App の 3 つの workflow が止まっている**。どれも plan_review。052fca37 は 2c874345 とほぼ重なる。App のコードは無い | `docs/workflows/plan-interview-*/workflow.json` |

## 2. 目標

1. **@orch が本体**。@orch の controller が一定の間隔と出来事（状態ファイルの変化・PR の head の変化・レビューの到着）で次の段階へ進める。monitor は表示だけ。
2. **人の確認は既定で 2 つ**: 「計画の承認」と「実装 PR のマージ」。docs PR のマージは計画の承認と 1 回の操作にまとめる。
3. **自動は既定で有効、止めるのは 1 つのスイッチ**（`auto` の設定 1 つ、または `automation.disabled` の 1 ファイル）。
4. **どの状態にも「次に動く者」（bot・worker・human）と待つ上限**がある。無い状態は試験で落ちる。人の番のときだけ「NEEDS YOU」と打てるコマンド 1 行を出す。
5. **GitHub の呼び出しを半分以下**にしてから測り、App にするかを人が決める。

## 3. 段階（小さい PR に分ける。上から順に）

| 段階 | 中身 | 試験 | 人の確認 |
|---|---|---|---|
| **S1 limit の即効策** | monitor の既定の間隔を 30→60 秒（review 中 10→30 秒）。cron の watch を 1→2 分（`cross-review/install.sh` の cron の行と usage.md）。monitor の `gh api rate_limit` の間隔を 300→900 秒。guard は一次の rate limit を受けたら `gh api rate_limit` で使い切った資源（core・graphql・search）の reset を読み、その時刻まで待つ。secondary limit は reset が分からないので今までどおり倍々で待つ（`Retry-After` は応答ヘッダにしか無く、読むには `gh api -i` が要るので S7 の計測のあとに決める） | 既定値・reset までの待ち（上限あり）・secondary は倍々のまま、の試験 | PR のマージ |
| **S2 @orch の本体** | sweep・advance・pipeline-advance・assign-plan-work・assign-ready の 1 回分を `orchestrator tick` として 1 つの関数にまとめる。controller の繰り返しで tick を呼ぶ。同時に 2 つ動かないようにロック。**monitor は controller が tick しているときだけ表示に回り、controller が起動していなければ今までどおり進める**（`start-agents.sh` は controller を起動しないため。`agent orch` の経路だけが起動する）。pane の空きを見る assign は S3 まで monitor に残す | tick が 1 回で何を進めたかの試験、ロックの試験、controller が動いているとき monitor が state を変える操作は、pane の空きを見る割り当て（`assign-ready`・`assign-plan-work`）と割り当ての通知だけで、sweep・advance・pipeline-advance などほかは行わない試験 | PR のマージ |
| **S3 既定を自動に・人の確認を 2 つに** | 自動の設定を 1 つにまとめ、既定を有効に（`auto: true`、止めるのは `automation.disabled`）。assign は pane の一覧から候補を作り、env が無くても動く。レビューが「止める指摘なし」（全員の判定が `APPROVE` か `COMMENT` のどちらか（知らない判定は人が確認）、かつ `cross-review/status.py` の `report_has_blocking_findings` が false＝[高] なし・APPROVE でない [中] なし・`tests✗` なし・`secrets✗` なし）なら、COMMENT でも approved と同じ扱い。`start-agents.sh` からも controller を起動し、usage.md を直す。`@orch approve <plan>` が docs PR のマージ（`gh pr merge`）と plan approve を 1 回で。high・unknown の risk は今までどおり人が承認 | 既定値・COMMENT の扱い（`secrets✗`・`tests✗` 付き、知らない判定は止まる）・high risk は止まる・approve の 1 回化の試験 | PR のマージ |
| **S4 次に動く者と NEEDS YOU** | 状態ごとに `next_actor` と上限の時間を表で持つ。上限を過ぎたら NEEDS YOU を出す。表に無い状態は試験で落とす | 全状態が表にある試験 | PR のマージ |
| **S5 抜けられない状態を無くす** | coding の stale を checkpoint から戻す `release` CLI、空き pane が複数なら一番長く使っていない pane、tracking の無い古い task を補う、docs worktree の汚れは止めて理由を出す | 各 CLI の試験 | PR のマージ |
| **S6 docs を 1 つに** | workflow.md に「自動化の約束」の表（段階・きっかけ・動く者・人の確認・終わり）。role・interview-plan・ai-phase・next-instruction・improvement-plan は「設計の歴史」と頭に書く。自動承認の食い違いを解く | リンク切れの確認 | PR のマージ |
| **S7 測って App を決める** | S1 のあと 24 時間、t07 で `gh` の呼び出しを数える（api-request-inventory の表の形）。結果を 2c874345 の decision-record に書き、人が Go／No-Go を決める。052fca37 は 2c874345 にまとめて閉じる。Go なら e6ee7a3b を直して high risk の計画として承認を受ける | 測った表 | **App にするかは人が決める** |

S1 と S2 は別の場所を変えるので並べて進めてよい。S3 は S2 の後（tick が無いと既定を有効にしても進まない）。

## 4. 変えないこと

- 計画の承認と実装 PR のマージは人。auto-merge-gate は dry-run のまま。
- high・unknown の risk の計画は自動で承認しない。
- cross-review の決まり（`cross-review/PROTOCOL.md`）と、pane へ勝手に送らない決まり（AGENTS.md）は変えない。
- 状態ファイルの形（`requirements`・`plans`・`tasks`・`agents`・`checkpoints`）は足すだけで、消さない。

## 5. 進み具合

| 段階 | PR | 状態 |
|---|---|---|
| S0 この計画 | #260 | マージ済み |
| S1 limit の即効策 | #261 | マージ済み（cron は 2 分ごとに入れ直し済み） |
| S2 @orch tick | #262 | マージ済み |
| S3 COMMENT を承認扱い（自動承認オン・docs PR OPEN のときだけ） | #264 | マージ済み |
| S4 次に動く者の表・N日待ち | #265・#267 | マージ済み |
| monitor の計画欄（ユーザーの依頼で） | #263 | マージ済み |
| project ごとの @orch の agent | #266 | マージ済み |
| S5 抜けられない状態 | #270（stale を unassign で戻す）・#271（一番長く使っていない agent へ）・#273（古い設計 task に task-track） | マージ済み。docs worktree の汚れは既存の `dirty_files=` 停止と再試行コマンドで足りていた |
| S6 docs を 1 つに | #269 | マージ済み（workflow.md の「自動化の約束」が正本） |
| S7 測って App を決める | #268・#272 | 2026-12-30 11:37 から 24 時間測定中。結果は `scripts/gh-usage-sample.sh --summary` |
| 通し試験（偽の agent・本物の tmux） | — | 2026-12-30 実施。計画承認のあとは人の操作なしで 3 task（依存 1 つ）が割り当て・送信・完了 |
| 通し試験で見つかった project の混ざり | #274 | マージ済み（monitor と通知は自分の project の pane だけ） |
| 通し試験（本物の AI・GitHub） | — | テスト用 repo 待ち |
