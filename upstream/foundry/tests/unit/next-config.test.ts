// Modified by Strandcase contributors to remove product analytics.

import { afterEach, describe, expect, it, vi } from "vitest";

// next.config.ts reads the environment once, when it loads: each case stubs
// it, then loads a fresh copy.
const config = async (env: Record<string, string | undefined>) => {
  for (const [name, value] of Object.entries(env)) vi.stubEnv(name, value);
  vi.resetModules();
  return (await import("../../next.config")).default;
};
const load = async (env: Record<string, string | undefined>) =>
  (await config(env)).env ?? {};

afterEach(() => vi.unstubAllEnvs());

describe("next.config.ts", () => {
  const dev = "https://ingest.dev.helix-db.com";
  const prod = "https://ingest.helix-db.com";

  it.each([
    { name: "dev", appEnv: "dev", mode: undefined, url: dev },
    { name: "an unset app env", appEnv: undefined, mode: undefined, url: dev },
    { name: "the mock", appEnv: "mock", mode: undefined, url: dev },
    { name: "prod", appEnv: "prod", mode: undefined, url: prod },
    {
      name: "prod, spaced and capitalised",
      appEnv: " Prod ",
      mode: undefined,
      url: prod,
    },
    { name: "local mode", appEnv: undefined, mode: "local", url: "" },
    { name: "local mode on dev", appEnv: "dev", mode: "local", url: "" },
    { name: "local mode on prod", appEnv: "prod", mode: "local", url: "" },
  ])(
    "sets NEXT_PUBLIC_HELIX_EVENTS_URL for $name",
    async ({ appEnv, mode, url }) => {
      const env = await load({
        NEXT_PUBLIC_APP_ENV: appEnv,
        NEXT_PUBLIC_FOUNDRY_MODE: mode,
      });
      expect(env.NEXT_PUBLIC_HELIX_EVENTS_URL).toBe(url);
    },
  );

  it.each([
    { name: "dev", appEnv: "dev", mode: undefined, on: "1" },
    { name: "prod", appEnv: " Prod ", mode: undefined, on: "1" },
    { name: "the mock", appEnv: "mock", mode: undefined, on: "1" },
    {
      name: "an unset app env (e2e)",
      appEnv: undefined,
      mode: undefined,
      on: "1",
    },
    { name: "local mode", appEnv: undefined, mode: "local", on: "1" },
    { name: "local mode on prod", appEnv: "prod", mode: "local", on: "1" },
  ])("offers Founder in $name: $on", async ({ appEnv, mode, on }) => {
    const env = await load({
      NEXT_PUBLIC_APP_ENV: appEnv,
      NEXT_PUBLIC_FOUNDRY_MODE: mode,
    });
    expect(env.NEXT_PUBLIC_FOUNDRY_ASSISTANT).toBe(on);
  });

  it.each([
    { name: "dev", appEnv: "dev", mode: undefined, on: "1" },
    { name: "the mock", appEnv: "mock", mode: undefined, on: "1" },
    {
      name: "an unset app env (e2e)",
      appEnv: undefined,
      mode: undefined,
      on: "1",
    },
    { name: "prod", appEnv: " Prod ", mode: undefined, on: "" },
    { name: "local mode", appEnv: undefined, mode: "local", on: "" },
    { name: "local mode on dev", appEnv: "dev", mode: "local", on: "" },
  ])("offers connected apps in $name: '$on'", async ({ appEnv, mode, on }) => {
    const env = await load({
      NEXT_PUBLIC_APP_ENV: appEnv,
      NEXT_PUBLIC_FOUNDRY_MODE: mode,
    });
    expect(env.NEXT_PUBLIC_FOUNDRY_APPS).toBe(on);
  });

  it.each([
    { name: "dev", appEnv: "dev", mode: undefined, url: "" },
    { name: "prod", appEnv: "prod", mode: undefined, url: "" },
    { name: "an unset app env", appEnv: undefined, mode: undefined, url: "" },
    {
      name: "the mock",
      appEnv: "mock",
      mode: undefined,
      url: "https://demo.foundry.invalid/",
    },
    {
      name: "local mode against the mock",
      appEnv: "mock",
      mode: "local",
      url: "",
    },
    { name: "local mode", appEnv: undefined, mode: "local", url: "" },
  ])(
    "sets NEXT_PUBLIC_FOUNDRY_DEMO_URL for $name",
    async ({ appEnv, mode, url }) => {
      const env = await load({
        NEXT_PUBLIC_APP_ENV: appEnv,
        NEXT_PUBLIC_FOUNDRY_MODE: mode,
      });
      expect(env.NEXT_PUBLIC_FOUNDRY_DEMO_URL).toBe(url);
    },
  );

  it("sends no referrer from a published dashboard's page, and keeps it from search and caches", async () => {
    const built = await config({ NEXT_PUBLIC_APP_ENV: "prod" });
    const share = ((await built.headers?.()) ?? []).find(
      (h) => h.source === "/share/:path*",
    );
    expect(share?.headers).toEqual([
      { key: "Referrer-Policy", value: "no-referrer" },
      { key: "X-Robots-Tag", value: "noindex, nofollow" },
      { key: "Cache-Control", value: "no-store" },
    ]);
  });

  it("names an origin the prompt can append a path to", async () => {
    const url = (await load({ NEXT_PUBLIC_APP_ENV: "dev" }))
      .NEXT_PUBLIC_HELIX_EVENTS_URL!;
    expect(new URL(url).origin).toBe(url);
  });

  // foundry.new (src/shared/setup-host.ts): `/` is the setup prompt, the
  // rest is the product's site; no other host is touched.
  it("serves the setup prompt on foundry.new, and sends the rest to the site", async () => {
    const next = await config({});
    const host = [{ type: "host", value: "foundry.new" }];
    expect(await next.redirects?.()).toEqual([
      {
        source: "/:path+",
        has: host,
        destination: "https://foundry.helix-db.com/:path+",
        permanent: false,
      },
    ]);
    expect(await next.rewrites?.()).toEqual({
      beforeFiles: [{ source: "/", has: host, destination: "/setup.md" }],
      afterFiles: [],
      fallback: [],
    });
  });
});
