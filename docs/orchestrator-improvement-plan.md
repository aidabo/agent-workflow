# Orchestrator improvement plan

> **設計の歴史:** 今の動き（人の確認は計画の承認と PR のマージだけ、@orch の tick、自動承認の条件）は [workflow.md](workflow.md) の「自動化の約束」 を正本とする。

## Goal

Make `@orch` the dependable front door for work across configured repositories: it should show current work and evidence, track approved tasks without losing their source plan, and make queued operations and ownership visible. It coordinates; workers implement; humans retain plan approval, merge, deployment, and publishing authority.

## Findings from using `@orch` on Monitor and Social Push Relay

- `status` and `task` read workflow state without a controller.
- `summary` was documented as a read but queued while the controller was stopped. The adapter now executes it directly; its renderer still requires plan data in workflow JSON, so it cannot summarize an approved Markdown plan in another configured repository.
- The approved Social Push Relay plan is in `30-social-push-relay/docs/plan.md`, but its `sns-relay-phase0` task is absent from the workspace workflow task registry. `@orch tasks` therefore omits active work.
- A mutating command returns `queued` when no controller is running; this means accepted for later processing, not executed. Help now explains this and says to retain `command_id`, but there is no standard `@orch` command to inspect or cancel queued work.
- Monitor's TASK frame mixed completed tasks with active work and hid merged history. The current implementation removes done tasks from the default view and reserves space for recent MERGED/closed PRs.
- Assignment prompts resolve `agent-context.json` for workers, but the coordinator role did not say that `@orch` itself must read workspace context or resolve screenshot locations. This caused the coordinator to overlook the configured image directory during a screenshot-driven follow-up.

## Delivery stages

| Stage | Change | Acceptance evidence | State |
|---|---|---|---|
| 1. Read commands without controller | Execute `status`, `tasks`, `task`, and `summary` directly; clarify mutation queue semantics. | Read commands return without creating queue files; mutations disclose `queued` and command ID; help and docs agree. | Implemented: direct `summary` path, provider prompt allowlist, error serialization, and queue explanation agree. Targeted tests passed (181). |
| 2. One workspace view across projects | Read `agent-context.json` project registrations and surface per-repository plan/task artifacts from Markdown with source path and modification time. Keep these records read-only and separate from workflow JSON. | Registered project plans/tasks appear in `@orch status/tasks`; each record identifies project, source path, and freshness; duplicate task declarations in multiple docs collapse to one project task. | Implemented on this branch; Social Relay source docs become discoverable from its registered repo after those docs are merged there. |
| 3. Safe task adoption | Add explicit idempotent adoption from an approved plan, with provenance and a human approval boundary for modifying approved plans. | A project task can be adopted once, retains its plan ID/source, appears in status, and cannot be silently duplicated or reassigned. | Implemented on this branch: `@orch adopt` requires an approved source plan, leaves source docs unchanged, records provenance, and leaves the adopted task unassigned until explicit assignment. |
| 4. Queue inspection and cancellation | Add command inspection/result and cancellation, stale-queue warnings, and recovery that cannot replay cancelled mutations. | `@orch command <id>` shows state/result; `@orch cancel <id>` cancels queued or abandoned processing work; restart check proves cancelled commands are not executed. | Implemented on `feat/orch-command-inspect-cancel`; review follow-up adds abandoned-processing recovery and adapter-path tests. |
| 5. Continue work while PRs await merge | Advance independent unfinished tasks after cross-review reaches APPROVE, NEEDS YOU, or CHANGES_REQUESTED terminal handling; keep each reviewed PR immutable and cap open merge-waiting PRs at 30. | Follow-up work starts from reviewed HEAD on a separate branch/task; CHANGES_REQUESTED is fixed/re-reviewed before that PR waits for merge; no 31st merge-waiting PR is created. | Newly specified by operator; implementation not started. |
| 6. Role and backend routing | Keep coordinator/worker/human boundaries explicit; route cross-review through an isolated backend; report unavailable backends without blocking the primary pane. | Role docs and prompts agree; simulated backend failure leaves primary task intact and reports failed routing. | In progress: role doc and provider prompt updated; backend routing fallback remains. |
| 7. Monitor projection | Hide done tasks by default and use freed rows for recent merged PR history while preserving all-task view. | Frame checks show no done tasks by default, recent merged rows, and all tasks with `a`. | Implemented and covered by frame/data tests (181 targeted tests passed); default TASK guidance remains visible with done-only records, and the wide artifact table hides completed work. |
| 8. Coordinator context awareness | Make `@orch` load read-only workspace/project context at task start and use configured screenshot/reference paths before asking where files are. | Role documentation requires reading `agent-context.json`; provider startup injects the resolver output; screenshot tasks prioritize explicit task images and otherwise use resolved `available_images` / `screenshot_dirs`; invalid context and unmatched project names are reported without editing config. | Implemented in provider startup and role guidance. Resolver matched this checkout to its registered project and configured screenshot directory; provider context tests passed. Existing provider panes must restart to receive the new startup prompt. |

## Working order and stop condition

Continue stages 4–6 in the orchestrator worktree while Social Relay Phase 0 proceeds. Continue independent work without waiting for merges, with 30 open merge-waiting PRs as the hard cap. Stop when configured-project plans/tasks are visible and adoptable through `@orch`, queued commands are inspectable/cancellable, review continuation honors the cap, monitor output matches the agreed TASK/MERGED behavior, and targeted verification passes. Do not use orchestration automation to approve plans, merge PRs, deploy, or publish.

## Design-task lifecycle contract

非cross-reviewの設計taskには lifecycle_status（continue / paused / blocked / cancelled / done）と
next_actionを必須化する。新規pipeline taskは continue を初期値にし、legacy taskは読み取り可能なまま
tracking=missingとして割当を止める。project artifactは tracking_complete を返し、未完了のsource taskは
pausedとして採用するが、lifecycle metadataが揃うまで割り当てない。Social Push Relayのように計画が別branchにだけ存在する場合は、checkout差分を
「未追跡」として扱い、完了や停止と推測しない。

## Current limitation

Project discovery reads only checked-out files under each registered repository's `docs/` directory. It does not fetch or inspect unmerged PR branches, and it does not import Markdown declarations into workflow state. Until explicit adoption (Stage 3), discovered records are visibility-only; assignment and state transitions continue to require workflow JSON.
