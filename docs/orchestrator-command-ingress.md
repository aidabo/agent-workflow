# Orchestrator command ingress

The first multi-agent tmux slice keeps the existing JSON workflow state as the source of truth.
Each provider pane may submit a canonical command without writing another agent's pane:

```bash
agent-workflow orchestrator command \
  --workspace "$WORKSPACE" --actor codex \
  --idempotency-key "codex-$(date +%s%N)" --verb status
```

Provider panes also expose the shell adapter as `@orch` (the canonical CLI remains the fallback):

```bash
@orch status
@orch tasks --state busy
@orch interview claude codex --question "利用者は誰ですか"
@orch answer run-001 q-1 "利用者はスタッフ"
@orch assign task-001 codex
```

The lifecycle aliases `@orch start`/`@orch up` and `@orch stop`/`@orch down` operate the dedicated tmux
orchestrator session locally. They do not enqueue a workflow mutation. `bin/agent-workflow agent orch` starts the
orchestrator detached first and then starts the worker session; if the orchestrator cannot start, the worker startup
still continues with a warning.

The command is written under:

```text
<workspace>/.agent-workflow/state/orchestrator/
  commands/<command-id>.json
  idempotency/<key>.json
  results/<command-id>.json
```

`agent-orchestrator-controller` processes queued commands. Retrying the same idempotency key and payload
returns the original command ID; reusing it with a different payload is rejected. Multiple panes can enqueue
commands concurrently because the existing assignment lock serializes the JSON mutation.

The read commands are `status`, `tasks`, and `task`. `interview` and `answer` mutate the file-backed interview
run record, while `assign` delegates to the existing status/plan/dependency/notification gates. SQLite and
provider-native hooks inside the provider UI remain later control-plane work; the `@orch` shell adapter is the
current canonical fallback.

`bin/agent-workflow orchestrator start` composes a controller pane, configured provider panes from `agents.yaml`,
and a monitor pane. `start-orchestrator` remains the one-pane compatibility command.

The provider-native startup adapter supports Claude's appended system prompt and Codex's initial prompt. DeepSeek
uses `bin/agent-orchestrator-deepseek`, which requires `DEEPSEEK_API_KEY` at runtime and never stores the key in
the launcher. The old credential-bearing launcher must be revoked and replaced before use. A bounded provider
smoke can be run with `scripts/orchestrator-provider-e2e.sh`; DeepSeek is included only when explicitly configured.
For example: `ORCH_E2E_PROVIDERS=claude,codex scripts/orchestrator-provider-e2e.sh`. A full local smoke uses
`ORCH_E2E_PROVIDERS=claude,codex,deepseek scripts/orchestrator-provider-e2e.sh` and requires a newly issued
`DEEPSEEK_API_KEY`; the harness accepts only the read-only initial command `@orch status`. User-facing startup and
shutdown steps are collected in [the operator guide](operator-guide.md).
