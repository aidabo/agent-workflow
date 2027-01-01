# 新しい AI の CLI を足す（gemini など）

今は claude・codex・deepseek の名前がたくさんの所に書かれていて、足すときに漏れやすい。
**名前の一覧は 1 か所にまとめ、CLI ごとに動かし方が違う所だけ手で書く** 形にする計画。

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
| | `bin/agent-pr-create`・`bin/agent-workflow-docs-pr` | 名乗りの確認 |
| | `bin/agent-orchestrator-session` | orch に使える名前 |
| | `agent-notify/start-agents.sh:419` `provider_command_matches` | cli と起動コマンドの組み合わせの確認 |
| | `bin/agent-orchestrator-adapter`（`PROVIDERS`） | interview などを頼める CLI |
| | `agent-notify/status.py:319` | 見分けられる provider の名前 |
| | `bin/agent-workflow`（`tag-pane`） | pane の印に使える名前 |
| | `src/agent_workflow/status.py`（docs-pr の確認） | 計画の docs PR を作れる名前 |
| | `cross-review/status.py`（既定のレビュー担当・足りない担当） | monitor のレビュー欄 |
| | `cross-review/install.sh`（`reviewers_for` を確かめる一覧） | cron の確認 |
| | `cross-review/cross-review.sh`（`--author` の形） | 作者の名前の確認 |
| | `cross-review/config.sh` `reviewers_for` | 作者ごとのレビュー担当 |
| CLI ごとに違う（手で書く） | `cross-review/cross-review.sh`（起動スクリプトの判定・レビューを頼むコマンドと引数・結果の読み方） | レビューを頼む |
| | `cross-review/live.py`・`cross-review/status.py`（出力のイベントの読み方） | レビュー中の様子 |
| | `cross-review/notify.sh`（`pane_is_idle` の入力欄と作業中の表示）・`agent-notify/status.py` `classify` | 手すきの pane の見分け |
| | `src/agent_workflow/provider_wrapper.py`（CLI ごとの分岐・`AGENT_WORKFLOW_*_COMMAND`） | interview や計画を頼む |
| | `bin/agent-orchestrator-provider:125-`・`agent-notify/start-agents.sh:635-` | 起動のしかた |
| | `src/agent_workflow/llm_identity.py` `llm_from_env` | 環境変数から本当の LLM を見分ける方法 |

## 進め方（1 つずつ PR）

1. **一覧を 1 か所に**（済み・#319）: `agent-notify/providers.conf`（1 行 1 CLI: 名前・コマンド・起動スクリプトの環境変数・skill のフォルダ）。Python は `providers.py` から、シェルは `bin/agent-workflow providers`（名前を 1 行ずつ出す）から読む。上の「一覧だけ」の所をこれに置き換える（`cross-review/notify.sh` は置き換えず、#320 で provider を名前で比べる形にした）。動きは変えない。
2. **レビュー担当を自動で**（済み・#319）: `reviewers_for`（`providers.py`）が「作者以外」を一覧の順で返す。gemini は入っているときだけ。
3. **gemini を足す**（この PR）: 一覧に 1 行、上の「手で書く」の所すべてに gemini の分を足す。試験と README の CLI 一覧も。

足すときの確認:

- [ ] `providers.conf` に 1 行
- [ ] `cross-review.sh` にレビューの頼み方と結果の読み方、`live.py`・`cross-review/status.py` に出力の読み方
- [ ] `provider_wrapper.py` に interview・計画の頼み方
- [ ] 起動のしかた（orchestrator-provider・start-agents.sh）
- [ ] `llm_identity.py` の見分け方
- [ ] `make check`、`bin/agent-workflow check`、試しに PR を 1 つ作ってラベルとレビューを見る
