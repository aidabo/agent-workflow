import React from "react";
import {AbsoluteFill, Composition, Sequence, getInputProps, spring, useCurrentFrame, useVideoConfig} from "remotion";

type Manifest = {spec: Record<string, unknown>; plan: Record<string, unknown>; tasks: Array<Record<string, unknown>>};
const colors = ["#8ff0c4", "#9fc8ff", "#ffd38a", "#d5b8ff"];
const format = (value: unknown, limit = 6) => {
  if (value === undefined || value === null) return "(未設定)";
  if (Array.isArray(value)) {
    const shown = value.slice(0, limit).map((item) => `・${typeof item === "string" ? item : JSON.stringify(item)}`);
    if (value.length > limit) shown.push(`…ほか ${value.length - limit} 件`);
    return shown.join("\n");
  }
  return typeof value === "string" ? value : JSON.stringify(value);
};
const Panel: React.FC<{title: string; body: string; accent: string}> = ({title, body, accent}) => { const frame = useCurrentFrame(); const {fps} = useVideoConfig(); const enter = spring({frame, fps, config: {damping: 18, stiffness: 90}}); return <AbsoluteFill style={{background: "#07111f", color: "#edf6ff", fontFamily: "'Noto Sans CJK JP', sans-serif", padding: 100}}><div style={{position: "absolute", inset: 40, border: `1px solid ${accent}66`, borderRadius: 28}} /><div style={{color: accent, fontFamily: "monospace", fontSize: 24, letterSpacing: 4, opacity: enter}}>AGENT-WORKFLOW / SPECIFICATION</div><div style={{marginTop: 42, fontSize: 68, fontWeight: 700, transform: `translateX(${(1 - enter) * 80}px)`, opacity: enter}}>{title}</div><div style={{marginTop: 70, width: 1450, minHeight: 360, padding: 44, borderRadius: 22, background: "#0d1b2d", border: `1px solid ${accent}55`, color: "#dcecff", fontFamily: "monospace", fontSize: 30, lineHeight: 1.6, whiteSpace: "pre-wrap", opacity: enter}}>{body}</div></AbsoluteFill>; };
export const ExplainVideo: React.FC = () => { const manifest = getInputProps() as Manifest; const tasks = Array.isArray(manifest.tasks) ? manifest.tasks : []; const shownTasks = tasks.slice(0, 5); const taskBody = shownTasks.map((task, index) => `${index + 1}. ${format(task.summary ?? task.task_id, 1)}\n   ${format(task.acceptance_criteria, 2)}`).join("\n\n") + (tasks.length > shownTasks.length ? `\n\n…ほか ${tasks.length - shownTasks.length} 件` : ""); const scenes = [{title: "仕様の目的", body: format(manifest.spec.desired_outcome ?? manifest.spec.problem, 2), accent: colors[0]}, {title: "対象と範囲", body: `users:\n${format(manifest.spec.users)}\n\nscope:\n${format(manifest.spec.scope)}\n\nnon_goals:\n${format(manifest.spec.non_goals)}`, accent: colors[1]}, {title: "実装plan", body: format(manifest.plan.title ?? manifest.plan.requirement ?? manifest.plan.plan_id, 2), accent: colors[2]}, {title: "task一覧", body: taskBody || "taskはまだありません", accent: colors[3]}]; const frames = 180; return <AbsoluteFill>{scenes.map((scene, index) => <Sequence key={scene.title} from={index * frames} durationInFrames={frames}><Panel {...scene} /></Sequence>)}</AbsoluteFill>; };
export const ExplainVideoRoot: React.FC = () => <Composition id="ExplainVideo" component={ExplainVideo} durationInFrames={720} fps={30} width={1920} height={1080} />;
