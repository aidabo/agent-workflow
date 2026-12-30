# Orchestrator の次の指示

> **設計の歴史:** 今の動き（人の確認は計画の承認と PR のマージだけ、@orch の tick、自動承認の条件）は [workflow.md](workflow.md) の「自動化の約束」 を正本とする。

## 今回の範囲

- `@orch status`を次の指示の読み取り口とし、担当、操作、コピー可能なcommand、人の判断が必要かを返す。
- providerは各応答の後にstatusを再読込し、次の指示を自動で案内する。monitorの常時表示と併用する。
- 未確認review返却を先に調べ、stale taskは人に復旧判断を求める。plan承認・assign・mergeは人の指示を待つ。
- 既存のworker自動割当とassignment fenceを維持し、state変更を伴う自動commandは増やさない。

## 効果確認

1. draft planでは承認commandが表示され、実行されない。
2. stale taskでは復旧判断とtask確認commandが表示される。
3. 未確認review返却では先に結果確認が表示される。
4. provider promptが毎回statusを再読込し、人の判断が必要なcommandを実行しないことをtestする。

## 次の段階

providerが待機中にstate変化だけで新しい案内を送るには、paneへの安全なイベント配信と重複抑制が必要。別PRで、idle判定、受信確認、再送、複数providerへの配信、cross-review中の中断禁止を設計・計測してから実装する。レビューでは代替案と失敗時の運用も提案してもらう。
