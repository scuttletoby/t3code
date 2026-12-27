/**
 * Fork (combined usage bars, fork issues 2099 & 2315): one bar per limit window for all accounts of
 * a provider, drawn as upstream draws a single account, each account's reset named where the resets
 * differ, and no "could not read" notice for an instance that another machine reads.
 */
import { PROVIDER_DISPLAY_NAMES } from "@t3tools/contracts/model";
import { type ServerProviderUsageWindow } from "@t3tools/contracts/providerUsageLimits";
import { type ServerProvider } from "@t3tools/contracts/server";
import {
  collectLimitPools,
  type LimitAccount,
  type LimitPool,
  type LimitPoolMember,
  type LimitPoolWindow,
  type LimitPresentations,
  providersWithLimits,
} from "@t3tools/shared/usageLimits";

import { hasUsableWindows } from "./fleetUsage.logic";

// Plain boolean: the type guard would narrow an unreadable instance's limits to `never`.
const isRead = (limits: ServerProvider["usageLimits"]): boolean => hasUsableWindows(limits);

const MINUTE = 60_000;

export function accountLabel(account: LimitAccount): string {
  if (account.displayName) return account.displayName;
  const [local = "", domain = ""] = account.email?.split("@") ?? [];
  const initials = `${local[0] ?? ""}${domain[0] ?? ""}`.toUpperCase();
  return initials || (PROVIDER_DISPLAY_NAMES[account.driver] ?? String(account.driver));
}

/**
 * The pool's own numbers as one window: upstream's capacity-weighted share left across accounts,
 * and the next reset that gives capacity back with everything that reset restores.
 */
function combinedWindow(pool: LimitPoolWindow, now: number) {
  const next = pool.resets.find((reset) => reset.at > now && reset.restoresPercent > 0);
  const refillPercent =
    next === undefined
      ? 0
      : pool.resets
          .filter((reset) => reset.at === next.at)
          .reduce((sum, reset) => sum + reset.restoresPercent, 0);
  const timeLeft = (pool.paceRemainingPercent ?? 0) / 100;
  const window: ServerProviderUsageWindow = {
    id: pool.id,
    kind: pool.kind,
    label: pool.label,
    // From the headline's rounded share left, so the bar and the headline never differ by one.
    usedPercent: 100 - pool.remainingPercent,
    ...(next === undefined ? {} : { resetsAt: new Date(next.at).toISOString() }),
    // A length that puts upstream's pace tick at the pool's mean time left (`paceRemainingPercent`).
    ...(next === undefined || timeLeft <= 0
      ? {}
      : { windowDurationMins: Math.max(1, Math.round((next.at - now) / timeLeft / MINUTE)) }),
  };
  return { pool, window, next, refillPercent };
}

/**
 * Every provider pool with two or more accounts becomes one account per window (one bar segment).
 * `accounts` keeps the real accounts, so their reset credits stay reachable.
 */
export function combinePoolAccounts(
  pools: readonly LimitPool[],
  now: number,
): readonly LimitPool[] {
  return pools.map((pool) => {
    if (pool.accounts.length < 2) return pool;
    const parts = pool.windows.map((window) => combinedWindow(window, now));
    const names = pool.accounts.map(accountLabel);
    const plans = new Set(pool.accounts.map((account) => account.plan));
    const environments = [
      ...new Map(
        pool.accounts
          .flatMap((account) => account.environments)
          .map((environment) => [environment.environmentId, environment]),
      ).values(),
    ];
    const account: LimitAccount = {
      key: `fork-combined:${pool.driver}`,
      driver: pool.driver,
      displayName:
        new Set(names).size === names.length
          ? names.join(" + ")
          : `${pool.accounts.length} accounts`,
      email: undefined,
      plan: plans.size === 1 ? pool.accounts[0]!.plan : undefined,
      accentColor: undefined,
      environments,
      sourceLabel:
        environments.length > 0
          ? null
          : (pool.accounts.find((member) => member.sourceLabel)?.sourceLabel ?? null),
      redeem: null,
      limits: {
        // The oldest reading in the sum.
        checkedAt: pool.accounts
          .map((member) => member.limits.checkedAt)
          .toSorted((a, b) => Date.parse(a) - Date.parse(b))[0]!,
        windows: parts.map((part) => part.window),
      },
    };
    return {
      ...pool,
      windows: parts.map(({ pool: window, window: combined, next, refillPercent }) => {
        const member: LimitPoolMember = { account, window: combined, refillPercent };
        return {
          ...window,
          members: [member],
          columns: [member],
          resets:
            next === undefined ? [] : [{ member, at: next.at, restoresPercent: refillPercent }],
        };
      }),
    };
  });
}

/**
 * Per window of a combined bar, each account's reset countdown (fork issue 2315), only where the
 * accounts' countdowns read differently: the bar's own countdown already shows an equal one.
 */
export function combinedResetCountdowns(
  pool: LimitPool,
  now: number,
  format: (window: ServerProviderUsageWindow) => string | null,
) {
  if (pool.accounts.length < 2) return [];
  return collectLimitPools(pool.accounts, now).flatMap((uncombined) =>
    uncombined.windows.flatMap((window) => {
      const countdowns = window.resets.flatMap(({ member }) => {
        const text = format(member.window);
        return text === null
          ? []
          : [{ key: member.account.key, name: accountLabel(member.account), text }];
      });
      return new Set(countdowns.map((countdown) => countdown.text)).size < 2
        ? []
        : [{ id: window.id, label: window.label, countdowns }];
    }),
  );
}

const loginKey = (
  driver: string,
  email: string | undefined,
  credentialFingerprint: string | undefined,
) => {
  const normalized = email?.trim().toLowerCase();
  if (normalized) return `${driver}:${normalized}`;
  return credentialFingerprint ? `${driver}:credential:${credentialFingerprint}` : null;
};

const instanceName = (provider: ServerProvider) =>
  (
    provider.displayName?.trim() ||
    PROVIDER_DISPLAY_NAMES[provider.driver] ||
    String(provider.driver)
  ).toLowerCase();

/**
 * Leaves out of the notices an instance no limits could be read for when another machine reads
 * the same account: the same login, or, for an instance with no sign-in, the same instance id or
 * name. An instance no machine reads keeps its notice.
 */
export function withoutCoveredNotices(presentations: LimitPresentations): LimitPresentations {
  const read = new Set<string>();
  for (const presentation of presentations.values()) {
    for (const provider of providersWithLimits(presentation.serverConfig?.providers ?? [])) {
      if (!hasUsableWindows(provider.usageLimits)) continue;
      const login = loginKey(
        provider.driver,
        provider.auth.email,
        provider.usageLimits.credentialFingerprint,
      );
      if (login) read.add(login);
      read.add(`${provider.driver}:id:${provider.instanceId}`);
      read.add(`${provider.driver}:name:${instanceName(provider)}`);
    }
    for (const source of presentation.serverConfig?.usageLimitSources ?? []) {
      for (const account of source.accounts) {
        if (!hasUsableWindows(account.usageLimits)) continue;
        const login = loginKey(
          account.driver,
          account.email,
          account.usageLimits.credentialFingerprint,
        );
        if (login) read.add(login);
      }
    }
  }
  const covered = (provider: ServerProvider) => {
    if (isRead(provider.usageLimits)) return false;
    const login = loginKey(
      provider.driver,
      provider.auth.email,
      provider.usageLimits?.credentialFingerprint,
    );
    if (login) return read.has(login);
    return (
      read.has(`${provider.driver}:id:${provider.instanceId}`) ||
      read.has(`${provider.driver}:name:${instanceName(provider)}`)
    );
  };
  return new Map(
    [...presentations].map(([environmentId, presentation]) => {
      const config = presentation.serverConfig;
      if (config === null || !config.providers.some(covered)) {
        return [environmentId, presentation] as const;
      }
      return [
        environmentId,
        {
          ...presentation,
          serverConfig: { ...config, providers: config.providers.filter((p) => !covered(p)) },
        },
      ] as const;
    }),
  );
}
