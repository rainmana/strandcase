import { createContext, useContext } from "react";

// The native local site supplies its runtime endpoint. Hosted sites use the address
// assigned to their build in next.config.ts.
export const McpUrlContext = createContext<string | undefined>(undefined);

export function useMcpUrl(): string {
  return (
    useContext(McpUrlContext) ||
    process.env.NEXT_PUBLIC_HELIX_MCP_URL ||
    "https://mcp.helix-db.com/mcp"
  );
}
