# Verification matrix

| ID | Acceptance criterion | Test ID | Fixture | Expected result | Evidence path | Owner | Release gate |
|---|---|---|---|---|---|---|---|
| AC-01 | 現行API操作と必要権限の一覧がdocsにある | GHAPP-INV-01 | GitHub API呼出し元一覧、endpoint、将来のApp permission、scope、失敗時挙動を照合 | 各現行API経路が表にあり、Checks API未使用とPR作成/push/fetchの既存認証境界も区別される | [github-api-permissions-inventory.md](github-api-permissions-inventory.md) | ghapp-phase0-inventory | Phase 0 docs cross-review。App作成/Installation/secret/token発行・切替・本番認証変更なし |
| AC-02 | 認証・token・停止・復旧の状態機械diagramがある | GHAPP-STATE-01 | Token issuance/refresh/expiry/error/recovery state transitionを照合 | PAT自動fallback禁止、human-authorized rollback、renewal失敗時の停止条件が図に含まれる | [github-app-token-state-contract.md](github-app-token-state-contract.md) | ghapp-phase0-state-contract | Phase 0 docs cross-review。token発行/切替/本番変更なし |
| AC-03 | monitor/@orchの表示契約とnext_actionが定義される | GHAPP-STATE-02 | monitor field tableとtask lifecycle mapping | auth principal/Installation/repo/expiry/reason/retry/recoveryがsecretなしで確認でき、`next_action`はnon-empty | [github-app-token-state-contract.md](github-app-token-state-contract.md) | ghapp-phase0-state-contract | Phase 0 docs cross-review。rate-limit表示は先行rate-control contractを参照 |
| AC-04 | rate limit・cache・cooldownの検証手順がある | GHAPP-STATE-03 | Token failure、cache continuity、rate-control gateの直交性を照合 | GitHub操作のみ停止し、cache/state表示を維持。rate limit/reset/Retry-Afterの正本を重複定義しない | [github-app-token-state-contract.md](github-app-token-state-contract.md) | ghapp-phase0-state-contract + monitor-rate-control | Phase 0 docs cross-review。app auth実装は別high-risk plan |
| AC-05 | 段階導入のentry/exit/rollback条件がある | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-06 | 計画草案の workflow docs PR（#242）が review 用として作成され cross-review 可能であり、実成果物は plan approve 後の別 branch・別 PR で cross-review されることが明記される | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-07 | 先行 decision-record の計測結果と Go/no-go 判断を引継ぎ条件とし、monitor-rate-control を正本とする重複解消、Phase 0 完了条件、後続 high-risk 本実装計画への引継ぎが明記される | TBD | TBD | TBD | TBD | TBD | TBD |
