/**
 * Fork (calm sidebar CAL6, an owner decision): the `role_pass` tool as the server registers it,
 * over the test settings service and its save checks. The rules are tested in
 * fork/threadRolePass.test.ts; these tests show the tool passes only the calling thread's own role,
 * keeps a person's pick made while it runs, and fails closed where threads cannot be checked.
 */
import { assert, describe, it } from "@effect/vitest";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as McpSchema from "effect/ai/McpSchema";
import * as McpServer from "effect/ai/McpServer";

import { rolePassCall } from "../../../fork/threadRolePassTool.ts";
import { LaneStore } from "../../../fork/lanes/LaneStore.ts";
import { ThreadRoleTargets } from "../../../fork/threadRoleTargets.ts";
import * as ThreadManagement from "../../../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../../../peer/PeerForwarding.ts";
import * as RemoteDelegation from "../../../peer/RemoteDelegation.ts";
import { Playtest } from "../../../playtest/PlaytestLayer.ts";
import { ProjectService } from "../../../project/ProjectService.ts";
import * as ProviderRegistry from "../../../provider/ProviderRegistry.ts";
import { ServerSettingsService } from "../../../serverSettings.ts";
import { Waits } from "../../../waits/WaitWorker.ts";
import * as ForkToolsTestkit from "./forkTools.testkit.ts";
import * as McpInvocationContext from "../../McpInvocationContext.ts";
import * as McpToolAccessTestkit from "../../McpToolAccess.testkit.ts";
import { BackgroundPolicy } from "../../../background/BackgroundPolicy.ts";
import { SessionStore } from "../../../auth/SessionStore.ts";

const PROJECT = ProjectId.make("project:mcp-test");
const ORCH = ThreadId.make("thread:orch");
const NEXT = ThreadId.make("thread:next");
const PERSON_PICK = ThreadId.make("thread:person-pick");
const CHILD = ThreadId.make("thread:child");
const OTHER_PROJECT = ThreadId.make("thread:other-project");
const FENCED = ThreadId.make("thread:fenced");
const FULL_LINK = ThreadId.make("thread:full-access-link");

const shells: Record<string, OrchestrationV2ThreadShell> = {
  [ORCH]: McpToolAccessTestkit.liveThreadShell(ORCH),
  [NEXT]: McpToolAccessTestkit.liveThreadShell(NEXT),
  [PERSON_PICK]: McpToolAccessTestkit.liveThreadShell(PERSON_PICK),
  [CHILD]: {
    ...McpToolAccessTestkit.liveThreadShell(CHILD),
    lineage: { rootThreadId: ORCH, parentThreadId: ORCH, relationshipToParent: "subagent" },
  },
  [OTHER_PROJECT]: {
    ...McpToolAccessTestkit.liveThreadShell(OTHER_PROJECT),
    projectId: ProjectId.make("project:other"),
  },
  // A top-level thread a linked machine paired below full access launched (no `delegatedFrom`).
  [FENCED]: {
    ...McpToolAccessTestkit.liveThreadShell(FENCED),
    linkOrigin: { sessionId: "link-session", label: "Laptop", access: "approval-required" },
  },
  [FULL_LINK]: {
    ...McpToolAccessTestkit.liveThreadShell(FULL_LINK),
    linkOrigin: { sessionId: "full-session", label: "Desk", access: "full-access" },
  },
};

/** Threads a test archives while the tool runs: both readers below see it. */
const archived = new Set<string>();
const shellOf = (threadId: ThreadId): OrchestrationV2ThreadShell | null => {
  const shell = shells[threadId];
  if (shell === undefined) return null;
  return archived.has(threadId) ? { ...shell, archivedAt: shell.updatedAt } : shell;
};

/** The MCP scope of a call from `threadId`, or from a client outside any T3 thread (`null`). */
const scopeOf = (threadId: ThreadId | null): McpInvocationContext.McpInvocationScope => ({
  environmentId: EnvironmentId.make("role-pass-environment"),
  requestNamespace: "role-pass-session",
  thread:
    threadId === null
      ? undefined
      : {
          threadId,
          providerSessionId: "role-pass-session",
          providerInstanceId: ProviderInstanceId.make("codex"),
        },
  client: undefined,
  issuedAt: 0,
  capabilities: new Set(["orchestration"]),
});

const client = McpSchema.McpServerClient.of({
  clientId: 1,
  protocolVersion: "2025-06-18",
  clientCapabilities: {},
  clientInfo: { name: "role-pass", version: "1" },
  initializePayload: {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "role-pass", version: "1" },
  },
  getClient: Effect.die("unused"),
});

const targetsLayer = Layer.succeed(
  ThreadRoleTargets,
  ThreadRoleTargets.of({
    find: (threadId) =>
      Effect.sync(() => {
        const shell = shellOf(threadId);
        return shell === null
          ? null
          : {
              projectId: shell.projectId,
              listed: shell.lineage.parentThreadId === null,
              delegated: false,
              fenced: shell.linkOrigin !== undefined && shell.linkOrigin.access !== "full-access",
              archived: shell.archivedAt !== null,
            };
      }),
  }),
);

/**
 * The fork's tools over test settings where `ORCH` is the project's orchestrator. `onRead` runs when
 * the tool reads a thread other than the caller, so a test can act as a person in between.
 */
const toolsLayer = (
  options: {
    readonly onRead?: (
      settings: ServerSettingsService["Service"],
      threadId: ThreadId,
    ) => Effect.Effect<void>;
    /** The project's orchestrator when the test starts. */
    readonly orchestrator?: ThreadId;
    /** The assistant pointer when the test starts. */
    readonly assistant?: ThreadId | null;
    readonly assistantEnabled?: boolean;
  } = {},
) => {
  archived.clear();
  const holder = options.orchestrator ?? ORCH;
  const settingsLayer = ServerSettingsService.layerTest({
    assistant: { enabled: options.assistantEnabled ?? false },
    threadRoles: { assistant: options.assistant ?? null, orchestrators: { [PROJECT]: holder } },
  });
  return ForkToolsTestkit.layer.pipe(
    Layer.provideMerge(
      Layer.mergeAll(
        Layer.effect(
          ThreadManagement.ThreadManagementService,
          Effect.gen(function* () {
            const settings = yield* ServerSettingsService;
            return ThreadManagement.ThreadManagementService.of({
              getThreadShell: (threadId: ThreadId) =>
                Effect.gen(function* () {
                  // The tool gets the thread as it was; `onRead` then changes things behind it.
                  const shell = shellOf(threadId);
                  if (threadId !== holder && options.onRead !== undefined) {
                    yield* options.onRead(settings, threadId);
                  }
                  return shell;
                }),
            } as unknown as ThreadManagement.ThreadManagementService["Service"]);
          }),
        ),
        // The other fork tools' services; these tests never call them.
        Layer.mock(Waits)({}),
        Layer.mock(LaneStore)({}),
        Layer.mock(BackgroundPolicy)({}),
        Layer.mock(SessionStore)({ cookieName: "unused", legacyCookieName: undefined }),
        Layer.mock(RemoteDelegation.RemoteDelegation)({}),
        Layer.mock(PeerForwarding.PeerForwarding)({}),
        Layer.mock(Playtest)({ filePath: "unused" }),
        Layer.mock(ProjectService)({}),
        Layer.mock(ProviderRegistry.ProviderRegistry)({}),
      ).pipe(Layer.provideMerge(settingsLayer)),
    ),
  );
};

const call = (args: Record<string, unknown>, caller: ThreadId | null = ORCH) =>
  Effect.gen(function* () {
    const server = yield* McpServer.McpServer;
    return yield* server
      .callTool({ name: "role_pass", arguments: args })
      .pipe(
        Effect.provideService(McpInvocationContext.McpInvocationContext, scopeOf(caller)),
        Effect.provideService(McpSchema.McpServerClient, client),
      );
  });

type Answer = {
  readonly state: "passed" | "marked" | "already" | "refused";
  readonly from: string | null;
  readonly to: string;
  readonly refused: string | null;
  readonly next: string;
};

const answered = (result: McpSchema.CallToolResult) => {
  assert.notStrictEqual(result.isError, true, JSON.stringify(result.content));
  return result.structuredContent as Answer;
};

const orchestratorNow = Effect.gen(function* () {
  const settings = yield* (yield* ServerSettingsService).getSettings;
  return settings.threadRoles.orchestrators[PROJECT] ?? null;
});

describe("role_pass (calm sidebar CAL6)", () => {
  it.effect("passes the caller's orchestrator role, and a repeat changes nothing", () =>
    Effect.gen(function* () {
      const passed = answered(yield* call({ threadId: NEXT }));
      assert.strictEqual(passed.state, "passed");
      assert.strictEqual(passed.from, ORCH);
      assert.strictEqual(passed.to, NEXT);
      assert.strictEqual(yield* orchestratorNow, NEXT);

      const again = answered(yield* call({ threadId: NEXT }));
      assert.strictEqual(again.state, "already");
      assert.strictEqual(yield* orchestratorNow, NEXT);

      // The old orchestrator holds no role now: it cannot pass it again.
      const back = answered(yield* call({ threadId: PERSON_PICK }));
      assert.strictEqual(back.state, "refused");
      assert.match(back.refused ?? "", /not its project's orchestrator/u);
      assert.strictEqual(yield* orchestratorNow, NEXT);
    }).pipe(Effect.provide(Layer.merge(toolsLayer(), targetsLayer))),
  );

  it.effect("marks the orchestrator's gardener, and a later pass carries the mark along", () =>
    Effect.gen(function* () {
      const marked = answered(yield* call({ threadId: NEXT, role: "gardener" }));
      assert.strictEqual(marked.state, "marked");
      const rolesNow = Effect.gen(function* () {
        return (yield* (yield* ServerSettingsService).getSettings).threadRoles;
      });
      assert.deepStrictEqual((yield* rolesNow).gardeners, { [NEXT]: ORCH });

      const passed = answered(yield* call({ threadId: PERSON_PICK }));
      assert.strictEqual(passed.state, "passed");
      assert.deepStrictEqual((yield* rolesNow).gardeners, { [NEXT]: PERSON_PICK });
    }).pipe(Effect.provide(Layer.merge(toolsLayer(), targetsLayer))),
  );

  it.effect("refuses a thread that does not hold the role, and changes nothing", () =>
    Effect.gen(function* () {
      const refused = answered(yield* call({ threadId: NEXT }, PERSON_PICK));
      assert.strictEqual(refused.state, "refused");
      assert.match(refused.refused ?? "", /not its project's orchestrator/u);
      assert.strictEqual(yield* orchestratorNow, ORCH);
    }).pipe(Effect.provide(Layer.merge(toolsLayer(), targetsLayer))),
  );

  it.effect("refuses a target that cannot hold the role", () =>
    Effect.gen(function* () {
      for (const [threadId, reason] of [
        [CHILD, /sub-agent or side chat/u],
        [OTHER_PROJECT, /another project/u],
        [ThreadId.make("thread:gone"), /does not exist or is deleted/u],
      ] as const) {
        const refused = answered(yield* call({ threadId }));
        assert.strictEqual(refused.state, "refused");
        assert.match(refused.refused ?? "", reason);
      }
      assert.strictEqual(yield* orchestratorNow, ORCH);
    }).pipe(Effect.provide(Layer.merge(toolsLayer(), targetsLayer))),
  );

  it.effect("keeps a person's pick saved while the tool was reading", () =>
    Effect.gen(function* () {
      const refused = answered(yield* call({ threadId: NEXT }));
      assert.strictEqual(refused.state, "refused");
      assert.match(refused.refused ?? "", /moved before this pass was saved/u);
      assert.strictEqual(yield* orchestratorNow, PERSON_PICK);
    }).pipe(
      Effect.provide(
        Layer.merge(
          toolsLayer({
            onRead: (settings) =>
              settings
                .updateSettings({ threadRoles: { orchestrators: { [PROJECT]: PERSON_PICK } } })
                .pipe(Effect.provide(targetsLayer), Effect.orDie, Effect.asVoid),
          }),
          targetsLayer,
        ),
      ),
    ),
  );

  it.effect("fails closed where the server cannot check the new thread", () =>
    Effect.gen(function* () {
      const refused = answered(yield* call({ threadId: NEXT }));
      assert.strictEqual(refused.state, "refused");
      assert.match(refused.refused ?? "", /cannot be checked here/u);
      assert.strictEqual(yield* orchestratorNow, ORCH);
    }).pipe(Effect.provide(toolsLayer())),
  );

  it.effect(
    "refuses an MCP client outside a T3 thread: the tool is hidden and its handler refuses",
    () =>
      Effect.gen(function* () {
        // Through the server: an outside client is not offered the tool at all.
        const hidden = yield* call({ threadId: NEXT }, null).pipe(Effect.flip);
        assert.match(String(hidden), /role_pass/u);
        // The handler itself, should the tool ever be offered: no calling thread, no pass.
        const refused = yield* rolePassCall({ threadId: NEXT }).pipe(
          Effect.provideService(McpInvocationContext.McpInvocationContext, scopeOf(null)),
          Effect.flip,
        );
        assert.strictEqual(refused._tag, "OrchestratorMcpFailure");
        assert.match(refused.message, /not running inside a T3 thread/u);
        assert.strictEqual(yield* orchestratorNow, ORCH);
      }).pipe(Effect.provide(Layer.merge(toolsLayer(), targetsLayer))),
  );

  it.effect(
    "allows passing orchestrator to the retained assistant thread while assistant.enabled is off",
    () =>
      Effect.gen(function* () {
        const passed = answered(yield* call({ threadId: NEXT }));
        assert.strictEqual(passed.state, "passed");
        assert.strictEqual(passed.to, NEXT);
        const settings = yield* (yield* ServerSettingsService).getSettings;
        assert.strictEqual(settings.threadRoles.assistant, NEXT);
        assert.strictEqual(settings.threadRoles.orchestrators[PROJECT], NEXT);
      }).pipe(
        Effect.provide(
          Layer.merge(
            toolsLayer({
              onRead: (settings) =>
                settings
                  .updateSettings({ threadRoles: { assistant: NEXT } })
                  .pipe(Effect.provide(targetsLayer), Effect.orDie, Effect.asVoid),
            }),
            targetsLayer,
          ),
        ),
      ),
  );

  it.effect("keeps a person's assistant pick of the target made while the tool was reading", () =>
    Effect.gen(function* () {
      const refused = answered(yield* call({ threadId: NEXT }));
      assert.strictEqual(refused.state, "refused");
      assert.match(refused.refused ?? "", /made the assistant before this pass was saved/u);
      const roles = (yield* (yield* ServerSettingsService).getSettings).threadRoles;
      assert.deepStrictEqual<unknown>(roles, {
        assistant: NEXT,
        orchestrators: { [PROJECT]: ORCH },
      });
    }).pipe(
      Effect.provide(
        Layer.merge(
          toolsLayer({
            assistant: NEXT,
            assistantEnabled: false,
            onRead: (settings) =>
              settings
                .updateSettings({ assistant: { enabled: true } })
                .pipe(Effect.provide(targetsLayer), Effect.orDie, Effect.asVoid),
          }),
          targetsLayer,
        ),
      ),
    ),
  );

  it.effect.each([
    { who: "target", archive: NEXT },
    { who: "caller", archive: ORCH },
  ])("refuses when a person archives the $who while the tool was reading", ({ archive }) =>
    Effect.gen(function* () {
      const refused = answered(yield* call({ threadId: NEXT }));
      assert.strictEqual(refused.state, "refused");
      assert.match(refused.refused ?? "", /can no longer hold the role/u);
      assert.strictEqual(yield* orchestratorNow, ORCH);
    }).pipe(
      Effect.provide(
        Layer.merge(
          toolsLayer({
            onRead: () =>
              Effect.sync(() => {
                archived.add(archive);
              }),
          }),
          targetsLayer,
        ),
      ),
    ),
  );

  it.effect("refuses a target a linked machine below full access started", () =>
    Effect.gen(function* () {
      const refused = answered(yield* call({ threadId: FENCED }));
      assert.strictEqual(refused.state, "refused");
      assert.match(refused.refused ?? "", /linked machine paired below full access/u);
      assert.strictEqual(yield* orchestratorNow, ORCH);
      // A full-access link is not fenced: its thread can take the role.
      assert.strictEqual(answered(yield* call({ threadId: FULL_LINK })).state, "passed");
      assert.strictEqual(yield* orchestratorNow, FULL_LINK);
    }).pipe(Effect.provide(Layer.merge(toolsLayer(), targetsLayer))),
  );

  it.effect("refuses a caller a linked machine below full access started, even as holder", () =>
    Effect.gen(function* () {
      const result = yield* call({ threadId: NEXT }, FENCED);
      assert.isTrue(result.isError === true);
      assert.match(JSON.stringify(result.content), /linked environment/u);
      assert.strictEqual(yield* orchestratorNow, FENCED);
    }).pipe(Effect.provide(Layer.merge(toolsLayer({ orchestrator: FENCED }), targetsLayer))),
  );
});
