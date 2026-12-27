// oxlint-disable effecttsgo/node-builtin-import -- a synchronous hash inside a pure mapping; the readers of this file may run without the Digest service.
/**
 * Fork (fleet usage, fork issue 1146): this machine's own accounts, ids hashed, for its
 * `t3_environment_read` answer. A new kind of usage (the Antigravity usage command,
 * fork/antigravityUsage) joins as one more entry in `FLEET_USAGE_SOURCES`.
 */
import * as NodeCrypto from "node:crypto";

import { PROVIDER_DISPLAY_NAMES } from "@t3tools/contracts/model";
import { type ServerProviderUsageLimits } from "@t3tools/contracts/providerUsageLimits";
import { type ServerProvider } from "@t3tools/contracts/server";
import { ForkUsageReading, type ForkUsageSnapshot } from "@t3tools/contracts/settings";
import {
  providerAccountIdentity,
  providersWithLimits,
  withKnownWeeklyCosts,
} from "@t3tools/shared/usageLimits";
import * as Clock from "effect/Clock";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

import { ProviderRegistry } from "../../provider/ProviderRegistry.ts";
import { UsageLimitSources } from "../../usage/UsageLimitSources.ts";
import { sharedKeyResolver } from "./fleetMerge.ts";
import { attachWeeklyCosts } from "./weeklyCost.ts";

/** One account a source found, before its id is hashed. Nothing here leaves the machine. */
export interface FleetUsageSourceAccount {
  readonly driver: string;
  /**
   * The account's stable id, the same on every machine that uses it (driver and e-mail, or the
   * credential fingerprint, with the workspace), in upstream's Limits format; `null` when the
   * provider gives none, so the account is shown for this machine only.
   */
  readonly identity: string | null;
  /** `identity` without the workspace (equal to it when none is reported); `null` with it. */
  readonly base: string | null;
  /** Names the account on this machine when `identity` is `null` (the instance id). */
  readonly local: string;
  readonly name: string;
  readonly plan?: string | undefined;
  readonly limits: ServerProviderUsageLimits;
}

export interface FleetUsageSource {
  /** For the log only. */
  readonly id: string;
  /** Reads the source's services only if they are there; never fails. */
  readonly read: Effect.Effect<ReadonlyArray<FleetUsageSourceAccount>>;
  /** Whether this machine has the source at all; a machine with none leaves `usage` out. */
  readonly present: Effect.Effect<boolean>;
}

/** One source's read; longer, and it gives nothing for this read. */
const SOURCE_READ_TIMEOUT = Duration.seconds(2);

const driverName = (driver: string) =>
  (PROVIDER_DISPLAY_NAMES as Record<string, string | undefined>)[driver] ?? driver;

/** Upstream's Limits account key (packages/shared/src/usageLimits.ts `accountKey`), with workspace. */
const hubIdentity = (account: {
  readonly driver: string;
  readonly email?: string | undefined;
  readonly workspaceId?: string | undefined;
  readonly usageLimits: ServerProviderUsageLimits;
}): Pick<FleetUsageSourceAccount, "identity" | "base"> => {
  const email = account.email?.trim().toLowerCase();
  const base = email
    ? `${account.driver}:${email}`
    : account.usageLimits.credentialFingerprint
      ? `${account.driver}:credential:${account.usageLimits.credentialFingerprint}`
      : null;
  if (base === null) return { identity: null, base: null };
  return { identity: account.workspaceId ? `${base}:${account.workspaceId}` : base, base };
};

/** A provider's stable account id and base, as `FleetUsageSourceAccount` holds them. */
export const providerIdentity = (
  provider: ServerProvider,
): Pick<FleetUsageSourceAccount, "identity" | "base"> => {
  const identity = providerAccountIdentity(provider);
  if (identity === null) return { identity: null, base: null };
  return {
    identity: identity.workspaceId ? `${identity.base}:${identity.workspaceId}` : identity.base,
    base: identity.base,
  };
};

/** The providers this machine runs, as its Limits show them (`providersWithLimits`). */
export const providerSource: FleetUsageSource = {
  id: "providers",
  present: Effect.map(Effect.serviceOption(ProviderRegistry), Option.isSome),
  read: Effect.gen(function* () {
    const registry = yield* Effect.serviceOption(ProviderRegistry);
    if (Option.isNone(registry)) return [];
    const providers: ReadonlyArray<ServerProvider> = yield* attachWeeklyCosts(
      yield* registry.value.getProviders,
    );
    return providersWithLimits(providers).flatMap((provider) => {
      const limits = provider.usageLimits;
      if (limits === undefined) return [];
      return [
        {
          driver: provider.driver,
          ...providerIdentity(provider),
          local: provider.instanceId,
          name: provider.displayName?.trim() || driverName(provider.driver),
          plan: provider.auth.label?.trim() || undefined,
          limits,
        },
      ];
    });
  }),
};

/** The usage hubs this machine reads (`usageLimitSources`), each account named by its hub. */
const hubSource: FleetUsageSource = {
  id: "hubs",
  present: Effect.map(Effect.serviceOption(UsageLimitSources), Option.isSome),
  read: Effect.gen(function* () {
    const sources = yield* Effect.serviceOption(UsageLimitSources);
    if (Option.isNone(sources)) return [];
    const snapshots = yield* sources.value.current;
    return snapshots.flatMap((source) =>
      source.accounts.map((account) => ({
        driver: account.driver,
        ...hubIdentity(account),
        local: `${source.id}:${account.id}`,
        name: `${driverName(account.driver)} (${source.label})`,
        plan: account.plan,
        limits: account.usageLimits,
      })),
    );
  }),
};

/** Every source of this machine's usage. One more provider source is one more entry. */
const FLEET_USAGE_SOURCES: ReadonlyArray<FleetUsageSource> = [providerSource, hubSource];

/** Never the id itself: a hash, the same on every machine for the same account. */
export const accountKey = (account: Pick<FleetUsageSourceAccount, "identity" | "local">) =>
  NodeCrypto.createHash("sha256")
    .update(
      account.identity === null
        ? `t3-fleet-usage-local\n${account.local}`
        : `t3-fleet-usage\n${account.identity}`,
    )
    .digest("hex")
    .slice(0, 32);

const unavailableReason = (limits: ServerProviderUsageLimits): string | undefined => {
  if (limits.unavailable?.reason === "unsupported")
    return limits.unavailable.message ?? "This account has no subscription limits.";
  if (limits.unavailable?.reason === "probeFailed")
    return limits.unavailable.message ?? "The provider's limits could not be read.";
  return limits.windows.length === 0 ? "The provider reports no limits for it." : undefined;
};

const isReading = Schema.is(ForkUsageReading);

const toReading = (account: FleetUsageSourceAccount): ForkUsageReading => {
  const unavailable = unavailableReason(account.limits);
  return {
    key: accountKey(account),
    shared: account.identity !== null,
    ...(account.identity !== null && account.base !== null
      ? { base: accountKey({ identity: account.base, local: account.local }) }
      : {}),
    driver: account.driver,
    name: account.name,
    ...(account.plan ? { plan: account.plan } : {}),
    checkedAt: account.limits.checkedAt,
    windows: unavailable === undefined ? account.limits.windows : [],
    ...(unavailable === undefined ? {} : { unavailable }),
  };
};

/**
 * This machine's snapshot, or `null` when it has none of the sources (a server wired without
 * them, as in a test): then `usage` is left out of `t3_environment_read`, as on an older build.
 * One account found twice here (a provider and a hub, with or without workspace) is kept once.
 */
export const readSnapshot = Effect.fn("ForkFleetUsage.readSnapshot")(function* (
  sources: ReadonlyArray<FleetUsageSource> = FLEET_USAGE_SOURCES,
) {
  const present = yield* Effect.forEach(sources, (source) => source.present);
  if (!present.some(Boolean)) return null;
  const found = yield* Effect.forEach(
    sources,
    (source) =>
      source.read.pipe(
        Effect.timeoutOption(SOURCE_READ_TIMEOUT),
        Effect.map(Option.getOrElse(() => [])),
        Effect.catchCause((cause) =>
          Effect.logDebug("fleet usage: a source could not be read", source.id, cause).pipe(
            Effect.as([]),
          ),
        ),
      ),
    { concurrency: "unbounded" },
  );
  const byKey = new Map<string, ForkUsageReading>();
  // A reading the schema would refuse is dropped, so it can never fail the whole answer.
  const readings = found.flat().map(toReading).filter(isReading);
  const sharedKey = sharedKeyResolver(readings);
  for (const read of readings) {
    const key = sharedKey(read);
    // No single workspace to join: shown for this machine only, as upstream's Limits do.
    const reading: ForkUsageReading =
      key === null
        ? read.shared
          ? (({ base: _base, ...rest }) => ({ ...rest, shared: false }))(read)
          : read
        : key === read.key
          ? read
          : { ...read, key };
    const seen = byKey.get(reading.key);
    const seenTime = seen === undefined ? Number.NaN : Date.parse(seen.checkedAt);
    const nextTime = Date.parse(reading.checkedAt);
    if (!seen) {
      byKey.set(reading.key, reading);
      continue;
    }
    const newest =
      Number.isFinite(nextTime) && (!Number.isFinite(seenTime) || nextTime > seenTime)
        ? reading
        : seen;
    // Providers precede hubs in FLEET_USAGE_SOURCES, regardless of probe time.
    byKey.set(reading.key, { ...newest, windows: withKnownWeeklyCosts(newest, [seen, reading]) });
  }
  const snapshot: ForkUsageSnapshot = {
    readAt: yield* Clock.currentTimeMillis,
    accounts: [...byKey.values()],
  };
  return snapshot;
});
