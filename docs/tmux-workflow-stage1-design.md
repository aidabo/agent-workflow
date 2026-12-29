# tmux workflow 第1段階（要件→plan/task→review→承認→割当）の現状監査と設計

- 対象 plan: `plan-tmux-workflow-stage1-ea4b6fd4`
- 対象 task: `tmux-workflow-discovery-ea4b6fd4`（第①段階のworkflow現状と差分を監査）
- 調査日: 2026-12-16
- 調査基準: `agent-workflow` main `f426ee7` と、調査対象 workspace `<workspace>` の実state
- 本書の位置づけ: **discovery（調査・設計）の成果物**。実装コードは変更していない。PRごとの実装単位と受入条件は第5章に置く。

> **設計履歴:** 本書は監査時点の実装状態と、後続実装向けの「あるべき姿」を併記する。図中の提案を現行runtimeの状態と解釈しないこと。最新の状態遷移と人の復旧手順は[workflowの状態機械](workflow.md)を参照する。

## 1. 調査の方法と結論

docs（`docs/workflow.md`・`docs/workflow-artifacts-lifecycle.md`・`docs/monitor.md`・`docs/orchestrator-command-ingress.md`・`docs/orchestrator-phase1-runbook.md`・`docs/orchestrator-interview-workflow-plan.md`・`docs/orchestrator-ai-phase-plan.md`・`docs/requirement-task-assignment-pipeline-plan.md` ほか）と、実コード（`src/agent_workflow/status.py`・`src/agent_workflow/orchestrator_queue.py`・`src/agent_workflow/monitor_data.py`・`agent-notify/status.py`・`bin/agent-orchestrator-*`・`bin/agent-workflow-docs-pr`）を突き合わせた。あわせて、この plan の実state（requirement／plan／task／workflow.json）と、monitor の描画関数の出力を実測した。

**結論（短く）**:

1. **部品はほぼ揃っている**（interview の run/requirement 保存、plan/task draft、plan-work 自動割当、plan-review と fanout、docs PR 作成 script、plan-approve の docs PR merge 検証、assign-ready と pane 配送）。
2. **足りないのは「つなぎ」と「fail-closed の強制」**。とくに、docs PR の作成と cross-review 結果の plan への取り込みが自動化されておらず、`plan-approve` は `ai_review` も docs PR も無い plan を後方互換で通してしまう。実際に本 plan は `ai_review` キーなし・docs PR なしで承認され、workflow 成果物は承認後に git 管理外の workspace root `docs/workflows/...` へ生成された。
3. **interactive monitor の「現在地」が第①段階を表せていない**。承認済み plan の実行中タスクがあっても現在行は `workflow待機中` になり、計画行にも出ない。interview の summary 確認待ち（`confirmation_status=pending`）も、plan がまだ無いと interactive monitor は FLOW 行を出さないため現在行・計画欄・FLOW のどこにも見えず、JSON の保存場所・確認command も出ない。
4. したがって実装対象は、**新しい review engine や新しい state store を作ることではなく**、既存の docs-pr / cross-review / plan-review-import / plan-approve / monitor_data を次の 3 点で結び直すことに絞る。
   - 承認前に review と docs PR merge を必須にする（fail-closed）
   - summary 確認 → plan/plan-work → docs PR/cross-review → plan.ai_review → approve → assign の自動遷移
   - tmux pane / monitor に「複数の進行中仕事」「JSON概要・保存場所・確認command」を出す

## 2. いまの実runtimeの流れ（コードで確認した事実）

```mermaid
flowchart TD
  A["@orch interview"] --> B["orchestrator/runs/<run_id>.json<br/>interactive"]
  B --> C["agent が内部 action<br/>ask/note/answer"]
  C --> D["interview close（構造化JSON summary）<br/>requirements/interview-<run_id>.json<br/>status=clarified, confirmation_status=pending"]
  D --> E["interview confirm<br/>confirmation_status=confirmed"]
  E -. "ここから先は人が @orch plan を明示実行<br/>（自動遷移なし）" .-> F["plan-create<br/>plans/<plan_id>.json draft"]
  F --> G["monitor: assign-plan-work<br/>plan-work-draft task を空きagentへ自動割当"]
  G --> H["agent が task-draft で task を追加<br/>（draft plan のときだけ）"]
  H --> I["workflow-artifacts<br/>docs/workflows/<plan_id>/ に4文書+workflow.json"]
  I -. "docs PR・cross-review・ai_review 更新は<br/>自動経路なし（手動CLI）" .-> J["agent-workflow-docs-pr<br/>plan-review / fanout / plan-review-import"]
  J --> K["人が @orch plan approve"]
  K --> L["controller: assign-ready（agent設定時）<br/>notification → monitor が idle pane へ配送"]
  L --> M["worker: begin/heartbeat/.../end"]
```

実態の要点（根拠）:

- interview は `orchestrator_queue.py:222` の `interview` verb。`close` は必須キー・`open_questions=[]`・`acceptance_criteria` 非空を検証し、requirement を `status=clarified, confirmation_status=pending` で作る（`orchestrator_queue.py:256-303`）。`confirm` は `confirmation_status=confirmed` と run の `state=confirmed` を書くだけ（`orchestrator_queue.py:237-255`）。
- `@orch plan approve` は controller 経由で `agent-status plan-approve` を呼び、成功後に `AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS`（または `agents.yaml`）が解決できれば `assign-ready --plan-id` を自動実行する（`orchestrator_queue.py:382-414`）。
- plan draft の準備・指摘対応は monitor の定期処理が `assign-plan-work` を呼ぶ（`agent-notify/status.py:780-797`）。`assign-plan-work` が作るのは `plan_work=true, pipeline_managed=false` の task で、`plan-work-draft-...` か `plan-work-review-...` の 2 種（`status.py:513-519, 593-602`）。
- plan approve の必須チェックは、draft であること・ai_review が dict なら approved かつ findings 空・requirement が clarified/confirmed/open_questions 空・task の所属と依存 DAG・docs PR merge（`status.py:1395-1535`）。
- 割当は `assign-ready`（idle の agent へ、approved plan・依存完了・revision review approved を条件に通知を書く、`status.py:384-480`）。monitor が `worker-poll` → idle pane へ paste → `worker-delivered` → ack を行う（`agent-notify/status.py:293-380`）。

## 3. docs と runtime の差分（findings）

深刻度: **[高]** 承認境界・成果物の正しさに影響 / **[中]** 自動化・可視性の欠落 / **[低]** 表示・記述のずれ。

### F1 [高] docs PR 作成と成果物 cross-review が自動経路に乗っておらず、plan 承認も強制しない

- **docs の主張**: summary 確認後に対象 repo の `docs/workflows/<workflow-id>/` を作り、workflow 単位の docs PR を Claude/DeepSeek/Codex が cross-review し、指摘を orchestrator へ返して plan-work を再実行する。docs PR が merge され review が終わるまで `@orch plan approve` を提示せず、実装 task を assign しない（`docs/workflow.md:13-17,35-37`、`docs/workflow-artifacts-lifecycle.md:24,94-95,109`、`docs/orchestrator-phase1-runbook.md:87-89`）。
- **runtime**:
  - `bin/agent-workflow-docs-pr` は単独 CLI で、**コード内の呼び出し元がない**（`grep` で `tests/test_docs_pr_script.py` と `scripts/check-syntax.sh` のみ）。`@orch` adapter / `orchestrator_queue.COMMANDS`（`orchestrator_queue.py:19`）に docs PR 作成・review 開始・review 結果取り込みの verb はない。
  - `plan-review`（`status.py:859`）と `plan-review-import`（`status.py:902`）は手動 CLI。`agent-orchestrator-fanout`（critic/verifier）も手動 CLI で、docs PR の cross-review 結果（cross-review の report/inbox）を読む処理はない。
  - `plan-approve` の ai_review 検査は `ai_review` が dict のときだけ（`status.py:1404-1422`）。キーが無い plan は **後方互換として素通り**する（意図は `docs/orchestrator-ai-phase-plan.md:145` に明記）。docs PR 検査 `_verify_workflow_docs_pr` も、manifest が見つからなければ `return` で通る（`status.py:1494-1497`。複数 repo 対象で manifest が無い場合も `return`、`status.py:1466-1473`）。
  - **実測**: `plan-tmux-workflow-stage1-ea4b6fd4` は 2026-12-15 に `ai_review` キーを持たないまま `approved`。`docs/workflows/plan-tmux-workflow-stage1-ea4b6fd4/workflow.json` が作られたのは 2026-12-16 16:05（task 割当時の materialize）で、`docs_pr` は `null`。承認時点では manifest 自体が無く、docs PR merge gate は評価されていない。
- **影響**: 「cross-review APPROVE と docs PR merge の後に人が承認」という第①段階の完了条件が、コードでは保証されない。review なしで実装 task が割り当てられ得る。
- **扱い**: 新規の pipeline_managed workflow では fail-closed にする。既存 legacy plan の互換は明示フラグで分離する（第5章 PR 1）。

### F2 [高] summary 確認後、plan 作成が自動で始まらない。monitor は summary 確認待ち・保存場所・確認command を出さない

- **docs の主張**: summary 確認後、orchestrator が plan と task 草案を作成し、task 作成・plan review・review import・実装 task の assign を orchestrator が進める（`docs/workflow-artifacts-lifecycle.md:21-24`）。利用者の mutation は `@orch interview` と `@orch plan approve` の 2 つに限定する（同 `:16-19`、`docs/usage.md:79`）。
- **runtime**:
  - `interview confirm` は requirement の `confirmation_status` と run を更新するだけ（`orchestrator_queue.py:237-255`）。plan を作るのは `@orch plan`（`orchestrator_queue.py:382`）だけで、controller / monitor から `confirm` を契機に自動で呼ばれる箇所はない。
  - orchestrator provider の初期 prompt は「Other mutations require the user's explicit command」と明記しており（`bin/agent-orchestrator-provider:17`）、確認後も人が `@orch plan` を入力する前提のまま。
  - monitor の現在行 `_current_workflow_text`（`monitor_data.py:354-381`）は plan-work task か plan 操作しか見ない。plan がまだ無い summary 確認待ちでは `現在: workflow待機中` になる。`workflow_selected_plan`（`monitor_data.py:339-352`）も plan が無ければ `{}` を返す。
  - FLOW 行は場所によって挙動が違う。`format_orchestrator_lines`（`monitor_data.py:499-528`）は `include_flow=True` なら plan の有無に関係なく `workflow_flow_line`（`monitor_data.py:383-405`）を足し、plan が無いときは最新 requirement の `confirmation_status`（例: `interview(要件)[pending]`）を出す。一方 interactive monitor の `frame`（`agent-notify/status.py:611,668-670`）は `draft`/`approved` の plan が 1 つも無いと `show_workflow_flow=False` にして FLOW 行を出さない。別の進行中 plan があるときはその plan の requirement が選ばれるため、新しい確認待ち requirement は FLOW にも出ない。**結果として、interactive monitor の pane では plan が無い summary 確認待ちが見えない**。
  - requirement の確認状態は requirement の `status` ではなく `confirmation_status` 側にある。要件集計は `status` の件数なので `要件 clarified=N` と表示され（`monitor_data.py:516`）、確認待ちかどうかは件数からは分からない（FLOW 行に出る場合は `[pending]` で判別できる）。
  - JSON summary の保存場所（`<state-root>/requirements/interview-<run_id>.json`、`<state-root>/orchestrator/runs/<run_id>.json`）と閲覧 command（例: `agent-status requirement-show`）は monitor / 割当 prompt のどこにも出ない。
- **影響**: 完了条件「interview/plan/task 成果物の保存・表示」「tmux pane にJSON概要、保存場所、確認command を提示」を満たさない。確認後に人が次コマンドを覚えている必要がある。
- **扱い**: confirm 後の自動 plan 作成（controller）と、summary 確認待ちの現在行・保存場所・確認command 表示（第5章 PR 2・PR 3）。

### F3 [高] 承認済み plan の実行中仕事と並行仕事が monitor の「現在地」に表れない

- **docs の目標**: 並行する複数仕事を monitor で識別し、現在対象・status・次の処理を表示し、進行中が目立つ（`docs/workflow-artifacts-lifecycle.md` §stageと表示契約、要件の受入条件）。
- **runtime**:
  - `plan_user_action`（`monitor_data.py:195-244`）は draft plan と「approved かつ未割当 ready task が空き agent 待ちのとき」だけ文字列を返す。**approved plan で task が割当済み・実行中（`in_progress`）のときは `None`** を返す（`:241-244`）。
  - 計画行は `plan_user_action` が非空の plan だけ表示する（`monitor_data.py:542-546`）。このため実行中の承認済み plan は計画行から消える。
  - `workflow_selected_plan`（`monitor_data.py:339-352`）は 1 つの plan しか選ばない（最近の draft plan-work 優先、次に操作可能な plan、次に更新が新しい plan）。FLOW と成果物表もその 1 plan のみ。
  - **実測（本 task 実行中）**: `plan-tmux-workflow-stage1-ea4b6fd4` は approved、`tmux-workflow-discovery-ea4b6fd4` は deepseek で `in_progress`。`format_orchestrator_lines`（`show_headers=True`）の出力は次のとおりで、現在行は `現在: workflow待機中`、計画行は 1 行も無く、FLOW 行だけが `provider[deepseek/busy]` を示した。

    ```text
    要件 clarified=6 | 計画 approved=6 superseded=1
    task 未割当=6 割当済/実行中=6 完了=27
    現在: workflow待機中
    FLOW interview(要件)[confirmed] ━━━▶ plan(計画)[approved] ━━━▶ task[in_progress] ━━━▶ provider[deepseek/busy]
    対象要件 要件名 ... │ plan ... │ task 第①段階のworkflow現状と差分を監査 [in_progress] deepseek
    ```
- **影響**: 複数 agent が並行作業しているとき、monitor の「現在地カード」が何も指さない。要件の「各並行仕事の現在対象・status・次の処理が分かり進行中が目立つ」に反する。
- **扱い**: 現在行・計画欄を「plan の操作待ち」ではなく「進行中の作業単位（requirement 確認待ち / draft plan-work / review / approved plan の実装 task）」から導出し、複数件を並べて出す（第5章 PR 3）。

### F4 [高] 成果物の対象 repo が決まらないまま materialize され、docs PR にできない。承認 gate は manifest 不在で素通りする

- **docs の主張**: 対象 repository の `docs/workflows/<workflow-id>/` を作り、対象 repo の隣の専用 worktree で docs branch を切り PR にする。task 草案に `repo_dir` が無い・曖昧なら task を消さず `artifacts.state=needs_human` にする（`docs/workflow-artifacts-lifecycle.md:24,71-88`）。
- **runtime**:
  - `workflow-artifacts` の target は `--target-workspace` → task の `repo_dir` の一意なもの → **なければ workspace 自身**（`status.py:2467-2473`）。`agent-workflow-docs-pr` は target == workspace を拒否する（`bin/agent-workflow-docs-pr:58`）ので、target が workspace に落ちた時点で docs PR は作れない。
  - 本 plan の task は `repo=null, repo_dir=null, branch=null` のまま割り当てられ、成果物は `<workspace>/docs/workflows/plan-tmux-workflow-stage1-ea4b6fd4/`（git 管理外の workspace root）に生成された。`agent-context.json` の project 情報は read-only context で、task へ自動では入らない。
  - `plan-approve` は task の `repo_dir` から manifest を探し、見つからなければ docs PR gate をスキップする（F1 と同じ `status.py:1466-1473,1494-1497`）。repo 未定のまま承認できる。
- **影響**: 「成果物ごとに既存 workflow と照合し、repository push を一律の前提にしない」は満たしつつ、「review 可能な docs PR」を作る経路が repo 未定だと成立しない。gate も repo 未定だと効かない。
- **扱い**: plan に target repo（`repo` / `repo_dir`）を持たせ、未設定なら plan-approve を止める（needs_human 表示）。docs 成果物は repo 内にのみ materialize する（第5章 PR 1）。

### F5 [中] 割当 prompt と monitor に、JSON の保存場所・確認command が出ない

- **要件**: 「tmux pane にはJSON概要、保存場所、確認command を提示する」「成果物IDだけで終わらず利用者が pane から確認できる」。
- **runtime**: `assignment_prompt`（`agent-notify/status.py:237-274`）は task_id / plan_id / summary / goal / next_action / repo / worktree / branch / acceptance_criteria を出すが、task・plan・requirement JSON のパス、`workflow-artifacts` の出力先、確認用コマンド（例: `agent-status task-list`・`requirement-show`・`workflow-artifacts`・`@orch status`）は出さない。monitor 側は一部の操作ラベルに `@orch plan approve` / `@orch assign` を出すだけ（`monitor_data.py:274-282`、`monitor_data.py:573-575`）で、成果物パスや `agent-status requirement-show` / `workflow-artifacts` の案内は無い。plan-work の prompt にも docs PR 作成・review 依頼の具体 command は無い（`agent-notify/status.py:254-261`）。
- **扱い**: 割当 prompt・monitor の案内行に、artifact の絶対パスとコピー可能な読み取り command を 1〜2 行で足す（第5章 PR 3）。

### F6 [中] 自動 assign の失敗（`auto_assign.state=needs_human`）が monitor に出ない

- **docs の主張**: 自動 assign の失敗は plan 承認を戻さず、`auto_assign.state=needs_human` として monitor へ渡す（`docs/workflow-artifacts-lifecycle.md:109`、`docs/orchestrator-command-ingress.md:46`）。
- **runtime**: `orchestrator_queue.execute` は command の `result` に `auto_assign` を入れて返し、それは `orchestrator/commands/<id>.json`・`results/<id>.json` に残る（`orchestrator_queue.py:395-414`、`process_once:632-648`）。しかし monitor（`monitor_data.py` / `agent-notify/status.py`）は tasks/plans/requirements/agents しか読まず、`auto_assign` や `orchestrator/commands` を参照しない。
- **扱い**: auto_assign の結果を plan（例: `plan.auto_assign`）か monitor が読む state に記録し、monitor の警告行へ出す（第5章 PR 2）。

### F7 [中] stage の導出と docs の記述がずれている

- docs は `workflow.json` の `stage` を「plan.status、requirement confirmation、task の phase/state/task_status、docs PR の merge state から導出」し、`summary_human_review` / `plan_review` / `plan_human_review` / `implementation_assign` 等の表示契約を定める（`docs/workflow-artifacts-lifecycle.md:71,115-139`）。
- runtime の `_workflow_stage`（`status.py:2423-2444`）は **plan.status・ai_review・task.phase だけ**を使い、requirement の confirmation も docs PR の merge state も見ない。`summary_human_review` と `interview` の stage は存在しない。今回の manifest は `stage=implementation` だが、承認時に review も docs PR merge も無かった状態を反映していない。
- `workflow.json` の `docs_pr` は既存 manifest の値をそのまま保持するだけで（`status.py:2522`）、PR の merge state を再取得して更新する処理はない。`artifacts.reviews` は `review/*.md` を拾うだけ（`status.py:2527`）で、書く処理はない。
- `docs/workflow-artifacts-lifecycle.md:3` の「review結果は `status end` で常に orchestrator return へ保存」は過大で、runtime は `plan_work=true` かつ task_id が `plan-work-review-` で始まるときだけ return event を書く（`status.py:2367-2369`）。
- **扱い**: 表示用 stage の導出を 1 関数に集約し、docs の表と一致させる（または表を実装に合わせて正本化する）。manifest 再生成時に docs PR の状態を synchronous に確認しないなら、そう書く（第5章 PR 3・PR 4）。

### F8 [中] 1 つの requirement に複数の plan が作れる（重複 plan）

- `@orch plan` は同じ `plan_id` の再利用だけを見る（`orchestrator_queue.py:432-447`）。同じ requirement に別 plan_id の draft を作れてしまう。`assign-plan-work` は draft plan をファイル名順に走査して最初の 1 件を選ぶ（`status.py:491-612`）。monitor は 1 plan しか選ばない（F3）。
- **実測**: 本 requirement には `plan-interview-ea4b6fd4-...`（draft、後に `superseded`・ai_review=needs_human）と `plan-tmux-workflow-stage1-ea4b6fd4`（approved）が並存し、先行の plan-work-draft task は重複を検出して `resume_note` に残して終了していた。
- **扱い**: requirement ごとの active plan を 1 つに制限する（同じ requirement で別 plan_id の draft 作成を拒否、または明示的な supersede）。自動 plan 作成を入れる前に決める（第5章 PR 2、未決 D3）。

### F9 [中] plan-work draft 完了から review 開始への遷移が無い

- `assign-plan-work` が自動で始めるのは「task_ids が空で ai_review が None/not_started の draft（draft 作業）」と「ai_review が changes_requested（指摘対応）」だけ（`status.py:513-519`）。**task 草案ができた直後（task_ids あり・ai_review 未設定）** に review を始める分岐が無く、この状態では monitor の `plan_user_action` がそのまま `@orch plan approve` を出す（`monitor_data.py:238-240`）。
- plan-work-review task の end は orchestrator return を書くが（`status.py:2367-2369`）、その後の review 結果を plan.ai_review へ入れるのは手動 CLI（`plan-review` / `plan-review-import`）のまま。
- **扱い**: draft task の end で plan と task 草案の存在を検証し、docs PR 作成と review 依頼を自動で次段へ渡す。review 完了までは approve を提示しない（第5章 PR 1・PR 2）。

## 4. 既存機能の棚卸し（重複を作らないための境界）

| 既にあるもの | 実装場所 | 本書での扱い |
|---|---|---|
| interview run 保存・summary close・confirm | `orchestrator_queue.py:222-322` | そのまま使う。confirm 後の自動 plan 作成だけ足す |
| requirement artifact 保存・表示 | `status.py` `requirement-create` / `requirement-show` / `requirement-list`、`requirements/*.json` | そのまま使う。monitor/prompt にパスと閲覧 command を出す |
| plan / task draft 作成 | `@orch plan` / `@orch task-draft`、`status.py:161-295` | そのまま使う。target repo の記録と active plan 一意化を足す |
| plan-work 自動割当・stale 回復 | `status.py:481-617`、`agent-notify/status.py:780-797` | そのまま使う。draft 完了→review 遷移の分岐を足す |
| plan review 記録・fanout・import | `plan-review` / `plan-review-import` / `agent-orchestrator-fanout`、`provider_fanout.py` | 再利用する。docs PR cross-review 結果の取り込み口だけ接続する |
| docs 成果物生成 | `status.py:2457-2537`（`workflow-artifacts`）、`workflow_summary.py` | 再利用する。target repo 未定時の fail-closed と、repo 内 materialize の強制を足す |
| docs PR 作成 | `bin/agent-workflow-docs-pr` | 再利用する。自動経路（controller/monitor か orchestrator command）から呼ぶ |
| 承認 gate | `status.py:1395-1535`（`plan-approve`） | 再利用・強化する（新 pipeline plan は ai_review と docs PR merge 必須） |
| 割当・通知・pane 配送・advance | `assign-ready` / `advance` / `worker-poll` / `worker-delivered`、`agent-notify/status.py:293-380,751-806` | そのまま使う。prompt に場所と command を足す |
| monitor 描画データ | `monitor_data.py`、`agent-notify/status.py` | 拡張する（現在行・計画欄・案内行）。新しい monitor は作らない |
| cross-review / PR labels | `cross-review/`、`bin/agent-pr-create` | そのまま使う。docs PR も同じ経路で review する |

**作らないもの**: 新しい review engine、新しい state store / DB、別の monitor、docs PR 専用の review 手順、全成果物の一律 repository push。

## 5. 設計と実装対象（PR 分割案）

### 5.1 設計原則

1. **正本は state JSON のまま**。表示用の stage・現在地・warning は state から決定的に導出し、別の保存先を作らない。
2. **新規 workflow は fail-closed**。pipeline_managed の新 plan は、`ai_review=approved` と「対象 repo の workflow manifest に docs PR があり、GitHub 上で MERGED」が揃わない限り `plan-approve` を拒否する。legacy plan（閾値以前に作られた、または明示フラグ付き）の互換は残すが、新規作成 plan には `workflow_contract: v1` のような印を付けて区別する。
3. **既存部品を結ぶ**。review は cross-review、docs PR は `agent-workflow-docs-pr`、findings の記録は `plan-review` / `plan-review-import`、割当は `assign-ready` を使う。新規コードは「遷移を起こす」「結果を取り込む」「表示する」の薄い層に限る。
4. **tmux pane で人が確認できる**。monitor の現在行／案内行と割当 prompt に、成果物の絶対パスとコピー可能な読み取り command を出す。生 JSON 全量は pane に出さず、概要＋場所＋command にする。
5. **並行仕事を 1 件に潰さない**。現在行は作業単位の一覧（複数可）を出し、plan は選択 1 件ではなく「進行中または操作待ち」の全件を出す。

### 5.2 state 契約の追加（最小）

既存キーを増やしすぎない。追加を提案するのは次だけ。

- **plan**: `repo` / `repo_dir`（成果物と docs PR の対象 repo。plan 作成時または plan-work draft 時に確定）。`auto_assign`（controller が plan approve 後の自動割当結果を書く。`state: completed|needs_human`, `reason`）。
- **requirement**: 既存の `confirmation_status`（pending / confirmed）を表示の正本に使う（status の clarified と混同しない）。
- **task**: 既存の `plan_work` / `workflow_docs` の区別は不要。plan-work-draft の end を契機に controller/monitor が次段を判定する。
- **workflow.json**: 既存どおり派生。`docs_pr.state` は manifest 再生成時に最新化する（または「作成時の値」と明記して GitHub 確認は command に任せる）。
- **orchestrator command の結果**: 自動遷移・自動割当の失敗は command result だけでなく、monitor が読む plan/task のフィールドにも写す。

### 5.3 遷移の設計（あるべき姿）

```mermaid
stateDiagram-v2
  [*] --> interview: @orch interview
  interview --> summary_human_review: close（構造化JSON summary）
  summary_human_review --> plan_draft: confirm（人が確認）→ controllerがplan draftを自動作成
  plan_draft --> docs_review: plan-work draft taskのend（plan/task草案を検証）→ docs PR作成 + review依頼
  docs_review --> plan_draft: 指摘（changes_requested）→ plan-work review taskへ
  docs_review --> plan_human_review: docs PRがMERGED かつ review APPROVE（plan.ai_review=approved）
  plan_human_review --> implementation_assign: 人が @orch plan approve
  implementation_assign --> implementation: assign-ready → pane配送
  implementation --> done: 実装PR merge
```

- `summary_human_review`: monitor 現在行に `人:summary確認待ち`、summaryの概要、JSONパス、確認の案内（自然文で回答する旨と、JSONを読む command）を出す。`clarified` 件数に混ぜない。
- `confirm` 後: controller（または confirm を処理する同じ経路）が clarified requirement から plan draft を 1 つだけ自動作成し、既存の `assign-plan-work` 経路へ乗せる（人が `@orch plan` を打たなくてよい）。複数 active plan は拒否する（F8）。
- `plan_draft` 完了: plan-work-draft task の `status end` を monitor/controller が拾い、plan と task 草案の存在・target repo を検証する。docs PR が未作成なら `agent-workflow-docs-pr` を該当 repo で実行し、`docs_pr` を manifest に記録する。review は PR の既存 cross-review（作者以外の 2 provider）に任せ、結果は cross-review の report から `plan-review-import` 相当の形式で `plan.ai_review` へ取り込む（自動 approve はしない。全員 APPROVE のときだけ `approved`、それ以外は `changes_requested` / `needs_human`）。
- `docs_review` → `plan_human_review`: docs PR が MERGED かつ `ai_review=approved` のときだけ `plan_user_action` が `@orch plan approve` を出す。
- `approve` 後: 既存どおり `assign-ready`。auto_assign 失敗は `plan.auto_assign` に写し、monitor の警告行に出す。

### 5.4 PR 分割（各 PR は独立に review・test 可能にする）

#### PR 1 — 承認契約と fail-closed gate（状態遷移の契約）

- 変更:
  - `plan-create` / `@orch plan` に `repo` / `repo_dir`（または `--target-repo`）と新規契約の印を追加。未指定の新規 plan は docs 成果物の target を確定できないため、draft は作れるが approve で止まる。
  - `plan-approve`（`status.py:1395-1535`、`command_plan_approve`・`_verify_workflow_docs_pr`）で、新契約 plan は `ai_review` 必須（status=approved、findings 空）かつ manifest に `docs_pr` があり GitHub で MERGED であることを必須にする。manifest 不在・repo 未定・複数 repo で target 未指定は `needs_human` 系のエラー（fail-closed）。legacy 互換は `workflow_contract` 不在の plan に限定する。
  - `workflow-artifacts` の target 既定を workspace に落とさない（repo_dir 未指定なら明示エラー）。manifest 再生成時の `docs_pr.state` の扱いを決めて実装（最新化または固定値と明記）。
  - `plan_user_action` / `_workflow_stage` が `ai_review` 未設定や docs PR merge 前の approve を提示しないよう調整（docs の表と一致）。
- テスト: 未 review・未 merge・repo 未定・manifest 不在の各ケースで approve が拒否されること。legacy plan の既存テストが通ること。manifest が repo worktree にある既存テストの維持。
- 受入: F1, F4, F7（gate 部分）, F9（approve 提示部分）。

#### PR 2 — 第①段階の自動遷移（confirm → plan → docs PR/review → import → assign 通知）

- 変更:
  - `interview confirm` 成功時に controller が 1 つの plan draft を作成し、既存 monitor の `assign-plan-work` 経路へ乗せる（要件ごとの active plan 一意性チェックを含む。代替: 明示 supersede command）。
  - `status end`（`plan-work-draft-*`）を契機に、plan/task 草案の検証と docs PR 作成（`agent-workflow-docs-pr` 再利用）、review 開始の遷移を行う。失敗は task/plan を `needs_human` にして理由を残す。
  - cross-review の docs PR 結果を `plan.ai_review` へ取り込む小さな importer（既存の `plan-review` / `plan-review-import` の形式に合わせる。全員 APPROVE の判定は cross-review の既存 report を読む）。
  - auto_assign 失敗を `plan.auto_assign` に写し、monitor 警告へ出す。
- テスト: confirm→plan draft 自動作成、重複 active plan の拒否、draft end→docs PR/review 遷移、review 結果 import、auto_assign 失敗の状態記録。
- 受入: F1（自動経路）, F6, F8, F9。

#### PR 3 — monitor / tmux pane の現在地と確認情報

- 変更:
  - `monitor_data.py`: 現在行を「進行中の作業単位」の一覧から導出（requirement 確認待ち、draft plan-work、docs review、approved plan の割当待ち/実行中/review 待ち）。計画欄は `plan_user_action` が None の実行中 plan も含める。複数 plan を並べ、選択 plan 優先の既存挙動は FLOW 表側に限定する。要件集計は `confirmation_status` を分けて示す。
  - 現在地・案内行に artifact の場所と確認 command を出す（例: `要件JSON=<state-root>/requirements/<id>.json 確認=agent-status requirement-show --requirement-id <id>`、`成果物=<repo>/docs/workflows/<plan>/ 確認=agent-status workflow-artifacts --plan-id <plan>`）。幅が狭いときは command を優先して残す。
  - `assignment_prompt`（`agent-notify/status.py:237`）に task/plan/requirement JSON のパス、成果物フォルダ、読み取り専用 command（`agent-status task-list --plan-id ...`, `requirement-show`, `workflow-artifacts`）を追加。plan-work 用 prompt には docs PR/review の次 command も入れる。
  - `_workflow_stage` を拡張し、requirement confirmation・ai_review・docs PR 状態を反映する（PR 1 の契約と整合）。
- テスト: 実行中の approved plan があるとき `現在:` が `workflow待機中` にならず対象 task・status・次を示すこと、複数進行中を並べること、確認待ち requirement の表示、prompt のパス/command、狭い pane での省略順。
- 受入: F2（表示）, F3, F5, F7（表示部分）。

#### PR 4 — docs 同期

- 変更: `docs/workflow.md`・`docs/workflow-artifacts-lifecycle.md`・`docs/monitor.md`・`docs/orchestrator-command-ingress.md`・`docs/orchestrator-phase1-runbook.md` を上記実装に合わせて更新する（stage 表、表示契約、auto_assign の場所、docs PR/review の自動経路、`status end` の return 条件の正確化）。
- 受入: AC-05「workflow docs と tmux runtime の状態遷移・自動化が一致する」。

### 5.5 受入条件との対応

| 受入条件（plan） | 主に担保する PR | 確認方法 |
|---|---|---|
| interview/plan/task 成果物が cross-review 対象になる | PR 1・PR 2 | docs PR 作成→cross-review 起動→結果が plan.ai_review に入るテスト |
| tmux monitor で各並行仕事の現在対象・status・次の処理が分かり進行中が目立つ | PR 3 | 複数進行中 state の monitor_data / frame テスト、実 pane 確認 |
| tmux pane に JSON 概要と保存場所・確認 command を表示する | PR 3 | assignment_prompt と monitor 行のテスト |
| 成果物 ID だけで終わらず利用者が pane から確認できる | PR 2・PR 3 | パスと command が prompt/案内行に出るテスト |
| workflow docs と tmux runtime の状態遷移・自動化が一致する | PR 1〜PR 4 | 本書第3章の findings が各 PR で解消されたことの照合 |
| 変更に対するテストが成功 | PR 1〜PR 4 | 既存 unittest（`tests/`）＋追加テスト、`scripts/check-syntax.sh` |

## 6. 採用した判断

| ID | 判断 | 適用 | 実装 |
|---|---|---|---|
| D1 | 新契約の適用範囲 | interview confirmが作るplanだけworkflow contract v1とする。legacy planは既存挙動を保つ。 | PR 1 |
| D2 | summary確認後のplan作成 | confirmがplanを作成し、monitor/controllerがplan-workを割り当てる。人はdocs PR mergeとplan approveを行う。 | PR 2 |
| D3 | requirementごとのactive plan数 | draft/approvedを最大1つに制限し、別plan IDでの重複作成を拒否する。 | PR 2 |
| D4 | docs PR対象repository | plan所属taskのrepo/repo_dirが一意でworkspace内にある場合だけ進む。不足・複数・不正はneeds_human。 | PR 1・PR 2 |
| D5 | cross-review判定 | 現行PR headの全expected reviewer reportが揃ってから取り込む。全員APPROVEかつtest/secrets失敗なしでreview approvedとし、plan approveは自動化しない。 | PR 2 |
| D6 | monitorの表示量 | 現在行は進行中task、bot/controller状態、summary確認またはreview待ちを短く表示する。詳細はtask/plan/workflow artifact commandで確認する。 | PR 3 |

## 7. 根拠の再確認コマンド（参考）

```bash
# 本書が参照した state の確認例（<workspace> は調査対象 workspace のパス）
WS=<workspace>
bin/agent-status requirement-show --workspace "$WS" --requirement-id interview-ea4b6fd4-1208-439f-b851-56476c6ce44f
bin/agent-status workflow-artifacts --workspace "$WS" --plan-id plan-tmux-workflow-stage1-ea4b6fd4
cat "$WS/.agent-workflow/state/plans/plan-tmux-workflow-stage1-ea4b6fd4.json"
cat "$WS/docs/workflows/plan-tmux-workflow-stage1-ea4b6fd4/workflow.json"
# monitor_data の現在行（code 確認。agent-workflow の repository root で実行）
WS="$WS" python3 - <<'PY'
import os, sys; sys.path.insert(0, "src")
from pathlib import Path
from agent_workflow.monitor_data import task_records, format_orchestrator_lines
root = Path(os.environ["WS"]) / ".agent-workflow/state"
print("\n".join(format_orchestrator_lines(root, task_records(root), show_headers=True)))
PY
```

### 参照した主な箇所（main `f426ee7` 時点）

- 状態遷移・コマンド: `src/agent_workflow/status.py`（`plan-approve` 1395-1535、`_workflow_stage` 2423-2444、`workflow-artifacts` 2457-2537、`assign-ready` 384-480、`assign-plan-work` 481-617、`advance` 675-791、`plan-review` 859-901、`plan-review-import` 902-972、`status end` の return 2367-2369）
- orchestrator queue: `src/agent_workflow/orchestrator_queue.py`（`COMMANDS` 19、`execute` 176、`interview` 222-322、`plan` 382-452、`task-draft` 453-500、`_materialize_workflow_artifacts` 162-174）
- monitor/pane: `src/agent_workflow/monitor_data.py`（`plan_user_action` 195-244、`workflow_selected_plan` 339-352、`_current_workflow_text` 354-381、`workflow_flow_line` 383-405、`format_orchestrator_lines` 499-606）、`agent-notify/status.py`（`assignment_prompt` 237-274、`deliver_assignment_events` 293-380、`advance_merged_tasks` 751-806）
- CLI / prompt: `bin/agent-orchestrator-adapter`（`normalize` 19-117）、`bin/agent-orchestrator-provider:17`、`bin/agent-workflow-docs-pr:58,109`、`bin/@orch`
- docs: `docs/workflow.md:13-37,94-95`、`docs/workflow-artifacts-lifecycle.md:3,24,71-109,115-139`、`docs/monitor.md:80-97`、`docs/orchestrator-command-ingress.md:39,46`、`docs/orchestrator-phase1-runbook.md:87-89`、`docs/orchestrator-ai-phase-plan.md:145`、`docs/usage.md:79`
- 実 state: `plans/plan-tmux-workflow-stage1-ea4b6fd4.json`（`ai_review` キーなし、`approved`）、`workflow.json`（`docs_pr: null`、`stage: implementation`）、`tasks/tmux-workflow-discovery-ea4b6fd4.json`（repo 関連が null で割当）、`docs/`（git 管理外 workspace root に生成）
