// oxlint-disable effecttsgo/node-builtin-import -- reads the upstream source to count its fork lines.
/**
 * Fork: the delegation checks' seam. The upstream `OrchestratorMcpService.ts` keeps only the seat
 * calls; this file fails if a fork check is inlined there again. The checks themselves are tested
 * here, in the usage and slot gate tests, and on every launch path in `delegateOwnOptions.test.ts`.
 */
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  CommandId,
  DEFAULT_PLACEMENT_SETTINGS,
  DEFAULT_SERVER_SETTINGS,
  type OrchestratorMcpTarget,
  ProjectId,
  ProviderInstanceId,
  type OrchestrationV2ThreadProjection,
  type ServerProvider,
  ThreadId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";

import * as ServerConfig from "../config.ts";
import * as OrchestratorMcpService from "../mcp/OrchestratorMcpService.ts";
import * as ProcessRunner from "../processRunner.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as ThreadLaunchService from "../orchestration-v2/ThreadLaunchService.ts";
import * as ThreadManagementService from "../orchestration-v2/ThreadManagementService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import type { InstancePace } from "../usage/UsagePacer.ts";
import { makeWorkAdmissionGate, memoryDrainStore, WorkAdmission } from "../workAdmission.ts";
import * as UsagePacer from "../usage/UsagePacer.ts";
import * as DelegateChecks from "./delegateChecks.ts";
import { FillerStart } from "./fillerParentRun.ts";
import * as PacingExemption from "./pacingExemption.ts";
import * as PlacementAdvice from "./placementAdvice.ts";
import { STARTER_MCP_PROFILES_FILE } from "./starterMcpProfiles.ts";

const UPSTREAM_FILE = new URL("../mcp/OrchestratorMcpService.ts", import.meta.url);

/** The body of one service method: from its `Effect.fn` name to the next method's. */
const methodBody = (source: string, method: string) => {
  const start = source.indexOf(`${method}: Effect.fn("OrchestratorMcpService.${method}")`);
  assert.isAtLeast(start, 0, `method ${method} not found in OrchestratorMcpService.ts`);
  const next = source.indexOf(': Effect.fn("OrchestratorMcpService.', start + method.length + 20);
  return source.slice(start, next === -1 ? undefined : next);
};

const count = (text: string, needle: string) => text.split(needle).length - 1;

/** The remote task read, a `const` beside the methods: to the next one. */
const remoteReadBody = (source: string) => {
  const start = source.indexOf(
    'const readRemoteTask = Effect.fn("OrchestratorMcpService.readRemoteTask")',
  );
  assert.isAtLeast(start, 0, "readRemoteTask not found in OrchestratorMcpService.ts");
  return source.slice(start, source.indexOf("Effect.fn(", start + 40));
};

describe("fork delegation checks: upstream seat calls", () => {
  const source = NodeFS.readFileSync(UPSTREAM_FILE, "utf8");

  it("the upstream file builds the checks once, from the fork module", () => {
    assert.strictEqual(count(source, 'from "../fork/delegateChecks.ts"'), 1);
    assert.strictEqual(count(source, "DelegateChecks.make("), 1);
  });

  it("delegate_task calls seat 1 and seat 2 once each, create_threads its seat, the remote read its own", () => {
    const delegateTask = methodBody(source, "delegateTask");
    const createThreads = methodBody(source, "createThreads");
    const seats = {
      beforeWorkspace: [delegateTask, 1],
      afterWorkspace: [delegateTask, 1],
      beforeCreateThread: [createThreads, 1],
      // The remote path has no seat: it takes its target's own options through the same rule.
      remoteTarget: [delegateTask, 1],
      // Placement P7: a worktree child for a linked machine, from the parent's pushed commit.
      remoteWorktree: [delegateTask, 1],
      // A remote task's status reads its prompts there, over upstream's fixed false/null.
      remotePrompts: [remoteReadBody(source), 1],
      // delegate_task's blocking wait ends when a person's steer arrives, and says so (steerIn.ts).
      steerEndsWait: [source, 1],
      steerNote: [source, 1],
    } as const;
    for (const [seat, [body, expected]] of Object.entries(seats)) {
      assert.strictEqual(count(body, `delegateChecks.${seat}(`), expected, `seat ${seat}`);
      assert.strictEqual(count(source, `delegateChecks.${seat}(`), expected, `seat ${seat} (file)`);
    }
    // Only through the checks, which read the model policy.
    assert.strictEqual(count(source, "DelegateChecks.remoteTarget("), 0, "remote target (bare)");
    // Every use of the built checks is one of the seats.
    const uses = source.match(/\bdelegateChecks\.(?!ts\b)\w+/g) ?? [];
    assert.deepStrictEqual(
      uses.toSorted(),
      Object.keys(seats)
        .map((seat) => `delegateChecks.${seat}`)
        .toSorted(),
    );
  });

  it("no fork check is inlined: the gates are reached only through the fork module", () => {
    for (const inlined of [
      "../slots/",
      "../usage/UsagePacer",
      "../usage/UsagePacingGate",
      "SlotGate",
      "slotGate",
      "UsagePacer",
      "usagePacer",
      "UsagePacingGate",
      "usagePacingGate",
      "usagePacingLowerEffort",
      "agentSlots",
    ]) {
      assert.strictEqual(count(source, inlined), 0, `"${inlined}" in OrchestratorMcpService.ts`);
    }
  });

  it("the fork lines in the upstream file stay pinned", () => {
    // New fork lines go through fork/delegateChecks.ts; raise this only with a reason in the PR.
    // 8: endsTaskWait's seat. 9: seat 2's command id and input. 11: placement P7. 13: a steer ends the wait (steerIn.ts).
    // 15: a send without a free agent slot is held, after upstream's checks (fork/heldMessages.ts).
    // 17: the slot filler's message to a child make-room stopped (fork/fillerParentRun.ts).
    assert.strictEqual(count(source, "// Fork:"), 17);
  });
});

const callerThreadId = ThreadId.make("thread:seam-parent");
/**
 * A new thread without a prompt, as create_threads passes it: it starts no run, so it takes no
 * agent slot (`OrchestratorMcpService.slotGate.test.ts` checks one that does).
 */
const child = { threadId: ThreadId.make("thread:seam-child"), index: 0, batch: [{}] };
const parent = {
  thread: {
    id: callerThreadId,
    projectId: ProjectId.make("project:seam"),
    runtimeMode: "full-access",
    modelSelection: { instanceId: ProviderInstanceId.make("codex"), model: "gpt-5.4" },
    lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: callerThreadId },
  },
} as unknown as Pick<OrchestrationV2ThreadProjection, "thread">;
const target: DelegateChecks.DelegateTarget = {
  modelSelection: { instanceId: ProviderInstanceId.make("codex"), model: "gpt-5.4" },
  supportedRuntimeModes: undefined,
};

/** Upstream's launch service for a parent whose project folder is a Git repository. */
const launchInGit = Layer.mock(ThreadLaunchService.ThreadLaunchService)({
  isNonGitProject: () => Effect.succeed(false),
});
/** Every service the checks may read but settings fails the test if it is read. */
const untouchedButSettings = Layer.mergeAll(
  Layer.mock(ThreadManagementService.ThreadManagementService)({}),
  Layer.mock(ThreadLaunchService.ThreadLaunchService)({
    isNonGitProject: () => Effect.die("project folder read"),
  }),
  Layer.mock(ProviderRegistry.ProviderRegistry)({ getProviders: Effect.die("providers read") }),
  Layer.mock(SlotGate.SlotGate)({
    acquire: () => Effect.die("slot acquired"),
    started: () => Effect.die("slot started"),
    release: () => Effect.die("slot released"),
  }),
);
/** Every service the checks may read fails the test if it is read. */
const untouched = Layer.merge(
  untouchedButSettings,
  Layer.mock(ServerSettings.ServerSettingsService)({ getSettings: Effect.die("settings read") }),
);
/** Settings with model policy and automatic failover off (so no provider lookup runs). */
const NO_POLICY_SETTINGS = {
  ...DEFAULT_SERVER_SETTINGS,
  accountFailover: false,
  modelPolicy: { mode: "off" as const, allow: [] },
};

/**
 * As {@link untouched}, but settings read with model policy and failover off (every thread on MCP
 * profile `all`), and each read counts: a new `create_threads` thread reads them for its MCP
 * profile check. Saves go to `saved`.
 */
const settingsCounted = (reads: { count: number }, saved: Array<unknown> = []) =>
  Layer.merge(
    untouchedButSettings,
    Layer.mock(ServerSettings.ServerSettingsService)({
      getSettings: Effect.sync(() => {
        reads.count += 1;
        return NO_POLICY_SETTINGS;
      }),
      updateSettings: (patch) =>
        Effect.sync(() => {
          saved.push(patch);
          return NO_POLICY_SETTINGS;
        }),
    }),
  );
const host: DelegateChecks.DelegateChecksHost = {
  resolveTarget: () => Effect.die("target resolved"),
  scanWorkspace: () => Effect.die("folder scanned"),
};

describe("fork delegation checks: runs again", () => {
  it.effect("a retry of an accepted delegation reads, scans and holds nothing", () =>
    Effect.gen(function* () {
      const checks = yield* DelegateChecks.make(host);
      const before = yield* checks.beforeWorkspace({
        isRetry: true,
        parent,
        requested: undefined,
        runtimeMode: undefined,
        cwd: "/work/project",
        target,
      });
      assert.deepStrictEqual(before, { target });
      const hold = yield* checks.afterWorkspace({ isRetry: true, callerThreadId, target });
      yield* hold.started(ThreadId.make("thread:seam-child"));
      yield* hold.release;
    }).pipe(Effect.scoped, Effect.provide(untouched)),
  );

  // Issue 884: `slots_full` before anything is read, so placement sends a worktree child elsewhere.
  it.effect("a drained machine refuses a new delegation at seat 1; a retry still passes", () =>
    Effect.gen(function* () {
      const gate = yield* makeWorkAdmissionGate({ drainStore: yield* memoryDrainStore });
      yield* gate.startDrain({ by: "owner", trigger: "owner" });
      const checks = yield* DelegateChecks.make(host);
      const seat = (isRetry: boolean) =>
        checks
          .beforeWorkspace({
            isRetry,
            parent,
            requested: undefined,
            runtimeMode: undefined,
            cwd: "/work/project",
            target,
          })
          .pipe(Effect.provideService(WorkAdmission, gate));
      const refused = yield* Effect.flip(seat(false));
      assert.strictEqual(refused.code, "slots_full");
      assert.include(refused.message, "is draining");
      assert.deepStrictEqual(yield* seat(true), { target });
    }).pipe(Effect.provide(untouched)),
  );

  const reads = { count: 0 };
  const saved: Array<unknown> = [];
  it.effect("create_threads' seat on a retry reads and saves nothing and keeps the target", () =>
    Effect.gen(function* () {
      const checks = yield* DelegateChecks.make(host);
      // A target without options reads nothing on a retry; a new thread reads the settings for
      // its MCP profile (launchMcpProfile.ts), its outside input mark (outsideInputMarks.ts), the
      // account order (empty: nothing more) and the model policy (off: nothing more).
      const fresh = yield* checks.beforeCreateThread({
        isRetry: false,
        child,
        parent,
        requested: { model: "gpt-5.4" },
        target,
      });
      assert.deepStrictEqual(fresh, { target });
      assert.strictEqual(reads.count, 4);
      const result = yield* checks.beforeCreateThread({
        isRetry: true,
        child,
        parent,
        requested: { model: "gpt-5.4" },
        target,
      });
      assert.deepStrictEqual(result, { target });
      // A retry keeps even an option the call did not name: it starts no work (the receipt holds
      // the target it was first dispatched with).
      const withAgent = agentTarget([{ id: "agent", value: "build" }]);
      const retry = yield* checks.beforeCreateThread({
        isRetry: true,
        child,
        parent,
        requested: { model: "big-pickle" },
        target: withAgent,
      });
      assert.deepStrictEqual(retry, { target: withAgent });
      const before = yield* checks.beforeWorkspace({
        isRetry: true,
        parent,
        requested: { model: "big-pickle" },
        runtimeMode: undefined,
        cwd: undefined,
        target: withAgent,
      });
      assert.deepStrictEqual(before, { target: withAgent });
      assert.strictEqual(reads.count, 4, "the retries read nothing");
      // A request that asks for the outside input mark (host tools): saved before the thread is
      // made, and not again on its retry.
      const asked = { ...child, batch: [{ outsideInput: true as const }] };
      const call = { child: asked, parent, requested: { model: "gpt-5.4" }, target };
      yield* checks.beforeCreateThread({ isRetry: true, ...call });
      assert.deepStrictEqual(saved, []);
      yield* checks.beforeCreateThread({ isRetry: false, ...call });
      assert.deepStrictEqual(saved, [{ hostToolsOutsideInput: { [child.threadId]: true } }]);
    }).pipe(Effect.provide(settingsCounted(reads, saved))),
  );
});

/** Pacing and the model policy off; placement in `mode`; slots off, so this machine is free. */
const placementIn = (mode: "off" | "advise") =>
  Layer.mergeAll(
    Layer.mock(ServerSettings.ServerSettingsService)({
      getSettings: Effect.succeed({
        ...NO_POLICY_SETTINGS,
        usagePacingGate: "off",
        agentSlots: { ...DEFAULT_SERVER_SETTINGS.agentSlots, enabled: false },
        placement: { ...DEFAULT_PLACEMENT_SETTINGS, mode },
      }),
    }),
    Layer.mock(ThreadManagementService.ThreadManagementService)({}),
    launchInGit,
    Layer.mock(ProviderRegistry.ProviderRegistry)({
      getProviders: Effect.succeed([] as ReadonlyArray<ServerProvider>),
    }),
    Layer.mock(SlotGate.SlotGate)({}),
  );

describe("fork delegation checks: placement advice (P6)", () => {
  const ask = (isRetry: boolean, isolation: "shared" | "worktree" | undefined) =>
    Effect.gen(function* () {
      const checks = yield* DelegateChecks.make(host);
      return yield* checks.beforeWorkspace({
        isRetry,
        parent,
        requested: undefined,
        runtimeMode: undefined,
        isolation,
        cwd: undefined,
        target,
      });
    });

  it.effect("advise adds the pick to the reply's note and keeps the target", () =>
    Effect.gen(function* () {
      const before = yield* ask(false, "worktree");
      assert.strictEqual(before.target.modelSelection, target.modelSelection);
      assert.isDefined(before.note);
      assert.isTrue(before.note.startsWith(PlacementAdvice.NOTE_PREFIX), before.note);
      assert.include(before.note, "a worktree child would run here.");
      // No MCP caller in this test, so no linked machine was asked.
      assert.include(before.note, PlacementAdvice.NOTE_NO_CALLER);
    }).pipe(Effect.provide(placementIn("advise"))),
  );

  it.effect("a retry adds no advice", () =>
    Effect.gen(function* () {
      assert.deepStrictEqual(yield* ask(true, "worktree"), { target });
    }).pipe(Effect.provide(placementIn("advise"))),
  );

  // Placement P7: the seat gets the task's isolation; only a worktree child is placed.
  it.effect.each([["shared"], [undefined]] as const)(
    "advise: a shared child (isolation %s) gets no advice: it stays in this checkout",
    ([isolation]) =>
      Effect.gen(function* () {
        const result = yield* ask(false, isolation);
        assert.isUndefined(result.note);
        assert.strictEqual(result.target.modelSelection, target.modelSelection);
      }).pipe(Effect.provide(placementIn("advise"))),
  );

  it.effect("placement off adds no note", () =>
    Effect.gen(function* () {
      assert.isUndefined((yield* ask(false, "worktree")).note);
    }).pipe(Effect.provide(placementIn("off"))),
  );
});

const agentTarget = (
  options: ReadonlyArray<{ readonly id: string; readonly value: string | boolean }>,
): DelegateChecks.DelegateTarget => ({
  modelSelection: { instanceId: ProviderInstanceId.make("opencode"), model: "big-pickle", options },
  supportedRuntimeModes: undefined,
});
/**
 * Pacing off, a model policy in `mode` (a failed read for `unreadable`) whose one row allows the
 * pick: `big-pickle` at `high` (no provider is listed, so the pick has no driver and every
 * driver's effort id counts, `variant` too).
 */
const pacingOff = (mode: "off" | "advise" | "enforce" | "unreadable") =>
  Layer.mergeAll(
    Layer.mock(ServerSettings.ServerSettingsService)({
      getSettings:
        mode === "unreadable"
          ? Effect.fail(new Error("settings unreadable") as never)
          : Effect.succeed({
              ...DEFAULT_SERVER_SETTINGS,
              usagePacingGate: "off",
              modelPolicy: {
                mode,
                allow: [{ driver: "opencode", model: "big-pickle", efforts: ["high"] }],
              },
            } as never),
    }),
    Layer.mock(ThreadManagementService.ThreadManagementService)({}),
    launchInGit,
    Layer.mock(ProviderRegistry.ProviderRegistry)({
      getProviders: Effect.succeed([] as ReadonlyArray<ServerProvider>),
    }),
  );

type Target = OrchestratorMcpTarget;

describe("fork delegation checks: a worktree child needs a Git repository (#2395)", () => {
  it.effect("seat 1 refuses a worktree child where upstream's check finds no repository", () =>
    Effect.gen(function* () {
      const askedFor: Array<unknown> = [];
      const launch = (found: "none" | "plain folder") =>
        Layer.mock(ThreadLaunchService.ThreadLaunchService)({
          isNonGitProject: () => Effect.succeed(true),
          checkWorktreeBase: (input) =>
            Effect.suspend(() => {
              askedFor.push(input);
              return found === "none"
                ? Effect.fail(
                    new ThreadLaunchService.ThreadLaunchNotRepositoryError({
                      projectId: parent.thread.projectId,
                      projectTitle: "Notes",
                      workspaceRoot: "/work/notes",
                    }),
                  )
                : Effect.void;
            }),
        });
      const ask = (isolation: "shared" | "worktree", found: "none" | "plain folder") =>
        DelegateChecks.make(host).pipe(
          Effect.flatMap((checks) =>
            checks.beforeWorkspace({
              isRetry: false,
              parent,
              requested: undefined,
              runtimeMode: undefined,
              isolation,
              cwd: undefined,
              target,
            }),
          ),
          Effect.match({ onFailure: (refusal) => refusal, onSuccess: () => "passed" as const }),
          // The later layer's launch service stands in for the one in `placementIn`.
          Effect.provide(Layer.merge(placementIn("off"), launch(found))),
        );
      const refused = yield* ask("worktree", "none");
      assert.notStrictEqual(refused, "passed");
      if (refused !== "passed") {
        assert.strictEqual(refused.code, "invalid_request");
        assert.include(refused.message, 'not a Git repository, so isolation "worktree"');
      }
      assert.deepStrictEqual(askedFor, [
        {
          projectId: parent.thread.projectId,
          workspaceStrategy: { type: "worktree", baseRef: "HEAD" },
        },
      ]);
      // A plain folder that tracks repositories (or Scratch) passes upstream's check.
      assert.strictEqual(yield* ask("worktree", "plain folder"), "passed");
      assert.strictEqual(yield* ask("shared", "none"), "passed");
      assert.lengthOf(askedFor, 2, "a shared child asks nothing");
    }),
  );
});

describe("fork delegation checks: a child's own options", () => {
  const effort = { id: "variant", value: "high" } as const;
  const agent = { id: "agent", value: "build" } as const;
  const mode = { id: "_t3/session-mode", value: "code" } as const;

  it("a call that names its model keeps only the options it names", () => {
    const cases = [
      {
        name: "model named: no option of the parent's, of any kind",
        requested: { model: "big-pickle" },
        options: [effort, agent, mode, { id: "serviceTier", value: "fast" }],
        kept: [],
      },
      {
        name: "model and an option named",
        requested: { model: "big-pickle", options: [agent] },
        options: [effort, agent, mode],
        kept: [agent],
      },
      {
        name: "an old effort ultracode keeps the switch it stands for",
        requested: { model: "big-pickle", options: [{ id: "effort", value: "ultracode" }] },
        options: [
          { id: "effort", value: "xhigh" },
          { id: "ultracode", value: true },
          { id: "fastMode", value: true },
        ],
        kept: [
          { id: "effort", value: "xhigh" },
          { id: "ultracode", value: true },
        ],
      },
      {
        name: "no model named: the parent's options stay, as upstream",
        requested: undefined,
        options: [effort, agent],
        kept: [effort, agent],
      },
      {
        name: "no model named, options named: upstream merge stays",
        requested: { options: [effort] },
        options: [effort, agent],
        kept: [effort, agent],
      },
    ] as const;
    for (const testCase of cases) {
      const given = agentTarget(testCase.options);
      const result = DelegateChecks.withOwnOptions(given, testCase.requested);
      assert.deepStrictEqual(result.modelSelection.options, testCase.kept, testCase.name);
      assert.deepStrictEqual(
        DelegateChecks.ownOptions(testCase.options, testCase.requested),
        testCase.kept,
        `${testCase.name} (options)`,
      );
      assert.deepStrictEqual(result.modelSelection.model, given.modelSelection.model);
      // Runs again: the result is a fixed point.
      assert.deepStrictEqual(
        DelegateChecks.withOwnOptions(result, testCase.requested),
        result,
        `${testCase.name} (again)`,
      );
    }
    // No options at all (a child on another model, an old thread): same object back.
    assert.strictEqual(DelegateChecks.withOwnOptions(target, { model: "gpt-5.4" }), target);
    assert.strictEqual(DelegateChecks.ownOptions(undefined, { model: "gpt-5.4" }), undefined);
  });

  it("a remote target that names its model sends exactly its own options", () => {
    const box = "environment:box" as never;
    assert.deepStrictEqual(
      DelegateChecks.remoteTarget<Target>({ environmentId: box, model: "m" }),
      {
        environmentId: box,
        model: "m",
        options: [],
      },
    );
    const named = { environmentId: box, model: "m", options: [agent] };
    assert.strictEqual(DelegateChecks.remoteTarget(named), named);
    // Runs again: the same target.
    const bare = DelegateChecks.remoteTarget<Target>({ environmentId: box, model: "m" });
    assert.strictEqual(DelegateChecks.remoteTarget(bare), bare);
    // No model named: as it came (the other side inherits, as upstream does).
    const unnamed = { environmentId: box, options: [effort] };
    assert.strictEqual(DelegateChecks.remoteTarget(unnamed), unnamed);
  });

  const requested = { model: "big-pickle", options: [effort] };
  const given = agentTarget([effort, agent]);
  /** Both local seats and the remote target, under one settings layer. */
  const seats = Effect.gen(function* () {
    const checks = yield* DelegateChecks.make(host);
    // A refusal shows as its code.
    const created = yield* checks
      .beforeCreateThread({ isRetry: false, child, parent, requested, target: given })
      .pipe(Effect.match({ onFailure: (refusal) => refusal.code, onSuccess: (r) => r.target }));
    const before = yield* checks
      .beforeWorkspace({
        isRetry: false,
        parent,
        requested,
        runtimeMode: undefined,
        cwd: undefined,
        target: given,
      })
      .pipe(Effect.match({ onFailure: (refusal) => refusal.code, onSuccess: (r) => r.target }));
    const remote = yield* checks
      .remoteTarget<Target>({ model: "big-pickle", options: [effort] })
      .pipe(Effect.match({ onFailure: (refusal) => refusal.code, onSuccess: (r) => r }));
    return { created, before, remote };
  });

  it.effect.each(["advise", "enforce"] as const)(
    "with the model policy %s, every path applies it to the final target",
    (mode) =>
      Effect.gen(function* () {
        assert.deepStrictEqual(yield* seats, {
          created: agentTarget([effort]),
          // No role: the slot gate counts the task as a writer.
          before: { ...agentTarget([effort]), agentKind: "agent-writer" },
          remote: { model: "big-pickle", options: [effort] },
        });
      }).pipe(Effect.provide(pacingOff(mode))),
  );

  // Settings that cannot be read: the caller's MCP profile is unknown (refused, never a thread on
  // `all`, launchMcpProfile.ts), and the model policy cannot be checked (refused, fail closed,
  // modelPolicyCheck.ts). Nothing starts on any path.
  it.effect("with settings that cannot be read, every path refuses", () =>
    Effect.gen(function* () {
      assert.deepStrictEqual(yield* seats, {
        created: "invalid_request",
        before: "model_unavailable",
        remote: "model_unavailable",
      });
    }).pipe(Effect.provide(pacingOff("unreadable"))),
  );

  it.effect(
    "the task's role reaches the slot gate as its kind; no role or target is a writer",
    () => {
      const asked: Array<string | undefined> = [];
      const callers: Array<ThreadId | null> = [];
      const gate = Layer.mock(SlotGate.SlotGate)({
        acquire: (input) =>
          Effect.sync(() => {
            asked.push(input.kind);
            callers.push(input.callerThreadId);
            return { type: "allow" as const, token: null };
          }),
        release: () => Effect.void,
      });
      return Effect.gen(function* () {
        const checks = yield* DelegateChecks.make(host);
        // The role is the caller's word (it may lie): the gate checks what the agent then uses.
        for (const requested of [
          { model: "big-pickle", options: [effort], role: "review" as const },
          { role: "research" as const },
          { model: "big-pickle", options: [effort], role: "implementation" as const },
          { role: undefined },
          undefined,
        ]) {
          const before = yield* checks.beforeWorkspace({
            isRetry: false,
            parent,
            requested,
            runtimeMode: undefined,
            cwd: undefined,
            target: given,
          });
          const hold = yield* checks.afterWorkspace({
            isRetry: false,
            callerThreadId,
            target: before.target,
          });
          yield* hold.release;
        }
        // Literal names: the capacity rule's kinds (capacity-rule.json).
        const [light, writer] = ["agent-light", "agent-writer"];
        assert.deepStrictEqual(asked, [light, light, writer, writer, writer]);
        assert.isTrue(callers.every((id) => id === callerThreadId));
        // A filler starts under the parent but cannot spend its slot or pass its waiting wake.
        yield* checks
          .afterWorkspace({ isRetry: false, callerThreadId, target: given })
          .pipe(Effect.provideService(FillerStart, true));
        assert.isNull(callers.at(-1));
      }).pipe(Effect.scoped, Effect.provide(Layer.merge(pacingOff("off"), gate)));
    },
  );

  it.effect("with the model policy off, every path keeps upstream's inheritance", () =>
    Effect.gen(function* () {
      assert.deepStrictEqual(yield* seats, {
        created: given,
        before: { ...given, agentKind: "agent-writer" },
        remote: { model: "big-pickle", options: [effort] },
      });
    }).pipe(Effect.provide(pacingOff("off"))),
  );

  const reads = { count: 0 };
  it.effect("a call with nothing to drop reads settings only for its checks, on any path", () =>
    Effect.gen(function* () {
      const checks = yield* DelegateChecks.make(host);
      const own = agentTarget([effort]);
      // create_threads reads settings four times per thread: its MCP profile check, its outside
      // input mark, the account order (empty here, so no pace is read) and the model policy (off,
      // so no provider is read).
      const cases = [requested, undefined, { options: [effort] }];
      for (const req of cases) {
        const created = yield* checks.beforeCreateThread({
          isRetry: false,
          child,
          parent,
          requested: req,
          target: own,
        });
        assert.strictEqual(created.target, own);
      }
      assert.strictEqual(reads.count, 4 * cases.length);
      const named = { model: "m", options: [agent] };
      assert.strictEqual(yield* checks.remoteTarget(named), named);
      const unnamed = { options: [agent] };
      assert.strictEqual(yield* checks.remoteTarget(unnamed), unnamed);
      assert.strictEqual(
        reads.count,
        4 * cases.length + 2,
        "a remote target reads settings once, for the model policy alone",
      );
    }).pipe(Effect.provide(settingsCounted(reads))),
  );

  const dropReads = { count: 0 };
  it.effect("create_threads reads settings once for its own options and the account order", () =>
    Effect.gen(function* () {
      const checks = yield* DelegateChecks.make(host);
      // The call names its model but not the `agent` option, which could be dropped: the one read
      // that serves the account order says the policy is off, so the option stays. The other reads
      // are the MCP profile check, the outside input mark and the model policy.
      const given = agentTarget([effort, agent]);
      const created = yield* checks.beforeCreateThread({
        isRetry: false,
        child,
        parent,
        requested: { model: "big-pickle", options: [effort] },
        target: given,
      });
      assert.strictEqual(created.target, given);
      assert.strictEqual(dropReads.count, 4);
    }).pipe(Effect.provide(settingsCounted(dropReads))),
  );
});

describe("fork delegation checks: a sub-agent's MCP profile pick (narrowMcpProfile)", () => {
  // The pick is bound to the child last, after the slot gate: a slots_full refusal touches no
  // record and reads no receipt (the thread service here dies on any read).
  it.effect("a slots_full refusal leaves the pick record as it was", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const config = yield* ServerConfig.ServerConfig;
      const file = NodePath.join(config.stateDir, STARTER_MCP_PROFILES_FILE);
      const commandId = CommandId.make("command:seam-full");
      const child = IdAllocator.derive.delegatedTaskThread({ commandId });
      const before = JSON.stringify({
        version: 1,
        threads: {
          [child]: { profile: "t3-only", parentThreadId: callerThreadId, recordedAt: "x" },
        },
      });
      yield* fs.writeFileString(file, before);
      const full = Layer.mock(SlotGate.SlotGate)({
        acquire: () => Effect.succeed({ type: "refuse", message: "no slot" } as never),
        release: () => Effect.void,
      });
      const checks = yield* DelegateChecks.make(host).pipe(Effect.provide(full));
      const exit = yield* Effect.exit(
        Effect.scoped(
          checks.afterWorkspace({
            isRetry: false,
            callerThreadId,
            target,
            request: { commandId, input: {} },
          }),
        ),
      );
      assert.include(JSON.stringify(exit), "slots_full");
      assert.strictEqual(yield* fs.readFileString(file), before);
    }).pipe(
      Effect.provide(
        Layer.mergeAll(
          pacingOff("off"),
          Layer.fresh(ServerConfig.layerTest(process.cwd(), { prefix: "t3code-seat-pick-" })),
        ).pipe(Layer.provideMerge(NodeServices.layer)),
      ),
    ),
  );
});

describe("fork delegation checks: the copied folder model merge", () => {
  it("gives the same lists as the target lookup's withWorkspaceModels (#596)", () => {
    const model = (slug: string) => ({ slug, name: slug, isCustom: false });
    const snapshot = (cwd: string, models?: ReadonlyArray<ReturnType<typeof model>>) => ({
      cwd,
      checkedAt: "2026-11-13T12:00:00.000Z",
      slashCommands: [],
      skills: [],
      ...(models === undefined ? {} : { models }),
    });
    const providers = [
      // No snapshots, a snapshot of another folder, one without models, one that adds a model,
      // and an empty model list.
      { instanceId: "none", models: [model("a")] },
      { instanceId: "other", models: [model("a")], workspaceSnapshots: [snapshot("/elsewhere")] },
      { instanceId: "plain", models: [model("a")], workspaceSnapshots: [snapshot("/work")] },
      {
        instanceId: "adds",
        models: [model("a")],
        workspaceSnapshots: [
          snapshot("/elsewhere", []),
          snapshot("/work", [model("a"), model("b")]),
        ],
      },
      { instanceId: "empty", models: [model("a")], workspaceSnapshots: [snapshot("/work", [])] },
      // Pending snapshots: a pending filter on one side only fails the check.
      ...(["modelsPending", "slashCommandsPending"] as const).map((flag) => ({
        instanceId: flag,
        models: [model("a")],
        workspaceSnapshots: [{ ...snapshot("/work", [model("a"), model("c")]), [flag]: true }],
      })),
    ] as unknown as ReadonlyArray<ServerProvider>;
    for (const cwd of [undefined, "/work", "/elsewhere", "/missing"]) {
      assert.deepStrictEqual(
        DelegateChecks.withFolderModels(providers, cwd),
        OrchestratorMcpService.withWorkspaceModels(providers, cwd),
        `cwd ${cwd}`,
      );
    }
    assert.deepStrictEqual(
      DelegateChecks.withFolderModels(providers, "/work")[3]?.models.map((entry) => entry.slug),
      ["a", "b"],
    );
  });
});

describe("fork delegation checks: the account order that applies (#881)", () => {
  const PROJECT = ProjectId.make("project:a");
  const MAIN = ProviderInstanceId.make("claude_main");
  const SECOND = ProviderInstanceId.make("claude_second");
  const THIRD = ProviderInstanceId.make("claude_third");
  const read = (
    accountOrder: ReadonlyArray<ProviderInstanceId>,
    projectSettingsOverrides: Record<
      string,
      { readonly accountOrder?: ReadonlyArray<ProviderInstanceId> | null }
    > = {},
  ) =>
    DelegateChecks.orderThatApplies({ accountOrder, projectSettingsOverrides } as never, PROJECT);

  it("no order anywhere (the default): none applies", () => {
    assert.isUndefined(read([]));
    assert.isUndefined(read([], { [PROJECT]: {} }));
    assert.isUndefined(
      DelegateChecks.orderThatApplies(
        { accountOrder: DEFAULT_SERVER_SETTINGS.accountOrder, projectSettingsOverrides: {} },
        PROJECT,
      ),
    );
  });

  it("the server's order, unless the project has its own", () => {
    assert.deepStrictEqual(read([MAIN, SECOND]), [MAIN, SECOND]);
    assert.deepStrictEqual(read([MAIN, SECOND], { [PROJECT]: {} }), [MAIN, SECOND]);
    assert.deepStrictEqual(read([MAIN, SECOND], { "project:b": { accountOrder: [THIRD] } }), [
      MAIN,
      SECOND,
    ]);
    assert.deepStrictEqual(read([MAIN], { [PROJECT]: { accountOrder: [THIRD] } }), [THIRD]);
  });

  it("a project's empty order applies as empty, also over a server with none", () => {
    assert.deepStrictEqual(read([MAIN], { [PROJECT]: { accountOrder: [] } }), []);
    assert.deepStrictEqual(read([], { [PROJECT]: { accountOrder: [] } }), []);
  });

  it("a project's null order is unset: the server's applies", () => {
    assert.deepStrictEqual(read([MAIN, SECOND], { [PROJECT]: { accountOrder: null } }), [
      MAIN,
      SECOND,
    ]);
    assert.isUndefined(read([], { [PROJECT]: { accountOrder: null } }));
  });
});

describe("fork delegation checks: usage pacing exemptions (#1638)", () => {
  // Over the even pace (16% used, 3% target), not in the reserve; no other account, no effort step.
  const ahead: InstancePace = {
    instanceId: target.modelSelection.instanceId,
    verdict: "ahead",
    reservePercent: 0,
    burnFirst: false,
    burnFirstWindows: [],
    noLimits: false,
    checkedAt: null,
    windows: [
      {
        id: "weekly",
        kind: "weekly",
        label: "Weekly",
        verdict: "ahead",
        usedPercent: 16,
        pacePercent: 3,
        effectiveReservePercent: 0,
        targetPercent: 3,
        burnPercentPerHour: null,
        resetsAt: "2099-01-01T00:00:00.000Z",
        checkedAt: null,
        resetDetectedAt: null,
      },
    ],
  };
  /** gh's answer per issue: its labels, or a failure (an unreadable label). */
  const LABELS: Record<string, ReadonlyArray<string> | "fail"> = {
    "7": ["speed-first"],
    "8": ["bug"],
    "9": "fail",
  };
  const ghCalls: Array<string> = [];
  const output = (stdout: string, code: number) =>
    ({
      stdout,
      stderr: "",
      code,
      timedOut: false,
      stdoutTruncated: false,
      stderrTruncated: false,
      stdoutInvalidUtf8: false,
      stderrInvalidUtf8: false,
    }) as unknown as ProcessRunner.ProcessRunOutput;
  const REMOTE = {
    workspaceRoot: "/repo",
    repositoryIdentity: {
      canonicalKey: "github.com/owner/repo",
      provider: "github",
      owner: "owner",
      name: "repo",
    },
  };
  const pacedWith = (
    exempt: { lenses?: boolean; issueLabels?: ReadonlyArray<string> } | undefined,
    /** The parent's project as ProjectService gives it, and the project's own `reviewRulesRepo`. */
    project: { readonly shell?: unknown; readonly reviewRulesRepo?: string } = {},
  ) =>
    Layer.mergeAll(
      Layer.mock(ServerSettings.ServerSettingsService)({
        getSettings: Effect.succeed({
          ...DEFAULT_SERVER_SETTINGS,
          usagePacingGate: "enforce",
          agentSlots: { ...DEFAULT_SERVER_SETTINGS.agentSlots, enabled: false },
          ...(project.reviewRulesRepo === undefined
            ? {}
            : {
                projectSettingsOverrides: {
                  [parent.thread.projectId]: { reviewRulesRepo: project.reviewRulesRepo },
                },
              }),
          ...(exempt === undefined
            ? {}
            : {
                usagePacingExempt: {
                  ...DEFAULT_SERVER_SETTINGS.usagePacingExempt,
                  ...exempt,
                },
              }),
        }),
      }),
      Layer.mock(ThreadManagementService.ThreadManagementService)({}),
      launchInGit,
      launchInGit,
      Layer.mock(ProviderRegistry.ProviderRegistry)({
        getProviders: Effect.succeed([] as ReadonlyArray<ServerProvider>),
      }),
      Layer.mock(SlotGate.SlotGate)({}),
      Layer.mock(UsagePacer.UsagePacer)({ paceOf: () => Effect.succeed(ahead) }),
      Layer.mock(ProjectService.ProjectService)({
        getShell: () => Effect.succeedSome((project.shell ?? REMOTE) as never),
      }),
      Layer.mock(ProcessRunner.ProcessRunner)({
        run: (input) =>
          Effect.sync(() => {
            const path = input.args[1] ?? "";
            ghCalls.push(path);
            const labels = LABELS[path.split("/").at(-1) ?? ""];
            return labels === undefined || labels === "fail"
              ? output("", 1)
              : output(JSON.stringify(labels), 0);
          }),
      }),
    );
  type Checks = Effect.Success<ReturnType<typeof DelegateChecks.make>>;
  const start = (tie: PacingExemption.PacingTie | undefined, made?: Checks) =>
    Effect.gen(function* () {
      const checks = made ?? (yield* DelegateChecks.make(host));
      const asked = checks.beforeWorkspace({
        isRetry: false,
        parent,
        requested: undefined,
        runtimeMode: undefined,
        cwd: undefined,
        target,
      });
      return yield* (
        tie === undefined
          ? asked
          : asked.pipe(Effect.provideService(PacingExemption.CurrentPacingTie, tie))
      ).pipe(
        Effect.map((result) => ({ held: false as const, text: result.note ?? "" })),
        Effect.catch((failure) =>
          Effect.succeed({ held: failure.code === "usage_pacing_hold", text: failure.message }),
        ),
      );
    });
  const lens: PacingExemption.PacingTie = {
    kind: "lens",
    prs: [{ number: 12, head: "abc1234def" }],
  };
  const issue = (number: number): PacingExemption.PacingTie => ({ kind: "issue", number });
  const labelled = { issueLabels: ["speed-first"] };

  it.effect("a lens reviewer runs as asked, and the reply says exempt (why)", () =>
    Effect.gen(function* () {
      const answer = yield* start(lens);
      assert.isFalse(answer.held, answer.text);
      assert.include(answer.text, "exempt (lens reviewer of #12 at abc1234");
      assert.include(answer.text, "its usage still counted in the pace");
    }).pipe(Effect.provide(pacedWith({ lenses: true }))),
  );

  it.effect("a queue item for a labelled issue runs as asked; its labels are read once", () =>
    Effect.gen(function* () {
      ghCalls.length = 0;
      const checks = yield* DelegateChecks.make(host);
      for (const _ of [1, 2]) {
        const answer = yield* start(issue(7), checks);
        assert.isFalse(answer.held, answer.text);
        assert.include(answer.text, "exempt (#7 is labelled speed-first");
      }
      assert.deepStrictEqual(ghCalls, ["repos/owner/repo/issues/7"]);
    }).pipe(Effect.provide(pacedWith(labelled))),
  );

  it.effect("a queue item for an issue without the label is held, saying why", () =>
    Effect.gen(function* () {
      const answer = yield* start(issue(8));
      assert.isTrue(answer.held, answer.text);
      assert.include(answer.text, "Not exempt: #8 carries none of usagePacingExempt.issueLabels.");
    }).pipe(Effect.provide(pacedWith(labelled))),
  );

  it.effect("a label that cannot be read is held", () =>
    Effect.gen(function* () {
      const answer = yield* start(issue(9));
      assert.isTrue(answer.held, answer.text);
      assert.include(answer.text, "Not exempt: the labels of #9 could not be read");
    }).pipe(Effect.provide(pacedWith(labelled))),
  );

  it.effect(
    "a project without a remote reads labels in the repo it names (the lens tools' lookup)",
    () =>
      Effect.gen(function* () {
        ghCalls.length = 0;
        const answer = yield* start(issue(7));
        assert.isFalse(answer.held, answer.text);
        assert.include(answer.text, "exempt (#7 is labelled speed-first");
        assert.deepStrictEqual(ghCalls, ["repos/code-owner/code/issues/7"]);
      }).pipe(
        Effect.provide(
          pacedWith(labelled, {
            shell: { workspaceRoot: null },
            reviewRulesRepo: "code-owner/code",
          }),
        ),
      ),
  );

  it.effect("a project whose remote and named repo differ reads no label: held", () =>
    Effect.gen(function* () {
      ghCalls.length = 0;
      const answer = yield* start(issue(7));
      assert.isTrue(answer.held, answer.text);
      assert.include(answer.text, "Not exempt: the labels of #7 could not be read");
      assert.deepStrictEqual(ghCalls, []);
    }).pipe(Effect.provide(pacedWith(labelled, { reviewRulesRepo: "code-owner/code" }))),
  );

  it.effect("off by default: lenses and labelled items are held as today, no label is read", () =>
    Effect.gen(function* () {
      ghCalls.length = 0;
      for (const tie of [lens, issue(7), undefined]) {
        const answer = yield* start(tie);
        assert.isTrue(answer.held, answer.text);
        assert.notInclude(answer.text, "exempt");
      }
      assert.deepStrictEqual(ghCalls, []);
    }).pipe(Effect.provide(pacedWith(undefined))),
  );

  it.effect("an agent's own call carries no tie, so it is paced even with both on", () =>
    Effect.gen(function* () {
      const answer = yield* start(undefined);
      assert.isTrue(answer.held, answer.text);
      assert.notInclude(answer.text, "exempt");
    }).pipe(Effect.provide(pacedWith({ lenses: true, ...labelled }))),
  );
});
