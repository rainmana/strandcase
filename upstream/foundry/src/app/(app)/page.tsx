// Modified by Strandcase contributors to remove product analytics.

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { authConfig } from "@/server/config";
import { LOCAL } from "@/shared/deployment";

/** Foundry's landing page, on helix-website (its home). */
const LANDING_URL = "https://www.helix-db.com/";

type Props = {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
};

// The public landing site does not receive the app's query string.
export default async function Home({ searchParams }: Props) {
  const session = authConfig()?.sessionCookie;
  if (!LOCAL && !(session && (await cookies()).has(session))) {
    redirect(LANDING_URL);
  }
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(await searchParams)) {
    if (name === "via" || name.startsWith("utm_")) continue;
    for (const item of [value ?? []].flat()) query.append(name, item);
  }
  redirect(query.size ? `/ask?${query}` : "/ask");
}
