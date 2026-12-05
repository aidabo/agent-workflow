# Remotion比較版

これはworkflow ffmpeg版とは別のRemotion compositionです。Claude側のvideo runnerとは別タスク・別directoryです。

```bash
npm install
mkdir -p public
ffmpeg -i /mnt/c/temp/workflow/agent-workflow-intro-male-v5.mp4 -vn -acodec pcm_s16le public/narration.wav
npm run render
```

出力は`out/workflow-intro-remotion.mp4`です。

実際のtmux／monitor／cross-review画面を使う場合は、private pathやcredentialを除去したdemo captureを`public/`へ置き、`Scene`のpanelを`<Img>`または`<OffthreadVideo>`へ差し替えます。
