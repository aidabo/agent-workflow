# Plan: まずPhase 0でリクエスト発生源、削減効果、停止・再開、tenant分離、repo増加時の拡張性と費用対効果を計測・設計し、その結果でGitHub Appを導入・見送り・段階導入する。

- plan_id: `plan-interview-2c874345-152d-436b-9637-d59504cb8219`
- requirement_id: `interview-2c874345-152d-436b-9637-d59504cb8219`
- status: `approved`
- review: `approved` (docs PR #219, reviewed head `2b5f7a965f8d5a9e3a5c193083d042ca5e148529`, Claude and DeepSeek)

## 目的

まずPhase 0でリクエスト発生源、削減効果、停止・再開、tenant分離、repo増加時の拡張性と費用対効果を計測・設計し、その結果でGitHub Appを導入・見送り・段階導入する。

## 完了条件

- API発生源をmachine・process・repo・operation別に測定できる
- polling/cache/cooldownによるリクエスト削減量を比較できる
- monitor/@orchの停止理由、対象、次回再試行、復旧方法の表示契約が定義される
- tenant識別子 + repo + PR + head SHA + workflow目的でcross-review重複防止の設計と検証観点が定義される
- tenantごとのtask/review/secret境界とInstallation/repo quota共有がdiagram化される
- repo数・開発者数の増加を固定上限なしで段階検証できる
- GitHub App導入・見送り・段階導入の費用対効果判断表がある
- 成果物をworkflow docs PRとしてcross-reviewできる
- Phase 0完了後に本実装のhigh-risk計画へ明示的に引き継げる
