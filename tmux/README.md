# tmux 設定（agent-workflow 向け）

agent-workflow は、エージェントを tmux のペインで動かします。このフォルダは、その tmux を使いやすくする設定です。主な対象は WSL2 と Windows Terminal です。

- スクショやファイルのパスを、キー一つでエージェントのペインに渡せます。
- どのペインに入力しているか、一斉入力中かどうかが、ペインの上の帯で分かります。
- monitor（`agent-notify/monitor.sh`）の掲示板から、`Prefix + L` で元のセッションへ戻れます。

[Oh my tmux](https://github.com/gpakosz/.tmux) の上に、自分の設定を足す作りです。

## ファイル

| ファイル | 置き場所（install.sh がリンクを張る） | 中身 |
|---|---|---|
| `tmux.conf.local` | `~/.tmux.conf.local` | Oh my tmux に足す設定。キー、ペインの帯、ステータスバー |
| `tmux-agent-helper.sh` | `~/.local/bin/tmux-agent-helper.sh` | スクショ・ファイルの受け渡しをするスクリプト |
| `install.sh` | — | 上の 2 つのリンクを張り、Oh my tmux が無ければ入れ、足りない道具を知らせる |

本体の `~/.tmux.conf`（Oh my tmux）は直しません。Oh my tmux が、最後に `~/.tmux.conf.local` を読み込みます。

## 入れ方

```bash
# 足りないものを見るだけ（何も変えない）
bin/agent-workflow tmux check

# 入れる
sudo apt install tmux fzf perl lsof
bin/agent-workflow tmux install
```

- `~/.tmux.conf` が Oh my tmux でなければ、`~/.local/share/oh-my-tmux` に clone し、`~/.tmux.conf` からリンクを張ります。
- 前からある `~/.tmux.conf` や `~/.tmux.conf.local` がリンクでないときは、`.bak-日時` を付けて退避してから置き換えます。
- tmux の中で実行したときは、その場で設定を読み直します。外で実行したときは、`Prefix + r` を押すか tmux を起動し直してください。
- リンクなので、このリポジトリを `git pull` すれば設定も新しくなります（反映は `Prefix + r`）。設定を直すときは、リポジトリのファイルを直します。

## キー

Prefix は `Ctrl+b` と `Ctrl+a` のどちらでも押せます（Oh my tmux の設定）。

| キー | 動き |
|---|---|
| `Prefix + v`・`Prefix + Insert`・`Alt+Insert` | クリップボードの画像を PNG に保存し、そのパスを今のペインに入力する。`Insert` は日本語入力のままでも押せる |
| `Prefix + S` | Windows の Screenshots フォルダから画像を選び、コピーしてパスを入力する |
| `Prefix + f` | 今のフォルダの下のファイルを fzf で選び、絶対パスを入力する |
| `Prefix + O` | 画像の保存フォルダをエクスプローラーで開く |
| `Prefix + w` | ペインの中身を見ながら、セッションとウィンドウを切り替える |
| `Prefix + L` | 前のセッションへ戻る（monitor の掲示板から作業のセッションへ戻る） |
| `Prefix + Ctrl+s` | 全ペイン同時入力の ON/OFF。ON の間は、帯に赤く「SYNC 一斉入力中」と出る |
| `Prefix + Ctrl+p` | 今のペインの履歴（3000 行）を `/tmp/tmux-pane-*.md` に保存し、less で開く |

Oh my tmux のキーのうち、よく使うものは次のとおりです。

| キー | 動き |
|---|---|
| `Prefix + r` | 設定を読み直す |
| `Prefix + e` | `~/.tmux.conf.local` を開いて直す（リンクなので、リポジトリのファイルが開く） |
| `Prefix + -`・`Prefix + _` | 上下・左右に分ける |
| `Prefix + h/j/k/l` | ペインを移る |
| `Prefix + H/J/K` | ペインの大きさを変える（右へ広げるのはマウスで枠をドラッグ） |
| `Prefix + +` | ペインを最大にする／戻す |
| `Prefix + Enter` | コピーモード（`v` で選び、`y` でコピー） |

### Oh my tmux とぶつかるので変えたもの

| 元のキー | 変えた先 | 理由 |
|---|---|---|
| 一斉入力の `e` | `Ctrl+s` | Oh my tmux の「設定を開く」 |
| 履歴を保存する `P` | `Ctrl+p` | Oh my tmux の「バッファを選ぶ」 |
| `L`（右へ広げる） | 前のセッションへ戻る | tmux の既定と、このリポジトリの monitor の説明に合わせた |

## 画面

- ペインの上に帯が出ます。中身は、番号・タイトル・動いているコマンド・直近に貼った画像の名前です。一斉入力中は、赤い印も出ます。
- 裏のウィンドウで出力が 10 秒止まると、ステータスバーに印が付きます。エージェントの作業が終わった目安になります。
- ステータスバーの右側は、Oh my tmux の既定からバッテリー表示を外したものです（WSL では正しく出ないため）。
- 色は TrueColor です。コピーしたものは、OSC 52 で Windows のクリップボードへも送ります。

## 環境変数

どれも省略できます。決めるときは、tmux を起動する前に `~/.bashrc` などで `export` します。

| 変数 | 既定 | 意味 |
|---|---|---|
| `TMUX_SHOT_DIR` | WSL: `/mnt/c/temp/images`、それ以外: `~/.cache/tmux-shots` | 貼った画像を置くフォルダ |
| `TMUX_SHOT_KEEP_DAYS` | `3` | この日数より古いファイルを、`TMUX_SHOT_DIR` の直下から消す（画像以外も対象）。`0` で消さない |
| `TMUX_WIN_SCREENSHOTS` | 自動で探す | Windows の Screenshots フォルダ（WSL のパス）。見つからないときに指定する |
| `OH_MY_TMUX_DIR` | `~/.local/share/oh-my-tmux` | install.sh が Oh my tmux を clone する場所 |
| `OH_MY_TMUX_REPO` | `https://github.com/gpakosz/.tmux.git` | Oh my tmux の clone 元 |
| `HELPER_BIN_DIR` | `~/.local/bin` | install.sh がヘルパーのリンクを置く場所。`tmux.conf.local` は `~/.local/bin` を呼ぶので、変えたときはそちらも直す |

`TMUX_SHOT_DIR` には、画像だけを置く専用のフォルダを使ってください。保持期間の削除は種類を問わず、`TMUX_SHOT_DIR` の直下にあるファイルが対象です。

Screenshots フォルダは、`TMUX_WIN_SCREENSHOTS`、Windows の「ピクチャ」の下（OneDrive に移したときも含む）、`C:\Users\<名前>\...` の順に探します。

### agent-workflow の画像フォルダとの関係

agent-workflow は、タスクに渡す画像を `$WORKSPACE/22-temp/images` から探します（[docs/context-and-references.md](../docs/context-and-references.md)）。貼った画像をタスクにも見せたいときは、`TMUX_SHOT_DIR` をそこに向けます。

```bash
export TMUX_SHOT_DIR="$HOME/work/legacy/22-temp/images"
export TMUX_SHOT_KEEP_DAYS=0   # タスクの画像を消さないように
```

`TMUX_SHOT_KEEP_DAYS` を `0` にしないと、3 日より古いファイルがそのフォルダから消えます（画像以外も含みます）。

## 画像の貼り付けの仕組み（WSL）

`Prefix + v` は、次の順に試します。

1. WSLg が動いていれば `wl-paste`（`wl-clipboard`）。BMP しか無いときは、ImageMagick の `convert` か `ffmpeg` で PNG にする
2. 動いていなければ、Windows の `powershell.exe` でクリップボードの画像を PNG に保存する

WSLg は、設定や Windows の状態によって起きていないことがあります。2 の方法があるので、`wl-clipboard` は入れなくても動きます。

Windows のコマンド（`powershell.exe`・`cmd.exe`・`explorer.exe`）は、PATH に無くても `/mnt/c/Windows` の下から探して呼びます。WSL の設定で Windows の PATH を足していなくても動きます。WSL の interop（Windows のプログラムを動かす機能）を切っていると、2 と `Prefix + O` は動きません。

## 要る道具

| 道具 | 入れ方 | 使うところ |
|---|---|---|
| tmux 3.2 以上 | `sudo apt install tmux` | 全体（ポップアップと太い枠線に 3.2 が要る） |
| perl・lsof | `sudo apt install perl lsof` | Oh my tmux |
| fzf | `sudo apt install fzf` | `Prefix + S`・`Prefix + f` |
| git | `sudo apt install git` | install.sh が Oh my tmux を clone するとき |
| wl-clipboard | `sudo apt install wl-clipboard` | 任意。WSLg が動いているときの画像の貼り付け。WSL 以外の Linux では要る |
| ImageMagick か ffmpeg | `sudo apt install imagemagick` | 任意。クリップボードに BMP しか無いとき |

## 音声入力（Win+H）

Win+H は、Windows に付いている音声入力です。話した言葉を、そのとき前に出ているウィンドウにキーボードの文字として送ります。Windows Terminal の中の tmux にも、そのまま入ります。

**WSL の中に入れるものはありません。** マイクと音声の聞き取りは Windows がするので、WSL 側にライブラリや PulseAudio、WSLg の設定は要りません。要るのは Windows 側の設定だけです。

### Windows 側の準備

1. **音声入力の言語**: 「設定」→「時刻と言語」→「言語と地域」で、日本語の「…」→「言語のオプション」を開き、「音声認識」が入っていなければ入れます。
2. **マイクの許可**: 「設定」→「プライバシーとセキュリティ」→「マイク」で、「マイクへのアクセス」と「デスクトップ アプリがマイクにアクセスできるようにする」を オン にします。
3. **音声認識の許可**: 「設定」→「プライバシーとセキュリティ」→「音声認識」に「オンライン音声認識」があれば、オン にします。
4. 日本語で入力するときは、IME を日本語にしてから Win+H を押します。

Windows のバージョンによって、項目の名前や場所が少し違うことがあります。

### tmux で使うときの注意

- 文字は**今フォーカスのあるペイン**に入ります。押す前に、帯と枠の色で、入力先のペインを確かめます。
- **一斉入力（`Prefix + Ctrl+s`）が ON だと、全ペインに入ります。** 帯に赤く「SYNC 一斉入力中」と出ているときは気を付けてください。
- 音声入力は Enter を自動では押しません。文を確かめてから、自分で Enter を押します。

## 確かめ方

```bash
bin/agent-workflow tmux check                        # 足りないもの
tmux show-messages | grep -iE 'error|unknown'        # 設定のエラー
tmux list-keys -T prefix v                           # キーの割り当て
```
