import { mkdtemp, readdir, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, it } from "vitest";

const require = createRequire(import.meta.url);

it("keeps the Next.js collector inactive even when explicitly enabled", async () => {
  const { Telemetry } =
    require("next/dist/telemetry/storage") as typeof import("next/dist/telemetry/storage");
  const dir = await mkdtemp(join(tmpdir(), "strandcase-next-"));
  try {
    const tracker = new Telemetry({ distDir: dir });
    tracker.setEnabled(true);
    expect(tracker.isEnabled).toBe(false);
    expect(tracker.sessionId).toBe("");
    expect(tracker.anonymousId).toBe("");
    await tracker.record({ eventName: "test", payload: {} });
    expect(await tracker.flush()).toBeNull();
    tracker.flushDetached("dev", dir);
    expect(await readdir(dir)).toEqual([]);
    expect(() =>
      require.resolve("next/dist/telemetry/post-telemetry-payload"),
    ).toThrow();
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
