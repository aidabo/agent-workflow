# GitHub API 認証経路・権限棚卸し（Phase 0）

調査日: 2026-12-30。対象はこの checkout のコードと設定契約であり、API 実測や GitHub App の稼働確認ではない。GitHub App、Installation、private key、Installation token は作成・発行・使用していない。現行経路は既存の `gh` / Git 認証である。

既存の request 発生源・観測不足・cache/cooldown の詳細は先行成果物 [API 発生源と削減試算](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/api-request-inventory.md) と [rate-control contract](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/rate-control-contract.md) を参照する。この文書は、現行操作を将来の App 権限へ対応付ける。

## API 操作と将来の最小権限

「将来の App 権限」は、現在のコードを App 認証へ切り替える指示ではない。対象 repo は常に明示 allowlist 内でなければならず、repo を解決できない場合はリクエスト前に拒否する。

| 現行呼び出し元 | API / 操作 | 対象 scope | 将来の App permission | 現行の認証・失敗時挙動 |
|---|---|---|---|---|
| `cross-review/watch.sh` → `pr_list.py` → `pr_metadata.py` | `GET /repos/{owner}/{repo}/pulls?state=open`（paginationあり） | `cross-review/config.sh` の repo ごとの open PR 一覧 | `Pull requests: read`、基盤の `Metadata: read` | 既存 `gh` 認証。`gh_api_guard.run_gh` の cooldown 中は送信せず巡回を止める。取得失敗は PR list error として返し、その PR のレビューを開始しない |
| `cross-review.sh` → `pr_metadata.py` | `GET /repos/{owner}/{repo}/pulls/{number}` | allowlist repo の PR metadata、head/base、labels、draft/state | `Pull requests: read` | 既存 `gh` 認証＋guard。metadata が取得できない、または author/head を確定できない場合は fail closed でレビューを進めない |
| `cross-review.sh` → `pr_metadata.py --first-commit` | `GET /repos/{owner}/{repo}/pulls/{number}/commits?per_page=1` | 対象 PR の最初の commit | `Pull requests: read` | 既存 `gh` 認証＋guard。失敗は metadata helper のエラーとなり、review 処理を完了扱いにしない |
| `cross-review/status.py` → `pr_metadata.py` | open/all PR list と PR metadata GET | monitor に登録された repo の PR 表示 | `Pull requests: read` | 既存 `gh` 認証。保存済み snapshot/cache は表示継続に使うが、stale cache は現在の head の証拠にしない。取得失敗・cooldown は状態表示へ反映 |
| `bin/agent-workflow-docs-pr` → `pr_metadata.py --find-head-one` | `GET /repos/{owner}/{repo}/pulls?state=all&head={owner}:{branch}` | 作成前に同じdocs branchのPR有無を確認 | `Pull requests: read` | 既存 `gh` 認証。検索不能時はfail closedでPR作成/metadata更新を完了扱いにしない |
| `cross-review/post_comment.py` | retry時 `GET /repos/{owner}/{repo}/issues/{number}/comments`、結果 `POST /repos/{owner}/{repo}/issues/{number}/comments` | 対象 PR の会話コメント | 読取は上記 `Pull requests: read` で足りる。投稿は `Issues: write` を採用（GitHub endpoint は `Pull requests: write` でも可能だが、Appには付与しない） | 既存 `gh` 認証＋guard。retry はmarker commentを読んで重複投稿を回避。POST失敗時は report を pending として後の巡回で再試行 |
| `cross-review/sync_labels.py` | `GET /pulls/{number}`、repository label 作成、`POST/DELETE /issues/{number}/labels` | allowlist repo の PR labels と repository label catalog | `Pull requests: read` + `Issues: write` | 既存 `gh` 認証＋guard。label 同期失敗は review result 自体と分けて warning とし、後続巡回で再試行。削除済み label の 404 は冪等な成功扱い |
| `src/agent_workflow/status.py` branch/PR lookup | `GET /repos/{owner}/{repo}/pulls?state=all&head=...`、`GET /pulls/{number}` | task branch または workflow docs PR | `Pull requests: read` + `Metadata: read` | guard 経由の既存 `gh` 認証。timeout/cooldown/API error は確認失敗として扱い、PR状態を推測しない |
| `src/agent_workflow/status.py` docs PR gate、`bin/agent-merge-gate` | `GET /pulls/{number}`、`GET /pulls/{number}/files` | 対象 workflow docs PR の state と変更ファイル | `Pull requests: read` + `Metadata: read` | GET 失敗、cooldown、invalid response は gate error/blocked。merge gate は eligibility の読取判定だけで、merge APIを呼ばない |
| `cross-review/gh_api_guard.py` | `GET /rate_limit`（cooldown設定時の補助照会） | credential の `core` / `graphql` / `search` quota表示 | repo permissionを追加する根拠にしない。利用可能なinstallation rate-limit取得方法は実装時に検証 | raw `gh api`。reset epochが読めると primary quota cooldown を延長。APIが使えない場合は指数backoffへフォールバック |
| `agent-notify/status.py:gh_limit_line` | `GET /rate_limit` を既定900秒間隔で照会しmonitor 1行目にquotaを表示 | `gh`が実際に選んだcredential principalのcore/graphql quota。repository scope外 | repo permissionを追加する根拠にしない。quota表示はInstallation単位に必要な場合だけbroker/auth principalを明示して取得する | `gh api`を直接実行し、`gh_api_guard`を通らない。成功値・`gh: unavailable`の両方をprocess-localに最大900秒cacheする |
| `scripts/gh-usage-sample.sh` | `GET /rate_limit` を既定300秒間隔でsampleしusage CSVへ記録 | sampler実行環境の`gh` credential principalのcore/graphql usage/reset | repo permissionを追加する根拠にしない。human credentialの計測としてApp quotaと混同しない | `gh api`を直接実行しguard外。失敗時はstderrへ失敗行を出し該当CSV sampleを欠測にする |
| `cross-review/merge_gate.py` | GitHub APIなし。取得済み metadata、review report、local markerを評価 | ローカルのPR/review evidence | なし | evidence不足・base/label/review条件不一致なら blocked。mergeは行わない |
| `bin/agent-workflow check` / `cross-review/install.sh` | `gh auth status` | ローカルの `gh` credential診断 | App repository permissionの根拠にしない | 既存の人の `gh` 認証を確認。App token brokerの認証主体確認には使わない |

### 権限セットの結論

| 権限 | Phase 0での扱い | 理由 |
|---|---|---|
| `Metadata: read` | 基盤のread permission | GitHub Appのrepository accessに伴う基本read。repository contentsを読む許可とは区別する |
| `Pull requests: read` | API経路上必要 | PR一覧、詳細、commit list、変更file listを読む |
| `Issues: write` | comment/label機能をAppへ移す場合だけ必要候補 | PR conversationへのissue comment投稿とPR label更新はIssues API経由。read-onlyのコメント照合はPR readで満たす。機能を分離するならwrite経路を別principalにする |
| `Checks: read` | **現在の実装では要求しない** | 本checkoutにChecks API呼び出しがない。release gateでcheck runを読む要件が追加されたとき、対象endpointを特定して別途最小権限を審査する |
| `Pull requests: write` | 拒否 | AppはPR作成・review submission・mergeを行わない。PR conversation commentは `Issues: write` で扱う |
| `Contents: read/write` | 拒否 | Appはgit fetch/push、commit、file read/writeを行わない。特に review worktree の fetch は既存Git認証を使う |
| `Contents: write` / `Pull requests: write` によるmerge・release・auto-merge | 拒否 | merge gateはread-only eligibility check。人がGitHub UIでmergeする。release・auto-merge・repository administration・webhook受信はPhase 0外 |

GitHubのREST permission表では、PR list/detail/filesには `Pull requests: read`、PR conversation commentのPOSTには `Issues: write` または `Pull requests: write`、PR label endpointsにはIssues/Pull requests permissionが記載される。ここではPR writeを避け、label/comment writeを `Issues: write` にまとめる案とする。実装時は実際に使用するendpointとInstallation tokenで再検証する。[Pull requests endpoints](https://docs.github.com/en/rest/pulls/pulls) · [Issue comments](https://docs.github.com/en/rest/issues/comments) · [Labels](https://docs.github.com/en/rest/issues/labels) · [GitHub App permission reference](https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps)

### Guard / credential境界

| 呼出し | 現行guard | 将来Appへの注意 |
|---|---|---|
| `cross-review/gh_api_guard.py` 内の補助 `gh api rate_limit` | guard処理の中で直接呼ぶ。rate-limit検出後のcore/graphql/search reset確認に限る | principal/resourceを明示し、別principal quotaをcooldown解除根拠に混ぜない |
| `agent-notify/status.py` のquota表示 | guard外。process-local 900秒cache | human `gh` credentialのquotaをApp Installation quotaと表示しない。どのprincipalのquotaか表示/監査する |
| `scripts/gh-usage-sample.sh` | guard外。既定300秒毎の独立sampler | 現行human credential baselineと将来App計測を列で分離する |
| `cross-review` PR/review/comment/label操作 | 主要APIは`gh_api_guard.run_gh`経由。直接 `gh auth status` はcredential診断のみ | broker導入対象はallowlist caller/APIに限り、既存PR create/push/fetchは人の認証経路を保つ |

`agent-notify/status.py`の監視間隔は`DEFAULT_GH_LIMIT_INTERVAL`（既定900秒、`AGENT_WORKFLOW_MONITOR_GH_LIMIT_INTERVAL`で設定）で、成功値と失敗値の両方がprocess-local cacheに入る。samplerは`[間隔秒=300] [回数=288]`を引数に取り、CSV先は`GH_USAGE_CSV`で設定する。`gh api rate_limit` はrepository endpointではなくcredential principalのquotaを返す。monitorとsamplerは現行 `gh` 認証を使う独立経路で、App brokerに移行した扱いではない。`GET /rate_limit` の表示元を残す場合はauth principalを明示し、quota/cache/cooldownのsourceを混同しない。

## App tokenを使わないGit/PR経路

| 操作 | 現行主体 | App tokenに含めない理由 |
|---|---|---|
| `bin/agent-pr-create` の `gh pr create` およびlabel準備 | 既存の人の `gh` 認証 | AppはPR作成主体ではない。Appの `Pull requests: write` を要求しない |
| `bin/agent-workflow-docs-pr` のdocs branch `git push` | 既存のGit SSH/credential認証 | Git pushをAppへ渡さないため、Appに `Contents: write` を要求しない |
| `cross-review/cross-review.sh` の `git fetch`（PR head/base取得） | 既存のGit SSH/credential認証 | App tokenはfetch credentialとして注入しない。したがってAppに `Contents: read` も要求しない |
| `agent-pr-create` 等の `gh` label/PR API | 既存の人の `gh` 認証 | AppのAPI principalと混ぜない。`GH_TOKEN`の暗黙切替を将来実装に持ち込まない |

`gh pr create` は既存の人の `gh` 認証で実行する（その認証主体にはPull requests writeが必要になり得る）。それを将来のApp権限へ転用しない。`bin/agent-pr-create` が作るrepo labelも同じ人の `gh` 認証経路であり、Appへrepo label writeを要求する根拠にはしない。Appの `Issues: write` 候補はcross-reviewのコメント/label syncをbroker経由に移す場合だけに限定する。

GitHub Appがインストールされても、既存の `gh` / Git credentialを暗黙にApp tokenへ置き換えない。API token broker導入時は許可するcallerとoperationを明示allowlist化し、PR create/push/fetchへtokenが流れないテストを別high-risk計画で追加する。

## 個人Installation・組織Installation・tenant境界

```mermaid
flowchart LR
  Owner[人: 個人account owner / organization owner]
  App[GitHub App registration\npermission policy fixed]
  Personal[個人Installation\nselected personal repos]
  Org[組織Installation\nowner approval + selected org repos]
  Allow[Repository allowlist\nGitHub repository_id + workflow_namespace]
  Broker[将来のtoken broker\nprivate keyはsecret storeのみ]
  Worker[許可されたAPI caller\nPR read / comments and labels]
  State[tenant別workflow state\nplan/task/review/cache]
  Git[Git / PR create経路\nexisting SSH/gh auth]
  Deny[拒否: 未許可repo・permission drift\nPR write / Contents / merge / release]

  Owner -->|個人repoだけ| Personal
  Owner -->|組織承認・repo選択| Org
  App --> Personal
  App --> Org
  Personal --> Allow
  Org --> Allow
  Allow -->|repo_id + tenant bindingを照合| Broker
  Broker -->|短命・repo限定token; secret値をworkerへ記録しない| Worker
  Worker --> State
  Allow -.->|不一致 / allowlist外 / grant drift| Deny
  Git -.->|App tokenを渡さない| Worker
```

- 個人repoの段階確認は所有者本人がInstallationと対象repoを選ぶ。組織repoへ拡大する場合は組織ownerが要求permissionとrepository selectionを承認し、organization policyで許可されていることを確認してから別のInstallationとして登録する。repository adminが追加できる場合も、ownerが承認したpermissionの範囲を超えない。
- Installation選択は `All repositories` ではなく `Only select repositories` を原則とする。設定 allowlist は `github_host + app_id + installation_id + installation_account_id + repository_id + workflow_namespace` を固定し、`owner/name` は表示/routing用に扱う。task/review/secret stateはtenantごとに分離し、同じrepoを複数tenantで扱う場合も明示mappingを要求する。
- token request前にInstallationのrepository membershipとpermission grantを照合する。allowlist外、identity不一致、missing permission、想定外permission grant、org承認未完了なら fail closed（GitHub operationを開始しない）。
- private keyは将来のserver-side secret storeにだけ置き、設定/ログ/monitor/review/docsにはsecret参照名だけを出す。現在はsecret store、App、Installation、token brokerのいずれも未導入。

GitHub App installationでは個人accountとorganizationのいずれかへinstallし、repository permissionを要求するAppは全repoまたは選択repoへscopeできる。Installation token発行時にもrepository IDsとpermission subsetを絞れるため、将来は双方を重ねて検証する。[Install a GitHub App](https://docs.github.com/en/apps/using-github-apps/installing-your-own-github-app) · [Organization installation and approval](https://docs.github.com/en/apps/using-github-apps/installing-a-github-app-from-a-third-party) · [Generate an installation access token](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app)

## Rate limit / cache / failure behaviorの現状

- `cross-review/gh_api_guard.py` はmachine-local `flock`、`gh-rate-limit.json` cooldown、API rate-limit error時の指数backoff（既定60秒から、上限1800秒）、timeout時の指数backoff（既定30秒から、上限300秒）を持つ。cooldown中は送信せず、timeout/rate-limitの理由を記録する。複数machine間の共有lock/quotaではない。
- guardは失敗応答のHTTP headerを読み取らない。rate-limit判定後に別の `gh api rate_limit` を呼び、`core/graphql/search` の `remaining == 0` と `reset` epochを読めた場合にprimary limitの待機時間を延ばす（最大3600秒、5秒余裕）。secondary rate limitの `Retry-After` とresponseの `x-ratelimit-reset` は未対応で、固定指数backoffのみ。従って「reset対応なし」ではなく、「response header対応なし、rate_limit endpointのprimary reset補助あり」と区別する。
- `agent-notify/status.py` は`gh api rate_limit`を既定900秒間隔で直接呼び、quota表示をprocess-localにcacheする。guard/cooldownとは独立し、取得失敗は`gh: unavailable`。`scripts/gh-usage-sample.sh` は既定300秒毎に同じendpointを直接呼ぶ独立計測で、失敗sampleは欠測となる。どちらも現在は人の`gh` credentialから読む値でApp Installation quotaではない。
- `cross-review/status.py` のPR一覧snapshot/cacheは成功データの再利用と、取得不能時のage付き表示に使う。cacheは現行PR headの根拠にせず、label変更やreview判断の書込みにはfresh dataを要求する。GitHub API停止中もローカルtask/plan状態とcache表示は継続する。
- guard外の既存 `gh`/Git呼び出しは同じcooldownを自動共有しない。特に `agent-notify/status.py` と `scripts/gh-usage-sample.sh` の `gh api rate_limit`、`gh auth status`、`agent-pr-create` の既存gh API操作、Git fetch/pushは別経路として識別する。
- 実装タスクの検証候補: primary remaining=0/reset epoch、secondary 429 + Retry-After、secondary 403 + Retry-After、header欠落/不正、timeout、guard外呼び出し、cache stale表示、token/repo permission不足、allowlist外repo、org Installation grant変更。header対応は後続実装で行い、Phase 0ではfixture/evidence設計だけにする。

GitHubはprimary rate limitで `x-ratelimit-remaining: 0` とreset時刻、secondary limitで `Retry-After` 等を案内する。現行guardはheaderそのものを消費しないため、上記をPhase 0の未実装項目として維持する。[REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) · [REST API best practices](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api)

## Phase 0 boundary

本Phaseで行うのはコード読取、docs/diagram、権限・設定契約のレビュー準備のみ。GitHub App作成、個人/組織Installation、private key/secret/token発行、認証主体切替、本番repoへの変更、Webhook、PR作成/mergeの自動化は行わない。先行計画 [decision record](../plan-interview-2c874345-152d-436b-9637-d59504cb8219/decision-record.md) の実測とhuman Go/no-goが記録されても、本実装は別high-risk計画の承認とrollback evidenceが揃うまで開始しない。
