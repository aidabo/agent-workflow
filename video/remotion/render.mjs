import {bundle} from "@remotion/bundler";
import {renderMedia, selectComposition} from "@remotion/renderer";
import path from "node:path";
import {fileURLToPath} from "node:url";

const root = path.dirname(fileURLToPath(import.meta.url));
const port = process.env.REMOTION_PORT ? Number(process.env.REMOTION_PORT) : undefined;
const serveUrl = await bundle({entryPoint: path.join(root, "src/index.ts"), publicDir: path.join(root, "public")});
const common = {serveUrl, id: "WorkflowIntro", port};
const composition = await selectComposition(common);
await renderMedia({composition, ...common, codec: "h264", outputLocation: path.join(root, "out/workflow-intro-remotion.mp4"), concurrency: 2, crf: 18});
console.log(`rendered ${composition.durationInFrames / composition.fps}s`);
