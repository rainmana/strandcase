// Copyright Strandcase contributors. SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { checkedVerdict } from "@/web/areas/reviews/evidence-check";

const request = {
  workspaceId: "w",
  ontologyId: "o",
  loadId: "current",
  reviewId: "claim",
  statementHash: "stored statement",
  quoteHash: "selected quote",
  provider: "TypeSafe",
  model: "fixture",
  routeId: "current route",
};
const citation = {
  documentId: "d",
  section: 1,
  start: 4,
  end: 30,
  quote: "The museum received Café X.",
};
const matched = {
  provider: request.provider,
  model: request.model,
  loadId: request.loadId,
  reviewId: request.reviewId,
  statementHash: request.statementHash,
  citation,
  verdict: "supported" as const,
};
describe("held relationship evidence", () => {
  it.each(["supported", "contradicted", "insufficient"] as const)(
    "shows %s for an exact match to the reviewed source and recipient",
    (verdict) => {
      expect(checkedVerdict({ ...matched, verdict }, request, citation)).toBe(
        verdict,
      );
    },
  );

  it.each([
    "provider",
    "model",
    "loadId",
    "reviewId",
    "statementHash",
  ] as const)("rejects a result for another %s", (field) => {
    expect(() =>
      checkedVerdict({ ...matched, [field]: "different" }, request, citation),
    ).toThrow(/did not match/);
  });

  it.each([
    { documentId: "another record" },
    { section: 0 },
    { start: 3 },
    { end: 31 },
    { quote: citation.quote.normalize("NFD") },
  ])("rejects a different source or span %o", (change) => {
    expect(() =>
      checkedVerdict(
        { ...matched, citation: { ...citation, ...change } },
        request,
        citation,
      ),
    ).toThrow(/did not match/);
  });

  it.each([null, "unknown", ["supported"], "toString"])(
    "rejects an invalid verdict %j",
    (verdict) => {
      expect(() =>
        checkedVerdict(
          { ...matched, verdict } as typeof matched,
          request,
          citation,
        ),
      ).toThrow(/did not match/);
    },
  );
});
