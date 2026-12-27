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
  ProjectId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ServerCommand } from "@t3tools/contracts/orchestrationV2";
import { PeerLinkError } from "@t3tools/contracts/peerLink";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as TestClock from "effect/testing/TestClock";

import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import {
  OrchestratorCommandPreviouslyRejectedError,
  OrchestratorDispatchError,
} from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as GitVcsDriver from "../vcs/GitVcsDriver.ts";
import * as MachineLost from "./remoteTaskMachineLost.ts";
import { slotGateOver, slotWorld } from "./slotWorld.testkit.ts";

const parentThreadId = ThreadId.make("thread:machine-lost-parent");
const taskId = NodeId.make("node:machine-lost-task");
const secondTaskId = NodeId.make("node:machine-lost-task-2");
const box = "environment:machine-lost-box" as EnvironmentId;
const childThread = ThreadId.make("thread:machine-lost-child");

type Command = OrchestrationV2ServerCommand;
type MessageDispatch = Extract<Command, { type: "message.dispatch" }>;

const makeWorld = (
  options: {
    readonly secondTask?: boolean;
    /** The server's agent slot gate; without one the host runs none. */
    readonly gate?: SlotGate.SlotGate["Service"];
  } = {},
) => {
  const world = {
    there: "answers" as MachineLost.Probe,
    probes: 0,
    /** The branch the task's thread there shows; `undefined`: it cannot be read. */
    branch: undefined as string | null | undefined,
    /** What the parent's checkout's remote says of a branch; every lookup is kept. */
    onRemote: { kind: "unread", why: "not set" } as MachineLost.OnRemote,
    lookups: [] as Array<string>,
    archived: false,
    /** The parent cannot be read now. */
    parentUnread: false,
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
    /** The engine refuses new notices (the parent was archived in between, say). */
    rejecting: false,
    /** Command ids the engine rejected: refused again for good, as the real engine does. */
    rejected: new Set<CommandId>(),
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
        Effect.sync(() => {
          if (world.parentUnread) throw new Error("parent not read");
          return {
            thread: {
              id: parentThreadId,
              archivedAt: world.archived ? "2026-11-29T00:00:00.000Z" : null,
              deletedAt: null,
              modelSelection: { instanceId: ProviderInstanceId.make("codex"), model: "gpt-5.4" },
            },
            subagents: tasks(),
          } as never;
        }),
      dispatch: ((command: Command) =>
        Effect.suspend(
          (): Effect.Effect<
            { readonly sequence: number },
            OrchestratorCommandPreviouslyRejectedError | OrchestratorDispatchError
          > => {
            world.sent.push(command.commandId);
            if (world.rejected.has(command.commandId)) {
              return Effect.fail(
                new OrchestratorCommandPreviouslyRejectedError({
                  commandId: command.commandId,
                  commandType: command.type,
                  detail: "Thread is archived.",
                }),
              );
            }
            if (!world.receipts.has(command.commandId)) {
              if (world.rejecting) {
                world.rejected.add(command.commandId);
                return Effect.fail(
                  new OrchestratorDispatchError({
                    commandId: command.commandId,
                    commandType: command.type,
                  }),
                );
              }
              world.receipts.set(command.commandId, command);
            }
            return Effect.succeed({ sequence: 1 });
          },
        )) as never,
    }),
    Layer.mock(CommandReceiptStore.CommandReceiptStoreV2)({
      getByCommandId: (commandId) =>
        Effect.succeed(
          world.rejected.has(commandId)
            ? Option.some({ status: "rejected" } as never)
            : world.receipts.has(commandId)
              ? Option.some({ status: "accepted" } as never)
              : Option.none(),
        ),
    }),
    options.gate === undefined ? Layer.empty : Layer.succeed(SlotGate.SlotGate, options.gate),
  );
  const probe: MachineLost.ProbeMachine = () =>
    Effect.sync(() => {
      world.probes += 1;
      return world.there;
    });
  const where: MachineLost.TaskWhere = {
    threadThere: () =>
      Effect.sync(() =>
        world.branch === undefined
          ? undefined
          : { branch: world.branch, repository: "github.com/acme/ship" },
      ),
    onRemote: (_parent, branch) =>
      Effect.sync(() => {
        world.lookups.push(branch);
        return world.onRemote;
      }),
  };
  /** A start of the server: a new watcher on the same parent and receipts. */
  const start = MachineLost.make(
    probe,
    { interval: Duration.minutes(1), lostAfter: MachineLost.LOST_AFTER },
    where,
  ).pipe(Effect.provide(layer));
  const notices = () =>
    [...world.receipts.values()].filter(
      (command): command is MessageDispatch => command.type === "message.dispatch",
    );
  return { world, start, notices };
};

const minutes = (n: number) => TestClock.adjust(Duration.minutes(n));
const seconds = (n: number) => TestClock.adjust(Duration.seconds(n));

const lostId = (episode: number, task: NodeId = taskId) =>
  `server:remote-task-machine-lost:${parentThreadId}:${task}:${episode}`;
const backId = (episode: number) =>
  `server:remote-task-machine-back:${parentThreadId}:${taskId}:${episode}`;

const BUSY = ThreadId.make("thread:machine-lost-busy");
const LATER = ThreadId.make("thread:machine-lost-later");

/** The server's real slot gate, one slot on this machine; `running` is what it counts. */
const oneSlotGate = (running: ReturnType<typeof slotWorld>) =>
  SlotGate.SlotGate.pipe(
    Effect.provide(
      slotGateOver(running, ProviderInstanceId.make("codex")).pipe(
        Layer.provide(
          ServerSettings.layerTest({ agentSlots: { enabled: true, maxPerMachine: 1 } }),
        ),
      ),
    ),
  );

/** A wake-up of another idle thread that asks every 5 s from its own place in line. */
const laterAsks = (gate: SlotGate.SlotGate["Service"]) =>
  gate
    .acquire({
      callerThreadId: LATER,
      targetInstanceId: ProviderInstanceId.make("codex"),
      intoThreadId: LATER,
      keepsHeld: true,
      place: { key: "later" },
    })
    .pipe(Effect.map((outcome) => outcome.type));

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
      assert.strictEqual(lost?.commandId, lostId(1));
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
      assert.strictEqual(back?.commandId, backId(1));
      assert.include(back?.text, "box answers again");
    }),
  );

  it.effect("lost again after a back notice: told again, once per outage", () =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      const watcher = yield* start;
      for (let outage = 1; outage <= 2; outage += 1) {
        world.there = "silent";
        yield* watcher.tick;
        yield* minutes(10);
        yield* watcher.tick;
        yield* minutes(5);
        yield* watcher.tick;
        world.there = "answers";
        yield* watcher.tick;
        yield* watcher.tick;
      }
      assert.deepStrictEqual(
        notices().map((notice) => notice.commandId),
        [lostId(1), backId(1), lostId(2), backId(2)],
      );
      // Each sent once, not resent for the engine to drop.
      assert.deepStrictEqual(world.sent, [lostId(1), backId(1), lostId(2), backId(2)]);
    }),
  );

  it.effect("a restart after a back notice: the next outage is a new one, told once", () =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      const first = yield* start;
      world.there = "silent";
      yield* first.tick;
      yield* minutes(10);
      yield* first.tick;
      world.there = "answers";
      yield* first.tick;
      // Restarted while the machine answers: nothing owed, nothing sent.
      const second = yield* start;
      yield* second.tick;
      assert.strictEqual(world.sent.length, 2);
      world.there = "silent";
      yield* second.tick;
      yield* minutes(10);
      yield* second.tick;
      // Restarted mid-outage, after its lost notice: none again, and its back notice once.
      const third = yield* start;
      yield* third.tick;
      yield* minutes(10);
      yield* third.tick;
      world.there = "answers";
      yield* third.tick;
      assert.deepStrictEqual(
        notices().map((notice) => notice.commandId),
        [lostId(1), backId(1), lostId(2), backId(2)],
      );
      assert.deepStrictEqual(world.sent, [lostId(1), backId(1), lostId(2), backId(2)]);
    }),
  );

  it.effect("two server processes on one engine: one notice of each kind per outage", () =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      const one = yield* start;
      const two = yield* start;
      const both = Effect.andThen(one.tick, two.tick);
      for (let outage = 1; outage <= 2; outage += 1) {
        world.there = "silent";
        yield* both;
        yield* minutes(10);
        yield* both;
        world.there = "answers";
        yield* both;
      }
      assert.deepStrictEqual(
        notices().map((notice) => notice.commandId),
        [lostId(1), backId(1), lostId(2), backId(2)],
      );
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
        [lostId(1), lostId(1, secondTaskId)],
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

const SHA = "0123456789abcdef0123456789abcdef01234567";
const LONG = `work/${"x".repeat(200)}`;

describe("the lost notice names the branch its thread there was last seen on", () => {
  it.effect.each([
    {
      what: "pushed: the remote's commit",
      branch: "work/ship" as string | null | undefined,
      onRemote: { kind: "at", remote: "origin", commitSha: SHA } as MachineLost.OnRemote,
      says: "on branch work/ship (read 1970-01-01T00:01:00.000Z), and origin has work/ship at 0123456789ab: what it pushed is there.",
      lookups: ["work/ship"],
    },
    {
      what: "not on the remote now: never pushed, or merged and deleted",
      branch: "work/ship",
      onRemote: { kind: "absent", remote: "origin" } as MachineLost.OnRemote,
      says: "and origin has no branch work/ship now: it was never pushed under that name, or it was merged and deleted.",
      lookups: ["work/ship"],
    },
    {
      what: "a long name: shown cut, looked up whole",
      branch: LONG,
      onRemote: { kind: "absent", remote: "origin" } as MachineLost.OnRemote,
      says: `on branch ${LONG.slice(0, 120)}… (read 1970-01-01T00:01:00.000Z), and origin has no branch ${LONG.slice(0, 120)}… now`,
      lookups: [LONG],
    },
    {
      what: "one failed read of the parent during the outage: still remembered",
      branch: "work/ship",
      parentUnread: true,
      onRemote: { kind: "at", remote: "origin", commitSha: SHA } as MachineLost.OnRemote,
      says: "on branch work/ship (read 1970-01-01T00:01:00.000Z), and origin has work/ship",
      lookups: ["work/ship"],
    },
    {
      what: "a remote that cannot be read",
      branch: "work/ship",
      onRemote: { kind: "unread", why: "origin could not be read now" } as MachineLost.OnRemote,
      says: "whether it was pushed is not known (origin could not be read now).",
      lookups: ["work/ship"],
    },
    {
      what: "a name that is no plain branch, never looked up",
      branch: "--upload-pack=x",
      onRemote: { kind: "absent", remote: "origin" } as MachineLost.OnRemote,
      says: "on branch --upload-pack=x (read 1970-01-01T00:01:00.000Z); whether it was pushed is not known (the name is not one to look up).",
      lookups: [],
    },
    {
      what: "no branch there",
      branch: null,
      onRemote: { kind: "absent", remote: "origin" } as MachineLost.OnRemote,
      says: "Its thread there showed no branch when last read (1970-01-01T00:01:00.000Z).",
      lookups: [],
    },
    {
      what: "a read that fails: the one seen before",
      first: "work/old",
      branch: undefined,
      onRemote: { kind: "absent", remote: "origin" } as MachineLost.OnRemote,
      says: "on branch work/old (read 1970-01-01T00:00:00.000Z), and origin has no branch work/old",
      lookups: ["work/old"],
    },
    {
      what: "a thread there never read",
      first: undefined,
      branch: undefined,
      onRemote: { kind: "absent", remote: "origin" } as MachineLost.OnRemote,
      says: "Its branch there is not known: its thread there was not read while the machine still answered",
      lookups: [],
    },
  ] as ReadonlyArray<{
    readonly what: string;
    readonly first?: string | undefined;
    readonly branch: string | null | undefined;
    readonly parentUnread?: boolean;
    readonly onRemote: MachineLost.OnRemote;
    readonly says: string;
    readonly lookups: ReadonlyArray<string>;
  }>)("$what", (row) =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      const watcher = yield* start;
      const { branch, onRemote, says, lookups } = row;
      world.branch = "first" in row ? row.first : "main";
      yield* watcher.tick;
      // The last read before the silence wins; a read that fails keeps what was seen before.
      yield* minutes(1);
      world.branch = branch;
      yield* watcher.tick;
      world.onRemote = onRemote;
      world.branch = "read while silent";
      world.there = "silent";
      world.parentUnread = row.parentUnread === true;
      yield* watcher.tick;
      world.parentUnread = false;
      yield* watcher.tick;
      yield* minutes(10);
      yield* watcher.tick;
      const [lost] = notices();
      assert.include(lost?.text, says);
      assert.include(lost?.text, "do not run it again by itself");
      assert.deepStrictEqual(world.lookups, lookups);
    }),
  );

  const identityOf = (canonicalKey: string) => ({
    canonicalKey,
    locator: {
      source: "git-remote" as const,
      remoteName: "origin",
      remoteUrl: `https://${canonicalKey}`,
    },
  });

  it.effect.each([
    {
      what: "the parent's repository: looked up there, with no credential prompt",
      there: "github.com/acme/ship",
      onRemote: { kind: "at", remote: "origin", commitSha: SHA } as MachineLost.OnRemote,
    },
    {
      what: "another repository (target.projectId): not checked",
      there: "github.com/acme/other",
      onRemote: {
        kind: "unread",
        why: "not checked: it ran in another repository than the parent's",
      } as MachineLost.OnRemote,
    },
    {
      what: "a repository not known: not checked",
      there: null,
      onRemote: {
        kind: "unread",
        why: "not checked: the repository it ran in is not known",
      } as MachineLost.OnRemote,
    },
  ])("a task that ran in $what", ({ there, onRemote }) =>
    Effect.gen(function* () {
      const commands: Array<{
        readonly args: ReadonlyArray<string>;
        readonly prompt: string | undefined;
      }> = [];
      const where = yield* MachineLost.makeWhere().pipe(
        Effect.provide(
          Layer.mergeAll(
            Layer.mock(ServerEnvironment.ServerEnvironment)({
              getEnvironmentId: Effect.succeed("environment:here" as EnvironmentId),
            }),
            Layer.mock(PeerForwarding.PeerForwarding)({
              readThread: () =>
                Effect.succeed({
                  thread: { branch: "work/ship", projectId: ProjectId.make("project:there") },
                } as never),
              call: () =>
                Effect.succeed({
                  repositoryIdentity: there === null ? null : identityOf(there),
                } as never),
            }),
            Layer.mock(ThreadManagement.ThreadManagementService)({
              getThreadShell: () => Effect.succeed({ worktreePath: "/parent" } as never),
            }),
            Layer.mock(ProjectService.ProjectService)({}),
            Layer.mock(RepositoryIdentityResolver.RepositoryIdentityResolver)({
              resolve: () => Effect.succeed(identityOf("github.com/acme/ship")),
            }),
            Layer.mock(GitVcsDriver.GitVcsDriver)({
              resolvePrimaryRemoteName: () => Effect.succeed("origin"),
              execute: ({ args, env }) =>
                Effect.sync(() => {
                  commands.push({ args, prompt: env?.GIT_TERMINAL_PROMPT });
                  return { stdout: `${SHA}\trefs/heads/work/ship\n` } as never;
                }),
            }),
          ),
        ),
      );
      const seen = yield* where.threadThere(
        { threadId: parentThreadId, instanceId: ProviderInstanceId.make("codex") },
        { environmentId: box, threadId: childThread, label: "box" },
      );
      assert.deepStrictEqual(seen, { branch: "work/ship", repository: there });
      assert.deepStrictEqual(yield* where.onRemote(parentThreadId, "work/ship", there), onRemote);
      assert.deepStrictEqual(
        commands,
        onRemote.kind === "at"
          ? [{ args: ["ls-remote", "--", "origin", "refs/heads/work/ship"], prompt: "0" }]
          : [],
      );
    }),
  );

  it("reads the remote's commit of exactly that branch", () => {
    const other = "fedcba9876543210fedcba9876543210fedcba98";
    const out = `${other}\trefs/heads/work/ship-2\n${SHA}\trefs/heads/work/ship\r\n`;
    assert.strictEqual(MachineLost.remoteTipOf(out, "work/ship"), SHA);
    assert.strictEqual(
      MachineLost.remoteTipOf(`${other}\trefs/heads/work/ship-2\n`, "work/ship"),
      null,
    );
    assert.strictEqual(MachineLost.remoteTipOf("", "work/ship"), null);
  });
});

describe("a notice waits for an agent slot in the gate's one line", () => {
  it.effect("all slots full: it keeps its place over its 1 min ticks and goes first", () =>
    Effect.gen(function* () {
      const running = slotWorld([BUSY]);
      const gate = yield* oneSlotGate(running);
      const { world, start, notices } = makeWorld({ gate });
      const watcher = yield* start;
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(10);
      // Refused: the one slot runs BUSY.
      yield* watcher.tick;
      assert.deepStrictEqual(notices(), []);
      // A wake-up that joins later asks every 5 s; the notice asks again once a minute.
      for (let tick = 0; tick < 2; tick += 1) {
        for (let s = 0; s < 55; s += 5) {
          yield* seconds(5);
          assert.strictEqual(yield* laterAsks(gate), "refuse");
        }
        yield* seconds(5);
        yield* watcher.tick;
      }
      assert.deepStrictEqual(notices(), []);
      assert.deepStrictEqual(yield* gate.line, [`remote-task-machine:${lostId(1)}`, "later"]);
      // BUSY ends just after a tick: the later wake-up asks first, and the slot is the notice's.
      yield* seconds(5);
      running.running = [];
      assert.strictEqual(yield* laterAsks(gate), "refuse");
      yield* seconds(5);
      assert.strictEqual(yield* laterAsks(gate), "refuse");
      yield* seconds(5);
      yield* watcher.tick;
      assert.deepStrictEqual(
        notices().map((notice) => notice.commandId),
        [lostId(1)],
      );
      // Sent: it left the line.
      assert.deepStrictEqual(yield* gate.line, ["later"]);
    }),
  );

  it.effect.each([
    {
      what: "the machine answers before it is sent",
      end: (world: ReturnType<typeof makeWorld>["world"]) => {
        world.there = "answers";
      },
    },
    {
      what: "its task ends",
      end: (world: ReturnType<typeof makeWorld>["world"]) => {
        world.task.status = "completed";
        world.task.result = "done";
      },
    },
    {
      what: "its machine's link cannot be used any more",
      end: (world: ReturnType<typeof makeWorld>["world"]) => {
        world.there = "unjudged";
      },
    },
  ])("it leaves the line once it is no longer owed: $what", ({ end }) =>
    Effect.gen(function* () {
      const gate = yield* oneSlotGate(slotWorld([BUSY]));
      const { world, start, notices } = makeWorld({ gate });
      const watcher = yield* start;
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(10);
      yield* watcher.tick;
      assert.deepStrictEqual(yield* gate.line, [`remote-task-machine:${lostId(1)}`]);
      end(world);
      // Asked sooner than its place goes stale by itself.
      yield* seconds(20);
      yield* watcher.tick;
      assert.deepStrictEqual(yield* gate.line, []);
      assert.deepStrictEqual(notices(), []);
    }),
  );
});

describe("a notice the engine rejects", () => {
  it.effect("is final for its outage: sent once, no gate slot spent, the next outage told", () =>
    Effect.gen(function* () {
      const gate = yield* oneSlotGate(slotWorld([]));
      const { world, start, notices } = makeWorld({ gate });
      const watcher = yield* start;
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(10);
      world.rejecting = true;
      yield* watcher.tick;
      assert.deepStrictEqual(world.sent, [lostId(1)]);
      // Rejected: its slot is free again at once, not held for a send that did not happen.
      assert.strictEqual((yield* gate.usage)?.machine.used, 0);
      world.rejecting = false;
      for (let tick = 0; tick < 3; tick += 1) {
        yield* minutes(1);
        yield* watcher.tick;
      }
      // A restart in the same outage sends nothing for it either.
      const restarted = yield* start;
      yield* restarted.tick;
      yield* minutes(10);
      yield* restarted.tick;
      assert.deepStrictEqual(world.sent, [lostId(1)]);
      assert.strictEqual((yield* gate.usage)?.machine.used, 0);
      assert.deepStrictEqual(yield* gate.line, []);
      // It answers: no back notice for an outage the parent was never told of.
      world.there = "answers";
      yield* restarted.tick;
      assert.deepStrictEqual(world.sent, [lostId(1)]);
      // The next outage has its own id, and is told once.
      world.there = "silent";
      yield* restarted.tick;
      yield* minutes(10);
      yield* restarted.tick;
      yield* minutes(1);
      yield* restarted.tick;
      assert.deepStrictEqual(world.sent, [lostId(1), lostId(2)]);
      assert.deepStrictEqual(
        notices().map((notice) => notice.commandId),
        [lostId(2)],
      );
    }),
  );

  it.effect("a rejected back notice ends its outage: the next one is told again", () =>
    Effect.gen(function* () {
      const { world, start, notices } = makeWorld();
      const watcher = yield* start;
      world.there = "silent";
      yield* watcher.tick;
      yield* minutes(10);
      yield* watcher.tick;
      world.there = "answers";
      world.rejecting = true;
      yield* watcher.tick;
      yield* watcher.tick;
      assert.deepStrictEqual(world.sent, [lostId(1), backId(1)]);
      world.rejecting = false;
      // A restart reads the rejected receipt as the end of that outage too.
      for (const watching of [watcher, yield* start]) {
        world.there = "silent";
        yield* watching.tick;
        yield* minutes(10);
        yield* watching.tick;
        world.there = "answers";
        yield* watching.tick;
      }
      assert.deepStrictEqual(world.sent, [
        lostId(1),
        backId(1),
        lostId(2),
        backId(2),
        lostId(3),
        backId(3),
      ]);
      assert.strictEqual(notices().length, 5);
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
