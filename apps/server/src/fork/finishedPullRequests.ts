/** The watch and its wake commit together. A wake still in the queue is
 * validated against the visible link when its turn starts, even after the watch ends. */
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2DomainEvent } from "@t3tools/contracts/orchestrationV2";
import { type ThreadPullRequestLink } from "@t3tools/contracts/threadPullRequest";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import { visibleThreadPullRequests } from "@t3tools/shared/threadPullRequests";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Queue from "effect/Queue";
import * as SqlClient from "effect/sql/SqlClient";

import { EventSinkV2 } from "../orchestration-v2/EventSink.ts";
import {
  ProjectionStoreV2,
  type ProjectionSettlementCandidate,
} from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadCommandExecutor from "../orchestration-v2/ThreadCommandExecutor.ts";
import { forkParked } from "../serverActivation.ts";
import { ServerLifecycleEvents } from "../serverLifecycleEvents.ts";
import { WorkAdmission } from "../workAdmission.ts";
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

// Keep the final snapshot and stack on an ordinary tombstone. Settlement distinguishes
// owned links (manual, created or review target) from incidental agent and stack links.
// A manual dismissal clears the snapshot and review flag.
export const hideFinished = (link: ThreadPullRequestLink): ThreadPullRequestLink => ({
  ...link,
  source: "stack-dismissed",
  reviewTarget: link.source === "manual" || link.source === "created" || link.reviewTarget === true,
});

const retained = (link: ThreadPullRequestLink) =>
  link.source === "stack-dismissed" &&
  link.reviewTarget !== undefined &&
  (link.snapshot?.state === "merged" || link.snapshot?.state === "closed");

export function settlementLinks(links: readonly ThreadPullRequestLink[]) {
  if (!links.some(retained)) return links;
  return links.map((link) => (retained(link) ? { ...link, source: "agent" as const } : link));
}

export const settlementThread = (thread: ProjectionSettlementCandidate) =>
  thread.pullRequests?.some(retained)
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
          if (legacy && threadPullRequestKeysEqual(link, legacy)) linkedPullRequest = null;
          changed = true;
          return hideFinished(link);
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
  const tryCheck = (threadId: ThreadId) =>
    check(threadId).pipe(
      Effect.catch((cause) =>
        Effect.logWarning("Could not unlink finished pull requests", { threadId, cause }),
      ),
    );
  const drain = Effect.forever(
    Effect.gen(function* () {
      const threadId = yield* Queue.take(queue);
      scheduled.delete(threadId);
      yield* tryCheck(threadId);
    }),
  );
  return { check, observe, drain, tryCheck };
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

// Keyset pagination over migration 124's partial index includes settled and archived threads.
// No cursor to persist. On restart already dismissed links cost only the indexed page read.
// The SQL is a prefilter only. Always re-read the projection under the thread command lock.
export const backfill = Effect.gen(function* () {
  const service = yield* FinishedPullRequests;
  if (!service) return;
  const settings = yield* ServerSettingsService;
  const sql = yield* SqlClient.SqlClient;
  let updatedAt = "";
  let threadId = "";
  const batchSize = 32;
  while ((yield* settings.getSettings).autoUnlinkFinishedPullRequests) {
    const rows = yield* sql<{ thread_id: string; updated_at: string; candidate: number }>`
      SELECT thread_id, updated_at, EXISTS(
        SELECT 1 FROM json_each(payload_json, '$.pullRequests') AS link
        WHERE json_extract(link.value, '$.source') IS NOT 'stack-dismissed'
          AND json_extract(link.value, '$.watch') IS NULL
          AND json_extract(link.value, '$.snapshot.state') IN ('merged', 'closed')
      ) AS candidate
      FROM orchestration_v2_projection_threads
      WHERE deleted_at IS NULL
        AND (CASE WHEN json_valid(payload_json) THEN json_type(payload_json, '$.pullRequests[0]') END) IS NOT NULL
        AND (updated_at, thread_id) > (${updatedAt}, ${threadId})
      ORDER BY updated_at, thread_id LIMIT ${batchSize}
    `.pipe(NodeSqliteClient.readOnly);
    for (const row of rows) {
      if (row.candidate) yield* service.tryCheck(ThreadId.make(row.thread_id));
      updatedAt = row.updated_at;
      threadId = row.thread_id;
    }
    if (rows.length < batchSize) return;
    yield* Effect.yieldNow;
  }
});

export const startup = Layer.effectDiscard(
  Effect.gen(function* () {
    if ((yield* WorkAdmission).heldFromBoot) return;
    const lifecycle = yield* ServerLifecycleEvents;
    yield* forkParked(
      lifecycle.awaitReady.pipe(
        Effect.andThen(backfill),
        Effect.catch((cause) =>
          Effect.logWarning("Could not clean up old pull request links", { cause }),
        ),
      ),
    );
  }),
);
