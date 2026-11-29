// Modified by Strandcase contributors to remove product analytics.
import type {
  AgentActionResponse,
  AgentRuntime,
  FoundryAgentHostPairingResponse,
  FoundryAgentHostResponse,
  FoundryAgentRuntimeResponse,
  UpdateFoundryAgentRuntimeRequest,
  AgentThreadResponse,
  AgentTurnResponse,
  FoundryAgentAction,
  ListAgentThreadsResponse,
  ListAgentTurnEventsResponse,
  SendAgentMessageRequest,
} from "../../../shared/wfe";
import { api } from "../../api";
import { validZone } from "../automations/model";

import { deleteDashboard } from "../dashboards/queries";
import {
  agentRefusal,
  isLiveTurn,
  reduceTurnEvents,
  type TurnStream,
} from "./model";

// Founder's WFE calls.

const enc = encodeURIComponent;
const at = (ws: string) => `/v1/workspaces/${enc(ws)}/foundry/agent`;

/** A live turn's events, as Ask's are polled. */
export const EVENTS_POLL_MS = 500;
/** The thread, while a turn of it is live or an action of it runs. */
export const THREAD_POLL_MS = 1500;

/** Whether the thread changes on its own: a live turn, or an action running. */
export const threadBusy = (t?: AgentThreadResponse) =>
  !!t &&
  ((t.turns || []).some(isLiveTurn) ||
    (t.actions || []).some((a) => a.status === "executing"));

/** The runtime and its helpers, while a helper is awaited or offline. */
export const RUNTIME_POLL_MS = 3000;

export const agentQueries = {
  // Where the workspace's new threads run, and the install's helpers: a
  // local install's owner's only (hosted refuses it); "off" where the WFE
  // has Founder off, as data so it holds through a refetch (as threads).
  runtime: (ws: string) => ({
    queryKey: [ws, "agent", "runtime"],
    queryFn: () =>
      api<FoundryAgentRuntimeResponse>(`${at(ws)}/runtime`)
        .then((r) => r.runtime ?? {})
        .catch((e: unknown) =>
          agentRefusal(e) === "FOUNDRY_AGENT_DISABLED"
            ? ("off" as const)
            : Promise.reject(e),
        ),
  }),
  // The caller's threads, newest first: the first page (50), or "off" where
  // the WFE has Founder off. The refusal is data, not an error, so it holds
  // while the threads are read again (a refetch of a query with no data
  // clears its error): the pages that show the Analyst's in Founder's place
  // neither flicker nor remount, dropping what is typed, on each refetch.
  threads: (ws: string) => ({
    queryKey: [ws, "agent", "threads"],
    queryFn: () =>
      api<ListAgentThreadsResponse>(`${at(ws)}/threads`).catch((e: unknown) =>
        agentRefusal(e) === "FOUNDRY_AGENT_DISABLED"
          ? ("off" as const)
          : Promise.reject(e),
      ),
  }),
  // One thread, its turns and actions, polled while it changes on its own.
  thread: (ws: string, id: string) => ({
    queryKey: [ws, "agent", "thread", id],
    queryFn: async () => {
      const r = await api<AgentThreadResponse>(`${at(ws)}/threads/${enc(id)}`);
      return r;
    },
    refetchInterval: (q: { state: { data?: AgentThreadResponse } }) =>
      threadBusy(q.state.data) ? THREAD_POLL_MS : false,
  }),
};

/**
 * Folds the turn’s subsequent events into the current state.
 */
export async function turnEvents(
  ws: string,
  turnId: string,
  prev: TurnStream,
): Promise<TurnStream> {
  const page = await api<ListAgentTurnEventsResponse>(
    `${at(ws)}/turns/${enc(turnId)}/events?afterSeq=${prev.lastSeq}`,
  );

  return reduceTurnEvents(prev, page);
}

/**
 * Sends a message: a new thread's first without `threadId`. The same client
 * token is the same turn. Every turn carries the browser's time zone, when
 * it names one, for the Assistant's schedules.
 */
export async function sendAgentMessage(
  ws: string,
  body: SendAgentMessageRequest,
) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const sent: SendAgentMessageRequest = validZone(zone)
    ? { ...body, pageContext: { ...body.pageContext, timeZone: zone } }
    : body;
  const r = await api<AgentTurnResponse>(`${at(ws)}/turns`, sent);
  return r;
}

/** Stops a queued or running turn. */
export const cancelAgentTurn = (ws: string, turnId: string) =>
  api<AgentTurnResponse>(`${at(ws)}/turns/${enc(turnId)}:cancel`, {});

/** Deletes one of the caller's threads; a live turn of it stops. */
export const deleteAgentThread = (ws: string, id: string) =>
  api(`${at(ws)}/threads/${enc(id)}`, undefined, "DELETE");

/** Runs the action as shown: its payload's hash. The agent goes on from it in `continuation`. */
export async function executeAgentAction(ws: string, a: FoundryAgentAction) {
  const r = await api<AgentActionResponse>(
    `${at(ws)}/actions/${enc(a.id)}:execute`,
    { payloadHash: a.payloadHash || "" },
  );
  return r;
}

/** Sets where the workspace's new threads run: a helper need not be online. */
/**
 * Sets where the workspace's new threads run: codex with confirmCodex the
 * first time (the owner confirmed what it runs with).
 */
export async function setAgentRuntime(
  ws: string,
  runtime: AgentRuntime,
  confirmCodex = false,
) {
  const body: UpdateFoundryAgentRuntimeRequest = {
    runtime,
    ...(confirmCodex && { confirmCodex }),
  };
  const r = await api<FoundryAgentRuntimeResponse>(
    `${at(ws)}/runtime`,
    body,
    "PATCH",
  );
  return r.runtime ?? {};
}

/** A one-time code, ten minutes, and the command that pairs a helper with it. */
export async function pairAgentHelper(ws: string) {
  const r = await api<FoundryAgentHostPairingResponse>(
    `${at(ws)}/host-pairings`,
    {},
  );
  return r;
}

/** Unpairs a helper: its token and its turns' stop working at once. */
export async function revokeAgentHelper(ws: string, id: string) {
  const r = await api<FoundryAgentHostResponse>(
    `${at(ws)}/hosts/${enc(id)}:revoke`,
    {},
  );
  return r;
}

/**
 * Undoes a dashboard Founder made at once (its card's Undo): deletes it, as
 * its page's Delete does.
 */
export async function undoAgentDashboard(ws: string, id: string) {
  await deleteDashboard(ws, id);
}

/** Prepares an expired action again, as the person is now, with no model call. */
export const refreshAgentAction = (ws: string, id: string) =>
  api<AgentActionResponse>(`${at(ws)}/actions/${enc(id)}:refresh`, {});

/** The person's no: nothing runs and no turn starts. */
export async function dismissAgentAction(ws: string, a: FoundryAgentAction) {
  const r = await api<AgentActionResponse>(
    `${at(ws)}/actions/${enc(a.id)}:dismiss`,
    {},
  );
  return r;
}
