# Tenant-aware cross-review boundary (Phase 0 design)

Status: design for review, 2026-12-28. No shared lease store, GitHub App, or token broker is deployed by this document. The current `cross-review/cross-review.sh` locks `$STATE_DIR/$repo_name-$pr.lock` with local `flock`, and marks `$repo_name-$pr-$short-$reviewer.done`. Those files prevent duplication only inside one machine's state directory. `machine:<name>` is a PR-origin display label, not a trust or scheduling key. Until the shared lease is implemented, keep the repository on one review runner as `cross-review/PROTOCOL.md` requires.

要約: 同じ PR を t07 と t01 が拾っても、tenant・PR・head・workflow 目的を正本にした共有 lease で reviewer ごとの結果を一つにする。machine 名は表示と監査のために残す。tenant の task・review・secret は分離し、GitHub Installation の API quota と cooldown は実際の認証主体で共有する。この文書は設計であり、現行の単一 runner 運用は継続する。

## Identity and ownership

Resolve a signed webhook or a polled PR through an explicit allowlist before any task, review, or token operation. Store a stable internal `tenant_id` bound to `(github_host, app_id, installation_id, installation_account_id, repository_id, workflow_namespace)`. `repository_id` is the GitHub identity; `owner/name` is a mutable display and routing hint. `workflow_namespace` identifies the authorized workspace or product that owns the work, not the machine. Resolve `plan_id` and `task_id` from the workflow state under that namespace; reject an unknown or conflicting pair. A task without a plan may use a recorded standalone purpose ID. Never infer tenant from a label, branch, pane, hostname, or unverified webhook body.

GitHub Installation membership and permission grants must be checked for the resolved `repository_id` at token issue and when an installation/repository event changes access. A repo may be authorized for two workflow tenants only through two explicit mappings; that does not grant either tenant access to the other's state. For today's PAT runner, the same resolver uses an explicit workspace/repository mapping and records `credential_kind=pat`; it must not invent an Installation ID. For example, an allowlist record may bind `workspace_root=/home/aidabo/work/legacy`, `state_root=/home/aidabo/work/legacy/.agent-workflow`, `repository_id=<verified GitHub repository ID>`, `workflow_namespace=<registered project>`, and `credential_kind=pat` to an internal `tenant_id`. A missing mapping is `unresolved`, with no review or token use, until an operator repairs it. Keep machine as a basic monitor field, but distinguish the current PR-origin `machine:` label (as read by `cross-review/status.py`) from the future observed runner `machine_name` in the lease audit record. Missing, old, or different labels cannot change ownership or deduplication.

| Scope | Canonical key | Purpose |
| --- | --- | --- |
| Tenant | internal `tenant_id` with the verified mapping above | Authorization, task/review/secret access boundary |
| Workflow purpose | `(tenant_id, workflow_namespace, plan_id, task_id or standalone_id)` | Separate legitimate work using one repo; parent plan is recorded even when a task is the active owner |
| PR subject | `(github_host, repository_id, pr_number, full_head_sha)` | GitHub object and reviewed revision; a new head is a new review round |
| Review intent | `(tenant_id, PR subject, workflow purpose, review_policy_version, review_generation)` | Stable idempotency key for one authorized workflow's review of one head and owner-authorized generation |
| Reviewer result | `(review_intent_key, provider_identity)` | One result per expected reviewer; exclude author and normalize the reviewer set before lease acquisition |
| Runner | `machine_name`, `process_id`, `lease_owner_id` | Diagnostics and lease holder only; never tenant or review identity |

The PR-to-purpose binding has a unique `(tenant_id, github_host, repository_id, pr_number)` key and stores the authorized purpose, active `review_policy_version`, and current `review_generation`. A repeated event, cron pass, or task retry reuses that binding. In the same transaction that creates an intent, compare its purpose, policy version, and generation with the binding; mismatches are blocked before insertion. An attempt to attach a different plan/task to the same tenant's PR must stop as a conflict. A policy change or purpose rebinding needs an owner-authorized compare-and-swap update with an audit event; ordinary configuration refreshes do not create a new intent. Distinct tenants may legitimately review the same GitHub PR independently when both mappings authorize it; their reports and reviewer results stay separate. This gives one result per `(intent, provider)` without treating a changed machine label as a new review. `provider_identity` is the assigned `claude`, `codex`, or `deepseek` identity from `CROSS_REVIEW_AGENT`, not a CLI executable or model name.

## Shared lease and idempotency contract

All runners for a tenant use one durable store with atomic compare-and-swap or a uniqueness constraint; local `flock` alone is insufficient across machines. The unique `review_intent_key` and reviewer result key are stored with full IDs and SHA, not an eight-character SHA abbreviation or a filename slug. Store `expected_reviewers`, author, immutable policy version and generation, state (`queued`, `leased`, `completed`, `blocked`, `superseded`), `lease_owner_id`, observed `machine_name`, `fencing_token`, `leased_until`, attempt count, report digest, and timestamps. Do not store credentials in those rows.

1. Verify authorization, trusted PR head, author, and expected reviewer set. Atomically lock/read the PR binding, compare purpose, active policy version, and generation, then insert the intent or read its existing record in the same transaction. A conflicting author, purpose, or reviewer policy is `blocked`, not a silent overwrite.
2. Acquire a short lease for each missing reviewer result with compare-and-swap. Renew it while running. A second runner seeing a live lease skips. On expiry, another runner increments the fencing token and may retry.
3. Before publishing a report, comment, label, inbox pointer, or `.done` projection, re-read the current PR head and compare the lease's fencing token. A stale holder cannot commit completion. Persist the result and report digest under the unique reviewer key before any repeatable external side effect.
4. Use an outbox item keyed by `(reviewer_result_key, side_effect_kind)` for comments and labels. The sender acquires a separate fenced lease on that item; simultaneous senders cannot both claim it. Mark success only after reading back the GitHub object or recording its stable ID. If the response was lost, reconcile by that key before retrying. A GitHub comment without a remote idempotency guarantee requires a marker plus read-before-retry; exactly-once publication cannot be promised after an ambiguous network failure.
5. A changed full head SHA creates a new intent. Old-head work is fenced from publication and marked `superseded`. A webhook `X-GitHub-Delivery` key deduplicates delivery processing, but does not substitute for the review intent key: polling, replay with a new delivery ID, and manual retries all converge on the same intent.

Normal retry reuses the same generation and completed reviewer results. The current `--force` behavior is different: it can re-review a completed provider on the same head and bypass `MAX_ROUNDS`. In the shared design, only an owner-authorized force command may increment `review_generation` by CAS, with actor, reason, timestamp, and previous generation recorded. The new generation creates a new intent; cron and ordinary retry cannot increment it. Count distinct reviewed full head SHAs against `MAX_ROUNDS` from the shared binding history across runners, rather than local `.done` files. Repeated force on one head is also audited and subject to a separately configured force budget; bypass of the automatic head-round gate requires an explicit owner action. A store outage stops new multi-runner review and force transitions; it does not silently fall back to independent local reviewers. A controlled return to a single runner requires an operator to reconcile shared results and preserve the quota/cooldown state first.

The migration must import existing `.done`/report evidence by resolving repo, PR, full head, purpose, and reviewer. If any mapping is ambiguous, quarantine it for operator review instead of interpreting a short SHA or `machine:` label as authority. Keep the old one-runner rule until migration and concurrency tests pass.

## Isolation, shared budget, and observable state

```mermaid
flowchart TB
  G[GitHub App installation / account]
  Q[Shared API quota + cooldown by host, app, installation, resource]
  R[Repository-scoped metadata cache by host, installation, repository, permission scope]
  G --> Q --> R
  R --> A[Tenant A: namespace, plan, task, review, secret references]
  R --> B[Tenant B: namespace, plan, task, review, secret references]
  A --> LA[Review intent + fenced reviewer lease A]
  B --> LB[Review intent + fenced reviewer lease B]
  MA[Machine t07] -. diagnostic lease holder .-> LA
  MB[Machine t01] -. diagnostic lease holder .-> LB
```

- Task records, checkpoints, review reports, inbox notifications, plan documents, access policy, audit views, and secret references are partitioned by `tenant_id` and checked at every read/write. The token broker holds private keys and issues short-lived, repository/permission-scoped Installation tokens; tenant workers receive only the token needed for their authorized operation. Logs and review artifacts never contain token values. Tenant A cannot read B's report merely because both use the same GitHub repo.
- API quota and cooldown are shared by the actual GitHub credential/rate resource, not by tenant, repo, machine, or token string. For Installation tokens, coordinate the `host + app_id + installation_id + x-ratelimit-resource` budget across machines; maintain repository/operation attribution for fairness and diagnostics. A repo-level permission block affects only the failed principal/repo/operation, while quota exhaustion gates all operations sharing the observed resource. PAT has a distinct user/resource key. `Retry-After` and `x-ratelimit-reset` apply to the shared gate; manual pause remains separate. The detailed monitor rate-control contract is in the separately reviewed PR #244 until merged.
- A shared cache may hold only GitHub metadata fetched with an authorization scope at least as restrictive as every consumer. Key it by `github_host`, `app_id`, credential principal, installation, repository ID, permission scope, endpoint/parameters, ETag, and freshness. Recheck tenant authorization before serving it. Tenant-specific annotations and private report text are never placed in the common cache. Revocation or repository removal invalidates affected cache entries and blocks token issuance.
- Monitor shows tenant/workflow, repo/PR/head, review state, reviewer set, lease owner `machine`, lease expiry, quota resource, cache age, and next action. The machine label can be shown alongside observed runner but cannot override it. Avoid showing another tenant's task or secret data in a shared board.

## Growth without a configured repo/developer ceiling

The rollout is capacity-gated, not keyed to a fixed count of repositories or developers. Start with one authorized repository and one tenant, then add a second runner for the same repository to prove lease fencing, then a second tenant on an authorized repository, then organization repositories. At each step, reconcile Installation repository selection and permission grants, measure per-installation/resource request budget and per-repo/operation demand, set cache TTL and cooldown from observed headers, and verify monitor attribution. If the projected peak plus retry headroom exceeds the observed remaining budget or reviewer latency target, hold expansion and reduce polling/batch reads before considering more credential capacity. Do not assume that creating more tokens or machine workers adds Installation quota. A token request may scope at most 500 repositories per GitHub's current documentation; this is a token-request constraint, not a product-wide hard limit. Partition requests or revisit the broker design as membership grows.

## Verification fixtures and release gate

| ID | Fixture | Expected evidence |
| --- | --- | --- |
| TEN-01 | Two machines race on one tenant/PR/full head/purpose with missing, stale, and contradictory `machine:` labels | One intent and one result per expected reviewer; losing/stale lease holder publishes nothing; monitor retains observed machine names |
| TEN-02 | Same repository/PR/head used by a separately authorized tenant | Separate task/review/secret partitions and audit; both legitimate intents can complete; no cross-tenant report read |
| TEN-03 | One tenant retries the same PR under a different plan/task; two runners have different policy versions | Binding transaction rejects both mismatches; no extra review until explicit audited CAS transition |
| TEN-04 | Runner dies before result, after result, and after ambiguous comment response; two senders race on one outbox item | Lease takeover fences old runner; result is reused; one outbox sender wins and reconciles comment without claiming guaranteed exactly-once delivery |
| TEN-05 | Head changes, delivery redelivers, or poll and webhook race | Old head cannot publish, new head gets one intent; delivery replay does not add a reviewer result |
| TEN-06 | Installation loses repo permission, cache is stale, or tenant mapping is missing | Token/review stops for that scope; cache invalidated or hidden; other authorized tenants/repositories continue |
| TEN-07 | Two tenants on one Installation exhaust a resource, then `Retry-After`/reset passes | One shared cooldown; task/monitor/cache remain available; API work resumes once with rate and retry evidence |
| TEN-08 | Increase authorized repositories and developers in stages | Selection, permissions, demand, cache hit rate, cooldown, reviewer latency, and monitor rows are recorded at each gate; no fixed application cap |
| TEN-09 | Same-head ordinary retry, owner-authorized `--force`, and runner change after several reviewed heads | Retry reuses result; force increments generation once with audit; shared full-head count enforces `MAX_ROUNDS` across runners |

This is a Phase 0 contract. Do not enable multi-machine review of the same repo until the durable lease, tenant authorization, migration, outbox, and TEN-01 through TEN-09 pass in a later implementation plan. Do not create a GitHub App or secret in this task.

## Official references checked 2026-12-28

- [GitHub App Installation token generation](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app): Installation ID, token repository/permission scope, and the 500-repository token request limit.
- [REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api): Installation-level primary quota, rate resources, reset and retry behavior.
- [Webhook best practices](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks): `X-GitHub-Delivery` is retained on redelivery and supports delivery deduplication.
