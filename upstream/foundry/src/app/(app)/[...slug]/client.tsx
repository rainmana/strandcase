// Modified by Strandcase contributors to use the local workspace MCP address.
"use client";

import dynamic from "next/dynamic";
import { McpUrlContext } from "@/web/mcp-url";

// The app runs in the browser only: no server rendering, as in helix-foundry.
const FoundryApp = dynamic(() => import("@/web/main"), { ssr: false });

export function ClientOnly({ mcpUrl }: { mcpUrl?: string }) {
  return (
    <McpUrlContext value={mcpUrl}>
      <FoundryApp />
    </McpUrlContext>
  );
}
