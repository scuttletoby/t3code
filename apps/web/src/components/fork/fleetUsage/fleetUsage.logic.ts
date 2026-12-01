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
  UsageLimitSourceId,
  type EnvironmentId,
  type ForkFleetMachineRef,
  type ForkFleetUsageAccount,
  type ForkFleetUsageAnswer,
  type ForkFleetUsageMachine,
  type ServerProvider,
  type ServerProviderUsageLimits,
  type UsageLimitSourceAccount,
  type UsageLimitSourceSnapshot,
} from "@t3tools/contracts";
import { type LimitPresentations, providersWithLimits } from "@t3tools/shared/usageLimits";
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
  /** Converts client epoch ms to `environmentId`'s clock (for directly-connected non-primary hosts). */
  readonly serverNow?: (environmentId: EnvironmentId, clientNowMs: number) => number;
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

const formatReadingNote = (label: string, ageMs: number | null) =>
  ageMs === null ? `on ${label}` : `on ${label}, ${agoText(Math.max(0, ageMs))}`;

/** Since it arrived: a refresh (once a minute) was missed, so the answer is a kept one. */
const KEPT_AFTER_MS = 2 * 60_000;

/** Synthetic peer entries never beat real direct reports in upstream's timestamp comparisons. */
const SYNTHETIC_PEER_EPOCH = "1970-01-01T00:00:00.000Z";

/**
 * Keep the earliest client arrival time for a given server `answeredAt`, so rereading a server's
 * cached round never resets its elapsed age back to zero.
 */
export function receiveFleetUsage(
  previous: ReceivedFleetUsage | null,
  answer: ForkFleetUsageAnswer,
  receivedAt: number,
): ReceivedFleetUsage {
  if (previous !== null && previous.answer.answeredAt === answer.answeredAt) {
    return { answer, receivedAt: Math.min(previous.receivedAt, receivedAt) };
  }
  return { answer, receivedAt };
}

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
    machines: received.answer.machines.map((machine): ForkFleetUsageMachine => {
      if (machine.state === "answered") return machine;
      return kept && machine.reason !== undefined
        ? { ...machine, reason: `${machine.reason} (as of ${agoText(elapsed)})` }
        : machine;
    }),
    accounts: received.answer.accounts.map((account): ForkFleetUsageAccount => {
      // The server's reason was true when it answered; a kept one says how long ago that was.
      if (account.state !== "known")
        return kept && account.reason !== undefined
          ? { ...account, reason: `${account.reason} (as of ${agoText(elapsed)})` }
          : account;
      // Preserve an unknown reading age instead of fabricating 0 ms ("just now").
      if (account.ageMs === undefined) {
        if (elapsed <= FORK_FLEET_USAGE_STALE_AFTER_MS) return account;
        const { readFrom, ...rest } = account;
        return {
          ...rest,
          state: "unknown",
          reason: `Last read ${agoText(elapsed)} on ${readFrom?.label ?? "an unnamed machine"}, too old to show.`,
          windows: [],
        };
      }
      const ageMs = account.ageMs + elapsed;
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

/** Strictly younger valid age wins; a valid age beats an unknown age; equal ages keep the first. */
const isMoreRecentAge = (candidate: number | null, current: number | null): boolean => {
  if (candidate === null) return false;
  if (current === null) return true;
  return candidate < current;
};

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
  const resolve = (input: AccountIdentityInput): string | null => {
    const base = accountBaseKey(input.driver, input.email, input.usageLimits);
    if (!base) return null;
    if (input.workspaceId) return `${base}:${input.workspaceId}`;
    const known = workspaces.get(base);
    if (!known) return base;
    return known.size === 1 ? `${base}:${[...known][0]}` : null;
  };
  return { resolve, workspaces };
}

/** Matches `apps/server/src/fork/fleetUsage/usageSnapshot.ts` (`accountKey`). */
const hashShared = (identity: string): string =>
  bytesToHex(sha256(new TextEncoder().encode(`t3-fleet-usage\n${identity}`))).slice(0, 32);

const hashLocal = (localId: string): string =>
  bytesToHex(sha256(new TextEncoder().encode(`t3-fleet-usage-local\n${localId}`))).slice(0, 32);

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

type FreshFleetAccount = ForkFleetUsageAccount & {
  readonly state: "known";
  readonly readFrom: ForkFleetMachineRef;
  readonly ageMs: number;
};

function isFreshForScope(
  account: ForkFleetUsageAccount,
  selected: ReadonlySet<EnvironmentId> | null | undefined,
): account is FreshFleetAccount {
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
  readonly envLabel: string;
  readonly driver: ServerProvider["driver"];
  readonly refKey: string;
  readonly rowKey: string;
  readonly base: string | null;
  readonly workspaceId: string | undefined;
  readonly resolvedIdentity: string | null;
  readonly baseHash: string | null;
  readonly exactKey: string | null;
  readonly localFleetKey: string;
  readonly usable: boolean;
  readonly ageMs: number | null;
  readonly windows: ServerProviderUsageLimits["windows"];
}

interface GroupDecision {
  readonly hasUsableDirect: boolean;
  readonly winningWindows: ServerProviderUsageLimits["windows"] | null;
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
  if (!answer?.linked || received === null) return { presentations, notes: EMPTY_NOTES };

  const elapsed = Math.max(0, now - received.receivedAt);
  const hereEnvId = answer.machines.find((machine) => machine.here)?.environmentId;
  const envNowMs = (environmentId: EnvironmentId): number => {
    if (environmentId === hereEnvId && Number.isFinite(answer.answeredAt)) {
      return answer.answeredAt + elapsed;
    }
    return scope?.serverNow ? scope.serverNow(environmentId, now) : now;
  };
  const directAgeMs = (environmentId: EnvironmentId, checkedAt: string): number | null => {
    const parsed = Date.parse(checkedAt);
    if (!Number.isFinite(parsed)) return null;
    return envNowMs(environmentId) - parsed;
  };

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

  const { resolve: resolveKey, workspaces } = createIdentityResolver(presentations);

  // Collect direct entries in upstream `collectLimitAccounts` order (native across all environments
  // first, then hub accounts) with exact keys and common-frame ages.
  const directRefs: Array<DirectRef> = [];
  for (const [environmentId, presentation] of presentations) {
    const envLabel = presentation.entry.target.label;
    for (const provider of providersWithLimits(presentation.serverConfig?.providers ?? [])) {
      if (!provider.usageLimits) continue;
      const base = accountBaseKey(provider.driver, provider.auth.email, provider.usageLimits);
      const workspaceId = provider.auth.workspaceId || undefined;
      const resolvedIdentity = resolveKey({
        driver: provider.driver,
        email: provider.auth.email,
        workspaceId,
        usageLimits: provider.usageLimits,
      });
      const baseHash = base === null ? null : hashShared(base);
      const exactKey = resolvedIdentity !== null ? hashShared(resolvedIdentity) : null;
      const localFleetKey =
        baseHash !== null
          ? `${environmentId}:${baseHash}`
          : `${environmentId}:${hashLocal(provider.instanceId)}`;
      directRefs.push({
        kind: "native",
        environmentId,
        envLabel,
        driver: provider.driver,
        refKey: `${environmentId}:${provider.instanceId}`,
        rowKey: resolvedIdentity ?? `${environmentId}:${provider.instanceId}`,
        base,
        workspaceId,
        resolvedIdentity,
        baseHash,
        exactKey,
        localFleetKey,
        usable: hasUsableWindows(provider.usageLimits),
        ageMs: directAgeMs(environmentId, provider.usageLimits.checkedAt),
        windows: provider.usageLimits.windows,
      });
    }
  }
  for (const [environmentId, presentation] of presentations) {
    const envLabel = presentation.entry.target.label;
    for (const source of presentation.serverConfig?.usageLimitSources ?? []) {
      for (const account of source.accounts) {
        const base = accountBaseKey(account.driver, account.email, account.usageLimits);
        const workspaceId = account.workspaceId || undefined;
        const resolvedIdentity = resolveKey(account);
        const baseHash = base === null ? null : hashShared(base);
        const exactKey = resolvedIdentity !== null ? hashShared(resolvedIdentity) : null;
        const localFleetKey =
          baseHash !== null
            ? `${environmentId}:${baseHash}`
            : `${environmentId}:${hashLocal(`${source.id}:${account.id}`)}`;
        directRefs.push({
          kind: "hub",
          environmentId,
          envLabel,
          driver: account.driver,
          refKey: `${environmentId}:${source.id}:${account.id}`,
          rowKey:
            resolvedIdentity ??
            `${hubIdentity(environmentId, source)}:${account.id}${workspaceId ? `:${workspaceId}` : ""}`,
          base,
          workspaceId,
          resolvedIdentity,
          baseHash,
          exactKey,
          localFleetKey,
          usable: hasUsableWindows(account.usageLimits),
          ageMs: directAgeMs(environmentId, account.usageLimits.checkedAt),
          windows: account.usageLimits.windows,
        });
      }
    }
  }

  // Proven account matching only: exact proven identity first, then compatible workspace match by
  // shared base hash (never guessing across different logins, anonymous slots, or ambiguous workspaces).
  const matchedFleetKeys = new Set<string>();
  const directMatchByRefKey = new Map<string, ForkFleetUsageAccount>();
  const refByRefKey = new Map(directRefs.map((ref) => [ref.refKey, ref]));

  const suppressLocalFleetEcho = (ref: DirectRef) => {
    const local = fleetByKey.get(ref.localFleetKey);
    if (
      local &&
      local.driver === ref.driver &&
      local.machines.every((machine) => machine.environmentId === ref.environmentId)
    ) {
      matchedFleetKeys.add(local.key);
    }
  };

  for (const ref of directRefs) {
    if (ref.resolvedIdentity === null) {
      // Unproven (anonymous slot or ambiguous workspace): never overlay cached fleet windows onto
      // this direct row, and suppress this directly connected host's own local-only cached entry
      // from spawning a duplicate synthetic bar in Pass 3.
      suppressLocalFleetEcho(ref);
      continue;
    }
    const fleetWorkspacesForBase =
      ref.baseHash === null
        ? []
        : answer.accounts.filter(
            (account) =>
              account.driver === ref.driver &&
              account.base === ref.baseHash &&
              account.key !== ref.baseHash,
          );
    const ambiguousBareBase =
      ref.workspaceId === undefined &&
      ref.resolvedIdentity === ref.base &&
      fleetWorkspacesForBase.length > 1;
    if (ambiguousBareBase) {
      suppressLocalFleetEcho(ref);
      continue;
    }
    if (ref.exactKey !== null) {
      const exact = fleetByKey.get(ref.exactKey);
      if (exact && exact.driver === ref.driver) {
        directMatchByRefKey.set(ref.refKey, exact);
        matchedFleetKeys.add(exact.key);
        continue;
      }
    }
    if (ref.base === null || ref.baseHash === null) continue;
    const directWorkspaceCount = workspaces.get(ref.base)?.size ?? 0;

    // Direct has a single workspace for this login; fleet reported the same login without one.
    if (directWorkspaceCount === 1 && ref.resolvedIdentity !== ref.base) {
      const baseOnly = fleetByKey.get(ref.baseHash);
      if (baseOnly && baseOnly.driver === ref.driver && fleetWorkspacesForBase.length === 0) {
        directMatchByRefKey.set(ref.refKey, baseOnly);
        matchedFleetKeys.add(baseOnly.key);
      }
      continue;
    }

    // Direct has no workspace for this login; fleet has exactly one workspace for the same base.
    if (ref.workspaceId === undefined && directWorkspaceCount === 0) {
      const fleetForBase = answer.accounts.filter(
        (account) => account.driver === ref.driver && account.base === ref.baseHash,
      );
      if (fleetForBase.length === 1) {
        const candidate = fleetByKey.get(fleetForBase[0]!.key);
        if (candidate) {
          directMatchByRefKey.set(ref.refKey, candidate);
          matchedFleetKeys.add(candidate.key);
        }
      }
    }
  }

  // Decide the winning reading per pooled account row before building presentations so direct
  // timestamps stay intact for upstream reset-credit, plan, and redemption selection.
  const refsByRowKey = new Map<string, Array<DirectRef>>();
  for (const ref of directRefs) {
    refsByRowKey.set(ref.rowKey, [...(refsByRowKey.get(ref.rowKey) ?? []), ref]);
  }
  const decisionByRowKey = new Map<string, GroupDecision>();
  const noteByRowKey = new Map<string, string>();

  for (const [rowKey, refs] of refsByRowKey) {
    let bestDirect: {
      label: string;
      ageMs: number | null;
      windows: ServerProviderUsageLimits["windows"];
    } | null = null;
    for (const ref of refs) {
      if (!ref.usable) continue;
      if (bestDirect === null || isMoreRecentAge(ref.ageMs, bestDirect.ageMs)) {
        bestDirect = { label: ref.envLabel, ageMs: ref.ageMs, windows: ref.windows };
      }
    }
    let bestFleet: FreshFleetAccount | null = null;
    for (const ref of refs) {
      const fleetAccount = directMatchByRefKey.get(ref.refKey);
      if (!fleetAccount || !isFreshForScope(fleetAccount, selected)) continue;
      if (bestFleet === null || fleetAccount.ageMs < bestFleet.ageMs) {
        bestFleet = fleetAccount;
      }
    }
    const hasUsableDirect = bestDirect !== null;
    const fleetWins =
      bestFleet !== null &&
      (bestDirect === null || isMoreRecentAge(bestFleet.ageMs, bestDirect.ageMs));
    const winningWindows =
      fleetWins && bestFleet !== null
        ? bestFleet.windows
        : bestDirect !== null
          ? bestDirect.windows
          : null;
    decisionByRowKey.set(rowKey, { hasUsableDirect, winningWindows });

    if (fleetWins && bestFleet !== null) {
      noteByRowKey.set(rowKey, formatReadingNote(bestFleet.readFrom.label, bestFleet.ageMs));
    } else if (bestDirect !== null) {
      noteByRowKey.set(rowKey, formatReadingNote(bestDirect.label, bestDirect.ageMs));
    }
  }

  // Extra machine memberships to attach to matched native direct accounts (so the popover lists
  // every linked machine that shares the account while keeping the direct provider as winner).
  const extraNativeMachines: Array<{
    readonly machine: ForkFleetMachineRef;
    readonly provider: ServerProvider;
  }> = [];

  interface MergedServerConfig {
    readonly providers: Array<ServerProvider>;
    usageLimitSources?: Array<UsageLimitSourceSnapshot> | undefined;
  }

  const merged = new Map<
    EnvironmentId,
    {
      readonly entry: { readonly target: { readonly label: string } };
      readonly serverConfig: MergedServerConfig | null;
    }
  >();

  // Pass 1: native providers (keep original `checkedAt` so credit/redemption selection is unchanged).
  const updatedProvidersByEnv = new Map<EnvironmentId, Array<ServerProvider>>();
  const attachedExtraForRow = new Set<string>();

  for (const [environmentId, presentation] of presentations) {
    const providers = presentation.serverConfig?.providers ?? [];
    const availableSet = new Set(providersWithLimits(providers));
    const nextProviders = providers.map((provider): ServerProvider => {
      if (!availableSet.has(provider) || !provider.usageLimits) return provider;
      const refKey = `${environmentId}:${provider.instanceId}`;
      const ref = refByRefKey.get(refKey);
      if (!ref) return provider;
      const decision = decisionByRowKey.get(ref.rowKey);
      const fleetAccount = directMatchByRefKey.get(refKey);
      let nextProvider = provider;

      if (
        decision !== undefined &&
        decision.winningWindows !== null &&
        (ref.usable || !decision.hasUsableDirect)
      ) {
        if (ref.usable) {
          if (provider.usageLimits.windows !== decision.winningWindows) {
            nextProvider = {
              ...provider,
              usageLimits: {
                ...provider.usageLimits,
                windows: decision.winningWindows,
              },
            };
          }
        } else {
          const { unavailable: _u, needsUsageAccess: _n, ...restLimits } = provider.usageLimits;
          nextProvider = {
            ...provider,
            usageLimits: {
              ...restLimits,
              windows: decision.winningWindows,
            },
          };
        }
      }

      const usable = hasUsableWindows(nextProvider.usageLimits);
      // Attach linked machines not directly connected so the popover's "Signed in" lists them too.
      if (
        fleetAccount &&
        usable &&
        ref.resolvedIdentity !== null &&
        !attachedExtraForRow.has(ref.rowKey)
      ) {
        attachedExtraForRow.add(ref.rowKey);
        const directEnvIdsForAccount = new Set(
          directRefs
            .filter(
              (r) => r.kind === "native" && directMatchByRefKey.get(r.refKey) === fleetAccount,
            )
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
              },
              checkedAt: SYNTHETIC_PEER_EPOCH,
              usageLimits: {
                checkedAt: SYNTHETIC_PEER_EPOCH,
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

  // Pass 2: hub accounts (keep original `checkedAt` so credit/redemption selection is unchanged).
  for (const [environmentId, presentation] of presentations) {
    const sources = presentation.serverConfig?.usageLimitSources;
    const nextSources = sources?.map((source): UsageLimitSourceSnapshot => ({
      ...source,
      accounts: source.accounts.map((account): UsageLimitSourceAccount => {
        const refKey = `${environmentId}:${source.id}:${account.id}`;
        const ref = refByRefKey.get(refKey);
        if (!ref) return account;
        const decision = decisionByRowKey.get(ref.rowKey);
        if (
          decision !== undefined &&
          decision.winningWindows !== null &&
          (ref.usable || !decision.hasUsableDirect)
        ) {
          if (ref.usable) {
            if (account.usageLimits.windows !== decision.winningWindows) {
              return {
                ...account,
                usageLimits: {
                  ...account.usageLimits,
                  windows: decision.winningWindows,
                },
              };
            }
          } else {
            const { unavailable: _u, needsUsageAccess: _n, ...restLimits } = account.usageLimits;
            return {
              ...account,
              usageLimits: {
                ...restLimits,
                windows: decision.winningWindows,
              },
            };
          }
        }
        return account;
      }),
    }));

    const serverConfig: MergedServerConfig | null =
      presentation.serverConfig === null
        ? null
        : {
            ...presentation.serverConfig,
            providers: updatedProvidersByEnv.get(environmentId) ?? [
              ...presentation.serverConfig.providers,
            ],
            usageLimitSources: nextSources === undefined ? undefined : [...nextSources],
          };
    merged.set(environmentId, {
      entry: presentation.entry,
      serverConfig,
    });
  }

  const ensureEnvConfig = (machine: ForkFleetMachineRef): MergedServerConfig => {
    const existing = merged.get(machine.environmentId);
    if (existing) {
      if (existing.serverConfig !== null) return existing.serverConfig;
      const serverConfig: MergedServerConfig = { providers: [] };
      merged.set(machine.environmentId, { entry: existing.entry, serverConfig });
      return serverConfig;
    }
    const serverConfig: MergedServerConfig = { providers: [] };
    merged.set(machine.environmentId, {
      entry: { target: { label: machine.label } },
      serverConfig,
    });
    return serverConfig;
  };

  for (const extra of extraNativeMachines) {
    ensureEnvConfig(extra.machine).providers.push(extra.provider);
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
      const checkedAt = new Date(now - account.ageMs).toISOString();
      const instanceId = syntheticInstanceId("fork-fleet", account.key);
      for (const machine of orderedMachines) {
        ensureEnvConfig(machine).providers.push(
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
      noteByRowKey.set(
        `${account.driver}:credential:${instanceId}`,
        formatReadingNote(readFrom.label, account.ageMs),
      );
      continue;
    }

    // Unknown/stale fleet-only account: never draw a bar or fake numbers; surface the reason as an
    // upstream LimitNotice on its machine.
    const hostMachine = visibleMachines[0];
    if (!hostMachine) continue;
    const checkedAt = new Date(now).toISOString();
    ensureEnvConfig(hostMachine).providers.push(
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

  // Pass 4: offline or older-version machines with no account row surface their reason through
  // upstream's existing LimitNotices instead of disappearing.
  const machinesWithAccount = new Set<EnvironmentId>();
  for (const account of answer.accounts) {
    for (const machine of account.machines) machinesWithAccount.add(machine.environmentId);
  }
  for (const [environmentId, presentation] of presentations) {
    const hasHubAccount = (presentation.serverConfig?.usageLimitSources ?? []).some(
      (source) =>
        source.accounts.length > 0 ||
        (source.kind === "http" && (source.quotaAccounts?.length ?? 0) > 0),
    );
    if (
      providersWithLimits(presentation.serverConfig?.providers ?? []).length > 0 ||
      hasHubAccount
    ) {
      machinesWithAccount.add(environmentId);
    }
  }
  const accountlessUnknownMachines = answer.machines.filter(
    (machine) =>
      machine.state !== "answered" &&
      (!selected || selected.has(machine.environmentId)) &&
      !machinesWithAccount.has(machine.environmentId),
  );
  for (const machine of accountlessUnknownMachines) {
    ensureEnvConfig(machine);
  }
  for (const machine of accountlessUnknownMachines) {
    const config = ensureEnvConfig(machine);
    const sources = config.usageLimitSources ?? [];
    sources.push({
      id: UsageLimitSourceId.make(syntheticInstanceId("fork-fleet-machine", machine.environmentId)),
      kind: "cliproxy",
      label: merged.size > 1 ? (machine.here ? "Usage" : "Linked machine") : machine.label,
      checkedAt: new Date(now).toISOString(),
      accounts: [],
      error: machine.reason ?? "This machine did not answer.",
    });
    config.usageLimitSources = sources;
  }

  // Pass 5: attach every reading note to the final pooled `LimitAccount.key` upstream's
  // `collectLimitAccounts` assigns when iterating `merged`.
  const { resolve: resolveFinalKey } = createIdentityResolver(merged);
  const firstKeyByRowKey = new Map<string, string>();
  for (const [environmentId, presentation] of merged) {
    for (const provider of providersWithLimits(presentation.serverConfig?.providers ?? [])) {
      if (!hasUsableWindows(provider.usageLimits)) continue;
      const rowKey =
        resolveFinalKey({
          driver: provider.driver,
          email: provider.auth.email,
          workspaceId: provider.auth.workspaceId,
          usageLimits: provider.usageLimits,
        }) ?? `${environmentId}:${provider.instanceId}`;
      if (!firstKeyByRowKey.has(rowKey)) {
        firstKeyByRowKey.set(rowKey, `${environmentId}:${provider.instanceId}`);
      }
    }
  }
  for (const [environmentId, presentation] of merged) {
    for (const source of presentation.serverConfig?.usageLimitSources ?? []) {
      for (const account of source.accounts) {
        if (!hasUsableWindows(account.usageLimits)) continue;
        const resolved = resolveFinalKey(account);
        const hub = resolved ? `${environmentId}:${source.id}` : hubIdentity(environmentId, source);
        const accountKey = `${hub}:${account.id}${account.workspaceId ? `:${account.workspaceId}` : ""}`;
        const rowKey =
          resolved ??
          `${hubIdentity(environmentId, source)}:${account.id}${account.workspaceId ? `:${account.workspaceId}` : ""}`;
        if (!firstKeyByRowKey.has(rowKey)) {
          firstKeyByRowKey.set(rowKey, accountKey);
        }
      }
    }
  }

  const notes = new Map<string, string>();
  for (const [rowKey, note] of noteByRowKey) {
    const finalKey = firstKeyByRowKey.get(rowKey);
    if (finalKey !== undefined) notes.set(finalKey, note);
  }

  return { presentations: merged, notes };
}
