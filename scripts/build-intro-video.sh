#!/usr/bin/env bash
set -euo pipefail

workflow_root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
output="${1:-$workflow_root/.artifacts/agent-workflow-intro-ja.mp4}"
voicevox_url="${VOICEVOX_URL:-http://127.0.0.1:50021}"
speaker="${VOICEVOX_SPEAKER_ID:-2}"
font="${AGENT_WORKFLOW_VIDEO_FONT:-$(fc-match -f '%{file}\n' 'Noto Sans CJK JP' | head -1)}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

mkdir -p "$(dirname "$output")"

cat >"$tmp/narration.txt" <<'EOF'
agent-workflowは、Claude、DeepSeek、CodexなどのAI agentを、tmux上の開発workflowとしてつなぎます。
workspaceは固定されません。agents.yamlでagentを設定し、agent orchでworkerとorchestratorを起動します。
workerは実作業、orchestratorはcommandの受付と状態管理を担当します。
provider paneからアットマーク orch statusやtasksを確認し、変更操作は明示的に実行します。
monitorでは、進行中task、待機task、完了taskを一つの画面で確認できます。
作業を終えるときは、画面だけ離れるdetachと、checkpointを保存してsessionを終了するterminateを選べます。
マシンを再起動しても、resumeからcheckpointを確認して作業を続けられます。
役割、状態、確認点をつないで、開発を安全に前へ進める。それがagent-workflowです。
EOF

curl -fsS -X POST "$voicevox_url/audio_query" --get \
  --data-urlencode "text@$tmp/narration.txt" \
  --data-urlencode "speaker=$speaker" >"$tmp/query.json"
curl -fsS -X POST "$voicevox_url/synthesis?speaker=$speaker" \
  -H 'Content-Type: application/json' --data-binary "@$tmp/query.json" -o "$tmp/narration.wav"

cat >"$tmp/title.txt" <<'EOF'
agent-workflow
AI agentを、開発workflowとして安全につなぐ
EOF
cat >"$tmp/workspace.txt" <<'EOF'
任意の開発workspace
├─ agents.yaml
├─ worker session
└─ orchestrator session
EOF
cat >"$tmp/panes.txt" <<'EOF'
WORKER                  ORCHESTRATOR
Claude                  controller
DeepSeek                Claude | DeepSeek | Codex
Codex                   monitor
EOF
cat >"$tmp/orch.txt" <<'EOF'
$ @orch status
{ state: succeeded, task_count: 13 }

$ @orch tasks
done  task-001   coding
busy  task-002   test
EOF
cat >"$tmp/monitor.txt" <<'EOF'
PR・コードレビュー
実装・割り当て
実装taskの進捗

a  表示切替   j/k  scroll   r  refresh
task-002   test   busy   次=確認
task-003   done   done   次=なし
EOF
cat >"$tmp/resume.txt" <<'EOF'
$ shutdown --terminate
checkpoint saved: task-002
resume command file: .agent-workflow/state/shutdown/last-resume.sh

$ resume
resume_candidates: 1
EOF

duration="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$tmp/narration.wav")"
filter="[0:v]drawbox=x=0:y=0:w=1920:h=1080:color=0x08111fff:t=fill"
filter+=" ,drawbox=x=120:y=160:w=1680:h=760:color=0x101d32ff:t=fill"
filter+=" ,drawtext=fontfile='$font':textfile='$tmp/title.txt':fontcolor=white:fontsize=58:line_spacing=18:x=180:y=250:enable='between(t,0,9)'"
filter+=" ,drawtext=fontfile='$font':textfile='$tmp/workspace.txt':fontcolor=0xaed6ffff:fontsize=42:line_spacing=20:x=240:y=230:enable='between(t,9,22)'"
filter+=" ,drawtext=fontfile='$font':textfile='$tmp/panes.txt':fontcolor=0xcde7ffff:fontsize=38:line_spacing=26:x=220:y=220:enable='between(t,22,38)'"
filter+=" ,drawtext=fontfile='$font':textfile='$tmp/orch.txt':fontcolor=0x9ff0c0ff:fontsize=36:line_spacing=20:x=220:y=200:enable='between(t,38,57)'"
filter+=" ,drawtext=fontfile='$font':textfile='$tmp/monitor.txt':fontcolor=0xffe4a6ff:fontsize=34:line_spacing=18:x=220:y=170:enable='between(t,57,75)'"
filter+=" ,drawtext=fontfile='$font':textfile='$tmp/resume.txt':fontcolor=0xd9c2ffff:fontsize=34:line_spacing=18:x=220:y=180:enable='between(t,75,999)'"
filter+=" ,format=yuv420p[v]"

ffmpeg -hide_banner -loglevel error -y \
  -f lavfi -i "color=c=0x08111f:s=1920x1080:r=30:d=${duration}" \
  -i "$tmp/narration.wav" -filter_complex "$filter" \
  -map '[v]' -map 1:a -c:v libx264 -preset medium -crf 20 -c:a aac -b:a 160k \
  -shortest "$output"

ffprobe -v error -show_entries format=duration,size -of default=noprint_wrappers=1 "$output"
echo "created: $output"
