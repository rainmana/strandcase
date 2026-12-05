// SPDX-License-Identifier: Apache-2.0
import { createElement, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { PortableDraftContext } from "@/web/portable-draft";
import { SetPicker } from "@/web/areas/ontology/generate-parts";
import { AiTab } from "@/web/areas/workspace/ai";
import { useAiConfigured } from "@/web/areas/workspace/ai-gate";
import { WorkspaceContext } from "@/web/ui";

function renderWorkspace(child: ReactNode) {
  return renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: new QueryClient() },
      createElement(
        WorkspaceContext.Provider,
        {
          value: { id: "local", role: "owner" } as NonNullable<
            React.ContextType<typeof WorkspaceContext>
          >,
        },
        createElement(
          PortableDraftContext.Provider,
          { value: "local-model" },
          child,
        ),
      ),
    ),
  );
}

describe("portable document drafts", () => {
  it("offers just text, Markdown and PDF files in the draft picker", () => {
    const markup = renderWorkspace(
      createElement(SetPicker, {
        chosen: new Set<string>(),
        setChosen: () => {},
        chosenEvents: null,
      }),
    );
    const accept = /<input[^>]+accept="([^"]+)"/.exec(markup)?.[1];
    expect(accept?.split(",").sort()).toEqual([
      ".markdown",
      ".md",
      ".pdf",
      ".txt",
    ]);
  });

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
    const markup = renderWorkspace(createElement(Roles));
    expect(markup).toContain("[true,false]");
  });
});
