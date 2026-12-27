import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import type { SDKMessage } from "@anthropic-ai/claude-agent-sdk";
import { assert, describe, it } from "@effect/vitest";
import {
  CommandId,
  MessageId,
  ProjectId,
  ProviderSessionId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import { type OrchestrationV2Command } from "@t3tools/contracts/orchestrationV2";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { ClaudeSettings } from "@t3tools/contracts/settings";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import * as ProviderContinuationRequests from "@t3tools/provider-core/server/ProviderContinuationRequests";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import { checkpointWorkspace } from "@t3tools/provider-testing/replayWorkspace";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Queue from "effect/Queue";
import * as Schema from "effect/Schema";
import * as SqlClient from "effect/sql/SqlClient";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import { makeTurnInput } from "../orchestration-v2/Adapters/AcpAdapter.testkit.ts";
import * as ClaudeAdapter from "../orchestration-v2/Adapters/ClaudeAdapter.ts";
import * as EffectWorker from "../orchestration-v2/EffectWorker.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ProviderRuntimeRecovery from "../orchestration-v2/ProviderRuntimeRecoveryService.ts";
import * as ProviderSessionManager from "../orchestration-v2/ProviderSessionManager.ts";
import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ServerSettings from "../serverSettings.ts";

const INSTANCE = ProviderInstanceId.make(ClaudeAdapter.CLAUDE_PROVIDER);
const MODEL = { instanceId: INSTANCE, model: "claude-sonnet-4-6" } satisfies ModelSelection;
const CLAUDE_SETTINGS = Schema.decodeSync(ClaudeSettings)({});
const CONTINUE = "Continue where you left off.";
/** The longest each wait can be; a wait is at least half of it. */
const WAITS_MS = [30_000, 60_000, 120_000, 240_000, 300_000, 300_000];

/** How long Claude takes to report its MCP servers, which a turn's result waits for. */
const MCP_STATUS_DELAY = "1500 millis";

let uuidSequence = 0;
const nextUuid = () => `00000000-0000-4000-8000-${String(++uuidSequence).padStart(12, "0")}`;

/** One fake Claude process: the prompts it was sent and the frames it sends back. */
interface ClaudeProcess {
  readonly nativeThreadId: string;
  readonly prompts: Array<string>;
  readonly promptUuids: Array<string | undefined>;
  /** The next prompt cannot be handed to the process. */
  refusesPrompt: boolean;
  readonly frames: Queue.Queue<SDKMessage>;
}

const send = (process: ClaudeProcess, ...frames: ReadonlyArray<object>) =>
  Queue.offerAll(
    process.frames,
    frames.map(
      (frame) =>
        ({
          uuid: nextUuid(),
          session_id: process.nativeThreadId,
          ...frame,
        }) as unknown as SDKMessage,
    ),
  );

/** What Claude did with the last prompt it was sent. */
const lifecycle = (process: ClaudeProcess, state: string) => ({
  type: "command_lifecycle",
  command_uuid: process.promptUuids.at(-1),
  state,
});
const init = { type: "system", subtype: "init" };
/** An init after which the adapter asks for the MCP servers' status at the turn's result. */
const initWithPendingMcp = { ...init, mcp_servers: [{ name: "slow", status: "pending" }] };
const usage = {
  input_tokens: 1,
  output_tokens: 1,
  cache_creation_input_tokens: 0,
  cache_read_input_tokens: 0,
};
const result = (fields: object = {}) => ({
  type: "result",
  subtype: "success",
  duration_ms: 1,
  duration_api_ms: 1,
  is_error: false,
  num_turns: 1,
  result: "Answer.",
  stop_reason: "end_turn",
  total_cost_usd: 0,
  usage,
  modelUsage: {},
  permission_denials: [],
  terminal_reason: "completed",
  ...fields,
});
const apiError = (status: number) =>
  result({ is_error: true, api_error_status: status, result: `API Error: ${status}` });
const emptyTaskReport = result({
  num_turns: 0,
  result: "",
  origin: { kind: "task-notification" },
});
const reply = (text: string) => ({
  type: "assistant",
  message: {
    model: MODEL.model,
    id: `msg_${nextUuid()}`,
    type: "message",
    role: "assistant",
    content: [{ type: "text", text }],
    stop_reason: "end_turn",
    stop_sequence: null,
    usage,
  },
  parent_tool_use_id: null,
});

/** The reply Claude Code writes itself before the result of a failed request. */
const overloadText = {
  ...reply("API Error: 529 Overloaded"),
  message: { ...reply("API Error: 529 Overloaded").message, model: "<synthetic>" },
  error: "overloaded",
};

/**
 * A Claude adapter on fake processes. `seen` gets each prompt as Claude is sent it. With
 * `claudeHome`, each prompt is saved to that Claude home's transcript, as the CLI saves it, so a
 * later server can resume the session.
 */
const makeClaude = Effect.fn("test.makeClaude")(function* (
  seen: Queue.Queue<string>,
  processes: Array<ClaudeProcess>,
  continuationRequests?: ClaudeAdapter.ClaudeAdapterOptions["continuationRequests"],
  claudeHome?: string,
) {
  const fileSystem = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const saveToTranscript = (sessionId: string, text: string) => {
    if (claudeHome === undefined) return Effect.void;
    const projectDir = path.join(claudeHome, "projects", "workspace");
    return fileSystem
      .makeDirectory(projectDir, { recursive: true })
      .pipe(
        Effect.andThen(
          fileSystem.writeFileString(
            path.join(projectDir, `${sessionId}.jsonl`),
            `${JSON.stringify({ type: "user", message: { role: "user", content: text }, sessionId })}\n`,
            { flag: "a" },
          ),
        ),
        Effect.orDie,
      );
  };
  return yield* ClaudeAdapter.makeClaudeAdapter({
    instanceId: ClaudeAdapter.CLAUDE_DEFAULT_INSTANCE_ID,
    settings: CLAUDE_SETTINGS,
    environment: claudeHome === undefined ? {} : { CLAUDE_CONFIG_DIR: claudeHome },
    attachmentsDir: yield* fileSystem.makeTempDirectoryScoped(),
    fileSystem,
    path,
    random: yield* SecureRandom.SecureRandom,
    idAllocator: yield* IdAllocator.IdAllocatorV2,
    ...(continuationRequests === undefined ? {} : { continuationRequests }),
    queryRunner: {
      allocateSessionId: Effect.sync(nextUuid),
      open: (input) =>
        Effect.gen(function* () {
          const frames = yield* Queue.unbounded<SDKMessage>();
          const process: ClaudeProcess = {
            nativeThreadId: input.options.sessionId ?? input.options.resume ?? "",
            prompts: [],
            promptUuids: [],
            refusesPrompt: false,
            frames,
          };
          processes.push(process);
          return {
            messages: Stream.fromQueue(frames),
            offer: (message) =>
              Effect.suspend(() => {
                if (process.refusesPrompt) {
                  process.refusesPrompt = false;
                  return Effect.fail(
                    new ClaudeAdapter.ClaudeAgentSdkQueryRunnerError({
                      method: "offer",
                      cause: "refused",
                    }),
                  );
                }
                const content = message.message.content;
                const text = typeof content === "string" ? content : JSON.stringify(content);
                process.prompts.push(text);
                process.promptUuids.push(message.uuid);
                return saveToTranscript(process.nativeThreadId, text).pipe(
                  Effect.andThen(Queue.offer(seen, `prompt: ${text}`)),
                );
              }),
            setModel: () => Effect.void,
            applyFlagSettings: () => Effect.void,
            setPermissionMode: () => Effect.void,
            renameSession: () => Effect.void,
            backgroundTasks: () => Effect.succeed(false),
            mcpServerStatus: Effect.sleep(MCP_STATUS_DELAY).pipe(Effect.as([])),
            readMcpResource: () => Effect.die("unused"),
            mcpAuthenticate: () => Effect.die("unused"),
            mcpSubmitOAuthCallbackUrl: () => Effect.die("unused"),
            reconnectMcpServer: () => Effect.die("unused"),
            callMcpTool: () => Effect.die("unused"),
            listPermissionRules: Effect.die("unused"),
            stopTask: () => Effect.void,
            hasListeningServer: Effect.succeed(false),
            interrupt: Effect.void,
            // A closed process ends its stream, as the CLI's exit does.
            close: Queue.shutdown(frames),
          };
        }),
      forkSession: () => Effect.die("unused"),
      subagentLaunchToolUseId: () => Effect.succeed(null),
      subagentModel: () => Effect.succeed(null),
      assertComplete: Effect.void,
    },
  });
});

const layerAdapter = Layer.mergeAll(
  IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
  McpProviderSessions.layer,
  NodeServices.layer,
  NodeCrypto.layer,
);

/** One Claude turn, started with the prompt "Task." */
const startTurn = Effect.gen(function* () {
  const seen = yield* Queue.unbounded<string>();
  const processes: Array<ClaudeProcess> = [];
  const adapter = yield* makeClaude(seen, processes);
  const threadId = ThreadId.make("thread-claude-overload");
  const runtimePolicy = ProviderAdapter.ProviderAdapterRuntimePolicy.make({
    runtimeMode: "full-access",
    interactionMode: "default",
    cwd: "/workspace",
  });
  const runtime = yield* adapter.openSession({
    threadId,
    providerSessionId: ProviderSessionId.make("provider-session-claude-overload"),
    modelSelection: MODEL,
    runtimePolicy,
  });
  const providerThread = yield* runtime.ensureThread({
    threadId,
    modelSelection: MODEL,
    runtimePolicy,
  });
  const retries: Array<{ readonly attempt: number; readonly retryDelayMs: number | null }> = [];
  const replies = new Set<string>();
  let providerTurnId: ProviderAdapter.ProviderAdapterInterruptInput["providerTurnId"] | undefined;
  yield* runtime.events.pipe(
    Stream.runForEach((event) => {
      if (event.type === "turn_item.updated" && event.turnItem.type === "assistant_message") {
        replies.add(event.turnItem.text);
      }
      if (event.type === "provider_turn.updated") providerTurnId = event.providerTurn.id;
      if (event.type === "turn.terminal") {
        return Queue.offer(
          seen,
          event.status === "failed" ? `failed: ${event.failure.code}` : event.status,
        );
      }
      if (
        event.type === "turn_item.updated" &&
        event.turnItem.type === "error" &&
        event.turnItem.status === "running" &&
        event.turnItem.retry
      ) {
        retries.push({
          attempt: event.turnItem.retry.attempt,
          retryDelayMs: event.turnItem.retry.retryDelayMs ?? null,
        });
        return Queue.offer(seen, "waiting");
      }
      return Effect.void;
    }),
    Effect.forkScoped,
  );
  const turn = makeTurnInput({
    threadId,
    providerThread,
    instanceId: INSTANCE,
    runtimePolicy,
    now: yield* DateTime.now,
    modelSelection: MODEL,
    ordinal: 1,
  });
  yield* runtime.startTurn({ ...turn, message: { ...turn.message, text: "Task." } });
  assert.equal(yield* Queue.take(seen), "prompt: Task.");
  return {
    process: processes[0]!,
    processes,
    retries,
    replies,
    next: Queue.take(seen),
    stop: Effect.suspend(() =>
      runtime.interruptTurn({ providerThread, providerTurnId: providerTurnId! }),
    ),
    steer: (text: string) =>
      Effect.suspend(() =>
        runtime.steerTurn({
          ...turn,
          providerTurnId: providerTurnId!,
          message: { ...turn.message, messageId: MessageId.make(`message:${text}`), text },
        }),
      ),
  };
});

describe("Claude overload (529)", () => {
  it.effect("continues after growing waits, and fails once the tries are used up", () =>
    Effect.gen(function* () {
      const turn = yield* startTurn;
      for (const wait of WAITS_MS) {
        yield* send(turn.process, init, overloadText, apiError(529));
        assert.equal(yield* turn.next, "waiting");
        const delay = turn.retries.at(-1)?.retryDelayMs ?? 0;
        assert.isAtLeast(delay, wait / 2);
        assert.isAtMost(delay, wait);
        const sent = turn.process.prompts.length;
        yield* TestClock.adjust(delay - 1);
        assert.lengthOf(turn.process.prompts, sent);
        yield* TestClock.adjust(1);
        assert.equal(yield* turn.next, `prompt: ${CONTINUE}`);
      }
      assert.deepEqual(
        turn.retries.map((retry) => retry.attempt),
        WAITS_MS.map((_, index) => index + 1),
      );
      // Claude Code's error text shows only once nothing is tried any more.
      assert.deepEqual([...turn.replies], []);
      yield* send(turn.process, init, overloadText, apiError(529));
      assert.equal(yield* turn.next, "failed: api_error_529");
      assert.deepEqual([...turn.replies], ["API Error: 529 Overloaded"]);
      // The user's prompt went out once.
      assert.deepEqual(turn.process.prompts, ["Task.", ...WAITS_MS.map(() => CONTINUE)]);
    }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );

  it.effect("a Stop during the wait ends the turn and nothing is sent later", () =>
    Effect.gen(function* () {
      const turn = yield* startTurn;
      yield* send(turn.process, init, apiError(529));
      assert.equal(yield* turn.next, "waiting");
      yield* turn.stop;
      assert.equal(yield* turn.next, "interrupted");
      yield* TestClock.adjust("10 minutes");
      assert.deepEqual(
        turn.processes.map((process) => process.prompts),
        [["Task."]],
      );
    }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );

  it.effect("a message sent into the wait is the next try itself", () =>
    Effect.gen(function* () {
      const turn = yield* startTurn;
      yield* send(turn.process, init, apiError(529));
      assert.equal(yield* turn.next, "waiting");
      yield* turn.steer("Also this.");
      assert.equal(yield* turn.next, "prompt: Also this.");
      // Claude works on it past the end of the wait.
      yield* send(turn.process, init);
      yield* TestClock.adjust("1 minute");
      yield* send(turn.process, reply("Both done."), result());
      assert.equal(yield* turn.next, "completed");
      yield* TestClock.adjust("10 minutes");
      assert.deepEqual(turn.process.prompts, ["Task.", "Also this."]);
    }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );

  it.effect.each(["message", "background task's report"] as const)(
    "a %s answered just before the wait ends gets no continue prompt after it",
    (trigger) =>
      Effect.gen(function* () {
        const turn = yield* startTurn;
        yield* send(turn.process, initWithPendingMcp, apiError(529));
        assert.equal(yield* turn.next, "waiting");
        if (trigger === "message") {
          yield* turn.steer("Also this.");
          assert.equal(yield* turn.next, "prompt: Also this.");
          yield* send(turn.process, lifecycle(turn.process, "started"));
        }
        yield* TestClock.adjust((turn.retries[0]?.retryDelayMs ?? 0) - 1_000);
        yield* send(
          turn.process,
          initWithPendingMcp,
          reply("All done."),
          result(trigger === "message" ? {} : { origin: { kind: "task-notification" } }),
        );
        // The wait ends while the adapter still works on that result.
        yield* TestClock.adjust("1 second");
        yield* TestClock.adjust("1 second");
        assert.equal(yield* turn.next, "completed");
        yield* TestClock.adjust("10 minutes");
        assert.deepEqual(
          turn.process.prompts,
          trigger === "message" ? ["Task.", "Also this."] : ["Task."],
        );
      }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );

  it.effect("a Stop goes through while the ended wait is held up by a frame in work", () =>
    Effect.gen(function* () {
      const turn = yield* startTurn;
      yield* send(turn.process, initWithPendingMcp, apiError(529));
      assert.equal(yield* turn.next, "waiting");
      yield* TestClock.adjust((turn.retries[0]?.retryDelayMs ?? 0) - 1_000);
      yield* send(turn.process, initWithPendingMcp, reply("All done."), result());
      yield* TestClock.adjust("1 second");
      const stop = yield* turn.stop.pipe(Effect.forkChild({ startImmediately: true }));
      yield* TestClock.adjust("1 second");
      yield* Fiber.join(stop);
      assert.equal(yield* turn.next, "interrupted");
      yield* TestClock.adjust("10 minutes");
      assert.deepEqual(turn.process.prompts, ["Task."]);
    }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );

  it.effect.each(["cancelled", "discarded", "refused"])(
    "a message sent into the wait that Claude %s unread does not lose the next try",
    (state) =>
      Effect.gen(function* () {
        const turn = yield* startTurn;
        yield* send(turn.process, init, apiError(529));
        assert.equal(yield* turn.next, "waiting");
        yield* turn.steer("Also this.");
        assert.equal(yield* turn.next, "prompt: Also this.");
        yield* send(turn.process, lifecycle(turn.process, state));
        yield* TestClock.adjust("1 minute");
        assert.equal(yield* turn.next, `prompt: ${CONTINUE}`);
        yield* send(turn.process, init, reply("Done."), result());
        assert.equal(yield* turn.next, "completed");
        assert.deepEqual(turn.process.prompts, ["Task.", "Also this.", CONTINUE]);
      }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );

  it.effect("a message that could not be sent into the wait does not lose the next try", () =>
    Effect.gen(function* () {
      const turn = yield* startTurn;
      yield* send(turn.process, init, apiError(529));
      assert.equal(yield* turn.next, "waiting");
      turn.process.refusesPrompt = true;
      yield* Effect.flip(turn.steer("Also this."));
      yield* TestClock.adjust("1 minute");
      assert.equal(yield* turn.next, `prompt: ${CONTINUE}`);
    }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );

  // Older Claude Code versions do not say which prompt a result answers.
  it.effect.each([{ names: true }, { names: false }])(
    "a message sent into the wait that fails on a 529 too gets the next try (named: $names)",
    ({ names }) =>
      Effect.gen(function* () {
        const turn = yield* startTurn;
        const answered = () =>
          names ? { user_message_uuids: turn.process.promptUuids.slice(-1) } : {};
        yield* send(turn.process, init, { ...apiError(529), ...answered() });
        assert.equal(yield* turn.next, "waiting");
        yield* turn.steer("Also this.");
        assert.equal(yield* turn.next, "prompt: Also this.");
        yield* send(turn.process, init, { ...apiError(529), ...answered() });
        assert.equal(yield* turn.next, "waiting");
        yield* TestClock.adjust("1 minute");
        assert.equal(yield* turn.next, `prompt: ${CONTINUE}`);
        yield* send(turn.process, init, reply("Both done."), { ...result(), ...answered() });
        assert.equal(yield* turn.next, "completed");
        assert.deepEqual(turn.process.prompts, ["Task.", "Also this.", CONTINUE]);
      }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );

  it.effect("a message Claude has yet to read is still the next try after a task's report", () =>
    Effect.gen(function* () {
      const turn = yield* startTurn;
      yield* send(turn.process, init, apiError(529));
      assert.equal(yield* turn.next, "waiting");
      yield* turn.steer("Also this.");
      assert.equal(yield* turn.next, "prompt: Also this.");
      yield* send(turn.process, init, emptyTaskReport);
      yield* TestClock.adjust("1 minute");
      yield* send(turn.process, lifecycle(turn.process, "started"));
      yield* TestClock.adjust("1 minute");
      yield* send(turn.process, init, reply("Both done."), result());
      assert.equal(yield* turn.next, "completed");
      assert.deepEqual(turn.process.prompts, ["Task.", "Also this."]);
    }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );

  it.effect("a background task's report during the wait does not lose the next try", () =>
    Effect.gen(function* () {
      const turn = yield* startTurn;
      yield* send(turn.process, init, apiError(529));
      assert.equal(yield* turn.next, "waiting");
      // Claude Code starts and ends an empty turn of its own; it settles nothing.
      yield* send(turn.process, init, emptyTaskReport);
      yield* TestClock.adjust("1 minute");
      assert.equal(yield* turn.next, `prompt: ${CONTINUE}`);
      yield* send(turn.process, init, reply("Done."), result());
      assert.equal(yield* turn.next, "completed");
    }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );

  it.effect.each([
    { status: 429, code: "api_error_429" },
    { status: 500, code: "api_error_500" },
  ])("a $status still fails at once", ({ status, code }) =>
    Effect.gen(function* () {
      const turn = yield* startTurn;
      yield* send(turn.process, init, { ...apiError(status), terminal_reason: "api_error" });
      assert.equal(yield* turn.next, `failed: ${code}`);
      yield* TestClock.adjust("10 minutes");
      assert.deepEqual(turn.process.prompts, ["Task."]);
    }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );
});

/** A real orchestrator on the fake Claude. `seen` also gets each wait and each ended run. */
const withOrchestrator = <A, E, R>(
  name: string,
  use: (input: {
    readonly cwd: string;
    readonly processes: Array<ClaudeProcess>;
    readonly next: Effect.Effect<string>;
  }) => Effect.Effect<A, E, R>,
  options: Parameters<typeof ProviderReplayHarness.layerWithRegistry>[2] = {},
  workspace = checkpointWorkspace(name),
  claudeHome?: string,
) =>
  Effect.gen(function* () {
    const cwd = yield* workspace;
    const seen = yield* Queue.unbounded<string>();
    const processes: Array<ClaudeProcess> = [];
    // Without the orchestrator's own queue, a turn Claude starts by itself never gets a run.
    const registry = Layer.unwrap(
      Effect.gen(function* () {
        const requests = yield* ProviderContinuationRequests.ProviderContinuationRequests;
        return ProviderAdapterRegistry.layerSingle(
          yield* makeClaude(seen, processes, requests, claudeHome),
        );
      }),
    ).pipe(
      Layer.provide(
        Layer.mergeAll(
          IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
          NodeServices.layer,
          NodeCrypto.layer,
        ),
      ),
    );
    return yield* Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const ended = new Set<string>();
      yield* orchestrator.streamDomainEvents.pipe(
        Stream.runForEach((event) => {
          if (
            event.type === "turn-item.updated" &&
            event.payload.type === "error" &&
            event.payload.status === "running" &&
            event.payload.retry
          ) {
            return Queue.offer(seen, "waiting");
          }
          if (
            event.type !== "run.updated" ||
            (event.payload.status !== "failed" && event.payload.status !== "completed") ||
            ended.has(event.payload.id)
          ) {
            return Effect.void;
          }
          ended.add(event.payload.id);
          return Queue.offer(seen, `run ${event.payload.status}`);
        }),
        Effect.forkScoped({ startImmediately: true }),
      );
      return yield* use({ cwd, processes, next: Queue.take(seen) });
    }).pipe(
      Effect.provide(
        ProviderReplayHarness.layerWithRegistry(
          { name, runtimePolicyOverride: { cwd } },
          registry,
          { ...options },
        ),
      ),
    );
  }).pipe(Effect.scoped, Effect.provide(layerAdapter));

const createThread = Effect.fn("test.createThread")(function* (threadId: ThreadId, cwd: string) {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  yield* orchestrator.dispatch({
    type: "thread.create",
    commandId: CommandId.make(`create:${threadId}`),
    threadId,
    projectId: ProjectId.make("project:claude-overload"),
    title: "Overload",
    modelSelection: MODEL,
    runtimeMode: "full-access",
    interactionMode: "default",
    branch: null,
    worktreePath: cwd,
    createdBy: "user",
    creationSource: "web",
  });
});

const sendMessage = Effect.fn("test.sendMessage")(function* (
  threadId: ThreadId,
  text: string,
  mode: "start_immediately" | "queue_after_active",
  from: Pick<
    Extract<OrchestrationV2Command, { readonly type: "message.dispatch" }>,
    "createdBy" | "creationSource"
  > = { createdBy: "user", creationSource: "web" },
) {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  yield* orchestrator.dispatch({
    type: "message.dispatch",
    commandId: CommandId.make(`send:${text}`),
    threadId,
    messageId: MessageId.make(`message:${text}`),
    text,
    attachments: [],
    ...from,
    dispatchMode: { type: mode },
  });
});

describe("Claude overload (529) on the orchestrator", () => {
  it.effect("delivers the user's queued messages in order once Claude answers again", () =>
    withOrchestrator("claude-overload-queue", ({ cwd, processes, next }) =>
      Effect.gen(function* () {
        const threadId = ThreadId.make("thread:claude-overload-queue");
        yield* createThread(threadId, cwd);
        yield* sendMessage(threadId, "First.", "start_immediately");
        assert.equal(yield* next, "prompt: First.");
        yield* sendMessage(threadId, "Second.", "queue_after_active");
        yield* sendMessage(threadId, "Third.", "queue_after_active");
        const claude = processes[0]!;
        yield* send(claude, init, apiError(529));
        assert.equal(yield* next, "waiting");
        yield* TestClock.adjust("30 seconds");
        assert.equal(yield* next, `prompt: ${CONTINUE}`);
        for (const following of ["prompt: Second.", "prompt: Third."]) {
          yield* send(claude, init, reply("Done."), result());
          assert.equal(yield* next, "run completed");
          assert.equal(yield* next, following);
        }
        yield* send(claude, init, reply("Done."), result());
        assert.equal(yield* next, "run completed");
        assert.deepEqual(
          processes.flatMap((process) => process.prompts),
          ["First.", CONTINUE, "Second.", "Third."],
        );
      }),
    ),
  );

  it.effect("a delegated child goes on by itself, and its parent hears only the result", () =>
    withOrchestrator("claude-overload-child", ({ cwd, processes, next }) =>
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const parentThreadId = ThreadId.make("thread:claude-overload-parent");
        yield* createThread(parentThreadId, cwd);
        yield* sendMessage(parentThreadId, "Delegate.", "start_immediately");
        assert.equal(yield* next, "prompt: Delegate.");
        const parentRun = (yield* orchestrator.getThreadProjection(parentThreadId)).runs[0]!;
        yield* orchestrator.dispatch({
          type: "delegated_task.request",
          commandId: CommandId.make("delegate"),
          parentThreadId,
          parentRunId: parentRun.id,
          parentNodeId: parentRun.rootNodeId!,
          task: "Child task.",
          modelSelection: MODEL,
          runtimeMode: "full-access",
          interactionMode: "default",
          completionWake: "always",
          createdBy: "agent",
          creationSource: "mcp",
        });
        assert.include(yield* next, "Child task.");
        const child = processes[1]!;
        const childOfParent = orchestrator
          .getThreadProjection(parentThreadId)
          .pipe(Effect.map((parent) => parent.subagents[0]));
        yield* send(child, init, apiError(529));
        assert.equal(yield* next, "waiting");
        // The parent's turn ends during the wait, so only the child's report can wake it.
        yield* send(processes[0]!, init, reply("Delegated."), result());
        assert.equal(yield* next, "run completed");
        assert.equal((yield* childOfParent)?.status, "running");
        yield* TestClock.adjust("30 seconds");
        assert.equal(yield* next, `prompt: ${CONTINUE}`);
        assert.equal((yield* childOfParent)?.status, "running");
        yield* send(child, init, reply("Child report."), result());
        assert.equal(yield* next, "run completed");
        assert.include(yield* next, "Child report.");
        assert.lengthOf(processes[0]!.prompts, 2);
        const told = yield* childOfParent;
        assert.equal(told?.status, "completed");
        assert.equal(told?.result, "Child report.");
      }),
    ),
  );

  it.effect("a turn Claude started by itself goes on too", () =>
    withOrchestrator("claude-overload-wake", ({ cwd, processes, next }) =>
      Effect.gen(function* () {
        const threadId = ThreadId.make("thread:claude-overload-wake");
        yield* createThread(threadId, cwd);
        yield* sendMessage(threadId, "First.", "start_immediately");
        assert.equal(yield* next, "prompt: First.");
        const claude = processes[0]!;
        yield* send(claude, init, reply("Done."), result());
        assert.equal(yield* next, "run completed");
        yield* send(claude, init, reply("The task ended."), {
          ...apiError(529),
          origin: { kind: "task-notification" },
        });
        assert.equal(yield* next, "waiting");
        yield* TestClock.adjust("30 seconds");
        assert.equal(yield* next, `prompt: ${CONTINUE}`);
        yield* send(claude, init, reply("Done."), result());
        assert.equal(yield* next, "run completed");
      }),
    ),
  );

  it.effect.each(["stop", "crash"] as const)(
    "a server %s during the wait: the run goes on, and the user's queued message is kept, held",
    (ending) =>
      Effect.gen(function* () {
        const path = yield* Path.Path;
        const directory = yield* (yield* FileSystem.FileSystem).makeTempDirectoryScoped();
        const database = (file: string) =>
          SqlitePersistence.layerFromPath(path.join(directory, file)).pipe(
            Layer.provide(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
          );
        const databaseLayer = database("state.sqlite");
        const workspace = Effect.succeed(yield* checkpointWorkspace("claude-overload-restart"));
        // Both servers share one Claude home, as a restarted server does.
        const claudeHome = path.join(directory, "claude-home");
        const threadId = ThreadId.make("thread:claude-overload-restart");
        yield* withOrchestrator(
          "claude-overload-before-restart",
          ({ cwd, processes, next }) =>
            Effect.gen(function* () {
              const worker = yield* EffectWorker.runDaemon.pipe(Effect.forkScoped);
              yield* createThread(threadId, cwd);
              yield* sendMessage(threadId, "First.", "start_immediately");
              assert.equal(yield* next, "prompt: First.");
              yield* sendMessage(threadId, "Second.", "queue_after_active");
              yield* sendMessage(threadId, "From an agent.", "queue_after_active", {
                createdBy: "agent",
                creationSource: "mcp",
              });
              yield* send(processes[0]!, init, apiError(529));
              assert.equal(yield* next, "waiting");
              if (ending === "crash") {
                // What a crash leaves: closing this server's layers would first record its exit.
                yield* Effect.gen(function* () {
                  const sql = yield* SqlClient.SqlClient;
                  yield* sql`VACUUM INTO ${path.join(directory, "crash.sqlite")}`;
                }).pipe(Effect.provide(databaseLayer));
                return;
              }
              // The steps of the server's own shutdown, in its order.
              yield* Fiber.interrupt(worker);
              const recovery = yield* ProviderRuntimeRecovery.make.pipe(
                Effect.provide(
                  Layer.merge(
                    ServerSettings.layerTest({ continueThreadsAfterServerUpdate: true }),
                    // The same database: recovery also reads it directly.
                    ProjectionStore.layer.pipe(Layer.provideMerge(databaseLayer)),
                  ),
                ),
              );
              yield* recovery.prepareForShutdown;
              yield* (yield* ProviderSessionManager.ProviderSessionManagerV2).shutdown;
              yield* recovery.reconcile("shutdown");
            }),
          { databaseLayer, runEffectWorker: false },
          workspace,
          claudeHome,
        );
        yield* withOrchestrator(
          "claude-overload-after-restart",
          ({ processes, next }) =>
            Effect.gen(function* () {
              const orchestrator = yield* Orchestrator.OrchestratorV2;
              const queued = orchestrator
                .getThreadProjection(threadId)
                .pipe(
                  Effect.map(({ runs }) =>
                    runs
                      .filter((run) => run.status === "queued")
                      .map((run) => ({ message: run.userMessageId, held: run.queueHeld })),
                  ),
                );
              const resumed = yield* next;
              assert.match(resumed, /^prompt: .*Continue where you left off\./s);
              assert.notInclude(resumed, "First.");
              const claude = processes[0]!;
              // Still overloaded: the new server waits and continues like the old one.
              yield* send(claude, init, apiError(529));
              assert.equal(yield* next, "waiting");
              yield* TestClock.adjust("30 seconds");
              assert.equal(yield* next, `prompt: ${CONTINUE}`);
              yield* send(claude, init, reply("Done."), result());
              assert.equal(yield* next, "run completed");
              assert.include(yield* next, "From an agent.");
              yield* send(claude, init, reply("Done."), result());
              assert.equal(yield* next, "run completed");
              // Every restart holds what the user had queued until the user sends something.
              assert.deepEqual(yield* queued, [
                { message: MessageId.make("message:Second."), held: true },
              ]);
              yield* sendMessage(threadId, "Third.", "queue_after_active");
              for (const following of ["Second.", "Third."]) {
                assert.equal(yield* next, `prompt: ${following}`);
                yield* send(claude, init, reply("Done."), result());
                assert.equal(yield* next, "run completed");
              }
              assert.lengthOf(processes, 1);
              assert.lengthOf(claude.prompts, 5);
            }),
          {
            databaseLayer: ending === "crash" ? database("crash.sqlite") : databaseLayer,
            recoverOnStartup: true,
            continueThreadsAfterServerUpdate: true,
          },
          workspace,
          claudeHome,
        );
      }).pipe(Effect.scoped, Effect.provide(layerAdapter)),
  );
});
