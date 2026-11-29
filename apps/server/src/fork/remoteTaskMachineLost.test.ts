/**
 * Fork: a parent here hears once when the linked machine that runs its delegated task stops
 * answering, and once when it answers again (fork/remoteTaskMachineLost.ts). A fake engine keeps
 * the parent's tasks and the command receipts (an accepted command id changes nothing again), so a
 * later tick and a restart are read against the same state. Time is the test clock.
 */
import { assert, describe, it } from "@effect/vitest";
import {
  type CommandId,
  type EnvironmentId,
  NodeId,
  type OrchestrationV2ServerCommand,
  PeerLinkError,
  ProviderInstanceId,
  ThreadId,
} from "@t3tools/contracts";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as TestClock from "effect/testing/TestClock";

import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as MachineLost from "./remoteTaskMachineLost.ts";

const parentThreadId = ThreadId.make("thread:machine-lost-parent");
const taskId = NodeId.make("node:machine-lost-task");
const secondTaskId = NodeId.make("node:machine-lost-task-2");
const box = "environment:machine-lost-box" as EnvironmentId;
const childThread = ThreadId.make("thread:machine-lost-child");

type Command = OrchestrationV2ServerCommand;
type MessageDispatch = Extract<Command, { type: "message.dispatch" }>;

const makeWorld = (options: { readonly secondTask?: boolean } = {}) => {
  const world = {
    there: "answers" as MachineLost.Probe,
    probes: 0,
    archived: false,
    task: {
      id: taskId,
      threadId: parentThreadId,
      runId: null,
      origin: "app_owned",
      childThreadId: null,
      remoteChild: { environmentId: box, threadId: childThread, label: "box" },
      providerInstanceId: ProviderInstanceId.make("codex"),
      prompt: "Ship it on the box.",
      title: "Ship",
      completionWake: "always",
      status: "running",
      result: null as string | null,
    },
    receipts: new Map<CommandId, Command>(),
    /** Every command id sent, accepted again or not. */
    sent: [] as Array<CommandId>,
  };
  const tasks = () => [
    { ...world.task },
    ...(options.secondTask === true
      ? [
          {
            ...world.task,
            id: secondTaskId,
            remoteChild: {
              ...world.task.remoteChild,
              threadId: ThreadId.make("thread:machine-lost-child-2"),
            },
          },
        ]
      : []),
  ];
  const layer = Layer.mergeAll(
    Layer.mock(ProjectionStore.ProjectionStoreV2)({
      getOpenRemoteDelegatedTasks: Effect.sync(() =>
        tasks().map((task) => ({ parentThreadId, taskId: task.id })),
      ),
    }),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      getThreadRecords: () =>
        Effect.sync(
          () =>
            ({
              thread: {
                id: parentThreadId,
                archivedAt: world.archived ? "2026-11-29T00:00:00.000Z" : null,
                deletedAt: null,
                modelSelection: { instanceId: ProviderInstanceId.make("codex"), model: "gpt-5.4" },
              },
              subagents: tasks(),
            }) as never,
        ),
      dispatch: ((command: Command) =>
        Effect.sync(() => {
          world.sent.push(command.commandId);
          if (!world.receipts.has(command.commandId))
            world.receipts.set(command.commandId, command);
          return { sequence: 1 };
        })) as never,
    }),
    Layer.mock(CommandReceiptStore.CommandReceiptStoreV2)({
      getByCommandId: (commandId) =>
        Effect.succeed(
          world.receipts.has(commandId)
            ? Option.some({ status: "accepted" } as never)
            : Option.none(),
        ),
    }),
  );
  const probe: MachineLost.ProbeMachine = () =>
    Effect.sync(() => {
      world.probes += 1;
      return world.there;
    });
  /** A start of the server: a new watcher on the same parent and receipts. */
  const start = MachineLost.make(probe, {
    interval: Duration.minutes(1),
    lostAfter: MachineLost.LOST_AFTER,
  }).pipe(Effect.provide(layer));
  const notices = () =>
    [...world.receipts.values()].filter(
      (command): command is MessageDispatch => command.type === "message.dispatch",
    );
  return { world, start, notices };
};

const minutes = (n: number) => TestClock.adjust(Duration.minutes(n));

describe("a parent whose task runs on a linked machine that stops answering", () => {
  it.effect("hears nothing before 10 minutes, then one notice, however often it is probed", () =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      const watcher = yield* start;
      yield* watcher.tick;
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(9);
      yield* watcher.tick;
      assert.deepStrictEqual(notices(), []);
      yield* minutes(1);
      yield* watcher.tick;
      yield* minutes(5);
      yield* watcher.tick;
      yield* watcher.tick;
      const [lost, ...more] = notices();
      assert.deepStrictEqual(more, []);
      assert.strictEqual(
        lost?.commandId,
        `server:remote-task-machine-lost:${parentThreadId}:${taskId}`,
      );
      assert.deepStrictEqual(lost?.dispatchMode, { type: "queue_after_active" });
      assert.deepStrictEqual(lost?.notification?.source, {
        kind: "delegated_task",
        taskIds: [taskId],
      });
      assert.include(lost?.text, "box, which has not answered for 10 minutes");
      assert.include(lost?.text, `Its thread there is ${childThread} (environmentId ${box})`);
      assert.include(lost?.text, "do not run it again by itself");
      // Sent once, not resent on each tick for the engine to drop.
      assert.deepStrictEqual(world.sent, [lost?.commandId]);
    }),
  );

  it.effect("an answer in between starts the 10 minutes again", () =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      const watcher = yield* start;
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(8);
      world.there = "answers";
      yield* watcher.tick;
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(8);
      yield* watcher.tick;
      assert.deepStrictEqual(notices(), []);
    }),
  );

  it.effect("hears once when the machine answers again, and only after a lost notice", () =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      const watcher = yield* start;
      // Answering all along is no news.
      yield* watcher.tick;
      yield* watcher.tick;
      assert.deepStrictEqual(notices(), []);
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(10);
      yield* watcher.tick;
      world.there = "answers";
      yield* watcher.tick;
      yield* watcher.tick;
      const [lost, back, ...more] = notices();
      assert.deepStrictEqual(more, []);
      assert.include(lost?.commandId, "remote-task-machine-lost:");
      assert.strictEqual(
        back?.commandId,
        `server:remote-task-machine-back:${parentThreadId}:${taskId}`,
      );
      assert.include(back?.text, "box answers again");
      // Lost again later: each kind is told once per task.
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(10);
      yield* watcher.tick;
      assert.strictEqual(notices().length, 2);
    }),
  );

  it.effect("a restart sends no second lost notice, and the back notice still once", () =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      world.there = "silent";
      const first = yield* start;
      yield* first.tick;
      yield* minutes(10);
      yield* first.tick;
      assert.strictEqual(notices().length, 1);
      // The server stops and starts: its new watcher counts the silence from its own first probe.
      const second = yield* start;
      yield* second.tick;
      yield* minutes(10);
      yield* second.tick;
      assert.strictEqual(notices().length, 1);
      // Its receipt is read: nothing is sent for the engine to drop.
      assert.strictEqual(world.sent.length, 1);
      world.there = "answers";
      yield* second.tick;
      yield* (yield* start).tick;
      assert.include(notices()[1]?.text, "box answers again");
      assert.strictEqual(notices().length, 2);
    }),
  );

  it.effect("two tasks on one machine: one probe a tick, a notice for each", () =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld({ secondTask: true });
      const watcher = yield* start;
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(10);
      yield* watcher.tick;
      assert.strictEqual(world.probes, 2);
      assert.deepStrictEqual(
        notices().map((notice) => notice.commandId),
        [
          `server:remote-task-machine-lost:${parentThreadId}:${taskId}`,
          `server:remote-task-machine-lost:${parentThreadId}:${secondTaskId}`,
        ],
      );
    }),
  );

  it.effect("a link that cannot be used is no outage: it never counts as silent", () =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      const watcher = yield* start;
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(5);
      world.there = "unjudged";
      yield* watcher.tick;
      yield* minutes(20);
      yield* watcher.tick;
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(5);
      yield* watcher.tick;
      assert.deepStrictEqual(notices(), []);
    }),
  );

  it.effect.each([
    {
      what: "its task ended",
      end: (world: ReturnType<typeof makeWorld>["world"]) => {
        world.task.status = "completed";
        world.task.result = "done";
      },
    },
    {
      what: "its parent was archived",
      end: (world: ReturnType<typeof makeWorld>["world"]) => {
        world.archived = true;
      },
    },
  ])("hears nothing once $what", ({ end }) =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      const watcher = yield* start;
      world.there = "silent";
      yield* watcher.tick;
      end(world);
      yield* minutes(10);
      yield* watcher.tick;
      assert.deepStrictEqual(notices(), []);
      assert.strictEqual(world.probes, 1);
    }),
  );
});

describe("the probe of a linked machine", () => {
  const probeWith = (resolve: Effect.Effect<never, PeerLinkError>) =>
    MachineLost.makeProbe({ resolve: () => resolve })(box);

  it.effect("an address that answers: answers", () =>
    Effect.gen(function* () {
      const probed = yield* MachineLost.makeProbe({
        resolve: () => Effect.succeed({} as never),
      })(box);
      assert.strictEqual(probed, "answers");
    }),
  );

  it.effect("no address answers: silent", () =>
    Effect.gen(function* () {
      const probed = yield* probeWith(
        Effect.fail(new PeerLinkError({ reason: "unreachable", message: "no answer" })),
      );
      assert.strictEqual(probed, "silent");
    }),
  );

  it.effect.each([{ reason: "expired" as const }, { reason: "unknown_link" as const }])(
    "a link that cannot be used ($reason): unjudged",
    ({ reason }) =>
      Effect.gen(function* () {
        const probed = yield* probeWith(Effect.fail(new PeerLinkError({ reason, message: "x" })));
        assert.strictEqual(probed, "unjudged");
      }),
  );

  it.effect("a probe that breaks: unjudged", () =>
    Effect.gen(function* () {
      const probed = yield* MachineLost.makeProbe({ resolve: () => Effect.die("boom") })(box);
      assert.strictEqual(probed, "unjudged");
    }),
  );
});
