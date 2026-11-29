/**
 * Fork (issue 851): a PR a local `delegate_task` child links itself is watched for its parent
 * through upstream's PullRequestWatchService, once per child and PR, unless the parent already has
 * it on its list. Off unless `childPullRequestWatch`. Docs: docs/fork/README.md.
 */
import type {
  OrchestrationV2AppThread,
  OrchestrationV2DomainEvent,
  ThreadId,
  ThreadPullRequestLink,
} from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PullRequestWatchService from "../pullRequest/PullRequestWatchService.ts";
import { forkParked } from "../serverActivation.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import {
  threadPullRequestKeysEqual,
  threadPullRequestsOf,
} from "../sourceControl/threadPullRequests.ts";
import { isDelegatedTask } from "./delegatedResults/delegatedResults.ts";

/**
 * A link older than this is not acted on: after a restart (the handled list is in memory) a
 * later change to the child's list must not watch, for the parent, a PR it has since unlinked.
 */
export const CHILD_LINK_FRESH_MS = 10 * 60_000;

/** Links the child made itself; a person's link (`manual`) and stack links are not the child's. */
const CHILD_LINK_SOURCES: ReadonlySet<ThreadPullRequestLink["source"]> = new Set([
  "agent",
  "created",
]);

type PullRequestKey = Pick<ThreadPullRequestLink, "host" | "repository" | "number">;

/** One child and PR, once. */
export const handledKey = (childThreadId: ThreadId, link: PullRequestKey): string =>
  JSON.stringify([
    childThreadId,
    link.host.toLowerCase(),
    link.repository.toLowerCase(),
    link.number,
  ]);

/**
 * The child's links its parent should start watching now: made by the child, linked within
 * {@link CHILD_LINK_FRESH_MS}, not handled before, and not on the parent's own list.
 */
export const childLinksToWatch = (input: {
  readonly childThreadId: ThreadId;
  readonly childLinks: ReadonlyArray<ThreadPullRequestLink>;
  readonly parentLinks: ReadonlyArray<ThreadPullRequestLink>;
  readonly handled: (key: string) => boolean;
  readonly nowMs: number;
}): ReadonlyArray<ThreadPullRequestLink> =>
  freshChildLinks(input).filter(
    (link) => !input.parentLinks.some((own) => threadPullRequestKeysEqual(own, link)),
  );

/** The parent-free part of {@link childLinksToWatch}: read before the parent is read. */
const freshChildLinks = (input: {
  readonly childThreadId: ThreadId;
  readonly childLinks: ReadonlyArray<ThreadPullRequestLink>;
  readonly handled: (key: string) => boolean;
  readonly nowMs: number;
}): ReadonlyArray<ThreadPullRequestLink> =>
  input.childLinks.filter((link) => {
    if (!CHILD_LINK_SOURCES.has(link.source)) return false;
    if (input.handled(handledKey(input.childThreadId, link))) return false;
    const linkedAtMs = Date.parse(link.linkedAt);
    return Number.isFinite(linkedAtMs) && input.nowMs - linkedAtMs <= CHILD_LINK_FRESH_MS;
  });

/** What one child link led to; tests read it. */
export type LinkOutcome =
  /** The parent now watches it. */
  | { readonly type: "watching" }
  /** The PR had already merged or closed, so no watch was registered (upstream's rule). */
  | { readonly type: "ended"; readonly state: "merged" | "closed" }
  /** The parent cannot watch: it is itself a sub-agent, or it is gone. */
  | { readonly type: "refused"; readonly reason: string }
  /** The watch failed (a host or store error); the child's next list change tries again. */
  | { readonly type: "failed" };

export type ReactOutcome =
  | { readonly type: "off" }
  /** Not a local `delegate_task` child, or no fresh link of its own to act on. */
  | { readonly type: "skip" }
  | {
      readonly type: "acted";
      readonly parentThreadId: ThreadId;
      readonly links: ReadonlyArray<{
        readonly link: PullRequestKey;
        readonly outcome: LinkOutcome;
      }>;
    };

export const make = Effect.fn("ChildPullRequestWatch.make")(function* () {
  const threads = yield* ThreadManagement.ThreadManagementService;
  const watches = yield* PullRequestWatchService.PullRequestWatchService;
  const settings = yield* ServerSettingsService;
  // Child and PR keys acted on, with when; kept for twice the freshness window, after which a
  // link is too old to act on anyway.
  const handled = new Map<string, number>();

  const enabled = settings.getSettings.pipe(
    Effect.map((current) => current.childPullRequestWatch === true),
    Effect.orElseSucceed(() => false),
  );

  const react = Effect.fn("ChildPullRequestWatch.react")(function* (
    child: OrchestrationV2AppThread,
  ) {
    const { lineage } = child;
    if (lineage.relationshipToParent !== "subagent" || lineage.parentThreadId === null) {
      return { type: "skip" } satisfies ReactOutcome;
    }
    const parentThreadId = lineage.parentThreadId;
    const nowMs = yield* Clock.currentTimeMillis;
    for (const [key, at] of handled) {
      if (nowMs - at > 2 * CHILD_LINK_FRESH_MS) handled.delete(key);
    }
    const childLinks = threadPullRequestsOf(child);
    const isHandled = (key: string) => handled.has(key);
    // Cheap first: most list changes are syncs of links already acted on.
    if (
      freshChildLinks({ childThreadId: child.id, childLinks, handled: isHandled, nowMs }).length ===
      0
    ) {
      return { type: "skip" } satisfies ReactOutcome;
    }
    if (!(yield* enabled)) return { type: "off" } satisfies ReactOutcome;
    // A provider's own sub-agent shares its parent's process: only `delegate_task` children.
    const { subagents } = yield* threads.getThreadRecords(parentThreadId, ["subagents"], {
      subagentChildThreadIds: [child.id],
    });
    if (!subagents.some((task) => task.childThreadId === child.id && isDelegatedTask(task))) {
      return { type: "skip" } satisfies ReactOutcome;
    }
    const parent = yield* threads.getThreadShell(parentThreadId);
    const parentLinks = parent === null ? [] : threadPullRequestsOf(parent);
    const toWatch = childLinksToWatch({
      childThreadId: child.id,
      childLinks,
      parentLinks,
      handled: isHandled,
      nowMs,
    });
    // On the parent's list already: its own watch or unwatch wins, now and on later changes.
    for (const link of childLinks) {
      if (
        CHILD_LINK_SOURCES.has(link.source) &&
        parentLinks.some((own) => threadPullRequestKeysEqual(own, link))
      ) {
        handled.set(handledKey(child.id, link), nowMs);
      }
    }
    const links: Array<{ readonly link: PullRequestKey; readonly outcome: LinkOutcome }> = [];
    for (const link of toWatch) {
      const key = handledKey(child.id, link);
      // Before the call: a second list change meanwhile must not start a second watch.
      handled.set(key, nowMs);
      const outcome: LinkOutcome = yield* watches
        .setWatching({
          threadId: parentThreadId,
          target: { host: link.host, repository: link.repository, number: link.number },
          watching: true,
        })
        .pipe(
          Effect.map((result): LinkOutcome =>
            result.state === undefined
              ? { type: "watching" }
              : { type: "ended", state: result.state },
          ),
          Effect.catchTags({
            PullRequestWatchFromSubagentError: () =>
              Effect.succeed<LinkOutcome>({ type: "refused", reason: "parent is a sub-agent" }),
            PullRequestWatchThreadNotFoundError: () =>
              Effect.succeed<LinkOutcome>({ type: "refused", reason: "parent is gone" }),
          }),
          Effect.catchCause((cause) =>
            Effect.logWarning("child pull request watch: the parent's watch failed", {
              childThreadId: child.id,
              parentThreadId,
              pullRequest: link.url,
              cause,
            }).pipe(Effect.as<LinkOutcome>({ type: "failed" })),
          ),
        );
      if (outcome.type === "failed") handled.delete(key);
      else {
        yield* Effect.logInfo("child pull request watch: parent watches its child's PR", {
          childThreadId: child.id,
          parentThreadId,
          pullRequest: link.url,
          outcome: outcome.type,
        });
      }
      links.push({
        link: { host: link.host, repository: link.repository, number: link.number },
        outcome,
      });
    }
    return { type: "acted", parentThreadId, links } satisfies ReactOutcome;
  });

  const onEvent = (event: OrchestrationV2DomainEvent) =>
    event.type === "thread.pull-request-synced"
      ? react(event.payload).pipe(
          Effect.asVoid,
          Effect.catchCause((cause) =>
            Effect.logWarning("child pull request watch: check failed", {
              threadId: event.threadId,
              cause,
            }),
          ),
        )
      : Effect.void;

  const start = Effect.fn("ChildPullRequestWatch.start")(function* () {
    yield* forkParked(Stream.runForEach(threads.streamDomainEvents, onEvent));
  });

  return { react, start, handled };
});

/**
 * Started with the routes (`ForkLayers.layerRoutes`), where upstream's pull request service is
 * shared, so the parent's watch reads through the same caches as `watch_pull_request`.
 */
export const layer = Layer.effectDiscard(
  make().pipe(Effect.flatMap((service) => service.start())),
).pipe(Layer.provide(PullRequestWatchService.layer));
