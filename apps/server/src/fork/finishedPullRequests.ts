/** Fork #3168. The watch and its wake commit together. A wake still in the queue is
 * validated against the visible link when its turn starts, even after the watch ends. */
import type {
  OrchestrationV2DomainEvent,
  ThreadId,
  ThreadPullRequestLink,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import { visibleThreadPullRequests } from "@t3tools/shared/threadPullRequests";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Queue from "effect/Queue";

import { EventSinkV2 } from "../orchestration-v2/EventSink.ts";
import {
  ProjectionStoreV2,
  type ProjectionSettlementCandidate,
} from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadCommandExecutor from "../orchestration-v2/ThreadCommandExecutor.ts";
import { forkParked } from "../serverActivation.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import {
  legacyThreadPullRequestKey,
  threadPullRequestKeyOf,
  threadPullRequestKeysEqual,
} from "../sourceControl/threadPullRequests.ts";

const eligible = (link: ThreadPullRequestLink) =>
  link.source !== "stack-dismissed" &&
  link.watch === undefined &&
  (link.snapshot?.state === "merged" || link.snapshot?.state === "closed");

/** Keep branch ownership, link time and stack for settlement, without making a relink
 * inherit a stale snapshot. A manual dismissal has no such history. */
export function settlementLinks(links: readonly ThreadPullRequestLink[]) {
  if (!links.some((link) => link.finishedLink !== undefined)) return links;
  return links.map((link) =>
    link.source === "stack-dismissed" && link.finishedLink?.linkedAt === link.linkedAt
      ? { ...link, ...link.finishedLink }
      : link,
  );
}

export const settlementThread = (thread: ProjectionSettlementCandidate) =>
  thread.pullRequests?.some((link) => link.finishedLink)
    ? { ...thread, pullRequests: settlementLinks(thread.pullRequests) }
    : thread;

export const visibleSettlementLinks = (links: readonly ThreadPullRequestLink[]) =>
  visibleThreadPullRequests(settlementLinks(links));

export const make = Effect.gen(function* () {
  const projections = yield* ProjectionStoreV2;
  const settings = yield* ServerSettingsService;
  const sink = yield* EventSinkV2;
  const ids = yield* IdAllocator.IdAllocatorV2;
  const executor = yield* ThreadCommandExecutor.ThreadCommandExecutor;
  const awaitingDelivery = new Set<ThreadId>();

  const check = (threadId: ThreadId) =>
    executor.withLock(
      threadId,
      Effect.gen(function* () {
        awaitingDelivery.delete(threadId);
        if (!(yield* settings.getSettings).autoUnlinkFinishedPullRequests) return;
        const thread = yield* projections.getThread(threadId);
        const links = thread.pullRequests ?? [];
        if (thread.deletedAt !== null || !links.some(eligible)) return;

        const pending = new Set<string>();
        if (links.some((link) => eligible(link) && link.endedWatch !== undefined)) {
          // Mark before reading so even a start racing this read schedules another check.
          awaitingDelivery.add(threadId);
          const { runs } = yield* projections.getThreadRecords(threadId, ["runs"], {
            runStatuses: ["queued"],
          });
          if (runs.length > 0) {
            const { messages } = yield* projections.getThreadRecords(threadId, ["messages"], {
              messageIds: runs.map((run) => run.userMessageId),
            });
            for (const message of messages) {
              const source = message.notification?.source;
              if (source?.kind !== "monitor" || !source.pullRequest) continue;
              for (const stamp of [source.pullRequest, ...(source.otherPullRequests ?? [])]) {
                if (stamp.watchEnded) pending.add(threadPullRequestKeyOf(stamp));
              }
            }
          }
          if (!pending.size) awaitingDelivery.delete(threadId);
        }

        const legacy =
          thread.linkedPullRequest && legacyThreadPullRequestKey(thread.linkedPullRequest);
        let linkedPullRequest = thread.linkedPullRequest;
        let changed = false;
        const pullRequests = links.map((link) => {
          if (!eligible(link) || !link.snapshot || pending.has(threadPullRequestKeyOf(link)))
            return link;
          const { source, snapshot, stack, linkedAt, reviewTarget } = link;
          if (legacy && threadPullRequestKeysEqual(link, legacy)) linkedPullRequest = null;
          changed = true;
          return {
            ...link,
            source: "stack-dismissed" as const,
            snapshot: null,
            stack: null,
            reviewTarget: undefined,
            finishedLink: { source, snapshot, stack, linkedAt, reviewTarget },
          };
        });
        if (!changed) return;
        // One ordinary thread update for the whole batch. Cleanup is not thread activity.
        yield* sink.write({
          events: [
            {
              id: yield* ids.allocate.event({ threadId }),
              type: "thread.pull-request-synced",
              threadId,
              providerInstanceId: thread.providerInstanceId,
              occurredAt: yield* DateTime.now,
              payload: { ...thread, pullRequests, linkedPullRequest },
            },
          ],
        });
      }),
    );

  const queue = yield* Queue.unbounded<ThreadId>();
  const scheduled = new Set<ThreadId>();
  const observe = (event: OrchestrationV2DomainEvent) => {
    const { threadId } = event;
    if (scheduled.has(threadId)) return;
    switch (event.type) {
      case "thread.pull-request-link-updated":
        if (!eligible(event.payload)) return;
        break;
      case "thread.created":
      case "thread.pull-request-synced":
        if (!event.payload.pullRequests?.some(eligible)) return;
        break;
      case "run.updated":
        if (event.payload.status === "queued" || !awaitingDelivery.has(threadId)) return;
        break;
      default:
        return;
    }
    scheduled.add(threadId);
    Queue.offerUnsafe(queue, threadId);
  };
  const drain = Effect.forever(
    Effect.gen(function* () {
      const threadId = yield* Queue.take(queue);
      scheduled.delete(threadId);
      yield* check(threadId).pipe(
        Effect.catch((cause) =>
          Effect.logWarning("Could not unlink finished pull requests", { threadId, cause }),
        ),
      );
    }),
  );
  return { check, observe, drain };
});

export class FinishedPullRequests extends Context.Reference<
  Effect.Success<typeof make> | undefined
>("t3/fork/FinishedPullRequests", { defaultValue: () => undefined }) {}

export const layer = Layer.effect(
  FinishedPullRequests,
  Effect.gen(function* () {
    const service = yield* make;
    yield* forkParked(service.drain);
    return service;
  }),
).pipe(Layer.provide(Layer.merge(ThreadCommandExecutor.layer, IdAllocator.layer)));
