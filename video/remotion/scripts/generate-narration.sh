#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
voicevox_url="${VOICEVOX_URL:-http://127.0.0.1:50021}"
speaker="${VOICEVOX_SPEAKER_ID:-84}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

command -v curl >/dev/null || { echo "missing command: curl" >&2; exit 2; }
command -v ffmpeg >/dev/null || { echo "missing command: ffmpeg" >&2; exit 2; }
command -v ffprobe >/dev/null || { echo "missing command: ffprobe" >&2; exit 2; }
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
orchestratorは司令塔です。interview、answer、assignなどのcommandを受け、確認できる境界を保ちながらworkerへ渡します。
EOF
cat >"$tmp/scene-5.txt" <<'EOF'
monitorは全体の観測窓です。未割当、実行中、レビュー中、完了を切り替え、過去のtaskもスクロールして確認できます。
EOF
cat >"$tmp/scene-6.txt" <<'EOF'
止めるときはdetachかterminateを選びます。terminateではactive taskをcheckpointへ保存し、次のresume commandを残します。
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
printf 'scene durations (seconds): '
paste -sd, "$tmp/duration-"*.txt
ffprobe -v error -show_entries format=duration -of csv=p=0 "$root/public/narration.wav"
