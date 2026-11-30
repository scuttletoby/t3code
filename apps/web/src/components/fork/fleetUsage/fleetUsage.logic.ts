/**
 * Fork (fleet usage, fork issues 1146 & 1553): age and fold linked-machine usage readings into the
 * original Usage tab presentations (one deduped list using the original per-provider bars, plus
 * quiet reading notes) and adapt them for the work panel.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  FORK_FLEET_USAGE_STALE_AFTER_MS,
  ProviderDriverKind,
  ProviderInstanceId,
  type EnvironmentId,
  type ForkFleetMachineRef,
  type ForkFleetUsageAccount,
  type ForkFleetUsageAnswer,
  type ServerProvider,
  type ServerProviderUsageLimits,
  type UsageLimitSourceAccount,
  type UsageLimitSourceSnapshot,
} from "@t3tools/contracts";
import {
  type LimitPresentations,
  providerAccountIdentity,
  providersWithLimits,
} from "@t3tools/shared/usageLimits";
import { sha256 } from "@noble/hashes/sha2";
import { bytesToHex } from "@noble/hashes/utils";
import * as Schema from "effect/Schema";

/** The server's last answer and when this client received it (this client's clock, ms). */
export interface ReceivedFleetUsage {
  readonly answer: ForkFleetUsageAnswer;
  readonly receivedAt: number;
}

export interface UsageScope {
  readonly selectedEnvironmentIds: ReadonlySet<EnvironmentId> | null;
  readonly hiddenDrivers: ReadonlySet<ServerProvider["driver"]>;
}

export interface MergedFleetUsage {
  readonly presentations: LimitPresentations;
  readonly notes: ReadonlyMap<string, string>;
}

const agoText = (ms: number) => {
  const minutes = Math.round(ms / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 120) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} d ago`;
};

/** Since it arrived: a refresh (once a minute) was missed, so the answer is a kept one. */
const KEPT_AFTER_MS = 2 * 60_000;

/**
 * The answer as of `now`: each reading's age grows by the time since this client received it (one
 * clock), and past the stale limit an account is unknown, as on the server. So an answer kept after
 * the server stopped answering never shows old numbers as current.
 */
function agedFleetUsage(
  received: ReceivedFleetUsage | null,
  now: number,
): ForkFleetUsageAnswer | null {
  if (received === null) return null;
  const elapsed = Math.max(0, now - received.receivedAt);
  const kept = elapsed >= KEPT_AFTER_MS;
  return {
    ...received.answer,
    accounts: received.answer.accounts.map((account): ForkFleetUsageAccount => {
      // The server's reason was true when it answered; a kept one says how long ago that was.
      if (account.state !== "known")
        return kept && account.reason !== undefined
          ? { ...account, reason: `${account.reason} (as of ${agoText(elapsed)})` }
          : account;
      const ageMs = (account.ageMs ?? 0) + elapsed;
      if (ageMs <= FORK_FLEET_USAGE_STALE_AFTER_MS) return { ...account, ageMs };
      const { readFrom, ageMs: _age, ...rest } = account;
      return {
        ...rest,
        state: "unknown",
        reason: `Last read ${agoText(ageMs)} on ${readFrom?.label ?? "an unnamed machine"}, too old to show.`,
        windows: [],
      };
    }),
  };
}

/**
 * The fleet's accounts in the shape upstream's `LimitAccount` has for the work panel's usage row
 * (`usageAccounts` there), aged to `now`: an unknown account carries its reason as
 * `limits.unavailable`.
 */
export function asLimitAccounts(received: ReceivedFleetUsage | null, now: number) {
  return (agedFleetUsage(received, now)?.accounts ?? []).map((account) => ({
    key: account.key,
    driver: account.driver,
    displayName: account.plan ? `${account.name} · ${account.plan}` : account.name,
    email: undefined,
    limits: {
      windows: account.state === "known" ? account.windows : [],
      ...(account.state === "known"
        ? {}
        : { unavailable: { message: account.reason ?? "No machine has a fresh reading." } }),
    },
  }));
}

const isDriver = Schema.is(ProviderDriverKind);
const EMPTY_NOTES: ReadonlyMap<string, string> = new Map();

const hasUsableWindows = (
  limits: ServerProviderUsageLimits | undefined,
): limits is ServerProviderUsageLimits =>
  limits !== undefined &&
  !limits.needsUsageAccess &&
  limits.unavailable === undefined &&
  limits.windows.length > 0;

function accountBaseKey(
  driver: ServerProvider["driver"],
  email: string | undefined,
  limits?: ServerProviderUsageLimits,
): string | null {
  const normalizedEmail = email?.trim().toLowerCase();
  if (normalizedEmail) return `${driver}:${normalizedEmail}`;
  return limits?.credentialFingerprint
    ? `${driver}:credential:${limits.credentialFingerprint}`
    : null;
}

interface AccountIdentityInput {
  readonly driver: ServerProvider["driver"];
  readonly email?: string | undefined;
  readonly workspaceId?: string | undefined;
  readonly usageLimits?: ServerProviderUsageLimits | undefined;
}

/** Matches upstream's `limitAccountKeyResolver` in `packages/shared/src/usageLimits.ts`. */
function createIdentityResolver(presentations: LimitPresentations) {
  const workspaces = new Map<string, Set<string>>();
  const record = (input: AccountIdentityInput) => {
    const base = accountBaseKey(input.driver, input.email, input.usageLimits);
    if (base && input.workspaceId) {
      workspaces.set(base, (workspaces.get(base) ?? new Set()).add(input.workspaceId));
    }
  };
  for (const presentation of presentations.values()) {
    for (const provider of presentation.serverConfig?.providers ?? []) {
      if (!provider.enabled) continue;
      record({
        driver: provider.driver,
        email: provider.auth.email,
        workspaceId: provider.auth.workspaceId,
        usageLimits: provider.usageLimits,
      });
    }
    for (const source of presentation.serverConfig?.usageLimitSources ?? []) {
      for (const account of source.accounts) record(account);
    }
  }
  return (input: AccountIdentityInput): string | null => {
    const base = accountBaseKey(input.driver, input.email, input.usageLimits);
    if (!base) return null;
    if (input.workspaceId) return `${base}:${input.workspaceId}`;
    const known = workspaces.get(base);
    if (!known) return base;
    return known.size === 1 ? `${base}:${[...known][0]}` : null;
  };
}

/** Matches `apps/server/src/fork/fleetUsage/usageSnapshot.ts` + `fleetMerge.ts`. */
function snapshotKey(
  environmentId: EnvironmentId,
  identity: string | null,
  localId: string,
): string {
  const input =
    identity === null ? `t3-fleet-usage-local\n${localId}` : `t3-fleet-usage\n${identity}`;
  const hash = bytesToHex(sha256(new TextEncoder().encode(input))).slice(0, 32);
  return identity === null ? `${environmentId}:${hash}` : hash;
}

/** Matches upstream's `hubIdentity` for local vs remote hub endpoints. */
function hubIdentity(environmentId: EnvironmentId, source: UsageLimitSourceSnapshot): string {
  const endpoint = source.endpoint;
  const host = endpoint?.match(/^https?:\/\/(\[[\da-f:.]+\]|[^:/?#@]+)(?::\d+)?(?:\/|$)/)?.[1];
  const local =
    !host ||
    host === "localhost" ||
    host === "0.0.0.0" ||
    host === "::" ||
    host === "[::]" ||
    host === "::1" ||
    host === "[::1]" ||
    /^127\./.test(host) ||
    /\.localhost\.*$|^\[::ffff:(?:127\.|7f[\da-f]{2}:)/i.test(host);
  return endpoint && !local ? endpoint : `${environmentId}:${source.id}`;
}

function syntheticInstanceId(prefix: string, key: string): string {
  const digest = bytesToHex(sha256(new TextEncoder().encode(`${prefix}\n${key}`))).slice(0, 32);
  return `${prefix}-${digest}`;
}

function makeSyntheticProvider(input: {
  readonly instanceId: string;
  readonly driver: ServerProvider["driver"];
  readonly displayName: string;
  readonly auth: ServerProvider["auth"];
  readonly checkedAt: string;
  readonly usageLimits: ServerProviderUsageLimits;
}): ServerProvider {
  return {
    instanceId: ProviderInstanceId.make(input.instanceId),
    driver: input.driver,
    displayName: input.displayName,
    enabled: true,
    installed: true,
    version: null,
    status: "ready",
    auth: input.auth,
    checkedAt: input.checkedAt,
    models: [],
    slashCommands: [],
    skills: [],
    usageLimits: input.usageLimits,
  };
}

function isFreshForScope(
  account: ForkFleetUsageAccount,
  selected: ReadonlySet<EnvironmentId> | null | undefined,
): account is ForkFleetUsageAccount & {
  readonly state: "known";
  readonly readFrom: ForkFleetMachineRef;
  readonly ageMs: number;
} {
  return (
    account.state === "known" &&
    account.readFrom !== undefined &&
    account.ageMs !== undefined &&
    account.windows.length > 0 &&
    (!selected || selected.has(account.readFrom.environmentId))
  );
}

interface DirectRef {
  readonly kind: "native" | "hub";
  readonly environmentId: EnvironmentId;
  readonly driver: ServerProvider["driver"];
  readonly key: string;
  readonly snapshotKey: string;
}

interface DirectGroup {
  readonly firstKey: string;
  label: string;
  checkedAtMs: number;
  hasWindows: boolean;
}

/**
 * Fold linked-machine usage readings into upstream's `LimitPresentations` so the original
 * per-provider pooled bars render every account once (freshest reading wins, direct account details
 * and reset-credit controls preserved) and return quiet reading notes keyed by `LimitAccount.key`.
 * When no linked machine exists, returns `presentations` untouched and an empty notes map.
 */
export function mergeFleetPresentations(
  presentations: LimitPresentations,
  received: ReceivedFleetUsage | null,
  now: number,
  scope?: UsageScope,
): MergedFleetUsage {
  const answer = agedFleetUsage(received, now);
  if (!answer?.linked) return { presentations, notes: EMPTY_NOTES };

  const selected = scope?.selectedEnvironmentIds;
  const fleetByKey = new Map<string, ForkFleetUsageAccount>();
  for (const account of answer.accounts) {
    if (!isDriver(account.driver)) continue;
    if (scope?.hiddenDrivers.has(account.driver)) continue;
    if (selected && !account.machines.some((machine) => selected.has(machine.environmentId))) {
      continue;
    }
    fleetByKey.set(account.key, account);
  }

  const resolveKey = createIdentityResolver(presentations);

  // Collect direct entries to match against fleet accounts (exact snapshotKey first, then safe
  // 1-to-1 fallback per (environmentId, driver) when workspace resolution differed between hosts).
  const directRefs: Array<DirectRef> = [];
  for (const [environmentId, presentation] of presentations) {
    for (const provider of providersWithLimits(presentation.serverConfig?.providers ?? [])) {
      const identity = resolveKey({
        driver: provider.driver,
        email: provider.auth.email,
        workspaceId: provider.auth.workspaceId,
        usageLimits: provider.usageLimits,
      });
      // Match server's own provider identity too (in case a single presentation lacks another host's workspace).
      const directId = providerAccountIdentity(provider);
      const rawIdentity =
        identity ??
        (directId === null
          ? null
          : directId.workspaceId
            ? `${directId.base}:${directId.workspaceId}`
            : directId.base);
      directRefs.push({
        kind: "native",
        environmentId,
        driver: provider.driver,
        key: `${environmentId}:${provider.instanceId}`,
        snapshotKey: snapshotKey(environmentId, rawIdentity, provider.instanceId),
      });
    }
    for (const source of presentation.serverConfig?.usageLimitSources ?? []) {
      for (const account of source.accounts) {
        const identity = resolveKey(account);
        directRefs.push({
          kind: "hub",
          environmentId,
          driver: account.driver,
          key: `${environmentId}:${source.id}:${account.id}`,
          snapshotKey: snapshotKey(environmentId, identity, `${source.id}:${account.id}`),
        });
      }
    }
  }

  const matchedFleetKeys = new Set<string>();
  const directMatchByRefKey = new Map<string, ForkFleetUsageAccount>();

  for (const ref of directRefs) {
    const exact = fleetByKey.get(ref.snapshotKey);
    if (exact) {
      directMatchByRefKey.set(ref.key, exact);
      matchedFleetKeys.add(exact.key);
    }
  }

  // Safe 1-to-1 fallback for workspace-less vs workspace-ful reports of the same account on a host.
  const unmatchedDirectByHostDriver = new Map<string, Array<DirectRef>>();
  for (const ref of directRefs) {
    if (directMatchByRefKey.has(ref.key)) continue;
    const bucketKey = `${ref.environmentId}\n${ref.driver}`;
    unmatchedDirectByHostDriver.set(bucketKey, [
      ...(unmatchedDirectByHostDriver.get(bucketKey) ?? []),
      ref,
    ]);
  }
  for (const [bucketKey, refs] of unmatchedDirectByHostDriver) {
    if (refs.length !== 1) continue;
    const ref = refs[0]!;
    const candidates = [...fleetByKey.values()].filter(
      (account) =>
        !matchedFleetKeys.has(account.key) &&
        account.driver === ref.driver &&
        account.machines.some((machine) => machine.environmentId === ref.environmentId),
    );
    if (candidates.length === 1) {
      const candidate = candidates[0]!;
      directMatchByRefKey.set(ref.key, candidate);
      matchedFleetKeys.add(candidate.key);
    }
    void bucketKey;
  }

  // Track merged LimitAccount groups (matching upstream `collectLimitAccounts` iteration order:
  // native providers across all presentations first, then hub accounts) so reading notes key
  // identically to `LimitAccount.key` and reflect the freshest source across direct + fleet.
  const groups = new Map<string, DirectGroup>();
  const recordGroup = (
    rowKey: string,
    firstKey: string,
    label: string,
    checkedAtMs: number,
    usable: boolean,
  ) => {
    if (!usable) return;
    const existing = groups.get(rowKey);
    if (!existing) {
      groups.set(rowKey, { firstKey, label, checkedAtMs, hasWindows: true });
      return;
    }
    if (checkedAtMs > existing.checkedAtMs) {
      existing.label = label;
      existing.checkedAtMs = checkedAtMs;
    }
  };

  // Extra machine memberships to attach to matched native direct accounts (so the popover lists
  // every linked machine that shares the account while keeping the direct provider as winner).
  const extraNativeMachines: Array<{
    readonly machine: ForkFleetMachineRef;
    readonly provider: ServerProvider;
  }> = [];

  // Build updated direct presentations.
  const merged = new Map<
    EnvironmentId,
    {
      readonly entry: { readonly target: { readonly label: string } };
      readonly serverConfig: {
        readonly providers: Array<ServerProvider>;
        readonly usageLimitSources?: ReadonlyArray<UsageLimitSourceSnapshot> | undefined;
      } | null;
    }
  >();

  // Pass 1: native providers (same order as `collectLimitAccounts`).
  const updatedProvidersByEnv = new Map<EnvironmentId, Array<ServerProvider>>();
  const attachedExtraForRow = new Set<string>();

  for (const [environmentId, presentation] of presentations) {
    const envLabel = presentation.entry.target.label;
    const providers = presentation.serverConfig?.providers ?? [];
    const availableSet = new Set(providersWithLimits(providers));
    const nextProviders = providers.map((provider): ServerProvider => {
      if (!availableSet.has(provider) || !provider.usageLimits) return provider;
      const refKey = `${environmentId}:${provider.instanceId}`;
      const fleetAccount = directMatchByRefKey.get(refKey);
      const localCheckedAtMs = Date.parse(provider.usageLimits.checkedAt);
      const localUsable = hasUsableWindows(provider.usageLimits);
      let nextProvider = provider;
      let readingLabel = envLabel;
      let readingCheckedAtMs = Number.isFinite(localCheckedAtMs) ? localCheckedAtMs : now;

      if (fleetAccount && isFreshForScope(fleetAccount, selected)) {
        const fleetCheckedAtMs = now - fleetAccount.ageMs;
        if (!localUsable || fleetCheckedAtMs > readingCheckedAtMs) {
          const checkedAt = new Date(fleetCheckedAtMs).toISOString();
          const { unavailable: _u, needsUsageAccess: _n, ...restLimits } = provider.usageLimits;
          nextProvider = {
            ...provider,
            usageLimits: {
              ...restLimits,
              checkedAt,
              windows: fleetAccount.windows,
            },
          };
          readingLabel = fleetAccount.readFrom.label;
          readingCheckedAtMs = fleetCheckedAtMs;
        }
      }

      const identity = resolveKey({
        driver: nextProvider.driver,
        email: nextProvider.auth.email,
        workspaceId: nextProvider.auth.workspaceId,
        usageLimits: nextProvider.usageLimits,
      });
      const rowKey = identity ?? `${environmentId}:${nextProvider.instanceId}`;
      const usable = hasUsableWindows(nextProvider.usageLimits);
      recordGroup(
        rowKey,
        `${environmentId}:${nextProvider.instanceId}`,
        readingLabel,
        readingCheckedAtMs,
        usable,
      );

      // Attach linked machines not directly connected so the popover's "Signed in" lists them too.
      if (fleetAccount && usable && identity !== null && !attachedExtraForRow.has(rowKey)) {
        attachedExtraForRow.add(rowKey);
        const directEnvIdsForAccount = new Set(
          directRefs
            .filter((r) => r.kind === "native" && directMatchByRefKey.get(r.key) === fleetAccount)
            .map((r) => r.environmentId),
        );
        for (const machine of fleetAccount.machines) {
          if (directEnvIdsForAccount.has(machine.environmentId)) continue;
          if (selected && !selected.has(machine.environmentId)) continue;
          extraNativeMachines.push({
            machine,
            provider: makeSyntheticProvider({
              instanceId: syntheticInstanceId("fork-fleet-peer", fleetAccount.key),
              driver: nextProvider.driver,
              displayName: nextProvider.displayName ?? fleetAccount.name,
              auth: {
                status: "authenticated",
                ...(nextProvider.auth.email ? { email: nextProvider.auth.email } : {}),
                ...(nextProvider.auth.workspaceId
                  ? { workspaceId: nextProvider.auth.workspaceId }
                  : {}),
                ...(nextProvider.auth.label
                  ? { label: nextProvider.auth.label }
                  : fleetAccount.plan
                    ? { label: fleetAccount.plan }
                    : {}),
              },
              checkedAt: nextProvider.usageLimits!.checkedAt,
              usageLimits: {
                checkedAt: nextProvider.usageLimits!.checkedAt,
                ...(nextProvider.usageLimits!.credentialFingerprint
                  ? { credentialFingerprint: nextProvider.usageLimits!.credentialFingerprint }
                  : {}),
                windows: nextProvider.usageLimits!.windows,
              },
            }),
          });
        }
      }

      return nextProvider;
    });
    updatedProvidersByEnv.set(environmentId, nextProviders);
  }

  // Pass 2: hub accounts (same order as `collectLimitAccounts`).
  for (const [environmentId, presentation] of presentations) {
    const envLabel = presentation.entry.target.label;
    const sources = presentation.serverConfig?.usageLimitSources;
    const nextSources = sources?.map((source): UsageLimitSourceSnapshot => ({
      ...source,
      accounts: source.accounts.map((account): UsageLimitSourceAccount => {
        const refKey = `${environmentId}:${source.id}:${account.id}`;
        const fleetAccount = directMatchByRefKey.get(refKey);
        const localCheckedAtMs = Date.parse(account.usageLimits.checkedAt);
        const localUsable = hasUsableWindows(account.usageLimits);
        let nextAccount = account;
        let readingLabel = envLabel;
        let readingCheckedAtMs = Number.isFinite(localCheckedAtMs) ? localCheckedAtMs : now;

        if (fleetAccount && isFreshForScope(fleetAccount, selected)) {
          const fleetCheckedAtMs = now - fleetAccount.ageMs;
          if (!localUsable || fleetCheckedAtMs > readingCheckedAtMs) {
            const checkedAt = new Date(fleetCheckedAtMs).toISOString();
            const { unavailable: _u, needsUsageAccess: _n, ...restLimits } = account.usageLimits;
            nextAccount = {
              ...account,
              usageLimits: {
                ...restLimits,
                checkedAt,
                windows: fleetAccount.windows,
              },
            };
            readingLabel = fleetAccount.readFrom.label;
            readingCheckedAtMs = fleetCheckedAtMs;
          }
        }

        const resolved = resolveKey(nextAccount);
        const hub = resolved ? `${environmentId}:${source.id}` : hubIdentity(environmentId, source);
        const accountKey = `${hub}:${nextAccount.id}${nextAccount.workspaceId ? `:${nextAccount.workspaceId}` : ""}`;
        const rowKey =
          resolved ??
          `${hubIdentity(environmentId, source)}:${nextAccount.id}${nextAccount.workspaceId ? `:${nextAccount.workspaceId}` : ""}`;
        recordGroup(
          rowKey,
          accountKey,
          readingLabel,
          readingCheckedAtMs,
          hasUsableWindows(nextAccount.usageLimits),
        );
        return nextAccount;
      }),
    }));

    merged.set(environmentId, {
      entry: presentation.entry,
      serverConfig:
        presentation.serverConfig === null
          ? null
          : {
              ...presentation.serverConfig,
              providers: updatedProvidersByEnv.get(environmentId) ?? [
                ...presentation.serverConfig.providers,
              ],
              ...(nextSources !== undefined ? { usageLimitSources: nextSources } : {}),
            },
    });
  }

  const ensureEnvProviders = (machine: ForkFleetMachineRef): Array<ServerProvider> => {
    const existing = merged.get(machine.environmentId);
    if (existing) {
      if (existing.serverConfig !== null) return existing.serverConfig.providers;
      const providers: Array<ServerProvider> = [];
      merged.set(machine.environmentId, {
        entry: existing.entry,
        serverConfig: { providers },
      });
      return providers;
    }
    const providers: Array<ServerProvider> = [];
    merged.set(machine.environmentId, {
      entry: { target: { label: machine.label } },
      serverConfig: { providers },
    });
    return providers;
  };

  for (const extra of extraNativeMachines) {
    ensureEnvProviders(extra.machine).push(extra.provider);
  }

  const notes = new Map<string, string>();
  for (const group of groups.values()) {
    if (!group.hasWindows) continue;
    notes.set(
      group.firstKey,
      `on ${group.label}, ${agoText(Math.max(0, now - group.checkedAtMs))}`,
    );
  }

  // Pass 3: fleet-only accounts (present on linked machines, absent from direct presentations).
  for (const account of fleetByKey.values()) {
    if (matchedFleetKeys.has(account.key)) continue;
    if (!isDriver(account.driver)) continue;
    const visibleMachines = selected
      ? account.machines.filter((machine) => selected.has(machine.environmentId))
      : account.machines;

    if (isFreshForScope(account, selected)) {
      const readFrom = account.readFrom;
      const orderedMachines = [
        ...(visibleMachines.some((m) => m.environmentId === readFrom.environmentId)
          ? [readFrom, ...visibleMachines.filter((m) => m.environmentId !== readFrom.environmentId)]
          : visibleMachines.length > 0
            ? visibleMachines
            : [readFrom]),
      ];
      const firstMachine = orderedMachines[0]!;
      const checkedAt = new Date(now - account.ageMs).toISOString();
      const instanceId = syntheticInstanceId("fork-fleet", account.key);
      for (const machine of orderedMachines) {
        ensureEnvProviders(machine).push(
          makeSyntheticProvider({
            instanceId,
            driver: account.driver,
            displayName: account.name,
            auth: {
              status: "authenticated",
              ...(account.plan ? { label: account.plan } : {}),
            },
            checkedAt,
            usageLimits: {
              checkedAt,
              credentialFingerprint: instanceId,
              windows: account.windows,
            },
          }),
        );
      }
      notes.set(
        `${firstMachine.environmentId}:${instanceId}`,
        `on ${readFrom.label}, ${agoText(account.ageMs)}`,
      );
      continue;
    }

    // Unknown/stale fleet-only account: never draw a bar or fake numbers; surface the reason as an
    // upstream LimitNotice on its machine.
    const hostMachine = visibleMachines[0];
    if (!hostMachine) continue;
    const checkedAt = new Date(now).toISOString();
    ensureEnvProviders(hostMachine).push(
      makeSyntheticProvider({
        instanceId: syntheticInstanceId("fork-fleet-unknown", account.key),
        driver: account.driver,
        displayName: account.plan ? `${account.name} · ${account.plan}` : account.name,
        auth: {
          status: "authenticated",
          ...(account.plan ? { label: account.plan } : {}),
        },
        checkedAt,
        usageLimits: {
          checkedAt,
          windows: [],
          unavailable: {
            reason: "probeFailed",
            message: account.reason ?? "No machine has a fresh reading.",
          },
        },
      }),
    );
  }

  return { presentations: merged, notes };
}
