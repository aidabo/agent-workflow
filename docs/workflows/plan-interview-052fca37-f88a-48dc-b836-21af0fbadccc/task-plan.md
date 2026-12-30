# Task plan

## ghapp-phase0-inventory

- summary: Phase 0: 認証経路・API操作・最小権限の棚卸し
- goal: 現行GitHub認証経路・API操作・最小権限・Installation境界・rate-limit対策のPhase 0棚卸し
- next_action: 後続Phase 0 docs統合taskで、このinventory成果物をstate-contract・rollout matrixと一緒に統合する
- depends_on: なし
- status: done / done / done
## ghapp-phase0-state-contract

- summary: Phase 0: 認証・token・停止・復旧状態機械とmonitor/@orch契約
- goal: GitHub App token状態・GH_TOKEN境界・停止復旧・monitor/@orch表示契約をdocsで定義する
- next_action: Integration task should combine Phase 0 artifacts into workflow docs PR.
- depends_on: ghapp-phase0-inventory
- status: done / done / done
## ghapp-phase0-rollout-matrix

- summary: Phase 0: 段階導入・検証・停止/ロールバックmatrix
- goal: Define Phase 0 rollout entry/exit/stop/rollback gates and verification matrix as docs only.
- next_action: Integration task should combine Phase 0 docs artifacts into a reviewable workflow docs PR.
- depends_on: ghapp-phase0-inventory, ghapp-phase0-state-contract
- status: done / done / done
## ghapp-phase0-docs-pr

- summary: Phase 0: 統合docs・diagram・検証計画とworkflow docs PR
- goal: Integrate Phase 0 docs on a separate branch after plan approval and prepare a cross-reviewable workflow docs PR.
- next_action: Add a Phase 0 artifact index and plan-specific decision record; validate links and gates; prepare PR without modifying #242.
- evidence artifact: [phase0-artifacts-index.md](phase0-artifacts-index.md), [phase0-decision-record.md](phase0-decision-record.md)
- depends_on: ghapp-phase0-inventory, ghapp-phase0-state-contract, ghapp-phase0-rollout-matrix
- status: docs / busy / in_progress
