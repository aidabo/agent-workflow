import React from "react";
import {AbsoluteFill, Audio, Composition, Sequence, spring, staticFile, useCurrentFrame, useVideoConfig} from "remotion";

const C = {bg: "#07111f", panel: "#0d1b2d", ink: "#edf6ff", muted: "#8fa7bd", mint: "#8ff0c4", blue: "#9fc8ff", amber: "#ffd38a", purple: "#d5b8ff"};
const scenes = [
  {frames: 202, accent: C.mint, kicker: "01 / AGENT-WORKFLOW", title: "AI agentを、開発workflowへ", body: "起動・実行・確認・停止・再開", type: "title"},
  {frames: 317, accent: C.mint, kicker: "02 / THE WHOLE SYSTEM", title: "まず全体を見渡す", body: "workspace → worker → orchestrator → monitor → checkpoint", type: "overview"},
  {frames: 329, accent: C.blue, kicker: "03 / WORKSPACE", title: "入口は、任意のworkspace", body: "agents.yaml で役割を定義し、agent orch で起動", type: "workspace"},
  {frames: 279, accent: C.mint, kicker: "04 / WORKERS", title: "workerは実作業を担当", body: "Claude · DeepSeek · Codex", type: "workers"},
  {frames: 316, accent: C.amber, kicker: "05 / ORCHESTRATOR", title: "orchestratorは司令塔", body: "interview → answer → assign → report", type: "orch"},
  {frames: 307, accent: C.blue, kicker: "06 / MONITOR", title: "状態を一つの画面で観測", body: "未割当 · 実行中 · レビュー · 完了", type: "monitor"},
  {frames: 261, accent: C.purple, kicker: "07 / CHECKPOINT", title: "止めても、続きから戻れる", body: "detach / terminate → checkpoint → resume", type: "resume"},
  {frames: 313, accent: C.mint, kicker: "08 / THE LOOP", title: "全体へ戻り、次の部品へ", body: "起動・実行・確認・停止・再開", type: "closing"},
];
const totalFrames = scenes.reduce((sum, scene) => sum + scene.frames, 0);

const Node = ({label, x, y, accent, small = false}: {label: string; x: number; y: number; accent: string; small?: boolean}) => (
  <div style={{position: "absolute", left: x, top: y, width: small ? 220 : 280, padding: small ? "18px 20px" : "24px 26px", border: `1px solid ${accent}88`, borderRadius: 16, background: `${C.panel}ee`, boxShadow: `0 0 34px ${accent}18`, color: accent, fontFamily: "monospace", fontSize: small ? 24 : 28, textAlign: "center"}}>{label}</div>
);

const Overview = ({accent}: {accent: string}) => <>
  <Node label="workspace" x={760} y={260} accent={accent} />
  <Node label="agents.yaml" x={760} y={430} accent={C.blue} small />
  <Node label="worker" x={300} y={610} accent={C.mint} />
  <Node label="orchestrator" x={760} y={610} accent={C.amber} />
  <Node label="monitor" x={1220} y={610} accent={C.blue} />
  <Node label="checkpoint / resume" x={760} y={800} accent={C.purple} small />
  {["M 900 338 L 900 430", "M 840 490 L 470 610", "M 900 490 L 900 610", "M 960 490 L 1360 610", "M 900 690 L 900 800"].map((d) => <svg key={d} style={{position: "absolute", inset: 0, width: "100%", height: "100%", pointerEvents: "none"}}><path d={d} stroke={`${accent}88`} strokeWidth="3" fill="none" strokeDasharray="8 12" /></svg>)}
</>;

const SceneVisual = ({type, accent, frame}: {type: string; accent: string; frame: number}) => {
  const drift = Math.sin(frame / 34) * 5;
  if (type === "title") return <><div style={{position: "absolute", left: 420, top: 390, fontSize: 92, fontWeight: 800, color: accent, letterSpacing: 8, textShadow: `0 0 50px ${accent}55`}}>agent-workflow</div><div style={{position: "absolute", left: 680, top: 540, color: C.muted, fontFamily: "monospace", fontSize: 28}}>全体図解から、各部品へ</div></>;
  if (type === "overview") return <Overview accent={accent} />;
  if (type === "workspace") return <>
    <div style={{position: "absolute", left: 250, top: 360, width: 1420, height: 390, border: `1px solid ${accent}66`, borderRadius: 22, background: C.panel, padding: 40, fontFamily: "monospace", fontSize: 30, color: C.ink, boxShadow: `0 30px 80px ${accent}18`}}>
      <div style={{color: accent, marginBottom: 24}}>~/demo-workspace $</div><div>cat agents.yaml</div><div style={{color: C.muted, marginTop: 20}}>agents:</div><div style={{color: C.mint, marginLeft: 28}}>claude · deepseek · codex</div><div style={{color: C.muted, marginTop: 20}}>agent orch</div>
    </div><Node label="workspace" x={800} y={195 + drift} accent={accent} />
  </>;
  if (type === "workers") return <>
    <Node label="Claude" x={260} y={420 + drift} accent={C.mint} /><Node label="DeepSeek" x={820} y={300 - drift} accent={C.blue} /><Node label="Codex" x={1380} y={420 + drift} accent={C.purple} />
    <div style={{position: "absolute", left: 500, top: 650, width: 920, textAlign: "center", color: C.muted, fontFamily: "monospace", fontSize: 26}}>別々のpane / 別々の役割 / 同じtask state</div>
  </>;
  if (type === "orch") return <div style={{position: "absolute", left: 300, top: 330, width: 1320, height: 420, borderRadius: 24, border: `1px solid ${accent}66`, background: C.panel, padding: 44, fontFamily: "monospace", fontSize: 32, color: C.ink}}><div style={{color: accent}}>@orch status</div><div style={{color: C.muted, margin: "20px 0"}}>→ command queue</div><div style={{color: C.mint}}>interview</div><div style={{color: C.mint}}>answer</div><div style={{color: C.amber}}>assign　<span style={{color: C.muted}}>（明示的な変更）</span></div><div style={{color: C.mint}}>report</div></div>;
  if (type === "monitor") return <div style={{position: "absolute", left: 230, top: 290, width: 1460, height: 570, border: `1px solid ${accent}66`, borderRadius: 22, background: C.panel, padding: 30, fontFamily: "monospace", fontSize: 25, color: C.ink}}><div style={{color: accent, borderBottom: `1px solid ${accent}44`, paddingBottom: 18}}>agent-workflow monitor　a:表示　j/k:scroll　g/G:先頭末尾</div>{["task-001  worker       busy", "task-002  review       waiting", "task-003  orchestrator done", "task-004  unassigned  ready", "task-005  checkpoint  done"].map((line, i) => <div key={line} style={{padding: "19px 10px", color: i === 0 ? C.mint : i === 1 ? C.amber : C.ink}}>{line}</div>)}</div>;
  if (type === "resume") return <div style={{position: "absolute", left: 340, top: 360, width: 1240, borderRadius: 22, border: `1px solid ${accent}66`, background: C.panel, padding: 44, fontFamily: "monospace", fontSize: 32, lineHeight: 1.8, color: C.ink}}><div style={{color: C.muted}}>$ shutdown --terminate</div><div style={{color: C.purple}}>checkpoint saved: task-002</div><div>resume command: last-resume.sh</div><div style={{color: C.mint, marginTop: 18}}>$ ./last-resume.sh</div><div>resume_candidates: 1</div></div>;
  return <><Overview accent={accent} /><div style={{position: "absolute", left: 500, top: 930, color: C.muted, fontFamily: "monospace", fontSize: 24}}>全体 → 部品 → 実行 → 状態 → 全体</div></>;
};

const Scene: React.FC<{scene: (typeof scenes)[number]}> = ({scene}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const enter = spring({frame, fps, config: {damping: 20, stiffness: 80, mass: 0.8}});
  const x = 100 + (1 - enter) * 90;
  return <AbsoluteFill style={{background: C.bg, color: C.ink, fontFamily: "'Noto Sans CJK JP', sans-serif", overflow: "hidden"}}><div style={{position: "absolute", inset: 38, border: `1px solid ${scene.accent}44`, borderRadius: 28}} /><div style={{position: "absolute", left: x, top: 90, color: scene.accent, fontFamily: "monospace", fontSize: 22, letterSpacing: 4, opacity: enter}}>{scene.kicker}</div><div style={{position: "absolute", left: x, top: 135, fontSize: 58, fontWeight: 700, letterSpacing: 1, opacity: enter, transform: `scale(${0.97 + enter * 0.03})`}}>{scene.title}</div><div style={{position: "absolute", left: x, top: 225, color: C.muted, fontFamily: "monospace", fontSize: 25, opacity: enter}}>{scene.body}</div><SceneVisual type={scene.type} accent={scene.accent} frame={frame} /><div style={{position: "absolute", right: 90, bottom: 62, color: `${scene.accent}bb`, fontFamily: "monospace", fontSize: 20}}>agent-workflow / cinematic overview</div></AbsoluteFill>;
};

export const WorkflowIntro: React.FC = () => { let from = 0; return <AbsoluteFill><Audio src={staticFile("narration.wav")} /><Audio src={staticFile("bgm.mp3")} volume={0.12} loop />{scenes.map((scene) => { const start = from; from += scene.frames; return <Sequence key={scene.kicker} from={start} durationInFrames={scene.frames}><Scene scene={scene} /></Sequence>; })}</AbsoluteFill>; };
export const RemotionRoot: React.FC = () => <Composition id="WorkflowIntro" component={WorkflowIntro} durationInFrames={totalFrames} fps={30} width={1920} height={1080} />;
