# Orchestrator improvement plan

## Goal

Make `@orch` the dependable front door for work across configured repositories: it should show current work and evidence, track approved tasks without losing their source plan, and make queued operations and ownership visible. It coordinates; workers implement; humans retain plan approval, merge, deployment, and publishing authority.

## Findings from using `@orch` on Monitor and Social Push Relay

- `status` and `task` read workflow state without a controller.
- `summary` was documented as a read but queued while the controller was stopped. The adapter now executes it directly; its renderer still requires plan data in workflow JSON, so it cannot summarize an approved Markdown plan in another configured repository.
- The approved Social Push Relay plan is in `30-social-push-relay/docs/plan.md`, but its `sns-relay-phase0` task is absent from the workspace workflow task registry. `@orch tasks` therefore omits active work.
- A mutating command returns `queued` when no controller is running; this means accepted for later processing, not executed. Help now explains this and says to retain `command_id`, but there is no standard `@orch` command to inspect or cancel queued work.
- Monitor's TASK frame mixed completed tasks with active work and hid merged history. The current implementation removes done tasks from the default view and reserves space for recent MERGED/closed PRs.

## Delivery stages

| Stage | Change | Acceptance evidence | State |
|---|---|---|---|
| 1. Read commands without controller | Execute `status`, `tasks`, `task`, and `summary` directly; clarify mutation queue semantics. | Read commands return without creating queue files; mutations disclose `queued` and command ID; help and docs agree. | Implemented: direct `summary` path, provider prompt allowlist, error serialization, and queue explanation agree. Targeted tests passed (181). |
| 2. One workspace view across projects | Read project registrations and surface per-repository plan/task artifacts with source path and freshness. | Social Relay plan/task appears in `@orch status/tasks`; each record identifies JSON or document source; no duplicate task is created. | Planned. |
| 3. Safe task adoption | Add explicit idempotent adoption from an approved plan, with provenance and a human approval boundary for modifying approved plans. | `sns-relay-phase0` can be adopted once, retains its plan ID/source, appears in status, and cannot be silently duplicated or reassigned. | Planned. |
| 4. Queue inspection and cancellation | Add command inspection/result and cancellation, stale-queue warnings, and recovery that cannot replay cancelled mutations. | `@orch command <id>` shows state/result; `@orch cancel <id>` cancels only queued work; restart check proves cancelled commands are not executed. | Planned. A manually cancelled duplicate queue during this session demonstrated this gap. |
| 5. Role and backend routing | Keep coordinator/worker/human boundaries explicit; route cross-review through an isolated backend; report unavailable backends without blocking the primary pane. | Role docs and prompts agree; simulated backend failure leaves primary task intact and reports failed routing. | In progress: role doc and provider prompt updated; backend routing fallback remains. |
| 6. Monitor projection | Hide done tasks by default and use freed rows for recent merged PR history while preserving all-task view. | Frame checks show no done tasks by default, recent merged rows, and all tasks with `a`. | Implemented and covered by frame/data tests (181 targeted tests passed); default TASK guidance remains visible with done-only records, and the wide artifact table hides completed work. |

## Working order and stop condition

Continue stages 1, 2, 4, and 5 in the orchestrator worktree while Social Relay Phase 0 proceeds in parallel. Stop when configured-project plans/tasks are visible and adoptable through `@orch`, queued commands are inspectable/cancellable, monitor output matches the agreed TASK/MERGED behavior, and targeted verification passes. Do not use orchestration automation to approve plans, merge PRs, deploy, or publish.

## Current limitation

Until project discovery/adoption lands, this task follows the already approved Social Relay plan in its repository while `@orch` supplies workspace status and its gaps are recorded here. Phase 0 documents are not yet registered as workflow-state tasks.
