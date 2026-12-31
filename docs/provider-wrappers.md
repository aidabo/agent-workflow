# provider wrapper

`bin/agent-provider`は、既存のorchestrator runnerが渡すJSON requestをClaude/Codex/DeepSeekのCLIへ接続する標準wrapperです。

設定例（認証情報はconfigへ書かず、各CLIの認証または環境変数で管理する）:

```json
{
  "providers": {
    "claude": ["/path/to/11-agent-workflow/bin/agent-provider", "claude"],
    "codex": ["/path/to/11-agent-workflow/bin/agent-provider", "codex"],
    "deepseek": ["/path/to/11-agent-workflow/bin/agent-provider", "deepseek"]
  }
}
```

DeepSeekのCLI commandは固定せず、`AGENT_WORKFLOW_DEEPSEEK_COMMAND`に利用者のlauncherを設定する。launcherはstdinからpromptを受け、`--print -`を引数に付けた呼び出しでstdoutへJSONだけを返す必要がある。wrapperはrequestのpreflightとpayloadをstdinでpromptへ渡し、resultだけをstructured JSONとして返す。会話全文、認証情報、providerのstderrは保存・転送しない。DeepSeek launcherがClaude Codeへ`exec`してもprovider identityはClaudeではなくDeepSeekであり、起動元の`CROSS_REVIEW_AGENT=deepseek`／`AGENT_WORKFLOW_PROVIDER=deepseek`を子プロセスへ継承する。monitor・通知はCLI実行ファイル名や`Co-Authored-By`ではなくこの環境変数を使う。PR作者と task の担当は、さらに実際の LLM の行き先（`ANTHROPIC_BASE_URL`など）で確かめる（`src/agent_workflow/llm_identity.py`）。

Claude wrapperは`--restricted`、`--strict-mcp-config`、`--setting-sources ""`で起動し、OAuth認証を維持しながらsettings／hooks／MCPの影響を抑える。Codexは`-s read-only`、Geminiは`--approval-mode plan`（読み取り専用。`AGENT_WORKFLOW_GEMINI_COMMAND`で変更可）で起動する。どちらも非対話で、promptはargvではなくstdinへ渡す。providerが返すJSONはrunner側でschemaとsecretを再検証してから`--output`へ保存する。runnerはwrapperより5秒長いtimeoutを持ち、wrapperはprovider専用process groupを終了する。`--timeout`は6秒以上にする（例：300秒ならwrapperは295秒）。DeepSeek launcherは可能なら`exec`で本体を置き換える。

現状のrunnerは通常のinterview／plan／critic／verifierを1回につき1 provider・1 outputで実行する。複数critic／verifierのfan-outは下記の`orchestrator fanout`で実装済みであり、provider名・operation・preflightの`git.head`を持つfindingを集約する。providerのresult同士を直接上書きせず、相違は`needs_human`で停止する。

runtime fan-outはcritic／verifier専用で、次のように実行する。

```bash
bin/agent-workflow orchestrator fanout critic --workspace "$PWD" \
  --provider claude --provider codex --provider deepseek \
  --config providers.json --input plan.json
```

出力は`orchestrator-findings/critic-findings.json`に0600で保存される。各findingにはprovider、operation、preflightのgit HEADが含まれ、成功時は`result`、失敗時は`error`を持つ。全providerのresultが一致してもstatusは`pending`（自動approve／assignはしない）で、result不一致、provider失敗、実行中のHEAD変更がある場合は`needs_human`になる。

人が内容を確認した後、`bin/agent-workflow status plan-review-import --plan-id <plan> --input orchestrator-findings/critic-findings.json`でplanの`ai_review`へ取り込む。`needs_human`は`changes_requested`として記録され、`pending`も自動approveされない。
