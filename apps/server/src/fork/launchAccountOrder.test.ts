/**
 * Fork: the account order on `t3_thread_launch` through `launchGate`, the seat the handler calls,
 * with the slot counted on the account the thread starts on. Reading an account:
 * `usage/accountOrder.test.ts`; the real handler: `launchMcpProfile.test.ts`.
 */
import { assert, describe, it } from "@effect/vitest";
import {
  EnvironmentId,
  type ModelSelection,
  OrchestratorMcpFailure,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  type RuntimeMode,
  type ServerProvider,
  type ServerSettings as ServerSettingsValue,
  ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import { TestClock } from "effect/testing";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ThreadManagementService from "../orchestration-v2/ThreadManagementService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as UsagePacer from "../usage/UsagePacer.ts";
import { launchGate } from "./agentSlotRoutes.ts";

const CODEX = ProviderDriverKind.make("codex");
const MAIN = ProviderInstanceId.make("codex");
const SECOND = ProviderInstanceId.make("codex-second");
const THIRD = ProviderInstanceId.make("codex-third");
const PROJECT = ProjectId.make("project:here");
const CALLER = ThreadId.make("thread:here");
const CHILD = ThreadId.make("thread:child");
const MODEL = "gpt-5.4";
const NOW_MS = Date.parse("2026-11-29T12:00:00.000Z");
const MINUTE = 60 * 1000;
const DAY = 24 * 60 * MINUTE;
const at = (offsetMs: number) => DateTime.formatIso(DateTime.makeUnsafe(NOW_MS + offsetMs));

const EFFORT = {
  id: "reasoningEffort",
  label: "Reasoning",
  type: "select",
  options: [
    { id: "low", label: "Low" },
    { id: "high", label: "High", isDefault: true },
  ],
} as const;

const provider = (
  instanceId: ProviderInstanceId,
  usedPercent: number,
  overrides: Partial<ServerProvider> = {},
): ServerProvider => ({
  instanceId,
  driver: CODEX,
  enabled: true,
  installed: true,
  version: "test",
  status: "ready",
  auth: { status: "authenticated", email: `${instanceId}@example.com` },
  checkedAt: at(-MINUTE),
  models: [
    {
      slug: MODEL,
      name: MODEL,
      isCustom: false,
      capabilities: { optionDescriptors: [EFFORT] },
    },
  ],
  slashCommands: [],
  skills: [],
  usageLimits: {
    checkedAt: at(-MINUTE),
    windows: [
      {
        id: "seven_day",
        kind: "weekly",
        label: "Weekly",
        usedPercent,
        resetsAt: at(3.5 * DAY),
        windowDurationMins: 7 * 24 * 60,
      },
    ],
  },
  ...overrides,
});

const SPENT = 100;
const ROOM = 10;

type Settings = Partial<
  Pick<
    ServerSettingsValue,
    "accountOrder" | "accountFailover" | "projectSettingsOverrides" | "modelPolicy"
  >
>;

interface World {
  readonly settings?: Settings | "unreadable";
  readonly providers?: ReadonlyArray<ServerProvider>;
  /** Instances the project turned off. */
  readonly off?: ReadonlyArray<ProviderInstanceId>;
  /** Instances whose project check dies, as the service does when its settings read fails. */
  readonly checkDies?: ReadonlyArray<ProviderInstanceId>;
}

interface Launch {
  /** The call names this model (it inherits the caller's otherwise). */
  readonly named?: boolean;
  readonly message?: string | undefined;
  readonly replaying?: boolean;
  readonly runtimeMode?: RuntimeMode;
  /** The caller is the owner's client, not a thread here. */
  readonly noCaller?: boolean;
}

const ORDER: Settings = { accountOrder: [MAIN, SECOND, THIRD] };

/** One launch through the seat: where it starts, the slot asks, the log, and its failure. */
const launch = (world: World, options: Launch = {}) =>
  Effect.gen(function* () {
    yield* TestClock.setTime(NOW_MS);
    const asks: Array<SlotGate.SlotAcquireInput> = [];
    const logs: Array<string> = [];
    const providers = world.providers ?? [
      provider(MAIN, SPENT),
      provider(SECOND, ROOM),
      provider(THIRD, ROOM),
    ];
    const settingsLayer =
      world.settings === "unreadable"
        ? Layer.mock(ServerSettings.ServerSettingsService)({
            getSettings: Effect.fail("settings unreadable" as never),
          })
        : ServerSettings.layerTest(world.settings ?? ORDER);
    const layers = Layer.mergeAll(
      settingsLayer,
      Layer.mock(ProviderRegistry.ProviderRegistry)({ getProviders: Effect.succeed(providers) }),
      Layer.mock(UsagePacer.UsagePacer)({
        paceOf: (instanceId) =>
          Effect.succeed(
            UsagePacer.paceInstance({
              instanceId,
              provider: providers.find((entry) => entry.instanceId === instanceId),
              history: [],
              pacing: UsagePacer.DEFAULT_PACING,
              nowMs: NOW_MS,
              staleAfterMs: 30 * MINUTE,
            }),
          ),
      }),
      Layer.mock(ThreadManagementService.ThreadManagementService)({
        isProviderInstanceEnabledForProject: ({ projectId, instanceId }) =>
          (world.checkDies ?? []).includes(instanceId)
            ? Effect.die(new Error("settings unreadable"))
            : Effect.succeed(projectId === PROJECT && !(world.off ?? []).includes(instanceId)),
      }),
      Layer.mock(SlotGate.SlotGate)({
        acquire: (input) =>
          Effect.sync(() => {
            asks.push(input);
            return { type: "allow", token: asks.length } satisfies SlotGate.SlotAcquire;
          }),
        started: () => Effect.void,
        release: () => Effect.void,
      }),
      Layer.succeed(McpInvocationContext.McpInvocationContext, {
        environmentId: EnvironmentId.make("environment-here"),
        requestNamespace: "thread:here:session",
        thread:
          options.noCaller === true
            ? undefined
            : { threadId: CALLER, providerSessionId: "s", providerInstanceId: MAIN },
        client:
          options.noCaller === true
            ? { sessionId: "owner-1", label: "Owner", access: "full-access" }
            : undefined,
        issuedAt: 0,
        capabilities: new Set(["orchestration" as const]),
      }),
      Logger.layer([Logger.make((entry) => logs.push(Logger.formatLogFmt.log(entry)))], {
        mergeWithExisting: false,
      }),
    );
    const modelSelection: ModelSelection = {
      instanceId: MAIN,
      model: MODEL,
      options: [{ id: "reasoningEffort", value: "high" }],
    };
    const outcome = yield* launchGate(
      options.noCaller === true ? undefined : { id: CALLER },
      CHILD,
      modelSelection,
      options.replaying === true,
      {
        ...("message" in options ? { message: options.message } : { message: "Do the task." }),
        ...(options.named === true ? { modelSelection } : {}),
      },
      { projectId: PROJECT, runtimeMode: options.runtimeMode ?? "full-access", attachments: [] },
    ).pipe(Effect.result, Effect.provide(layers));
    return outcome._tag === "Failure"
      ? { failure: outcome.failure, asks, logs, started: undefined }
      : {
          failure: undefined as OrchestratorMcpFailure | undefined,
          asks,
          logs,
          started: outcome.success.modelSelection ?? modelSelection,
        };
  });

const orderLogs = (logs: ReadonlyArray<string>) =>
  logs.filter((line) => line.includes("t3_thread_launch: account order"));

describe("t3_thread_launch: the account order (#881)", () => {
  it.effect("spent: starts on the first account in the order with room, same model", () =>
    Effect.gen(function* () {
      const { failure, started, logs } = yield* launch({
        providers: [provider(MAIN, SPENT), provider(SECOND, ROOM), provider(THIRD, 1)],
      });
      assert.isUndefined(failure);
      assert.deepStrictEqual(started, {
        instanceId: SECOND,
        model: MODEL,
        options: [{ id: "reasoningEffort", value: "high" }],
      });
      const [line] = orderLogs(logs);
      assert.include(line, "codex is at its limit (Weekly 100% used)");
      assert.include(line, "so this thread runs on codex-second");
    }),
  );

  it.effect("the slot is counted on the account the thread starts on", () =>
    Effect.gen(function* () {
      const { asks, started } = yield* launch({});
      assert.strictEqual(started?.instanceId, SECOND);
      assert.lengthOf(asks, 1);
      assert.strictEqual(asks[0]!.targetInstanceId, SECOND);
      assert.strictEqual(asks[0]!.callerThreadId, CALLER);
    }),
  );

  it.effect("a launch with no message still starts on the moved account, with no slot", () =>
    Effect.gen(function* () {
      const { asks, started } = yield* launch({}, { message: undefined });
      assert.strictEqual(started?.instanceId, SECOND);
      assert.deepStrictEqual(asks, []);
    }),
  );

  it.effect("the project's own order replaces the server's", () =>
    Effect.gen(function* () {
      const { started } = yield* launch({
        settings: {
          accountOrder: [MAIN, SECOND],
          projectSettingsOverrides: { [PROJECT]: { accountOrder: [MAIN, THIRD] } } as never,
        },
      });
      assert.strictEqual(started?.instanceId, THIRD);
    }),
  );

  it.effect("an account that is spent, turned off, or cannot run the same launch is passed", () =>
    Effect.gen(function* () {
      const fourth = ProviderInstanceId.make("codex-fourth");
      const fifth = ProviderInstanceId.make("codex-fifth");
      const sixth = ProviderInstanceId.make("codex-sixth");
      const seventh = ProviderInstanceId.make("codex-seventh");
      const { started, logs } = yield* launch({
        settings: { accountOrder: [MAIN, SECOND, THIRD, fourth, fifth, sixth, seventh] },
        off: [THIRD],
        providers: [
          provider(MAIN, SPENT),
          provider(SECOND, SPENT),
          provider(THIRD, ROOM),
          // Lists no such model.
          provider(fourth, ROOM, { models: [] }),
          // Takes no reasoning option.
          provider(fifth, ROOM, {
            models: [{ slug: MODEL, name: MODEL, isCustom: false, capabilities: null }],
          }),
          // Cannot run the started mode.
          provider(sixth, ROOM, { supportedRuntimeModes: ["approval-required"] }),
          provider(seventh, ROOM),
        ],
      });
      assert.strictEqual(started?.instanceId, seventh);
      const [line] = orderLogs(logs);
      assert.include(line, "codex-second is at its limit");
      assert.include(line, "codex-third has room, but this project turned it off");
      assert.include(line, `codex-fourth has room, but it does not list ${MODEL}`);
      assert.include(line, "codex-fifth has room, but it does not take the same options");
      assert.include(line, "codex-sixth has room, but it cannot run full-access");
    }),
  );

  it.effect("the started runtime mode is the one checked", () =>
    Effect.gen(function* () {
      const { started } = yield* launch(
        {
          providers: [
            provider(MAIN, SPENT),
            provider(SECOND, ROOM, { supportedRuntimeModes: ["approval-required"] }),
          ],
          settings: { accountOrder: [MAIN, SECOND] },
        },
        { runtimeMode: "approval-required" },
      );
      assert.strictEqual(started?.instanceId, SECOND);
    }),
  );

  it.effect("no account in the order can take it: it starts as asked, and the log says why", () =>
    Effect.gen(function* () {
      const { started, asks, logs } = yield* launch({
        providers: [provider(MAIN, SPENT), provider(SECOND, SPENT), provider(THIRD, SPENT)],
      });
      assert.strictEqual(started?.instanceId, MAIN);
      assert.strictEqual(asks[0]!.targetInstanceId, MAIN);
      assert.include(orderLogs(logs)[0], "no account in the order can take this thread");
    }),
  );

  it.effect.each([
    {
      name: "the account is not spent",
      world: { providers: [provider(MAIN, ROOM), provider(SECOND, 1)] },
    },
    {
      name: "the order is empty and automatic failover is off",
      world: { settings: { accountOrder: [], accountFailover: false } },
    },
    {
      name: "automatic failover is on with only one account",
      world: { settings: { accountOrder: [] }, providers: [provider(MAIN, SPENT)] },
    },
    {
      name: "the project's own order is empty",
      world: {
        settings: {
          ...ORDER,
          projectSettingsOverrides: { [PROJECT]: { accountOrder: [] } } as never,
        },
      },
    },
    { name: "the settings cannot be read", world: { settings: "unreadable" } },
    {
      name: "a project check cannot read the settings",
      world: { checkDies: [SECOND] },
    },
    { name: "the launch names its model", world: {}, options: { named: true } },
    { name: "the owner's client (no calling thread)", world: {}, options: { noCaller: true } },
  ] as ReadonlyArray<{ readonly name: string; readonly world: World; readonly options?: Launch }>)(
    "nothing moves: $name",
    ({ world, options }) =>
      Effect.gen(function* () {
        const { failure, started, asks, logs } = yield* launch(world, options);
        assert.isUndefined(failure);
        assert.strictEqual(started?.instanceId, MAIN);
        assert.strictEqual(asks[0]!.targetInstanceId, MAIN);
        assert.deepStrictEqual(orderLogs(logs), []);
      }),
  );

  it.effect(
    "automatic failover (default) moves to a second account without a hand-written order",
    () =>
      Effect.gen(function* () {
        const { failure, started, asks } = yield* launch({ settings: { accountOrder: [] } });
        assert.isUndefined(failure);
        assert.strictEqual(started?.instanceId, SECOND);
        assert.strictEqual(asks[0]!.targetInstanceId, SECOND);
      }),
  );

  it.effect("a replay keeps its account and takes no slot", () =>
    Effect.gen(function* () {
      const { started, asks } = yield* launch({}, { replaying: true });
      assert.strictEqual(started?.instanceId, MAIN);
      assert.deepStrictEqual(asks, []);
    }),
  );
});
