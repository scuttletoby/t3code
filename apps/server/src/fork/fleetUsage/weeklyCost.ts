/**
 * Fork (weekly cap, fork issue 2781): how much of an account's week one full 5-hour window costs,
 * learned from the saved usage readings, and the provider list clients get with that cost on each
 * 5-hour window. Only what goes out to clients carries it: the registry every server decision
 * reads (usage guard, resume at a reset, the readings themselves) keeps the provider's own numbers.
 */
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import type { ServerProvider } from "@t3tools/contracts/server";
import { findParentWeeklyWindow } from "@t3tools/shared/usageLimits";
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Stream from "effect/Stream";
import * as SubscriptionRef from "effect/SubscriptionRef";

import { ProviderRegistry } from "../../provider/ProviderRegistry.ts";
import { forkParked } from "../../serverActivation.ts";
import {
  accountOf,
  type HistoryReading,
  isAccountSwap,
  planOf,
  UsageReadingsHistory,
} from "../../usage/UsageReadingsHistory.ts";

const MINUTE_MS = 60 * 1000;
/** Reset times this close are the same reset (providers jitter). */
const SAME_RESET_MS = 10 * MINUTE_MS;
/** A meter may round down by this much inside one window; a bigger drop is a reset. */
const METER_JITTER = 1;
/** Shorter runs say little: the weekly meter moves in whole points. */
const MIN_RUN_POINTS = 15;
/** A full weekly meter no longer moves, so the readings from here on teach nothing. */
const WEEKLY_FULL = 99.5;
const MIN_RUNS = 5;
const NEWEST_RUNS = 12;
/** Runs that differ more than this (as a share of the cost) are no steady cost: a changed plan. */
const MAX_SPREAD = 0.4;
const RELEARN_MS = 30 * MINUTE_MS;

/** By window id: percent of the week one full window costs. */
export type WeeklyCosts = ReadonlyMap<string, number>;

interface Run {
  readonly segment: number;
  readonly shortReset: number;
  readonly weeklyReset: number;
  readonly fromShort: number;
  readonly fromWeekly: number;
  short: number;
  weekly: number;
}

const quantile = (sorted: ReadonlyArray<number>, share: number) => {
  const at = (sorted.length - 1) * share;
  const low = sorted[Math.floor(at)]!;
  return low + (sorted[Math.ceil(at)]! - low) * (at - Math.floor(at));
};

function steadyCost(runs: ReadonlyArray<Run>): number | undefined {
  const newest = runs.slice(-NEWEST_RUNS);
  const costOf = (some: ReadonlyArray<Run>) =>
    (100 * some.reduce((sum, run) => sum + run.weekly - run.fromWeekly, 0)) /
    some.reduce((sum, run) => sum + run.short - run.fromShort, 0);
  const cost = costOf(newest);
  const each = newest.map((run) => costOf([run])).toSorted((a, b) => a - b);
  const spread = quantile(each, 0.75) - quantile(each, 0.25);
  // The newest runs alone show a plan change before the spread does.
  const drift = Math.abs(costOf(newest.slice(-3)) - cost);
  return cost > 0 && spread <= cost * MAX_SPREAD && drift <= cost * MAX_SPREAD ? cost : undefined;
}

/**
 * What one full 5-hour window of `provider` costs of its week, per window. A run is one stretch of
 * readings inside one 5-hour and one weekly window, so a reset ends it and never counts as negative
 * use. A thin history keeps a previous estimate for this login and plan. Unsteady runs invalidate it.
 */
export function learnWeeklyCosts(
  provider: ServerProvider,
  readings: ReadonlyArray<HistoryReading>,
  previous: WeeklyCosts = new Map(),
): WeeklyCosts {
  const account = accountOf(provider);
  const plan = planOf(provider);
  const changed = readings.findLastIndex(
    (reading) =>
      (reading.account !== undefined && account === undefined) ||
      isAccountSwap(reading, { account }) ||
      (reading.plan !== undefined && reading.plan !== plan),
  );
  const open = new Map<string, Run>();
  const closed = new Map<string, Array<Run>>();
  const close = (id: string) => {
    const run = open.get(id);
    open.delete(id);
    if (run === undefined || run.short - run.fromShort < MIN_RUN_POINTS) return;
    closed.set(id, [...(closed.get(id) ?? []), run]);
  };
  for (const reading of readings.slice(changed + 1)) {
    if (reading.unavailable !== undefined) continue;
    for (const short of reading.windows) {
      if (short.kind !== "session") continue;
      const weekly = findParentWeeklyWindow(provider.driver, reading.windows, short);
      const shortReset = Date.parse(short.resetsAt ?? "");
      const weeklyReset = Date.parse(weekly?.resetsAt ?? "");
      if (
        weekly === undefined ||
        weekly.usedPercent >= WEEKLY_FULL ||
        !Number.isFinite(shortReset) ||
        !Number.isFinite(weeklyReset)
      ) {
        close(short.id);
        continue;
      }
      const run = open.get(short.id);
      if (
        run !== undefined &&
        run.segment === reading.segment &&
        Math.abs(run.shortReset - shortReset) < SAME_RESET_MS &&
        Math.abs(run.weeklyReset - weeklyReset) < SAME_RESET_MS &&
        short.usedPercent >= run.short - METER_JITTER &&
        weekly.usedPercent >= run.weekly - METER_JITTER
      ) {
        run.short = short.usedPercent;
        run.weekly = weekly.usedPercent;
        continue;
      }
      close(short.id);
      open.set(short.id, {
        segment: reading.segment,
        shortReset,
        weeklyReset,
        fromShort: short.usedPercent,
        fromWeekly: weekly.usedPercent,
        short: short.usedPercent,
        weekly: weekly.usedPercent,
      });
    }
  }
  for (const id of open.keys()) close(id);
  // A short or unreadable history is no new evidence. Enough runs with an
  // unsteady ratio, on the other hand, can signal an unlabelled plan change.
  const costs = new Map(previous);
  for (const [id, runs] of closed) {
    if (runs.length < MIN_RUNS) continue;
    const cost = steadyCost(runs);
    if (cost === undefined) costs.delete(id);
    else costs.set(id, Math.round(cost * 10) / 10);
  }
  return costs;
}

/** `provider` as a client gets it: each 5-hour window with its learned cost, if there is one. */
function withWeeklyCosts(provider: ServerProvider, costs: WeeklyCosts | undefined): ServerProvider {
  const limits = provider.usageLimits;
  if (limits === undefined || costs === undefined || costs.size === 0) return provider;
  return {
    ...provider,
    usageLimits: {
      ...limits,
      windows: limits.windows.map((window) => {
        const weeklyCostPercent = costs.get(window.id);
        return window.kind === "session" && weeklyCostPercent !== undefined
          ? { ...window, weeklyCostPercent }
          : window;
      }),
    },
  };
}

const ownerOf = (provider: ServerProvider) =>
  JSON.stringify([provider.driver, accountOf(provider), planOf(provider)]);

type CostsByInstance = ReadonlyMap<
  ProviderInstanceId,
  { readonly owner: string; readonly costs: WeeklyCosts }
>;

const withAllCosts = (providers: ReadonlyArray<ServerProvider>, known: CostsByInstance) =>
  providers.map((provider) => {
    const entry = known.get(provider.instanceId);
    // A provider event can reach a connection before the learner sees the new login.
    return entry?.owner === ownerOf(provider) ? withWeeklyCosts(provider, entry.costs) : provider;
  });

/** The learned costs, kept in memory only: a restart learns them again from the saved readings. */
export class WeeklyWindowCosts extends Context.Service<
  WeeklyWindowCosts,
  { readonly current: SubscriptionRef.SubscriptionRef<CostsByInstance> }
>()("t3/fork/fleetUsage/weeklyCost/WeeklyWindowCosts") {}

const sameCosts = (left: WeeklyCosts | undefined, right: WeeklyCosts) =>
  left !== undefined &&
  left.size === right.size &&
  [...right].every(([id, cost]) => left.get(id) === cost);

/** Learns at start, when an instance's account or plan changes, and every half hour of reads. */
export const layer = Layer.effect(
  WeeklyWindowCosts,
  Effect.gen(function* () {
    const registry = yield* ProviderRegistry;
    const history = yield* UsageReadingsHistory;
    const current = yield* SubscriptionRef.make<CostsByInstance>(new Map());
    const learned = new Map<ProviderInstanceId, { readonly of: string; readonly atMs: number }>();

    const learn = Effect.fn("WeeklyWindowCosts.learn")(function* (provider: ServerProvider) {
      const nowMs = yield* Clock.currentTimeMillis;
      const owner = ownerOf(provider);
      const last = learned.get(provider.instanceId);
      if (last?.of === owner && Math.abs(nowMs - last.atMs) < RELEARN_MS) return;
      learned.set(provider.instanceId, { of: owner, atMs: nowMs });
      const entry = (yield* SubscriptionRef.get(current)).get(provider.instanceId);
      const previous = entry?.owner === owner ? entry.costs : undefined;
      const readings = yield* history
        .readings(provider.instanceId)
        .pipe(Effect.orElseSucceed(() => []));
      const costs = learnWeeklyCosts(provider, readings, previous);
      if (sameCosts(previous, costs)) return;
      yield* SubscriptionRef.update(current, (all) =>
        new Map(all).set(provider.instanceId, { owner, costs }),
      );
    });

    yield* forkParked(
      Effect.gen(function* () {
        const changes = yield* registry.subscribeChanges;
        const first = yield* registry.getProviders;
        yield* Stream.runForEach(Stream.concat(Stream.make(first), changes), (providers) =>
          Effect.forEach(
            providers.filter((provider) => provider.usageLimits !== undefined),
            learn,
            { discard: true },
          ),
        );
      }),
    );
    return WeeklyWindowCosts.of({ current });
  }),
);

/** `providers` with the costs known now; unchanged on a server wired without the service. */
export const attachWeeklyCosts = Effect.fn("WeeklyWindowCosts.attach")(function* (
  providers: ReadonlyArray<ServerProvider>,
) {
  const costs = yield* Effect.serviceOption(WeeklyWindowCosts);
  if (Option.isNone(costs)) return providers;
  return withAllCosts(providers, yield* SubscriptionRef.get(costs.value.current));
});

/** The registry a client connection reads: the same one, its provider lists with the costs on. */
export const layerClientRegistry = Layer.effect(
  ProviderRegistry,
  Effect.gen(function* () {
    const registry = yield* ProviderRegistry;
    const costs = yield* Effect.serviceOption(WeeklyWindowCosts);
    if (Option.isNone(costs)) return registry;
    const { current } = costs.value;
    const attach = (providers: ReadonlyArray<ServerProvider>) =>
      Effect.map(SubscriptionRef.get(current), (known) => withAllCosts(providers, known));
    const relearned = SubscriptionRef.changes(current).pipe(
      Stream.drop(1),
      Stream.mapEffect(() => registry.getProviders),
    );
    return ProviderRegistry.of({
      ...registry,
      getProviders: Effect.flatMap(registry.getProviders, attach),
      refresh: Effect.fn("ProviderRegistry.refresh")((driver) =>
        Effect.flatMap(registry.refresh(driver), attach),
      ),
      refreshInstance: Effect.fn("ProviderRegistry.refreshInstance")((id) =>
        Effect.flatMap(registry.refreshInstance(id), attach),
      ),
      reloadSecretsAndRefresh: Effect.fn("ProviderRegistry.reloadSecretsAndRefresh")((id) =>
        Effect.flatMap(registry.reloadSecretsAndRefresh(id), attach),
      ),
      refreshWorkspaceSnapshot: Effect.fn("ProviderRegistry.refreshWorkspaceSnapshot")((input) =>
        Effect.flatMap(registry.refreshWorkspaceSnapshot(input), attach),
      ),
      streamChanges: Stream.merge(registry.streamChanges, relearned).pipe(Stream.mapEffect(attach)),
      subscribeChanges: Effect.map(registry.subscribeChanges, Stream.mapEffect(attach)),
    });
  }),
);
