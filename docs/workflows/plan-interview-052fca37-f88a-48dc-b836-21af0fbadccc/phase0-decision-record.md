# Phase 0 decision record（GitHub App）

## 現在の判断

**App導入判断: 保留。** このworkflow planはdocs/計測計画を作成しreviewするため承認されているが、そのplan approvalをApp導入のGoと解釈しない。先行 [decision record](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/decision-record.md) のG0計測およびG1のhuman decisionは、この資料作成時点では導入可否を確定した根拠にならない。計測値、threshold、判断者、観測窓が揃うまでは「導入」「見送り」「段階導入」のいずれも決定済みにしない。

| Decision field | 記録 |
|---|---|
| workflow plan approval | approved（docs/review作業の範囲） |
| GitHub App rollout decision | 保留。G0/G1 evidence待ち |
| plan draft PR #242 | merged。remoteで確認済み。canonical cross-review metadataはCodex reviewer不足の`needs_human`であり、mergeをreview承認とみなさない |
| decision owner/date | G1判断時に人が記録。現時点では未記入 |
| measurement window / machine / repo / tenant | 先行inventoryに従って全対象を記録。t01/live設定、観測外期間等の未確認を成功扱いしない |
| thresholds / request budget | `cost-effectiveness.md` のG0前・G1前基準。実測を始める前に必要項目を記入 |
| residual risk / rollback owner / target time | G1判断前に人が記入し、G2前のrollback訓練で確認 |
| allowed work now | docs統合、secret-free fixture設計、別成果物PRのcross-review準備 |
| excluded work now | App/Installation/secret/token作成、permission grant、auth切替、production操作、Webhook、auto-merge、Contents write、本実装 |

## 引継ぎ判断順

| Gate | 判断/evidence | 未達時 |
|---|---|---|
| P0-GATE-01 | Phase 0 docs/diagram/matrixのreview可能性、全machine/API経路の計測、G0/G1前threshold、Identity/Security/Request budget/Rollback gateとdecision log | 保留。Phase 0から本実装へ自動移行しない |
| G0 | PAT運用baselineと削減前後のrequest/hour、source coverage、review detection latency/missed、marker到達、failure、budget headroom | 観測不足やthreshold超過施策を修正/除外し、G1判断を保留 |
| G1 | 人が「見送り」「PAT削減継続」「App評価/段階導入」を選び、判断者/日付/観測窓/対象/threshold/残余risk/撤退条件を記録 | App評価を選ばなければ本実装planを作らない。未決事項があれば保留 |
| G2+ | App評価が選ばれた場合も別high-risk plan、cross-review、secret/identity/rollback owner、rollback訓練成功を前提に、1repo→複数repo→org repoへ個別gateで進む | 直近承認stageへ人がrollback。PATへの自動fallbackは禁止 |

G0/G1の正式条件は先行 [cost-effectiveness](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/cost-effectiveness.md) と [decision record](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/decision-record.md) が正本。このファイルは決定を先取りせず、その未決状態とPhase 0 artifact reviewの受け渡しだけを記録する。rate limit/cooldown/cacheの仕様は先行 [rate-control contract](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/rate-control-contract.md) に委ねる。

## 未決事項 / 後続high-risk planへ渡す項目

- 全machine / process / repo / operationの十分な観測窓、t01と他machineのlive configuration、停止中の観測外範囲、PATの他用途。
- G0前のquality/request-budget thresholdsと、G1前の運用費・rollback時間・訓練成功条件。TBDは人が所定gate前に決める。
- 実際に対象とするrepository IDs、Installation owner、organization approval、tenant mapping、secret store/rotation/on-call owner。
- Token broker、`GH_TOKEN` subprocess boundary、cache isolation、rate-control shared gate、audit redaction、permission scope、PR/comment/label endpointsの実装・test evidence。
- G2 1repo dry-run、G3 personal repo/runner/tenant拡張、organization repo extensionそれぞれのentry/exit/stop/rollback結果と人の承認。
- Explicit human PAT rollbackのactor/reason/time/target、運用担当、既存human authの可用性。automatic fallbackは許可しない。
- Unexpected write、identity/permission drift、tenant leak、secret exposure、shared store/rate-control failureのincident containmentとreviewed recovery evidence。

## Artifact PR / review record

- この表をPR/review状態の正本とする。`workflow.json.docs_pr`は計画草案PR #242のみを示す。artifact PR #284/#286をmanifestへ手動追加しても、`agent-status workflow-artifacts`の再生成時に消えるため、追跡情報はこのdecision recordに記録する。

| Role | PR / state | Reviewed HEAD / review state | Next actor |
|---|---|---|---|
| Plan approval docs | #242 MERGED | canonical cross-review metadataはCodex reviewer不足の`needs_human`。mergeをreview承認とみなさない | 人が不足reviewをどう扱うか判断。#242 branchは再利用しない |
| Initial Phase 0 artifacts | #284 MERGED (2026-12-30 09:15:18 UTC) | `762db2397ef3d9bbd2a08cc3a3c69403919a8432`。Claude/DeepSeek CHANGES_REQUESTED、Codex未review | このmergeをPhase 0完了としない |
| Corrected artifact follow-up | [#286 OPEN](https://github.com/aidabo/agent-workflow/pull/286) | Last completed review HEAD `c8f1f4131b062a85b99ee4679255310468f6ec21`: Claude APPROVE、DeepSeek APPROVE、Codex pending。さらにdocsを更新したため、現HEADは全reviewer再確認待ち | Claude/DeepSeek/CodexがPRの最新HEADをreview。全必要reviewが同一HEADで揃うまでmerge-readyにしない |

- #284の指摘は#286で修正済み。新しい指摘があれば#286のbranchで対応し、HEAD変更後は全reviewerの結果を取り直す。
- 秘密値やtokenを記録しない。human dispositionと残余riskは不足reviewの扱いを人が判断した後に追記する。
- PRのmergeは人の操作とする。本taskはPR作成・review追跡を準備し、mergeを実行しない。
