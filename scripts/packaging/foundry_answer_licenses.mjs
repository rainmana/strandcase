// Reconstruct the committed MCP answer view using the production esbuild settings
// in upstream/foundry/scripts/mcp-apps.ts. External legal comments leave its JS and CSS intact.
import { readFileSync } from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../../upstream/foundry/", import.meta.url));
const { build } = createRequire(path.join(root, "package.json"))("esbuild");
const html = readFileSync(path.join(root, "backend/integration/apps/answer.html"), "utf8");
const result = await build({
  absWorkingDir: root,
  entryPoints: ["src/mcp-apps/main.tsx"],
  bundle: true, write: false, outdir: "out", format: "iife",
  platform: "browser", target: "es2022", minify: true, legalComments: "external",
  charset: "utf8", jsx: "automatic", metafile: true,
  define: { "process.env.NODE_ENV": '"production"', "process.env": "{}" },
});

for (const [ext, tag] of [[".js", "script"], [".css", "style"]]) {
  const asset = result.outputFiles.find((file) => file.path.endsWith(ext));
  if (!asset || !html.includes(`<${tag}>${asset.text}</${tag}>`))
    throw new Error("Dependency evidence does not match the embedded answer view's " + ext);
}
const manifests = new Map();
for (const output of Object.values(result.metafile.outputs)) {
  for (const [input, { bytesInOutput }] of Object.entries(output.inputs)) {
    if (!bytesInOutput || !input.split("/").includes("node_modules")) continue;
    let dir = path.dirname(path.resolve(root, input));
    while (path.basename(dir) !== "node_modules") {
      try {
        const pkg = JSON.parse(readFileSync(path.join(dir, "package.json"), "utf8"));
        if (pkg.name && pkg.version) {
          manifests.set(dir, { dir, name: pkg.name, version: pkg.version, license: pkg.license ?? null });
          break;
        }
      } catch (error) {
        if (error.code !== "ENOENT") throw error;
      }
      dir = path.dirname(dir);
    }
    if (path.basename(dir) === "node_modules") throw new Error("Missing npm manifest for " + input);
  }
}
console.log(JSON.stringify({
  packages: [...manifests.values()].sort((a, b) => a.name.localeCompare(b.name, "en")),
  legalComments: result.outputFiles.filter((f) => f.path.endsWith(".LEGAL.txt")).map((f) => f.text).join("\n"),
}));
