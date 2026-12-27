# Verification matrix

| ID | Acceptance criterion | Test ID | Fixture | Expected result | Evidence path | Owner | Release gate |
|---|---|---|---|---|---|---|---|
| AC-01 | t07の1repo dry-runで対象repo制限と認証主体を確認できる | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-02 | 複数repoと組織repoへ段階拡大できる | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-03 | PR一覧・PR metadata・review・必要なlabel操作が動く | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-04 | token期限前更新と期限切れ停止が動く | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-05 | rate_limitとinstallation identityをmonitorと監査で確認できる | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-06 | tokenや秘密がrepo・ログ・reviewへ漏えいしない | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-07 | 既存のcooldown・cache・固定指数backoff・secondary rate limit対策が維持され、Retry-After / x-ratelimit-reset のヘッダー対応が新規実装として検証される | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-08 | 設定、docs、テスト、停止・復旧手順が整備される | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-09 | App token は API 操作（Metadata read・Pull requests read・Checks read・Issues/PR comments write・必要な label 操作）に限定され、PR 作成・git push・git fetch は既存の gh/git 認証のままで、Pull requests write / Contents read/write を使わない | TBD | TBD | TBD | TBD | TBD | TBD |
| AC-10 | 先行 Phase 0 の計測結果と人の Go 判断（decision-record.md・phase0-execution.md）へのリンクがあり、未通過では実装タスクを開始しない | TBD | TBD | TBD | TBD | TBD | TBD |
