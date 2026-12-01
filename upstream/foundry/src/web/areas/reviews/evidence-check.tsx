// Copyright Strandcase contributors. SPDX-License-Identifier: Apache-2.0
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { LOCAL } from "../../../shared/deployment";
import { api, ApiError } from "../../api";
import { Button } from "../../kit";
import { paths } from "../../paths";
import { withLoad } from "../ontology/model";
import type { Settle } from "./model";

const route = "/v1/strandcase/review-evidence";
const verdicts = {
  supported: "Supported by the quotation",
  contradicted: "Contradicted by the quotation",
  insufficient: "Insufficient evidence",
} as const;
type Verdict = keyof typeof verdicts;
type Citation = {
  documentId: string;
  section: number;
  start: number;
  end: number;
  quote: string;
};
type Request = {
  workspaceId: string;
  ontologyId: string;
  loadId: string;
  reviewId: string;
  statementHash: string;
  quoteHash: string;
  routeId: string;
  provider: string;
  model: string;
};
type Reply = Pick<
  Request,
  "provider" | "model" | "loadId" | "reviewId" | "statementHash"
> & {
  citation: Citation;
  verdict: Verdict;
};
type Settings = {
  configured: boolean;
  provider?: string;
  model?: string;
  routeId?: string;
};
type Props = {
  workspaceId: string;
  ontologyId: string;
  loadId: string;
  settle: Extract<Settle, { kind: "release" }>;
  quote: string;
};

/** Only display a verdict on the precise claim, source span and quote the analyst saw. */
export function checkedVerdict(
  reply: Reply,
  request: Request,
  citation: Citation,
): Verdict {
  if (
    !reply ||
    typeof reply.verdict !== "string" ||
    !Object.hasOwn(verdicts, reply.verdict) ||
    reply.loadId !== request.loadId ||
    reply.reviewId !== request.reviewId ||
    reply.statementHash !== request.statementHash ||
    reply.provider !== request.provider ||
    reply.model !== request.model ||
    reply.citation?.documentId !== citation.documentId ||
    reply.citation.section !== citation.section ||
    reply.citation.start !== citation.start ||
    reply.citation.end !== citation.end ||
    reply.citation.quote !== citation.quote
  ) {
    throw new Error(
      "The check did not match this relationship and quotation. Reopen the current review to check again.",
    );
  }
  return reply.verdict;
}

export function EvidenceCheck(props: Props) {
  if (!LOCAL || !props.loadId || !props.quote.trim()) return null;
  return <ConfiguredCheck {...props} />;
}

function ConfiguredCheck({
  workspaceId,
  ontologyId,
  loadId,
  settle,
  quote,
}: Props) {
  const settings = useQuery({
    queryKey: [workspaceId, "strandcase-review-evidence-settings"],
    queryFn: () => api<Settings>(route),
    retry: false,
  });
  const { configured, provider, model, routeId } = settings.data ?? {};
  if (!configured || !provider || !model || !routeId) return null;
  const request = {
    workspaceId,
    ontologyId,
    loadId,
    reviewId: settle.reviewId,
    statementHash: settle.hash,
    quoteHash: bytesToHex(sha256(new TextEncoder().encode(quote))),
    routeId,
    provider,
    model,
  };
  const citation = {
    documentId: settle.docId,
    section: settle.section,
    start: settle.start,
    end: settle.end,
    quote,
  };
  return (
    <Check
      key={JSON.stringify([request, citation])}
      request={request}
      citation={citation}
      refreshSettings={() => void settings.refetch()}
    />
  );
}

function Check({
  request,
  citation,
  refreshSettings,
}: {
  request: Request;
  citation: Citation;
  refreshSettings: () => void;
}) {
  const [verdict, setVerdict] = useState<Verdict>();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const inFlight = useRef<AbortController | null>(null);
  useEffect(() => () => inFlight.current?.abort(), []);
  async function check() {
    if (inFlight.current) return;
    const controller = new AbortController();
    inFlight.current = controller;
    setPending(true);
    setError("");
    try {
      const reply = await api<Reply>(route, request, "POST", undefined, {
        signal: controller.signal,
      });
      if (!controller.signal.aborted)
        setVerdict(checkedVerdict(reply, request, citation));
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(
          err instanceof Error ? err.message : "The evidence check failed.",
        );
        if (err instanceof ApiError && err.status === 409) refreshSettings();
      }
    } finally {
      inFlight.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }
  return (
    <section
      className="rv-evidence-check"
      aria-label="Relationship evidence check"
    >
      {verdict ? (
        <p role="status">
          <strong>{verdicts[verdict]}</strong> · {request.provider} (
          {request.model}){" · "}
          <Link
            to={withLoad(
              paths.document(
                request.ontologyId,
                citation.documentId,
                "review",
                citation,
              ),
              request.loadId,
            )}
          >
            Open cited passage
          </Link>
        </p>
      ) : (
        <>
          <p>
            Checking sends this relationship and its quoted passage to{" "}
            <strong>{request.provider}</strong> using{" "}
            <strong>{request.model}</strong>.
          </p>
          <Button size="sm" pending={pending} onClick={() => void check()}>
            {pending ? "Checking evidence…" : "Check evidence"}
          </Button>
          {error && (
            <p role="alert" className="hf-form-error">
              {error}
            </p>
          )}
        </>
      )}
    </section>
  );
}
