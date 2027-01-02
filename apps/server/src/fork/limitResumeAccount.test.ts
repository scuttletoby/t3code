/**
 * Fork (issue 881): the usage-limit resume on the next account in the order. Paces come from the
 * real `paceInstance`; the sweep runs over mocked services (no order, repeats, held moves, failed
 * sends, pinned / paused / delegated threads, a run started since the read).
 */
import { assert, describe, it } from "@effect/vitest";
import {
  DEFAULT_HANDOFF_SETTINGS,
  DEFAULT_SERVER_SETTINGS,
  type ModelSelection,
  type OrchestrationV2AppThread,
  type OrchestrationV2Command,
  type OrchestrationV2Run,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  RunId,
  type ServerProvider,
  type ServerSettings as ServerSettingsValue,
  ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as TestClock from "effect/testing/TestClock";

import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as ActiveRunShells from "../slots/ActiveRunShells.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as LimitResumeTurn from "./limitResumeTurn.ts";
import { type AccountState, accountStateOf } from "../usage/accountOrder.ts";
import * as UsagePacer from "../usage/UsagePacer.ts";
import { adapterRegistry } from "./handoff/handoff.testkit.ts";
import type { AccountMove } from "./handoff/handoffAccount.ts";
import * as HandoffAccountMoves from "./handoff/handoffAccountMoves.ts";
import type { ProtectedRecord } from "./protectedRecord.ts";
import { recordOfPicks } from "./protectedRecord.testkit.ts";
import {
  earlyResumeDue,
  type LimitMoveInput,
  limitMoveCommand,
  limitMovePlace,
  limitMovePlan,
  make,
  RESUME_TEXT,
} from "./limitResumeAccount.ts";

const CLAUDE = ProviderDriverKind.make("claudeAgent");
const MAIN = ProviderInstanceId.make("claude_main");
const SECOND = ProviderInstanceId.make("claude_second");
const THIRD = ProviderInstanceId.make("claude_third");
const MODEL = "claude-opus-5-5";
const NOW_MS = Date.parse("2026-11-29T12:00:00.000Z");
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const at = (offsetMs: number) => DateTime.formatIso(DateTime.makeUnsafe(NOW_MS + offsetMs));
const RESET_AT = at(3 * HOUR);
const THREAD = ThreadId.make("thread-1");
const PROJECT = ProjectId.make("project-1");
const RUN = RunId.make("run-1");

const provider = (
  instanceId: ProviderInstanceId,
  used: number | "stale",
  extra?: { readonly email?: string; readonly models?: ReadonlyArray<string> },
): ServerProvider => {
  const checkedAt = at(used === "stale" ? -2 * HOUR : -MINUTE);
  return {
    instanceId,
    driver: CLAUDE,
    enabled: true,
    installed: true,
    version: "1.0.0",
    status: "ready",
    auth: { status: "authenticated", email: extra?.email ?? `${instanceId}@example.com` },
    checkedAt,
    models: (extra?.models ?? [MODEL]).map((slug) => ({
      slug,
      name: slug,
      isCustom: false,
      capabilities: null,
    })),
    slashCommands: [],
    skills: [],
    usageLimits: {
      checkedAt,
      windows: [
        {
          id: "seven_day",
          kind: "weekly",
          label: "Weekly",
          usedPercent: used === "stale" ? 10 : used,
          resetsAt: at(3.5 * DAY),
          windowDurationMins: 7 * 24 * 60,
        },
      ],
    },
  };
};

const paceOf = (providers: ReadonlyArray<ServerProvider>, id: ProviderInstanceId) =>
  UsagePacer.paceInstance({
    instanceId: id,
    provider: providers.find((one) => one.instanceId === id),
    history: [],
    pacing: UsagePacer.DEFAULT_PACING,
    nowMs: NOW_MS,
    staleAfterMs: 30 * MINUTE,
  });

const stateOf =
  (providers: ReadonlyArray<ServerProvider>) =>
  (id: ProviderInstanceId): AccountState =>
    accountStateOf(paceOf(providers, id));

const onMain: ModelSelection = { instanceId: MAIN, model: MODEL };

const plan = (providers: ReadonlyArray<ServerProvider>, over: Partial<LimitMoveInput> = {}) =>
  limitMovePlan({
    order: [MAIN, SECOND, THIRD],
    selection: onMain,
    resetAt: RESET_AT,
    providers,
    stateOf: stateOf(providers),
    blocked: new Set(),
    lastMove: null,
    nowMs: NOW_MS,
    ...over,
  });

describe("limitMovePlan", () => {
  it("moves to the first account in the order with room that lists the model", () => {
    const result = plan([provider(MAIN, 100), provider(SECOND, 100), provider(THIRD, 20)]);
    assert.strictEqual(result?.type, "move");
    if (result?.type !== "move") return;
    assert.deepStrictEqual(result.selection, { instanceId: THIRD, model: MODEL });
    assert.deepStrictEqual(result.move, { from: MAIN, to: THIRD, at: at(0), until: RESET_AT });
    assert.include(result.line, `${MAIN} reached its usage limit, which resets at ${RESET_AT}`);
    assert.include(result.line, `moved to ${THIRD}`);
    assert.include(result.line, `passed over: ${SECOND}`);
  });

  it("keeps the model's options on the new account", () => {
    const withOptions = {
      ...onMain,
      options: [{ id: "effort", value: "high" }],
    } as unknown as ModelSelection;
    const result = plan([provider(MAIN, 100), provider(SECOND, 10)], {
      selection: withOptions,
    });
    assert.deepStrictEqual(result?.type === "move" ? result.selection : null, {
      ...withOptions,
      instanceId: SECOND,
    } as ModelSelection);
  });

  it("no order (old settings, or an empty one) plans nothing", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 10)];
    assert.strictEqual(plan(providers, { order: undefined }), null);
    assert.strictEqual(plan(providers, { order: [] }), null);
  });

  it("never moves to unknown usage, a blocked account, one without the model, or the same login", () => {
    const providers = [
      provider(MAIN, 100),
      provider(SECOND, "stale"),
      provider(THIRD, 10, { models: ["claude-sonnet-5-5"] }),
    ];
    const result = plan(providers);
    assert.strictEqual(result?.type, "stay");
    if (result?.type !== "stay") return;
    assert.include(result.why, SECOND);
    assert.include(result.why, `does not list ${MODEL}`);
    const blocked = plan([provider(MAIN, 100), provider(SECOND, 10)], {
      blocked: new Set([SECOND]),
    });
    assert.strictEqual(blocked?.type, "stay");
    const sameLogin = plan([
      provider(MAIN, 100, { email: "one@example.com" }),
      provider(SECOND, 10, { email: "one@example.com" }),
    ]);
    assert.strictEqual(sameLogin?.type, "stay");
  });

  it("a move kept in this window holds the thread; one whose window ended does not", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 10)];
    const recent: AccountMove = { from: SECOND, to: MAIN, at: at(-HOUR), until: at(HOUR) };
    const held = plan(providers, { lastMove: recent });
    assert.strictEqual(held?.type, "stay");
    if (held?.type === "stay") assert.include(held.why, "moves once per reset window");
    const ended = plan(providers, { lastMove: { ...recent, until: at(-MINUTE) } });
    assert.strictEqual(ended?.type, "move");
  });

  it("reads the same twice", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 10)];
    assert.deepStrictEqual(plan(providers), plan(providers));
  });
});

// The candidate as the store returns it: upstream adds the latest run's model.
type Candidate = ProjectionStore.ProjectionLimitRecoveryCandidate & {
  readonly latestRunModel: string;
};
const armed = (over: Partial<Candidate> = {}): Candidate => ({
  id: THREAD,
  providerInstanceId: MAIN,
  latestRunModel: MODEL,
  status: "failed",
  lastErrorClass: "usage_limit",
  usageLimitResetAt: RESET_AT,
  latestRunId: RUN,
  latestRunCompletedAt: DateTime.makeUnsafe(NOW_MS - MINUTE),
  updatedAt: DateTime.makeUnsafe(NOW_MS - MINUTE),
  archivedAt: null,
  settledOverride: null,
  pendingRuntimeRequest: null,
  limitRecovery: { runId: RUN, resetAt: RESET_AT, autoResume: true },
  snoozedUntil: null,
  ...over,
});

describe("earlyResumeDue", () => {
  it("an armed resume before its reset is due early", () => {
    assert.deepStrictEqual(earlyResumeDue(armed(), NOW_MS), { runId: RUN, resetAt: RESET_AT });
  });

  it("leaves to upstream a resume that is due, not armed, armed for another run, or snoozed", () => {
    assert.strictEqual(earlyResumeDue(armed(), Date.parse(RESET_AT)), null);
    assert.strictEqual(
      earlyResumeDue(
        armed({ limitRecovery: { runId: RUN, resetAt: RESET_AT, autoResume: false } }),
        NOW_MS,
      ),
      null,
    );
    assert.strictEqual(earlyResumeDue(armed({ limitRecovery: null }), NOW_MS), null);
    assert.strictEqual(
      earlyResumeDue(
        armed({
          limitRecovery: { runId: RunId.make("run-0"), resetAt: RESET_AT, autoResume: true },
        }),
        NOW_MS,
      ),
      null,
    );
    assert.strictEqual(
      earlyResumeDue(armed({ snoozedUntil: DateTime.makeUnsafe(NOW_MS + HOUR) }), NOW_MS),
      null,
    );
    assert.strictEqual(earlyResumeDue(armed({ lastErrorClass: "provider_error" }), NOW_MS), null);
  });
});

describe("limitMoveCommand", () => {
  it("one id per stopped run and reset, the move's line after upstream's text", () => {
    const moved = plan([provider(MAIN, 100), provider(SECOND, 10)]);
    if (moved?.type !== "move") return assert.fail("expected a move");
    const command = limitMoveCommand(THREAD, { runId: RUN, resetAt: RESET_AT }, moved);
    assert.strictEqual(
      command.commandId,
      `fork-limit-move:${THREAD}:${RUN}:${Date.parse(RESET_AT)}`,
    );
    assert.strictEqual(String(command.messageId), String(command.commandId));
    assert.isTrue(command.text.startsWith(`${RESUME_TEXT}\n\n${moved.line}`));
    assert.deepStrictEqual(command.modelSelection, { instanceId: SECOND, model: MODEL });
    assert.strictEqual(command.usageLimitContinuationOfRunId, undefined);
    assert.strictEqual(command.creationSource, "server");
  });
});

describe("limitMovePlace", () => {
  it("waits from the run's stop, and stays in line and keeps a slot over the gap between sweeps", () => {
    const place = limitMovePlace("key", armed());
    assert.strictEqual(place.sinceMs, NOW_MS - MINUTE);
    const staleMs = Duration.toMillis(Duration.fromInputUnsafe(place.staleAfter!));
    const holdMs = Duration.toMillis(Duration.fromInputUnsafe(place.holdFor!));
    // Longer than one sweep's gap (a minute), so a sweep that comes a little late still finds both.
    assert.isAbove(holdMs, MINUTE);
    assert.isAbove(staleMs, holdMs);
    // No stop time (an old row): it waits from its first ask.
    assert.strictEqual(
      limitMovePlace("key", armed({ latestRunCompletedAt: null })).sinceMs,
      undefined,
    );
  });
});

interface World {
  readonly providers: ReadonlyArray<ServerProvider>;
  readonly settings?: Partial<ServerSettingsValue>;
  readonly candidates?: ReadonlyArray<Candidate> | ((sweep: number) => ReadonlyArray<Candidate>);
  readonly protectedProjects?: ProtectedRecord;
  readonly failSend?: boolean;
  readonly lastMove?: AccountMove | null;
  /** The thread as read (over a top-level thread on MAIN). */
  readonly thread?: Partial<OrchestrationV2AppThread>;
  /** The stopped run as read (over RUN, failed, on MAIN). */
  readonly run?: Partial<OrchestrationV2Run>;
  /** From this read of the thread's runs on (0-based), a newer run is the thread's latest. */
  readonly newerRunFromRead?: number;
  /** A real agent-slot gate over these running threads (none: no gate). */
  readonly running?: Array<{ readonly id: string; readonly instanceId: ProviderInstanceId }>;
  /** Live threads that only the count per account sees (no gate); read at each sweep. */
  readonly live?: Array<{ readonly id: string; readonly instanceId: ProviderInstanceId }>;
  /** Before each sweep (0-based), with the gate: other starts that ask, the clock moved. */
  readonly beforeSweep?: (sweep: number) => Effect.Effect<void, never, SlotGate.SlotGate>;
}

const runSweeps = (world: World, sweeps: number, gapMs = 0) => {
  const sent: Array<OrchestrationV2Command> = [];
  const kept: Array<AccountMove> = [];
  let attempts = 0;
  let runReads = 0;
  const reads: Array<{
    readonly nowMs: number;
    readonly autoResume: boolean;
    readonly snooze: boolean;
  }> = [];
  const services = Layer.mergeAll(
    Layer.mock(ProjectionStore.ProjectionStoreV2)({
      getLimitRecoveryCandidates: (options) =>
        Effect.sync(() => {
          reads.push({
            nowMs: DateTime.toEpochMillis(options.now),
            autoResume: options.autoResume,
            snooze: options.snooze,
          });
          const candidates = world.candidates ?? [armed()];
          return typeof candidates === "function" ? candidates(reads.length - 1) : candidates;
        }),
      getThreadRecords: (threadId, fields, filter) =>
        Effect.sync(() => {
          assert.deepStrictEqual([fields, filter], [["runs"], { latestRunLimit: 1 }]);
          const read = runReads++;
          const stopped = {
            id: RUN,
            status: "failed",
            providerInstanceId: MAIN,
            modelSelection: onMain,
            ...world.run,
          } as unknown as OrchestrationV2Run;
          const newer = {
            ...stopped,
            id: RunId.make("run-2"),
            status: "queued",
          } as unknown as OrchestrationV2Run;
          return {
            thread: {
              id: threadId,
              projectId: PROJECT,
              providerInstanceId: MAIN,
              modelSelection: onMain,
              lineage: { rootThreadId: threadId, parentThreadId: null, relationshipToParent: null },
              ...world.thread,
            } as unknown as OrchestrationV2AppThread,
            runs: [
              world.newerRunFromRead !== undefined && read >= world.newerRunFromRead
                ? newer
                : stopped,
            ],
          } as never;
        }),
    }),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      getThreadShell: (threadId) =>
        Effect.succeed({
          id: threadId,
          lineage: { relationshipToParent: null, parentThreadId: null },
        } as never),
      dispatch: (command) =>
        Effect.suspend(() => {
          attempts++;
          if (world.failSend === true) return Effect.die("refused");
          sent.push(command as OrchestrationV2Command);
          return Effect.succeed({ sequence: 1, storedEvents: [] });
        }),
    }),
    Layer.mock(ServerSettings.ServerSettingsService)({
      getSettings: Effect.succeed({
        ...DEFAULT_SERVER_SETTINGS,
        handoff: { ...DEFAULT_HANDOFF_SETTINGS, mode: "off" as const },
        providerInstances: INSTANCES,
        accountOrder: [MAIN, SECOND],
        ...world.settings,
      }),
      protectedProjects: world.protectedProjects,
    }),
    Layer.mock(ProviderRegistry.ProviderRegistry)({
      getProviders: Effect.succeed(world.providers),
    }),
    adapterRegistry(),
    Layer.mock(UsagePacer.UsagePacer)({
      paceOf: (id) => Effect.succeed(paceOf(world.providers, id)),
    }),
    Layer.mock(HandoffAccountMoves.HandoffAccountMoves)({
      last: () => Effect.succeed(world.lastMove ?? null),
      keep: (_threadId, move) => Effect.sync(() => void kept.push(move)),
    }),
  );
  const running = world.running;
  const withShells = Layer.mergeAll(
    services,
    Layer.mock(ActiveRunShells.ActiveRunShells)({
      read: Effect.sync(() => ({
        schemaVersion: 1,
        snapshotSequence: 1,
        threads: [...(running ?? []), ...(world.live ?? [])].map((one) => ({
          id: ThreadId.make(one.id),
          providerInstanceId: one.instanceId,
          activeRunId: `run:${one.id}`,
        })),
        archivedThreads: [],
      })) as never,
    }),
  );
  const withTurns = LimitResumeTurn.layerOver.pipe(Layer.provideMerge(withShells));
  const layer =
    running === undefined
      ? withTurns
      : SlotGate.layerOver.pipe(
          Layer.provideMerge(
            Layer.mergeAll(
              withTurns,
              Layer.mock(HostResources.HostResources)({
                read: Effect.succeed({
                  sampledAt: 0,
                  cpuUtilization: null,
                  cpuCount: 4,
                  availableMemoryBytes: 16_000 * 1024 * 1024,
                  totalMemoryBytes: 32_000 * 1024 * 1024,
                }),
              }),
            ),
          ),
        );
  // The clock is set before the layer is built: a gate's own timers never see the jump.
  const body = Effect.gen(function* () {
    const sweep = yield* make;
    for (let index = 0; index < sweeps; index++) {
      if (index > 0 && gapMs > 0) yield* TestClock.adjust(gapMs);
      if (world.beforeSweep !== undefined) {
        const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
        if (gate._tag === "Some")
          yield* world
            .beforeSweep(index)
            .pipe(Effect.provideService(SlotGate.SlotGate, gate.value));
      }
      yield* sweep();
    }
    return { sent, kept, reads, attempts };
  }).pipe(Effect.provide(layer));
  return TestClock.setTime(NOW_MS).pipe(Effect.andThen(body));
};

const INSTANCES = Object.fromEntries(
  [MAIN, SECOND, THIRD].map((id) => [id, { driver: CLAUDE, enabled: true }]),
) as unknown as ServerSettingsValue["providerInstances"];

const spentMain = [provider(MAIN, 100), provider(SECOND, 10)];

describe("the sweep", () => {
  it.effect("sends the resume on the next account and keeps the move", () =>
    Effect.gen(function* () {
      const { sent, kept, reads } = yield* runSweeps({ providers: spentMain }, 1);
      assert.strictEqual(sent.length, 1);
      const command = sent[0]!;
      assert.strictEqual(command.type, "message.dispatch");
      if (command.type !== "message.dispatch") return;
      assert.deepStrictEqual(command.modelSelection, { instanceId: SECOND, model: MODEL });
      assert.include(command.text, `moved to ${SECOND}`);
      assert.deepStrictEqual(kept, [{ from: MAIN, to: SECOND, at: at(0), until: RESET_AT }]);
      // Upstream's read of armed resumes only, looking past every reset.
      assert.deepStrictEqual(reads, [
        { nowMs: NOW_MS + 8 * DAY, autoResume: false, snooze: false },
      ]);
    }),
  );

  it.effect("looks once a minute, and a resume read again keeps its one id", () =>
    Effect.gen(function* () {
      const quick = yield* runSweeps({ providers: spentMain }, 3, 5_000);
      assert.strictEqual(quick.reads.length, 1);
      const later = yield* runSweeps({ providers: spentMain }, 2, MINUTE);
      assert.strictEqual(later.reads.length, 2);
      assert.strictEqual(later.sent.length, 2);
      assert.strictEqual(later.sent[0]!.commandId, later.sent[1]!.commandId);
    }),
  );

  it.effect(
    "no order anywhere and failover off reads nothing and sends nothing (old settings)",
    () =>
      Effect.gen(function* () {
        const { sent, reads } = yield* runSweeps(
          { providers: spentMain, settings: { accountOrder: [], accountFailover: false } },
          1,
        );
        assert.strictEqual(sent.length, 0);
        assert.strictEqual(reads.length, 0);
      }),
  );

  it.effect("automatic failover (default) moves with two accounts and stays quiet with one", () =>
    Effect.gen(function* () {
      const two = yield* runSweeps({ providers: spentMain, settings: { accountOrder: [] } }, 1);
      assert.strictEqual(two.sent.length, 1);
      const one = yield* runSweeps(
        { providers: [provider(MAIN, 100)], settings: { accountOrder: [] } },
        1,
      );
      assert.strictEqual(one.sent.length, 0);
    }),
  );

  it.effect("a project's own order counts, and its empty one moves nothing", () =>
    Effect.gen(function* () {
      const own = yield* runSweeps(
        {
          providers: spentMain,
          settings: {
            accountOrder: [],
            projectSettingsOverrides: {
              [PROJECT]: { accountOrder: [MAIN, SECOND] },
            } as unknown as ServerSettingsValue["projectSettingsOverrides"],
          },
        },
        1,
      );
      assert.strictEqual(own.sent.length, 1);
      const empty = yield* runSweeps(
        {
          providers: spentMain,
          settings: {
            projectSettingsOverrides: {
              [PROJECT]: { accountOrder: [] },
            } as unknown as ServerSettingsValue["projectSettingsOverrides"],
          },
        },
        1,
      );
      assert.strictEqual(empty.sent.length, 0);
    }),
  );

  it.effect("an account turned off for the project takes nothing", () =>
    Effect.gen(function* () {
      const { sent } = yield* runSweeps(
        {
          providers: spentMain,
          settings: {
            projectSettingsOverrides: {
              [PROJECT]: { providerInstances: { [SECOND]: { enabled: false } } },
            } as unknown as ServerSettingsValue["projectSettingsOverrides"],
          },
        },
        1,
      );
      assert.strictEqual(sent.length, 0);
    }),
  );

  it.effect("a protected project's thread waits for the reset, whatever the order says", () =>
    Effect.gen(function* () {
      const protectedProjects = recordOfPicks({ [PROJECT]: MAIN, "protected-too": SECOND });
      const { sent } = yield* runSweeps({ providers: spentMain, protectedProjects }, 1);
      assert.strictEqual(sent.length, 0);
    }),
  );

  it.effect("a handoff thread is left to the handoff", () =>
    Effect.gen(function* () {
      const { sent } = yield* runSweeps(
        {
          providers: spentMain,
          settings: { handoff: { ...DEFAULT_HANDOFF_SETTINGS, mode: "handoff" } },
        },
        1,
      );
      assert.strictEqual(sent.length, 0);
    }),
  );

  it.effect("no room, or a move held for the window, leaves upstream's resume at the reset", () =>
    Effect.gen(function* () {
      const full = yield* runSweeps({ providers: [provider(MAIN, 100), provider(SECOND, 100)] }, 1);
      assert.strictEqual(full.sent.length, 0);
      const held = yield* runSweeps(
        {
          providers: spentMain,
          lastMove: { from: SECOND, to: MAIN, at: at(-HOUR), until: at(HOUR) },
        },
        1,
      );
      assert.strictEqual(held.sent.length, 0);
    }),
  );

  it.effect("a failed send keeps no move and is not sent again", () =>
    Effect.gen(function* () {
      const { sent, kept, reads, attempts } = yield* runSweeps(
        { providers: spentMain, failSend: true },
        2,
        MINUTE,
      );
      assert.strictEqual(reads.length, 2);
      assert.strictEqual(attempts, 1);
      assert.strictEqual(sent.length, 0);
      assert.deepStrictEqual(kept, []);
    }),
  );

  it.effect("a thread pinned or paused to its account is not moved", () =>
    Effect.gen(function* () {
      for (const rule of ["pin", "pause"] as const) {
        const { sent, kept } = yield* runSweeps(
          { providers: spentMain, settings: { accountThreadRules: { [THREAD]: rule } } },
          1,
        );
        assert.strictEqual(sent.length, 0, rule);
        assert.deepStrictEqual(kept, [], rule);
      }
      const follows = yield* runSweeps(
        { providers: spentMain, settings: { accountThreadRules: { [THREAD]: "follow" } } },
        1,
      );
      assert.strictEqual(follows.sent.length, 1);
    }),
  );

  it.effect(
    "a delegated thread, or a run that owes a structured result, keeps upstream's resume",
    () =>
      Effect.gen(function* () {
        const subagent = yield* runSweeps(
          {
            providers: spentMain,
            thread: {
              lineage: {
                rootThreadId: ThreadId.make("parent"),
                parentThreadId: ThreadId.make("parent"),
                relationshipToParent: "subagent",
              },
            },
          },
          1,
        );
        assert.strictEqual(subagent.sent.length, 0);
        const remote = yield* runSweeps(
          {
            providers: spentMain,
            thread: { delegatedFrom: {} } as unknown as Partial<OrchestrationV2AppThread>,
          },
          1,
        );
        assert.strictEqual(remote.sent.length, 0);
        const schema = yield* runSweeps(
          { providers: spentMain, run: { outputSchema: { type: "object" } } },
          1,
        );
        assert.strictEqual(schema.sent.length, 0);
      }),
  );

  it.effect("the account that stopped the run is the spent one, not the thread's pick since", () =>
    Effect.gen(function* () {
      // The run stopped on SECOND; the composer now shows MAIN, which has room.
      const { sent, kept } = yield* runSweeps(
        {
          providers: [provider(MAIN, 10), provider(SECOND, 100)],
          thread: { providerInstanceId: SECOND, modelSelection: onMain },
          run: {
            providerInstanceId: SECOND,
            modelSelection: { instanceId: SECOND, model: MODEL },
          },
        },
        1,
      );
      assert.strictEqual(sent.length, 1);
      const command = sent[0]!;
      if (command.type !== "message.dispatch") return assert.fail("expected a send");
      assert.deepStrictEqual(command.modelSelection, { instanceId: MAIN, model: MODEL });
      assert.include(command.text, `${SECOND} reached its usage limit`);
      assert.deepStrictEqual(kept, [{ from: SECOND, to: MAIN, at: at(0), until: RESET_AT }]);
    }),
  );

  it.effect("a run the person started since the read is not followed by a second one", () =>
    Effect.gen(function* () {
      // The first read sees the stopped run; the read just before the send sees a newer one.
      const late = yield* runSweeps({ providers: spentMain, newerRunFromRead: 1 }, 1);
      assert.strictEqual(late.attempts, 0);
      assert.deepStrictEqual(late.kept, []);
      const early = yield* runSweeps({ providers: spentMain, newerRunFromRead: 0 }, 1);
      assert.strictEqual(early.attempts, 0);
    }),
  );

  it.effect("a thread no longer armed is forgotten: armed again, its resume is tried again", () =>
    Effect.gen(function* () {
      const { attempts } = yield* runSweeps(
        {
          providers: spentMain,
          failSend: true,
          candidates: (sweep) => (sweep === 1 ? [] : [armed()]),
        },
        3,
        MINUTE,
      );
      assert.strictEqual(attempts, 2);
    }),
  );

  it.effect(
    "slots full on two sweeps, then one frees: it goes to this thread, ahead of a later asker",
    () =>
      Effect.gen(function* () {
        const running = [{ id: "busy", instanceId: MAIN }];
        const later: Array<SlotGate.SlotAcquire["type"]> = [];
        // Another start that asks every 5 s from its first ask, after the run stopped.
        const laterAsks = (count: number) =>
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            for (let ask = 0; ask < count; ask++) {
              if (ask > 0) yield* TestClock.adjust(5_000);
              const answer = yield* gate.acquire({
                callerThreadId: ThreadId.make("later"),
                targetInstanceId: SECOND,
                intoThreadId: ThreadId.make("later"),
                keepsHeld: true,
                place: { key: "later" },
              });
              later.push(answer.type);
            }
          });
        const { sent } = yield* runSweeps(
          {
            providers: spentMain,
            settings: {
              agentSlots: {
                ...DEFAULT_SERVER_SETTINGS.agentSlots,
                enabled: true,
                maxPerMachine: 1,
              },
            },
            running,
            beforeSweep: (sweep) =>
              Effect.gen(function* () {
                // 0: the later start asks first; 1: still full; 2: the busy run ends at once.
                if (sweep === 2) running.length = 0;
                yield* laterAsks(sweep === 0 ? 1 : 12);
                if (sweep > 0) yield* TestClock.adjust(5_000);
              }),
          },
          3,
        );
        // Refused each time (full, then the freed slot kept for this thread between sweeps).
        assert.deepStrictEqual(new Set(later), new Set(["refuse"]));
        assert.strictEqual(sent.length, 1);
        const command = sent[0]!;
        if (command.type !== "message.dispatch") return assert.fail("expected a send");
        assert.deepStrictEqual(command.modelSelection, { instanceId: SECOND, model: MODEL });
      }),
  );

  it.effect("moves only a few threads at a time onto the next account (#3169)", () =>
    Effect.gen(function* () {
      const stoppedAt = (name: string, minutesAgo: number) =>
        armed({
          id: ThreadId.make(name),
          latestRunCompletedAt: DateTime.makeUnsafe(NOW_MS - minutesAgo * MINUTE),
        });
      const { sent } = yield* runSweeps(
        {
          providers: spentMain,
          candidates: [stoppedAt("late", 1), stoppedAt("early", 9), stoppedAt("middle", 5)],
          live: [{ id: "busy", instanceId: SECOND }],
        },
        1,
      );
      // Three live at most: the one there already and the two that stopped first.
      assert.deepStrictEqual(
        sent.map((command) => ("threadId" in command ? command.threadId : null)),
        [ThreadId.make("early"), ThreadId.make("middle")],
      );
    }),
  );
});
