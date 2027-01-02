/**
 * Fork (lineage pins, fork issue 2098): the threads pinned on top of an orchestrator's Lineage
 * list: its gardener, then its sub-orchestrators. They come from the saved `threadRoles`
 * (resolved, so a pointer whose thread cannot hold the role, or whose orchestrator moved, pins
 * nothing) and show while idle too. Docs: docs/fork/settings/server.threadRoles.md.
 */
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import type { ProjectId, ThreadId } from "@t3tools/contracts";

/** What the pins read of a thread. */
export interface PinnableThread {
  readonly id: ThreadId;
  readonly projectId: ProjectId;
  readonly title: string;
}

export interface LineagePin<Thread extends PinnableThread = PinnableThread> {
  readonly role: "gardener" | "subOrchestrator";
  readonly thread: Thread;
}

/**
 * The pins for the open thread: none unless it is its project's orchestrator. A pinned thread
 * must be loaded; a sub-orchestrator may be of another project (fork issue 3308). Gardener first
 * (one per orchestrator), then the sub-orchestrators by title.
 */
export function lineagePins<Thread extends PinnableThread>(input: {
  readonly open: Thread | null;
  readonly threads: ReadonlyMap<ThreadId, Thread>;
  readonly roles: ResolvedThreadRoles | undefined;
}): ReadonlyArray<LineagePin<Thread>> {
  const { open, roles } = input;
  if (open === null || roles === undefined) return [];
  if (roles.orchestrators.get(open.projectId) !== open.id) return [];
  const under = (marks: ReadonlyMap<ThreadId, ThreadId> | undefined) =>
    [...(marks ?? [])]
      .filter(([, leader]) => leader === open.id)
      .map(([threadId]) => input.threads.get(threadId))
      .filter((thread): thread is Thread => thread !== undefined && thread.id !== open.id);
  const gardener = under(roles.gardeners)
    .filter((thread) => thread.projectId === open.projectId)
    .slice(0, 1);
  const subs = under(roles.subOrchestrators).toSorted((a, b) => a.title.localeCompare(b.title));
  return [
    ...gardener.map((thread) => ({ role: "gardener" as const, thread })),
    ...subs.map((thread) => ({ role: "subOrchestrator" as const, thread })),
  ];
}

/**
 * The orchestrator `threadId` works for and as what, the reverse of its pin (fork issues 2714 and
 * 3307): its resolved sub-orchestrator or gardener mark, so a stale or moved mark names none. The
 * back link of such a thread reads it, as a child's reads its lineage parent.
 */
export function pinnedUnder(
  threadId: ThreadId | null,
  roles: ResolvedThreadRoles | undefined,
): { readonly role: LineagePin["role"]; readonly leader: ThreadId } | null {
  if (threadId === null) return null;
  const subOf = roles?.subOrchestrators?.get(threadId);
  if (subOf !== undefined) return { role: "subOrchestrator", leader: subOf };
  const gardenerOf = roles?.gardeners?.get(threadId);
  return gardenerOf === undefined ? null : { role: "gardener", leader: gardenerOf };
}
