// Exercise both of Foundry's stored ontology formats and the offline boundary.
import assert from "node:assert/strict";
import { once } from "node:events";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";
const root = path.dirname(fileURLToPath(import.meta.url));
const foundry = path.resolve(root, "../upstream/foundry");
const require = createRequire(path.join(foundry, "package.json"));
const { chromium, expect } = require("@playwright/test");
if (!process.argv[2]) throw new Error("Pass the Strandcase executable path");
const server = spawn(path.resolve(process.argv[2]), ["web", "--port", "0"], {
  stdio: ["ignore", "pipe", "inherit"],
});
let browser;
try {
  const lines = createInterface({ input: server.stdout });
  const [url] = await Promise.race([
    once(lines, "line"),
    once(server, "exit").then(([code]) => {
      throw new Error("Server exited: " + code);
    }),
  ]);
  assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);
  browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH,
  });
  const page = await browser.newPage();
  const outside = [],
    errors = [];
  await page.route("**/*", async (route) => {
    if (new URL(route.request().url()).origin === url) return route.continue();
    outside.push(route.request().url());
    return route.abort();
  });
  page.on("pageerror", (error) => {
    errors.push(String(error));
    console.error(error);
  });
  await page.goto(url);
  const picker = page.locator('input[type="file"]');
  await expect(
    page.getByRole("heading", { name: "Acme billing" }),
  ).toBeVisible();
  await expect(page.locator(".so-canvas")).toBeVisible();
  await expect(page.locator(".so-stats")).toContainText("types");
  for (const fixture of ["agent-bundle.json", "foundry-definition.json"]) {
    await picker.setInputFiles(path.join(foundry, "mock/fixtures", fixture));
    await expect(
      page.getByRole("heading", { name: fixture, exact: true }),
    ).toBeVisible();
    await expect(page.locator(".so-canvas")).toContainText("Customer");
  }
  await picker.setInputFiles({
    name: "invalid.json",
    mimeType: "application/json",
    buffer: Buffer.from("{}"),
  });
  await expect(page.getByRole("alert")).toContainText(
    "Choose a Foundry Definition",
  );
  await expect(page.locator(".so-canvas")).toContainText("Customer");
  assert.deepEqual(errors, []);
  assert.deepEqual(outside, []);
  console.log(
    "Opened both Foundry ontology formats, retained the last view after an invalid file, and observed zero external requests.",
  );
} finally {
  await browser?.close();
  server.kill();
}
