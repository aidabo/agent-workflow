import {bundle} from "@remotion/bundler";
import {renderMedia, selectComposition} from "@remotion/renderer";
import {access} from "node:fs/promises";
import path from "node:path";
import {fileURLToPath} from "node:url";

const root = path.dirname(fileURLToPath(import.meta.url));
const port = process.env.REMOTION_PORT ? Number(process.env.REMOTION_PORT) : undefined;
if (port !== undefined && (!Number.isInteger(port) || port < 1 || port > 65535)) {
  throw new Error(`REMOTION_PORT must be an integer between 1 and 65535: ${process.env.REMOTION_PORT}`);
}
const narration = path.join(root, "public/narration.wav");
try {
  await access(narration);
} catch {
  throw new Error(`Missing ${narration}; create it from the README before rendering`);
}
const serveUrl = await bundle({entryPoint: path.join(root, "src/index.ts"), publicDir: path.join(root, "public")});
const common = {serveUrl, id: "WorkflowIntro", port};
const composition = await selectComposition(common);
await renderMedia({composition, ...common, codec: "h264", outputLocation: path.join(root, "out/workflow-intro-remotion.mp4"), concurrency: 2, crf: 18});
console.log(`rendered ${composition.durationInFrames / composition.fps}s`);
