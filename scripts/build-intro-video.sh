#!/usr/bin/env bash
set -euo pipefail

workflow_root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
output="${1:-$workflow_root/.artifacts/agent-workflow-intro-ja.mp4}"
voicevox_url="${VOICEVOX_URL:-http://127.0.0.1:50021}"
speaker="${VOICEVOX_SPEAKER_ID:-2}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

for command in curl ffmpeg ffprobe; do
  command -v "$command" >/dev/null || { echo "missing command: $command" >&2; exit 2; }
done
if [[ -n "${AGENT_WORKFLOW_VIDEO_FONT:-}" ]]; then
  font="$AGENT_WORKFLOW_VIDEO_FONT"
else
  command -v fc-match >/dev/null || { echo "missing command: fc-match (or set AGENT_WORKFLOW_VIDEO_FONT)" >&2; exit 2; }
  command -v fc-list >/dev/null || { echo "missing command: fc-list (or set AGENT_WORKFLOW_VIDEO_FONT)" >&2; exit 2; }
  fc-list :lang=ja family | grep -Fq 'Noto Sans CJK JP' || {
    echo "Noto Sans CJK JP is required; set AGENT_WORKFLOW_VIDEO_FONT to another Japanese font" >&2
    exit 2
  }
  font="$(fc-match -f '%{file}\n' 'Noto Sans CJK JP' | head -1)"
fi
[[ -f "$font" ]] || { echo "Japanese font not found: $font" >&2; exit 2; }
curl -fsS "$voicevox_url/version" >/dev/null || { echo "VOICEVOX is not reachable: $voicevox_url" >&2; exit 2; }

mkdir -p "$(dirname "$output")"

cat >"$tmp/seg-0.txt" <<'EOF'
agent-workflowは、Claude、DeepSeek、CodexなどのAI agentを、tmux上の開発workflowとしてつなぎます。
EOF
cat >"$tmp/seg-1.txt" <<'EOF'
workspaceは固定されません。agents.yamlでagentを設定し、agent orchでworkerとorchestratorを起動します。
EOF
cat >"$tmp/seg-2.txt" <<'EOF'
workerは実作業、orchestratorはcommandの受付と状態管理を担当します。
EOF
cat >"$tmp/seg-3.txt" <<'EOF'
provider paneからアットマーク orch statusやtasksを確認し、変更操作は明示的に実行します。
EOF
cat >"$tmp/seg-4.txt" <<'EOF'
monitorでは、進行中task、待機task、完了taskを一つの画面で確認できます。
EOF
cat >"$tmp/seg-5.txt" <<'EOF'
作業を終えるときは、画面だけ離れるdetachと、checkpointを保存してsessionを終了するterminateを選べます。マシンを再起動しても、resumeからcheckpointを確認して作業を続けられます。役割、状態、確認点をつないで、開発を安全に前へ進める。それがagent-workflowです。
EOF

concat="$tmp/concat.txt"
: >"$concat"
for i in 0 1 2 3 4 5; do
  curl -fsS -X POST "$voicevox_url/audio_query" --get \
    --data-urlencode "text@$tmp/seg-$i.txt" \
    --data-urlencode "speaker=$speaker" >"$tmp/query-$i.json"
  curl -fsS -X POST "$voicevox_url/synthesis?speaker=$speaker" \
    -H 'Content-Type: application/json' --data-binary "@$tmp/query-$i.json" -o "$tmp/seg-$i.wav"
  printf "file '%s'\n" "$tmp/seg-$i.wav" >>"$concat"
done
ffmpeg -hide_banner -loglevel error -y -f concat -safe 0 -i "$concat" -c copy "$tmp/narration.wav"

cat >"$tmp/visual-0.txt" <<'EOF'
agent-workflow
AI agentを、開発workflowとして安全につなぐ
EOF
cat >"$tmp/visual-1.txt" <<'EOF'
任意の開発workspace
├─ agents.yaml
├─ worker session
└─ orchestrator session
EOF
cat >"$tmp/visual-2.txt" <<'EOF'
WORKER                  ORCHESTRATOR
Claude                  controller
DeepSeek                Claude | DeepSeek | Codex
Codex                   monitor
EOF
cat >"$tmp/visual-3.txt" <<'EOF'
# 表示例（要約）
$ @orch status
{ command_id: "…", state: "queued" }
controller result: task_count=13, done=13

$ @orch tasks
done  task-001   coding
busy  task-002   test
EOF
cat >"$tmp/visual-4.txt" <<'EOF'
# 表示例（要約）
PR・コードレビュー
実装・割り当て
実装taskの進捗

a  表示切替   j/k  scroll   r  refresh
task-002   test   busy   次=確認
task-003   done   done   次=なし
EOF
cat >"$tmp/visual-5.txt" <<'EOF'
# 表示例（要約）
$ shutdown --terminate
checkpointed tasks: 1
resume command file: .agent-workflow/state/shutdown/last-resume.sh

$ resume
{ resume_candidates: 1, errors: [] }
EOF

duration="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$tmp/narration.wav")"
# Render one audio segment per visual scene so its measured duration, not a
# fixed timestamp, determines the scene boundary.
declare -a boundaries=(0)
elapsed=0
for i in 0 1 2 3 4 5; do
  segment_duration="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$tmp/seg-$i.wav")"
  elapsed="$(awk -v a="$elapsed" -v b="$segment_duration" 'BEGIN {printf "%.3f", a+b}')"
  boundaries+=("$elapsed")
done
last_boundary="${boundaries[6]}"
boundary_delta="$(awk -v a="$duration" -v b="$last_boundary" 'BEGIN {d=a-b; if (d<0) d=-d; print d}')"
awk -v d="$boundary_delta" 'BEGIN {exit !(d > 0.1)}' && {
  echo "scene boundaries do not match narration duration: duration=$duration boundary=$last_boundary" >&2
  exit 2
}
for i in 0 1 2 3 4 5; do
  printf 'scene %d: %s-%s seconds\n' "$i" "${boundaries[$i]}" "${boundaries[$((i+1))]}"
done
filter="[0:v]drawbox=x=0:y=0:w=1920:h=1080:color=0x08111fff:t=fill"
filter+=" ,drawbox=x=120:y=160:w=1680:h=760:color=0x101d32ff:t=fill[base]"
filter+=";color=c=0x7ee7ff:s=1920x8:r=30:d=${duration}[progress]"
filter+=";[base][progress]overlay=x='-1920+1920*t/${duration}':y=0:shortest=1[stage0]"
colors=(white 0xaed6ff 0xcde7ff 0x9ff0c0 0xffe4a6 0xd9c2ff)
sizes=(58 42 38 36 34 34)
ys=(250 230 220 200 170 180)
current=stage0
underline_y=875
for i in 0 1 2 3 4 5; do
  start="${boundaries[$i]}"
  end="${boundaries[$((i+1))]}"
  # Keep the decorative underline below the variable-length text block.
  # It is intentionally fixed within the panel; the title itself carries the motion.
  filter+=";[$current]drawbox=x=220:y=${underline_y}:w=1200:h=5:color=${colors[$i]}:t=fill:enable='gte(t,$start)*lt(t,$end)'[withline$i]"
  filter+=";[withline$i]drawtext=fontfile='$font':textfile='$tmp/visual-$i.txt':fontcolor=${colors[$i]}:fontsize=${sizes[$i]}:line_spacing=20:x='220+18*sin((t-$start)*2)':y='${ys[$i]}+12*cos((t-$start)*1.5)':enable='gte(t,$start)*lt(t,$end)'[scene$i]"
  current="scene$i"
done
filter+=";[$current]format=yuv420p[v]"

ffmpeg -hide_banner -loglevel error -y \
  -f lavfi -i "color=c=0x08111f:s=1920x1080:r=30:d=${duration}" \
  -i "$tmp/narration.wav" -filter_complex "$filter" \
  -map '[v]' -map 1:a -c:v libx264 -preset medium -crf 20 -c:a aac -b:a 160k \
  -shortest "$output"

ffprobe -v error -show_entries format=duration,size -of default=noprint_wrappers=1 "$output"
echo "created: $output"
