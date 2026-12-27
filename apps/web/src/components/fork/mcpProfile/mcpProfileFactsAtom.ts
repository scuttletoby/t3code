/**
 * Fork (MCP profiles, fork issue 875): the `fork.mcpProfileFacts` read of one environment for the
 * threads a view shows a profile of (each with its lineage), so the profile it works out has the
 * starters' picks and the assistant's marks the server applies. A small file read on the server.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import {
  ConnectionBlockedError,
  ConnectionTransientError,
} from "@t3tools/client-runtime/connection";
import { EnvironmentRpcUnavailableError } from "@t3tools/client-runtime/rpc";
import { createEnvironmentRpcQueryAtomFamily } from "@t3tools/client-runtime/state/runtime";
import { type EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  FORK_MCP_PROFILE_FACTS_MAX_THREADS,
  type ForkMcpProfileFactsAnswer,
  FORK_MCP_PROFILE_FACTS_METHOD,
} from "@t3tools/contracts/settings";
import * as Cause from "effect/Cause";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import * as Atom from "effect/reactivity/Atom";

import { connectionAtomRuntime } from "../../../connection/runtime";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import type { McpProfileFacts } from "./threadMcpProfile.logic";

const FACTS_REFRESH_MS = 30_000;

const forkMcpProfileFactsAtom = createEnvironmentRpcQueryAtomFamily(connectionAtomRuntime, {
  label: "environment-data:fork:mcp-profile-facts",
  tag: FORK_MCP_PROFILE_FACTS_METHOD,
  staleTimeMs: FACTS_REFRESH_MS / 2,
  refreshIntervalMs: FACTS_REFRESH_MS,
  idleTtlMs: 0,
});

/** How long a menu read's answer counts as fresh, and how long its call is kept after the read. */
const MENU_FACTS_FRESH_MS = FACTS_REFRESH_MS / 2;

/**
 * The same query for the menu's one-time reads, kept a short while after each: a call that outlasts
 * the menu's limit still lands, so the next open within that while takes its answer at once.
 */
const forkMcpProfileMenuFactsAtom = createEnvironmentRpcQueryAtomFamily(connectionAtomRuntime, {
  label: "environment-data:fork:mcp-profile-facts:menu",
  tag: FORK_MCP_PROFILE_FACTS_METHOD,
  staleTimeMs: MENU_FACTS_FRESH_MS,
  idleTtlMs: MENU_FACTS_FRESH_MS,
});

const NOTHING_TO_ASK: McpProfileFacts = {
  _tag: "Answered",
  answer: {
    starterPicks: { state: "answered", picks: [] },
    assistantMarks: { state: "answered", threadIds: [] },
  },
};

type FactsKey = {
  readonly environmentId: EnvironmentId | null;
  readonly threadIds: ReadonlyArray<string>;
};

/** The facts without asking, when there is nothing to ask or it cannot be asked; else null. */
function factsBeforeAsking({ environmentId, threadIds }: FactsKey): McpProfileFacts | null {
  if (environmentId === null) {
    return { _tag: "Unknown", message: "No environment is selected, so this is not known." };
  }
  if (threadIds.length === 0) return NOTHING_TO_ASK;
  if (threadIds.length > FORK_MCP_PROFILE_FACTS_MAX_THREADS) {
    return { _tag: "Unknown", message: "Too many threads to ask the server about at once." };
  }
  return null;
}

const factsTarget = (environmentId: EnvironmentId, threadIds: ReadonlyArray<string>) => ({
  environmentId,
  input: { threadIds: threadIds.map((id) => ThreadId.make(id)) },
});

const READING_MESSAGE = "Reading which MCP profile the server applies.";

const LATE_MESSAGE =
  "The server did not answer in time, so the MCP profile it applies is not known here.";

const isUnreachable = Schema.is(
  Schema.Union([ConnectionTransientError, ConnectionBlockedError, EnvironmentRpcUnavailableError]),
);

type FactsResult = AsyncResult.AsyncResult<ForkMcpProfileFactsAnswer, unknown>;

/** Why a failed call leaves the profile unknown: the server cannot be reached, or did not say. */
const failedFacts = (failure: AsyncResult.Failure<unknown, unknown>): McpProfileFacts => ({
  _tag: "Unknown",
  message: isUnreachable(Cause.squash(failure.cause))
    ? "The server cannot be reached now (offline or not connected), so the MCP profile it applies is not known here."
    : "The server did not say which MCP profile it applies here (it may run an older T3).",
});

/** The answer, or the last one while a refresh fails; with none, why it is not known. */
function factsOf(result: FactsResult): McpProfileFacts {
  const success = AsyncResult.isFailure(result)
    ? Option.getOrUndefined(result.previousSuccess)
    : AsyncResult.isSuccess(result)
      ? result
      : undefined;
  if (success !== undefined) return { _tag: "Answered", answer: success.value };
  return AsyncResult.isFailure(result)
    ? failedFacts(result)
    : { _tag: "Unknown", message: READING_MESSAGE };
}

/**
 * The facts for `threadIds` of `environmentId`, as the profile logic takes them. A failed refresh
 * keeps the last answer; with none, the profile is unknown, never worked out without the facts.
 */
const mcpProfileFactsFamily = Atom.family((key: string) => {
  const parsed = JSON.parse(key) as FactsKey;
  return Atom.make((get): McpProfileFacts => {
    const early = factsBeforeAsking(parsed);
    if (early !== null) return early;
    return factsOf(
      get(forkMcpProfileFactsAtom(factsTarget(parsed.environmentId!, parsed.threadIds))),
    );
  }).pipe(Atom.withLabel(`web-fork-mcp-profile-facts:${key}`));
});

/**
 * The menu read's answer from this result, or null while it waits for one. Only a fresh answer
 * counts: a cached one older than {@link MENU_FACTS_FRESH_MS} is refreshed first, and a failure
 * is unknown even with an earlier answer kept, so the menu never shows an old answer.
 */
function freshFacts(result: FactsResult, now: number): McpProfileFacts | null {
  if (result.waiting || AsyncResult.isInitial(result)) return null;
  if (AsyncResult.isFailure(result)) return failedFacts(result);
  return now - result.timestamp < MENU_FACTS_FRESH_MS
    ? { _tag: "Answered", answer: result.value }
    : null;
}

/** Failed results a menu read has shown, so a later read that finds one cached asks again. */
const shownFailures = new WeakSet<FactsResult>();

/** The menu reads' query for `threadIds` of `environmentId` (one cache entry per key). */
export const mcpProfileMenuFactsQuery = (
  environmentId: EnvironmentId,
  threadIds: ReadonlyArray<string>,
) => forkMcpProfileMenuFactsAtom(factsTarget(environmentId, threadIds));

/**
 * One read of the facts, for a menu that is built once as it opens: the server's fresh answer, or
 * unknown when it has not answered within `timeoutMs` (whatever is cached) or cannot answer. A
 * failure an earlier open showed is asked again, never shown twice from the cache.
 */
export function readMcpProfileFacts(
  environmentId: EnvironmentId,
  threadIds: ReadonlyArray<string>,
  timeoutMs: number,
): Promise<McpProfileFacts> {
  const early = factsBeforeAsking({ environmentId, threadIds });
  if (early !== null) return Promise.resolve(early);
  const query = mcpProfileMenuFactsQuery(environmentId, threadIds);
  return new Promise((resolve) => {
    let done = false;
    let unsubscribe: (() => void) | undefined;
    const finish = (facts: McpProfileFacts) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      unsubscribe?.();
      resolve(facts);
    };
    const timer = setTimeout(() => finish({ _tag: "Unknown", message: LATE_MESSAGE }), timeoutMs);
    // A failure an earlier open showed is still cached: this open asks again, so it, or the next
    // open if the call outlasts this one, gets a new answer rather than that failure.
    let askAgain = false;
    unsubscribe = appAtomRegistry.subscribe(
      query,
      (result) => {
        if (AsyncResult.isFailure(result) && shownFailures.has(result)) {
          askAgain = true;
          return;
        }
        const facts = freshFacts(result, Date.now());
        if (facts === null) return;
        if (AsyncResult.isFailure(result)) shownFailures.add(result);
        finish(facts);
      },
      { immediate: true },
    );
    if (done) unsubscribe();
    // After subscribing, so this read hears the answer even when it comes at once.
    else if (askAgain) appAtomRegistry.refresh(query);
  });
}

/** {@link mcpProfileFactsFamily} for `threadIds` (from `mcpProfileFactsThreadIds`). */
export function useMcpProfileFacts(
  environmentId: EnvironmentId | null | undefined,
  threadIds: ReadonlyArray<string>,
): McpProfileFacts {
  return useAtomValue(
    mcpProfileFactsFamily(JSON.stringify({ environmentId: environmentId ?? null, threadIds })),
  );
}
