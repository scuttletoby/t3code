// Fork (calm sidebar CAL6, an owner decision): who may pass the orchestrator role, to which
// thread, and the compare-and-set save through the real settings file. The tool on the MCP server
// is in mcp/toolkits/waits/rolePass.test.ts.
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { type ProjectId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  DEFAULT_SERVER_SETTINGS,
  ServerSettingsError,
  type ThreadRoles,
} from "@t3tools/contracts/settings";
import { ForkSettingsWriteError } from "@t3tools/shared/forkSettingsPatch";
import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ServerSettingsModule from "../serverSettings.ts";
import {
  type RolePassThread,
  roleChangePatch,
  roleMarkDecision,
  rolePassDecision,
  ThreadRolePassSave,
  threadRolePassSaveProblem,
} from "./threadRolePass.ts";
import { type ThreadRoleTarget, ThreadRoleTargets } from "./threadRoleTargets.ts";
import { defaultsMarker } from "./installDefaults.ts";

const id = (value: string) => value as ThreadId;
const P1 = "project-1" as ProjectId;
const roles = (
  assistant: string | null,
  orchestrators: Record<string, string> = {},
): ThreadRoles => ({
  assistant: assistant === null ? null : id(assistant),
  orchestrators: orchestrators as ThreadRoles["orchestrators"],
});

const thread = (name: string, over: Partial<RolePassThread> = {}): RolePassThread => ({
  id: id(name),
  projectId: P1,
  listed: true,
  delegated: false,
  fenced: false,
  archived: false,
  ...over,
});
const ORCH = thread("orch");
const NEXT = thread("next");

const decide = (
  current: ThreadRoles,
  target: RolePassThread | null,
  caller: RolePassThread = ORCH,
  targetId: ThreadId = target?.id ?? id("gone"),
  assistantEnabled = true,
) => rolePassDecision(current, caller, targetId, target, assistantEnabled);

const reasonOf = (decision: ReturnType<typeof rolePassDecision>) =>
  decision.type === "refused" ? decision.reason : `not refused: ${decision.type}`;

describe("role_pass decision", () => {
  it("passes the caller's own orchestrator role to a top-level thread of its project", () => {
    assert.deepStrictEqual(decide(roles(null, { [P1]: "orch" }), NEXT), {
      type: "pass",
      projectId: P1,
      from: id("orch"),
      to: id("next"),
    });
  });

  it("is `already` on a repeat after the pass, and for the holder naming itself", () => {
    // The caller no longer holds the role after its pass; the repeat still changes nothing.
    assert.deepStrictEqual(decide(roles(null, { [P1]: "next" }), NEXT), {
      type: "already",
      projectId: P1,
      to: id("next"),
    });
    assert.strictEqual(decide(roles(null, { [P1]: "orch" }), ORCH).type, "already");
  });

  it("refuses a caller that holds no role: empty or old settings, another holder, the assistant", () => {
    for (const current of [
      roles(null),
      roles(null, { [P1]: "someone-else" }),
      roles(null, { "project-2": "orch" }),
      roles("orch"),
    ]) {
      assert.match(reasonOf(decide(current, NEXT)), /not its project's orchestrator/u);
    }
  });

  it("refuses a caller whose pointer the calm sidebar reads as no role", () => {
    const current = roles(null, { [P1]: "orch" });
    for (const caller of [
      thread("orch", { archived: true }),
      thread("orch", { listed: false }),
      thread("orch", { delegated: true }),
      thread("orch", { fenced: true }),
    ]) {
      assert.match(reasonOf(decide(current, NEXT, caller)), /not its project's orchestrator/u);
    }
  });

  it("refuses a caller that cannot hold a role before telling it who holds the role", () => {
    // Naming the holder must not answer `already` to a sub-agent, side chat or fenced thread.
    const current = roles(null, { [P1]: "next" });
    for (const caller of [
      thread("child", { listed: false }),
      thread("linked", { fenced: true }),
      thread("old", { archived: true }),
    ]) {
      assert.match(reasonOf(decide(current, NEXT, caller)), /not its project's orchestrator/u);
    }
  });

  it("is not `already` when the pointer names a thread that cannot hold the role", () => {
    // A pointer to a deleted or archived thread is no role: the stale holder is not reported as set.
    const current = roles(null, { [P1]: "next" });
    assert.strictEqual(decide(current, null, ORCH, id("next")).type, "refused");
    assert.strictEqual(decide(current, thread("next", { archived: true })).type, "refused");
    // A thread that is also the assistant shows as the assistant, so it holds no orchestrator role.
    assert.strictEqual(decide(roles("next", { [P1]: "next" }), NEXT).type, "refused");
  });

  it("refuses each target that cannot hold the role", () => {
    const current = roles(null, { [P1]: "orch" });
    const cases: ReadonlyArray<readonly [RolePassThread | null, RegExp]> = [
      [null, /does not exist or is deleted/u],
      [thread("next", { projectId: "project-2" as ProjectId }), /another project/u],
      [thread("next", { listed: false }), /sub-agent or side chat/u],
      [thread("next", { delegated: true }), /delegated from a linked machine/u],
      [thread("next", { fenced: true }), /linked machine paired below full access/u],
      [thread("next", { archived: true }), /archived/u],
    ];
    for (const [target, reason] of cases) {
      assert.match(reasonOf(decide(current, target, ORCH, id("next"))), reason);
    }
    assert.match(reasonOf(decide(roles("next", { [P1]: "orch" }), NEXT)), /is the assistant/u);
    // When assistant.enabled is off, a retained assistant pointer does not block passing.
    assert.deepStrictEqual(decide(roles("next", { [P1]: "orch" }), NEXT, ORCH, id("next"), false), {
      type: "pass",
      projectId: P1,
      from: id("orch"),
      to: id("next"),
    });
    assert.strictEqual(
      decide(roles("next", { [P1]: "next" }), NEXT, ORCH, id("next"), false).type,
      "already",
    );
  });

  it("patches only the project's orchestrator entry", () => {
    assert.deepStrictEqual(
      roleChangePatch(roles(null, { [P1]: "orch" }), {
        projectId: P1,
        from: id("orch"),
        to: id("next"),
      }),
      { threadRoles: { orchestrators: { [P1]: id("next") } } },
    );
  });

  it("a pass carries the caller's marks to the new holder and drops the dead ones", () => {
    const current: ThreadRoles = {
      ...roles(null, { [P1]: "orch" }),
      subOrchestrators: { [id("sub")]: id("orch"), [id("next")]: id("orch") },
      gardeners: { [id("gone")]: id("orch") },
    };
    assert.deepStrictEqual(
      roleChangePatch(current, {
        projectId: P1,
        from: id("orch"),
        to: id("next"),
        drop: [id("gone")],
      }),
      {
        threadRoles: {
          orchestrators: { [P1]: id("next") },
          subOrchestrators: { [id("sub")]: id("next"), [id("next")]: null },
          gardeners: { [id("gone")]: null },
        },
      },
    );
  });
});

describe("role_pass marks", () => {
  const current: ThreadRoles = {
    ...roles(null, { [P1]: "orch" }),
    subOrchestrators: { [id("next")]: id("orch") },
    gardeners: { [id("old-gardener")]: id("orch") },
  };
  const mark = (target: RolePassThread | null, role: "subOrchestrator" | "gardener" | "none") =>
    roleMarkDecision(current, ORCH, target?.id ?? id("gone"), target, role);

  it("marks a gardener in place of the old one, and the thread loses its other mark", () => {
    const decision = mark(NEXT, "gardener");
    assert.strictEqual(decision.type, "mark");
    if (decision.type !== "mark") return;
    assert.deepStrictEqual(roleChangePatch(current, decision), {
      threadRoles: {
        subOrchestrators: { [id("next")]: null },
        gardeners: { [id("next")]: id("orch"), [id("old-gardener")]: null },
      },
    });
    assert.strictEqual(mark(NEXT, "subOrchestrator").type, "already");
  });

  it("refuses a caller that is not the orchestrator, itself, and a thread that cannot hold a role", () => {
    assert.match(
      reasonOf(roleMarkDecision(current, NEXT, id("orch"), ORCH, "gardener")),
      /not its project's orchestrator/u,
    );
    assert.match(reasonOf(mark(ORCH, "gardener")), /cannot also work under itself/u);
    assert.match(reasonOf(mark(thread("x", { archived: true }), "gardener")), /archived/u);
    assert.match(reasonOf(mark(null, "subOrchestrator")), /does not exist/u);
  });

  it("clears a mark without reading the thread, so a deleted gardener's mark can go", () => {
    const decision = roleMarkDecision(current, ORCH, id("old-gardener"), null, "none");
    assert.strictEqual(decision.type, "mark");
    if (decision.type !== "mark") return;
    assert.deepStrictEqual(roleChangePatch(current, decision), {
      threadRoles: { gardeners: { [id("old-gardener")]: null } },
    });
  });
});

const top = (projectId: string): ThreadRoleTarget => ({
  projectId,
  listed: true,
  delegated: false,
  fenced: false,
  archived: false,
});
const THREADS: Record<string, ThreadRoleTarget | null> = {
  orch: top(P1),
  next: top(P1),
  "person-pick": top(P1),
};
const targetsOf = (threads: Record<string, ThreadRoleTarget | null>) =>
  Layer.succeed(
    ThreadRoleTargets,
    ThreadRoleTargets.of({ find: (threadId) => Effect.succeed(threads[threadId] ?? null) }),
  );

const PASS = { projectId: P1, from: id("orch"), to: id("next") };
const problem = (
  current: ThreadRoles,
  next: ThreadRoles,
  pass: typeof PASS | null = PASS,
  assistantEnabled = true,
) =>
  threadRolePassSaveProblem(
    { assistant: { enabled: assistantEnabled }, threadRoles: current },
    { threadRoles: next },
  ).pipe(Effect.provideService(ThreadRolePassSave, pass), Effect.provide(targetsOf(THREADS)));

describe("role_pass save check", () => {
  it.effect("leaves every other save alone", () =>
    Effect.gen(function* () {
      assert.isUndefined(
        yield* threadRolePassSaveProblem(DEFAULT_SERVER_SETTINGS, {
          threadRoles: roles("anyone", { [P1]: "anyone" }),
        }),
      );
    }),
  );

  it.effect("lets a pass over settings that still name the caller", () =>
    Effect.gen(function* () {
      const current = roles("assistant", { [P1]: "orch", "project-2": "other" });
      const next = roles("assistant", { [P1]: "next", "project-2": "other" });
      assert.isUndefined(yield* problem(current, next));
    }),
  );

  it.effect("refuses a pass once the role moved, or over settings with no role", () =>
    Effect.gen(function* () {
      for (const current of [roles(null, { [P1]: "person-pick" }), roles(null)]) {
        assert.match(
          (yield* problem(current, roles(null, { [P1]: "next" }))) ?? "",
          /moved before this pass was saved/u,
        );
      }
    }),
  );

  it.effect(
    "refuses a pass once a person made the caller or the target the assistant while on",
    () =>
      Effect.gen(function* () {
        for (const assistant of ["next", "orch"]) {
          const current = roles(assistant, { [P1]: "orch" });
          assert.match(
            (yield* problem(current, roles(assistant, { [P1]: "next" }))) ?? "",
            /made the assistant before this pass was saved/u,
          );
          // While assistant.enabled is off, a retained assistant pointer does not veto the pass.
          assert.isUndefined(
            yield* problem(current, roles(assistant, { [P1]: "next" }), PASS, false),
          );
        }
      }),
  );

  it.effect("reads both threads again: one archived or gone meanwhile stops the pass", () =>
    Effect.gen(function* () {
      const current = roles(null, { [P1]: "orch" });
      const next = roles(null, { [P1]: "next" });
      for (const changed of [
        { orch: { ...top(P1), archived: true } },
        { next: { ...top(P1), archived: true } },
        { next: { ...top(P1), fenced: true } },
        { next: null },
      ]) {
        const reason = yield* threadRolePassSaveProblem(
          { assistant: { enabled: true }, threadRoles: current },
          { threadRoles: next },
        ).pipe(
          Effect.provideService(ThreadRolePassSave, PASS),
          Effect.provide(targetsOf({ ...THREADS, ...changed })),
        );
        assert.match(reason ?? "", /can no longer hold the role/u);
      }
      const unchecked = yield* threadRolePassSaveProblem(
        { assistant: { enabled: true }, threadRoles: current },
        { threadRoles: next },
      ).pipe(Effect.provideService(ThreadRolePassSave, PASS));
      assert.match(unchecked ?? "", /cannot be checked here/u);
    }),
  );

  it.effect("refuses a pass that changes anything but its one entry", () =>
    Effect.gen(function* () {
      const current = roles(null, { [P1]: "orch", "project-2": "other" });
      for (const next of [
        roles("next", { [P1]: "next", "project-2": "other" }),
        roles(null, { [P1]: "next" }),
        roles(null, { [P1]: "elsewhere", "project-2": "other" }),
        roles(null, { [P1]: "next", "project-2": "other", "project-3": "x" }),
      ]) {
        assert.match((yield* problem(current, next)) ?? "", /only its project's orchestrator/u);
      }
    }),
  );
});

const targets = targetsOf(THREADS);

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))(
  "role_pass saves through the settings file",
  (it) => {
    const layerServerSettings = () =>
      ServerSettingsModule.layer.pipe(
        Layer.provide(ServerSecretStore.layer),
        Layer.provide(ManagedPolicy.layerTest()),
        Layer.provideMerge(Layer.fresh(SqlitePersistence.layerMemory)),
        Layer.provideMerge(
          Layer.fresh(ServerConfig.layerTest(process.cwd(), { prefix: "t3code-role-pass-test-" })),
        ),
        Layer.merge(targets),
      );

    const readFile = Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      return JSON.parse(yield* fs.readFileString(config.settingsPath)) as Record<string, unknown>;
    });

    /** Writes `start` as the settings file, loads it, then saves the pass. */
    const passOver = (start: Record<string, unknown>) =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        // An install past its first start, so the file is saved over as written.
        yield* fs.writeFileString(defaultsMarker(config.settingsPath), "new\n");
        yield* fs.writeFileString(config.settingsPath, JSON.stringify(start));
        const service = yield* ServerSettingsModule.ServerSettingsService;
        yield* service.getSettings;
        return yield* service
          .updateSettings(roleChangePatch(roles(null, { [P1]: "orch" }), PASS))
          .pipe(Effect.provideService(ThreadRolePassSave, PASS));
      });

    it.effect("moves only the project's entry and keeps the other roles", () =>
      Effect.gen(function* () {
        const saved = yield* passOver({
          threadRoles: {
            assistant: "assistant",
            orchestrators: { [P1]: "orch", "project-2": "x" },
          },
        });
        assert.deepStrictEqual<unknown>(saved.threadRoles, {
          assistant: "assistant",
          orchestrators: { [P1]: "next", "project-2": "x" },
        });
        assert.deepStrictEqual((yield* readFile).threadRoles, {
          assistant: "assistant",
          orchestrators: { [P1]: "next", "project-2": "x" },
        });
      }).pipe(Effect.provide(layerServerSettings())),
    );

    it.effect("keeps a person's pick made after the tool read the settings", () =>
      Effect.gen(function* () {
        // The file a person saved a moment ago: the tool read "orch", the file now says "person-pick".
        const start = { threadRoles: { orchestrators: { [P1]: "person-pick" } } };
        const error = yield* passOver(start).pipe(Effect.flip);
        assert.instanceOf(error, ServerSettingsError);
        assert.instanceOf(error.cause, ForkSettingsWriteError);
        assert.match((error.cause as Error).message, /moved before this pass was saved/u);
        assert.deepStrictEqual(yield* readFile, start);
      }).pipe(Effect.provide(layerServerSettings())),
    );

    it.effect("refuses over an old file with no roles and writes nothing", () =>
      Effect.gen(function* () {
        const start = { enableAgentBrowserAccess: false };
        const error = yield* passOver(start).pipe(Effect.flip);
        assert.match((error.cause as Error).message, /moved before this pass was saved/u);
        assert.deepStrictEqual(yield* readFile, start);
      }).pipe(Effect.provide(layerServerSettings())),
    );
  },
);
