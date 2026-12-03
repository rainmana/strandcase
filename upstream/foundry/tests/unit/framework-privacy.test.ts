import { mkdtemp, readdir, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, it, vi } from "vitest";

const require = createRequire(import.meta.url);
const childProcess =
  require("node:child_process") as typeof import("node:child_process");

it("keeps the managed macOS site out of Launch Services", () => {
  const check = fileURLToPath(
    new URL(
      "../../../../scripts/ci/check_next_process_title.cjs",
      import.meta.url,
    ),
  );
  childProcess.execFileSync(process.execPath, [
    check,
    require.resolve("next/package.json"),
  ]);
});

it.each([false, true])(
  "keeps immediate and detached Next.js telemetry inactive (debug=%s)",
  async (debug) => {
    const dir = await mkdtemp(join(tmpdir(), "strandcase-next-"));
    const fetch = vi.fn(async () => new Response(null, { status: 204 }));
    const blockChild = () => {
      throw new Error("Next.js attempted to spawn a telemetry process");
    };

    try {
      vi.stubEnv("NEXT_TELEMETRY_DISABLED", undefined);
      vi.stubEnv("NEXT_TELEMETRY_DEBUG", debug ? "1" : undefined);
      vi.stubEnv("XDG_CONFIG_HOME", dir);
      vi.stubGlobal("fetch", fetch);
      const spawn = vi
        .spyOn(childProcess, "spawn")
        .mockImplementation(blockChild);
      const spawnSync = vi
        .spyOn(childProcess, "spawnSync")
        .mockImplementation(blockChild);
      const { Telemetry } =
        require("next/dist/telemetry/storage") as typeof import("next/dist/telemetry/storage");
      const tracker = new Telemetry({ distDir: dir, skipNotify: true });
      tracker.setEnabled(true);
      expect(tracker.isEnabled).toBe(false);
      expect(tracker.sessionId).toBe("");
      expect(tracker.anonymousId).toBe("");
      expect(tracker.salt).toBe("");

      const event = { eventName: "test", payload: { marker: "local" } };
      await tracker.record(event);
      await tracker.record(event, true);
      // Dev shutdown flushes the deferred queue. Upgrade nudges submit an
      // explicit batch directly, even if no previous record was queued.
      tracker.flushDetached({ mode: "dev", dir, distDir: null, events: null });
      tracker.flushDetached({
        mode: "dev",
        dir,
        distDir: dir,
        events: [event],
      });
      expect(await tracker.flush()).toBeNull();
      expect(fetch).not.toHaveBeenCalled();
      expect(spawn).not.toHaveBeenCalled();
      expect(spawnSync).not.toHaveBeenCalled();
      expect(await readdir(dir)).toEqual([]);
      expect(() =>
        require.resolve("next/dist/telemetry/post-telemetry-payload"),
      ).toThrow();
    } finally {
      vi.restoreAllMocks();
      vi.unstubAllGlobals();
      vi.unstubAllEnvs();
      await rm(dir, { recursive: true, force: true });
    }
  },
);

it("keeps the agent feedback CLI from contacting the remote eligibility service", async () => {
  const { loadAgentFeedbackInstructions } =
    require("next/dist/cli/internal/agent-feedback-instructions") as typeof import("next/dist/cli/internal/agent-feedback-instructions");
  const fetch = vi.fn(async () => new Response("true"));
  vi.stubGlobal("fetch", fetch);
  try {
    // Exercise the real local opt-in check; a regression would issue a request
    // through this stub and enable the CLI's reporting instructions.
    expect(await loadAgentFeedbackInstructions()).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
  } finally {
    vi.unstubAllGlobals();
  }
});
