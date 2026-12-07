# contextとreference

## agent-context.json の役割

`agent-context.json` は agent が作業対象と参照資料を見つけるための read-only 設定です。product
data、taskの正本、秘密情報の保管場所ではありません。agentはこのファイルを編集せず、resolverの
結果に含まれる既存の `repo_dir`、`screenshot_dirs`、`reference_dirs`、`screenshots` を参照します。

```bash
bin/agent-status context \
  --context-file "$WORKSPACE/agent-context.json" \
  --project 01-ghost-front \
  --task-file "$WORKSPACE/.agent-workflow/state/tasks/<task-id>.json"
```

`screenshot_dirs`、`reference_dirs`、`screenshots` は workspace default → project → task の順に
重複排除してマージします。一方、`repo_dir` は task → project の順で、task指定が優先されます。
通常のworkspaceでは default screenshot directory は `$WORKSPACE/22-temp/images` です。画像は自動送信
されず、agentが必要なときに既知のpathから読み取ります。存在しないpath、secret directory、`.env`、
credential directoryは拒否されます。workspace外の非secret pathは `allow_external_nonsecret: true`
を明示した場合だけ、warning付きで許可されます。

## workspace設定

workspace（例: `${WORKSPACE}`）はgit管理外で、repositoryごとの設定をまとめる。
下の`${WORKSPACE}/11-agent-workflow`参照は切替後の設定例である。移行中は、旧cross-reviewや
launcherの参照を`${WORKSPACE}/10-agent-tools`に残し、cutover後に新pathへ切り替える。

```json
{
  "workspace_root": "${WORKSPACE}",
  "default_screenshot_dirs": ["${WORKSPACE}/22-temp/images"],
  "default_reference_dirs": [
    "${WORKSPACE}/01-ghost-front/docs",
    "${WORKSPACE}/11-agent-workflow"
  ],
  "projects": {
    "01-ghost-front": {
      "repo": "aidabo/jibunsee-react",
      "repo_dir": "${WORKSPACE}/01-ghost-front",
      "screenshot_dirs": ["${WORKSPACE}/22-temp/images"],
      "reference_dirs": [
        "${WORKSPACE}/01-ghost-front/docs/ai",
        "${WORKSPACE}/01-ghost-front/docs/development",
        "${WORKSPACE}/01-ghost-front/tenants"
      ]
    }
  },
  "heartbeat_interval_seconds": 60,
  "stale_after_seconds": 600
}
```

## task固有設定

```json
{
  "task_id": "stackpage-042",
  "repo": "aidabo/jibunsee-react",
  "repo_dir": "${WORKSPACE}/01-ghost-front",
  "screenshots": [
    "${WORKSPACE}/22-temp/images/Screenshot_11.png",
    "${WORKSPACE}/22-temp/images/Screenshot_12.png"
  ],
  "reference_dirs": [
    "${WORKSPACE}/06-stackpage",
    "${WORKSPACE}/01-ghost-front/docs/development"
  ]
}
```

## 解決ルール

```text
task references override same-kind project references; project references override workspace defaults;
different directories are merged and deduplicated by normalized path.

Phase 1のresolverはJSON（`agent-context.json`とtask JSON）を読む。YAML依存は追加しない。
```

monitorに表示するのは次のmetadataだけにする。

- screenshot folder
- 最新画像のbasenameと更新時刻
- reference folder
- task固有の参照件数

画像ファイルを自動的にagentや外部サービスへ送らない。agentが必要な時に、既知のpathを
開いて確認する。不存在、読み取り不可、workspace外のpath、secret directory、`.env`、
credential directoryは既定で拒否する。明示的に許可された非secretのworkspace外referenceだけ
warning付きで許可する。
