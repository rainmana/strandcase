// Reuse the upstream parser, canvas, and pinned frontend dependencies.
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { copyFile, mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";

const root = path.dirname(fileURLToPath(import.meta.url));
const foundry = path.resolve(root, "../upstream/foundry");
const { build } = createRequire(path.join(foundry, "package.json"))("esbuild");
const outdir = path.join(root, "dist");
await mkdir(outdir, { recursive: true });
const result = await build({
  metafile: true,
  absWorkingDir: root,
  entryPoints: { app: "ui/app.tsx" },
  bundle: true,
  minify: true,
  legalComments: "inline",
  jsx: "automatic",
  platform: "browser",
  target: ["safari16", "chrome110", "firefox110"],
  outdir,
  nodePaths: [path.join(foundry, "node_modules")],
  define: {
    "process.env.NEXT_PUBLIC_SAMPLE_DB_HOST": '""',
    "process.env.NEXT_PUBLIC_APP_ENV": '"local"',
    "process.env.NODE_ENV": '"production"',
    "process.env.NEXT_PUBLIC_FOUNDRY_MODE": '"local"',
    "process.env.NEXT_PUBLIC_FOUNDRY_ASSISTANT": '""',
  },
});
await copyFile(
  path.join(root, "ui/index.html"),
  path.join(outdir, "index.html"),
);

// Inspect only inputs that contributed bytes to an output. Directory names in
// pnpm's store are an implementation detail; read the actual package manifest.
const inputs = new Set(
  Object.values(result.metafile.outputs).flatMap((output) =>
    Object.entries(output.inputs)
      .filter(([, value]) => value.bytesInOutput > 0)
      .map(([name]) => name),
  ),
);
const packages = new Map();
for (const input of inputs) {
  if (!input.replaceAll("\\", "/").includes("/node_modules/")) continue;
  let folder = path.dirname(path.resolve(root, input));
  for (;;) {
    try {
      const manifest = JSON.parse(
        await readFile(path.join(folder, "package.json"), "utf8"),
      );
      if (manifest.name && manifest.version) {
        const key = manifest.name + "@" + manifest.version;
        packages.set(key, {
          name: manifest.name,
          version: manifest.version,
          license: manifest.license || null,
        });
        break;
      }
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
    }
    const parent = path.dirname(folder);
    if (parent === folder || path.basename(folder) === "node_modules")
      throw new Error("Unidentified dependency: " + input);
    folder = parent;
  }
}
const evidence = path.join(root, "target");
await mkdir(evidence, { recursive: true });
await writeFile(
  path.join(evidence, "ui-packages.json"),
  JSON.stringify(
    [...packages.values()].sort((a, b) => a.name.localeCompare(b.name)),
    null,
    2,
  ) + "\n",
);
