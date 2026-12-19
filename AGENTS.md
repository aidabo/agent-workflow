# Agent Workflow Agent Rules

## Cross-review runs beside the primary task

- `cross-review/PROTOCOL.md` is the source of truth for review, inbox, branch, and push rules. Read it before handling cross-review work.
- Treat cross-review notifications as secondary work. Keep the current task ID, branch, phase/state, checkpoint, next action, and assigned pane unchanged; handle notifications at a task boundary, then resume the primary task.
- Run reviews through the dedicated cross-review backend process/subagent in its isolated review worktree. Never turn the primary pane into a reviewer, interrupt its active task, or send review prompts/keys to another agent pane.
- When fixing an inbox report, edit and push only from that PR's author worktree; never switch the main workspace or another agent's worktree.
- When `CROSS_REVIEW_ROLE=reviewer`, follow the protocol's reviewer-only rules: review the requested diff and do not inspect an inbox, modify files, or create a PR.
