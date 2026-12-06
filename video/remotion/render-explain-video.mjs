import {bundle} from "@remotion/bundler";
import {renderMedia, selectComposition} from "@remotion/renderer";
import {readFile} from "node:fs/promises";
import path from "node:path";
import {fileURLToPath} from "node:url";

const root = path.dirname(fileURLToPath(import.meta.url));
const manifestPath = process.argv[2];
const output = process.argv[3] ?? path.join(root, "out/explain-video.mp4");
if (!manifestPath) throw new Error("usage: node render-explain-video.mjs MANIFEST.json [OUTPUT.mp4]");
const manifest = JSON.parse(await readFile(path.resolve(manifestPath), "utf8"));
if (!manifest || manifest.schema_version !== 1 || !manifest.spec || !manifest.plan || !Array.isArray(manifest.tasks)) throw new Error("manifest must contain schema_version=1, spec, plan, and tasks[]");
const serveUrl = await bundle({entryPoint: path.join(root, "src/explain-video-index.ts"), publicDir: path.join(root, "public")});
const common = {serveUrl, id: "ExplainVideo", inputProps: manifest, port: process.env.REMOTION_PORT ? Number(process.env.REMOTION_PORT) : undefined};
const composition = await selectComposition(common);
await renderMedia({composition, ...common, codec: "h264", outputLocation: path.resolve(output), concurrency: 2, crf: 18});
console.log(`rendered ${composition.durationInFrames / composition.fps}s: ${path.resolve(output)}`);
