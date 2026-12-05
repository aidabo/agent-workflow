import React from "react";
import {AbsoluteFill, Audio, Composition, Sequence, spring, staticFile, useCurrentFrame, useVideoConfig} from "remotion";

const colors = {bg: "#07111f", panel: "#101d32", ink: "#eaf4ff", mint: "#8ff0c4", blue: "#9fc8ff", amber: "#ffd38a", purple: "#d5b8ff"};
const scenes = [
  {frames: 300, color: colors.mint, kicker: "01 / WORKFLOW", title: "AI agentを、開発workflowにつなぐ", lines: ["Claude · DeepSeek · Codex", "tmuxで役割を分けて実行"]},
  {frames: 360, color: colors.blue, kicker: "02 / WORKSPACE", title: "workspaceは固定されない", lines: ["agents.yaml", "worker session", "orchestrator session"]},
  {frames: 300, color: colors.mint, kicker: "03 / ORCHESTRATOR", title: "commandを安全に受け付ける", lines: ["$ @orch status", "{ state: succeeded, task_count: 13 }", "$ @orch tasks"]},
  {frames: 300, color: colors.amber, kicker: "04 / MONITOR", title: "全体を一つの画面で見る", lines: ["PR・コードレビュー", "実装・割り当て", "task-002   test   busy"]},
  {frames: 606, color: colors.purple, kicker: "05 / RESUME", title: "止めても、続きから戻れる", lines: ["checkpointed tasks: 1", "last-resume.sh", "resume_candidates: 1"]},
];
const totalFrames = scenes.reduce((total, scene) => total + scene.frames, 0);

const Scene: React.FC<{scene: (typeof scenes)[number]}> = ({scene}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const enter = spring({frame, fps, config: {damping: 18, stiffness: 100, mass: 0.7}});
  const x = 80 + (1 - enter) * 100;
  const lineProgress = Math.min(1, Math.max(0, (frame - 24) / 36));
  return <AbsoluteFill style={{background: colors.bg, color: colors.ink, fontFamily: "'Noto Sans CJK JP', sans-serif", padding: 100, overflow: "hidden"}}>
    <div style={{position: "absolute", inset: 44, border: `1px solid ${scene.color}55`, borderRadius: 28}} />
    <div style={{position: "absolute", left: x, top: 145, color: scene.color, fontSize: 24, letterSpacing: 5, opacity: enter}}>{scene.kicker}</div>
    <div style={{position: "absolute", left: x, top: 205, maxWidth: 1200, fontSize: 70, lineHeight: 1.2, fontWeight: 700, opacity: enter, transform: `scale(${0.96 + enter * 0.04})`}}>{scene.title}</div>
    <div style={{position: "absolute", left: x, top: 330, height: 5, width: 700 * lineProgress, background: scene.color, boxShadow: `0 0 24px ${scene.color}`}} />
    <div style={{position: "absolute", left: x, top: 450, width: 1300, borderRadius: 22, background: colors.panel, padding: 42, boxShadow: `0 20px 80px ${scene.color}18`, transform: `translateY(${(1 - enter) * 80}px)`}}>
      {scene.lines.map((line, index) => <div key={line} style={{fontFamily: "monospace", fontSize: 34, color: index === 0 ? scene.color : colors.ink, lineHeight: 1.8, opacity: Math.min(1, Math.max(0, (frame - index * 9) / 18))}}>{line}</div>)}
    </div>
    <div style={{position: "absolute", right: 110, bottom: 90, fontFamily: "monospace", fontSize: 22, color: `${scene.color}bb`}}>agent-workflow</div>
  </AbsoluteFill>;
};

export const WorkflowIntro: React.FC = () => {
  let from = 0;
  return <AbsoluteFill>
    <Audio src={staticFile("narration.wav")} />
    {scenes.map((scene, index) => {
      const start = from;
      from += scene.frames;
      return <Sequence key={`scene-${index}`} from={start} durationInFrames={scene.frames}>
        <Scene scene={scene} />
      </Sequence>;
    })}
  </AbsoluteFill>;
};

export const RemotionRoot: React.FC = () => <Composition id="WorkflowIntro" component={WorkflowIntro} durationInFrames={totalFrames} fps={30} width={1920} height={1080} />;
