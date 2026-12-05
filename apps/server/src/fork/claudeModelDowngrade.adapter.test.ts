import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import type { SDKMessage } from "@anthropic-ai/claude-agent-sdk";
import { assert, describe, it } from "@effect/vitest";
import {
  ClaudeSettings,
  type ModelSelection,
  ProviderInstanceId,
  ProviderSessionId,
  ThreadId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Queue from "effect/Queue";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import { makeTurnInput } from "../orchestration-v2/Adapters/AcpAdapterV2.testkit.ts";
import * as ClaudeAdapterV2 from "../orchestration-v2/Adapters/ClaudeAdapterV2.ts";
import * as ServerSettingsService from "../serverSettings.ts";

const INSTANCE = ProviderInstanceId.make(ClaudeAdapterV2.CLAUDE_PROVIDER);
const MODEL = { instanceId: INSTANCE, model: "claude-sonnet-4-6" } satisfies ModelSelection;
const CLAUDE_SETTINGS = Schema.decodeSync(ClaudeSettings)({});
const POLICY = ProviderAdapter.ProviderAdapterV2RuntimePolicy.make({
  runtimeMode: "full-access",
  interactionMode: "default",
  cwd: "/workspace",
});
const NATIVE_THREAD = "native-thread-model-downgrade";

let uuidSequence = 0;
const nextUuid = () => `00000000-0000-4000-8000-${String(++uuidSequence).padStart(12, "0")}`;

const usage = {
  input_tokens: 1,
  output_tokens: 1,
  cache_creation_input_tokens: 0,
  cache_read_input_tokens: 0,
};

const frame = (value: object) =>
  ({ uuid: nextUuid(), session_id: NATIVE_THREAD, ...value }) as unknown as SDKMessage;

const reply = (model: string, stopReason: string | null = "end_turn") =>
  frame({
    type: "assistant",
    message: {
      model,
      id: `msg_${nextUuid()}`,
      type: "message",
      role: "assistant",
      content: [{ type: "text", text: "Answer." }],
      stop_reason: stopReason,
      stop_sequence: null,
      usage,
    },
    parent_tool_use_id: null,
  });

const result = () =>
  frame({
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
  });

const fallbackNotice = frame({
  type: "system",
  subtype: "model_refusal_fallback",
  trigger: "refusal",
  direction: "retry",
  scope: "session",
  original_model: "claude-sonnet-4-6",
  fallback_model: "claude-opus-4-8",
  request_id: null,
  api_refusal_category: "cyber",
  content: "Switched to Opus 4.8 after a refusal.",
});

const noFallbackNotice = frame({
  type: "system",
  subtype: "model_refusal_no_fallback",
  original_model: "claude-sonnet-4-6",
  request_id: null,
  api_refusal_category: "cyber",
  content: "Claude's safeguards declined this request.",
});

type Terminal = Extract<ProviderAdapter.ProviderAdapterV2Event, { type: "turn.terminal" }>;

/**
 * Runs one turn per entry of `turns` on one thread, each sending its frames; returns each turn's
 * terminal event, the processes opened and the models T3 set live. The stop is never confirmed,
 * so a turn settles on its result and the live process stays for the next turn.
 */
const runTurns = (
  turns: ReadonlyArray<{
    readonly frames: ReadonlyArray<SDKMessage>;
    readonly model?: ModelSelection;
  }>,
) =>
  Effect.gen(function* () {
    const processes: Array<Queue.Queue<SDKMessage>> = [];
    const setModels: Array<string | undefined> = [];
    const adapter = yield* ClaudeAdapterV2.makeClaudeAdapterV2({
      instanceId: ClaudeAdapterV2.CLAUDE_DEFAULT_INSTANCE_ID,
      settings: CLAUDE_SETTINGS,
      environment: {},
      attachmentsDir: yield* (yield* FileSystem.FileSystem).makeTempDirectoryScoped(),
      fileSystem: yield* FileSystem.FileSystem,
      path: yield* Path.Path,
      random: yield* SecureRandom.SecureRandom,
      idAllocator: yield* IdAllocator.IdAllocatorV2,
      queryRunner: {
        allocateSessionId: Effect.succeed(NATIVE_THREAD),
        open: () =>
          Effect.gen(function* () {
            const messages = yield* Queue.unbounded<SDKMessage>();
            processes.push(messages);
            return {
              messages: Stream.fromQueue(messages),
              offer: () => Effect.void,
              setModel: (model: string | undefined) =>
                Effect.sync(() => void setModels.push(model)),
              applyFlagSettings: () => Effect.void,
              setPermissionMode: () => Effect.void,
              renameSession: () => Effect.void,
              backgroundTasks: () => Effect.succeed(false),
              mcpServerStatus: Effect.succeed([]),
              readMcpResource: () => Effect.die("unused"),
              mcpAuthenticate: () => Effect.die("unused"),
              mcpSubmitOAuthCallbackUrl: () => Effect.die("unused"),
              reconnectMcpServer: () => Effect.die("unused"),
              callMcpTool: () => Effect.die("unused"),
              listPermissionRules: Effect.die("unused"),
              stopTask: () => Effect.void,
              interrupt: Effect.never,
              close: Effect.void,
            };
          }),
        forkSession: () => Effect.die("unused"),
        subagentLaunchToolUseId: () => Effect.succeed(null),
        subagentModel: () => Effect.succeed(null),
        assertComplete: Effect.void,
      },
    });
    const threadId = ThreadId.make("thread-model-downgrade");
    const firstModel = turns[0]?.model ?? MODEL;
    const runtime = yield* adapter.openSession({
      threadId,
      providerSessionId: ProviderSessionId.make("provider-session-model-downgrade"),
      modelSelection: firstModel,
      runtimePolicy: POLICY,
    });
    const providerThread = yield* runtime.ensureThread({
      threadId,
      modelSelection: firstModel,
      runtimePolicy: POLICY,
    });
    const terminals = yield* Queue.unbounded<Terminal>();
    yield* runtime.events.pipe(
      Stream.filter((event): event is Terminal => event.type === "turn.terminal"),
      Stream.runForEach((event) => Queue.offer(terminals, event)),
      Effect.forkScoped,
    );
    const settled: Array<Terminal> = [];
    for (const [index, turn] of turns.entries()) {
      yield* runtime.startTurn(
        makeTurnInput({
          threadId,
          providerThread,
          instanceId: INSTANCE,
          runtimePolicy: POLICY,
          now: yield* DateTime.now,
          modelSelection: turn.model ?? MODEL,
          ordinal: index + 1,
        }),
      );
      for (const message of [...turn.frames, result()]) {
        yield* Queue.offer(processes.at(-1)!, message);
      }
      settled.push(yield* Queue.take(terminals));
    }
    return { settled, processes: processes.length, setModels };
  }).pipe(
    Effect.scoped,
    Effect.provide(
      Layer.mergeAll(
        IdAllocator.layer,
        McpProviderSessions.layer,
        NodeServices.layer,
        NodeCrypto.layer,
        ServerSettingsService.layerTest({}),
      ),
    ),
  );

const failureOf = (terminal: Terminal | undefined) =>
  terminal?.status === "failed" ? terminal.failure : undefined;

describe("Claude model downgrade refusal", () => {
  it("turns Claude Code's refusal fallback off in every query's env", () => {
    for (const environment of [{ KEPT: "1" }, undefined]) {
      const options = ClaudeAdapterV2.makeClaudeQueryOptions({
        modelSelection: MODEL,
        nativeThreadId: NATIVE_THREAD,
        resume: false,
        cwd: "/workspace",
        ...(environment === undefined ? {} : { environment }),
      });
      assert.equal(options.env?.CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK, "1");
      if (environment !== undefined) assert.equal(options.env?.KEPT, "1");
    }
  });

  it.effect("fails the run on a refusal fallback and asks for the model again next turn", () =>
    Effect.gen(function* () {
      const run = yield* runTurns([
        { frames: [reply("claude-sonnet-4-6", "refusal"), fallbackNotice] },
        { frames: [reply("claude-sonnet-4-6")] },
      ]);
      const failure = failureOf(run.settled[0]);
      assert.equal(failure?.code, "model_downgrade_refused");
      assert.include(failure?.message, "Refused: model downgrade");
      assert.include(failure?.message, "claude-sonnet-4-6");
      assert.include(failure?.message, "claude-opus-4-8");
      assert.include(failure?.message, "cyber");
      // Resumable: the same process takes the requested model again and the turn completes.
      assert.equal(run.processes, 1);
      assert.deepEqual(run.setModels, ["claude-sonnet-4-6"]);
      assert.equal(run.settled[1]?.status, "completed");
    }),
  );

  it.effect("fails the run when a reply after a refusal comes from another model", () =>
    Effect.gen(function* () {
      const run = yield* runTurns([
        { frames: [reply("claude-sonnet-4-6", "refusal"), reply("claude-opus-4-8")] },
      ]);
      const failure = failureOf(run.settled[0]);
      assert.equal(failure?.code, "model_downgrade_refused");
      assert.include(failure?.message, "claude-opus-4-8");
    }),
  );

  it.effect.each([
    {
      name: "a dated id of the requested model",
      model: undefined,
      reported: "claude-sonnet-4-6-20251117",
    },
    { name: "a CLI notice from <synthetic>", model: undefined, reported: "<synthetic>" },
    { name: "a [1m] request", model: "claude-opus-5-5[1m]", reported: "claude-opus-5-5" },
    { name: "an alias request", model: "opus", reported: "claude-opus-5-5" },
    { name: "a gateway id the catalog does not know", model: undefined, reported: "gw-model-x" },
    { name: "no root reply", model: undefined, reported: undefined },
  ])("completes a run after a blocked one for $name", ({ model, reported }) =>
    Effect.gen(function* () {
      const selection = model === undefined ? MODEL : { instanceId: INSTANCE, model };
      const run = yield* runTurns([
        // A refusal on the process first, so the next reply is compared.
        { model: selection, frames: [reply(reported ?? "<synthetic>", "refusal")] },
        { model: selection, frames: reported === undefined ? [] : [reply(reported)] },
      ]);
      assert.equal(failureOf(run.settled[0])?.code, "model_refused");
      assert.equal(run.settled[1]?.status, "completed");
    }),
  );

  it.effect.each([
    { name: "a no-fallback refusal notice", refusal: noFallbackNotice, category: "cyber" },
    { name: "a reply that stopped on refusal", refusal: reply("<synthetic>", "refusal") },
  ])("blocks the run on $name", ({ refusal, category }) =>
    Effect.gen(function* () {
      const run = yield* runTurns([{ frames: [refusal] }]);
      const failure = failureOf(run.settled[0]);
      assert.equal(failure?.code, "model_refused");
      assert.include(failure?.message, "claude-sonnet-4-6");
      if (category !== undefined) assert.include(failure?.message, category);
    }),
  );
});
