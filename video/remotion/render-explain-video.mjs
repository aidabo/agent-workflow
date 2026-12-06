import {bundle} from "@remotion/bundler";
import {renderMedia, selectComposition} from "@remotion/renderer";
import {readFile} from "node:fs/promises";
import {existsSync} from "node:fs";
import path from "node:path";
import {fileURLToPath} from "node:url";

const root = path.dirname(fileURLToPath(import.meta.url));
const manifestPath = process.argv[2];
const output = process.argv[3] ?? path.join(root, "out/explain-video.mp4");
if (!manifestPath) throw new Error("usage: node render-explain-video.mjs MANIFEST.json [OUTPUT.mp4]");
const manifest = JSON.parse(await readFile(path.resolve(manifestPath), "utf8"));
if (!manifest || manifest.schema_version !== 1 || !manifest.spec || typeof manifest.spec !== "object" || Array.isArray(manifest.spec) || manifest.spec.status !== "clarified" || !manifest.plan || typeof manifest.plan !== "object" || Array.isArray(manifest.plan) || manifest.plan.status !== "approved" || !Array.isArray(manifest.tasks) || !manifest.tasks.every((task) => task && typeof task === "object" && !Array.isArray(task))) throw new Error("manifest must contain schema_version=1, clarified spec, approved plan, and object tasks[]");
const port = process.env.REMOTION_PORT ? Number(process.env.REMOTION_PORT) : undefined;
if (port !== undefined && (!Number.isInteger(port) || port < 1 || port > 65535)) throw new Error(`REMOTION_PORT must be an integer between 1 and 65535: ${process.env.REMOTION_PORT}`);
try {
  const {execFileSync} = await import("node:child_process");
  if (!execFileSync("fc-list", [":lang=ja", "family"], {encoding: "utf8"}).includes("Noto Sans CJK JP")) throw new Error("Noto Sans CJK JP is not installed");
} catch (error) {
  throw new Error(`Japanese font check failed; install Noto Sans CJK JP before rendering: ${error.message}`);
}
const serveUrl = await bundle({entryPoint: path.join(root, "src/explain-video-index.ts"), publicDir: path.join(root, "public")});
const browserExecutable = process.env.REMOTION_BROWSER || (existsSync("/usr/bin/google-chrome") ? "/usr/bin/google-chrome" : undefined);
const common = {serveUrl, id: "ExplainVideo", inputProps: manifest, port, browserExecutable};
const composition = await selectComposition(common);
await renderMedia({composition, ...common, codec: "h264", outputLocation: path.resolve(output), concurrency: 2, crf: 18});
console.log(`rendered ${composition.durationInFrames / composition.fps}s: ${path.resolve(output)}`);
