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
  FORK_MCP_PROFILE_FACTS_METHOD,
  ThreadId,
} from "@t3tools/contracts";
import * as Option from "effect/Option";
import { AsyncResult, Atom } from "effect/reactivity";

import { connectionAtomRuntime } from "../../../connection/runtime";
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

/**
 * The facts for `threadIds` of `environmentId`, as the profile logic takes them. A failed refresh
 * keeps the last answer; with none, the profile is unknown, never worked out without the facts.
 */
const mcpProfileFactsFamily = Atom.family((key: string) => {
  const { environmentId, threadIds } = JSON.parse(key) as {
    readonly environmentId: EnvironmentId | null;
    readonly threadIds: ReadonlyArray<string>;
  };
  return Atom.make((get): McpProfileFacts => {
    if (environmentId === null) {
      return { _tag: "Unknown", message: "No environment is selected, so this is not known." };
    }
    if (threadIds.length === 0) return NOTHING_TO_ASK;
    if (threadIds.length > FORK_MCP_PROFILE_FACTS_MAX_THREADS) {
      return { _tag: "Unknown", message: "Too many threads to ask the server about at once." };
    }
    const result = get(
      forkMcpProfileFactsAtom({
        environmentId,
        input: { threadIds: threadIds.map((id) => ThreadId.make(id)) },
      }),
    );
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
      : { _tag: "Unknown", message: "Reading which MCP profile the server applies." };
  }).pipe(Atom.withLabel(`web-fork-mcp-profile-facts:${key}`));
});

/** {@link mcpProfileFactsFamily} for `threadIds` (from `mcpProfileFactsThreadIds`). */
export function useMcpProfileFacts(
  environmentId: EnvironmentId | null | undefined,
  threadIds: ReadonlyArray<string>,
): McpProfileFacts {
  return useAtomValue(
    mcpProfileFactsFamily(JSON.stringify({ environmentId: environmentId ?? null, threadIds })),
  );
}
