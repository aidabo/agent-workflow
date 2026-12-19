# Agent Workflow Agent Rules

## Cross-review runs beside the primary task

- Treat cross-review notifications as secondary work. Keep the current task ID, branch, phase/state, checkpoint, next action, and assigned pane unchanged; handle notifications at a task boundary and then resume the primary task.
- Run review work through the cross-review backend (dedicated subprocess/subagent) in its isolated review worktree. Never turn the primary pane into a reviewer, interrupt its active task, or send review prompts/keys to another agent pane.
- When processing an inbox report as the PR author, make any fix only in that PR's author worktree. Do not switch the main workspace or another agent's worktree.
- When `CROSS_REVIEW_ROLE=reviewer`, follow `cross-review/PROTOCOL.md`: review only the requested diff, do not inspect an inbox, modify files, or create a PR.
- Read `cross-review/PROTOCOL.md` for inbox handling, review limits, labels, and push rules.
