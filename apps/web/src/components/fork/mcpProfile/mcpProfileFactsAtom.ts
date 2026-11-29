/**
 * Fork (MCP profiles, fork issue 875): the `fork.mcpProfileFacts` read of one environment for the
 * threads a view shows a profile of (each with its lineage), so the profile it works out has the
 * starters' picks and the assistant's marks the server applies. A small file read on the server.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { createEnvironmentRpcQueryAtomFamily } from "@t3tools/client-runtime/state/runtime";
import {
  type EnvironmentId,
  FORK_MCP_PROFILE_FACTS_MAX_THREADS,
  type ForkMcpProfileFactsAnswer,
  FORK_MCP_PROFILE_FACTS_METHOD,
  ThreadId,
} from "@t3tools/contracts";
import * as Option from "effect/Option";
import { AsyncResult, Atom } from "effect/reactivity";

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

const factsQuery = (environmentId: EnvironmentId, threadIds: ReadonlyArray<string>) =>
  forkMcpProfileFactsAtom({
    environmentId,
    input: { threadIds: threadIds.map((id) => ThreadId.make(id)) },
  });

const READING_MESSAGE = "Reading which MCP profile the server applies.";

const LATE_MESSAGE =
  "The server did not answer in time, so the MCP profile it applies is not known here.";

type FactsResult = AsyncResult.AsyncResult<ForkMcpProfileFactsAnswer, unknown>;

/** The answer, or the last one while a refresh fails; with none, why it is not known. */
function factsOf(result: FactsResult, readingMessage = READING_MESSAGE): McpProfileFacts {
  const success = AsyncResult.isFailure(result)
    ? Option.getOrUndefined(result.previousSuccess)
    : AsyncResult.isSuccess(result)
      ? result
      : undefined;
  if (success !== undefined) return { _tag: "Answered", answer: success.value };
  return AsyncResult.isFailure(result)
    ? {
        _tag: "Unknown",
        message:
          "The server did not say which MCP profile it applies here (it may run an older T3).",
      }
    : { _tag: "Unknown", message: readingMessage };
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
    return factsOf(get(factsQuery(parsed.environmentId!, parsed.threadIds)));
  }).pipe(Atom.withLabel(`web-fork-mcp-profile-facts:${key}`));
});

/**
 * One read of the facts, for a menu that is built once as it opens: the server's answer, or
 * unknown when it has not answered within `timeoutMs` (or cannot answer: an older server).
 */
export function readMcpProfileFacts(
  environmentId: EnvironmentId,
  threadIds: ReadonlyArray<string>,
  timeoutMs: number,
): Promise<McpProfileFacts> {
  const early = factsBeforeAsking({ environmentId, threadIds });
  if (early !== null) return Promise.resolve(early);
  const query = factsQuery(environmentId, threadIds);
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
    const timer = setTimeout(
      () => finish(factsOf(appAtomRegistry.get(query), LATE_MESSAGE)),
      timeoutMs,
    );
    unsubscribe = appAtomRegistry.subscribe(
      query,
      (result) => {
        if (!result.waiting && !AsyncResult.isInitial(result)) finish(factsOf(result));
      },
      { immediate: true },
    );
    if (done) unsubscribe();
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
