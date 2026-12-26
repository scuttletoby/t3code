/**
 * Fork (MCP profiles, fork issue 879): which providers a thread's model picker offers. A thread's
 * profile is worked out here as the server works it out (contracts' `threadMcpProfile` over the
 * thread's lineage, the settings and the server's `fork.mcpProfileFacts`), and contracts' driver
 * rule says which providers cannot run it. The web and phone pickers build these atoms over their
 * own runtime, settings and thread atoms. The server refuses such a switch whatever a client shows.
 */
import {
  type EnvironmentId,
  type ScopedThreadRef,
  FORK_MCP_PROFILE_FACTS_MAX_THREADS,
  FORK_MCP_PROFILE_FACTS_METHOD,
  type McpProfileResolved,
  ThreadId,
  mcpProfilePickReason,
} from "@t3tools/contracts";
import * as Option from "effect/Option";
import { AsyncResult, Atom } from "effect/reactivity";

import type * as EnvironmentRegistry from "../connection/registry.ts";
import { parseScopedThreadKey, scopeThreadRef } from "../environment/scoped.ts";
import { createEnvironmentRpcQueryAtomFamily } from "../state/runtime.ts";
import {
  type McpProfileFacts,
  type McpProfileSettingsForThread,
  type McpProfileShell,
  mcpProfileFactsThreadIds,
  threadMcpProfile,
} from "./mcpProfileThread.ts";

export * from "./mcpProfileThread.ts";

/** What a picker needs of the thread's profile: its name and what it keeps. */
export type McpProfilePick = Pick<McpProfileResolved, "name" | "profile">;

/** Facts are read as a thread's picker first needs them and kept a while, never polled. */
const FACTS_STALE_MS = 30_000;

export function createMcpProfilePickAtoms<R, ER>(
  runtime: Atom.AtomRuntime<EnvironmentRegistry.EnvironmentRegistry | R, ER>,
  input: {
    readonly settingsValueAtom: (
      environmentId: EnvironmentId,
    ) => Atom.Atom<McpProfileSettingsForThread | null>;
    readonly threadShellAtom: (ref: ScopedThreadRef) => Atom.Atom<McpProfileShell | null>;
  },
) {
  const factsQuery = createEnvironmentRpcQueryAtomFamily(runtime, {
    label: "environment-data:fork:mcp-profile-facts:pick",
    tag: FORK_MCP_PROFILE_FACTS_METHOD,
    staleTimeMs: FACTS_STALE_MS,
    idleTtlMs: FACTS_STALE_MS,
  });

  /**
   * The profile of the thread with this scoped key, or null when it cannot be worked out here
   * (not loaded, no settings or facts yet, a refusal): then the picker offers every provider and
   * the server's turn check says why a turn cannot run.
   */
  const pickAtom = Atom.family((threadKey: string) =>
    Atom.make((get): McpProfilePick | null => {
      const ref = parseScopedThreadKey(threadKey);
      if (ref === null) return null;
      const settings = get(input.settingsValueAtom(ref.environmentId));
      if (settings === null) return null;
      const find = (threadId: string) =>
        get(input.threadShellAtom(scopeThreadRef(ref.environmentId, ThreadId.make(threadId)))) ??
        undefined;
      const threadIds = mcpProfileFactsThreadIds([ref.threadId], find);
      if (threadIds.length === 0 || threadIds.length > FORK_MCP_PROFILE_FACTS_MAX_THREADS) {
        return null;
      }
      const result = get(
        factsQuery({
          environmentId: ref.environmentId,
          input: { threadIds: threadIds.map((id) => ThreadId.make(id)) },
        }),
      );
      const answer = AsyncResult.isSuccess(result)
        ? Option.some(result.value)
        : AsyncResult.isFailure(result)
          ? Option.map(result.previousSuccess, (success) => success.value)
          : Option.none();
      if (Option.isNone(answer)) return null;
      const facts: McpProfileFacts = { _tag: "Answered", answer: answer.value };
      const profile = threadMcpProfile(settings, ref.threadId, find, facts);
      return profile._tag === "Resolved" ? { name: profile.name, profile: profile.profile } : null;
    }).pipe(Atom.withLabel(`fork-mcp-profile-pick:${threadKey}`)),
  );

  return { pickAtom };
}

/** Why the picker cannot offer `driver` for a thread with this profile, or null. */
export const mcpProfilePickReasonFor = (
  pick: McpProfilePick | null,
  driver: string | null | undefined,
): string | null =>
  pick === null || driver === null || driver === undefined
    ? null
    : mcpProfilePickReason(pick, driver);
