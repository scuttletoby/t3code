import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { CommandId, EventId, MessageId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Effect from "effect/Effect";
import * as DateTime from "effect/DateTime";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import { watchSection } from "../fork/busyNotices.ts";
import {
  pullRequestWatchEndMessage,
  pullRequestWatchMessage,
  type PullRequestWatchReport,
} from "../orchestration-v2/pullRequestWatch.ts";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as TestClock from "effect/testing/TestClock";
import type * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";

import { type SlotWorld, slotGateOver, slotWorld } from "../fork/slotWorld.testkit.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ServerSettings from "../serverSettings.ts";
import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as EffectOutbox from "../orchestration-v2/EffectOutbox.ts";
import * as EventStore from "../orchestration-v2/EventStore.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ThreadManagementService from "../orchestration-v2/ThreadManagementService.ts";
import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as WaitDelivery from "./WaitDelivery.ts";
import * as WaitService from "./WaitService.ts";
import { WAIT_STORE_FILE } from "./WaitStore.ts";

/** The real send path: thread tools, orchestrator and receipts over an in-memory database. */
const instanceId = ProviderInstanceId.make("codex");
const modelSelection = { instanceId, model: "gpt-5.1-codex" };
const PROJECT = ProjectId.make("project:wait-delivery");
const adapter = {
  instanceId,
  driver: ProviderDriverKind.make("codex"),
  getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
  planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" as const }),
  openSession: () => Effect.die("Runs here never reach a provider"),
} as ProviderAdapter.ProviderAdapter["Service"];
const layerDatabase = SqlitePersistence.layerMemory;
const layerTest = ThreadManagementService.layer.pipe(
  Layer.provideMerge(
    Layer.mergeAll(
      layerDatabase,
      ProjectionStore.layer.pipe(
        Layer.provide(NodeCrypto.layerDigest),
        Layer.provide(layerDatabase),
      ),
      EventStore.layer.pipe(Layer.provide(layerDatabase)),
      EffectOutbox.layer.pipe(Layer.provide(layerDatabase)),
      ProviderReplayHarness.layerWithRegistry(
        { name: "wait-delivery" },
        ProviderAdapterRegistry.layerFromAdapters([adapter]),
        { databaseLayer: layerDatabase, runEffectWorker: false },
      ),
    ),
  ),
  Layer.provideMerge(ServerSettings.layerTest()),
  Layer.provideMerge(CommandReceiptStore.layer.pipe(Layer.provide(layerDatabase))),
);

const createThread = (threadId: ThreadId) =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    yield* orchestrator.dispatch({
      type: "thread.create",
      commandId: CommandId.make(`create:${threadId}`),
      threadId,
      projectId: PROJECT,
      title: threadId,
      modelSelection,
      runtimeMode: "full-access",
      interactionMode: "default",
      branch: null,
      worktreePath: null,
      createdBy: "user",
      creationSource: "web",
    });
  });

const userSend = (threadId: ThreadId, text: string) =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    yield* orchestrator.dispatch({
      type: "message.dispatch",
      commandId: CommandId.make(`send:${threadId}:${text}`),
      threadId,
      messageId: MessageId.make(`message:${threadId}:${text}`),
      text,
      attachments: [],
      dispatchMode: { type: "start_immediately" },
      createdBy: "user",
      creationSource: "web",
    });
  });

const delegate = (parentThreadId: ThreadId, task: string) =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const parentRun = (yield* orchestrator.getThreadProjection(parentThreadId)).runs.at(-1)!;
    yield* orchestrator.dispatch({
      type: "delegated_task.request",
      commandId: CommandId.make(`delegate:${task}`),
      parentThreadId,
      parentRunId: parentRun.id,
      parentNodeId: parentRun.rootNodeId!,
      task,
      modelSelection,
      runtimeMode: "full-access",
      interactionMode: "default",
      completionWake: "always",
      createdBy: "agent",
      creationSource: "mcp",
    });
    const projection = yield* orchestrator.getThreadProjection(parentThreadId);
    return projection.subagents.find((candidate) => candidate.prompt === task)!.childThreadId!;
  });

const archive = (threadId: ThreadId) =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    yield* orchestrator.dispatch({
      type: "thread.archive",
      commandId: CommandId.make(`archive:${threadId}`),
      threadId,
    });
  });

/** The messages of a thread with this id (0 or 1). */
const copies = (threadId: ThreadId, messageId: string) =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const projection = yield* orchestrator.getThreadProjection(threadId);
    return projection.messages.filter((message) => message.id === messageId).length;
  });

const wake = (threadId: ThreadId, messageId: string, attempt = 0) => ({
  threadId,
  messageId,
  commandId: `${messageId}:${attempt}`,
  text: `[wait ${messageId.slice(5)}] file /x: exists.`,
});

const busyWait = it.effect.each(["before", "during", "after"]);
busyWait("a busy thread groups a wait that fails %s the check failures", (timing) =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("busy-watches");
    yield* createThread(threadId);
    yield* userSend(threadId, "working");
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const delivery = yield* WaitDelivery.make();
    const key = { host: "github.com", repository: "acme/widgets", number: 7 };
    const url = "https://github.com/acme/widgets/pull/7";
    yield* orchestrator.dispatch({
      type: "thread.pull-request.watch",
      commandId: CommandId.make("watch"),
      threadId,
      ...key,
      watching: true,
      link: { url, source: "agent" },
    });
    const watch = (yield* orchestrator.getThreadShell(threadId))!.pullRequests![0]!.watch!;
    const queued = () =>
      orchestrator
        .getThreadProjection(threadId)
        .pipe(
          Effect.map(({ runs, messages }) =>
            runs
              .filter((run) => run.status === "queued")
              .map((run) => messages.find((m) => m.id === run.userMessageId)!),
          ),
        );
    const ended = pullRequestWatchEndMessage({
      number: 7,
      url,
      detail: { state: "merged", baseBranch: "main" },
    });
    const wait = {
      ...wake(threadId, "wait:w_abcdefghij"),
      text: "[wait w_abcdefghij] check lint: failed. Fix lint.",
    };
    const comment = {
      id: "review",
      kind: "review-comment" as const,
      author: null,
      createdAt: watch.startedAt,
      body: "Please update the docs.",
      url: null,
      path: null,
      reviewState: null,
    };
    if (timing === "before") assert.deepEqual(yield* delivery.deliver(wait), { type: "delivered" });
    for (const state of ["lint", "build", "conflict", "green", "merged"]) {
      const green = state === "green";
      const check = {
        name: state === "conflict" ? "build" : state,
        status: "failure" as const,
        description: null,
        url: null,
      };
      const next = {
        ...watch,
        headSha: "abc1234",
        checksPending: false,
        passed: green,
        failedChecks: green ? [] : [check.name],
        conflicting: state === "conflict",
      };
      const report: PullRequestWatchReport = {
        currentFailures: green || state === "conflict" ? [] : [check],
        next,
        exhausted: false,
        changes: green
          ? [{ kind: "checks-passed", count: 1, required: true }]
          : state === "conflict"
            ? [{ kind: "conflicting" }, { kind: "remarks", remarks: [comment] }]
            : [{ kind: "checks-failed", failed: [check] }],
      };
      const input = { number: 7, url, baseBranch: "main", headSha: next.headSha, report };
      const sync = {
        type: "thread.pull-request-watch.sync" as const,
        commandId: CommandId.make(state),
        threadId,
        ...key,
        startedAt: watch.startedAt,
        watch: state === "merged" ? null : next,
        wake: {
          messageId: MessageId.make("watch-" + state),
          ...(state === "merged"
            ? ended
            : {
                ...pullRequestWatchMessage(input),
                sections: [
                  watchSection(input, { baseBranch: "main", checks: green ? [] : [check] }, report),
                ],
                includesRemarks: state === "conflict",
              }),
        },
      };
      yield* orchestrator.dispatch(sync);
      const folded = yield* queued();
      yield* orchestrator.dispatch(sync);
      assert.deepEqual(yield* queued(), folded);
      if ((timing === "during" && state === "lint") || (timing === "after" && state === "conflict"))
        assert.deepEqual(yield* delivery.deliver(wait), { type: "delivered" });
      const messages = yield* queued();
      assert.deepEqual(
        messages.map((m) => m.id),
        [timing === "before" ? wait.messageId : "watch-lint"],
      );
      assert.include(
        messages[0]!.text,
        green ? "passed" : state === "conflict" ? "Conflicts" : state,
      );
      if (green) assert.notMatch(messages[0]!.text, /Conflicts|Checks failed/);
    }
    assert.deepEqual(yield* (yield* WaitDelivery.make()).deliver(wait), {
      type: "delivered",
      alreadySent: true,
    });
    const lines = (yield* queued())[0]!.text.split("\n");
    assert.lengthOf(lines, 2);
    // One line each: the notice's paragraphs are joined.
    assert.include(lines[0]!, ended.text.replace(/\s+/gu, " "));
    assert.include(lines[0]!, comment.body);
    assert.notMatch(lines[0]!, /Conflicts|Checks failed|passed/);
    assert.equal(lines[1], wait.text);
  }).pipe(Effect.provide(layerTest)),
);

it.effect("a message sent after an automatic notice starts first", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("busy-order");
    yield* createThread(threadId);
    yield* userSend(threadId, "working");
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const first = (yield* orchestrator.getThreadProjection(threadId)).runs[0]!;
    const delivery = yield* WaitDelivery.make();
    const notice = wake(threadId, "wait:w_abcdefghij");
    assert.deepEqual(yield* delivery.deliver(notice), { type: "delivered" });
    yield* userSend(threadId, "answer me");
    const now = yield* DateTime.now;
    const sink = yield* EventSink.EventSinkV2;
    yield* sink.write({
      events: [
        {
          id: EventId.make("end-working"),
          type: "run.updated",
          threadId,
          runId: first.id,
          occurredAt: now,
          payload: { ...first, status: "completed", startedAt: now, completedAt: now },
        },
      ],
    });
    yield* orchestrator.dispatch({
      type: "queue.resume",
      threadId,
      commandId: CommandId.make("resume"),
    });
    const { runs } = yield* orchestrator.getThreadProjection(threadId);
    assert.equal(
      runs.find((run) => run.status === "starting")?.userMessageId,
      `message:${threadId}:answer me`,
    );
    assert.equal(runs.find((run) => run.status === "queued")?.userMessageId, notice.messageId);
  }).pipe(Effect.provide(layerTest)),
);

it.effect("U2: the same message sent twice, or with a new command id, is one message", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:wait-twice");
    yield* createThread(threadId);
    const delivery = yield* WaitDelivery.make();

    assert.deepStrictEqual(yield* delivery.receiver(threadId), { type: "ok" });
    const message = wake(threadId, "wait:w_aaaaaaaaaa");
    assert.deepStrictEqual(yield* delivery.deliver(message), { type: "delivered" });
    assert.deepStrictEqual(yield* delivery.deliver(message), {
      type: "delivered",
      alreadySent: true,
    });
    assert.deepStrictEqual(yield* delivery.deliver(wake(threadId, "wait:w_aaaaaaaaaa", 1)), {
      type: "delivered",
      alreadySent: true,
    });
    assert.strictEqual(yield* copies(threadId, "wait:w_aaaaaaaaaa"), 1);
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const [stored] = (yield* orchestrator.getThreadProjection(threadId)).messages;
    assert.strictEqual(stored?.text, message.text);
  }).pipe(Effect.provide(layerTest)),
);

it.effect(
  "U3: a command accepted before a lost answer is not sent again; one held by another thread is refused",
  () =>
    Effect.gen(function* () {
      const threadId = ThreadId.make("thread:wait-receipt");
      const otherThreadId = ThreadId.make("thread:wait-receipt-other");
      yield* createThread(threadId);
      yield* createThread(otherThreadId);
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const delivery = yield* WaitDelivery.make();
      const dispatch = (target: ThreadId, commandId: string, messageId: string) =>
        orchestrator.dispatch({
          type: "message.dispatch",
          commandId: CommandId.make(commandId),
          threadId: target,
          messageId: MessageId.make(messageId),
          text: "sent before the crash",
          attachments: [],
          dispatchMode: { type: "queue_after_active" },
          createdBy: "agent",
          creationSource: "mcp",
        });

      // The send went through; the server died before it learned so.
      yield* dispatch(threadId, "wait:w_bbbbbbbbbb:0", "wait:w_bbbbbbbbbb");
      assert.deepStrictEqual(yield* delivery.deliver(wake(threadId, "wait:w_bbbbbbbbbb")), {
        type: "delivered",
        alreadySent: true,
      });
      assert.strictEqual(yield* copies(threadId, "wait:w_bbbbbbbbbb"), 1);

      // Only the receipt is left (the message is under another id): it still counts as sent.
      yield* dispatch(threadId, "wait:w_cccccccccc:0", "message:elsewhere");
      assert.deepStrictEqual(yield* delivery.deliver(wake(threadId, "wait:w_cccccccccc")), {
        type: "delivered",
        alreadySent: true,
      });
      assert.strictEqual(yield* copies(threadId, "wait:w_cccccccccc"), 0);

      // A command id another thread holds is a refusal; the next attempt's id goes through.
      yield* dispatch(otherThreadId, "wait:w_dddddddddd:0", "message:other");
      const refused = yield* delivery.deliver(wake(threadId, "wait:w_dddddddddd"));
      assert.strictEqual(refused.type, "rejected");
      assert.deepStrictEqual(yield* delivery.deliver(wake(threadId, "wait:w_dddddddddd")), refused);
      assert.deepStrictEqual(yield* delivery.deliver(wake(threadId, "wait:w_dddddddddd", 1)), {
        type: "delivered",
      });
      assert.strictEqual(yield* copies(threadId, "wait:w_dddddddddd"), 1);
    }).pipe(Effect.provide(layerTest)),
);

it.effect(
  "an archived subagent hands back to its parent; an archived top thread or an unknown one has none",
  () =>
    Effect.gen(function* () {
      const parentThreadId = ThreadId.make("thread:wait-parent");
      yield* createThread(parentThreadId);
      yield* userSend(parentThreadId, "start");
      const childThreadId = yield* delegate(parentThreadId, "child task");
      const delivery = yield* WaitDelivery.make();
      assert.deepStrictEqual(yield* delivery.receiver(childThreadId), { type: "ok" });

      // Sent before the archive: stays delivered.
      yield* delivery.deliver(wake(childThreadId, "wait:w_eeeeeeeeee"));
      yield* archive(childThreadId);
      const gone = { type: "gone", parentThreadId } as const;
      assert.deepStrictEqual(yield* delivery.receiver(childThreadId), gone);
      assert.deepStrictEqual(
        yield* delivery.deliver(wake(childThreadId, "wait:w_ffffffffff")),
        gone,
      );
      assert.deepStrictEqual(yield* delivery.deliver(wake(childThreadId, "wait:w_eeeeeeeeee")), {
        type: "delivered",
        alreadySent: true,
      });
      assert.strictEqual(yield* copies(childThreadId, "wait:w_ffffffffff"), 0);

      const topThreadId = ThreadId.make("thread:wait-top");
      yield* createThread(topThreadId);
      yield* archive(topThreadId);
      const orphan = { type: "gone", parentThreadId: null } as const;
      assert.deepStrictEqual(yield* delivery.receiver(topThreadId), orphan);
      assert.deepStrictEqual(
        yield* delivery.deliver(wake(topThreadId, "wait:w_gggggggggg")),
        orphan,
      );
      const unknown = ThreadId.make("thread:wait-unknown");
      assert.deepStrictEqual(yield* delivery.receiver(unknown), orphan);
      assert.deepStrictEqual(yield* delivery.deliver(wake(unknown, "wait:w_hhhhhhhhhh")), orphan);
    }).pipe(Effect.provide(layerTest)),
);

it.effect("a stopped thread holds the message; a busy one queues it behind its turn", () =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const delivery = yield* WaitDelivery.make();

    const busyThreadId = ThreadId.make("thread:wait-busy");
    yield* createThread(busyThreadId);
    yield* userSend(busyThreadId, "working");
    assert.deepStrictEqual(yield* delivery.deliver(wake(busyThreadId, "wait:w_iiiiiiiiii")), {
      type: "delivered",
    });
    const busy = yield* orchestrator.getThreadProjection(busyThreadId);
    assert.strictEqual(busy.runs.length, 2);
    assert.strictEqual(busy.runs.at(-1)?.status, "queued");
    assert.notStrictEqual(busy.runs[0]?.status, "interrupted");

    const stoppedThreadId = ThreadId.make("thread:wait-stopped");
    yield* createThread(stoppedThreadId);
    yield* userSend(stoppedThreadId, "working");
    yield* orchestrator.dispatch({
      type: "thread.stop",
      commandId: CommandId.make("stop:wait-stopped"),
      threadId: stoppedThreadId,
    });
    const stopped = yield* delivery.receiver(stoppedThreadId);
    assert.deepStrictEqual(stopped, {
      type: "stopped",
      parentThreadId: null,
      // When the stopped run last started or ended: the hold counts from the latest stop.
      stoppedAt: (stopped as { readonly stoppedAt: number }).stoppedAt,
    });
    assert.isNumber((stopped as { readonly stoppedAt?: number }).stoppedAt);
    assert.deepStrictEqual(
      yield* delivery.deliver(wake(stoppedThreadId, "wait:w_jjjjjjjjjj")),
      stopped as WaitDelivery.WaitDeliveryResult,
    );
    assert.strictEqual(yield* copies(stoppedThreadId, "wait:w_jjjjjjjjjj"), 0);
  }).pipe(Effect.provide(layerTest)),
);

it.effect(
  "a message accepted just before its thread was archived counts as delivered, not handed over",
  () =>
    Effect.gen(function* () {
      const parentThreadId = ThreadId.make("thread:wait-receipt-parent");
      yield* createThread(parentThreadId);
      yield* userSend(parentThreadId, "start");
      const childThreadId = yield* delegate(parentThreadId, "receipt child task");
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const delivery = yield* WaitDelivery.make();
      // Accepted (its message is under another id, as if its rows were gone); then archived.
      yield* orchestrator.dispatch({
        type: "message.dispatch",
        commandId: CommandId.make("wait:w_kkkkkkkkkk:0"),
        threadId: childThreadId,
        messageId: MessageId.make("message:receipt-elsewhere"),
        text: "sent before the archive",
        attachments: [],
        dispatchMode: { type: "queue_after_active" },
        createdBy: "agent",
        creationSource: "mcp",
      });
      yield* archive(childThreadId);
      assert.deepStrictEqual(yield* delivery.deliver(wake(childThreadId, "wait:w_kkkkkkkkkk")), {
        type: "delivered",
        alreadySent: true,
      });
    }).pipe(Effect.provide(layerTest)),
);

/** Waits on, over the real send path and the real file system. */
const layerWaitsOn = ThreadManagementService.layer.pipe(
  Layer.provideMerge(
    Layer.mergeAll(
      layerDatabase,
      ProjectionStore.layer.pipe(
        Layer.provide(NodeCrypto.layerDigest),
        Layer.provide(layerDatabase),
      ),
      EventStore.layer.pipe(Layer.provide(layerDatabase)),
      EffectOutbox.layer.pipe(Layer.provide(layerDatabase)),
      ProviderReplayHarness.layerWithRegistry(
        { name: "wait-delivery-crash" },
        ProviderAdapterRegistry.layerFromAdapters([adapter]),
        { databaseLayer: layerDatabase, runEffectWorker: false },
      ),
    ),
  ),
  Layer.provideMerge(ServerSettings.layerTest({ waitFor: { enabled: true } })),
  Layer.provideMerge(CommandReceiptStore.layer.pipe(Layer.provide(layerDatabase))),
  Layer.provideMerge(NodeServices.layer),
);

it.effect(
  "T3: a crash at each step of a send, then a restart, leaves exactly one message per wait",
  () =>
    Effect.gen(function* () {
      const NOW = Date.parse("2026-11-14T12:00:00.000Z");
      yield* TestClock.setTime(NOW);
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const root = yield* fs.makeTempDirectoryScoped({ prefix: "wait-crash-" });
      const filePath = path.join(root, WAIT_STORE_FILE);
      const delivery = yield* WaitDelivery.make();

      // One thread per crash point, so no two messages are joined.
      const points = ["judged", "started", "sent", "delivered"] as const;
      const threadOf = (point: string) => ThreadId.make(`thread:wait-crash-${point}`);
      const idOf = (point: string) => `w_${point.padEnd(10, "x").slice(0, 10)}`;
      for (const point of points) yield* createThread(threadOf(point));
      const wait = (point: (typeof points)[number], extra: Record<string, unknown>) => ({
        id: idOf(point),
        threadId: threadOf(point),
        projectId: PROJECT,
        key: "0123456789abcdef",
        createdAt: "2026-11-14T11:00:00.000Z",
        deadlineAt: "2026-11-14T13:00:00.000Z",
        attempt: 0,
        kind: "file",
        spec: { path: "/nowhere/ready", until: "exists" },
        result: { outcome: "exists", detail: "Exists.", at: "2026-11-14T11:30:00.000Z" },
        ...extra,
      });
      // The server died: after the judge (no id yet), after the id was written, after the send,
      // and after "delivered" was written.
      yield* delivery.deliver(wake(threadOf("sent"), `wait:${idOf("sent")}`));
      yield* delivery.deliver(wake(threadOf("delivered"), `wait:${idOf("delivered")}`));
      yield* fs.writeFileString(
        filePath,
        JSON.stringify({
          version: 1,
          waits: [
            wait("judged", { state: "delivering" }),
            wait("started", { state: "delivering", messageId: `wait:${idOf("started")}` }),
            wait("sent", { state: "delivering", messageId: `wait:${idOf("sent")}` }),
            wait("delivered", {
              state: "delivered",
              messageId: `wait:${idOf("delivered")}`,
              endedAt: "2026-11-14T11:31:00.000Z",
            }),
          ],
        }),
      );

      const first = yield* WaitService.make({ filePath, delivery });
      yield* first.runDue();
      // Runs again in the same server, then after a restart.
      yield* first.runDue();
      const restarted = yield* WaitService.make({ filePath, delivery: yield* WaitDelivery.make() });
      yield* restarted.runDue();

      for (const point of points) {
        assert.strictEqual(yield* copies(threadOf(point), `wait:${idOf(point)}`), 1, point);
      }
      const stored = JSON.parse(yield* fs.readFileString(filePath)).waits as ReadonlyArray<{
        readonly state: string;
      }>;
      assert.deepStrictEqual(
        stored.map((record) => record.state),
        ["delivered", "delivered", "delivered", "delivered"],
      );
    }).pipe(Effect.scoped, Effect.provide(layerWaitsOn)),
);

/** Waits on and one agent slot per machine, over the real send path. */
const layerOneSlot = (settings: object = { agentSlots: { enabled: true, maxPerMachine: 1 } }) =>
  ThreadManagementService.layer.pipe(
    Layer.provideMerge(
      Layer.mergeAll(
        layerDatabase,
        ProjectionStore.layer.pipe(
          Layer.provide(NodeCrypto.layerDigest),
          Layer.provide(layerDatabase),
        ),
        EventStore.layer.pipe(Layer.provide(layerDatabase)),
        EffectOutbox.layer.pipe(Layer.provide(layerDatabase)),
        ProviderReplayHarness.layerWithRegistry(
          { name: "wait-delivery-slots" },
          ProviderAdapterRegistry.layerFromAdapters([adapter]),
          { databaseLayer: layerDatabase, runEffectWorker: false },
        ),
      ),
    ),
    Layer.provideMerge(
      ServerSettings.layerTest({ waitFor: { enabled: true }, ...settings } as never),
    ),
    Layer.provideMerge(CommandReceiptStore.layer.pipe(Layer.provide(layerDatabase))),
    Layer.provideMerge(NodeServices.layer),
  );

/** A delivery gated by the server's real slot gate over `world`. */
const gatedDelivery = (world: SlotWorld) =>
  Effect.gen(function* () {
    const gate = yield* SlotGate.SlotGate.pipe(Effect.provide(slotGateOver(world, instanceId)));
    return yield* WaitDelivery.make(Option.some(gate));
  });

const BUSY = ThreadId.make("thread:busy-elsewhere");

it.effect(
  "#711: a wake-up of an idle thread without a free slot waits, then is sent once when one frees",
  () =>
    Effect.gen(function* () {
      const threadId = ThreadId.make("thread:wake-full");
      yield* createThread(threadId);
      const world = slotWorld([BUSY]);
      const delivery = yield* gatedDelivery(world);
      const message = wake(threadId, "wait:w_slotfullaa");
      const refused = yield* delivery.deliver(message);
      assert.deepStrictEqual(refused, {
        type: "waitsForSlot",
        detail: "1 agent is running on this machine, and the limit is 1",
      });
      // Runs again: still waiting, still nothing sent.
      assert.deepStrictEqual(yield* delivery.deliver(message), refused);
      assert.strictEqual(yield* copies(threadId, "wait:w_slotfullaa"), 0);
      world.running = [];
      assert.deepStrictEqual(yield* delivery.deliver(message), { type: "delivered" });
      // The slot is taken by the run it starts; a retry finds the message, never sends twice.
      world.running = [BUSY];
      assert.deepStrictEqual(yield* delivery.deliver(message), {
        type: "delivered",
        alreadySent: true,
      });
      assert.strictEqual(yield* copies(threadId, "wait:w_slotfullaa"), 1);
    }).pipe(Effect.provide(layerOneSlot())),
);

it.effect(
  "#711: a woken slot waiter is woken as itself: its own held slot does not refuse its wake-up",
  () =>
    Effect.gen(function* () {
      const threadId = ThreadId.make("thread:wake-holder");
      yield* createThread(threadId);
      const world = slotWorld();
      const gate = yield* SlotGate.SlotGate.pipe(Effect.provide(slotGateOver(world, instanceId)));
      // Its slot wait is met (2 slots, none running) and its slot held.
      const grants = yield* gate.grant([{ key: "w_holderaaaa", threadId }]);
      assert.deepStrictEqual(
        grants.map((grant) => grant.type),
        ["granted"],
      );
      yield* gate.keep(["w_holderaaaa"]);
      const delivery = yield* WaitDelivery.make(Option.some(gate));
      // Asked as the woken thread, its own hold is left out: the wake-up is sent. Asked as no one
      // (or another thread), its hold and its own wake-up would fill both slots: never sent.
      assert.deepStrictEqual(yield* delivery.deliver(wake(threadId, "wait:w_holderaaaa")), {
        type: "delivered",
      });
      assert.strictEqual(yield* copies(threadId, "wait:w_holderaaaa"), 1);
    }).pipe(
      Effect.provide(
        layerOneSlot({ agentSlots: { enabled: true, maxPerMachine: 2, reserveSeconds: 60 } }),
      ),
    ),
);

it.effect("#711: a wake-up of a thread that shows a run only queues: sent when full", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:wake-busy");
    yield* createThread(threadId);
    yield* userSend(threadId, "working");
    const delivery = yield* gatedDelivery(slotWorld([BUSY, threadId]));
    assert.deepStrictEqual(yield* delivery.deliver(wake(threadId, "wait:w_slotbusyaa")), {
      type: "delivered",
    });
    assert.strictEqual(yield* copies(threadId, "wait:w_slotbusyaa"), 1);
  }).pipe(Effect.provide(layerOneSlot())),
);

it.effect("#711: slots off: a wake-up is sent as before, the count never read", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:wake-off");
    yield* createThread(threadId);
    const world = slotWorld([BUSY]);
    const delivery = yield* gatedDelivery(world);
    assert.deepStrictEqual(yield* delivery.deliver(wake(threadId, "wait:w_slotoffaaa")), {
      type: "delivered",
    });
    assert.strictEqual(world.reads, 0);
  }).pipe(Effect.provide(layerOneSlot({ agentSlots: { enabled: false, mode: "fixed" } }))),
);

it.effect("#711: a count that cannot be read holds the wake-up; nothing is sent", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:wake-unread");
    yield* createThread(threadId);
    const world = slotWorld();
    world.fails = true;
    const delivery = yield* gatedDelivery(world);
    const message = wake(threadId, "wait:w_slotunread");
    const refused = yield* delivery.deliver(message);
    assert.strictEqual(refused.type, "waitsForSlot");
    assert.strictEqual(yield* copies(threadId, "wait:w_slotunread"), 0);
    world.fails = false;
    assert.deepStrictEqual(yield* delivery.deliver(message), { type: "delivered" });
    assert.strictEqual(yield* copies(threadId, "wait:w_slotunread"), 1);
  }).pipe(Effect.provide(layerOneSlot())),
);

it.effect(
  "#711: a wake-up waiting for a slot survives a restart and is sent once; a missing store is empty",
  () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(Date.parse("2026-11-14T12:00:00.000Z"));
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const root = yield* fs.makeTempDirectoryScoped({ prefix: "wait-slot-" });
      const filePath = path.join(root, WAIT_STORE_FILE);
      // Judged, its message id not written yet; and one stopped after the id was written.
      const fresh = ThreadId.make("thread:wake-restart-fresh");
      const named = ThreadId.make("thread:wake-restart-named");
      yield* createThread(fresh);
      yield* createThread(named);
      const wait = (id: string, threadId: ThreadId, extra: Record<string, unknown>) => ({
        id,
        threadId,
        projectId: PROJECT,
        key: "0123456789abcdef",
        createdAt: "2026-11-14T11:00:00.000Z",
        deadlineAt: "2026-11-14T11:10:00.000Z",
        attempt: 0,
        kind: "file",
        spec: { path: "/nowhere/ready", until: "exists" },
        result: { outcome: "exists", detail: "Exists.", at: "2026-11-14T11:05:00.000Z" },
        state: "delivering",
        ...extra,
      });
      yield* fs.writeFileString(
        filePath,
        JSON.stringify({
          version: 1,
          waits: [
            wait("w_slotfresha", fresh, {}),
            wait("w_slotnameda", named, { messageId: "wait:w_slotnameda" }),
          ],
        }),
      );
      const states = Effect.gen(function* () {
        const stored = JSON.parse(yield* fs.readFileString(filePath)).waits as ReadonlyArray<{
          readonly state: string;
          readonly messageId?: string;
        }>;
        return stored.map((record) => `${record.state}:${record.messageId ?? "-"}`);
      });
      const sentCopies = Effect.all([
        copies(fresh, "wait:w_slotfresha"),
        copies(named, "wait:w_slotnameda"),
      ]);

      // Full: nothing is sent; past its deadline it still waits (never marked late).
      const world = slotWorld([BUSY]);
      const first = yield* WaitService.make({ filePath, delivery: yield* gatedDelivery(world) });
      yield* first.runDue();
      yield* TestClock.adjust(WaitService.WAKE_SLOT_RETRY_MS);
      yield* first.runDue();
      assert.deepStrictEqual(yield* sentCopies, [0, 0]);
      // Stored with its message id, so a restart sends that same message.
      assert.deepStrictEqual(yield* states, [
        "delivering:wait:w_slotfresha",
        "delivering:wait:w_slotnameda",
      ]);

      // A restart, still full: asked again at once, still waits.
      const second = yield* WaitService.make({ filePath, delivery: yield* gatedDelivery(world) });
      yield* second.runDue();
      assert.deepStrictEqual(yield* sentCopies, [0, 0]);

      // The slot frees: one thread is woken, in it; the other waits for the next slot.
      world.running = [];
      const third = yield* WaitService.make({ filePath, delivery: yield* gatedDelivery(world) });
      yield* third.runDue();
      assert.deepStrictEqual((yield* sentCopies).toSorted(), [0, 1]);
      // That run never shows within the start grace: the slot frees for the other, once.
      yield* TestClock.adjust("31 seconds");
      yield* third.runDue();
      // Runs again after a restart: nothing is sent twice.
      const restarted = yield* WaitService.make({
        filePath,
        delivery: yield* gatedDelivery(world),
      });
      yield* restarted.runDue();
      assert.deepStrictEqual(yield* sentCopies, [1, 1]);
      assert.deepStrictEqual(yield* states, [
        "delivered:wait:w_slotfresha",
        "delivered:wait:w_slotnameda",
      ]);

      // A store that is missing, or holds no waits: nothing to send, nothing breaks.
      const missing = path.join(root, "missing", WAIT_STORE_FILE);
      const none = yield* WaitService.make({
        filePath: missing,
        delivery: yield* gatedDelivery(world),
      });
      yield* none.runDue();
      const emptyPath = path.join(root, "empty.json");
      yield* fs.writeFileString(emptyPath, JSON.stringify({ version: 1, waits: [] }));
      const empty = yield* WaitService.make({
        filePath: emptyPath,
        delivery: yield* gatedDelivery(world),
      });
      yield* empty.runDue();
      assert.deepStrictEqual(yield* sentCopies, [1, 1]);
    }).pipe(Effect.scoped, Effect.provide(layerOneSlot())),
);

it.effect("#711: the server's wait worker sends wake-ups through the server's one slot gate", () =>
  Effect.gen(function* () {
    // Built only in the running server (its services are many): its source says what it uses.
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const worker = yield* fs.readFileString(
      yield* path.fromFileUrl(new URL("./WaitWorker.ts", import.meta.url)),
    );
    // One slot-gated delivery, shared by the wait service and the lens round step.
    assert.include(
      worker,
      "const delivery = yield* WaitDelivery.make(Option.some(yield* SlotGate.SlotGate));",
    );
    assert.include(
      worker,
      "filePath: path.join(config.stateDir, WAIT_STORE_FILE),\n      delivery,\n",
    );
    assert.include(worker, "makeLensStartServer({ deliver: delivery.deliver })");
    assert.include(worker, "slots: yield* SlotGate.SlotGate,");
    assert.strictEqual(worker.split("WaitDelivery.make(").length, 2);
  }).pipe(Effect.provide(NodeServices.layer)),
);
