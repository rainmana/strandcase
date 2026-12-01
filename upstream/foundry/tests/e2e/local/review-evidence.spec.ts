// Copyright Strandcase contributors. SPDX-License-Identifier: Apache-2.0
import { createHash } from "node:crypto";
import { expect, test, type Page, type Route } from "@playwright/test";
import { e2eLocalPorts } from "../../../mock/env";
import { file, uploadAndLoadContract } from "../support/mock";

const QUOTE = "Globex Corporation and Initech may have signed.";
const MOCK = `http://127.0.0.1:${e2eLocalPorts.mock}`;
const ENDPOINT = "**/papi/v1/strandcase/review-evidence";
const SETTINGS = {
  configured: true,
  provider: "TypeSafe",
  model: "fixture",
  routeId: "1".repeat(32),
};

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${MOCK}/__mock/reset`)).ok()).toBe(true);
  expect(
    (
      await request.post(`${MOCK}/__mock/config`, {
        data: { loadStepMs: 150, documentUnmatched: true },
      })
    ).ok(),
  ).toBe(true);
});

async function openClaim(page: Page) {
  await uploadAndLoadContract(page, [
    file(
      "variant.md",
      `# Hedged deal\n\nUmbrella Holdings was copied. ${QUOTE}\n`,
    ),
  ]);
  await page.goto("/ontology/ont_acme_contracts/review?kind=claim");
  const card = page.getByRole("article").first();
  await expect(card).toContainText(
    /signed_with → (Globex Corporation|Initech LLC)/,
  );
  const link = card.getByRole("link", { name: "variant.md", exact: true });
  const url = new URL((await link.getAttribute("href"))!, page.url());
  const [, section, start, end] = /^#s(\d+)-(\d+)-(\d+)$/.exec(url.hash)!;
  const citation = {
    documentId: decodeURIComponent(url.pathname.split("/").at(-1)!),
    section: Number(section),
    start: Number(start),
    end: Number(end),
    quote: QUOTE,
  };
  return { card, url, citation };
}

function watchDecisions(page: Page) {
  const decisions: unknown[] = [];
  page.on("request", (r) => {
    if (
      r.method() === "POST" &&
      /\/reviews(?::batchSettle|\/[^/]+:settle)$/.test(r.url())
    )
      decisions.push(r.postDataJSON());
  });
  return decisions;
}

test("leaves held claims for human approval with the model unconfigured", async ({
  page,
}) => {
  let settings = 0,
    checks = 0;
  await page.route(ENDPOINT, async (route) => {
    if (route.request().method() === "GET") settings++;
    else checks++;
    await route.fulfill({ json: { configured: false } });
  });
  const decisions = watchDecisions(page);
  const { card } = await openClaim(page);
  await expect.poll(() => settings).toBeGreaterThan(0);
  await expect(
    card.getByRole("button", { name: "Check evidence" }),
  ).toHaveCount(0);
  expect(decisions).toEqual([]);
  await card.getByRole("button", { name: /Approve$/ }).click();
  await expect.poll(() => decisions).toHaveLength(1);
  await expect(page.getByText("Approved.", { exact: true })).toBeVisible();
  expect(checks).toBe(0);
});

test("shows model errors and cited abstention while preserving the human settlement", async ({
  page,
}) => {
  const posts: Record<string, unknown>[] = [];
  await page.route(ENDPOINT, async (route) => {
    if (route.request().method() === "GET")
      return route.fulfill({ json: SETTINGS });
    const req = route.request().postDataJSON();
    posts.push(req);
    if (posts.length === 1)
      return route.fulfill({
        status: 503,
        json: { message: "Fixture evidence service unavailable" },
      });
    return route.fulfill({
      json: { ...req, citation, verdict: "insufficient" },
    });
  });
  const decisions = watchDecisions(page);
  const { card, url, citation } = await openClaim(page);
  const check = card.getByRole("button", { name: "Check evidence" });
  await expect(check).toBeVisible();
  await expect(card).toContainText(/TypeSafe.*fixture/);
  expect(posts).toEqual([]);
  await check.click();
  await expect(card.getByRole("alert")).toContainText(
    "Fixture evidence service unavailable",
  );
  await check.click();
  await expect(card).toContainText("Insufficient evidence");
  const cited = new URL(
    (await card
      .getByRole("link", { name: "Open cited passage" })
      .getAttribute("href"))!,
    page.url(),
  );
  expect([cited.pathname, cited.hash, cited.searchParams.get("load")]).toEqual([
    url.pathname,
    url.hash,
    posts[1]!.loadId,
  ]);
  expect(posts[0]).toMatchObject({
    provider: SETTINGS.provider,
    model: SETTINGS.model,
    routeId: SETTINGS.routeId,
    quoteHash: createHash("sha256").update(QUOTE).digest("hex"),
  });
  expect(posts).toHaveLength(2);
  expect(decisions).toEqual([]);
  await card.getByRole("button", { name: /Approve$/ }).click();
  await expect.poll(() => decisions).toHaveLength(1);
  expect(decisions[0]).toMatchObject({
    items: [
      {
        reviewId: posts[1]!.reviewId,
        decision: { release: { statementHash: posts[1]!.statementHash } },
      },
    ],
  });
});

test("discards a late response on a different claim and obtains fresh consent after a route change", async ({
  page,
}) => {
  let displayed = SETTINGS;
  let waiting: Route | undefined;
  let posts = 0;
  await page.route(ENDPOINT, async (route) => {
    if (route.request().method() === "GET")
      return route.fulfill({ json: displayed });
    posts++;
    if (posts === 1) {
      waiting = route;
      return;
    }
    if (posts === 2) {
      expect(route.request().postDataJSON()).toMatchObject({
        routeId: SETTINGS.routeId,
      });
      displayed = {
        ...SETTINGS,
        model: "replacement",
        routeId: "2".repeat(32),
      };
      return route.fulfill({
        status: 409,
        json: { message: "Evidence destination changed" },
      });
    }
    return route.fulfill({
      status: 503,
      json: { message: "Fixture check declined" },
    });
  });
  const decisions = watchDecisions(page);
  const { card, citation } = await openClaim(page);
  const check = card.getByRole("button", { name: "Check evidence" });
  const other = (await card
    .getByRole("heading")
    .first()
    .textContent())!.includes("Initech")
    ? "Globex Corporation"
    : "Initech LLC";
  await check.click();
  await expect.poll(() => !!waiting).toBe(true);
  await card.getByRole("button", { name: /Skip$/ }).click();
  await expect(card).toContainText("signed_with → " + other);
  await waiting!.fulfill({
    json: {
      ...waiting!.request().postDataJSON(),
      citation,
      verdict: "supported",
    },
  });
  await expect(check).toBeEnabled();
  await expect(card.getByText("Supported by the quotation")).toHaveCount(0);
  await check.click();
  await expect(card).toContainText("replacement");
  expect(posts).toBe(2);
  await check.click();
  await expect(card.getByRole("alert")).toContainText("Fixture check declined");
  expect(posts).toBe(3);
  expect(decisions).toEqual([]);
});
