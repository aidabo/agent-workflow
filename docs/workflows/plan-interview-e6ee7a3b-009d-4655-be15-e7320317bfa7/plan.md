# Plan: 対象repoだけに最小権限でアクセスする短命Installation tokenを、cross-review・monitor・orch・ghで安全に利用できる。

- plan_id: `plan-interview-e6ee7a3b-009d-4655-be15-e7320317bfa7`
- requirement_id: `interview-e6ee7a3b-009d-4655-be15-e7320317bfa7`
- status: `draft`
- review: `needs_human`

## 目的

対象repoだけに最小権限でアクセスする短命Installation tokenを、cross-review・monitor・orch・ghで安全に利用できる。

## 完了条件

- t07の1repo dry-runで対象repo制限と認証主体を確認できる
- 複数repoと組織repoへ段階拡大できる
- PR一覧・PR metadata・review・必要なlabel操作が動く
- token期限前更新と期限切れ停止が動く
- rate_limitとinstallation identityをmonitorと監査で確認できる
- tokenや秘密がrepo・ログ・reviewへ漏えいしない
- 既存のcooldown・cache・secondary rate limit対策が維持される
- 設定、docs、テスト、停止・復旧手順が整備される
