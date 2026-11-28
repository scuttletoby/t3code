/**
 * Fork (assistant, issue 879 item 3): `t3_thread_roles`, the role pointers as the assistant reads
 * them. The question: does each pointer say whether its thread holds the role now, by the same
 * marks as the Settings list (missing, deleted, archived, child, moved), with the project and thread
 * titles, and does the call read the person's `threadRoles` without changing anything?
 */
import { expect, it } from "@effect/vitest";
import {
  ProjectId,
  ProviderInstanceId,
  ThreadId,
  type OrchestrationV2ThreadShell,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { liveThreadShell } from "../mcp/McpToolAccess.testkit.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as Project from "../project/ProjectService.ts";
import * as Settings from "../serverSettings.ts";
import {
  threadRolePointers,
  threadRoleProblem,
  threadRoleRows,
  threadRolesCall,
} from "./threadRolesTool.ts";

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

const subagentLineage = (): OrchestrationV2ThreadShell["lineage"] => ({
  rootThreadId: ThreadId.make("root"),
  parentThreadId: ThreadId.make("root"),
  relationshipToParent: "subagent",
});

it("marks a pointer as the Settings list does, in its order of checks", () => {
  expect(threadRoleProblem(undefined, null)).toBe("missing");
  expect(threadRoleProblem(null, WEB)).toBe("missing");
  // Deleted wins over every other mark, as in the Settings list.
  expect(threadRoleProblem(thread("t", { deletedAt: WHEN, archivedAt: WHEN }), WEB)).toBe(
    "deleted",
  );
  expect(threadRoleProblem(thread("t", { lineage: subagentLineage() }), WEB)).toBe("child");
  expect(
    threadRoleProblem(
      thread("t", {
        lineage: {
          rootThreadId: ThreadId.make("t"),
          parentThreadId: null,
          relationshipToParent: null,
          sideChat: true,
        },
      }),
      WEB,
    ),
  ).toBe("child");
  expect(
    threadRoleProblem(
      thread("t", {
        delegatedFrom: {
          environmentId: "env-other" as never,
          threadId: ThreadId.make("p"),
        } as never,
      }),
      WEB,
    ),
  ).toBe("child");
  // Moved before archived: an archived thread in another project is moved.
  expect(threadRoleProblem(thread("t", { projectId: API, archivedAt: WHEN }), WEB)).toBe("moved");
  expect(threadRoleProblem(thread("t", { archivedAt: WHEN }), WEB)).toBe("archived");
  expect(threadRoleProblem(thread("t"), WEB)).toBeNull();
  // The assistant has no project, so any project fits.
  expect(threadRoleProblem(thread("t", { projectId: API }), null)).toBeNull();
});

it("lists the assistant first, then each orchestrator in the file's order", () => {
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
    },
    {
      role: "orchestrator",
      projectId: GONE_PROJECT,
      projectTitle: null,
      threadId: "o-gone",
      threadTitle: null,
      problem: "missing",
    },
    {
      role: "orchestrator",
      projectId: API,
      projectTitle: "Api",
      threadId: "o-deleted",
      threadTitle: null,
      problem: "deleted",
    },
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
  ["o-web", thread("o-web", { title: "Web orchestrator" })],
  ["o-api", thread("o-api", { projectId: API, archivedAt: WHEN, title: "Api orchestrator" })],
]);

const worldLayer = (capabilities: ReadonlySet<"orchestration">) =>
  Layer.mergeAll(
    Layer.succeed(McpInvocationContext.McpInvocationContext, {
      ...SCOPE,
      capabilities,
    } as never),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      getThreadShell: (threadId) => Effect.succeed(SHELLS.get(threadId) ?? null),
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
    expect(result.note).toContain("holds no role now");
    // It changes nothing: the pointers are as the person saved them.
    const settings = yield* Settings.ServerSettingsService.pipe(
      Effect.flatMap((service) => service.getSettings),
    );
    expect(settings.threadRoles.orchestrators[GONE_PROJECT]).toBe("o-missing");
  }).pipe(Effect.provide(worldLayer(new Set(["orchestration"])))),
);

it.effect("is refused to a credential that cannot read threads", () =>
  Effect.gen(function* () {
    const failure = yield* Effect.flip(threadRolesCall());
    expect(failure).toMatchObject({ code: "capability_denied" });
  }).pipe(Effect.provide(worldLayer(new Set()))),
);
