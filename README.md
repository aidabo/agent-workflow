# agent-workflow

Claude・Codex・DeepSeek などの AI agent を tmux の pane で並べて動かし、
**要件 → 計画 → task → PR → cross-review → マージ** を bot が進める仕組みです。人がやるのは、要件を話す・計画と PR を見てマージする、だけを目指しています。

- 特定の製品や workspace に固定されません。workspace（複数の repo をまとめたフォルダ）をひとつ決めて使います。
- 状態は workspace の `.agent-workflow/` に置き、1 つの monitor で agent・task・PR・レビューを見ます。

```text
<workspace>/
├── agents.yaml          # pane の一覧（agent-workflow init が作る）
├── workflow.yaml        # 任意。無ければ既定値
├── agent-context.json   # 任意。スクショ・参照資料・動画の置き場など
├── 11-agent-workflow/   # この repo
├── your-app/            # 対象の repo（いくつでも）
└── ...
```

## 1. 初回設定

上から順に行います。どれも何度実行しても安全です。
コマンドのパス（`bin/…`・`cross-review/…`）は **この repo（`<workspace>/11-agent-workflow`）の中** から見たものです。手順 5 だけ workspace のフォルダで実行します。

| # | やること | コマンド・確認 |
|---|---|---|
| 1 | 道具を入れる | `git` `gh` `python3`（3.10 以上）`tmux` `flock` `cron`。WSL は `/etc/wsl.conf` の `[boot] systemd=true` で cron が自動起動 |
| 2 | AI の CLI を入れてログイン | 使うものだけ: `claude`、`codex`（npm。nvm なら default の版に入れる）、DeepSeek は claude CLI を DeepSeek に向ける起動スクリプト `deepseek` を PATH に置く（`DEEPSEEK_API_KEY` はそのスクリプトか環境で設定）、gemini は `npm install -g @google/gemini-cli`（nvm なら default の版に）→ `gemini` を一度起動してログイン、または `~/.gemini/.env` に `GEMINI_API_KEY=` を書き、`gemini` の `/auth` で「Gemini API Key」を選ぶ（`~/.gemini/settings.json` が Google ログインのままだと、キーがあってもログイン待ちで止まる。キーの値はリポジトリに書かない） |
| 3 | GitHub にログイン | `gh auth login`（下の「2. GitHub の設定」） |
| 4 | この repo を workspace に clone | `git clone <this repo> <workspace>/11-agent-workflow` |
| 5 | workspace を用意 | `cd <workspace> && 11-agent-workflow/bin/agent-workflow init`、終わったら `cd 11-agent-workflow` に戻る。GitHub の repo を cross-review の対象（`cross-review/config.local.sh`）に、使える CLI で `agents.yaml` を作る。中身を見せてから書き、あるファイルは上書きしない |
| 6 | テストを走らせたい repo を書く | 任意: `cross-review/config.local.sh` の `test_cmds_for` |
| 7 | 確認 | `bin/agent-workflow check`（gh・道具・REPOS）、`cross-review/install.sh --check`（cron から CLI が見つかるか） |
| 8 | skill を入れる | 自動: 起動（手順 9）のたびに、workspace の repo にある `skills/*`（例: 計画の説明動画を作る `product-intro-video`）を、`providers.conf` にある CLI（claude・codex・gemini など）のうち入っているものにリンクで入れる。同じ名前の自分の skill は変えない。中身を見たいときは `bin/agent-workflow skills install`、止めるなら `AGENT_WORKFLOW_NO_SKILLS=1` |
| 9 | 起動 | `bin/agent-workflow agent orch` と、別の端末で `bin/agent-workflow monitor` |

起動すると cron（cross-review の巡回 2 分ごと・merge observer 5 分ごと）と workspace の skill が自動で入ります。要らなければ `bin/agent-workflow cron uninstall`（以後は自動で入れ直さない）。agent-workflow の PR をマージしたら、この checkout で `git pull` します（cron は次の回から新しい版で動く）。自動にしたいときは `cross-review/config.local.sh` に `AGENT_WORKFLOW_SELF_UPDATE=1` を書くと、merge observer が最後に origin/main に早送りします（main にいて、git 管理のファイルに手の変更が無いときだけ）。既定が手動なのは、agent がまちがってこの checkout で作業した跡を、人が見て直せるようにするためです。

tmux のキー設定（スクショの受け渡し・`Prefix + L`）は `bash tmux/install.sh`。詳しくは [tmux/README.md](tmux/README.md)。

## 2. GitHub の設定（gh と token）

PR の作成・レビュー結果のコメント・ラベルは、すべて `gh` のログインで行います。cron の巡回も同じログインを使います。

```bash
gh auth login          # GitHub.com → HTTPS か SSH → ブラウザか token
gh auth status         # ログインと token の種類を確認
```

| 方式 | 向いている場合 | 必要な権限 |
|---|---|---|
| ブラウザでログイン（OAuth） | 自分の PC で手早く | 既定の `repo` で足りる（組織の repo なら `read:org` も） |
| fine-grained token（`github_pat_…`） | 触れる repo を絞りたい | 対象 repo だけ選び、**Contents: Read and write**（push・fetch）、**Pull requests: Read and write**（作成・コメント・ラベル付け）、**Issues: Read and write**（ラベルを作る）。Metadata: Read は自動 |

- token は gh が保存します（keyring か `~/.config/gh/hosts.yml`）。リポジトリや設定ファイルに書かないでください。
- cron から gh が使えるかは `cross-review/install.sh --check` で確かめられます。
- GitHub API は 1 時間 5000 回までです。monitor の 1 行目に残りが出ます。

**PR に付くラベル**（`bin/agent-pr-create`。pane の中では `gh pr create` もこれを通る）:

| ラベル | 意味 |
|---|---|
| `author:<LLM>`・`provider:<LLM>` | PR を作った **実際の LLM**（CLI ではない。claude CLI で DeepSeek を動かせば deepseek）。名乗りが pane と違えば PR は作られない |
| `base:<branch>` | PR の行き先 branch |
| `machine:<名前>` | PR を作ったマシン |

cross-review は作者以外の LLM がレビューします。PR 本文には `## Author test report`（head の SHA・実行したテストと結果）を書きます。決まりは [cross-review/PROTOCOL.md](cross-review/PROTOCOL.md)。

## 3. ふだんの使い方

```bash
bin/agent-workflow agent orch     # worker の pane と orchestrator（bot）を起動
bin/agent-workflow monitor        # 状態を見る画面
```

worker のどの pane からでも `@orch` で bot に頼めます（session を切り替えなくてよい）。

| こんなとき | すること |
|---|---|
| やりたいことがある | `@orch interview`。一問ずつ聞かれ、ソースや docs で分かることは先に調べてくれる。最後に要約を確認すると計画ができる |
| 計画を承認する | 計画の docs PR をマージする（これが承認。bot が task を作って空いた agent に割り当てる） |
| 計画の要点を動画で説明してほしい | `@orch explain-video`（`--lang en` なども可）。空いた agent が 1.5〜3 分の動画を作り、`.agent-workflow/state/videos/` に置く |
| 状態を見る | monitor、または `@orch status` / `@orch tasks` |
| PR を見る | monitor の PR 欄。レビューは自動、マージは人 |
| pane を閉じてしまった | `@orch pane-restore` |
| 画面だけ離れる／終わる | `bin/agent-workflow shutdown --detach` ／ `--terminate`（再開情報を保存） |

よく使うコマンドの一覧は [docs/commands.md](docs/commands.md)、起動・終了・再開の手順は [docs/operator-guide.md](docs/operator-guide.md)。

## 4. 流れ

```text
要件（@orch interview）→ 計画の docs PR → 人がマージ（承認）→ bot が task を割り当て
  → agent が実装・test → PR → cross-review（作者以外の LLM）→ 人がマージ → 次の task
```

- 3 日以上人の返事を待つものは、記録を docs に残して棚上げします。
- agent の作業 branch は目的ごとに作り、同じ目的の後続 task で使い回します（[docs/branch-lifecycle.md](docs/branch-lifecycle.md)）。

## 5. 設定ファイル

| ファイル | 中身 | 作り方 |
|---|---|---|
| `<workspace>/agents.yaml` | pane の一覧（`cli:` は claude・codex・deepseek・gemini・none） | `agent-workflow init` |
| `agent-notify/providers.conf` | 使える AI CLI（provider）の一覧。リポジトリに 1 つ（git 管理、workspace ごとではない）。[docs/usage.md](docs/usage.md#providersconfai-cli-の一覧) | 新しい CLI を足すときだけ編集 |
| `cross-review/config.local.sh` | cross-review の対象 repo（`REPOS`）、テスト、`EXTRA_PATH` | `agent-workflow init`（git には入れない。`CROSS_REVIEW_CONFIG` で別の場所も可） |
| `<workspace>/workflow.yaml` | session 名・自動進行の方針など | 任意。`workflow.yaml.example` を写す。確認は `bin/agent-workflow config` |
| `<workspace>/agent-context.json` | スクショ（`default_screenshot_dirs`）や参照資料（`default_reference_dirs`）の置き場、project ごとの設定、出来た動画のコピー先（`temporary_dirs.videos`） | 任意。[docs/context-and-references.md](docs/context-and-references.md) |

`agents.yaml` は `AGENTS_YAML` → workspace 直下 → `agent-notify/agents.yaml`（ひな形）の順に探します。今の `cli:` に書ける名前は claude・codex・deepseek・gemini と `none` です（一覧は `providers.conf`、`bin/agent-workflow providers` で見られる）。新しい CLI は一覧に 1 行足すだけでは使えず、[docs/adding-a-provider.md](docs/adding-a-provider.md) の手順（起動のしかたなど）も要ります。

**保存場所**: task・計画などの状態は `<workspace>/.agent-workflow/state/`、レビュー結果は `<workspace>/.agent-workflow/reviews/`、cross-review の作業用の状態とログは `~/.cache/agent-workflow/` です。どれも git には入りません。

## 6. 詳細資料

- [docs/commands.md](docs/commands.md)：よく使うコマンド（こんなときはこれ）
- [docs/operator-guide.md](docs/operator-guide.md)：起動・操作・終了・再開
- [docs/usage.md](docs/usage.md)：コマンド・設定・cron の詳細、手で操作する例
- [docs/workflow.md](docs/workflow.md)：要件から マージまでの今の流れ
- [docs/interview-plan-task-video.md](docs/interview-plan-task-video.md)：interview から計画・task・動画まで
- [docs/monitor.md](docs/monitor.md)：monitor の見方
- [docs/architecture.md](docs/architecture.md)：構成と repo の境界
- [cross-review/README.md](cross-review/README.md)・[cross-review/PROTOCOL.md](cross-review/PROTOCOL.md)：cross-review
- [tmux/README.md](tmux/README.md)：tmux 設定・音声入力
