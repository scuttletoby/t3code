import { assert, it } from "@effect/vitest";
import {
  CommandId,
  EnvironmentId,
  MessageId,
  ProviderInstanceId,
  ProviderSessionId,
  ProviderThreadId,
  RunAttemptId,
  RunId,
  ThreadId,
  type OrchestrationV2Command,
  type OrchestrationV2ConversationMessage,
  type OrchestrationV2DomainEvent,
  type OrchestrationV2Run,
  type OrchestrationV2StoredEvent,
  type OrchestrationV2TurnItem,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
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
  readonly next?: string;
}
interface ThreadWaitResult {
  readonly timedOut: boolean;
  readonly status: string;
  readonly next?: string;
}

type Act =
  /** `delegate_task` wait: did it end as a timeout (`ended`) or with its own result (`kept`)? */
  | { readonly act: "task_wait"; readonly expect: "ended" | "kept" }
  /** `t3_thread_wait`: the `next` the agent reads. */
  | { readonly act: "thread_wait"; readonly expect: string | undefined }
  /** A turn of `target` starts: the queued runs promoted into it. */
  | { readonly act: "turn_starts"; readonly expect: ReadonlyArray<string> };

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
    expect: "ended",
  },
  {
    name: "a Codex steer (read at once) arriving during the wait ends it too",
    world: { runs: [target], arrives: [steer({ status: "completed" })] },
    act: "task_wait",
    expect: "ended",
  },
  {
    name: "a steer still unread when the wait starts ends it at once",
    world: { runs: [target], items: [steer({})] },
    act: "task_wait",
    expect: "ended",
  },
  {
    name: "a steer the agent already read does not end the next wait",
    world: { runs: [target], arrives: [steer({ status: "completed", startedAt: before })] },
    act: "task_wait",
    expect: "kept",
  },
  {
    name: "an agent's message does not end the wait",
    world: { runs: [target], arrives: [steer({ createdBy: "agent" })] },
    act: "task_wait",
    expect: "kept",
  },
  {
    name: "a queued message (not a steer) does not end the wait",
    world: { runs: [target], arrives: [steer({ inputIntent: "queued_turn" })] },
    act: "task_wait",
    expect: "kept",
  },
  {
    name: "t3_thread_wait ends with a 1 ms read and says why",
    world: { runs: [target], arrives: [steer({})] },
    act: "thread_wait",
    expect: SteerIn.STEER_ARRIVED_NEXT,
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

it.effect.each(rows)("$name", (row) =>
  Effect.gen(function* () {
    // A wait starts after `before` (a steer read earlier) and before `later` (one arriving now).
    yield* TestClock.setTime(DateTime.toEpochMillis(DateTime.makeUnsafe("2026-11-30T12:00:00Z")));
    const drained = yield* Deferred.make<void>();
    const sent: Array<unknown> = [];
    const threads = threadsOf(row.world, drained, sent);
    switch (row.act) {
      case "task_wait": {
        // The wait ends by itself only after the arriving items were read and passed over.
        const cuts = SteerIn.makeTaskWaitCuts(threads);
        const waited = yield* cuts.ends(
          threadId,
          "task:1",
          Deferred.await(drained).pipe(Effect.as(Option.some("child result"))),
        );
        assert.equal(Option.isNone(waited) ? "ended" : "kept", row.expect);
        // The read after the wait says why only when a steer ended it, once.
        const read = yield* cuts.note<TaskRead>(threadId, "task:1", {});
        assert.equal(read.next, row.expect === "ended" ? SteerIn.STEER_ARRIVED_NEXT : undefined);
        assert.isUndefined((yield* cuts.note<TaskRead>(threadId, "task:1", {})).next);
        return;
      }
      case "thread_wait": {
        const result = yield* SteerIn.threadWait(
          { timeoutMs: 30_000 },
          (input): Effect.Effect<ThreadWaitResult> =>
            input.timeoutMs === 1
              ? Effect.succeed({ timedOut: true, status: "running" })
              : Deferred.await(drained).pipe(Effect.as({ timedOut: false, status: "completed" })),
        ).pipe(
          Effect.provideService(McpInvocationContext.McpInvocationContext, callerScope),
          Effect.provideService(ThreadManagement.ThreadManagementService, threads),
        );
        assert.equal(result.next, row.expect);
        return;
      }
      case "turn_starts": {
        const reactor = yield* SteerIn.make().pipe(
          Effect.provideService(ThreadManagement.ThreadManagementService, threads),
        );
        const promoted = yield* reactor.onTurnRunning({
          type: "provider-turn.updated",
          threadId,
          payload: { runAttemptId: attempt, status: "running" },
        } as unknown as Extract<OrchestrationV2DomainEvent, { type: "provider-turn.updated" }>);
        assert.deepEqual(
          promoted,
          row.expect.map((id) => RunId.make(id)),
        );
        // One delivery per steer and turn: the command id repeats on a repeated event.
        assert.deepEqual(
          sent.map((command) => (command as { commandId: CommandId }).commandId),
          row.expect.map((id) => CommandId.make(`command:fork-steer-in:${id}:${attempt}`)),
        );
        return;
      }
    }
  }),
);
