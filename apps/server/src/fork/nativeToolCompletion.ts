import { isProviderNativeSubagentThread } from "@t3tools/contracts/orchestrationV2";
import type * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import { endRunlessToolCalls } from "@t3tools/provider-core/server/subagentProjection";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import type * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import type { ProviderEventIngestInput } from "../orchestration-v2/ProviderEventIngestor.ts";

// For a native task without a provider thread of its own the root is the task's lifetime.
// A provider-owned turn can end with its session still running a background build.
export const endReportedTools = Effect.fnUntraced(function* (
  input: ProviderEventIngestInput,
  projections: ProjectionStore.ProjectionStoreV2["Service"],
  ids: IdAllocator.IdAllocatorV2["Service"],
) {
  if (input.event.type !== "node.updated") return [];
  const root = input.event.node;
  if (
    root.kind !== "root_turn" ||
    root.runId !== null ||
    root.providerThreadId !== null ||
    root.providerTurnId !== null ||
    (root.status !== "completed" &&
      root.status !== "failed" &&
      root.status !== "interrupted" &&
      root.status !== "cancelled")
  )
    return [];
  const threadId = root.threadId;
  const projection = yield* projections
    .getRuntimeRecoveryProjection(threadId)
    .pipe(Effect.catchTags({ ProjectionStoreThreadNotFoundError: () => Effect.succeed(null) }));
  if (projection === null || !isProviderNativeSubagentThread(projection.thread)) return [];
  // A resumed task can reuse its root. A late outcome must not close its new calls.
  const active = projection.nodes.find((node) => node.id === root.id);
  if (
    active === undefined ||
    (active.startedAt &&
      root.completedAt &&
      DateTime.isGreaterThan(active.startedAt, root.completedAt))
  )
    return [];
  const now = yield* DateTime.now;
  return yield* endRunlessToolCalls(
    {
      threadId,
      providerInstanceId: input.providerInstanceId,
      projection,
      status: root.status,
      completedAt: root.completedAt ?? now,
      now,
      emitted: [],
      allocateEventId: () =>
        ids.allocate.event({ threadId, providerSessionId: input.providerSessionId }),
    },
    root.id,
  );
});
