/** Fork (issue 808): the providers' seat answers a role thread's question at once and keeps it. */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  ClaudeSettings,
  type OrchestrationV2AppThread,
  ProjectId,
  ProviderInstanceId,
  ProviderSessionId,
  type ServerSettings,
  ThreadId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import { formatClaudeResumeCompactionQuestion } from "@t3tools/shared/claudeCompaction";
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
import { makeTurnInput } from "../orchestration-v2/Adapters/AcpAdapterV2.testkit.ts";
import * as ClaudeAdapterV2 from "../orchestration-v2/Adapters/ClaudeAdapterV2.ts";
import { layerTest as settingsLayerTest, ServerSettingsService } from "../serverSettings.ts";
import * as OwnerQuestionStore from "./ownerQuestionStore.ts";
import { ownerQuestionId } from "./roleQuestion.ts";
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

  it.effect("T3's own Claude prompt (startToolCall false) waits and keeps nothing", () =>
    Effect.gen(function* () {
      const seat = yield* RoleQuestionSeat.make;
      const config = yield* ServerConfig;
      const options = { startToolCall: false };
      const dialog = { toolUseID: "dialog-1" };
      assert.isNull(yield* seat.claude(turn(ORCHESTRATOR), dialog, claudeInput, options));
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
  const INSTANCE = ProviderInstanceId.make(ClaudeAdapterV2.CLAUDE_PROVIDER);
  const POLICY = ProviderAdapter.ProviderAdapterV2RuntimePolicy.make({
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
      let opened: ClaudeAdapterV2.ClaudeAgentSdkQueryOptions | undefined;
      const fileSystem = yield* FileSystem.FileSystem;
      const adapter = yield* ClaudeAdapterV2.makeClaudeAdapterV2({
        instanceId: ClaudeAdapterV2.CLAUDE_DEFAULT_INSTANCE_ID,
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
      const signal = new AbortController().signal;

      // The agent's question on the orchestrator's thread: kept, the call refused with the note.
      const asked = yield* Effect.promise(() =>
        opened!.canUseTool!("AskUserQuestion", claudeInput, { signal, toolUseID: "toolu_role" }),
      );
      assert.strictEqual(asked.behavior, "deny");
      if (asked.behavior === "deny") assert.include(asked.message, "Not answered yet.");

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
          NodeCrypto.layer,
        ).pipe(Layer.provideMerge(NodeServices.layer)),
      ),
    ),
  );
});
