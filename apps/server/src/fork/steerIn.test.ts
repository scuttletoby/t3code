import { assert, it } from "@effect/vitest";
import {
  CommandId,
  EnvironmentId,
  MessageId,
  ProviderSessionId,
  ProviderThreadId,
  RunAttemptId,
  RunId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import {
  type OrchestrationV2Command,
  type OrchestrationV2ConversationMessage,
  type OrchestrationV2DomainEvent,
  type OrchestrationV2Run,
  type OrchestrationV2StoredEvent,
  type OrchestrationV2TurnItem,
} from "@t3tools/contracts/orchestrationV2";
import { ORCHESTRATOR_MCP_RUNNING_TASK_NEXT } from "@t3tools/contracts/orchestratorMcp";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as Option from "effect/Option";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as SteerIn from "./steerIn.ts";

const threadId = ThreadId.make("thread:orchestrator");
const running = RunId.make("run:running");
const earlier = RunId.make("run:earlier");
const attempt = RunAttemptId.make("attempt:running");
const providerThreadId = ProviderThreadId.make("provider-thread:orchestrator");
const sessionId = ProviderSessionId.make("session:orchestrator");
const before = DateTime.makeUnsafe("2026-11-30T10:00:00Z");
const later = DateTime.makeUnsafe("2099-01-01T00:00:00Z");

const run = (id: string, fields: Partial<OrchestrationV2Run>) =>
  ({
    id: RunId.make(id),
    threadId,
    ordinal: 1,
    status: "queued",
    userMessageId: MessageId.make(`message:${id}`),
    providerThreadId,
    activeAttemptId: null,
    ...fields,
  }) as OrchestrationV2Run;
const target = run("run:running", {
  ordinal: 1,
  status: "running",
  activeAttemptId: attempt,
  userMessageId: MessageId.make("message:turn"),
});

const message = (id: string, fields: Partial<OrchestrationV2ConversationMessage> = {}) =>
  ({
    id: MessageId.make(id),
    threadId,
    role: "user",
    createdBy: "user",
    creationSource: "web",
    text: "use the other branch",
    attachments: [],
    ...fields,
  }) as OrchestrationV2ConversationMessage;

const steer = (fields: Partial<Record<string, unknown>>) =>
  ({
    id: "turn-item:steer",
    threadId,
    runId: running,
    type: "user_message",
    messageId: MessageId.make("message:steer"),
    inputIntent: "steer",
    createdBy: "user",
    creationSource: "web",
    status: "pending",
    startedAt: later,
    text: "use the other branch",
    attachments: [],
    ...fields,
  }) as unknown as OrchestrationV2TurnItem;

const capabilities = (supportsActiveSteering: boolean, activeSteeringInterruptsTools = false) => ({
  turns: { supportsActiveSteering, activeSteeringInterruptsTools },
});

interface World {
  readonly runs: ReadonlyArray<OrchestrationV2Run>;
  readonly items?: ReadonlyArray<OrchestrationV2TurnItem>;
  readonly messages?: ReadonlyArray<OrchestrationV2ConversationMessage>;
  /** Turn items that arrive while the wait blocks. */
  readonly arrives?: ReadonlyArray<OrchestrationV2TurnItem>;
  readonly turns?: ReturnType<typeof capabilities>;
}

/** The read and dispatch side the module uses; the stream releases `drained` once it is read. */
const threadsOf = (world: World, drained: Deferred.Deferred<void>, sent: Array<unknown>) =>
  ThreadManagement.ThreadManagementService.of({
    getThreadEventSequence: () => Effect.succeed(0),
    getThreadRecords: (_threadId: ThreadId, _fields: ReadonlyArray<string>, filter: never) =>
      Effect.sync(() => {
        const f = (filter ?? {}) as {
          runStatuses?: ReadonlyArray<string>;
          turnItemRunIds?: ReadonlyArray<RunId>;
          turnItemStatuses?: ReadonlyArray<string>;
          messageIds?: ReadonlyArray<MessageId>;
        };
        return {
          runs: world.runs.filter(
            (candidate) => f.runStatuses === undefined || f.runStatuses.includes(candidate.status),
          ),
          turnItems: (world.items ?? []).filter(
            (item) =>
              (f.turnItemRunIds === undefined ||
                (item.runId !== null && f.turnItemRunIds.includes(item.runId))) &&
              (f.turnItemStatuses === undefined || f.turnItemStatuses.includes(item.status)),
          ),
          messages: (world.messages ?? []).filter(
            (candidate) => f.messageIds === undefined || f.messageIds.includes(candidate.id),
          ),
          providerThreads: [{ id: providerThreadId, providerSessionId: sessionId }],
          providerSessions: [{ id: sessionId, capabilities: world.turns ?? capabilities(true) }],
        };
      }),
    streamStoredEventsFrom: () =>
      Stream.fromIterable(
        (world.arrives ?? []).map(
          (payload, index) =>
            ({
              sequence: index + 1,
              commandId: null,
              event: { type: "turn-item.updated", threadId, payload },
            }) as unknown as OrchestrationV2StoredEvent,
        ),
      ).pipe(
        Stream.concat(Stream.fromEffect(Deferred.succeed(drained, undefined)).pipe(Stream.drain)),
      ),
    dispatch: (command: OrchestrationV2Command) =>
      Effect.sync(() => {
        sent.push(command);
        return { sequence: 1 };
      }),
  } as never);

const callerScope = {
  environmentId: EnvironmentId.make("environment-here"),
  requestNamespace: "thread:orchestrator:session",
  thread: {
    threadId,
    providerSessionId: sessionId,
    providerInstanceId: ProviderInstanceId.make("claude"),
  },
  issuedAt: 0,
  capabilities: new Set(["orchestration" as const]),
} as unknown as McpInvocationContext.McpInvocationScope;

interface TaskRead {
  readonly status?: string;
  readonly next?: string;
  readonly hasPendingQuestion?: boolean;
}
interface ThreadWaitResult {
  readonly timedOut: boolean;
  readonly status: string;
  readonly next?: string;
}

/** Upstream's read of the caller's own running task: it promises the completion wake. */
const ownRunningTask: TaskRead = { status: "running", next: ORCHESTRATOR_MCP_RUNNING_TASK_NEXT };

type Act =
  /**
   * `delegate_task` waits, one after another on the same task: did each end as a timeout
   * (`ended`) or with its own result (`kept`)? `read` is upstream's read after the first, `next`
   * what the agent then reads; `readFails` drops that read (its note is never taken).
   */
  | {
      readonly act: "task_wait";
      readonly expect: ReadonlyArray<"ended" | "kept">;
      readonly read?: TaskRead;
      readonly next?: string | undefined;
      readonly readFails?: boolean;
    }
  /**
   * A linked machine's task after a wait a steer ended: the `next` its reads get, in turn
   * (`sameCall`: a read in the call that waited, else a later status call's).
   */
  | {
      readonly act: "remote_task_wait";
      readonly reads: ReadonlyArray<{
        readonly sameCall: boolean;
        readonly hasPendingQuestion?: boolean;
        readonly expect: string | undefined;
      }>;
    }
  /** `t3_thread_wait`: the `next` the agent reads after `snapshot` (upstream's 1 ms read). */
  | {
      readonly act: "thread_wait";
      readonly snapshot?: ThreadWaitResult;
      readonly expect: string | undefined;
    }
  /** A turn of `target` starts: the queued runs promoted into it, in order. */
  | { readonly act: "turn_starts"; readonly expect: ReadonlyArray<string> }
  /** `next` (a new run) is preparing: the queued runs parked again for it. */
  | { readonly act: "run_starts"; readonly expect: ReadonlyArray<string> };

const nextRun = RunId.make("run:next");
const preparing = run("run:next", {
  ordinal: 2,
  status: "preparing",
  userMessageId: MessageId.make("message:turn"),
});

const parkedFor = (id: string, runId: RunId, fields: Partial<OrchestrationV2Run> = {}) =>
  run(id, { ordinal: 3, steerWhenReadyRunId: runId, ...fields });
const turnMessages = (...ids: ReadonlyArray<string>) => [
  message("message:turn", { text: "work through the plan" }),
  ...ids.map((id) => message(`message:${id}`)),
];

const rows: ReadonlyArray<{ readonly name: string; readonly world: World } & Act> = [
  // 1. T3's own blocking waits return when a person's steer arrives.
  {
    name: "a person's steer arriving during a delegate_task wait ends it as a timeout",
    world: { runs: [target], arrives: [steer({})] },
    act: "task_wait",
    expect: ["ended"],
  },
  {
    name: "a Codex steer (read at once) arriving during the wait ends it too",
    world: { runs: [target], arrives: [steer({ status: "completed" })] },
    act: "task_wait",
    expect: ["ended"],
  },
  {
    name: "a steer still unread when the wait starts ends it at once",
    world: { runs: [target], items: [steer({})] },
    act: "task_wait",
    expect: ["ended"],
  },
  {
    name: "a steer the agent already read does not end the next wait",
    world: { runs: [target], arrives: [steer({ status: "completed", startedAt: before })] },
    act: "task_wait",
    expect: ["kept"],
  },
  {
    name: "an agent's message does not end the wait",
    world: { runs: [target], arrives: [steer({ createdBy: "agent" })] },
    act: "task_wait",
    expect: ["kept"],
  },
  {
    name: "a queued message (not a steer) does not end the wait",
    world: { runs: [target], arrives: [steer({ inputIntent: "queued_turn" })] },
    act: "task_wait",
    expect: ["kept"],
  },
  {
    name: "a scheduled task's message (not the person) does not end the wait",
    world: { runs: [target], arrives: [steer({ scheduledTaskId: "scheduled:daily" })] },
    act: "task_wait",
    expect: ["kept"],
  },
  // What the read after a cut wait says: the wake promise only where upstream made it.
  {
    name: "a task whose end does not wake the caller says to check again",
    world: { runs: [target], arrives: [steer({})] },
    act: "task_wait",
    expect: ["ended"],
    read: { status: "running" },
    next: SteerIn.STEER_ARRIVED_CHECK_AGAIN,
  },
  {
    name: "a task waiting on a question says to answer it",
    world: { runs: [target], arrives: [steer({})] },
    act: "task_wait",
    expect: ["ended"],
    read: { status: "running", hasPendingQuestion: true },
    next: SteerIn.STEER_ARRIVED_ANSWER_NEEDED,
  },
  {
    name: "a task that finished as the steer won keeps its own answer",
    world: { runs: [target], arrives: [steer({})] },
    act: "task_wait",
    expect: ["ended"],
    read: { status: "completed" },
    next: undefined,
  },
  {
    name: "a linked machine's task says why too",
    world: { runs: [target], arrives: [steer({})] },
    act: "remote_task_wait",
    reads: [
      { sameCall: true, expect: SteerIn.STEER_ARRIVED_CHECK_AGAIN },
      { sameCall: true, expect: undefined },
    ],
  },
  {
    name: "a linked machine's task waiting on a question says to answer it",
    world: { runs: [target], arrives: [steer({})] },
    act: "remote_task_wait",
    reads: [
      {
        sameCall: true,
        hasPendingQuestion: true,
        expect: SteerIn.STEER_ARRIVED_ANSWER_NEEDED,
      },
    ],
  },
  {
    name: "a later status call after a linked read failed says nothing and clears the cut",
    world: { runs: [target], arrives: [steer({})] },
    act: "remote_task_wait",
    reads: [
      { sameCall: false, expect: undefined },
      { sameCall: true, expect: undefined },
    ],
  },
  {
    name: "a cut wait whose read failed never marks the next wait",
    world: { runs: [target], arrives: [steer({})] },
    act: "task_wait",
    expect: ["ended", "kept"],
    readFails: true,
  },
  // A steer the provider dropped stays pending for the rest of its run.
  {
    name: "a steer still pending ends a wait once, not every wait after it",
    world: { runs: [target], items: [steer({})] },
    act: "task_wait",
    expect: ["ended", "kept", "kept"],
  },
  {
    name: "t3_thread_wait on the caller's own task keeps upstream's wake promise",
    world: { runs: [target], arrives: [steer({})] },
    act: "thread_wait",
    snapshot: { timedOut: true, status: "running", next: ORCHESTRATOR_MCP_RUNNING_TASK_NEXT },
    expect: SteerIn.STEER_ARRIVED_NEXT,
  },
  {
    name: "t3_thread_wait on a thread whose end does not wake the caller says to check again",
    world: { runs: [target], arrives: [steer({})] },
    act: "thread_wait",
    snapshot: { timedOut: true, status: "running" },
    expect: SteerIn.STEER_ARRIVED_CHECK_AGAIN,
  },
  {
    name: "t3_thread_wait whose thread ended meanwhile answers with its result",
    world: { runs: [target], arrives: [steer({})] },
    act: "thread_wait",
    snapshot: { timedOut: false, status: "completed" },
    expect: undefined,
  },
  {
    name: "t3_thread_wait without a steer returns its own result",
    world: { runs: [target] },
    act: "thread_wait",
    expect: undefined,
  },
  // 2. A person's steer parked for an earlier run joins the next steerable turn.
  {
    name: "a steer parked for an earlier run joins the wake turn queued ahead of it",
    world: {
      runs: [target, parkedFor("run:parked", earlier)],
      messages: turnMessages("run:parked"),
    },
    act: "turn_starts",
    expect: ["run:parked"],
  },
  {
    name: "two parked steers join in queue order",
    world: {
      runs: [
        target,
        parkedFor("run:second", earlier, { queuePosition: 2 }),
        parkedFor("run:first", earlier, { queuePosition: 1 }),
      ],
      messages: turnMessages("run:first", "run:second"),
    },
    act: "turn_starts",
    expect: ["run:first", "run:second"],
  },
  {
    name: "an earlier steer and one parked for this run join in queue order (upstream's id)",
    world: {
      runs: [
        target,
        parkedFor("run:own", running, { queuePosition: 2 }),
        parkedFor("run:first", earlier, { queuePosition: 1 }),
      ],
      messages: turnMessages("run:first", "run:own"),
    },
    act: "turn_starts",
    expect: ["run:first", "run:own"],
  },
  {
    name: "a new run that prepares takes the earlier steers, for upstream to deliver in order",
    world: {
      runs: [preparing, parkedFor("run:parked", earlier)],
      messages: turnMessages("run:parked"),
    },
    act: "run_starts",
    expect: ["run:parked"],
  },
  {
    name: "a steer parked for a run still active stays with that run",
    world: {
      runs: [
        preparing,
        run("run:earlier", { status: "running" }),
        parkedFor("run:parked", earlier),
      ],
      messages: turnMessages("run:parked"),
    },
    act: "run_starts",
    expect: [],
  },
  {
    name: "a scheduled task's parked message stays queued",
    world: {
      runs: [target, parkedFor("run:scheduled", earlier)],
      messages: [
        message("message:turn"),
        message("message:run:scheduled", { scheduledTaskId: "scheduled:daily" } as never),
      ],
    },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "a steer parked for this run is left to upstream's own delivery",
    world: { runs: [target, parkedFor("run:own", running)], messages: turnMessages("run:own") },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "a message the person queued (not a steer) stays queued",
    world: {
      runs: [target, run("run:queued", { ordinal: 3 })],
      messages: turnMessages("run:queued"),
    },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "a held queue stays held",
    world: {
      runs: [target, parkedFor("run:held", earlier, { queueHeld: true })],
      messages: turnMessages("run:held"),
    },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "a command stays queued as its own turn",
    world: {
      runs: [target, parkedFor("run:command", earlier)],
      messages: [message("message:turn"), message("message:run:command", { text: "/review" })],
    },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "an agent's parked message stays queued",
    world: {
      runs: [target, parkedFor("run:agent", earlier)],
      messages: [message("message:turn"), message("message:run:agent", { createdBy: "agent" })],
    },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "a compaction turn takes no steer",
    world: {
      runs: [target, parkedFor("run:parked", earlier)],
      messages: [message("message:turn", { text: "/compact" }), message("message:run:parked")],
    },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "a handoff write turn takes no parked steer",
    world: {
      runs: [
        {
          ...target,
          userMessageId: MessageId.make(`handoff-write:${threadId}:${earlier}:fallback`),
        },
        parkedFor("run:parked", earlier),
      ],
      messages: [
        message(`handoff-write:${threadId}:${earlier}:fallback`, { text: "Write the handoff." }),
        message("message:run:parked"),
      ],
    },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "a preparing handoff write turn takes no parked steer",
    world: {
      runs: [
        {
          ...preparing,
          userMessageId: MessageId.make(`handoff-write:${threadId}:${earlier}`),
        },
        parkedFor("run:parked", earlier),
      ],
      messages: [
        message(`handoff-write:${threadId}:${earlier}`, { text: "Write the handoff." }),
        message("message:run:parked"),
      ],
    },
    act: "run_starts",
    expect: [],
  },
  {
    name: "a restart continuation of a handoff write turn takes no parked steer",
    world: {
      runs: [
        run("run:write-orig", {
          ordinal: 1,
          status: "cancelled",
          userMessageId: MessageId.make(`handoff-write:${threadId}:${earlier}`),
        }),
        {
          ...target,
          ordinal: 2,
          restartContinuationOfRunId: RunId.make("run:write-orig"),
        },
        parkedFor("run:parked", earlier),
      ],
      messages: turnMessages("run:parked"),
    },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "a handoff run takes no parked steer",
    world: {
      runs: [
        {
          ...target,
          userMessageId: MessageId.make(`handoff:${threadId}:${earlier}`),
        },
        parkedFor("run:parked", earlier),
      ],
      messages: [
        message(`handoff:${threadId}:${earlier}`, { text: "[T3 handoff 1]" }),
        message("message:run:parked"),
      ],
    },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "a provider whose steer cancels running tools is not steered by itself",
    world: {
      runs: [target, parkedFor("run:parked", earlier)],
      messages: turnMessages("run:parked"),
      turns: capabilities(true, true),
    },
    act: "turn_starts",
    expect: [],
  },
  {
    name: "a provider that cannot steer keeps the queue",
    world: {
      runs: [target, parkedFor("run:parked", earlier)],
      messages: turnMessages("run:parked"),
      turns: capabilities(false),
    },
    act: "turn_starts",
    expect: [],
  },
];

const adaptersOf = (world: World) =>
  ProviderAdapterRegistry.ProviderAdapterRegistryV2.of({
    get: () =>
      Effect.succeed({
        getCapabilities: () => Effect.succeed(world.turns ?? capabilities(true)),
      }),
  } as never);

it.effect.each(rows)("$name", (row) =>
  Effect.gen(function* () {
    // A wait starts after `before` (a steer read earlier) and before `later` (one arriving now).
    yield* TestClock.setTime(DateTime.toEpochMillis(DateTime.makeUnsafe("2026-11-30T12:00:00Z")));
    const sent: Array<unknown> = [];
    // Each wait gets its own stream; the rows' task and thread ids keep rows apart. A later wait's
    // stream starts after the first one's arrivals, as the real cursor does.
    const waitOnce = (later = false) =>
      Effect.gen(function* () {
        const drained = yield* Deferred.make<void>();
        const world = later ? { ...row.world, arrives: [] } : row.world;
        return { drained, threads: threadsOf(world, drained, sent) };
      });
    const taskId = `task:${row.name}`;
    switch (row.act) {
      case "task_wait": {
        // Each wait reads the arriving items afresh and ends by itself only after passing them.
        const box = yield* waitOnce();
        const cuts = SteerIn.makeTaskWaitCuts(
          ThreadManagement.ThreadManagementService.of({
            ...box.threads,
            streamStoredEventsFrom: (input: never) => box.threads.streamStoredEventsFrom(input),
          } as never),
        );
        const outcomes: Array<string> = [];
        for (const [index] of row.expect.entries()) {
          if (index > 0) Object.assign(box, yield* waitOnce(true));
          const waited = yield* cuts.ends(
            threadId,
            taskId,
            Deferred.await(box.drained).pipe(Effect.as(Option.some("child result"))),
          );
          outcomes.push(Option.isNone(waited) ? "ended" : "kept");
          if (index === 0 && row.readFails === true) continue;
          // The read after a wait says why only when a steer ended it, once.
          const read = yield* cuts.note<TaskRead>(threadId, taskId, row.read ?? ownRunningTask);
          const expected =
            outcomes[index] === "kept"
              ? (row.read ?? ownRunningTask).next
              : "next" in row
                ? row.next
                : SteerIn.STEER_ARRIVED_NEXT;
          assert.equal(read.next, expected, `wait ${index + 1}`);
          assert.equal(
            (yield* cuts.note<TaskRead>(threadId, taskId, {})).next,
            undefined,
            `wait ${index + 1}, read again`,
          );
        }
        assert.deepEqual(outcomes, [...row.expect]);
        return;
      }
      case "remote_task_wait": {
        const { drained, threads } = yield* waitOnce();
        const cuts = SteerIn.makeTaskWaitCuts(threads);
        yield* cuts.ends(
          threadId,
          taskId,
          Deferred.await(drained).pipe(Effect.as(Option.some("child result"))),
        );
        for (const [index, read] of row.reads.entries()) {
          const note = cuts.remoteNote(threadId, taskId, "running", {
            hasPendingQuestion: read.hasPendingQuestion ?? false,
            pendingApproval: null,
          });
          const { next } = read.sameCall
            ? yield* note
            : yield* Fiber.join(yield* Effect.forkChild(note));
          assert.equal(next, read.expect, `read ${index + 1}`);
        }
        return;
      }
      case "thread_wait": {
        const { drained, threads } = yield* waitOnce();
        const result = yield* SteerIn.threadWait(
          { timeoutMs: 30_000, threadId: row.name },
          (input): Effect.Effect<ThreadWaitResult> =>
            input.timeoutMs === 1
              ? Effect.succeed(row.snapshot ?? { timedOut: true, status: "running" })
              : Deferred.await(drained).pipe(Effect.as({ timedOut: false, status: "completed" })),
        ).pipe(
          Effect.provideService(McpInvocationContext.McpInvocationContext, callerScope),
          Effect.provideService(ThreadManagement.ThreadManagementService, threads),
        );
        assert.equal(result.next, row.expect);
        return;
      }
      case "turn_starts":
      case "run_starts": {
        const { threads } = yield* waitOnce();
        const reactor = yield* SteerIn.make().pipe(
          Effect.provideService(ThreadManagement.ThreadManagementService, threads),
          Effect.provideService(
            ProviderAdapterRegistry.ProviderAdapterRegistryV2,
            adaptersOf(row.world),
          ),
        );
        const promoted =
          row.act === "turn_starts"
            ? yield* reactor.onTurnRunning({
                type: "provider-turn.updated",
                threadId,
                payload: { runAttemptId: attempt, status: "running" },
              } as unknown as Extract<
                OrchestrationV2DomainEvent,
                { type: "provider-turn.updated" }
              >)
            : yield* reactor.onRunStarting({
                type: "run.updated",
                threadId,
                payload: preparing,
              } as unknown as Extract<OrchestrationV2DomainEvent, { type: "run.updated" }>);
        assert.deepEqual(
          promoted,
          row.expect.map((id) => RunId.make(id)),
        );
        // One delivery per steer and turn (or run): the command id repeats on a repeated event.
        // A steer parked for this run goes under upstream's own id, so only one pass delivers it.
        const parkedForTarget = new Set(
          row.world.runs.filter((r) => r.steerWhenReadyRunId === running).map((r) => r.id),
        );
        assert.deepEqual(
          sent.map((command) => (command as { commandId: CommandId }).commandId),
          row.expect.map((id) =>
            CommandId.make(
              row.act === "run_starts"
                ? `command:fork-steer-in:${id}:${nextRun}:park`
                : parkedForTarget.has(RunId.make(id))
                  ? `command:deferred-steer:${id}:${running}:${attempt}`
                  : `command:fork-steer-in:${id}:${attempt}`,
            ),
          ),
        );
        return;
      }
    }
  }),
);

it.effect(
  "a thread's record of the waits a steer ended is forgotten after many other threads",
  () =>
    Effect.gen(function* () {
      // The steer stays pending (a dropped Claude steer): it ends each thread's first wait only.
      const world: World = { runs: [target], items: [steer({})] };
      const waitOn = (waiter: ThreadId) =>
        Effect.gen(function* () {
          const drained = yield* Deferred.make<void>();
          const cuts = SteerIn.makeTaskWaitCuts(threadsOf(world, drained, []));
          const waited = yield* cuts.ends(
            waiter,
            "task:capped",
            Deferred.await(drained).pipe(Effect.as(Option.some("child result"))),
          );
          return Option.isNone(waited) ? "ended" : "kept";
        });
      const first = ThreadId.make("thread:waited-long-ago");
      assert.deepEqual([yield* waitOn(first), yield* waitOn(first)], ["ended", "kept"]);
      for (let index = 0; index < SteerIn.MAX_WAITING_THREADS; index++) {
        yield* waitOn(ThreadId.make(`thread:other-${index}`));
      }
      // Forgotten, as after a restart: one more early return, then once again.
      assert.deepEqual([yield* waitOn(first), yield* waitOn(first)], ["ended", "kept"]);
    }),
);
