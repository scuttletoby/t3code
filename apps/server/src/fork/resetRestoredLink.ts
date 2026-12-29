import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import type { EventSinkV2Shape } from "../orchestration-v2/EventSink.ts";
import type { ProjectionStoreV2Shape } from "../orchestration-v2/ProjectionStore.ts";
import { threadPullRequestKeyOf } from "../sourceControl/threadPullRequests.ts";

// Explicit linking copies a dismissed link. Only a restored link can carry its previous
// terminal snapshot into a new lifetime. Clear it before commit so sync reads the host
// again, retaining endedWatch to suppress duplicate wakes. A repeat link is a no-op.
export const resetRestoredLink = Effect.fnUntraced(function* (
  input: Parameters<EventSinkV2Shape["commitCommand"]>[0],
  projections: ProjectionStoreV2Shape,
) {
  const hasSnapshot = input.events.some(
    (event) =>
      event.type === "thread.pull-request-synced" &&
      event.payload.pullRequests?.some(
        (link) =>
          link.source !== "stack-dismissed" &&
          link.snapshot !== null &&
          link.linkedAt === DateTime.formatIso(event.occurredAt),
      ),
  );
  if (!hasSnapshot) return input;
  const previous = yield* projections.getThread(input.threadId);
  const hidden = new Set(
    previous.pullRequests
      ?.filter((link) => link.source === "stack-dismissed")
      .map(threadPullRequestKeyOf),
  );
  if (hidden.size === 0) return input;
  return {
    ...input,
    events: input.events.map((event) => {
      if (event.type !== "thread.pull-request-synced" || !event.payload.pullRequests) return event;
      const pullRequests = event.payload.pullRequests.map((link) =>
        link.source !== "stack-dismissed" && hidden.has(threadPullRequestKeyOf(link))
          ? { ...link, snapshot: null, stack: null, reviewTarget: undefined }
          : link,
      );
      return { ...event, payload: { ...event.payload, pullRequests } };
    }),
  };
});
