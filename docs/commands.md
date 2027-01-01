# よく使うコマンド（こんなとき）

困ったときに引くページ。`agent-workflow` は `bin/agent-workflow`、`agent-status` は `bin/agent-status`（どちらも 11-agent-workflow の中）。要約は `agent-workflow help` の最後にも出る。
`@orch …` は orchestrator のセッションに切り替えなくてよい: worker セッションの shell の pane（いちばん速い。agent の作業を止めない）か、待機中の agent の入力欄で打つ。
ふだんは monitor を見ていれば足りる。monitor の「あなたの番」に出た行は、たいてい monitor の `o` キーか、行に出ているコマンド 1 行で片付く。

## 起動・停止

| こんなとき | コマンド |
|---|---|
| workspace の skill（90-ghost-skill の動画づくりなど）を各 AI の CLI で使えるようにする | `agent-workflow skills install`（リンクで入れるので、skill を直せばすぐ反映） |
| 承認済みの計画の要点を動画で説明してほしい | `@orch explain-video`（空いている agent が作り、`.agent-workflow/state/videos/` に置く） |
| はじめて使う workspace を用意する（cross-review の対象 repo と pane の一覧を作る） | workspace のフォルダで `agent-workflow init`（中身を見せてから書く。あるファイルは上書きしない） |
| 朝、作業を始める（worker pane と @orch・monitor をまとめて起動） | `agent-workflow agent orch` |
| worker pane だけ起動する | `agent-workflow agent` |
| monitor だけ別の画面で開く | `agent-workflow monitor` |
| 設定や道具がそろっているか確かめる | `agent-workflow check` |
| 一日の終わり。pane は残して tmux から離れる | `agent-workflow shutdown --detach` |
| 区切りを保存して pane を閉じる（PC を落とす前など） | `agent-workflow shutdown --terminate` |
| bot の自動処理を全部止めたい（割り当て・pane への自動送信・自動承認） | `touch <state root>/automation.disabled`（消せば再開） |

## 再起動・誤操作のあと

| こんなとき | どうする |
|---|---|
| PC を再起動した | `agent-workflow agent orch`。続きのある task は各 pane へ自動で送られる |
| pane を間違えて閉じた | 残っている pane で `@orch pane-restore`（足りない pane を全部）。1 つだけなら `@orch pane-restore deepseek` のように役目か pane 名を付ける。役目の印と CLI 付きで作り直し、続きの task が届く |
| CLI が落ちた・CLI を起こし直した | 同じ pane で CLI を起動すれば、monitor が続きの task を送る（何もしなくてよい） |
| 手で作った pane を worker として使う | その pane で `agent-workflow tag-pane <claude|codex|deepseek|gemini>` → CLI を起動 |
| 何の task が途中か見たい | `agent-workflow resume`（task ごとの再開の文と、送らない理由） |
| 1 つの task の再開の文だけ欲しい | `agent-workflow resume --task-id <id>` |

## 人の判断が要るとき

| monitor の表示 | どうする |
|---|---|
| 判断待ち（o キーで答える） | monitor で `o` → 答えを書いて Enter。bot が記録して task を再開する |
| 棚上げ中（o キーで再開） | 同じく `o` で答える。答えなければそのまま（消えない） |
| interview の質問・要件 summary の確認 | `o` で答える／確認する |
| 指摘ありでマージ→確認 | 指摘を読んで `agent-status plan-findings-ack --plan-id <id>` |
| マージ済みの計画にレビューが 1 人分足りない | monitor で `i` → 番号で宛先の pane を選ぶ（不足レビューの依頼文だけを送る。ほかの一言は pane に直接打つ） |

## task・計画を手で動かす

| こんなとき | コマンド |
|---|---|
| 止まっている task を再開する | monitor に「判断待ち」「棚上げ中」と出ていれば `o` で答える。担当の agent がいる task は、その agent の pane で次にやることを伝える |
| 担当なしの設計段階の task を再開する・やめる | `agent-status task-track --task-id <id> --lifecycle-status continue --next-action "<次にやること>"`（やめるのは `cancelled` と理由）。担当がいる task や、設計段階でない task には使えない（エラーになる） |
| task を決めた agent に割り当てる | `agent-status assign --task-id <id> --agent <claude|codex|deepseek|gemini>` |
| agent を task から外す（task は残る） | `agent-status unassign --task-id <id>` |
| 判断待ちの task にコマンドで答える（`o` と同じ） | `agent-status task-decide --task-id <id> --answer "<答え>"` |
| 間違えて承認（マージ）した計画を止める | `agent-status plan-hold --plan-id <id> --reason "<理由>"` |
| 止めた計画を戻す | `agent-status plan-hold --plan-id <id> --resume` |
| task の一覧を見る | `agent-status task-list` |

## 片付け

| こんなとき | コマンド |
|---|---|
| 終わった branch・worktree を消してよいか見る | `agent-workflow branch-cleanup`（消すときは `--apply`） |
| 古い checkpoint を消す | `agent-workflow checkpoint prune --older-than 30d`（消すときは `--apply`） |
| cron の状態を見る | `agent-workflow cron check` |
