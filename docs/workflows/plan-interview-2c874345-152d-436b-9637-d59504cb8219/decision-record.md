# Decision record: GitHub App Phase 0

## Decision

まず現行PAT運用のrequest発生源・削減効果・停止/再開・tenant境界を計測し、GitHub Appはその結果を基に「導入」「見送り」「段階導入」のいずれかを人が決める。Phase 0では本番認証を変更しない。

## Rationale

- 費用対効果の同一基準の比較表、拡張見積り、撤退条件、high-risk 計画への引き継ぎ条件は [cost-effectiveness.md](cost-effectiveness.md) に記録する。
- Appへ移行しても、複数machine・repo・pollingが不要なrequestを発生させればrate limit問題は残る。
- Installation単位の権限・quota境界、token broker、secret運用、Webhook endpointの継続運用コストを先に比較する必要がある。
- rate limit中もmonitor/@orch・task追跡・cache表示を継続し、GitHub操作だけをcooldownする既存契約を維持する。

## Go / no-go gate

| Gate ID | Gate | 導入へ進む条件 | 見送り/延期条件 |
|---|---|---|---|
| P0-GATE-01 | Phase 0完了・high-risk planへの引き継ぎ | AC-01/02の全machine・全経路の実測が揃い、G0前の判断基準は計測前に、G1前の判断基準はG1判断前にすべて記入済み。人が判断ログに判断者・日付・観測窓・採用案・しきい値・残余risk・撤退条件を記録し、以下4 gateを確認する | 測定範囲・基準・decision log・いずれかのgateが未完了なら判断保留。Phase 0から本実装へ自動移行しない |
|  | Request budget | 現行計測でPAT共有が将来規模の予算を超え、削減だけでは不足 | 削減・cache・cooldownで予算内に収まる |
|  | Identity | installation/repository/tenantの正本とreview leaseが定義済み | machine labelに依存している、またはtenant境界が曖昧 |
|  | Security | 最小権限、short-lived token、secret保管、失敗時停止/復旧が検証可能 | private key/secretの保管責任や復旧手順が未確定 |
|  | Rollback | G1→G2 前に、明示的 PAT へ戻す手順・担当・cache/cooldown 維持方法と訓練計画が設計レビュー済み。G2 の本番認証切替前に訓練を成功させ、G3 へ進む前にも結果を確認する | 手順・担当・訓練計画が未確定、GitHub 操作だけを停止できない、または本番認証切替前の訓練に失敗 |


## Decision log

**判断: 人の例外判断として、GitHub App は作らず現行の PAT 運用を続ける（暫定の見送り）**

P0-GATE-01 は**通過していない**（全 machine・全経路の実測と G0 前基準の事前記入が揃っていない）。本来の扱いは「判断保留」だが、下の使用量を見て人が「今は App を作らない」と決めた。gate を通った見送りではなく、gate の外での例外判断として記録する。App へ進むときは、この gate を改めて満たす。

| 項目 | 内容 |
|---|---|
| 判断者 | リポジトリ所有者（人）。monitor の `o` キーで一度「次へ進んで」と答えたあと、下の実測を見て「見送り」を選んだ |
| 判断日 | 2026-12-31 |
| 観測窓 | S7 計測 2026-12-30 11:37 〜 2026-12-31 10:13 JST（22.6 時間・記録 259 回・抜け 0 回）。計画の「24 時間以上」に届かない**参考値**（人がこの時点で判断したため）。本番の 1 machine（WSL）、共有 PAT 1 本、監視対象 repo すべて |
| 実測 | REST（core、上限 5000 回/時）: 1 時間の平均 1363 回（27%）、最大 3463 回（69%）。graphql（上限 5000 点/時）: 平均 13 点、最大 87 点 |
| 採用案 | PAT 継続（暫定）。G1 の判断ではない（G0 未完了・G1 前基準も未記入）。参考として、最大の時間でも残り 31% あり、削減なしで予算内だった |
| 判断基準の扱い | G0 前必須の基準（検知遅延・missed など）は計測前に記入されていなかった。そのため本計測は G0 の削減実験ではなく、使用量の確認として扱う。App を作らないので、G0〜G4 の基準記入は見直し時に行う |
| 残余 risk | 1 machine・1 PAT の計測。runner・repo・開発者が増えると使用量は増える。PAT は個人に結び付き、組織 repo への移行時に権限の境界が粗い |
| 見直す条件（撤退条件の代わり） | いずれかが起きたら、この記録を元に App の評価（G1）をやり直す: ① 1 時間の最大が 4000 回（80%）を超える日が出る ② rate limit に当たり cooldown が働く ③ 組織 repo への移行・複数開発者での運用を始める |

App 計画（plan-interview-e6ee7a3b-…）の task 5 件は、この判断を理由に 2026-12-31 に state 上で取り消し済み（`lifecycle_status=cancelled`、`next_action` に理由、元の状態は `previous_state`）。task の正本は state で、その計画の task-plan.md / summary.md は作成時の写しのため更新しない。見直すときは、task ごとに `agent-status task-track --task-id <id> --lifecycle-status continue --next-action '<次にやること>'` で戻すか、計画を作り直す。

## Release boundary

Phase 0の成果物は設計・計測・検証matrix・diagram・判断記録のみ。導入を選択した場合は、token broker、monitor/@orch control plane、Webhook receiver、段階rolloutを別のhigh-risk計画として作成し、各taskのdocs/diagram・テスト・rollback evidenceをreviewしてから実装する。
