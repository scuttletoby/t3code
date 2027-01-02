/**
 * Fork (issue 851): a pull request a delegated child links is watched for its parent, once per
 * child and PR, through upstream's own watch service. The parent's own list wins; a person's link,
 * a stack link, a stale link, a provider's own subagent and a top-level thread start nothing.
 */
import * as NodePath from "@effect/platform-node/NodePath";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import {
  DEFAULT_SERVER_SETTINGS,
  type OrchestrationV2DomainEvent,
  type OrchestrationV2Subagent,
  type OrchestrationV2ThreadShell,
  ThreadId,
  type ThreadPullRequestLink,
} from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { SpawnExecutableResolution } from "@t3tools/shared/shell";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Path from "effect/Path";
import type { PlatformError } from "effect/PlatformError";
import * as Queue from "effect/Queue";
import * as Stream from "effect/Stream";
import type * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";
import { TestClock } from "effect/testing";

import * as ServerConfig from "../config.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PullRequestWatchService from "../pullRequest/PullRequestWatchService.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as HeadLedger from "./budgets/headLedger.ts";
import { detectLoop } from "./budgets/loopDetector.ts";
import * as CheckoutCleanup from "./checkoutCleanup.ts";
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

  it.effect("does nothing while the setting is off, and watches by default when unnamed", () =>
    Effect.gen(function* () {
      const offWorld = makeWorld(false);
      const offWatcher = yield* service(offWorld);
      expect(yield* offWatcher.react(childThread([link(7)]))).toEqual({ type: "off" });
      expect(offWorld.calls).toEqual([]);

      const defaultWorld = makeWorld(undefined);
      const defaultWatcher = yield* service(defaultWorld);
      expect(yield* defaultWatcher.react(childThread([link(7)]))).toEqual({
        type: "acted",
        parentThreadId: PARENT,
        links: [
          {
            link: { host: "github.com", repository: "example/project", number: 7 },
            outcome: { type: "watching" },
          },
        ],
      });
      expect(defaultWorld.calls).toEqual([watchedFor(PARENT, 7)]);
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

/** The cleanup layer on `events`, with the setting read from `command` each time. */
const checkoutCleanup = (
  events: Queue.Dequeue<OrchestrationV2DomainEvent>,
  command: () => ReadonlyArray<string>,
) =>
  CheckoutCleanup.layer.pipe(
    Layer.provide(
      Layer.mergeAll(
        Layer.mock(ServerSettingsService)({
          getSettings: Effect.sync(() => ({
            ...DEFAULT_SERVER_SETTINGS,
            checkoutCleanupCommand: command(),
          })),
        }),
        Layer.mock(ThreadManagement.ThreadManagementService)({
          getThreadShell: () =>
            Effect.succeed({
              delegatedFrom: { threadId: CHILD },
            } as OrchestrationV2ThreadShell),
          streamReactorEvents: (channel) => {
            expect(channel).toBe("lifecycle");
            return Stream.fromQueue(events);
          },
        }),
      ),
    ),
  );

it.effect("batches checkout events off the lifecycle stream and bounds a stuck command", () => {
  const calls: Array<ChildProcess.StandardCommand> = [];
  const warnings: Array<string> = [];
  const logger = Logger.make(({ logLevel, message }) => {
    if (logLevel === "Warn") warnings.push(JSON.stringify(message));
  });
  return Effect.gen(function* () {
    const events = yield* Queue.unbounded<OrchestrationV2DomainEvent>();
    const { stateDir } = yield* ServerConfig.ServerConfig;
    let command: ReadonlyArray<string> = [];
    yield* Layer.build(
      checkoutCleanup(events, () => command).pipe(
        Layer.provide(
          Layer.mergeAll(
            Path.layer,
            Layer.mock(ChildProcessSpawner.ChildProcessSpawner)({
              exitCode: (command) =>
                Effect.gen(function* () {
                  if (command._tag !== "StandardCommand")
                    return yield* Effect.die("unexpected pipe");
                  calls.push(command);
                  if (calls.length === 1) return yield* Effect.never;
                  return ChildProcessSpawner.ExitCode(1);
                }),
            }),
          ),
        ),
      ),
    );
    const send = (type: OrchestrationV2DomainEvent["type"], payload: object) =>
      Queue.offer(events, { type, threadId: PARENT, payload } as OrchestrationV2DomainEvent);
    const pr = (state: "merged" | "closed" | "open") =>
      link(7, {
        snapshot: {
          state,
          headBranch: "topic/$x",
          baseBranch: "main",
          title: "Test",
          syncedAt: T0,
          updatedAt: T0,
          isDraft: false,
        },
      });
    yield* send("thread.pull-request-link-updated", pr("open"));
    yield* send("thread.archived", { worktreePath: "/trees/while-off" });
    yield* TestClock.adjust("1 second");
    command = ["/bin/fixture", "--dry-run"]; // set while the server runs
    yield* send("thread.settled", { worktreePath: "/trees/with spaces" });
    yield* send("thread.archived", { worktreePath: "/trees/with spaces" });
    yield* send("subagent.updated", delegatedTask());
    yield* TestClock.adjust("1 second");
    expect(calls).toMatchObject([
      {
        command: "/bin/fixture",
        args: [
          "--dry-run",
          "event",
          `--thread=${PARENT}`,
          "--path=/trees/with spaces",
          `--thread=${CHILD}`,
        ],
        options: { shell: false, cwd: stateDir },
      },
    ]);

    yield* send("thread.pull-request-link-updated", pr("merged"));
    yield* send("subagent.updated", delegatedTask());
    yield* TestClock.adjust("1 minute");
    expect(calls).toHaveLength(1);
    yield* TestClock.adjust("241 seconds");
    expect(calls.map((call) => call.args).slice(1)).toEqual([
      ["--dry-run", "event", "--branch=topic/$x"],
    ]);
    yield* send("thread.pull-request-synced", childThread([pr("merged")]));
    yield* TestClock.adjust("1 second");
    expect(calls).toHaveLength(2);
    yield* send("thread.pull-request-synced", childThread([pr("open")]));
    yield* send("thread.pull-request-synced", childThread([pr("closed")]));
    yield* TestClock.adjust("1 second");
    expect(calls).toHaveLength(3);
    yield* send("run.updated", { id: "remote-run", status: "completed" });
    yield* send("run.updated", { id: "remote-run", status: "completed" });
    yield* TestClock.adjust("1 second");
    expect(calls[3]?.args).toEqual(["--dry-run", "event", `--thread=${PARENT}`]);
    expect(warnings).toHaveLength(1);
    expect(warnings[0]).toContain("checkout-cleanup");

    command = []; // off again, then a program without its full path: nothing runs
    yield* send("thread.archived", { worktreePath: "/trees/off-again" });
    yield* TestClock.adjust("1 second");
    command = ["fixture"];
    yield* send("thread.archived", { worktreePath: "/trees/relative" });
    yield* TestClock.adjust("1 second");
    expect(calls).toHaveLength(4);
    expect(warnings).toHaveLength(2);
    expect(warnings[1]).toContain("full path");
  }).pipe(
    Effect.scoped,
    // Windows looks the program up on disk, which the test clock does not wait for.
    Effect.provideService(SpawnExecutableResolution, (command) => command),
    Effect.provide(
      Layer.merge(
        ServerConfig.layerTest(process.cwd(), { prefix: "checkout-events-" }).pipe(
          Layer.provide(NodeServices.layer),
        ),
        Logger.layer([logger], { mergeWithExisting: false }),
      ),
    ),
  );
});

it.effect("refuses a cleanup command that Windows would run through a shell, and says so", () => {
  const warnings: Array<string> = [];
  const warned = Deferred.makeUnsafe<void>();
  const logger = Logger.make(({ message }) => {
    warnings.push(JSON.stringify(message));
    Deferred.doneUnsafe(warned, Effect.void);
  });
  return Effect.gen(function* () {
    const events = yield* Queue.unbounded<OrchestrationV2DomainEvent>();
    yield* Layer.build(
      checkoutCleanup(events, () => ["C:\\tools\\cleanup.cmd"]).pipe(
        Layer.provide(
          Layer.mergeAll(
            NodePath.layerWin32,
            Layer.mock(ChildProcessSpawner.ChildProcessSpawner)({
              exitCode: () => Effect.die("it ran"),
            }),
          ),
        ),
      ),
    );
    yield* Queue.offer(events, {
      type: "thread.archived",
      threadId: PARENT,
      payload: {},
    } as OrchestrationV2DomainEvent);
    yield* TestClock.adjust("1 second");
    // A .cmd launcher is read from disk first, which the test clock does not wait for.
    yield* Deferred.await(warned);
    expect(warnings).toHaveLength(1);
    expect(warnings[0]).toContain("through a shell");
  }).pipe(
    Effect.scoped,
    Effect.provideService(HostProcess.Platform, "win32"),
    Effect.provideService(SpawnExecutableResolution, (command) => command),
    Effect.provide(
      Layer.merge(
        ServerConfig.layerTest(process.cwd(), { prefix: "checkout-events-" }).pipe(
          Layer.provide(NodeServices.layer),
        ),
        Logger.layer([logger], { mergeWithExisting: false }),
      ),
    ),
  );
});

// Runs on each machine the suite runs on: Windows joins the arguments to one line and splits it again.
it.live("starts the cleanup command as a real process with every argument whole", () =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const dir = path.join(yield* fs.makeTempDirectoryScoped(), "a folder");
    yield* fs.makeDirectory(dir);
    const script = path.join(dir, "cleanup.cjs");
    const seen = path.join(dir, "seen.json");
    yield* fs.writeFileString(
      script,
      `const fs = require("node:fs"); const [out, ...rest] = process.argv.slice(2);
fs.writeFileSync(out, JSON.stringify(rest));`,
    );
    const odd = ["two words", 'a "quoted" word', "C:\\trees here\\", "%PATH% & more", "é"];
    const events = yield* Queue.unbounded<OrchestrationV2DomainEvent>();
    const spawner = yield* ChildProcessSpawner.ChildProcessSpawner;
    const ended = yield* Deferred.make<number, PlatformError>();
    yield* Layer.build(
      checkoutCleanup(events, () => [process.execPath, script, seen, ...odd]).pipe(
        Layer.provide(
          Layer.succeed(ChildProcessSpawner.ChildProcessSpawner, {
            ...spawner,
            exitCode: (child) =>
              spawner.exitCode(child).pipe(Effect.onExit((exit) => Deferred.done(ended, exit))),
          }),
        ),
      ),
    );
    yield* Queue.offer(events, {
      type: "thread.archived",
      threadId: PARENT,
      payload: { worktreePath: "C:\\work trees\\one" },
    } as OrchestrationV2DomainEvent);
    expect(yield* Deferred.await(ended)).toBe(0);
    expect(JSON.parse(yield* fs.readFileString(seen))).toEqual([
      ...odd,
      "event",
      `--thread=${PARENT}`,
      "--path=C:\\work trees\\one",
    ]);
  }).pipe(
    Effect.scoped,
    Effect.provide(
      ServerConfig.layerTest(process.cwd(), { prefix: "checkout-events-" }).pipe(
        Layer.provideMerge(NodeServices.layer),
      ),
    ),
  ),
);
