/**
 * Fork (issue 808): the thread a person reads for a waiting thread, as pure logic over what the
 * caller read. It walks who started each thread up to the top; a broken chain falls back to the
 * project's orchestrator, then the assistant, then the "Waiting on you" list: never nowhere.
 */
import type { EnvironmentId, ProjectId, ThreadId, ThreadRoles } from "@t3tools/contracts";

import type { ThreadStarter } from "./threadStarters.ts";

/** Longest chain walked; past it the chain counts as broken. */
export const READING_CHAIN_MAX = 32;

/** A thread on this machine, as the walk reads it. */
export interface ChainThread {
  readonly id: ThreadId;
  readonly projectId: ProjectId;
  /** Lineage parent: a sub-agent's, a fork's or a side chat's. */
  readonly parentThreadId: ThreadId | null;
  /** A thread a linked machine started here for one of its threads. */
  readonly delegatedFrom: {
    readonly environmentId: EnvironmentId;
    readonly threadId: ThreadId;
  } | null;
  readonly deleted: boolean;
  readonly archived: boolean;
}

export interface ReadingWorld {
  /** This machine's environment. */
  readonly here: EnvironmentId;
  /** A thread here; `null`: no such thread here. */
  readonly thread: (threadId: ThreadId) => ChainThread | null;
  readonly startedBy: (threadId: ThreadId) => ThreadStarter | null;
  /** The thread that started the lane `threadId` acts for, if any. */
  readonly laneStartedBy: (threadId: ThreadId) => ThreadId | null;
  readonly roles: Pick<ThreadRoles, "assistant" | "orchestrators" | "subOrchestrators">;
  /** A machine this one is linked to now. */
  readonly linked: (environmentId: EnvironmentId) => boolean;
}

/** Why the chain stopped before its top. */
export type ChainBreak =
  | "deleted"
  | "archived"
  | "missing"
  | "loop"
  | "too_deep"
  | "unknown_machine";

export type Reading =
  /**
   * The thread to read. `chain`: the top of the chain; on another machine, that machine walks on
   * from it. `orchestrator` and `assistant`: a fallback, with the break that caused it.
   */
  | {
      readonly type: "thread";
      readonly environmentId: EnvironmentId;
      readonly threadId: ThreadId;
      readonly via: "chain" | "orchestrator" | "assistant";
      readonly broken: ChainBreak | null;
    }
  /** No thread to read: the "Waiting on you" list. */
  | { readonly type: "waiting_list"; readonly broken: ChainBreak };

interface Edge {
  readonly environmentId: EnvironmentId;
  readonly threadId: ThreadId;
}

/** Who started `thread`, the owner's pointer first; `null`: it is a top thread. */
function startEdge(thread: ChainThread, world: ReadingWorld): Edge | null {
  const here = (threadId: ThreadId | null | undefined) =>
    threadId == null ? null : { environmentId: world.here, threadId };
  const starter = world.startedBy(thread.id);
  return (
    here(world.roles.subOrchestrators?.[thread.id]) ??
    (starter === null
      ? null
      : { environmentId: starter.environmentId ?? world.here, threadId: starter.threadId }) ??
    thread.delegatedFrom ??
    here(thread.parentThreadId) ??
    here(world.laneStartedBy(thread.id))
  );
}

const live = (world: ReadingWorld, threadId: ThreadId | null | undefined) => {
  if (threadId == null) return null;
  const thread = world.thread(threadId);
  return thread === null || thread.deleted || thread.archived ? null : thread.id;
};

function fallback(asking: ChainThread, world: ReadingWorld, broken: ChainBreak): Reading {
  const orchestrator = live(world, world.roles.orchestrators[asking.projectId]);
  if (orchestrator !== null) {
    return {
      type: "thread",
      environmentId: world.here,
      threadId: orchestrator,
      via: "orchestrator",
      broken,
    };
  }
  const assistant = live(world, world.roles.assistant);
  if (assistant !== null) {
    return {
      type: "thread",
      environmentId: world.here,
      threadId: assistant,
      via: "assistant",
      broken,
    };
  }
  return { type: "waiting_list", broken };
}

/** The thread a person reads for `asking` (a thread here). */
export function readingThread(asking: ChainThread, world: ReadingWorld): Reading {
  const seen = new Set<ThreadId>([asking.id]);
  let current = asking;
  for (;;) {
    const edge = startEdge(current, world);
    if (edge === null) {
      return {
        type: "thread",
        environmentId: world.here,
        threadId: current.id,
        via: "chain",
        broken: null,
      };
    }
    if (edge.environmentId !== world.here) {
      return world.linked(edge.environmentId)
        ? { type: "thread", ...edge, via: "chain", broken: null }
        : fallback(asking, world, "unknown_machine");
    }
    if (seen.has(edge.threadId)) return fallback(asking, world, "loop");
    if (seen.size > READING_CHAIN_MAX) return fallback(asking, world, "too_deep");
    const next = world.thread(edge.threadId);
    if (next === null) return fallback(asking, world, "missing");
    if (next.deleted) return fallback(asking, world, "deleted");
    if (next.archived) return fallback(asking, world, "archived");
    seen.add(next.id);
    current = next;
  }
}
