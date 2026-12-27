/**
 * Fork (issue 851): a pull request a delegated child links is watched for its parent, once per
 * child and PR, through upstream's own watch service. The parent's own list wins; a person's link,
 * a stack link, a stale link, a provider's own subagent and a top-level thread start nothing.
 */
import { describe, expect, it } from "@effect/vitest";
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  type OrchestrationV2DomainEvent,
  type OrchestrationV2Subagent,
  type OrchestrationV2ThreadShell,
} from "@t3tools/contracts/orchestrationV2";
import { type ThreadPullRequestLink } from "@t3tools/contracts/threadPullRequest";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PullRequestWatchService from "../pullRequest/PullRequestWatchService.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as HeadLedger from "./budgets/headLedger.ts";
import { detectLoop } from "./budgets/loopDetector.ts";
import * as ChildPullRequestWatch from "./childPullRequestWatch.ts";
import { delegatedTask, PARENT } from "./delegatedResults/delegatedResults.testkit.ts";

const CHILD = ThreadId.make("child-task-1");
const T0 = "1970-01-01T00:00:00.000Z";

const link = (
  number: number,
  overrides: Partial<ThreadPullRequestLink> = {},
): ThreadPullRequestLink => ({
  host: "github.com",
  repository: "example/project",
  number,
  url: `https://github.com/example/project/pull/${number}`,
  source: "agent",
  linkedAt: T0,
  snapshot: null,
  stack: null,
  ...overrides,
});

/** The child as a `thread.pull-request-synced` event carries it. */
const childThread = (
  pullRequests: ReadonlyArray<ThreadPullRequestLink>,
  lineage: object = {
    rootThreadId: PARENT,
    parentThreadId: PARENT,
    relationshipToParent: "subagent",
  },
) => ({ id: CHILD, lineage, pullRequests }) as never;

type SetWatchingInput = Parameters<
  PullRequestWatchService.PullRequestWatchService["Service"]["setWatching"]
>[0];

const makeWorld = (childPullRequestWatch: boolean | undefined) => {
  const tasks: Array<OrchestrationV2Subagent> = [delegatedTask()];
  const parentLinks: Array<ThreadPullRequestLink> = [];
  const calls: Array<SetWatchingInput> = [];
  const state = {
    /** What the next setWatching does. */
    next: "watch" as "watch" | "merged" | "subagent" | "gone" | "fail",
  };
  const layer = (events: Stream.Stream<OrchestrationV2DomainEvent>) =>
    Layer.mergeAll(
      ServerSettingsService.layerTest(
        childPullRequestWatch === undefined ? {} : { childPullRequestWatch },
      ),
      HeadLedger.layerMemory,
      Layer.mock(ThreadManagement.ThreadManagementService)({
        streamDomainEvents: events,
        getThreadShell: (threadId) =>
          Effect.succeed(
            threadId === PARENT
              ? ({ id: PARENT, pullRequests: parentLinks } as unknown as OrchestrationV2ThreadShell)
              : null,
          ),
        getThreadRecords: ((threadId: ThreadId) =>
          Effect.succeed({
            thread: {},
            subagents: threadId === PARENT ? tasks : [],
          })) as never,
      }),
      Layer.mock(PullRequestWatchService.PullRequestWatchService)({
        setWatching: (input) =>
          Effect.gen(function* () {
            calls.push(input);
            const resolved = {
              host: "github.com",
              repository: "example/project",
              number: input.target.number!,
              url: `https://github.com/example/project/pull/${input.target.number}`,
              watching: true,
              wasWatching: false,
            } as never as { readonly watching: boolean };
            switch (state.next) {
              case "watch":
                return resolved as never;
              case "merged":
                return { ...resolved, watching: false, state: "merged" } as never;
              case "subagent":
                return yield* new PullRequestWatchService.PullRequestWatchFromSubagentError();
              case "gone":
                return yield* new PullRequestWatchService.PullRequestWatchThreadNotFoundError({
                  threadId: input.threadId,
                });
              case "fail":
                return yield* new PullRequestWatchService.PullRequestWatchFailedError({
                  cause: "host down",
                });
            }
          }),
      }),
    );
  return { tasks, parentLinks, calls, state, layer };
};

type World = ReturnType<typeof makeWorld>;

const service = (world: World, events: Stream.Stream<OrchestrationV2DomainEvent> = Stream.empty) =>
  ChildPullRequestWatch.make().pipe(Effect.provide(world.layer(events)));

const watchedFor = (parent: ThreadId, number: number) => ({
  threadId: parent,
  target: { host: "github.com", repository: "example/project", number },
  watching: true,
});

describe("ChildPullRequestWatch.react", () => {
  it.effect("watches a PR the child linked for its parent, once", () =>
    Effect.gen(function* () {
      const world = makeWorld(true);
      const watcher = yield* service(world);
      const outcome = yield* watcher.react(childThread([link(7)]));
      expect(outcome).toEqual({
        type: "acted",
        parentThreadId: PARENT,
        links: [
          {
            link: { host: "github.com", repository: "example/project", number: 7 },
            outcome: { type: "watching" },
          },
        ],
      });
      expect(world.calls).toEqual([watchedFor(PARENT, 7)]);
      // The child's next list changes (syncs, a second link) do not watch PR 7 again.
      yield* watcher.react(childThread([link(7)]));
      yield* watcher.react(childThread([link(7), link(8, { source: "created" })]));
      expect(world.calls).toEqual([watchedFor(PARENT, 7), watchedFor(PARENT, 8)]);
    }).pipe(Effect.scoped),
  );

  it.effect("does nothing while the setting is off (a machine that never names it)", () =>
    Effect.gen(function* () {
      for (const setting of [undefined, false]) {
        const world = makeWorld(setting);
        const watcher = yield* service(world);
        expect(yield* watcher.react(childThread([link(7)]))).toEqual({ type: "off" });
        expect(world.calls).toEqual([]);
      }
    }).pipe(Effect.scoped),
  );

  it.effect("leaves a person's link, a stack link and a stale link alone", () =>
    Effect.gen(function* () {
      const world = makeWorld(true);
      const watcher = yield* service(world);
      for (const source of ["manual", "stack", "stack-dismissed"] as const) {
        expect(yield* watcher.react(childThread([link(7, { source })]))).toEqual({
          type: "skip",
        });
      }
      yield* TestClock.adjust(ChildPullRequestWatch.CHILD_LINK_FRESH_MS + 1);
      expect(yield* watcher.react(childThread([link(9)]))).toEqual({ type: "skip" });
      expect(world.calls).toEqual([]);
    }).pipe(Effect.scoped),
  );

  it.effect("acts on a link at the freshness bound", () =>
    Effect.gen(function* () {
      const world = makeWorld(true);
      const watcher = yield* service(world);
      yield* TestClock.adjust(ChildPullRequestWatch.CHILD_LINK_FRESH_MS);
      yield* watcher.react(childThread([link(9)]));
      expect(world.calls).toEqual([watchedFor(PARENT, 9)]);
    }).pipe(Effect.scoped),
  );

  it.effect(
    "only a delegate_task child: never a top-level thread or a provider's own subagent",
    () =>
      Effect.gen(function* () {
        const world = makeWorld(true);
        const watcher = yield* service(world);
        const topLevel = { rootThreadId: CHILD, parentThreadId: null, relationshipToParent: null };
        expect(yield* watcher.react(childThread([link(7)], topLevel))).toEqual({ type: "skip" });
        const sideFork = {
          rootThreadId: PARENT,
          parentThreadId: PARENT,
          relationshipToParent: "fork",
        };
        expect(yield* watcher.react(childThread([link(7)], sideFork))).toEqual({ type: "skip" });
        // A provider's own subagent: the parent has no app-owned task for this child.
        world.tasks.splice(0, 1, delegatedTask({ origin: "provider" as never }));
        expect(yield* watcher.react(childThread([link(7)]))).toEqual({ type: "skip" });
        expect(world.calls).toEqual([]);
      }).pipe(Effect.scoped),
  );

  it.effect(
    "the parent's own list wins: a PR it has (watched or not) is left alone, later too",
    () =>
      Effect.gen(function* () {
        const world = makeWorld(true);
        const watcher = yield* service(world);
        // The parent unwatched PR 7 (the link stays on its list).
        world.parentLinks.push(link(7, { source: "manual" }));
        const outcome = yield* watcher.react(childThread([link(7)]));
        expect(outcome).toEqual({ type: "acted", parentThreadId: PARENT, links: [] });
        // The parent then unlinks it: the child's next sync still starts no watch.
        world.parentLinks.length = 0;
        yield* watcher.react(childThread([link(7)]));
        expect(world.calls).toEqual([]);
      }).pipe(Effect.scoped),
  );

  it.effect("an ended PR or a parent that cannot watch is not tried again", () =>
    Effect.gen(function* () {
      const cases = [
        ["merged", { type: "ended", state: "merged" }],
        ["subagent", { type: "refused", reason: "parent is a sub-agent" }],
        ["gone", { type: "refused", reason: "parent is gone" }],
      ] as const;
      for (const [next, expected] of cases) {
        const world = makeWorld(true);
        world.state.next = next;
        const watcher = yield* service(world);
        const outcome = yield* watcher.react(childThread([link(7)]));
        expect(outcome.type === "acted" && outcome.links[0]?.outcome).toEqual(expected);
        yield* watcher.react(childThread([link(7)]));
        expect(world.calls).toHaveLength(1);
      }
    }).pipe(Effect.scoped),
  );

  it.effect("a failed watch is tried again at the child's next list change", () =>
    Effect.gen(function* () {
      const world = makeWorld(true);
      world.state.next = "fail";
      const watcher = yield* service(world);
      const first = yield* watcher.react(childThread([link(7)]));
      expect(first.type === "acted" && first.links[0]?.outcome).toEqual({ type: "failed" });
      world.state.next = "watch";
      const second = yield* watcher.react(childThread([link(7)]));
      expect(second.type === "acted" && second.links[0]?.outcome).toEqual({ type: "watching" });
      yield* watcher.react(childThread([link(7)]));
      expect(world.calls).toEqual([watchedFor(PARENT, 7), watchedFor(PARENT, 7)]);
    }).pipe(Effect.scoped),
  );

  it.effect("reacts to the child's thread.pull-request-synced event, and to no other", () =>
    Effect.gen(function* () {
      const world = makeWorld(true);
      const events = Stream.make(
        {
          type: "thread.pull-request-link-updated",
          threadId: CHILD,
          payload: link(6),
        } as unknown as OrchestrationV2DomainEvent,
        {
          type: "thread.pull-request-synced",
          threadId: CHILD,
          payload: childThread([link(7)]),
        } as unknown as OrchestrationV2DomainEvent,
      );
      const watcher = yield* service(world, events);
      yield* watcher.start();
      yield* Effect.repeat(Effect.yieldNow, { times: 20 });
      expect(world.calls).toEqual([watchedFor(PARENT, 7)]);
    }).pipe(Effect.scoped),
  );

  it.effect(
    "a watched PR red on the same check on 3 pushed heads: 3 heads in the ledger, and a loop",
    () =>
      Effect.gen(function* () {
        // The parent's watch as each read leaves it; the setting is off (its default).
        const watched = (headSha: string, overrides: object = {}) => ({
          type: "thread.pull-request-synced",
          threadId: PARENT,
          payload: {
            id: PARENT,
            lineage: { rootThreadId: PARENT, parentThreadId: null, relationshipToParent: null },
            pullRequests: [
              link(7, {
                source: "manual",
                watch: {
                  startedAt: T0,
                  headSha,
                  failedChecks: ["CI / test"],
                  passed: false,
                  passedChecks: [],
                  remarksThrough: T0,
                  remarkIds: [],
                  conflicting: false,
                  wakes: 0,
                  checksPending: false,
                  ...overrides,
                },
              }),
            ],
          },
        });
        const heads = ["a", "b", "c"].map((letter) => letter.repeat(40));
        const events = Stream.fromIterable(
          [
            watched(heads[0]!),
            // A head still running is not judged yet.
            watched(heads[1]!, { failedChecks: [], checksPending: true }),
            watched(heads[1]!),
            // A sync of the same read adds nothing.
            watched(heads[1]!),
            watched(heads[2]!),
          ].map((event) => event as unknown as OrchestrationV2DomainEvent),
        );
        const world = makeWorld(undefined);
        yield* Effect.gen(function* () {
          const watcher = yield* ChildPullRequestWatch.make();
          yield* watcher.start();
          yield* Effect.repeat(Effect.yieldNow, { times: 20 });
          const ledger = yield* HeadLedger.HeadLedger;
          const pushes = yield* ledger.pushes(link(7));
          expect(pushes).toEqual(
            heads.map((head) => ({ head, result: "red", failures: ["CI / test"] })),
          );
          expect(detectLoop({ task: "example/project#7", heads: pushes })).toMatchObject({
            kind: "stop",
            reason: "sameFailure",
            failures: ["CI / test"],
          });
        }).pipe(Effect.provide(world.layer(events)));
        expect(world.calls).toEqual([]);
      }).pipe(Effect.scoped),
  );
});
