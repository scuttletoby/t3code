/** Fork (issue 808): the providers' seat answers a role thread's question at once and keeps it. */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import { ProjectId, ProviderSessionId, ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  type OrchestrationV2AppThread,
  type ProviderReplayTranscript,
} from "@t3tools/contracts/orchestrationV2";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { ClaudeSettings, type ServerSettings } from "@t3tools/contracts/settings";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import { materializeReplayTranscriptWorkspace } from "@t3tools/provider-testing/replayTranscript";
import { checkpointWorkspace } from "@t3tools/provider-testing/replayWorkspace";
import { formatClaudeResumeCompactionQuestion } from "@t3tools/shared/claudeCompaction";
import * as CodexReplay from "effect-codex-app-server/replay";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Queue from "effect/Queue";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import { ServerConfig } from "../config.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import { makeTurnInput } from "../orchestration-v2/Adapters/AcpAdapter.testkit.ts";
import * as ClaudeAdapter from "../orchestration-v2/Adapters/ClaudeAdapter.ts";
import * as CodexAdapterTestkit from "../orchestration-v2/Adapters/CodexAdapter.testkit.ts";
import { provideDeterministicTestRuntime } from "../../testkit/DeterministicRuntime.ts";
import {
  materializeFixtureInput,
  type OrchestratorFixtureInput,
} from "../../testkit/fixtures/shared.ts";
import {
  findReplayFixture,
  readReplayFixtureTranscript,
} from "../../testkit/ProviderReplayFixtures.ts";
import { runOrchestratorV2ProviderReplayScenario } from "../../testkit/ProviderReplayHarness.ts";
import { materializeReplayTranscriptRuntimeInstructions } from "../../testkit/ReplayRuntimeInstructions.ts";
import { layerTest as settingsLayerTest, ServerSettingsService } from "../serverSettings.ts";
import * as OwnerQuestionStore from "./ownerQuestionStore.ts";
import { ownerQuestionId, ownerQuestionReply } from "./roleQuestion.ts";
import { overseerSessionNote } from "./overseerThreads.ts";
import * as RoleQuestionSeat from "./roleQuestionSeat.ts";

const PROJECT = ProjectId.make("project-1");
const ORCHESTRATOR = ThreadId.make("thread-orchestrator");
const WORKER = ThreadId.make("thread-worker");

const appThread = (id: ThreadId, parentThreadId: ThreadId | null = null) =>
  ({
    id,
    projectId: PROJECT,
    lineage: {
      parentThreadId,
      relationshipToParent: parentThreadId === null ? null : "subagent",
      rootThreadId: parentThreadId ?? id,
    },
  }) as unknown as OrchestrationV2AppThread;

const turn = (id: ThreadId) => ({
  input: { appThread: appThread(id) },
  projectionAppThread: appThread(id),
});

const settingsLayer = (roleQuestionsWait: boolean) =>
  Layer.mock(ServerSettingsService)({
    getSettings: Effect.succeed({
      assistant: { enabled: true },
      roleQuestionsWait,
      threadRoles: { assistant: null, orchestrators: { [PROJECT]: ORCHESTRATOR } },
    } as unknown as ServerSettings),
  });

const CLAUDE_SETTINGS = Schema.decodeSync(ClaudeSettings)({});

const configLayer = ServerConfig.layerTest(process.cwd(), { prefix: "t3code-role-q-seat-" });

const claudeInput = {
  questions: [
    {
      question: " Which branch? ",
      header: "Branch",
      options: [{ label: "main", description: "", preview: "git switch main" }, { label: " " }],
      multiSelect: false,
    },
    { question: "   " },
  ],
};

const codexPayload = {
  itemId: "item-7",
  questions: [
    { id: "q1", header: "Branch", question: "Which branch?", options: [{ label: "main" }] },
    { id: " ", header: "", question: "Ship it?", options: null },
  ],
} as unknown as Parameters<Effect.Success<typeof RoleQuestionSeat.make>["codex"]>[1];

it.layer(NodeServices.layer)("RoleQuestionSeat", (it) => {
  it.effect("keeps a role thread's Claude question and denies the call with the reply", () =>
    Effect.gen(function* () {
      const seat = yield* RoleQuestionSeat.make;
      const config = yield* ServerConfig;
      const kept = yield* seat.claude(turn(ORCHESTRATOR), { toolUseID: "toolu_1" }, claudeInput);
      assert.strictEqual(kept?.behavior, "deny");
      if (kept?.behavior !== "deny") return;
      assert.include(kept.message, "Not answered yet.");
      assert.strictEqual(kept.toolUseID, "toolu_1");
      const store = yield* OwnerQuestionStore.forStateDir(config.stateDir);
      const record = yield* store.get(ownerQuestionId(ORCHESTRATOR, "toolu_1"));
      assert.deepStrictEqual(record?.questions, [
        {
          id: "Which branch?",
          header: "Branch",
          question: "Which branch?",
          options: [{ label: "main", description: "main", preview: "git switch main" }],
          multiSelect: false,
        },
      ]);
      // A replay of the same call gets the same reply, not a new question.
      const again = yield* seat.claude(turn(ORCHESTRATOR), { toolUseID: "toolu_1" }, claudeInput);
      assert.deepStrictEqual(again, kept);
      assert.lengthOf(yield* store.listOpen, 1);
      // A thread with no role waits as upstream's does.
      assert.isNull(yield* seat.claude(turn(WORKER), { toolUseID: "toolu_2" }, claudeInput));
    }).pipe(Effect.provide(Layer.merge(settingsLayer(false), configLayer))),
  );

  it.effect("answers each Codex question with the reply, under the ids Codex sent", () =>
    Effect.gen(function* () {
      const seat = yield* RoleQuestionSeat.make;
      const config = yield* ServerConfig;
      const kept = yield* seat.codex(turn(ORCHESTRATOR), codexPayload);
      assert.deepStrictEqual(Object.keys(kept?.answers ?? {}), ["q1", " "]);
      assert.include(kept?.answers["q1"]?.answers[0] ?? "", "Not answered yet.");
      const store = yield* OwnerQuestionStore.forStateDir(config.stateDir);
      const record = yield* store.get(ownerQuestionId(ORCHESTRATOR, "item-7"));
      assert.deepStrictEqual(
        record?.questions.map((question) => [question.id, question.header, question.options]),
        [
          ["q1", "Branch", [{ label: "main", description: "main" }]],
          ["question-2", "Question", []],
        ],
      );
    }).pipe(Effect.provide(Layer.merge(settingsLayer(false), configLayer))),
  );

  it.effect("a Codex sub-agent's question is its own thread's: it waits and keeps nothing", () =>
    Effect.gen(function* () {
      const seat = yield* RoleQuestionSeat.make;
      const config = yield* ServerConfig;
      // A sub-agent's turn keeps its parent orchestrator's input; its own thread is the child.
      const child = {
        input: { appThread: appThread(ORCHESTRATOR) },
        projectionAppThread: appThread(ThreadId.make("thread-child"), ORCHESTRATOR),
      };
      assert.isNull(yield* seat.codex(child, codexPayload));
      const store = yield* OwnerQuestionStore.forStateDir(config.stateDir);
      assert.isNull(yield* store.get(ownerQuestionId(ORCHESTRATOR, "item-7")));
      assert.lengthOf(yield* store.listOpen, 0);
    }).pipe(Effect.provide(Layer.merge(settingsLayer(false), configLayer))),
  );

  it.effect("T3's own Claude prompt (the resume dialog) waits and keeps nothing", () =>
    Effect.gen(function* () {
      const seat = yield* RoleQuestionSeat.make;
      const config = yield* ServerConfig;
      const question = formatClaudeResumeCompactionQuestion({
        ageMinutes: 75,
        estimatedTokens: 230000,
      });
      const dialog = { questions: [{ question, header: "Resume session", options: [] }] };
      assert.isNull(yield* seat.claude(turn(ORCHESTRATOR), { toolUseID: "dialog-1" }, dialog));
      const store = yield* OwnerQuestionStore.forStateDir(config.stateDir);
      assert.lengthOf(yield* store.listOpen, 0);
    }).pipe(Effect.provide(Layer.merge(settingsLayer(false), configLayer))),
  );

  it.effect("waits with roleQuestionsWait on, or without the server's config", () =>
    Effect.gen(function* () {
      const on = yield* RoleQuestionSeat.make.pipe(
        Effect.provide(Layer.merge(settingsLayer(true), configLayer)),
      );
      assert.isNull(yield* on.claude(turn(ORCHESTRATOR), { toolUseID: "toolu_3" }, claudeInput));
      assert.isNull(yield* on.codex(turn(ORCHESTRATOR), codexPayload));
      const bare = yield* RoleQuestionSeat.make.pipe(Effect.provide(settingsLayer(false)));
      assert.isNull(yield* bare.claude(turn(ORCHESTRATOR), { toolUseID: "toolu_4" }, claudeInput));
    }),
  );
});

describe("RoleQuestionSeat in the Claude adapter", () => {
  const ROLE_THREAD = ThreadId.make("thread-claude-role");
  const INSTANCE = ProviderInstanceId.make(ClaudeAdapter.CLAUDE_PROVIDER);
  const POLICY = ProviderAdapter.ProviderAdapterRuntimePolicy.make({
    runtimeMode: "full-access",
    interactionMode: "default",
    cwd: "/workspace",
  });
  const MODEL = { instanceId: INSTANCE, model: "claude-sonnet-4-6" } as const;
  const dialogQuestion = formatClaudeResumeCompactionQuestion({
    ageMinutes: 90,
    estimatedTokens: 120000,
  });

  it.effect("keeps the agent's AskUserQuestion; T3's resume dialog waits for the owner", () =>
    Effect.gen(function* () {
      let opened: ClaudeAdapter.ClaudeAgentSdkQueryOptions | undefined;
      const fileSystem = yield* FileSystem.FileSystem;
      const adapter = yield* ClaudeAdapter.makeClaudeAdapter({
        instanceId: ClaudeAdapter.CLAUDE_DEFAULT_INSTANCE_ID,
        settings: CLAUDE_SETTINGS,
        environment: {},
        attachmentsDir: yield* fileSystem.makeTempDirectoryScoped(),
        fileSystem,
        path: yield* Path.Path,
        random: yield* SecureRandom.SecureRandom,
        idAllocator: yield* IdAllocator.IdAllocatorV2,
        queryRunner: {
          allocateSessionId: Effect.succeed("native-thread-claude-role"),
          open: (input) =>
            Effect.sync(() => {
              opened = input.options;
              return {
                messages: Stream.never,
                offer: () => Effect.void,
                setModel: () => Effect.void,
                applyFlagSettings: () => Effect.void,
                setPermissionMode: () => Effect.void,
                renameSession: () => Effect.void,
                backgroundTasks: () => Effect.succeed(false),
                mcpServerStatus: Effect.succeed([]),
                readMcpResource: () => Effect.die("unused"),
                callMcpTool: () => Effect.die("unused"),
                mcpAuthenticate: () => Effect.die("unused"),
                mcpSubmitOAuthCallbackUrl: () => Effect.die("unused"),
                reconnectMcpServer: () => Effect.die("unused"),
                listPermissionRules: Effect.die("unused"),
                stopTask: () => Effect.void,
                hasListeningServer: Effect.succeed(false),
                interrupt: Effect.void,
                close: Effect.void,
              };
            }),
          forkSession: () => Effect.die("unused"),
          subagentLaunchToolUseId: () => Effect.succeed(null),
          subagentModel: () => Effect.succeed(null),
          assertComplete: Effect.void,
        },
      });
      const runtime = yield* adapter.openSession({
        threadId: ROLE_THREAD,
        providerSessionId: ProviderSessionId.make("provider-session-claude-role"),
        modelSelection: MODEL,
        runtimePolicy: POLICY,
      });
      const providerThread = yield* runtime.ensureThread({
        threadId: ROLE_THREAD,
        modelSelection: MODEL,
        runtimePolicy: POLICY,
      });
      const requests = yield* Queue.unbounded<string>();
      yield* runtime.events.pipe(
        Stream.runForEach((event) =>
          event.type === "runtime_request.updated"
            ? Queue.offer(requests, String(event.runtimeRequest.id))
            : Effect.void,
        ),
        Effect.forkScoped,
      );
      yield* runtime.startTurn(
        makeTurnInput({
          threadId: ROLE_THREAD,
          providerThread,
          instanceId: INSTANCE,
          runtimePolicy: POLICY,
          modelSelection: MODEL,
          now: yield* DateTime.now,
        }),
      );
      const signal = yield* Effect.abortSignal;

      // The agent's question on the orchestrator's thread: kept, the call refused with the note.
      const asked = yield* Effect.promise(() =>
        opened!.canUseTool!("AskUserQuestion", claudeInput, {
          signal,
          toolUseID: "toolu_role",
          requestId: "request-role",
        }),
      );
      assert.strictEqual(asked?.behavior, "deny");
      if (asked?.behavior === "deny") assert.include(asked.message, "Not answered yet.");

      // T3's own resume dialog goes through the same branch: it waits for the owner's choice.
      const dialog = yield* Effect.promise(() =>
        opened!.onUserDialog!(
          {
            dialogKind: "resume_return",
            payload: { sessionAgeMinutes: 90, estimatedTokens: 120000 },
          },
          { signal, requestId: "dialog-resume" },
        ),
      ).pipe(Effect.forkScoped);
      const first = yield* Effect.raceFirst(
        Fiber.join(dialog).pipe(Effect.map((result) => ({ type: "settled", result }) as const)),
        Queue.take(requests).pipe(Effect.map((id) => ({ type: "waits", id }) as const)),
      );
      assert.strictEqual(first.type, "waits");
      if (first.type !== "waits") return;
      yield* runtime.respondToRuntimeRequest({
        requestId: first.id as never,
        answers: { [dialogQuestion]: "Keep full history" },
      });
      assert.deepStrictEqual(yield* Fiber.join(dialog), {
        behavior: "completed",
        result: "continue",
      });

      const config = yield* ServerConfig;
      const store = yield* OwnerQuestionStore.forStateDir(config.stateDir);
      assert.deepStrictEqual(
        (yield* store.listOpen).map((record) => [record.threadId, record.toolCallId]),
        [[ROLE_THREAD, "toolu_role"]],
      );
    }).pipe(
      Effect.provide(
        Layer.mergeAll(
          settingsLayerTest({
            roleQuestionsWait: false,
            threadRoles: { orchestrators: { [`project:${ROLE_THREAD}`]: ROLE_THREAD } },
          }),
          configLayer,
          IdAllocator.layer,
          McpProviderSessions.layer,
        ).pipe(Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))),
      ),
    ),
  );
});

describe("RoleQuestionSeat in the Codex adapter", () => {
  // The recorded run where an orchestrator's Codex sub-agent asks for approval: the root thread asks
  // a question first, and the child's approval call is swapped for a question.
  const fixture = findReplayFixture("subagent_v2_approval")!;
  const variant = fixture.providers.find((provider) => provider.driver === "codex")!;
  const CHILD_NATIVE_THREAD = "01a0da41-bc86-72e1-a30c-e59a4079f55a";
  const CHILD_NATIVE_TURN = "01a0da41-bcb8-7a32-ad7a-f16d41eac795";
  const ROOT_NATIVE_THREAD = "01a0da41-a28d-7271-b6f6-59123b5bb248";
  const question = (id: string) => ({
    id,
    header: "Branch",
    question: "Which branch?",
    isOther: false,
    isSecret: false,
    options: [{ label: "main", description: "The main branch." }],
  });

  const withQuestions =
    (rootTurnId: string, rootReply: string) =>
    (transcript: ProviderReplayTranscript): ProviderReplayTranscript => {
      type Entry = ProviderReplayTranscript["entries"][number];
      const labelOf = (entry: Entry) => ("label" in entry ? entry.label : undefined);
      const entries = transcript.entries.flatMap((entry): ReadonlyArray<Entry> => {
        const frame = ("frame" in entry ? entry.frame : undefined) as {
          method?: string;
          params?: { item?: { type?: string } };
        };
        if (frame?.params?.item?.type === "commandExecution") return [];
        // The fixture's thread is its project's orchestrator, so T3 adds its role note to the turn.
        if (entry.type === "expect_outbound" && frame?.method === "turn/start") {
          const turnStart = entry.frame as { params: Record<string, unknown> };
          return [
            {
              ...entry,
              frame: {
                ...turnStart,
                params: {
                  ...turnStart.params,
                  additionalContext: {
                    t3_code_role: {
                      kind: "application",
                      value: overseerSessionNote("orchestrator"),
                    },
                  },
                },
              },
            },
          ];
        }
        if (
          entry.type === "emit_inbound" &&
          labelOf(entry) === "item/commandExecution/requestApproval"
        ) {
          return [
            {
              ...entry,
              label: "child question",
              frame: {
                method: "item/tool/requestUserInput",
                id: 0,
                params: {
                  threadId: CHILD_NATIVE_THREAD,
                  turnId: CHILD_NATIVE_TURN,
                  itemId: "child-question",
                  questions: [question("child_branch")],
                },
              },
            },
          ];
        }
        if (frame?.method === "item/completed" && frame.params?.item?.type === "userMessage") {
          return [
            entry,
            {
              type: "emit_inbound",
              label: "root question",
              frame: {
                method: "item/tool/requestUserInput",
                id: 100,
                params: {
                  threadId: ROOT_NATIVE_THREAD,
                  turnId: rootTurnId,
                  itemId: "root-question",
                  questions: [question("root_branch")],
                },
              },
            },
            {
              type: "expect_outbound",
              label: "root kept",
              frame: { id: 100, result: { answers: { root_branch: { answers: [rootReply] } } } },
            },
          ];
        }
        return [entry];
      });
      // It ends at the child's question: a kept one would send its answer, which nothing expects.
      const asked = entries.findIndex((entry) => labelOf(entry) === "child question");
      return { ...transcript, entries: entries.slice(0, asked + 1) };
    };

  it.effect("keeps the orchestrator's question; its sub-agent's waits for the owner", () =>
    Effect.gen(function* () {
      const fixtureInput = {
        ...fixture.buildInput(),
        steps: [
          fixture.buildInput().steps[0]!,
          { type: "answer_next_user_input_request", answers: { child_branch: "main" } },
        ],
      } as OrchestratorFixtureInput;
      const { materialized, child, run } = yield* Effect.gen(function* () {
        const materialized = yield* materializeFixtureInput({
          scenario: fixture.name,
          fixtureInput,
          driver: variant.driver,
          modelSelection: variant.modelSelection,
        });
        const ids = (yield* IdAllocator.IdAllocatorV2).derive;
        const child = ids.subagentThread({
          driver: variant.driver,
          nativeThreadId: CHILD_NATIVE_THREAD,
        });
        const created = materialized.commands.find((command) => command.type === "thread.create");
        const run = ids.run({ threadId: created!.threadId, ordinal: 1 });
        return { materialized, child, run };
      }).pipe(Effect.provide(IdAllocator.layer), provideDeterministicTestRuntime);
      const created = materialized.commands.find((command) => command.type === "thread.create");
      if (created?.type !== "thread.create") return assert.fail("the fixture creates no thread");
      const recorded = yield* readReplayFixtureTranscript(variant.transcriptFile);
      const rootTurnId = recorded.entries.flatMap((entry) => {
        const frame = ("frame" in entry ? entry.frame : undefined) as {
          method?: string;
          params?: { threadId?: string; turn?: { id?: string } };
        };
        return frame?.method === "turn/started" && frame.params?.threadId === ROOT_NATIVE_THREAD
          ? [frame.params.turn?.id ?? ""]
          : [];
      })[0]!;
      const rootReply = ownerQuestionReply({
        id: ownerQuestionId(created.threadId, "root-question"),
        threadId: created.threadId,
        role: "orchestrator",
        toolCallId: "root-question",
        // The reply names how many questions there are; their text is not in it.
        questions: [
          { id: "root_branch", header: "Branch", question: "Which branch?", options: [] },
        ],
        askedAt: "",
        status: "open",
      });
      const workspace = yield* checkpointWorkspace(fixture.name);
      const transcript = yield* CodexAdapterTestkit.CodexOrchestratorReplayHarness.decodeTranscript(
        materializeReplayTranscriptWorkspace(
          materializeReplayTranscriptRuntimeInstructions(
            withQuestions(rootTurnId, rootReply)(recorded),
            { driver: variant.driver, model: variant.modelSelection.model },
          ),
          workspace,
        ),
      );
      // With roleQuestionsWait off and the fixture's thread its project's orchestrator.
      const settings = settingsLayerTest({
        roleQuestionsWait: false,
        threadRoles: { orchestrators: { [created.projectId]: created.threadId } },
      });
      const result = yield* runOrchestratorV2ProviderReplayScenario(
        {
          name: `${fixture.name}/role-questions`,
          transcript,
          commands: materialized.commands,
          // Up to the answer, which the child's question waits for: it is left pending.
          steps: [
            ...materialized.steps.slice(
              0,
              materialized.steps.findIndex(
                (step) => step.type === "respond_to_next_runtime_request",
              ),
            ),
            {
              type: "await_run_turn_item",
              threadId: created.threadId,
              runId: run,
              itemType: "user_input_request",
              inSubagentThreads: true,
            },
          ],
          projectionThreadIds: materialized.projectionThreadIds,
          runtimePolicyOverride: { ...variant.runtimePolicyOverride, cwd: workspace },
        },
        {
          ...CodexAdapterTestkit.CodexOrchestratorReplayHarness,
          // Upstream's registry layer with these settings for the adapter (its replay gate kept);
          // MCP profiles read threads from the scenario's own store (one in-memory database).
          makeProviderAdapterRegistryLayer: (replay, options = {}) =>
            Layer.effectContext(
              Effect.gen(function* () {
                const replayGate = options.replayGate;
                if (replayGate !== undefined) {
                  yield* Effect.addFinalizer(() => Effect.sync(() => replayGate.releaseAll()));
                }
                const driver = yield* CodexReplay.makeReplayDriver(
                  replay,
                  replayGate === undefined
                    ? {}
                    : {
                        beforeEmitInbound: (entry) =>
                          Effect.promise((signal) => replayGate.beforeEmit(entry.label, signal)),
                      },
                );
                return yield* Layer.build(
                  CodexAdapterTestkit.layer({
                    transcript: replay,
                    driver,
                    settings: settings.pipe(Layer.orDie),
                  }),
                );
              }),
            ).pipe(Layer.provide(SqlitePersistence.layerMemory.pipe(Layer.orDie))),
        },
      ).pipe(provideDeterministicTestRuntime);
      // The root's question was answered at once with the kept reply (the replay checks the frame)
      // and has no card; the child's waits on the child's own thread for the owner.
      const questionItems = (thread: ThreadId) =>
        (result.projections.get(thread)?.turnItems ?? []).flatMap((item) =>
          item.type === "user_input_request" ? [item.status] : [],
        );
      assert.deepStrictEqual(questionItems(created.threadId), []);
      assert.deepStrictEqual(questionItems(child), ["waiting"]);
    }).pipe(Effect.scoped, Effect.provide(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))),
  );
});
