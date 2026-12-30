# GitHub App token・停止・復旧契約（Phase 0）

Status: Phase 0 design contract; not implemented. GitHub App、Installation、private key、Installation token、token brokerは作成・導入していない。現行の認証経路は [GitHub API permissions inventory](github-api-permissions-inventory.md) を正本とする。この文書は将来の別 high-risk implementation plan に渡す契約である。

## 境界と不変条件

1. Token brokerだけがGitHub App private keyをsecret storeから参照し、Installation tokenを要求する。private keyはworker、monitor、`gh` subprocessへ渡さない。
2. Brokerは呼び出し元、GitHub host、`app_id`、`installation_id`、installation account、immutable `repository_id`、workflow tenant、permission policyの組をallowlistと照合してから発行する。token requestには対象repository IDと必要なpermission subsetを明示する。
3. 発行応答の`expires_at`、repository scope、permissionsを期待値と照合する。不足・余分な禁止権限・不一致は拒否し、対象App API操作を開始しない。tokenの値/JWT/hashをstateに保存しない。
4. Brokerは必要な1回のallowlisted API呼出しに限って`GH_TOKEN`を子`gh api`プロセスの環境へ設定する。child環境では他のtoken override変数（`GITHUB_TOKEN`、`GH_ENTERPRISE_TOKEN`等）を除去し、hostは明示する。token値はargv、shell history、config、temp file、stdout/stderr、monitor、review、監査logに出さず、child終了時に環境を破棄する。worker全体、login shell、tmux sessionへexportしない。
5. `GH_TOKEN`がセットできない場合、preflight失敗時、またはscope検証に失敗した場合は、child processを起動しない。`GITHUB_TOKEN`、保存済み`gh auth`、PAT、別Installationへの暗黙fallbackは禁止。
6. `bin/agent-pr-create`のPR作成、`bin/agent-workflow-docs-pr`のgit push、`cross-review/cross-review.sh`のgit fetchは、inventoryで定めた既存の人の`gh`/Git認証経路に残す。App tokenへ流さない。
7. App token/cache/permission stateはtenant stateから分けて保持する。token cacheはbrokerのvolatile memoryに限り、非secretなidentity/scope/expiry/stateを監査・表示する。

GitHub App Installation access tokenの有効期間は1時間で、token requestでrepository IDsとpermissionsをさらに絞れる。[Installation token generation](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app)。GitHub CLIは`GH_TOKEN`等の環境変数tokenを保存済みcredentialより優先するため、tokenが無い状態でCLIを起動しないfail-closed preflightが必要。[GitHub CLI authentication](https://docs.github.com/en/github-cli/github-cli/authenticating-with-github-cli)

## Token brokerの契約

| 項目 | 契約 |
|---|---|
| Token identity/cache key | `github_host + app_id + installation_id + installation_account_id + repository_id set + permission subset + policy_version`。tenant/taskはcaller authorizationに使い、別tenantのstate/cacheを共有しない |
| Reuse | `expires_at`がrefresh thresholdより先で、Installation membershipとgrant/policy fingerprintが有効な場合だけmemory cacheのtokenを再利用する。token発行APIをrequestごとに呼ばない |
| Expiry threshold | 期限前10分をprovisional defaultとする。閾値に入ったら`expiring`として新規operationを止め、refreshを始める。実装時は `max(configured_minimum, API request deadline + broker P99 latency + clock-skew margin)` を満たす値へ検証調整する。既定値と判断根拠を監査可能にする |
| Refresh | `expiring`からrefreshを開始し、新しいtokenを発行・scope検証した後にcacheを置換する。発行中は同じscopeの並列refreshをsingle-flightでまとめる |
| Refresh failure | 新tokenを検証できなければstateを`error`にし、そのscopeのApp API操作を止める。古いtokenがまだ有効でもこの契約では新規operationに使わない。既存cache/stateの読取とmonitor描画は継続する |
| Expiry/revocation | `now >= expires_at`ではtokenをchildへ渡さない。HTTP 401、Installation suspension/revocation、identity mismatchは原因を分類し`error`または`expired`へ遷移する。原因不明の401を新token発行の無限retryにしない |
| Permission failure | endpoint permission不足やrepo scope不一致は`error`とscope限定のpermission blockにする。単なる403をrate limit扱いしない。他repo/operationへ影響を拡張しない |
| Rate limit / timeout | Token発行APIもGitHub APIのrate-control対象。待機期限、`Retry-After`、`x-ratelimit-reset`、probe、cache表示は先行[monitor-rate-control contract](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/rate-control-contract.md)を正本にし、本資料で二重定義しない。現行実装はresponse header対応未実装 |
| Revoke/rollback | App pathを停止した後、authorized humanがinstallation/grant/secret referenceを修復するか、別途承認された手動rollbackを選ぶ。PATを自動fallbackに使わない |

### Token state machine

```mermaid
stateDiagram-v2
    [*] --> error: 初回発行 / preflight失敗
    [*] --> valid: brokerがtokenを発行しscope/expiryを検証
    valid --> expiring: now >= expires_at - refresh_threshold
    expiring --> refreshing: brokerがrenewal開始
    expiring --> expired: expires_at到達
    refreshing --> valid: 新token発行・scope検証成功
    refreshing --> error: 発行失敗 / permission mismatch / identity mismatch
    refreshing --> expired: expires_at到達前にrenewal未完了
    valid --> expired: expires_at到達またはtokenが期限切れ
    valid --> error: revocation / suspension / 401 / permission failure
    expired --> refreshing: 人の復旧後に明示retry
    error --> refreshing: 人が原因を修復し明示retry
    error --> pat_rollback: 人が別途承認したrollbackを選択
    expired --> pat_rollback: 人が別途承認したrollbackを選択
    pat_rollback --> [*]: App token routeを停止し承認済みの別auth modeへ切替
```

`expiring/refreshing`中は同じscopeの新規App API操作をqueue/waitさせ、期限が近い旧tokenで並行送信しない。refresh失敗後は再試行を自動で重ねず、rate-limitの場合だけ先行rate-controlのcooldown/probe policyへ渡す。permission/auth errorは`error`のまま人の復旧を待つ。

## `GH_TOKEN` / secretの受渡し図

```mermaid
sequenceDiagram
    participant Caller as allowlisted API caller
    participant Broker as token broker
    participant Store as secret store
    participant GH as GitHub API
    participant Child as one gh api child process
    Caller->>Broker: host, tenant, repo_id, operation
    Broker->>Broker: Resolve allowlist + expected permission subset
    Broker->>Store: Read private key by secret reference
    Store-->>Broker: private key (broker memory only)
    Broker->>GH: Mint token for installation + repo IDs + permission subset
    GH-->>Broker: token + expires_at + repos + permissions
    Broker->>Broker: Verify response scope, grants, expiry
    Broker->>Child: exec allowlisted gh api with process-scoped GH_TOKEN
    Child->>GH: One authorized API request
    GH-->>Child: response
    Child-->>Broker: status + redacted response metadata
    Broker->>Broker: discard child env/token references; audit metadata only
    Broker-->>Caller: operation outcome (never token value)
```

Brokerの許可操作表は[permissions inventory](github-api-permissions-inventory.md)の将来App permission列に一致させる。`GH_TOKEN`の値やtoken response全体を通常ログへ記録しない。response bodyはoperation callerへ必要最小限だけ返し、Authorization/header/secret fieldをredactする。subprocess起動時はshell tracingを無効にし、tokenをcommand argumentへ置かない。child環境の`GH_TOKEN`が欠落したときは`gh`の保存済みcredentialへ落ちる可能性があるため、credential fallbackを許さずoperationをfail closedにする。

## Token failureとtask lifecycleの分離

`token_state`, `github_api_gate`, `permission_block`, `manual_pause`, `task lifecycle`は別々のstateである。rate-limit cooldownをtoken expiryやtask pauseへ変換しない。すべてのtask lifecycle stateに空でない`next_action`を要求する。既存lifecycle仕様は[rate-control contract](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/rate-control-contract.md)を正本にする。

| Task lifecycle | GitHub App token/APIの扱い | `next_action` |
|---|---|---|
| `continue` | token validなら通常操作。rate-limit cooldown中は同contractの期限/probeに従い、task自体はcontinue | 次の通常作業またはrate-controlが指定したprobe/retry |
| `paused` | 人の停止指示を優先し、tokenがvalidでもtask由来のGitHub操作をしない | 人が停止理由と再開条件を確認する方法 |
| `blocked` | issuance failure、expiry、permission/identity mismatchで対象operationを停止。cache/state readとmonitor表示は継続 | 人が修復する対象（Installation、repo scope、permission grant、secret ref等）と確認方法 |
| `cancelled` | 終端。token更新・API操作・自動resumeなし | cancellation記録を残し、再開は新しい明示taskから行う |
| `done` | 終端。token更新・API操作・自動resumeなし | 完了結果/evidenceを読む方法 |

Auth failureが一つのrepo/operationに限られる場合はそのscopeだけを止める。token issuance/credential identity全体のfailureは同じInstallation credentialを使うoperationを止める。いずれの場合もローカルtask追跡、既存PR snapshot/cacheのage付き表示、plan/workflow summaryは継続し、stale dataを現行headとしてreview/write判断に使わない。`paused/blocked/cancelled/done`からtoken発行成功だけでlifecycleを自動再開しない。

### 復旧・再開順

1. Monitorが停止scopeと原因を表示する。人は該当Installation、repository selection、permission grant、account mapping、secret referenceのいずれかを確認・修復する。secret値は表示しない。
2. Authorized humanが明示retryを指示する。brokerはallowlist、Installation membership、account identity、permission policyを再照合し、tokenを再発行してresponse scope/expiryを検証する。
3. rate-limit gateが閉じている場合は先行rate-control契約がprobeを制御する。tokenの再発行成功だけでquota cooldownを解除しない。
4. `valid`を確認した後、blocked/paused taskはhumanがtask lifecycleを明示resumeする。`cancelled/done`は自動復旧対象外。
5. PAT等への切替は別のhuman-authorized rollback。認証mode、対象repo、actor、reason、時刻を記録し、App tokenの失敗を理由に自動選択しない。

## Monitor / `@orch`表示契約

| Field | 表示内容 | Secret扱い |
|---|---|---|
| `auth_mode` / `credential_kind` | `github_app_installation`、明示rollback時は`human_gh`等。現行は`human_gh` | token値なし |
| `github_host`, `app_id` | hostとApp識別子 | public identifier。秘密ではない |
| `installation_id`, `installation_account_id`, `account_type` | Personal / OrganizationのInstallation主体 | account/repo idはmonitor policyに従い表示/短縮 |
| `tenant_id`, `repository_id`, `owner/repo`, `operation` | どのworkflow・repo・operationが対象か | tenant/stateの他tenantへの露出禁止 |
| `permission_policy_version`, `effective_permissions`, `repo_scope` | 要求した最小権限と応答で検証したgrant/repo scope | token/JWTは表示しない |
| `token_state`, `expires_at`, `refresh_due_at` | `valid/expiring/refreshing/expired/error`と絶対期限、refresh開始目安 | 値/handle/hashは表示しない |
| `github_api_gate`, `retry_at` | rate-control contractのgate state、reset/Retry-After由来時刻 | 本資料で独自のrate-limit状態を作らない |
| `stop_reason`, `scope`, `last_event_at` | expiry、401、permission mismatch、identity mismatch、manual pause等 | error detailからheader/body/tokenを除く |
| `task_lifecycle`, `next_action`, `recovery_owner` | continue/paused/blocked/cancelled/doneと次のactor・具体操作 | next_actionは常時non-empty |
| `cache_at`, `cache_age`, `last_success_at` | cache取得時刻・age・最後のAPI成功。staleなら明示 | cache内容はread-only表示、現行head証拠に昇格しない |
| `audit_event_id` | state transitionを照合するevent id | token fingerprintは含めない |

- `@orch status`はread-only概要としてauth mode、Installation/repo scope、token state/期限、API gate、cache ageを表示する。
- `@orch task <id>`はtask lifecycle、停止対象repo/operation、stop reason、`next_action`、recovery ownerを表示する。App認証停止を手動停止やrate limitと同じstatus labelに混ぜない。
- 将来の明示操作は「retry token issuance」「resume blocked task」「select human rollback」を別操作として監査する。現在のCLIにこれらのauth-specific commandがあるとは扱わず、Phase 0ではcommand surfaceを実装しない。

例:

```text
GitHub auth: blocked · installation=org:… · repo=owner/repo · operation=PR metadata GET
reason: token expired; refresh failed (network timeout) · cache: 4m old
task: blocked · next: 人がcredential/installationを確認 → token retry → taskを明示resume
```

## 監査と検証条件

状態遷移audit eventには `event_id`, UTC timestamp, actor/system, tenant/workspace, app_id, installation_id/account id, repository_id, operation, old/new token state, `expires_at`, expected/effective permission names, policy version, result category/status, gate event id, task lifecycle, `next_action`, manual recovery actor/reasonを保存する。Authorization、private key/JWT/token、token hash、token response raw body、環境変数dump、shell command expansionは保存しない。

後続high-risk implementation planでは少なくとも次をfixtureで検証する: refresh thresholdの前後、single-flight refresh、token scope/repository/permission mismatch、発行timeout/401/403、期限切れtokenのchild起動拒否、GH_TOKEN未設定時の保存済みgh credential fallback防止、app tokenのPR create/push/fetch経路への漏れ防止、PAT自動fallbackなし、cache/monitor継続、blocked taskの明示resume、cancelled/doneの非再開、rate-limit gateとの直交性、監査logのsecret不在。Phase 0では設計/evidence項目を決めるのみで、App/Installation/secret/tokenやコードを作成・変更しない。
