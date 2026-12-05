import {bundle} from "@remotion/bundler";
import {renderMedia, selectComposition} from "@remotion/renderer";
import {access} from "node:fs/promises";
import {execFileSync} from "node:child_process";
import path from "node:path";
import {fileURLToPath} from "node:url";

const root = path.dirname(fileURLToPath(import.meta.url));
const port = process.env.REMOTION_PORT ? Number(process.env.REMOTION_PORT) : undefined;
if (port !== undefined && (!Number.isInteger(port) || port < 1 || port > 65535)) {
  throw new Error(`REMOTION_PORT must be an integer between 1 and 65535: ${process.env.REMOTION_PORT}`);
}
const narration = path.join(root, "public/mix.wav");
try {
  await access(narration);
} catch {
  throw new Error(`Missing ${narration}; run scripts/generate-narration.sh before rendering`);
}
try {
  const families = execFileSync("fc-list", [":lang=ja", "family"], {encoding: "utf8"});
  if (!families.includes("Noto Sans CJK JP")) {
    throw new Error("Noto Sans CJK JP is not installed");
  }
} catch (error) {
  throw new Error(`Japanese font check failed; install Noto Sans CJK JP before rendering: ${error.message}`);
}
let narrationSeconds;
try {
  narrationSeconds = Number(execFileSync("ffprobe", ["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", narration], {encoding: "utf8"}).trim());
} catch (error) {
  throw new Error(`Unable to measure ${narration}: ${error.message}`);
}
const serveUrl = await bundle({entryPoint: path.join(root, "src/index.ts"), publicDir: path.join(root, "public")});
const common = {serveUrl, id: "WorkflowIntro", port};
const composition = await selectComposition(common);
const compositionSeconds = composition.durationInFrames / composition.fps;
if (!Number.isFinite(narrationSeconds) || Math.abs(compositionSeconds - narrationSeconds) > 0.1) {
  throw new Error(`Narration duration (${narrationSeconds}s) does not match composition (${compositionSeconds}s)`);
}
await renderMedia({composition, ...common, codec: "h264", outputLocation: path.join(root, "out/workflow-intro-remotion.mp4"), concurrency: 2, crf: 18});
console.log(`rendered ${composition.durationInFrames / composition.fps}s`);
