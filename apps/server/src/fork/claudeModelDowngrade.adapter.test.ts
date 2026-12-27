import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import type { SDKMessage } from "@anthropic-ai/claude-agent-sdk";
import { assert, describe, it } from "@effect/vitest";
import { ProviderSessionId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { ClaudeSettings } from "@t3tools/contracts/settings";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import { writeFakeCli } from "@t3tools/provider-testing/fakeCli";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Queue from "effect/Queue";
import * as Ref from "effect/Ref";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import { makeTurnInput } from "../orchestration-v2/Adapters/AcpAdapter.testkit.ts";
import * as ClaudeAdapter from "../orchestration-v2/Adapters/ClaudeAdapter.ts";
import * as ServerConfig from "../config.ts";
import {
  BUNDLED_CLAUDE_MODEL_CATALOG,
  type ClaudeModelCatalog,
} from "../provider/ClaudeModelCatalog.ts";
import {
  SYNTHETIC_CLAUDE_MODEL_CATALOG,
  SYNTHETIC_CLAUDE_STANDARD_MODEL,
} from "../provider/ClaudeModelCatalog.testFixtures.ts";
import * as ServerSettingsService from "../serverSettings.ts";
import { makeClaudeTextGeneration } from "../textGeneration/ClaudeTextGeneration.ts";
import * as Downgrade from "./claudeModelDowngrade.ts";

const INSTANCE = ProviderInstanceId.make(ClaudeAdapter.CLAUDE_PROVIDER);
const MODEL = { instanceId: INSTANCE, model: "claude-sonnet-4-6" } satisfies ModelSelection;
const CLAUDE_SETTINGS = Schema.decodeSync(ClaudeSettings)({});
const POLICY = ProviderAdapter.ProviderAdapterRuntimePolicy.make({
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

const reply = (model: string, stopReason: string | null = "end_turn", wrapper: object = {}) =>
  frame({
    ...wrapper,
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

/** Claude Code's notice when the organization restricts the picked model; the SDK types omit the field. */
const restrictionNotice = (requested: string, effective: string) =>
  frame({
    type: "system",
    subtype: "informational",
    level: "warning",
    content: `Model "${requested}" is restricted by your organization's settings. Using ${effective} instead.`,
    model_restriction: { requested_model: requested, effective_model: effective, at: "start" },
  });

type Terminal = Extract<ProviderAdapter.ProviderAdapterEvent, { type: "turn.terminal" }>;

/**
 * Runs one turn per entry of `turns` on one thread, each sending its frames; returns each turn's
 * terminal event, the processes opened, their closes and the models T3 set live. By default the
 * stop is never confirmed, so a turn settles on its result and the live process stays for the
 * next turn. `beforeResult` runs after a turn's frames, before its result.
 */
const runTurns = (
  turns: ReadonlyArray<{
    readonly frames: ReadonlyArray<SDKMessage>;
    readonly model?: ModelSelection;
  }>,
  options: {
    readonly interrupt?: Effect.Effect<void>;
    readonly beforeResult?: (turn: number) => Effect.Effect<void>;
    readonly modelCatalog?: Effect.Effect<ClaudeModelCatalog>;
    readonly settings?: Parameters<typeof ServerSettingsService.layerTest>[0];
  } = {},
) =>
  Effect.gen(function* () {
    const processes: Array<Queue.Queue<SDKMessage>> = [];
    let closes = 0;
    const setModels: Array<string | undefined> = [];
    const adapter = yield* ClaudeAdapter.makeClaudeAdapter({
      instanceId: ClaudeAdapter.CLAUDE_DEFAULT_INSTANCE_ID,
      settings: CLAUDE_SETTINGS,
      environment: {},
      attachmentsDir: yield* (yield* FileSystem.FileSystem).makeTempDirectoryScoped(),
      fileSystem: yield* FileSystem.FileSystem,
      path: yield* Path.Path,
      random: yield* SecureRandom.SecureRandom,
      idAllocator: yield* IdAllocator.IdAllocatorV2,
      ...(options.modelCatalog === undefined ? {} : { modelCatalog: options.modelCatalog }),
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
              hasListeningServer: Effect.succeed(false),
              interrupt: options.interrupt ?? Effect.never,
              // A closed process ends its stream, as the CLI's exit does.
              close: Effect.suspend(() => {
                closes++;
                return Queue.shutdown(messages);
              }),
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
    // Model switches the adapter reports for the thread (upstream follows a refusal fallback).
    const modelSwitches: Array<unknown> = [];
    yield* runtime.events.pipe(
      Stream.runForEach((event) => {
        if (event.type === "thread_model_selection.updated") {
          modelSwitches.push(event.modelChange ?? event.changes);
        }
        return event.type === "turn.terminal" ? Queue.offer(terminals, event) : Effect.void;
      }),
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
      for (const message of turn.frames) yield* Queue.offer(processes.at(-1)!, message);
      yield* options.beforeResult?.(index) ?? Effect.void;
      yield* Queue.offer(processes.at(-1)!, result());
      settled.push(yield* Queue.take(terminals));
    }
    return { settled, processes: processes.length, closes, setModels, modelSwitches };
  }).pipe(
    Effect.scoped,
    Effect.provide(
      Layer.mergeAll(
        IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
        McpProviderSessions.layer,
        NodeServices.layer,
        NodeCrypto.layer,
        ServerSettingsService.layerTest(options.settings ?? {}),
      ),
    ),
  );

const failureOf = (terminal: Terminal | undefined) =>
  terminal?.status === "failed" ? terminal.failure : undefined;

describe("Claude model downgrade refusal", () => {
  it("turns Claude Code's refusal fallback off in every query's env", () => {
    for (const environment of [{ KEPT: "1" }, undefined]) {
      const options = ClaudeAdapter.makeClaudeQueryOptions({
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
      // The thread keeps its model: nothing moves it to the fallback.
      assert.deepEqual(run.modelSwitches, []);
      // Resumable: the same process takes the requested model again and the turn completes.
      assert.equal(run.processes, 1);
      assert.deepEqual(run.setModels, ["claude-sonnet-4-6"]);
      assert.equal(run.settled[1]?.status, "completed");
    }),
  );

  it.effect(
    "fails the run on an organization's model restriction and keeps the thread's model",
    () =>
      Effect.gen(function* () {
        const model = { ...MODEL, model: "claude-fable-5-2" };
        const effective = "claude-opus-5-5";
        const run = yield* runTurns([
          {
            model,
            frames: [
              // Another model's restriction, such as a subagent's, is not this thread's.
              restrictionNotice("claude-sonnet-4-6", "claude-opus-4-8"),
              restrictionNotice(model.model, effective),
              reply(effective),
            ],
          },
          { model, frames: [reply(model.model)] },
          // The process still answers with the other model, and says nothing.
          { model, frames: [reply(effective)] },
        ]);
        const failure = failureOf(run.settled[0]);
        assert.equal(failure?.code, "model_downgrade_refused");
        assert.include(failure?.message, model.model);
        assert.include(failure?.message, effective);
        assert.include(failure?.message, "organization");
        assert.equal(failureOf(run.settled[2])?.code, "model_downgrade_refused");
        assert.deepEqual(run.modelSwitches, []);
        // The next turn asks for the thread's own model again.
        assert.deepEqual(run.setModels, [model.model]);
        assert.equal(run.settled[1]?.status, "completed");
      }),
  );

  // A model the catalog does not list is never a downgrade, so the model policy alone decides.
  it.effect.each([
    { name: "follows", allowed: "gw-model-x", code: undefined, switched: true },
    {
      name: "refuses",
      allowed: "claude-sonnet-4-6",
      code: "model_downgrade_refused",
      switched: false,
    },
  ])("$name a restriction to an unlisted model as the policy says", ({ allowed, code, switched }) =>
    Effect.gen(function* () {
      const model = { ...MODEL, options: [{ id: "effort", value: "high" }] };
      const run = yield* runTurns(
        [
          {
            model,
            frames: [restrictionNotice("claude-sonnet-4-6", "gw-model-x"), reply("gw-model-x")],
          },
        ],
        {
          settings: {
            modelPolicy: {
              mode: "enforce",
              allow: [{ driver: "claudeAgent", model: allowed, efforts: ["high"] }],
            },
          },
        },
      );
      assert.equal(failureOf(run.settled[0])?.code, code);
      assert.deepEqual(
        run.modelSwitches,
        switched ? [{ from: "claude-sonnet-4-6", to: "gw-model-x" }] : [],
      );
    }),
  );

  it.effect("a refused turn's late stop leaves the next turn on the same process running", () =>
    Effect.gen(function* () {
      // Claude answers the stop only after the refused turn settled and the next one started.
      const answer = yield* Deferred.make<void>();
      const run = yield* runTurns(
        [
          { frames: [reply("claude-sonnet-4-6", "refusal"), fallbackNotice] },
          { frames: [reply("claude-sonnet-4-6")] },
        ],
        {
          interrupt: Deferred.await(answer),
          // Each result waits until the stop has run as far as it can.
          beforeResult: (turn) =>
            Effect.gen(function* () {
              if (turn === 1) yield* Deferred.succeed(answer, undefined);
              for (let step = 0; step < 50; step++) yield* Effect.yieldNow;
            }),
        },
      );
      assert.equal(failureOf(run.settled[0])?.code, "model_downgrade_refused");
      assert.equal(run.settled[1]?.status, "completed");
      assert.equal(run.closes, 0);
    }),
  );

  it.effect("a guard stop that runs after its turn settled sends nothing to the process", () =>
    Effect.gen(function* () {
      const turn = { input: { modelSelection: MODEL } };
      const activeTurn = yield* Ref.make<typeof turn | null>(turn);
      const sent: Array<string> = [];
      const live = {
        selection: { queryIdentity: "query", apiModelId: MODEL.model },
        query: {
          interrupt: Effect.sync(() => void sent.push("interrupt")),
          close: Effect.sync(() => void sent.push("close")),
        },
      };
      const guard = yield* Downgrade.make(
        () => BUNDLED_CLAUDE_MODEL_CATALOG,
        () => Effect.sync(() => void sent.push("stop")),
        activeTurn,
      );
      yield* guard.observe(turn, live, fallbackNotice, false);
      // A user Stop settles the turn before the guard's stop fiber runs.
      yield* Ref.set(activeTurn, null);
      yield* Effect.yieldNow;
      assert.deepEqual(sent, []);
      assert.equal(guard.settle({ context: turn, status: "interrupted" }).status, "interrupted");
    }).pipe(Effect.scoped),
  );

  it.effect.each([
    {
      name: "after a refusal",
      frames: [reply("claude-sonnet-4-6", "refusal"), reply("claude-opus-4-8")],
    },
    // Claude Code's silent fallback: no refusal frame, only the reply that replaces the refused one.
    {
      name: "that supersedes the refused one",
      frames: [reply("claude-opus-4-8", "end_turn", { supersedes: [nextUuid()] })],
    },
  ])("fails the run when a reply $name comes from another model", ({ frames }) =>
    Effect.gen(function* () {
      const run = yield* runTurns([{ frames }]);
      const failure = failureOf(run.settled[0]);
      assert.equal(failure?.code, "model_downgrade_refused");
      assert.include(failure?.message, "claude-opus-4-8");
    }),
  );

  it.effect("checks a reply against the catalog its turn loaded, not the session's first", () =>
    Effect.gen(function* () {
      // The session opens on a catalog without Opus 4.8; the turn's reload lists it.
      let loads = 0;
      const withoutOpus48 = {
        models: BUNDLED_CLAUDE_MODEL_CATALOG.models.filter(
          (entry) => entry.model.slug !== "claude-opus-4-8",
        ),
      };
      const run = yield* runTurns(
        [{ frames: [reply("claude-opus-4-8", "end_turn", { supersedes: [nextUuid()] })] }],
        {
          modelCatalog: Effect.sync(() =>
            loads++ === 0 ? withoutOpus48 : BUNDLED_CLAUDE_MODEL_CATALOG,
          ),
        },
      );
      assert.equal(failureOf(run.settled[0])?.code, "model_downgrade_refused");
    }),
  );

  it.effect("turns the refusal fallback off for Claude text generation", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const binDir = path.join(yield* fs.makeTempDirectoryScoped(), "bin");
      // The fake `claude -p` answers with the switch it was started with.
      writeFakeCli({
        directory: binDir,
        name: "claude",
        platform: yield* HostProcess.Platform,
        source: `process.stdout.write(JSON.stringify({ structured_output: { title: "switch " + (process.env.CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK ?? "unset") } }));`,
      });
      const delimiter = (yield* HostProcess.isWindows) ? ";" : ":";
      const hostEnv = yield* HostProcess.Environment;
      const textGeneration = yield* makeClaudeTextGeneration(
        CLAUDE_SETTINGS,
        { ...hostEnv, PATH: `${binDir}${delimiter}${hostEnv.PATH ?? ""}` },
        Effect.succeed(SYNTHETIC_CLAUDE_MODEL_CATALOG),
      );
      const generated = yield* textGeneration.generateThreadTitle({
        cwd: process.cwd(),
        message: "thread title",
        modelSelection: { instanceId: INSTANCE, model: SYNTHETIC_CLAUDE_STANDARD_MODEL },
      });
      assert.equal(generated.title, "switch 1");
    }).pipe(
      Effect.scoped,
      Effect.provide(
        ServerConfig.ServerConfig.layerTest(process.cwd(), {
          prefix: "t3code-claude-downgrade-text-",
        }).pipe(Layer.provideMerge(NodeServices.layer)),
      ),
    ),
  );

  it.effect.each([
    {
      name: "a dated id of the requested model",
      model: undefined,
      reported: "claude-sonnet-4-6-20251117",
    },
    { name: "a CLI notice from <synthetic>", model: undefined, reported: "<synthetic>" },
    { name: "a [1m] request", model: "claude-opus-5-5[1m]", reported: "claude-opus-5-5" },
    { name: "an alias request", model: "opus", reported: "claude-opus-5-6" },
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

  // Claude Code retries a reply whose tool call could not be parsed on the same model, and the
  // retry supersedes the dropped reply: that is no refusal, so later turns on the process may still
  // answer with another model, as a skill with its own `model:` does.
  it.effect("completes a run whose same-model reply supersedes a dropped one, and later ones", () =>
    Effect.gen(function* () {
      const run = yield* runTurns([
        { frames: [reply("claude-sonnet-4-6", "end_turn", { supersedes: [nextUuid()] })] },
        { frames: [reply("claude-haiku-4-5")] },
        { frames: [reply("claude-haiku-4-5")] },
      ]);
      assert.equal(run.processes, 1);
      assert.deepEqual(
        run.settled.map((terminal) => terminal.status),
        ["completed", "completed", "completed"],
      );
    }),
  );
});
