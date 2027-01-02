/**
 * Fork (placement P8, `enforce`): which machine a `delegate_task` worktree child is sent to. Each
 * test answers one question: which calls it leaves to upstream, which machine it picks, when it
 * tries the next one, and that a retry of one call (after a restart, a mode switch, a lost store,
 * or at the same time) never starts the task on a second machine.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  DEFAULT_PLACEMENT_SETTINGS,
  DEFAULT_SERVER_SETTINGS,
  EnvironmentId,
  NodeId,
  type OrchestratorMcpDelegateTaskInput,
  type OrchestratorMcpDelegateTaskResult,
  OrchestratorMcpFailure,
  type PlacementMode,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  ThreadId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as TestClock from "effect/testing/TestClock";

import * as ServerConfig from "../config.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import { delegateCommandId } from "./fillerDelegate.ts";
import * as PlacementAdvice from "./placementAdvice.ts";
import * as PlacementEnforce from "./placementEnforce.ts";
import { PLACEMENT_PICKS_FILE, pickKey } from "./placementPicks.ts";
import { denyAccess, withAccessDenied } from "../testUtils/forkFileAccess.ts";

const NOW = 1_800_000_000_000;
const GB = 1024 ** 3;
const KEY = "github.com/example/widgets";
const hereId = EnvironmentId.make("environment:here");
const boxId = EnvironmentId.make("environment:box");
const box2Id = EnvironmentId.make("environment:box2");
const parentThreadId = ThreadId.make("thread:parent");
const CODEX = ProviderInstanceId.make("codex");

const baseScope: McpInvocationContext.McpInvocationScope = {
  environmentId: hereId,
  requestNamespace: "provider-session:enforce",
  thread: {
    threadId: parentThreadId,
    providerSessionId: "provider-session:enforce",
    providerInstanceId: CODEX,
  },
  client: undefined,
  capabilities: new Set(["orchestration"]),
  issuedAt: 1,
  linkedEnvironments: true,
};

const task = (clientRequestId: string | null = "call-1"): OrchestratorMcpDelegateTaskInput => ({
  task: "Build the widget.",
  isolation: "worktree",
  ...(clientRequestId === null ? {} : { clientRequestId }),
});

const hostFacts = (cpuUtilization: number) => ({
  sampledAt: NOW,
  cpuUtilization,
  cpuCount: 8,
  availableMemoryBytes: 8 * GB,
  totalMemoryBytes: 16 * GB,
});

const factsAt = (cpu: number) => ({
  hostResources: hostFacts(cpu),
  placement: { labels: [], available: true, factsAt: NOW },
});

type Outcome = "ok" | OrchestratorMcpFailure["code"];

/** The world one test runs in; each field may change between calls (a later try). */
interface World {
  mode: PlacementMode;
  /** Each linked machine's CPU share; the lower one ranks first. Absent: not linked. */
  cpu: Map<string, number>;
  /** Each machine's link access. */
  access: Map<string, "full-access" | "auto">;
  linksEnabled: boolean;
  /** This machine's CPU sample; none: it is the fallback after every ranked machine. */
  hereCpu: number | undefined;
  /** What each machine answers to the next sends, in turn; past the list: "ok". */
  outcomes: Map<string, Array<Outcome>>;
  /** Each send to a linked machine. */
  sent: Array<string>;
  /** How many times upstream's call ran here (its outcomes: `outcomes.get("here")`). */
  ranHere: number;
  /** The targets of the sends. */
  targets: Array<OrchestratorMcpDelegateTaskInput["target"]>;
  receipts: Set<string>;
  /** Tasks recorded here for a linked machine, by task id. */
  remoteTasks: Map<string, string>;
  /** Holds each send until it is released (tests of calls at the same time). */
  gate?: Deferred.Deferred<void>;
  /** Holds each linked machine's facts read (read at the call) until it is released. */
  factsGate?: Deferred.Deferred<void> | undefined;
  /** Told when both linked machines' facts were asked for under the gate. */
  factsAsked?: Deferred.Deferred<void>;
  /** Runs at each send, before its outcome (a test changes the world mid-call). */
  onSend?: (there: string) => Effect.Effect<void>;
}

const newWorld = (): World => ({
  mode: "enforce",
  cpu: new Map([
    [boxId, 0.1],
    [box2Id, 0.5],
  ]),
  access: new Map([
    [boxId, "full-access"],
    [box2Id, "full-access"],
  ]),
  linksEnabled: true,
  hereCpu: undefined,
  outcomes: new Map(),
  sent: [],
  ranHere: 0,
  targets: [],
  receipts: new Set(),
  remoteTasks: new Map(),
});

const label = (environmentId: string) => (environmentId === boxId ? "Build box" : "Second box");

const linkOf = (world: World, environmentId: string) => ({
  environmentId,
  label: label(environmentId),
  urls: [`https://${environmentId}.example.test`],
  access: world.access.get(environmentId) ?? "full-access",
  status: "linked",
  linkedAt: DateTime.makeUnsafe(NOW - 60_000),
  expiresAt: DateTime.makeUnsafe(NOW + 3_600_000),
  lastReachedAt: null,
  lastError: null,
});

const layerFor = (world: World) => {
  let asked = 0;
  const settings = () => ({
    ...DEFAULT_SERVER_SETTINGS,
    agentSlots: { ...DEFAULT_SERVER_SETTINGS.agentSlots, enabled: false },
    placement: { ...DEFAULT_PLACEMENT_SETTINGS, mode: world.mode },
  });
  return Layer.mergeAll(
    Layer.mock(ServerSettings.ServerSettingsService)({
      getSettings: Effect.sync(settings),
    }),
    Layer.mock(SlotGate.SlotGate)({}),
    Layer.mock(HostResources.HostResources)({
      read: Effect.suspend(() =>
        world.hereCpu === undefined
          ? Effect.die("no CPU sample here")
          : Effect.succeed(hostFacts(world.hereCpu)),
      ),
    }),
    Layer.mock(ProjectService.ProjectService)({
      getById: () => Effect.succeedSome({ workspaceRoot: "/work/widgets" } as never),
    }),
    Layer.mock(RepositoryIdentityResolver.RepositoryIdentityResolver)({
      resolve: () => Effect.succeed({ canonicalKey: KEY } as never),
    }),
    Layer.mock(PeerLinks.PeerLinks)({
      get disabled() {
        return world.linksEnabled ? undefined : "Linked environments are off here.";
      },
      names: Effect.sync(() =>
        [...world.cpu.keys()].map((environmentId) => ({
          environmentId: EnvironmentId.make(environmentId),
          label: label(environmentId),
        })),
      ),
      list: Effect.sync(() => [...world.cpu.keys()].map((id) => linkOf(world, id)) as never),
      get: (environmentId) =>
        Effect.sync(() =>
          world.cpu.has(environmentId)
            ? ({ _tag: "Some", value: linkOf(world, environmentId) } as never)
            : ({ _tag: "None" } as never),
        ),
    }),
    Layer.mock(PeerForwarding.PeerForwarding)({
      call: ((_scope: unknown, tool: { readonly name: string }, environmentId: string) => {
        switch (tool.name) {
          case "t3_environment_read": {
            const facts = factsAt(world.cpu.get(environmentId) ?? 0.9);
            const gate = world.factsGate;
            if (gate === undefined) return Effect.succeed(facts);
            asked += 1;
            return Effect.gen(function* () {
              if (asked === 2 && world.factsAsked !== undefined) {
                yield* Deferred.succeed(world.factsAsked, undefined);
              }
              yield* Deferred.await(gate);
              return facts;
            });
          }
          case "t3_project_list":
            return Effect.succeed({
              projects: [{ repositoryIdentity: { canonicalKey: KEY } }],
              nextCursor: null,
            });
          case "orchestrator_capabilities":
            return Effect.succeed({
              providers: [
                { driverKind: "codex", canRunChildTask: true, models: [{ id: "gpt-5.4" }] },
              ],
            });
          default:
            return Effect.die(`unexpected tool ${tool.name}`);
        }
      }) as never,
    }),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      getThreadShell: () =>
        Effect.succeed({
          id: parentThreadId,
          projectId: ProjectId.make("project:widgets"),
          runtimeMode: "full-access",
          modelSelection: { instanceId: CODEX, model: "gpt-5.4" },
          worktreePath: null,
        } as never),
      hasReceipt: (commandId) => Effect.sync(() => world.receipts.has(commandId)),
      getThreadRecords: (_threadId, _fields, filter) =>
        Effect.sync(
          () =>
            ({
              subagents: (filter?.subagentIds ?? []).flatMap((id) => {
                const there = world.remoteTasks.get(id);
                return there === undefined ? [] : [{ id, remoteChild: { environmentId: there } }];
              }),
            }) as never,
        ),
    }),
    Layer.mock(ProviderRegistry.ProviderRegistry)({
      getProviders: Effect.succeed([
        { instanceId: CODEX, driver: ProviderDriverKind.make("codex") } as never,
      ]),
    }),
  ).pipe(
    Layer.provideMerge(
      ServerConfig.layerTest(process.cwd(), { prefix: "t3-placement-enforce-" }).pipe(
        Layer.provide(NodeServices.layer),
      ),
    ),
    Layer.provideMerge(NodeServices.layer),
  );
};

const resultFor = (environmentId: string): OrchestratorMcpDelegateTaskResult =>
  ({
    taskId: NodeId.make(`node:task-${environmentId}`),
    childThreadId: null,
    status: "starting",
  }) as unknown as OrchestratorMcpDelegateTaskResult;

/** What upstream's call here answers when it runs; `delegateIn` reads it as `undefined`. */
const RAN_HERE = resultFor("here");

/** Upstream's `delegateTask` as the handler passes it: every send goes to `world`. */
const delegateTaskIn =
  (world: World) => (_scope: unknown, input: OrchestratorMcpDelegateTaskInput) =>
    Effect.gen(function* () {
      const there = input.target?.environmentId ?? "here";
      if (there === "here") {
        world.ranHere += 1;
        const outcome = world.outcomes.get(there)?.shift() ?? "ok";
        if (outcome === "ok") return RAN_HERE;
        return yield* new OrchestratorMcpFailure({ code: outcome, message: `here: ${outcome}` });
      }
      world.sent.push(there);
      world.targets.push(input.target);
      if (world.onSend !== undefined) yield* world.onSend(there);
      if (world.gate !== undefined) yield* Deferred.await(world.gate);
      const outcome = world.outcomes.get(there)?.shift() ?? "ok";
      if (outcome === "ok") return resultFor(there);
      return yield* new OrchestratorMcpFailure({ code: outcome, message: `${there}: ${outcome}` });
    });

const delegateIn = (
  world: World,
  input: OrchestratorMcpDelegateTaskInput = task(),
  scope: McpInvocationContext.McpInvocationScope = baseScope,
) =>
  PlacementEnforce.delegate(scope, input, delegateTaskIn(world)).pipe(
    Effect.map((result) => (result === RAN_HERE ? undefined : result)),
    Effect.provideService(McpInvocationContext.McpInvocationContext, scope),
    Effect.result,
  );

const success = <A, E>(result: { readonly _tag: string } & ({ success: A } | { failure: E })) => {
  assert.strictEqual(result._tag, "Success", JSON.stringify(result));
  return (result as { readonly success: A }).success;
};
const failure = <A, E>(result: { readonly _tag: string } & ({ success: A } | { failure: E })) => {
  assert.strictEqual(result._tag, "Failure", JSON.stringify(result));
  return (result as { readonly failure: E }).failure;
};

/** The note the reply's placement advice gives next on `scope` (what enforce handed it). */
const adviceNote = (world: World, scope: McpInvocationContext.McpInvocationScope = baseScope) =>
  Effect.gen(function* () {
    const { advise } = yield* PlacementAdvice.make();
    return yield* advise({
      settings: {
        ...DEFAULT_SERVER_SETTINGS,
        placement: { ...DEFAULT_PLACEMENT_SETTINGS, mode: world.mode },
      },
      projectId: ProjectId.make("project:widgets"),
      runtimeMode: "full-access",
      driverKind: ProviderDriverKind.make("codex"),
      model: "gpt-5.4",
    }).pipe(Effect.provideService(McpInvocationContext.McpInvocationContext, scope));
  });

const picksFile = Effect.gen(function* () {
  const config = yield* ServerConfig.ServerConfig;
  const path = yield* Path.Path;
  return path.join(config.stateDir, PLACEMENT_PICKS_FILE);
});

const storedPick = (clientRequestId = "call-1") =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const file = yield* picksFile;
    if (!(yield* fs.exists(file))) return undefined;
    const record = JSON.parse(yield* fs.readFileString(file)) as {
      picks: Record<string, { environmentId: string }>;
    };
    return record.picks[pickKey(baseScope.requestNamespace, parentThreadId, clientRequestId)]
      ?.environmentId;
  });

/** Writes the store with `picks` (call id → machine), as an earlier try left it. */
const writePicks = (picks: Record<string, string>) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    yield* fs.writeFileString(
      yield* picksFile,
      JSON.stringify({
        version: 1,
        picks: Object.fromEntries(
          Object.entries(picks).map(([clientRequestId, environmentId]) => [
            pickKey(baseScope.requestNamespace, parentThreadId, clientRequestId),
            { environmentId, recordedAt: DateTime.formatIso(DateTime.makeUnsafe(NOW)) },
          ]),
        ),
      }),
    );
  });

/** A `remote-delegate` receipt here for call-1, with its task recorded for `environmentId`. */
const recordRemote = (world: World, environmentId: string | undefined) => {
  const remoteId = delegateCommandId(baseScope.requestNamespace, "call-1", "remote-delegate");
  world.receipts.add(remoteId);
  if (environmentId !== undefined) {
    world.remoteTasks.set(
      IdAllocator.derive.delegatedTaskNode({ commandId: remoteId }),
      environmentId,
    );
  }
};

const run = <A, E>(
  world: World,
  body: Effect.Effect<A, E, FileSystem.FileSystem | Path.Path | ServerConfig.ServerConfig>,
) =>
  Effect.gen(function* () {
    yield* TestClock.setTime(NOW);
    return yield* body;
  }).pipe(Effect.provide(layerFor(world)));

describe("fork placement enforce (P8)", () => {
  describe("calls it leaves to upstream", () => {
    it.effect.each([
      ["a shared child", { ...task(), isolation: "shared" as const }],
      ["a child without isolation", { task: "Build it.", clientRequestId: "call-1" }],
      ["a call that names its machine", { ...task(), target: { environmentId: box2Id } }],
      [
        "a call that names a project",
        { ...task(), target: { projectId: ProjectId.make("project:widgets") } },
      ],
    ] as const)("%s: nothing is placed or stored", ([, input]) => {
      const world = newWorld();
      return run(
        world,
        Effect.gen(function* () {
          assert.strictEqual(success(yield* delegateIn(world, input)), undefined);
          assert.deepStrictEqual(world.sent, []);
          assert.strictEqual(yield* storedPick(), undefined);
        }),
      );
    });

    it.effect.each(["off", "advise"] as const)("placement %s: nothing is placed", (mode) => {
      const world = newWorld();
      world.mode = mode;
      return run(
        world,
        Effect.gen(function* () {
          assert.strictEqual(success(yield* delegateIn(world)), undefined);
          assert.deepStrictEqual(world.sent, []);
          assert.strictEqual(yield* storedPick(), undefined);
        }),
      );
    });

    // The remote path would refuse these with a code that never moves on; upstream runs them here.
    it.effect.each([
      [
        "Linked environments is off here",
        { linkedEnvironments: false },
        PlacementEnforce.WHY_LINKS_OFF,
      ],
      ["no thread scope", { thread: undefined }, PlacementEnforce.WHY_NO_THREAD],
      [
        "no orchestration capability",
        { capabilities: new Set<never>() },
        PlacementEnforce.WHY_NO_ORCHESTRATION,
      ],
    ] as const)("%s: runs here, before any machine is ranked", ([, change, why]) => {
      const world = newWorld();
      const scope = { ...baseScope, ...change } as McpInvocationContext.McpInvocationScope;
      return run(
        world,
        Effect.gen(function* () {
          assert.strictEqual(success(yield* delegateIn(world, task(), scope)), undefined);
          assert.deepStrictEqual(world.sent, []);
          assert.strictEqual(yield* adviceNote(world, scope), PlacementEnforce.hereNote(why));
        }),
      );
    });

    it.effect("the links are off in Settings: runs here", () => {
      const world = newWorld();
      world.linksEnabled = false;
      return run(
        world,
        Effect.gen(function* () {
          assert.strictEqual(success(yield* delegateIn(world)), undefined);
          assert.deepStrictEqual(world.sent, []);
          assert.strictEqual(
            yield* adviceNote(world),
            PlacementEnforce.hereNote(PlacementEnforce.WHY_LINKS_OFF),
          );
        }),
      );
    });

    it.effect(
      "no linked computers at all: does nothing quietly (no sends, no pick, no note)",
      () => {
        const world = newWorld();
        world.cpu.clear();
        world.access.clear();
        return run(
          world,
          Effect.gen(function* () {
            assert.strictEqual(success(yield* delegateIn(world)), undefined);
            assert.deepStrictEqual(world.sent, []);
            assert.strictEqual(yield* storedPick(), undefined);
            assert.isUndefined(yield* adviceNote(world));
          }),
        );
      },
    );

    it.effect("no full-access link: runs here, and a narrower link is never sent to", () => {
      const world = newWorld();
      world.access.set(boxId, "auto");
      world.access.set(box2Id, "auto");
      return run(
        world,
        Effect.gen(function* () {
          assert.strictEqual(success(yield* delegateIn(world)), undefined);
          assert.deepStrictEqual(world.sent, []);
          assert.strictEqual(
            yield* adviceNote(world),
            PlacementEnforce.hereNote(PlacementEnforce.WHY_NO_FULL_LINK),
          );
        }),
      );
    });
  });

  describe("the pick", () => {
    it.effect("the machine with the most free room gets it, sent with its driver and model", () => {
      const world = newWorld();
      return run(
        world,
        Effect.gen(function* () {
          const result = success(yield* delegateIn(world));
          assert.deepStrictEqual(world.sent, [boxId]);
          // The instance id is this machine's, so it is not sent; the driver and model are.
          assert.deepStrictEqual(world.targets[0], {
            driverKind: ProviderDriverKind.make("codex"),
            model: "gpt-5.4",
            environmentId: boxId,
          });
          assert.include(
            result?.usagePacingNote,
            `${PlacementEnforce.NOTE_PREFIX} the worktree child runs on Build box (${boxId})`,
          );
          assert.strictEqual(yield* storedPick(), boxId);
        }),
      );
    });

    it.effect(
      "another driver named without a model is not placed: the parent's model is not its",
      () => {
        const world = newWorld();
        return run(
          world,
          Effect.gen(function* () {
            const input = {
              ...task(),
              target: { driverKind: ProviderDriverKind.make("claudeAgent") },
            };
            assert.strictEqual(success(yield* delegateIn(world, input)), undefined);
            assert.deepStrictEqual(world.sent, []);
            assert.strictEqual(
              yield* adviceNote(world),
              PlacementEnforce.hereNote(PlacementEnforce.WHY_NO_MODEL),
            );
          }),
        );
      },
    );

    it.effect("only a full-access link counts: an auto link with more room is passed over", () => {
      const world = newWorld();
      world.access.set(boxId, "auto");
      return run(
        world,
        Effect.gen(function* () {
          success(yield* delegateIn(world));
          assert.deepStrictEqual(world.sent, [box2Id]);
        }),
      );
    });

    it.effect("this machine ranks first: upstream runs here, and the pick is stored", () => {
      const world = newWorld();
      world.hereCpu = 0;
      world.cpu.set(boxId, 0.8);
      world.cpu.set(box2Id, 0.8);
      return run(
        world,
        Effect.gen(function* () {
          assert.strictEqual(success(yield* delegateIn(world)), undefined);
          assert.deepStrictEqual(world.sent, []);
          assert.strictEqual(yield* storedPick(), hereId);
          assert.strictEqual(
            yield* adviceNote(world),
            PlacementEnforce.hereNote(PlacementEnforce.WHY_PICKED_HERE),
          );
          // The note is taken once: the next advice ranks again.
          assert.notStrictEqual(
            yield* adviceNote(world),
            PlacementEnforce.hereNote(PlacementEnforce.WHY_PICKED_HERE),
          );
        }),
      );
    });

    it.effect("an unpushed parent stays here, and a retry stays too", () => {
      const world = newWorld();
      world.outcomes.set(boxId, ["parent_not_pushed"]);
      return run(
        world,
        Effect.gen(function* () {
          assert.strictEqual(success(yield* delegateIn(world)), undefined);
          assert.deepStrictEqual(world.sent, [boxId]);
          assert.include(yield* adviceNote(world), PlacementEnforce.WHY_UNPUSHED);
          assert.strictEqual(yield* storedPick(), hereId);
          assert.strictEqual(success(yield* delegateIn(world)), undefined);
          assert.deepStrictEqual(world.sent, [boxId]);
        }),
      );
    });
  });

  describe("the next candidate", () => {
    it.effect.each(["slots_full", "usage_pacing_hold"] as const)(
      "%s there started nothing: the next machine gets it",
      (code) => {
        const world = newWorld();
        world.outcomes.set(boxId, [code]);
        return run(
          world,
          Effect.gen(function* () {
            const result = success(yield* delegateIn(world));
            assert.deepStrictEqual(world.sent, [boxId, box2Id]);
            assert.include(result?.usagePacingNote, `refused it (${code}:`);
            assert.strictEqual(yield* storedPick(), box2Id);
          }),
        );
      },
    );

    it.effect.each(["orchestration_error", "invalid_request", "capability_denied"] as const)(
      "%s there may have started it: returned as it is, no second machine is tried",
      (code) => {
        const world = newWorld();
        world.outcomes.set(boxId, [code]);
        return run(
          world,
          Effect.gen(function* () {
            assert.strictEqual(failure(yield* delegateIn(world))?.code, code);
            assert.deepStrictEqual(world.sent, [boxId]);
            // A retry goes to the same machine, never to the next one.
            assert.strictEqual(yield* storedPick(), boxId);
            success(yield* delegateIn(world));
            assert.deepStrictEqual(world.sent, [boxId, boxId]);
          }),
        );
      },
    );

    it.effect("every machine that fits refused and this one does not fit: the last refusal", () => {
      const world = newWorld();
      world.hereCpu = 0.99;
      world.outcomes.set(boxId, ["slots_full"]);
      world.outcomes.set(box2Id, ["usage_pacing_hold"]);
      return run(
        world,
        Effect.gen(function* () {
          assert.strictEqual(failure(yield* delegateIn(world))?.code, "usage_pacing_hold");
          assert.deepStrictEqual(world.sent, [boxId, box2Id]);
        }),
      );
    });

    it.effect("both linked machines refused: here, last in the order, runs it", () => {
      const world = newWorld();
      world.outcomes.set(boxId, ["slots_full"]);
      world.outcomes.set(box2Id, ["slots_full"]);
      return run(
        world,
        Effect.gen(function* () {
          assert.strictEqual(success(yield* delegateIn(world)), undefined);
          assert.deepStrictEqual(world.sent, [boxId, box2Id]);
          assert.strictEqual(yield* storedPick(), hereId);
          assert.include(yield* adviceNote(world), PlacementEnforce.WHY_PICKED_HERE);
        }),
      );
    });
  });

  describe("a retry of one call", () => {
    it.effect("goes to the same machine although another ranks first now", () => {
      const world = newWorld();
      return run(
        world,
        Effect.gen(function* () {
          success(yield* delegateIn(world));
          world.cpu.set(boxId, 0.9);
          world.cpu.set(box2Id, 0.0);
          const retry = success(yield* delegateIn(world));
          assert.deepStrictEqual(world.sent, [boxId, boxId]);
          assert.include(retry?.usagePacingNote, "where this call was sent before");
          // The same target both times, so the launch there replays.
          assert.deepStrictEqual(world.targets[1], world.targets[0]);
        }),
      );
    });

    it.effect.each(["off", "advise"] as const)(
      "goes to the same machine after placement was set to %s",
      (mode) => {
        const world = newWorld();
        return run(
          world,
          Effect.gen(function* () {
            success(yield* delegateIn(world));
            world.mode = mode;
            success(yield* delegateIn(world));
            assert.deepStrictEqual(world.sent, [boxId, boxId]);
          }),
        );
      },
    );

    it.effect("a stored machine that refuses with slots_full on the retry: the next one", () => {
      const world = newWorld();
      return run(
        world,
        Effect.gen(function* () {
          // Stopped half-way: the pick was stored, nothing was sent.
          const fs = yield* FileSystem.FileSystem;
          yield* fs.writeFileString(
            yield* picksFile,
            JSON.stringify({
              version: 1,
              picks: {
                [pickKey(baseScope.requestNamespace, parentThreadId, "call-1")]: {
                  environmentId: boxId,
                  recordedAt: DateTime.formatIso(DateTime.makeUnsafe(NOW)),
                },
              },
            }),
          );
          world.outcomes.set(boxId, ["slots_full"]);
          success(yield* delegateIn(world));
          assert.deepStrictEqual(world.sent, [boxId, box2Id]);
          assert.strictEqual(yield* storedPick(), box2Id);
        }),
      );
    });

    it.effect("ran here before the mode was enforce (a receipt here): stays here", () => {
      const world = newWorld();
      world.receipts.add(delegateCommandId(baseScope.requestNamespace, "call-1", "delegate-task"));
      return run(
        world,
        Effect.gen(function* () {
          assert.strictEqual(success(yield* delegateIn(world)), undefined);
          assert.deepStrictEqual(world.sent, []);
          assert.strictEqual(
            yield* adviceNote(world),
            PlacementEnforce.hereNote(PlacementEnforce.WHY_RAN_HERE),
          );
        }),
      );
    });

    it.effect("the store was lost, a task recorded for a machine: sent there again", () => {
      const world = newWorld();
      const remoteId = delegateCommandId(baseScope.requestNamespace, "call-1", "remote-delegate");
      world.receipts.add(remoteId);
      world.remoteTasks.set(IdAllocator.derive.delegatedTaskNode({ commandId: remoteId }), box2Id);
      return run(
        world,
        Effect.gen(function* () {
          success(yield* delegateIn(world));
          assert.deepStrictEqual(world.sent, [box2Id]);
          assert.strictEqual(yield* storedPick(), box2Id);
        }),
      );
    });

    it.effect("the store was lost and the task's record names no machine: refused", () => {
      const world = newWorld();
      world.receipts.add(
        delegateCommandId(baseScope.requestNamespace, "call-1", "remote-delegate"),
      );
      return run(
        world,
        Effect.gen(function* () {
          const refused = failure(yield* delegateIn(world));
          assert.strictEqual(refused, PlacementEnforce.lostPickRefusal);
          assert.deepStrictEqual(world.sent, []);
        }),
      );
    });

    it.effect.each([
      ["not JSON", "{"],
      ["an older version", JSON.stringify({ version: 0, picks: {} })],
      ["empty", ""],
    ] as const)("a store that is %s reads as no pick; the next write replaces it", ([, text]) => {
      const world = newWorld();
      return run(
        world,
        Effect.gen(function* () {
          const fs = yield* FileSystem.FileSystem;
          yield* fs.writeFileString(yield* picksFile, text);
          success(yield* delegateIn(world));
          assert.deepStrictEqual(world.sent, [boxId]);
          assert.strictEqual(yield* storedPick(), boxId);
        }),
      );
    });

    describe("a call sent to a linked machine before, its pick lost (only its receipts here)", () => {
      // Receipts are read before the mode, the links and the model, so none of these runs it here.
      it.effect.each([
        ["placement was set to off", (world: World): void => void (world.mode = "off")],
        ["placement was set to advise", (world: World): void => void (world.mode = "advise")],
        [
          "Linked environments was turned off in Settings",
          (world: World): void => void (world.linksEnabled = false),
        ],
      ] as const)("%s: sent to that machine again, never run here", ([, change]) => {
        const world = newWorld();
        recordRemote(world, box2Id);
        change(world);
        return run(
          world,
          Effect.gen(function* () {
            success(yield* delegateIn(world));
            assert.deepStrictEqual(world.sent, [box2Id]);
          }),
        );
      });

      it.effect("the call's scope has Linked environments off: sent there, never run here", () => {
        const world = newWorld();
        recordRemote(world, box2Id);
        const scope = { ...baseScope, linkedEnvironments: false };
        return run(
          world,
          Effect.gen(function* () {
            assert.isDefined(success(yield* delegateIn(world, task(), scope)));
            assert.deepStrictEqual(world.sent, [box2Id]);
          }),
        );
      });

      it.effect("its record names no machine and placement is off: refused", () => {
        const world = newWorld();
        recordRemote(world, undefined);
        world.mode = "off";
        return run(
          world,
          Effect.gen(function* () {
            assert.strictEqual(failure(yield* delegateIn(world)), PlacementEnforce.lostPickRefusal);
            assert.deepStrictEqual(world.sent, []);
          }),
        );
      });

      it.effect("its model cannot be read now: refused, never run here", () => {
        const world = newWorld();
        recordRemote(world, box2Id);
        const input = { ...task(), target: { driverKind: ProviderDriverKind.make("claudeAgent") } };
        return run(
          world,
          Effect.gen(function* () {
            assert.strictEqual(
              failure(yield* delegateIn(world, input))?.code,
              "orchestration_error",
            );
            assert.deepStrictEqual(world.sent, []);
          }),
        );
      });

      it.effect.each([
        ["no longer full-access", (world: World) => world.access.set(box2Id, "auto")],
        ["gone", (world: World) => world.cpu.delete(box2Id)],
      ] as const)("that machine's link is %s: refused, never run here", ([, change]) => {
        const world = newWorld();
        recordRemote(world, box2Id);
        change(world);
        return run(
          world,
          Effect.gen(function* () {
            assert.strictEqual(failure(yield* delegateIn(world))?.code, "orchestration_error");
            assert.deepStrictEqual(world.sent, []);
          }),
        );
      });
    });

    it.effect.each([
      ["no longer full-access", (world: World) => world.access.set(boxId, "auto")],
      ["gone", (world: World) => world.cpu.delete(boxId)],
    ] as const)(
      "the stored machine's link is %s: refused, not sent there or anywhere else",
      ([, change]) => {
        const world = newWorld();
        return run(
          world,
          Effect.gen(function* () {
            yield* writePicks({ "call-1": boxId });
            change(world);
            const refused = failure(yield* delegateIn(world));
            assert.strictEqual(refused?.code, "orchestration_error");
            assert.include(refused?.message, "or use a new clientRequestId");
            assert.deepStrictEqual(world.sent, []);
            assert.strictEqual(yield* storedPick(), boxId);
          }),
        );
      },
    );

    it.effect("a pick of here that cannot be stored after a machine refused: refused", () => {
      const world = newWorld();
      world.outcomes.set(boxId, ["slots_full"]);
      world.outcomes.set(box2Id, ["slots_full"]);
      return run(
        world,
        Effect.gen(function* () {
          const path = yield* Path.Path;
          const folder = path.dirname(yield* picksFile);
          let restore = () => {};
          // The second machine's pick is stored, then the folder takes no more writes.
          world.onSend = (there) =>
            Effect.sync(() => {
              if (there === box2Id) restore = denyAccess(folder, "write");
            });
          const result = yield* delegateIn(world).pipe(
            Effect.ensuring(Effect.sync(() => restore())),
          );
          assert.strictEqual(failure(result)?.code, "orchestration_error");
          assert.deepStrictEqual(world.sent, [boxId, box2Id]);
          // Nothing ran here, so a retry going to the stored machine starts it once.
          assert.strictEqual(yield* storedPick(), box2Id);
        }),
      );
    });

    it.effect("a pick of here that cannot be stored after an unpushed parent: refused", () => {
      const world = newWorld();
      world.outcomes.set(boxId, ["parent_not_pushed", "parent_not_pushed"]);
      return run(
        world,
        Effect.gen(function* () {
          const path = yield* Path.Path;
          const folder = path.dirname(yield* picksFile);
          let restore = () => {};
          // The box's pick is stored, then the folder takes no more writes.
          world.onSend = () =>
            Effect.sync(() => {
              restore = denyAccess(folder, "write");
            });
          const result = yield* delegateIn(world).pipe(
            Effect.ensuring(Effect.sync(() => restore())),
          );
          // Not run here while the file names the box: a retry goes there and starts it once.
          assert.strictEqual(failure(result)?.code, "orchestration_error");
          assert.strictEqual(yield* storedPick(), boxId);
          delete world.onSend;
          assert.strictEqual(failure(yield* delegateIn(world))?.code, "parent_not_pushed");
          assert.deepStrictEqual(world.sent, [boxId, boxId]);
        }),
      );
    });

    it.effect("a pick of here that cannot be stored, nothing refused: refused", () => {
      const world = newWorld();
      world.hereCpu = 0;
      world.cpu.set(boxId, 0.8);
      world.cpu.set(box2Id, 0.8);
      return run(
        world,
        Effect.gen(function* () {
          const path = yield* Path.Path;
          const folder = path.dirname(yield* picksFile);
          // Run here unstored, a second try before upstream's receipt exists would rank again.
          const result = yield* withAccessDenied(folder, "write", delegateIn(world));
          assert.strictEqual(failure(result)?.code, "orchestration_error");
          assert.deepStrictEqual(world.sent, []);
          assert.strictEqual(yield* storedPick(), undefined);
          // Nothing started anywhere, so the next try ranks afresh and starts it once.
          world.hereCpu = 0.9;
          world.cpu.set(boxId, 0.0);
          success(yield* delegateIn(world));
          assert.deepStrictEqual(world.sent, [boxId]);
        }),
      );
    });

    it.effect("a store that cannot be read: refused, and the file is kept as it was", () => {
      const world = newWorld();
      return run(
        world,
        Effect.gen(function* () {
          const fs = yield* FileSystem.FileSystem;
          const file = yield* picksFile;
          yield* writePicks({ "call-other": box2Id });
          const before = yield* fs.readFileString(file);
          const result = yield* withAccessDenied(file, "read", delegateIn(world));
          assert.strictEqual(failure(result)?.code, "orchestration_error");
          assert.deepStrictEqual(world.sent, []);
          assert.strictEqual(yield* fs.readFileString(file), before);
        }),
      );
    });

    it.effect("two tries at the same time go to one machine", () => {
      const world = newWorld();
      return run(
        world,
        Effect.gen(function* () {
          const gate = yield* Deferred.make<void>();
          const asked = yield* Deferred.make<void>();
          world.factsGate = gate;
          world.factsAsked = asked;
          // The first try is held while it ranks: it has read the box as the roomiest.
          const first = yield* delegateIn(world).pipe(Effect.forkChild);
          yield* Deferred.await(asked);
          world.factsGate = undefined;
          // The other box is the roomiest now: a second try that ranked on its own would pick it.
          world.cpu.set(boxId, 0.9);
          world.cpu.set(box2Id, 0.0);
          const second = yield* delegateIn(world).pipe(Effect.forkChild);
          for (let step = 0; step < 20; step++) yield* Effect.yieldNow;
          yield* Deferred.succeed(gate, undefined);
          success(yield* Fiber.join(first));
          success(yield* Fiber.join(second));
          assert.deepStrictEqual(world.sent, [boxId, boxId]);
        }),
      );
    });

    it.effect("a call without clientRequestId is placed, and nothing is stored", () => {
      const world = newWorld();
      return run(
        world,
        Effect.gen(function* () {
          success(yield* delegateIn(world, task(null)));
          assert.deepStrictEqual(world.sent, [boxId]);
          assert.strictEqual(yield* storedPick(), undefined);
        }),
      );
    });
  });
  describe("a full machine's spill (placement off)", () => {
    it.effect("full here: the linked machine with room runs it, and a retry goes there", () => {
      const world = newWorld();
      world.mode = "off";
      world.cpu.set(box2Id, 0.99);
      world.outcomes.set("here", ["slots_full"]);
      return run(
        world,
        Effect.gen(function* () {
          const result = success(yield* delegateIn(world));
          assert.strictEqual(world.ranHere, 1);
          assert.deepStrictEqual(world.sent, [boxId]);
          assert.include(
            result?.usagePacingNote,
            `${PlacementEnforce.SPILL_NOTE_PREFIX} the worktree child runs on Build box (${boxId})`,
          );
          assert.strictEqual(yield* storedPick(), boxId);
          // Here is free now, yet a retry goes where the call went: it never starts twice.
          success(yield* delegateIn(world));
          assert.strictEqual(world.ranHere, 1);
          assert.deepStrictEqual(world.sent, [boxId, boxId]);
        }),
      );
    });

    it.effect("no linked machine has room: slots_full names each machine and why", () => {
      const world = newWorld();
      world.mode = "off";
      world.cpu.set(boxId, 0.99);
      world.outcomes.set("here", ["slots_full", "ok"]);
      world.outcomes.set(box2Id, ["slots_full"]);
      return run(
        world,
        Effect.gen(function* () {
          const refused = failure(yield* delegateIn(world));
          assert.strictEqual(refused?.code, "slots_full");
          assert.include(
            refused?.message,
            `here: slots_full ${PlacementEnforce.SPILL_NONE_PREFIX}`,
          );
          assert.include(refused?.message, `Second box (${box2Id}) refused it (slots_full:`);
          assert.include(refused?.message, `Build box (${boxId}): H8 The machine's CPU is at 95 %`);
          assert.deepStrictEqual(world.sent, [box2Id]);
          // Nothing started anywhere: a retry tries here first again.
          assert.strictEqual(yield* storedPick(), hereId);
          assert.strictEqual(success(yield* delegateIn(world)), undefined);
          assert.strictEqual(world.ranHere, 2);
        }),
      );
    });
  });
});
