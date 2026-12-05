#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
voicevox_url="${VOICEVOX_URL:-http://127.0.0.1:50021}"
speaker="${VOICEVOX_SPEAKER_ID:-84}"
bgm_source="${BGM_SOURCE:-/mnt/c/temp/claude-pick/BGM/natsuyasuminotanken.mp3}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

command -v curl >/dev/null || { echo "missing command: curl" >&2; exit 2; }
command -v ffmpeg >/dev/null || { echo "missing command: ffmpeg" >&2; exit 2; }
command -v ffprobe >/dev/null || { echo "missing command: ffprobe" >&2; exit 2; }
[[ -f "$bgm_source" ]] || { echo "BGM file not found: $bgm_source" >&2; exit 2; }
curl -fsS "$voicevox_url/version" >/dev/null || {
  echo "VOICEVOX is not reachable: $voicevox_url" >&2
  exit 2
}

cat >"$tmp/scene-0.txt" <<'EOF'
agent-workflow。AI agentを、開発workflowとして安全につなぎます。
EOF
cat >"$tmp/scene-1.txt" <<'EOF'
まず全体を見ます。workspaceを中心に、worker、orchestrator、monitor、そしてcheckpointが一つの流れでつながっています。
EOF
cat >"$tmp/scene-2.txt" <<'EOF'
入口はworkspaceです。agents.yamlでClaude、DeepSeek、Codexなどの役割を定義し、agent orchでセッションを起動します。
EOF
cat >"$tmp/scene-3.txt" <<'EOF'
workerは実作業を担当します。各agentは別のpaneと役割を持ち、同じタスクを勝手に奪わず、状態を報告します。
EOF
cat >"$tmp/scene-4.txt" <<'EOF'
orchestratorは司令塔です。interviewで要件を集め、answerで確認し、assignでworkerへ渡します。変更操作には明示的な境界を残します。
EOF
cat >"$tmp/scene-5.txt" <<'EOF'
monitorは全体の観測窓です。未割当、実行中、レビュー中、完了を切り替えます。cross-reviewの指摘も、元のtaskを忘れずに追跡できます。
EOF
cat >"$tmp/scene-6.txt" <<'EOF'
tmuxではpaneを分けてworkerとorchestratorを同時に見られます。止めるときはdetachかterminateを選び、active taskをcheckpointへ保存します。
EOF
cat >"$tmp/scene-7.txt" <<'EOF'
再起動後はresumeから続けます。全体を見てから部品を動かし、確認して、また全体へ戻る。それがagent-workflowです。
EOF

for i in {0..7}; do
  curl -fsS -X POST -G "$voicevox_url/audio_query" \
    --data-urlencode "text@$tmp/scene-$i.txt" \
    --data-urlencode "speaker=$speaker" \
    -o "$tmp/query-$i.json"
  curl -fsS -X POST "$voicevox_url/synthesis?speaker=$speaker" \
    -H 'Content-Type: application/json' --data-binary "@$tmp/query-$i.json" \
    -o "$tmp/scene-$i.wav"
  ffprobe -v error -show_entries format=duration -of csv=p=0 "$tmp/scene-$i.wav" \
    >"$tmp/duration-$i.txt"
done

cat >"$tmp/concat.txt" <<EOF
$(for i in {0..7}; do printf "file '%s'\n" "$tmp/scene-$i.wav"; done)
EOF
mkdir -p "$root/public"
ffmpeg -hide_banner -loglevel error -y -f concat -safe 0 -i "$tmp/concat.txt" \
  -c:a pcm_s16le "$root/public/narration.wav"
narration_duration="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$root/public/narration.wav")"
ffmpeg -hide_banner -loglevel error -y \
  -i "$root/public/narration.wav" -stream_loop -1 -i "$bgm_source" \
  -filter_complex "[0:a]loudnorm=I=-16:TP=-1.5:LRA=7[narr];[narr]asplit=2[narr_main][narr_side];[1:a]volume=0.06[bgm];[bgm][narr_side]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=300:makeup=1[duck];[narr_main][duck]amix=inputs=2:duration=first:dropout_transition=2[mixed];[mixed]loudnorm=I=-16:TP=-1.5:LRA=7[normalized];[normalized]apad,atrim=duration=${narration_duration},asetpts=N/SR/TB[out]" \
  -map '[out]' -t "$narration_duration" -c:a pcm_s16le "$root/public/mix.wav"
printf 'scene durations (seconds): '
paste -sd, "$tmp/duration-"*.txt
printf 'narration seconds: '
ffprobe -v error -show_entries format=duration -of csv=p=0 "$root/public/narration.wav"
printf 'mix seconds: '
ffprobe -v error -show_entries format=duration -of csv=p=0 "$root/public/mix.wav"
