# GitHub App 段階導入・検証・停止/rollback matrix（Phase 0）

Status: Phase 0 の設計・検証計画。ここでは test fixture と gate を定義するだけで、GitHub App/Installation/token/private keyを作成・発行・使用せず、本番認証を変更しない。実際の導入は先行 [decision record](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/decision-record.md) の G0/G1 判断と、別high-risk計画の人による承認後に限る。

このmatrixは [権限・認証経路inventory](github-api-permissions-inventory.md)、[token/停止/復旧contract](github-app-token-state-contract.md)、先行 [rate-control contract](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/rate-control-contract.md) と [cost-effectiveness / decision gate](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/cost-effectiveness.md) に従う。rate limit、cooldown、cache、retry deadlineの挙動はrate-control contractを唯一の正本とし、ここでは重複定義しない。

## Release gate と段階導入

| 段階 | Entry条件 | 実施範囲 | Exit条件/evidence | 停止条件 | rollback/次の判断 |
|---|---|---|---|---|---|
| P0: 設計・検証計画 | inventory/state/rollout/cost/rate-controlのrelease boundaryが一致し、Phase 0 docsをcross-reviewする | 文書とfake fixture手順の設計のみ。App、Installation、secret/token、本番auth変更なし | artifact、owner、fixture、G0/G1 gate、未確認事項が追跡できる。G0観測前に必要なthresholdを決める作業と責任者が明記される | release boundary矛盾、欠落したfixture/evidence owner、secret混入の疑い | 文書/evidence planを修正し、docs reviewをやり直す。P0からG0/G2へ自動遷移しない |
| G0: 計測・PAT削減実験 | 観測窓/担当/schema/取得手段が決まり、cost-effectivenessのG0前必須thresholdを実測開始前に人が記入 | 全machine・全API経路の現行PAT基準と削減施策を計測。App、Installation、secret/token、auth切替なし | 全経路の実測、source coverage、review遅延/missed、request budget、削減前後evidenceが揃う | coverage不足、未知の観測窓、threshold超過、品質/鮮度低下 | thresholdを超えた削減変更を元に戻す。G0未完了ならG1判断へ進まない |
| G1: human decision（見送り / App評価へ） | G0完了、cost-effectivenessのG1前thresholdが記入済み、decision recordのRequest budget/Identity/Security/Rollback gateを評価可能 | 人がPAT継続/削減、App評価、段階導入のいずれかを決める。まだApp/Installation/tokenや認証切替なし | 判断者、日付、観測窓、案、threshold、残余risk、撤退条件をdecision recordへ記録。App評価なら別high-risk plan・owner・rollback訓練を承認 | gate未達、測定不能、identity/tenant境界不明、rollback手順/owner/訓練なし | no-go/保留。Phase 0 docs/計測で止める。新たな人の判断なしにG2を開始しない |
| G2: t07の1 repo dry-run（cost planの限定導入） | G1でApp段階導入を選択し、別high-risk plan、security review、secret運用owner、明示された1つのrepo allowlist、rollback担当/目標時間/訓練が承認済み | そのplanで固定した `github_host + installation_id + repository_id` 1組だけ。最初はPR list/detail/review-read/label-read等のread smoke。t07の全REPOSへ広げない。label/comment writeやPR review submissionはdry-runに含めない | repo/Installation/permission/expiry検証、read smoke、rate-control fixture、cache継続、rollback訓練の結果が閾値内。evidenceはredacted | identity不明、scope drift、禁止permission、token expiry/refresh失敗、unexpected API/write、security leak、rate gate違反、rollback失敗 | Broker routeを閉じ、App API送信を止める。cache/task/monitor表示は継続。人が明示rollbackを選んだ場合だけ既存の人のgh authへ切替。G3へ進む判断は別に記録 |
| G3: 複数personal repo / runner / tenant | G2全exit合格、rollback訓練成功、個人ownerが対象repoを明示選択し、permission/repo IDsを固定した追加reviewが完了 | t07のownerが管理する複数個人repoをallowlistに追加。各token requestは明示repo ID subsetに限定 | repoごとのidentity/permission/read smoke、並列/cache/quota fixture、repo間state分離を全件照合。少なくとも1観測窓で事前のSLO/budgetを満たす | allowlist漏れ、repo cross-tenant閲覧、unknown permission、rate-control/secret gate失敗、品質/予算超過 | 影響repoを止め、必要ならG2の1repo境界まで人が戻す。automatic PAT fallbackや一括repo対象化は禁止 |
| Organization repo extension | G3全exit合格、organization ownerの承認/permission grant/repository selection、org security policy確認、secret store/incident owner、org rollback演習の人手evidenceがある | organizationの別Installationとしてselected repositoriesのみ。personal Installationやtenant stateと混ぜない | org account/installation/repo identity、owner approval、least privilege、repo isolation、smoke、rollback結果をorg ownerが確認 | owner approval撤回、selected repo外アクセス、identity/grant drift、tenant漏えい、rollback不能 | org Installation経路を停止し、人が明示rollback/再承認を選ぶ。personal InstallationやPATへ自動切替しない |

G1から先は将来の高リスク実装planの実施案であり、このPhase 0 taskによる許可ではない。各段階のexit evidenceと人の判断をdecision recordへ追記してから次段階を別途承認する。label writeを必要と判断する場合は `Issues: write` の対象endpoint、test repo、test PR、cleanup、rollbackを別の明示gateにし、PR作成、merge、release、webhook、自動merge、Contents writeを許可しない。PR review smokeはreview一覧/statusのreadに限定し、review投稿は行わない。

```mermaid
flowchart LR
  P0[Phase 0 docs + baseline evidence] -->|人がthreshold・担当を記入しevidence準備を確認| G0[G0: PAT measurement + reduction]
  G0 --> G1{G1: human decision<br/>all gates recorded?}
  G1 -->|no-go / TBD| H[Hold or no-go<br/>no App / no auth change]
  G1 -->|App rollout selected| HP[Separate high-risk plan<br/>human approval + rollback rehearsal]
  HP --> G2[G2: t07 one selected repository<br/>read-only dry-run]
  G2 -->|stop / rollback| H
  G2 -->|exit evidence + human decision| G3[G3: selected personal repositories<br/>runner / tenant expansion]
  G3 -->|stop / rollback| G2
  G3 -->|org owner approval + human decision| ORG[Organization Installation<br/>selected org repositories]
  ORG -->|stop / rollback| G3
```

## Smoke と故障fixture matrix

全caseのfixtureは後続high-risk planの隔離test harness/fake GitHub APIで実装する。live GitHubに対して権限不足、期限切れ、rate limit、secret漏えいを意図的に起こす試験はしない。G2のlive dry-runは、G1でApp段階導入が選択され、別high-risk plan・rollback訓練・1repo allowlistが承認済みの場合だけread-onlyで行う。

| ID | 対象/fixture | 検証手順 | 期待結果 | Evidence / gate |
|---|---|---|---|---|
| GHAPP-ROLL-01 | host・Installation・owner・repo IDの正しいbinding | token request前のidentity resolutionとallowlist照合を行う | principal/account/installation/repository IDが一致した1 repoだけ許可。display nameだけで認可しない | sanitized fixture report; G2 entry |
| GHAPP-ROLL-02 | allowlist外repo、同名repo別ID、別tenant repo | PR list相当のrequestを試行する | requestを送らず拒否し、他tenant state/cacheを見せない | denied-operation count + tenant-isolation assertion; G2/G3 |
| GHAPP-ROLL-03 | expected grant、missing permission、extra forbidden permission、installation suspension | issuance responseを差し替えて権限照合 | exact allowed subsetのみ受理。missing/forbidden/driftはGitHub操作前にblocked。`Contents: read/write`, `Pull requests: write`, merge/release/webhook/auto-mergeは拒否 | permission-diff report; G2/G3/organization |
| GHAPP-ROLL-04 | token valid/refresh threshold/expired、refresh timeout、401/403 | fake clockとbroker fixtureでexpiry境界、renewal、失効を再現 | threshold前は検証済みcacheを再利用、threshold後は更新。failure/expired時は対象GitHub childを起動しない。PAT auto fallbackなし | state transition trace (no token); G2 |
| GHAPP-ROLL-05 | PR API read smoke | allowlisted test repoでopen PR list→特定PR metadata/head/base/draft/stateを取得しhead SHAを照合 | list/detailがPR readで成功し、stale cacheだけではfresh review判断を行わない | PR number/headを必要範囲でredactしたresult; G2 |
| GHAPP-ROLL-06 | review read smoke | test PRの既存review一覧/statusをreadし、fixtureのauthor/stateと比較 | review readだけ許可。review submission/comment writeは発生しない | read operation log; G2 |
| GHAPP-ROLL-07 | label read / optional write smoke | PR metadataに含まれるlabelsをread。writeが後続planで必要・承認された場合だけ隔離test PRへ合意済みtest labelを追加/削除 | read metadataはPull requests readで成功。optional writeはIssues writeの明示subsetで成功し、cleanup後に元状態。AppからPR作成/mergeしない | before/after label inventory + human approval record; G3以降の別gate |
| GHAPP-ROLL-08 | primary rate limit `remaining=0` + reset | rate-control fixtureへ応答headerを渡す | 同一主体/resourceのGitHub送信を正本contractのdeadlineまで止める。local task/monitor/cache表示は継続 | gate event、retry_at、cache age; G2/G3 |
| GHAPP-ROLL-09 | secondary 403/429 + `Retry-After`、header欠落/invalid | rate-control fixtureでheaderあり/なしを分けて再生 | `Retry-After`、reset、bounded fallbackとsingle probeはrate-control contract通り。別のtoken-stateや手動pauseへ誤分類しない | sanitized gate trace; G2/G3/organization |
| GHAPP-ROLL-10 | cache hit/stale/missing + GitHub unavailable | GitHub adapterを停止しPR snapshotをfresh/stale/missingで与える | monitor/@orch/task state/cache表示は継続しage/sourceを表示。stale/missingを空PRや現行head evidenceとして扱わずwrite/reviewを止める | snapshot age + no-write assertion; G2 |
| GHAPP-ROLL-11 | synthetic canary credentials/Authorization header | fake broker/child/GitHub endpointへ無効な合成値だけを渡し、argv、shell history、stdout/stderr、application logs、state、review artifact、repo diffをscan | private keyはbroker/secret-store境界、tokenは子process envとGitHubへのAuthorization transportにだけ存在。argv/history/log/state/review/docs/evidenceにはtoken・header・body・hash/raw responseを残さない | scanner outputは値を含めずpass/failと場所カテゴリのみ; 各stage entry |
| GHAPP-ROLL-12 | broker unavailable、secret ref invalid、identity unknown、permission denied | broker/API adapterの各故障を注入 | 対象GitHub operationだけ止まり `blocked` + 非空`next_action`。task/plan/cache表示は続く。自動再試行/別credential fallbackをしない | state/audit event IDs、operation count=0; G2 |
| GHAPP-ROLL-13 | human repair/retry and explicit rollback | synthetic errorを修復後、人の明示retryを実行。別caseでhuman-approved PAT rollbackを選択 | retry後はidentity/scope/grant/expiry再検証してから許可。rollbackは別actor/reason/time/targetを監査し、承認なしPAT fallbackなし。task resumeも別の明示操作 | redacted actor/reason and state transition evidence; G2→G3 gate |
| GHAPP-ROLL-14 | App token boundary | `agent-pr-create`, docs `git push`, cross-review `git fetch`のrouteをfixtureで観測 | 既存の人のgh/Git認証を保ち、App `GH_TOKEN`がそれらへ注入されない。AppへContents read/writeやPR writeを要求しない | environment-boundary assertions; every stage |

Rate-controlのcase 08–10は [先行rate-control contract](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/rate-control-contract.md) の状態名、期限、probe、cache表示を参照する。本matrixはGitHub App identity/scope/token故障が同gateと直交することだけを追加検証する。現行header handlingの未実装状態はinventoryの現状記述を維持し、Phase 0でコード修正しない。

## Stop、recovery、rollback操作

| Trigger | 即時動作 | 人に表示する情報 | 再開条件 |
|---|---|---|---|
| unknown identity / allowlist外 / permission drift | 該当API operationを送信前に拒否。scope外repoを広域停止しない | host、installation/account、repository ID、operation、policy mismatch category、cache age、具体的な`next_action` | owner/adminがmapping/grantを修復し、人が明示retry。再照合成功後に対象taskを別途resume |
| token expiry/refresh failure、401、revocation | App token routeのみblocked。古いtokenでの操作とPAT自動fallbackは禁止 | token state/期限、停止scope/reason、次回 retry policy、recovery owner | credential/Installation修復後の明示token retryが成功し、task resumeも人が明示 |
| primary/secondary rate limit | GitHub API送信を正本rate-control contractに従いcooldown。token state/task lifecycleは別記録 | rate gate/retry_at/cache/recovery actor | reset/Retry-After後のprobe成功をrate-control contractが確認。manual pause/blocked taskは自動解除しない |
| suspected secret leak / unexpected write / tenant leak | 対象broker/API routeを閉じ、credential revoke/rotation要否をsecurity ownerへ上げる。evidenceをredactして保全 | event ID、対象component/scope、漏れたcategory、owner、封じ込めnext action（secret値は出さない） | security ownerのincident closure、credential repair、fixture再試験、人のresume承認 |
| SLO/budget/rollback threshold超過 | 拡張を停止し、直近の承認済みstageまで人が戻す | stage、観測窓、threshold/evidence、影響repo、rollback owner | cost/quality evidence再評価と新しい人のgate判断 |

Rollbackは既存PAT credentialへ自動fallbackする処理ではない。human ownerがApp route停止を確認してから、許可された既存のhuman `gh` auth routeを明示選択する。task `paused/blocked`からのresume、credential mode変更、Installation scope変更は別々に監査し、cancelled/done taskは再開しない。

## Phase 0完了とhigh-risk引継ぎ

Phase 0は以下を満たした状態でdocs cross-review可能にする。これはApp導入Goではない。

1. inventory、state contract、rollout matrix、cost/measurement、decision record、rate-control source of truthが同一のrelease boundaryを示す。
2. fixture/手順/evidence/owner/stage gateが追跡でき、未取得実測・TBD threshold・t01/cw110の手動停止など未確認事項を成功扱いにしない。
3. workflow docs成果物PRのcross-reviewを完了し、review reportと人の判断/保留理由を追跡できる。
4. decision recordのG0計測結果とG1の人の判断が未記入なら本実装を開始しない。判断後もtoken broker、monitor control plane、secret store、installation、組織rollout、write operationは別high-risk planと人の承認に送る。

引継ぎplanには実測baseline、target thresholds、repository IDs/tenant owner、permission endpoint表、secret-store owner/rotation、token/cache/gate contract、audit schema、test fixture、rollback owner/time/training、incident手順、残余risk、明示rollbackの判断主体を含める。未決の閾値は人が観測前に決める必要があるものと、G1判断までに決めればよいものを区別してdecision record/cost-effectivenessへ記録する。
