# Remotion比較版

これはworkflow ffmpeg版とは別のRemotion compositionです。Claude側のvideo runnerとは別タスク・別directoryです。

```bash
npm install
mkdir -p public
# Generate the source narration with the repository's local Voicevox renderer.
bash ../../scripts/build-intro-video.sh .artifacts/agent-workflow-intro-ja.mp4
ffmpeg -y -i .artifacts/agent-workflow-intro-ja.mp4 -vn -acodec pcm_s16le public/narration.wav
npm run render
```

仕様・plan・taskのmanifestから説明動画を作る場合は、workflowの`video-requests/<command-id>.json`を指定します。

```bash
npm run render-explain-video -- /path/to/video-request.json out/explain-video.mp4
```

既存のChromeを使う場合は`REMOTION_BROWSER=/usr/bin/google-chrome`を指定できます。未指定でChromeが見つからない場合はRemotionがHeadless Shellを取得します。

このrunnerはmanifestを検証して、目的・対象範囲・plan・taskを4シーン（各6秒、合計24秒）で説明します。taskや配列が多い場合は画面内に要約し、残件数を表示します。`language`／`voice`／`bgm`はmanifestに保存されますが、この無音runnerでは音声・BGMの選択には使いません。音声とBGMは別途mixしてから追加します。

Node.js 20以上、ffmpeg/ffprobe、`Noto Sans CJK JP`、およびRemotionのブラウザ実行環境が必要です。

通常のworkflow紹介動画の出力は`out/workflow-intro-remotion.mp4`、manifest説明動画の出力は`out/explain-video.mp4`です。

実際のtmux／monitor／cross-review画面を使う場合は、private pathやcredentialを除去したdemo captureを`public/`へ置き、`Scene`のpanelを`<Img>`または`<OffthreadVideo>`へ差し替えます。

この比較版は、既存のffmpeg版とClaude側のvideo runnerから独立しています。Remotionの依存バージョンは`package.json`で固定し、レンダリング成果物と音声はgit管理しません。
