# 新しい AI の CLI を足す（gemini など）

今は claude・codex・deepseek の名前が 12 か所に書かれていて、足すときに漏れやすい。
**名前の一覧は 1 か所にまとめ、CLI ごとに動かし方が違う所（3 か所）だけ手で書く** 形にする計画。

## いま名前が書かれている所

| 種類 | 場所 | 中身 |
|---|---|---|
| 一覧だけ（まとめられる） | `src/agent_workflow/providers.py` | init が探す CLI と起動スクリプトの環境変数 |
| | `src/agent_workflow/llm_identity.py` `KNOWN` | PR の author に使える名前 |
| | `src/agent_workflow/skills_install.py` `SKILL_HOMES` | skill を入れるフォルダ |
| | `src/agent_workflow/workflow_config.py` | `orchestrator_provider` に書ける値 |
| | `src/agent_workflow/orchestrator_queue.py` | orch が割り当てられる CLI |
| | `cross-review/sync_labels.py` `PROVIDERS` | `author:`・`provider:` ラベル |
| | `agent-notify/monitor.sh` | monitor に出す CLI |
| | `cross-review/notify.sh` | レビュー通知を送る相手 |
| | `bin/agent-pr-create`・`bin/agent-workflow-docs-pr` | 名乗りの確認 |
| | `bin/agent-orchestrator-session`・`agent-notify/start-agents.sh:419` | pane に付ける名前 |
| | `cross-review/config.sh` `reviewers_for` | 作者ごとのレビュー担当 |
| CLI ごとに違う（手で書く） | `cross-review/cross-review.sh:499-` | レビューを頼むときのコマンドと引数 |
| | `bin/agent-orchestrator-provider:125-`・`agent-notify/start-agents.sh:635-` | 起動のしかた |
| | `src/agent_workflow/llm_identity.py` `llm_from_env` | 環境変数から本当の LLM を見分ける方法 |

## 進め方（1 つずつ PR）

1. **一覧を 1 か所に**: `agent-notify/providers.conf`（1 行 1 CLI: 名前・コマンド・起動スクリプトの環境変数・skill のフォルダ）。Python は `providers.py` から、シェルは `bin/agent-workflow providers`（名前を 1 行ずつ出す）から読む。上の「一覧だけ」の所をこれに置き換える。動きは変えない。
2. **レビュー担当を自動で**: `reviewers_for` を「作者以外の、入っている CLI」にする（並び順は一覧の順）。
3. **gemini を足す**: 一覧に 1 行、上の「手で書く」3 か所に gemini の分を足す。試験と README の CLI 一覧も。

足すときの確認（3 の後は、これだけで済むはず）:

- [ ] `providers.conf` に 1 行
- [ ] `cross-review.sh` にレビューの頼み方
- [ ] 起動のしかた（orchestrator-provider・start-agents.sh）
- [ ] `llm_identity.py` の見分け方
- [ ] `make check`、`bin/agent-workflow check`、試しに PR を 1 つ作ってラベルとレビューを見る
