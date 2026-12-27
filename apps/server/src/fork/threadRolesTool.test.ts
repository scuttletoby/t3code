/**
 * Fork (assistant, issue 879 item 3): `t3_thread_roles`, the role pointers as the assistant reads
 * them. Does each pointer say whether its thread holds the role now (the shared rule, tested in
 * contracts threadRoles.test.ts), with the project and thread titles, and does the call read the
 * person's `threadRoles` without changing anything?
 */
import { expect, it } from "@effect/vitest";
import { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import { liveThreadShell } from "../mcp/McpToolAccess.testkit.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as Project from "../project/ProjectService.ts";
import * as Settings from "../serverSettings.ts";
import { OPTION_CASE_PROVIDERS } from "./modelPolicyOptions.testkit.ts";
import { threadRolePointers, threadRoleRows, threadRolesCall } from "./threadRolesTool.ts";

const WHEN = DateTime.makeUnsafe("2026-11-28T00:00:00.000Z");
const WEB = ProjectId.make("project:web");
const API = ProjectId.make("project:api");
const GONE_PROJECT = ProjectId.make("project:gone");

const thread = (
  id: string,
  overrides: Partial<OrchestrationV2ThreadShell> = {},
): OrchestrationV2ThreadShell => ({
  ...liveThreadShell(ThreadId.make(id)),
  projectId: WEB,
  title: `Title of ${id}`,
  ...overrides,
});

it("lists the assistant first, then each orchestrator, then each sub-orchestrator with its lead", () => {
  expect(threadRolePointers(null)).toEqual([]);
  expect(threadRolePointers({ assistant: null, orchestrators: {} })).toEqual([]);
  expect(
    threadRolePointers({
      assistant: ThreadId.make("a"),
      orchestrators: { [WEB]: ThreadId.make("o-web"), [API]: ThreadId.make("o-api") },
    }),
  ).toEqual([
    { role: "assistant", projectId: null, threadId: "a" },
    { role: "orchestrator", projectId: WEB, threadId: "o-web" },
    { role: "orchestrator", projectId: API, threadId: "o-api" },
  ]);
  expect(
    threadRolePointers({
      assistant: null,
      orchestrators: { [WEB]: ThreadId.make("o-web") },
      subOrchestrators: {
        [ThreadId.make("s")]: ThreadId.make("o-web"),
        [ThreadId.make("stale")]: ThreadId.make("gone"),
      },
    }),
  ).toEqual([
    { role: "orchestrator", projectId: WEB, threadId: "o-web" },
    { role: "subOrchestrator", projectId: WEB, threadId: "s", orchestratorThreadId: "o-web" },
    { role: "subOrchestrator", projectId: null, threadId: "stale", orchestratorThreadId: "gone" },
  ]);
  expect(
    threadRolePointers(
      {
        assistant: ThreadId.make("a"),
        orchestrators: { [WEB]: ThreadId.make("o-web"), [API]: ThreadId.make("o-api") },
      },
      false,
    ),
  ).toEqual([
    { role: "orchestrator", projectId: WEB, threadId: "o-web" },
    { role: "orchestrator", projectId: API, threadId: "o-api" },
  ]);
});

it("names the titles it has and leaves out a deleted thread's title", () => {
  const rows = threadRoleRows(
    [
      { role: "orchestrator", projectId: WEB, threadId: ThreadId.make("o-web") },
      { role: "orchestrator", projectId: GONE_PROJECT, threadId: ThreadId.make("o-gone") },
      { role: "orchestrator", projectId: API, threadId: ThreadId.make("o-deleted") },
    ],
    new Map([
      [ThreadId.make("o-web"), thread("o-web")],
      [ThreadId.make("o-gone"), null],
      [ThreadId.make("o-deleted"), thread("o-deleted", { projectId: API, deletedAt: WHEN })],
    ]),
    new Map([
      [WEB, "Web"],
      [API, "Api"],
    ]),
  );
  expect(rows).toEqual([
    {
      role: "orchestrator",
      projectId: WEB,
      projectTitle: "Web",
      threadId: "o-web",
      threadTitle: "Title of o-web",
      problem: null,
      modelProblem: null,
    },
    {
      role: "orchestrator",
      projectId: GONE_PROJECT,
      projectTitle: null,
      threadId: "o-gone",
      threadTitle: null,
      problem: "missing",
      modelProblem: null,
    },
    {
      role: "orchestrator",
      projectId: API,
      projectTitle: "Api",
      threadId: "o-deleted",
      threadTitle: null,
      problem: "deleted",
      modelProblem: null,
    },
  ]);
});

it("reports an orchestrator that names no effort, never the assistant or a row with no role", () => {
  const noEffort = { instanceId: ProviderInstanceId.make("kiro"), model: "kiro-model" };
  const rows = threadRoleRows(
    [
      { role: "assistant", projectId: null, threadId: ThreadId.make("a") },
      { role: "orchestrator", projectId: WEB, threadId: ThreadId.make("o-web") },
      { role: "orchestrator", projectId: API, threadId: ThreadId.make("o-api") },
      { role: "orchestrator", projectId: WEB, threadId: ThreadId.make("o-set") },
    ],
    new Map([
      [ThreadId.make("a"), thread("a", { modelSelection: noEffort })],
      [ThreadId.make("o-web"), thread("o-web", { modelSelection: noEffort })],
      [
        ThreadId.make("o-api"),
        thread("o-api", { projectId: API, archivedAt: WHEN, modelSelection: noEffort }),
      ],
      [
        ThreadId.make("o-set"),
        thread("o-set", {
          modelSelection: { ...noEffort, options: [{ id: "reasoningEffort", value: "high" }] },
        }),
      ],
    ]),
    new Map([[WEB, "Web"]]),
    OPTION_CASE_PROVIDERS,
  );
  expect(rows.map((row) => [row.threadId, row.problem, row.modelProblem])).toEqual([
    ["a", null, null],
    ["o-web", null, expect.stringContaining("no effort set")],
    ["o-api", "archived", null],
    ["o-set", null, null],
  ]);
});

const SCOPE = {
  environmentId: "env-here" as never,
  requestNamespace: "provider:roles",
  thread: {
    threadId: ThreadId.make("a"),
    providerSessionId: "provider:roles",
    providerInstanceId: ProviderInstanceId.make("claudeAgent"),
  },
  client: undefined,
  capabilities: new Set(["orchestration" as const]),
  issuedAt: 0,
};

const SHELLS = new Map<string, OrchestrationV2ThreadShell>([
  ["a", thread("a", { projectId: ProjectId.make("project:scratch"), title: "Assistant" })],
  [
    "o-web",
    thread("o-web", {
      title: "Web orchestrator",
      modelSelection: { instanceId: ProviderInstanceId.make("kiro"), model: "kiro-model" },
    }),
  ],
  ["o-api", thread("o-api", { projectId: API, archivedAt: WHEN, title: "Api orchestrator" })],
]);

const worldLayer = (capabilities: ReadonlySet<"orchestration">, assistantEnabled = true) =>
  Layer.mergeAll(
    Layer.succeed(McpInvocationContext.McpInvocationContext, {
      ...SCOPE,
      capabilities,
    } as never),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      getThreadShell: (threadId) => Effect.succeed(SHELLS.get(threadId) ?? null),
    }),
    Layer.mock(ProviderRegistry.ProviderRegistry)({
      getProviders: Effect.succeed(OPTION_CASE_PROVIDERS),
    }),
    Layer.mock(Project.ProjectService)({
      getById: (projectId) =>
        Effect.succeed(
          projectId === WEB
            ? Option.some({ title: "Web" } as never)
            : projectId === API
              ? Option.some({ title: "Api" } as never)
              : Option.none(),
        ),
    }),
    Settings.ServerSettingsService.layerTest({
      assistant: { enabled: assistantEnabled },
      threadRoles: {
        assistant: ThreadId.make("a"),
        orchestrators: {
          [WEB]: ThreadId.make("o-web"),
          [API]: ThreadId.make("o-api"),
          [GONE_PROJECT]: ThreadId.make("o-missing"),
        },
      },
    }),
  );

it.effect("reads the person's threadRoles and checks each thread on this server", () =>
  Effect.gen(function* () {
    const result = yield* threadRolesCall();
    expect(
      result.roles.map((row) => [row.role, row.projectTitle, row.threadTitle, row.problem]),
    ).toEqual([
      ["assistant", null, "Assistant", null],
      ["orchestrator", "Web", "Web orchestrator", null],
      ["orchestrator", "Api", "Api orchestrator", "archived"],
      ["orchestrator", null, null, "missing"],
    ]);
    // The web orchestrator's model has an effort control on this machine and it names none.
    expect(result.roles.map((row) => row.modelProblem !== null)).toEqual([
      false,
      true,
      false,
      false,
    ]);
    expect(result.note).toContain("modelProblem");
    expect(result.note).toContain("holds no role now");
    // It changes nothing: the pointers are as the person saved them.
    const settings = yield* Settings.ServerSettingsService.pipe(
      Effect.flatMap((service) => service.getSettings),
    );
    expect(settings.threadRoles.orchestrators[GONE_PROJECT]).toBe("o-missing");
  }).pipe(Effect.provide(worldLayer(new Set(["orchestration"])))),
);

it.effect("omits the assistant row while assistant.enabled is off, keeping orchestrators", () =>
  Effect.gen(function* () {
    const result = yield* threadRolesCall();
    expect(result.roles.map((row) => [row.role, row.threadId])).toEqual([
      ["orchestrator", "o-web"],
      ["orchestrator", "o-api"],
      ["orchestrator", "o-missing"],
    ]);
  }).pipe(Effect.provide(worldLayer(new Set(["orchestration"]), false))),
);

it.effect("is refused to a credential that cannot read threads", () =>
  Effect.gen(function* () {
    const failure = yield* Effect.flip(threadRolesCall());
    expect(failure).toMatchObject({ code: "capability_denied" });
  }).pipe(Effect.provide(worldLayer(new Set()))),
);
