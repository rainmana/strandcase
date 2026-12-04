// SPDX-License-Identifier: Apache-2.0
import { createElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { PortableDraftContext } from "@/web/portable-draft";
import { AiTab } from "@/web/areas/workspace/ai";
import { useAiConfigured } from "@/web/areas/workspace/ai-gate";
import { WorkspaceContext } from "@/web/ui";

describe("portable document drafts", () => {
  it("identifies the selected model without offering saved provider edits", () => {
    const markup = renderToStaticMarkup(
      createElement(
        PortableDraftContext.Provider,
        { value: "fixture:local" },
        createElement(AiTab),
      ),
    );
    expect(markup).toContain("fixture:local");
    expect(markup).toContain("Portable document drafts");
    expect(markup).not.toContain("Test and save");
  });

  it("enables drafting without advertising general inference", () => {
    function Roles() {
      return createElement(
        "output",
        null,
        JSON.stringify([useAiConfigured("draft"), useAiConfigured()]),
      );
    }
    const qc = new QueryClient();
    const markup = renderToStaticMarkup(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          WorkspaceContext.Provider,
          {
            value: { id: "local" } as NonNullable<
              React.ContextType<typeof WorkspaceContext>
            >,
          },
          createElement(
            PortableDraftContext.Provider,
            { value: "local-model" },
            createElement(Roles),
          ),
        ),
      ),
    );
    expect(markup).toContain("[true,false]");
  });
});
