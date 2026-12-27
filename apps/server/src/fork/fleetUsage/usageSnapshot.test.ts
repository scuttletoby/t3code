/**
 * Fork (fleet usage, fork issue 1146): this machine's own accounts as it reports them over a link.
 * The same account hashes the same on every machine; no e-mail or fingerprint leaves the machine;
 * a source that cannot be read gives nothing, and a server with no source reports no usage.
 */
// oxlint-disable-next-line effecttsgo/node-builtin-import -- reads the file the server wrote.
import * as NodeFS from "node:fs";
// oxlint-disable-next-line effecttsgo/node-builtin-import -- reads the file the server wrote.
import * as NodePath from "node:path";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { type ServerProviderUsageLimits } from "@t3tools/contracts/providerUsageLimits";
import { type ServerProvider } from "@t3tools/contracts/server";
import { DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";
import { describe, expect, it } from "@effect/vitest";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";
import * as SubscriptionRef from "effect/SubscriptionRef";
import * as TestClock from "effect/testing/TestClock";

import * as ServerConfig from "../../config.ts";
import { ProviderRegistry } from "../../provider/ProviderRegistry.ts";
import {
  DEFAULT_PACING,
  type InstancePace,
  make as makePacer,
  paceInstance,
  UsagePacer,
} from "../../usage/UsagePacer.ts";
import { type HistoryReading, UsageReadingsHistory } from "../../usage/UsageReadingsHistory.ts";
import { mergeFleet } from "./fleetMerge.ts";
import { paceFileContents, USAGE_PACE_FILE, writeOnUsageReads } from "./usagePace.ts";
import {
  accountKey,
  type FleetUsageSource,
  type FleetUsageSourceAccount,
  providerSource,
  readSnapshot,
} from "./usageSnapshot.ts";
import {
  attachWeeklyCosts,
  layer as weeklyCostLayer,
  layerClientRegistry,
  learnWeeklyCosts,
  WeeklyWindowCosts,
} from "./weeklyCost.ts";

const limits = (over: Partial<ServerProviderUsageLimits> = {}): ServerProviderUsageLimits => ({
  checkedAt: "2026-11-27T11:59:00.000Z",
  windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 25 }],
  ...over,
});

const account = (over: Partial<FleetUsageSourceAccount> = {}): FleetUsageSourceAccount => ({
  driver: "claudeAgent",
  identity: "claudeAgent:someone@example.test",
  base: "claudeAgent:someone@example.test",
  local: "claude-main",
  name: "Claude",
  plan: "Max",
  limits: limits(),
  ...over,
});

const source = (
  accounts: ReadonlyArray<FleetUsageSourceAccount>,
  over: Partial<FleetUsageSource> = {},
): FleetUsageSource => ({
  id: "fake",
  present: Effect.succeed(true),
  read: Effect.succeed(accounts),
  ...over,
});

describe("usage snapshot", () => {
  it.effect("hashes the same account the same on two machines, and leaks no id", () =>
    Effect.gen(function* () {
      const fingerprint = limits({ credentialFingerprint: "fp-secret-value" });
      const machineA = yield* readSnapshot([source([account({ limits: fingerprint })])]);
      const machineB = yield* readSnapshot([
        source([account({ local: "claude-other-instance", name: "Claude (laptop)" })]),
      ]);
      expect(machineA?.accounts[0]?.key).toBe(machineB?.accounts[0]?.key);
      expect(machineA?.accounts[0]?.shared).toBe(true);
      const text = JSON.stringify(machineA);
      expect(text).not.toContain("someone@example.test");
      expect(text).not.toContain("fp-secret-value");
      expect(text).not.toContain("claude-main");
    }),
  );

  it.effect("marks an account without a stable id as this machine's only", () =>
    Effect.gen(function* () {
      const shot = yield* readSnapshot([source([account({ identity: null })])]);
      expect(shot?.accounts[0]?.shared).toBe(false);
      expect(shot?.accounts[0]?.key).toBe(accountKey({ identity: null, local: "claude-main" }));
      expect(shot?.accounts[0]?.key).not.toBe(accountKey(account()));
    }),
  );

  it.effect("gives the provider's reason and no windows when it reports no limits", () =>
    Effect.gen(function* () {
      const shot = yield* readSnapshot([
        source([
          account({
            limits: limits({ windows: [], unavailable: { reason: "probeFailed" } }),
          }),
        ]),
      ]);
      expect(shot?.accounts[0]).toMatchObject({
        windows: [],
        unavailable: "The provider's limits could not be read.",
      });
    }),
  );

  it.effect("keeps the other sources when one fails, and one account found twice once", () =>
    Effect.gen(function* () {
      const older = account({ limits: limits({ checkedAt: "2026-11-27T11:00:00.000Z" }) });
      const shot = yield* readSnapshot([
        source([], { read: Effect.die("broken") }),
        source([older]),
        source([account()]),
      ]);
      expect(shot?.accounts).toHaveLength(1);
      expect(shot?.accounts[0]?.checkedAt).toBe("2026-11-27T11:59:00.000Z");
    }),
  );

  it.effect("keeps a provider's learned cost when a newer hub read wins on the same plan", () =>
    Effect.gen(function* () {
      const known = account({
        limits: limits({ windows: [{ ...limits().windows[0]!, weeklyCostPercent: 16 }] }),
      });
      const newer = limits({ checkedAt: "2026-11-27T12:00:00.000Z" });
      for (const plan of ["Max", "Pro"]) {
        const hub = account({ limits: newer, plan });
        for (const entries of [
          [known, hub],
          [hub, known],
        ]) {
          const shot = yield* readSnapshot([source(entries)]);
          expect(shot?.accounts[0]?.checkedAt).toBe(newer.checkedAt);
          expect(shot?.accounts[0]?.windows[0]?.weeklyCostPercent).toBe(
            plan === "Max" ? 16 : undefined,
          );
        }
      }
    }),
  );

  // One Codex login whose workspace only one machine has read yet (Codex reports it only from a
  // successful limits read): is it one account, as upstream's Limits key it, or two?
  it.effect("counts one login once when only one machine reports its workspace", () =>
    Effect.gen(function* () {
      const codex = (over: Partial<FleetUsageSourceAccount>) =>
        account({ driver: "codex", base: "codex:dev@example.test", name: "Codex", ...over });
      const machineA = yield* readSnapshot([
        source([codex({ identity: "codex:dev@example.test:ws-1", local: "codex-a" })]),
      ]);
      const machineB = yield* readSnapshot([
        source([
          codex({
            identity: "codex:dev@example.test",
            local: "codex-b",
            limits: limits({ windows: [], unavailable: { reason: "probeFailed" } }),
          }),
        ]),
      ]);
      const NOW = Date.parse("2026-11-27T12:00:00Z");
      const round = (id: string, shot: typeof machineA) => ({
        environmentId: id as never,
        label: id,
        here: id === "a",
        now: { _tag: "answered" as const, snapshot: shot },
        last: { snapshot: shot!, receivedAt: NOW },
      });
      const answer = mergeFleet({
        answeredAt: NOW,
        linked: true,
        machines: [round("a", machineA), round("b", machineB)],
      });
      expect(answer.accounts).toHaveLength(1);
      expect(answer.accounts[0]?.machines.map((machine) => machine.label)).toEqual(["a", "b"]);
      expect(answer.accounts[0]?.state).toBe("known");
      expect(JSON.stringify([machineA, machineB])).not.toContain("dev@example.test");
    }),
  );

  // On one machine: a provider and a hub report the same login, one without the workspace.
  it.effect("keeps one login once on a machine when one source has no workspace", () =>
    Effect.gen(function* () {
      const withWorkspace = account({ identity: "claudeAgent:someone@example.test:org-1" });
      const shot = yield* readSnapshot([source([withWorkspace]), source([account()])]);
      expect(shot?.accounts).toHaveLength(1);
      expect(shot?.accounts[0]?.key).toBe(accountKey(withWorkspace));
    }),
  );

  // Two workspaces of one login are known: which one a report without a workspace belongs to is
  // not known, so (as upstream's Limits) it is shown for this machine only.
  it.effect("does not guess the workspace when the login has two", () =>
    Effect.gen(function* () {
      const shot = yield* readSnapshot([
        source([
          account({ identity: "claudeAgent:someone@example.test:org-1", local: "one" }),
          account({ identity: "claudeAgent:someone@example.test:org-2", local: "two" }),
          account({ local: "three" }),
        ]),
      ]);
      expect(shot?.accounts).toHaveLength(3);
      expect(shot?.accounts.filter((reading) => !reading.shared)).toHaveLength(1);
    }),
  );

  it.effect("reports no usage on a server with none of the sources", () =>
    Effect.gen(function* () {
      expect(yield* readSnapshot()).toBeNull();
      expect(yield* readSnapshot([source([], { present: Effect.succeed(false) })])).toBeNull();
    }),
  );

  it.effect("names a provider as it shows it, with its plan", () =>
    Effect.gen(function* () {
      const provider = {
        instanceId: "codex-work",
        driver: "codex",
        displayName: "Codex (work)",
        enabled: true,
        installed: true,
        status: "ready",
        availability: "available",
        auth: { status: "authenticated", email: "dev@example.test", label: "Plus" },
        usageLimits: limits(),
      } as unknown as ServerProvider;
      const accounts = yield* providerSource.read.pipe(
        Effect.provideService(ProviderRegistry, {
          getProviders: Effect.succeed([provider]),
        } as never),
      );
      expect(accounts).toHaveLength(1);
      expect(accounts[0]).toMatchObject({
        driver: "codex",
        name: "Codex (work)",
        plan: "Plus",
        identity: "codex:dev@example.test",
        base: "codex:dev@example.test",
      });
    }),
  );
});

describe("usage-pace.json", () => {
  const NOW_MS = Date.parse("2026-11-27T12:00:00.000Z");
  const DAY_MS = 24 * 60 * 60 * 1000;
  /** A weekly window with a quarter of it gone. */
  const weekly = (usedPercent: number) => ({
    id: "seven_day",
    kind: "weekly" as const,
    label: "Weekly",
    usedPercent,
    resetsAt: DateTime.formatIso(DateTime.makeUnsafe(NOW_MS + 5.25 * DAY_MS)),
    windowDurationMins: 7 * 24 * 60,
  });
  const claude = (checkedAt: string, usedPercent: number) =>
    ({
      instanceId: "claude-main",
      driver: "claudeAgent",
      enabled: true,
      installed: true,
      status: "ready",
      checkedAt,
      auth: { status: "authenticated", email: "someone@example.test" },
      usageLimits: { checkedAt, windows: [weekly(usedPercent)] },
    }) as unknown as ServerProvider;
  const paceOf = (provider: ServerProvider): InstancePace =>
    paceInstance({
      instanceId: provider.instanceId,
      provider,
      history: [],
      pacing: DEFAULT_PACING,
      nowMs: NOW_MS,
      staleAfterMs: 30 * 60 * 1000,
    });

  it("gives a read of 50% used with a quarter of the window gone as 25 points ahead", () => {
    const provider = claude("2026-11-27T11:59:00.000Z", 50);
    const file = paceFileContents([provider], [paceOf(provider)], NOW_MS);
    expect(file.accounts).toHaveLength(1);
    expect(file.accounts[0]).toMatchObject({
      key: accountKey({ identity: "claudeAgent:someone@example.test", local: "claude-main" }),
      driver: "claudeAgent",
      standing: "ahead",
      checkedAt: "2026-11-27T11:59:00.000Z",
    });
    const [window] = file.accounts[0]!.windows;
    expect(window).toMatchObject({ id: "seven_day", verdict: "ahead", usedPercent: 50 });
    expect(window!.elapsedPercent).toBeCloseTo(25, 9);
    expect(window!.aheadPoints).toBeCloseTo(25, 9);
    const text = JSON.stringify(file);
    expect(text).not.toContain("someone@example.test");
    expect(text).not.toContain("claude-main");
  });

  it.effect("rewrites the file at each new usage read and not at another provider change", () => {
    const read = claude("2026-11-27T11:58:00.000Z", 10);
    const statusOnly = { ...read, status: "warning" } as ServerProvider;
    const nextRead = claude("2026-11-27T11:59:00.000Z", 12);
    // The real pacer, with no history: it reads the snapshot the stream is at.
    let current: ReadonlyArray<ServerProvider> = [];
    let paced = 0;
    const pacer = Layer.succeed(
      UsagePacer,
      makePacer({
        getProviders: Effect.sync(() => {
          paced += 1;
          return current;
        }),
        readings: () => Effect.succeed([]),
        getSettings: Effect.succeed(DEFAULT_SERVER_SETTINGS),
      }),
    );
    const snapshots = Stream.make([read], [statusOnly], [nextRead]).pipe(
      Stream.tap((providers) => Effect.sync(() => (current = providers))),
    );
    return Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const config = yield* ServerConfig.ServerConfig;
      yield* writeOnUsageReads(snapshots);
      expect(paced).toBe(2);
      const written = JSON.parse(
        NodeFS.readFileSync(NodePath.join(config.stateDir, USAGE_PACE_FILE), "utf8"),
      );
      expect(written.accounts).toHaveLength(1);
      expect(written.accounts[0].windows[0].usedPercent).toBe(12);
    }).pipe(
      Effect.provide(
        Layer.mergeAll(
          pacer,
          ServerConfig.layerTest(process.cwd(), { prefix: "t3-usage-pace-" }).pipe(
            Layer.provideMerge(NodeServices.layer),
          ),
        ),
      ),
    );
  });
});

describe("weekly cost of a 5-hour window", () => {
  const START = Date.parse("2026-12-01T00:00:00Z");
  const HOUR_MS = 3_600_000;
  const at = (ms: number) => DateTime.formatIso(DateTime.makeUnsafe(ms));
  /**
   * Readings of `count` 5-hour windows, each used up to `top` at `cost` of the week per full window.
   * The weekly meter runs on over the 5-hour resets and starts again when it would pass 100.
   */
  const windowsOf = (
    count: number,
    cost: number,
    { from = 0, top = 80, plan = "Pro" as string | undefined } = {},
  ): ReadonlyArray<HistoryReading> => {
    let week = 0;
    let weekly = 0;
    return Array.from({ length: count }, (_, index) => {
      if (weekly + (top * cost) / 100 > 100) {
        week += 1;
        weekly = 0;
      }
      const base = weekly;
      weekly += (top * cost) / 100;
      const start = START + (from + index) * 5 * HOUR_MS;
      return [0, top / 2, top].map((used, step) => ({
        checkedAt: at(start + step * HOUR_MS),
        ...(plan === undefined ? {} : { plan }),
        segment: 0,
        windows: [
          {
            id: "gemini-5h",
            kind: "session" as const,
            label: "Session",
            usedPercent: used,
            resetsAt: at(start + 5 * HOUR_MS),
          },
          {
            id: "gemini-weekly",
            kind: "weekly" as const,
            label: "Weekly",
            usedPercent: base + (used * cost) / 100,
            resetsAt: at(START + (from + week + 1) * 168 * HOUR_MS),
          },
          // Another bucket's week, which moves on its own.
          { id: "3p-weekly", kind: "weekly" as const, label: "3p Weekly", usedPercent: used },
        ],
      }));
    }).flat();
  };
  const provider = {
    instanceId: "antigravity",
    driver: "antigravity",
    enabled: true,
    installed: true,
    auth: { status: "authenticated", label: "Pro" },
    usageLimits: {
      checkedAt: at(START),
      windows: [
        { id: "gemini-5h", kind: "session", label: "Session", usedPercent: 0 },
        { id: "gemini-weekly", kind: "weekly", label: "Weekly", usedPercent: 97 },
      ],
    },
  } as unknown as ServerProvider;
  const costOf = (readings: ReadonlyArray<HistoryReading>) =>
    learnWeeklyCosts(provider, readings).get("gemini-5h");

  it("learns it over 5-hour and weekly resets, and not from too few windows", () => {
    expect(costOf(windowsOf(12, 25))).toBe(25);
    expect(costOf(windowsOf(4, 25))).toBeUndefined();
    expect(costOf([])).toBeUndefined();
    expect(
      costOf(windowsOf(12, 25).map((reading) => ({ ...reading, account: "previous" }))),
    ).toBeUndefined();
  });

  it("starts again after a plan change, named by the provider or only seen in the numbers", () => {
    const change = (count: number, plan: string | undefined) => [
      ...windowsOf(12, 25, plan === undefined ? { plan } : { plan: "Free" }),
      ...windowsOf(count, 5, { from: 12, plan }),
    ];
    expect(costOf(change(4, "Pro"))).toBeUndefined();
    expect(costOf(change(5, "Pro"))).toBe(5);
    expect(costOf(change(3, undefined))).toBeUndefined();
    expect(costOf(change(12, undefined))).toBe(5);
  });

  const costServices = (
    changes: Stream.Stream<ReadonlyArray<ServerProvider>>,
    readings: () => ReadonlyArray<HistoryReading>,
  ) => {
    const raw = ProviderRegistry.of({
      getProviders: Effect.succeed([provider]),
      refreshInstance: () => Effect.succeed([provider]),
      refresh: () => Effect.succeed([{ ...provider, auth: { ...provider.auth, label: "Free" } }]),
      reloadSecretsAndRefresh: () =>
        Effect.succeed([{ ...provider, auth: { ...provider.auth, email: "other@example.test" } }]),
      streamChanges: Stream.empty,
      subscribeChanges: Effect.succeed(changes),
    } as unknown as ProviderRegistry["Service"]);
    return weeklyCostLayer.pipe(
      Layer.provideMerge(
        Layer.mergeAll(
          Layer.succeed(ProviderRegistry, raw),
          Layer.succeed(
            UsageReadingsHistory,
            UsageReadingsHistory.of({
              record: () => Effect.void,
              readings: () => Effect.sync(readings),
              readingsOfAccount: () => Effect.succeed([]),
              compact: Effect.void,
            }),
          ),
        ),
      ),
    );
  };

  it.effect("keeps a cost through a thin history read and drops it on a plan or login change", () =>
    Effect.gen(function* () {
      const changed = { ...provider, auth: { ...provider.auth, label: "Free" } };
      const other = { ...provider, auth: { ...provider.auth, email: "other@example.test" } };
      const done = yield* Deferred.make<void>();
      const changes = Stream.concat(
        Stream.fromEffect(TestClock.adjust(31 * 60_000).pipe(Effect.as([provider]))),
        Stream.fromEffectDrain(Deferred.succeed(done, undefined)),
      );
      let reads = 0;
      const services = costServices(changes, () => windowsOf(++reads === 1 ? 12 : 1, 25));
      yield* Effect.gen(function* () {
        yield* Deferred.await(done);
        const [current, nextPlan, nextLogin] = yield* attachWeeklyCosts([provider, changed, other]);
        expect(reads).toBe(2);
        expect(nextPlan?.usageLimits?.windows[0]?.weeklyCostPercent).toBeUndefined();
        expect(nextLogin?.usageLimits?.windows[0]?.weeklyCostPercent).toBeUndefined();
        expect(current?.usageLimits?.windows[0]?.weeklyCostPercent).toBe(25);
      }).pipe(Effect.provide(services));
    }),
  );

  it.effect("reaches clients only: the registry the server decides on stays as reported", () =>
    Effect.gen(function* () {
      const services = costServices(Stream.empty, () => windowsOf(12, 25));
      yield* Effect.gen(function* () {
        const costs = yield* WeeklyWindowCosts;
        const client = yield* ProviderRegistry.pipe(Effect.provide(layerClientRegistry));
        // A client that connected before the cost was learned gets it without a new reading.
        const [sent] = yield* client.streamChanges.pipe(
          Stream.merge(Stream.fromEffect(client.getProviders)),
          Stream.filter((list) => list[0]?.usageLimits?.windows[0]?.weeklyCostPercent === 25),
          Stream.take(1),
          Stream.runCollect,
        );
        expect(sent?.[0]?.usageLimits?.windows[1]).toEqual(provider.usageLimits?.windows[1]);
        expect((yield* SubscriptionRef.get(costs.current)).size).toBe(1);
        expect(yield* (yield* ProviderRegistry).getProviders).toEqual([provider]);
        const snapshot = yield* readSnapshot([providerSource]);
        expect(snapshot?.accounts[0]?.windows[0]?.weeklyCostPercent).toBe(25);
        expect(
          (yield* client.refreshInstance(provider.instanceId))[0]?.usageLimits?.windows[0]
            ?.weeklyCostPercent,
        ).toBe(25);
        expect(
          (yield* client.refresh())[0]?.usageLimits?.windows[0]?.weeklyCostPercent,
        ).toBeUndefined();
        expect(
          (yield* client.reloadSecretsAndRefresh())[0]?.usageLimits?.windows[0]?.weeklyCostPercent,
        ).toBeUndefined();
      }).pipe(Effect.provide(services));
    }),
  );
});
