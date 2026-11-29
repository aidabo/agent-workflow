# Agent branch lifecycle

agent は、作業対象の main/default branch を直接変更せず、目的・PR系列ごとに専用 branch を作成して作業する。

ただし、同一 repository で目的・PR・作業系列が同じ task は、完了まで既存の branch/worktree を再利用してよい。task ごとに機械的に新しい branch やフォルダを増やしてはいけない。

## 作業開始

- 現在の branch、workspace、未commit変更を確認する。
- 既存の未完了 task が同じ branch を使用していないことを確認する。
- 既存 branch/worktree を検索し、目的・PR・作業系列が一致するものがあれば再利用する。
- 同じ目的でも別PR、別担当、異なる依存関係、または同時編集の衝突がある場合は分離する。
- task state に branch 名と開始時の HEAD を記録する。
- checkpoint と PR の branch は同じ task のものに限定する。

## 作業完了

task が `done` になったら、agent は branch を残し続けず、次の順番で不要性を確認する。

1. PR が merge 済み、または明確に close 済みであることを確認する。
2. 未push commit、未commit変更、未送信レビュー対応がないことを確認する。
3. その branch を使う別 task、agent、worktree がないことを確認する。
4. 不要であることを checkpoint / task の `next_action` または完了報告に記録する。
5. その後に local branch と専用 worktree を削除する。

同じ目的の後続 task が残っている場合は削除せず、同じ branch/worktree を継続利用する。task の完了だけでなく、目的・PR系列全体が完了した時点で整理する。

remote branch の削除は、PR の状態とチームの保持方針を確認してから行う。削除対象が曖昧な場合、または未merge・未push・別task利用中の場合は削除せず、`needs_human` として報告する。

## 推奨確認例

```bash
git status --short --branch
git log --oneline --decorate -5
git worktree list
git branch --contains <merge-commit>
```

確認後の削除例（対象を明示すること）：

```bash
git worktree remove <専用worktree>
git branch -d <不要なlocal-branch>
git push origin --delete <不要なremote-branch>  # remote保持方針で許可された場合だけ
```

`git branch -D`、未確認の worktree 削除、未merge branch の強制削除は禁止する。

workflow stateから完了系列だけを安全に確認するには、まずdry-runを実行する。

```bash
bin/agent-workflow branch-cleanup
```

内容を確認した候補だけlocal worktreeとlocal branchを整理する場合は`--apply`を付ける。remote branchはこのcommandでは削除しない。

`branch-cleanup`はlocal Gitのancestor関係（`git branch --merged`）で判定する。GitHubでsquash mergeされたbranchはancestorにならないため自動候補にはせず、PRのMERGED状態・未commit/未push変更・他task利用を人が確認して手動整理する。

```bash
bin/agent-workflow branch-cleanup --apply
```
