/**
 * Agent wakes and peer discovery follow the full chain. Chat cards use cardReader below. The
 * agent walk follows starters up to the top. A broken chain falls back to the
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
  readonly fork?: boolean;
  readonly cancelled?: boolean;
  /** A thread a linked machine started here for one of its threads. */
  readonly delegatedFrom: {
    readonly environmentId: EnvironmentId;
    readonly threadId: ThreadId;
  } | null;
  readonly deleted: boolean;
  readonly archived: boolean;
  /** The link session whose work this thread is (`linkOrigin`); `null`: no link started it. */
  readonly linkSessionId: string | null;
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
      /** On another machine: the thread here whose edge names it (the chain leaves from there). */
      readonly leaving?: ThreadId;
    }
  /** No thread to read: the "Waiting on you" list. */
  | { readonly type: "waiting_list"; readonly broken: ChainBreak };

interface Edge {
  readonly environmentId: EnvironmentId;
  readonly threadId: ThreadId;
}

/** Who started `thread`, the owner's pointer first; none: it is a top thread. */
function startEdges(thread: ChainThread, world: ReadingWorld): ReadonlyArray<Edge> {
  const here = (threadId: ThreadId | null | undefined) =>
    threadId == null ? null : { environmentId: world.here, threadId };
  const starter = world.startedBy(thread.id);
  // Any thread may name another of its project as its lane's (lane_start), a linked machine's task
  // too: a lane edge counts only between threads of the same link session (or of none), so a link
  // cannot pull the owner's threads into its chain.
  const laneStarter = world.laneStartedBy(thread.id);
  const lane =
    laneStarter !== null &&
    (world.thread(laneStarter)?.linkSessionId ?? null) === thread.linkSessionId
      ? laneStarter
      : null;
  return [
    here(world.roles.subOrchestrators?.[thread.id]),
    starter === null
      ? null
      : { environmentId: starter.environmentId ?? world.here, threadId: starter.threadId },
    thread.delegatedFrom,
    here(thread.parentThreadId),
    here(lane),
  ].filter((edge) => edge !== null);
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
    const edges = startEdges(current, world);
    if (edges.length === 0) {
      return {
        type: "thread",
        environmentId: world.here,
        threadId: current.id,
        via: "chain",
        broken: null,
      };
    }
    // A dead edge (an archived, deleted or unreadable thread) gives way to the next one: a stale
    // pointer must not hide a live starter or parent. Only when all are dead does the chain break.
    let dead: "deleted" | "archived" | "missing" | null = null;
    let next: ChainThread | null = null;
    for (const edge of edges) {
      if (edge.environmentId !== world.here) {
        return world.linked(edge.environmentId)
          ? { type: "thread", ...edge, via: "chain", broken: null, leaving: current.id }
          : fallback(asking, world, "unknown_machine");
      }
      if (seen.has(edge.threadId)) return fallback(asking, world, "loop");
      if (seen.size > READING_CHAIN_MAX) return fallback(asking, world, "too_deep");
      const target = world.thread(edge.threadId);
      if (target === null) {
        dead ??= "missing";
        continue;
      }
      if (target.deleted || target.archived) {
        dead ??= target.deleted ? "deleted" : "archived";
        continue;
      }
      next = target;
      break;
    }
    if (next === null) return fallback(asking, world, dead ?? "missing");
    seen.add(next.id);
    current = next;
  }
}

/**
 * The thread a person reads for a linked machine's prompt whose chain enters this machine at
 * `threadId`: the walk on from there. That thread archived or deleted falls back as a broken
 * chain does; one not here, with no project to fall back in, reads the assistant or the list.
 */
export function readingFrom(threadId: ThreadId, world: ReadingWorld): Reading {
  const entry = world.thread(threadId);
  if (entry === null) {
    const assistant = live(world, world.roles.assistant);
    return assistant === null
      ? { type: "waiting_list", broken: "missing" }
      : {
          type: "thread",
          environmentId: world.here,
          threadId: assistant,
          via: "assistant",
          broken: "missing",
        };
  }
  if (entry.deleted || entry.archived) {
    return fallback(entry, world, entry.deleted ? "deleted" : "archived");
  }
  return readingThread(entry, world);
}

/** A role assignment isn't evidence that a chat launched this helper. Agent routing still walks the full chain. */
export function cardReader(asking: ChainThread, world: ReadingWorld): Reading {
  const starter = world.startedBy(asking.id) ?? asking.delegatedFrom;
  const lane = world.laneStartedBy(asking.id);
  const localLane =
    lane !== null && world.thread(lane)?.linkSessionId === asking.linkSessionId ? lane : null;
  const environmentId = starter?.environmentId ?? world.here;
  const threadId =
    starter?.threadId ?? (asking.fork ? null : asking.parentThreadId) ?? localLane ?? asking.id;
  if (environmentId !== world.here)
    return world.linked(environmentId)
      ? { type: "thread", environmentId, threadId, via: "chain", broken: null, leaving: asking.id }
      : { type: "waiting_list", broken: "unknown_machine" };
  if (live(world, threadId) === null || world.thread(threadId)?.cancelled)
    return { type: "waiting_list", broken: "missing" };
  return { type: "thread", environmentId, threadId, via: "chain", broken: null };
}
