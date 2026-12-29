# Agent Workflow Agent Rules

## Interview and plan routing

- When a user asks to clarify a requirement, start or continue an interview, draft a plan or task, approve a plan, or assign work through this repository, follow [`agent-workflow-interview-plan`](.codex/skills/agent-workflow-interview-plan/SKILL.md) and the repository's `@orch` workflow.
- Do not route these requests to OMX interview, deep-interview, plan, or question workflows. The repository's requirement, plan, task, approval, and assignment state is canonical.
- A request to draft a plan does not approve it. Only run plan approval or task assignment when the user explicitly asks for that operation.

## Cross-review runs beside the primary task

- `cross-review/PROTOCOL.md` is the source of truth for review, inbox, branch, and push rules. Read it before handling cross-review work.
- Treat cross-review notifications as secondary work. Keep the current task ID, branch, phase/state, checkpoint, next action, and assigned pane unchanged; handle notifications at a task boundary, then resume the primary task.
- Run reviews through the dedicated cross-review backend process/subagent in its isolated review worktree. Never turn the primary pane into a reviewer or interrupt its active task. The only pane-send exception is a human explicitly selecting the monitor's `i` review-recovery prompt for a unique idle pane in the same repository; the target provider must have no current task, and the monitor must recheck task ownership and pane state immediately before sending under the shared pane-send lock. Never send such prompts automatically.
- When fixing an inbox report, edit and push only from that PR's author worktree; never switch the main workspace or another agent's worktree.
- When `CROSS_REVIEW_ROLE=reviewer`, follow the protocol's reviewer-only rules: review the requested diff and do not inspect an inbox, modify files, or create a PR.

## Worker task ownership

- For substantial work entered directly in a worker pane, register a distinct `task_id` with `agent-status begin` and keep its checkpoint current. This reserves the provider identity so `@orch` cannot assign another task over it. End the task when complete; checkpoint it before switching work.
- Use the assigned `task_id` and `assignment_id` for `@orch` work. Cross-review is a separate read-only backend activity, never a replacement for the primary task ID or assignment.
- Pane titles and provider names identify where an agent runs; they are not task ownership or authorization labels.
