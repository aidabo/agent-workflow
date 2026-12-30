# Phase 0成果物とreview gate

このworkflow plan（`plan-interview-052fca37-f88a-48dc-b836-21af0fbadccc`）の承認は、Phase 0 docs作成・reviewを進める承認であり、GitHub App導入や本番認証変更のGoではない。成果物はこのworkflow directoryに集約し、計画草案PR #242のbranchを変更・再利用せず、別branch・別PRでcross-reviewする。

**現在地:** #284のreview指摘はfollow-up #286で修正済み。Claudeは#286のHEAD `c8f1f413`をAPPROVE。DeepSeekとCodexの同一HEADレビュー待ち。全reviewerの結果は[decision record](phase0-decision-record.md)を正本とする。レビュー完了後に別途G0計測、G1の人による判断へ進む。plan approvalはApp rollout承認ではない。

## 成果物一覧

| 成果物 | 内容 / 正本 | 対応task |
|---|---|---|
| [plan.md](plan.md) | 承認済みworkflow plan snapshot、scope、完了条件 | workflow plan |
| [summary.md](summary.md) | 要件、境界、全taskとacceptance criteria | workflow plan |
| [task-plan.md](task-plan.md) | task dependency、owner/status、evidence link | workflow plan |
| [verification-matrix.md](verification-matrix.md) | ACごとのtest ID、fixture、evidence、owner、release gate | workflow plan |
| [github-api-permissions-inventory.md](github-api-permissions-inventory.md) | 現行GitHub API/auth経路、将来の最小permission、拒否scope、personal/org Installation境界 | `ghapp-phase0-inventory` |
| [github-app-token-state-contract.md](github-app-token-state-contract.md) | token broker/expiry、`GH_TOKEN`/secret境界、停止・復旧、monitor/@orch表示 | `ghapp-phase0-state-contract` |
| [github-app-rollout-verification-matrix.md](github-app-rollout-verification-matrix.md) | G0/G1/G2/G3段階導入、fixture、stop/rollback、high-risk引継ぎ | `ghapp-phase0-rollout-matrix` |
| [phase0-decision-record.md](phase0-decision-record.md) | このPhase 0の決定状態、未決事項、review/引継ぎgate | `ghapp-phase0-docs-pr` |
| [先行decision record](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/decision-record.md) | 現行PAT計測後のGo/no-go gateと判断logの正本 | 先行plan |
| [先行rate-control contract](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/rate-control-contract.md) | primary/secondary limit、cooldown、retry deadline、probe、cache継続の正本 | `monitor-rate-control` |

`verification-matrix.md` はこのdirectory内の成果物と先行planのgateを結び付ける。`workflow.json.docs_pr`はplan承認ゲート用PR #242だけを示す。実成果物PR #284/#286とreviewer別の状態は[decision record](phase0-decision-record.md)を正本とする。#284は未解決指摘とCodex review不足のままmergeされたため、修正後の#286でcross-reviewを完了させる。

## Phase 0のrelease boundary

Phase 0は現行経路の調査、計測、docs/diagram、fake fixtureと将来の検証計画、判断logの作成だけを行う。次を含めない。

- GitHub App登録、個人/組織Installation、permission grant変更
- private key/secret/token発行、secret store作成、credential切替
- production repo/worker/monitor認証変更、Webhook、auto-merge、merge/release、`Contents: write`
- G0/G1のGo判断を飛ばした本実装または実repoへのsmoke/write

Token値、private key、Authorization header、raw token response、secret store valueをdocs、repository、log、review report、artifactへ記録しない。fixture secretは無効なsynthetic valueに限定し、検出時も値を出力しない。

## Phase 0完了条件とPR review

1. このindexに列挙したdocsが同じrelease boundaryを持ち、test ID/evidence/owner/release gate間に矛盾がない。
2. 各ACの必要cross-reviewが同じ実成果物PRの同一reviewed HEADに揃い、reportで対応済み/保留を確認できる。#242のplan review metadataを実成果物PRのreviewとして流用しない。
3. merge前に不足review・changes requestedを解消し、reviewed HEADを記録する。Phase 0の完了は実成果物PRのcross-reviewが揃った後に判定する。人のPR mergeはその後の別操作で、このtaskでは行わない。
4. G0測定とG1の人のGo/no-go判断が完了していない限り、このdocs PRを根拠にApp実装へ進まない。

このtaskが準備するのはplan approve後の実成果物用branch/PRであり、PRのcross-reviewが完了する前にPhase 0をdone扱いにしない。
