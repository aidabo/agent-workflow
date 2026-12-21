# Verification matrix

| ID | Acceptance criterion | Test | Evidence |
|---|---|---|---|
| AC-01 | eligible pipeline tasks require detailed design before coding | status unit + integration | task-design-gate test output |
| AC-02 | approval is bound to the current artifact SHA-256 | artifact edit / stale review test | approval invalidation assertion |
| AC-03 | artifact path is inside task workspace and safe | path validation tests | reject outside path/secret case |
| AC-04 | rejected design returns to detailed design; unresolved scope goes to needs_human | transition/queue tests | state + notification assertions |
| AC-05 | retry, reassignment, and stale recovery preserve task/design identity | recovery integration tests | no duplicate task/artifact/event |
| AC-06 | monitor/status show design state and next actor | monitor data/frame tests | rendered-state assertions |
| AC-07 | existing and legacy tasks preserve current behavior | compatibility tests | existing assignment/phase suite |
| AC-08 | docs match lifecycle implementation | review checklist | docs PR cross-review |
| AC-09 | detailed-design phases map to distinct workflow stages without reusing implementation review | status/monitor projection test | `task_design` / `task_design_review` assertions |
| AC-10 | task eligibility is explicit and backward-compatible | task-create/adopt regression tests | new pipeline records true; legacy records unchanged |
