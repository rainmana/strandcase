// Modified by Strandcase contributors to remove product analytics.
import type { Page } from "@playwright/test";
import { dataTree, expect, signIn, test } from "./support/mock";

// Observe browser traffic across sign-in, the graph and its data sources.
function databuddyRequests(page: Page) {
  const urls: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.hostname.endsWith("databuddy.cc") || url.pathname === "/telemetry")
      urls.push(request.url());
  });
  page.on("response", async (response) => {
    if (response.request().resourceType() !== "script") return;
    const text = await response.text().catch(() => "");
    if (text.includes("Databuddy: No client ID found"))
      urls.push(response.url());
  });
  return urls;
}

test("opens Foundry pages without loading a tracker or reporting activity", async ({
  page,
}) => {
  const sent = databuddyRequests(page);
  await page.goto("/login");
  await signIn(page);
  await expect(page).toHaveURL(/\/ask\//);
  await page.goto("/data");
  await expect(dataTree(page)).toBeVisible();
  await page.goto("/ontology/ont_acme_contracts");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  expect(await page.locator("script[data-databuddy-injected]").count()).toBe(0);
  expect(
    await page.locator("script[data-databuddy-replay-injected]").count(),
  ).toBe(0);
  expect(await page.evaluate(() => "databuddy" in window)).toBe(false);
  expect(sent).toEqual([]);
});
