---
name: agent-workflow-interview-plan
description: Use agent-workflow's native requirement interview and plan/task pipeline when a user asks to clarify product requirements, prepare or inspect a plan, approve it, or assign its tasks.
---

# Agent Workflow Interview and Plan

Use this skill for requirement interviews and plan/task workflow in this repository. The canonical state is maintained by `@orch` and agent-workflow; follow that state instead of creating a parallel interview or plan record.

## Start from the current workflow state

- For a new or unclear requirement, use `@orch interview`. Ask one question at a time and incorporate the user's answers without inventing decisions.
- For an existing requirement or plan, inspect `@orch status`, `@orch summary --plan-id <plan-id>`, and the relevant `@orch task <task-id>` before proposing another plan or task.
- Keep the repository's task identity, plan ID, current branch, and existing work. Do not create a duplicate plan when an existing one already represents the request.

## Preserve the approval sequence

- When the interview is complete, present the structured requirement summary and wait for the user's explicit confirmation before creating a plan from it.
- A draft plan must include testable acceptance criteria, scope, non-goals, constraints, dependencies, evidence, and a clear next action for each task.
- Creating or revising a plan is not approval. Run `@orch plan approve <plan-id>` only when the user explicitly instructs approval. Follow the monitor/controller gate for any required docs PR review and merge before approval.
- Assign implementation work only after the plan is approved and the user explicitly requests assignment, or when an already approved workflow's configured auto-assignment gate reports that assignment is allowed. Use `@orch assign <task-id> <agent>` only for an explicit manual assignment.
- The user merges GitHub PRs. Do not merge a PR or treat a merged PR as automatic plan approval.

## Report the next step clearly

- Distinguish confirmation, plan approval, docs PR review/merge, task assignment, and implementation completion. They are separate workflow states.
- When work is waiting, say what condition is missing and give the exact command or human action shown by canonical workflow state, with the intended pane or GitHub PR when known.
- Do not claim a command completed merely because it was accepted into the controller queue. Check its result with `@orch command <command-id>` or refresh canonical status.

## Authoritative references

- [Interview to plan and task workflow](../../../docs/interview-plan-task-video.md)
- [Orchestrator command ingress](../../../docs/orchestrator-command-ingress.md)
- [Operator guide](../../../docs/operator-guide.md)
