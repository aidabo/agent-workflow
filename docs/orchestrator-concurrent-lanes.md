# @orch の並行レーンと monitor 一覧表示

## 目的と現在地

`@orch` は一つの bot として、agent-workflow 自身の改善、GitHub App Phase 0、その他の計画・設計を同時に追跡する。worker が空いたときは、依存関係を満たす仕事をレーンをまたいで選ぶ。bot の controller/provider pane は worker pane と別に維持する。

現行の `assign-ready` は承認済み plan の ready task を全件走査できるが、task ID 順に空き agent へ割り当てる。`assign-plan-work` は draft plan をファイル名順に走査し、1巡回で一つの計画作業を選ぶ。monitor の FLOW は一つの plan を中心に表示する。このため、複数計画が存在しても各レーンの進捗と待機理由が一目で分からず、先頭の plan/task が待機中のとき次に何を進めるかも bot の出力から読み取りにくい。

現在の実データでは GitHub App Phase 0 の approved plan に stale な `gh-limit-source-inventory` と、依存のない ready な `github-app-webhook-theory` がある。別の GitHub App docs plan は draft、agent-workflow 改善は PR 単位で進んでおり独立したレーン表示がない。stale な割当を黙って解放せず、ほかのレーンは進める。

## 状態と所有権

既存の `plan_id`、`task_id`、`assignment_id` を正本として維持する。plan に任意の `workstream`（例: `workflow`, `github-app`, `other`）と表示名を持たせる。未設定の既存 plan は `other` として表示し、移行のために ID を振り直さない。同じ workstream の複数 plan は別行にする。bot の名前は `orch` のまま、worker の `codex` / `claude` / `deepseek` も provider identity のままとする。

| 対象 | bot が自動で行うこと | 停止して人へ示すこと |
| --- | --- | --- |
| 確認済み要件からの draft plan | 空き worker に plan-work を割当て、docs PR と設計 cross-review を追跡する | 要件確認、high-risk plan 承認、review 上限または矛盾 |
| 承認済み plan の ready task | 依存関係、merge 待ち上限、agent index、pane の idle と repo 一致を検査して割り当てる | 手動停止、stale な実装 task、依存 PR の closed-unmerged |
| 割当済み task | checkpoint、heartbeat、PR、review と merge を追跡し、次の ready task を再評価する | checkpoint がない stale task の再開/失効判断、PR merge |
| cross-review | 専用 backend/worktree で実行し、結果を対象 PR/head に紐付ける | review 上限、blocking 指摘の作者判断 |

手入力された主作業は `agent-status begin` で予約し、bot task は assignment ID で所有する。cross-review は worker の `current_task_id` を変更しない。busy/typing/attention pane へ新しい task を配送しない。計画・設計 review にも同じ境界を適用する。

## 巡回と公平性

1. 各巡回で全 plan と task を一度読み、レーンごとに `running`、`ready`、`queued`、`needs_you`、`done` を集計する。あるレーンの stale/blocked は、そのレーンの該当 task だけを止める。
2. 依存関係を満たした候補だけを並べ、レーン間は前回選択したレーンの次から巡回する。同一レーン内は依存解消時刻、作成時刻、task ID の順で決定する。cursor を state に原子的に保存し、再起動後も同じ順序を保つ。
3. 1回の割当では各レーンから最大1 task を先に選び、空き worker が残れば次周で追加する。worker は一度に一つの bot task を所有する。明示優先度が必要なら plan に限定された数値を追加し、既定は同順位とする。
4. pane と task の `repo_dir` を照合してから候補 agent を消費する。割当後に pane が busy になった場合、event は queue に保持し、次の idle 時に配送する。長時間配送できない割当は monitor に理由と `@orch unassign` 手順を出す。
5. bot は毎巡回でレーンごとの「次の行動」と実行主体（bot / worker / 人）を更新する。自動実行可能な仕事は実行し、承認や merge を要求する行だけ `NEEDS YOU` にする。`@orch status` の `next_instruction` はこの状態から生成し、単一レーンの警告だけで他の行を隠さない。

公平性変更は既存の依存関係、plan 承認、merge 待ち上限、安全停止を緩めない。plan-work と実装 task が同じ agent を同時に取得しないよう、割当 lock の中で agent index を再確認する。

## monitor 本体の表示

`/mnt/c/temp/agent-workflow-monitor-prototype-20261226/index.html` の一覧を実装の視覚的な起点とする。現在の FLOW 中心の領域を、cross-review と同様の状態別一覧へ置き換える。列は `STATUS | ID | TITLE | BOT | AGENT LLM | NEXT` とし、各行に `workstream` と plan の親子関係 `INN-PNN-TNNN` を表示する。短い ID は表示用で、UUID と state file の ID を変更しない。

- `Needs you` は承認、merge、stale 復旧など人の操作だけ。`NEXT` に具体的な操作と対象 ID を表示する。
- `Active` は plan-work、実装、review を別行で示す。BOT は `orch/<provider>`、AGENT LLM は実際に task を持つ worker を表示する。
- `Queued` は依存、空き worker、pane 不一致、rate limit の待機理由を示す。停止理由だけがある場合も、他のレーンの active 行を残す。
- `Done` は直近のみ既定表示し、全件は既存の展開操作で見る。狭い画面は列を段階的に畳み、ID、status、title、NEXT を残す。
- 次の指示を出す bot と、作業を受け取る worker、承認する人を色だけで区別しない。文字でも主体を示す。

## 実装順と効果確認

1. plan の `workstream` と全 plan を返す読取モデルを追加する。既存 state は移行不要とし、同じ plan/task が重複表示されないことをテストする。
2. monitor 一覧を実装し、prototype の3レーン、stale、複数 active、狭い端末を fixture で確認する。旧 FLOW を削除した後も cross-review の表示領域を確保する。
3. repo 対応の割当候補とレーン巡回 cursor を導入し、同じ agent に二つの task を割り当てないことをテストする。通知 OFF でも割当が継続し、配送だけ停止する契約を保つ。
4. 実データで GitHub App の独立 task と workflow 改善が同時に monitor に現れること、停止中のレーンが別レーンの選択を妨げないことを確認する。一定期間、レーンごとの ready→assigned 時間と stale/needs_you 件数を比較する。

GitHub App の stale `gh-limit-source-inventory` は checkpoint と作業 branch が見つかっていないため、自動復旧対象にしない。旧割当を失効させる操作は既存の安全停止に従い、人の確認後に行う。GitHub App 本実装や token 発行は Phase 0 計測と設計の判断後に扱う。

## レビューへの依頼

設計 cross-review では、レーンの公平性、workstream の移行方法、repo ごとの pane 選択、stale 復旧、monitor の狭幅表示を確認し、代替案と具体的な改善提案を返してほしい。特に「どの条件なら bot が自動実行し、どの条件なら人の操作が必要か」を検証してほしい。
