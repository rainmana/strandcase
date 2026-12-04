// Modified by Strandcase contributors to use the local workspace MCP address.

import { connection } from "next/server";
import { localMcpUrl } from "@/server/config";
import { LOCAL } from "@/shared/deployment";
import { ClientOnly } from "./client";

// Every path but / (../page.tsx, a redirect) that is not a route handler (/auth,
// /login/callback, /papi) is the single-page app; react-router owns the URL
// from here. Hosted pages can be cached. The native site's MCP port is a
// runtime setting, so its local pages read the endpoint for this server.
export const generateStaticParams = LOCAL ? undefined : () => [];

export default async function Page() {
  if (LOCAL) {
    await connection();
    return (
      <ClientOnly
        mcpUrl={localMcpUrl(process.env.HELIX_WFE_ORIGIN)}
        draftModel={process.env.STRANDCASE_DRAFT_MODEL}
      />
    );
  }
  return <ClientOnly />;
}
