# Remotion比較版

これはworkflow ffmpeg版とは別のRemotion compositionです。Claude側のvideo runnerとは別タスク・別directoryです。

```bash
npm install
mkdir -p public
# Generate the source narration with the repository's local Voicevox renderer.
bash ../../scripts/build-intro-video.sh .artifacts/agent-workflow-intro-ja.mp4
ffmpeg -y -i .artifacts/agent-workflow-intro-ja.mp4 -vn -acodec pcm_s16le public/narration.wav
cp /mnt/c/temp/claude-pick/BGM/natsuyasuminotanken.mp3 public/bgm.mp3
npm run render
```

Node.js 20以上、ffmpeg/ffprobe、`Noto Sans CJK JP`、およびRemotionのブラウザ実行環境が必要です。

出力は`out/workflow-intro-remotion.mp4`です。

実際のtmux／monitor／cross-review画面を使う場合は、private pathやcredentialを除去したdemo captureを`public/`へ置き、`Scene`のpanelを`<Img>`または`<OffthreadVideo>`へ差し替えます。

この比較版は、既存のffmpeg版とClaude側のvideo runnerから独立しています。Remotionの依存バージョンは`package.json`で固定し、生成音声・BGM・レンダリング成果物はgit管理しません。現在のBGMは「夏休みの探検」を低音量で使用しています。
