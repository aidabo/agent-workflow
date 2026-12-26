# Agent Workflow Agent Rules

## Cross-review runs beside the primary task

- `cross-review/PROTOCOL.md` is the source of truth for review, inbox, branch, and push rules. Read it before handling cross-review work.
- Treat cross-review notifications as secondary work. Keep the current task ID, branch, phase/state, checkpoint, next action, and assigned pane unchanged; handle notifications at a task boundary, then resume the primary task.
- Run reviews through the dedicated cross-review backend process/subagent in its isolated review worktree. Never turn the primary pane into a reviewer, interrupt its active task, or send review prompts/keys to another agent pane.
- When fixing an inbox report, edit and push only from that PR's author worktree; never switch the main workspace or another agent's worktree.
- When `CROSS_REVIEW_ROLE=reviewer`, follow the protocol's reviewer-only rules: review the requested diff and do not inspect an inbox, modify files, or create a PR.

## Worker task ownership

- For substantial work entered directly in a worker pane, register a distinct `task_id` with `agent-status begin` and keep its checkpoint current. This reserves the provider identity so `@orch` cannot assign another task over it. End the task when complete; checkpoint it before switching work.
- Use the assigned `task_id` and `assignment_id` for `@orch` work. Cross-review is a separate read-only backend activity, never a replacement for the primary task ID or assignment.
- Pane titles and provider names identify where an agent runs; they are not task ownership or authorization labels.
