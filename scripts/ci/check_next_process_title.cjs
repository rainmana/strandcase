// Exercise the startup module resolved from the Foundry source or installed site.
const assert = require("node:assert/strict");
const { createRequire } = require("node:module");
const path = require("node:path");

async function main() {
  const load = createRequire(path.resolve(process.argv[2]));
  const writes = [];
  Object.defineProperty(process, "title", {
    configurable: true,
    get: () => "node",
    set: (value) => writes.push(value),
  });
  const { startServer } = load("next/dist/server/lib/start-server");
  // Next rejects this combination after assigning the title and before listening.
  const start = () => startServer({ dir: ".", port: 0, isDev: false, selfSignedCertificate: {} });

  process.env.STRANDCASE_MACOS_SITE = "1";
  await assert.rejects(start, /self signed certificate/);
  assert.deepEqual(writes, [], "the managed macOS site must not rename its process");

  delete process.env.STRANDCASE_MACOS_SITE;
  await assert.rejects(start, /self signed certificate/);
  assert.deepEqual(writes, [`next-server (v${load("next/package.json").version})`]);
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
