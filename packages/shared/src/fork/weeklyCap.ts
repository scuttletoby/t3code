/**
 * Fork (weekly cap, fork issue 2781): a 5-hour window is worth only what the same account's week
 * still allows. The server learns what one full window costs of the week (`weeklyCostPercent`) and
 * sends it with the window; this file turns it into the share that can really be used.
 */
import type {
  ForkFleetUsageAnswer,
  ServerProvider,
  ServerProviderUsageWindow,
} from "@t3tools/contracts";

import type { LimitAccount } from "../usageLimits.ts";

type Windows = readonly ServerProviderUsageWindow[];

const clampPercent = (value: number) => Math.max(0, Math.min(100, value));

function resetMillis(window: ServerProviderUsageWindow): number | null {
  const at = window.resetsAt === undefined ? Number.NaN : Date.parse(window.resetsAt);
  return Number.isFinite(at) ? at : null;
}

// Match the whole percentage shown on the weekly meter. Keep the unrounded
// fraction for the cost calculation whenever the meter still shows some room.
function emptyWeek(window: ServerProviderUsageWindow): boolean {
  return window.kind === "weekly" && Math.round(100 - clampPercent(window.usedPercent)) === 0;
}

/** Account choice still applies the provider's own model and reset checks. */
export function antigravityPlanWindows(windows: Windows): Windows {
  return windows.map((window) =>
    emptyWeek(window) && window.usedPercent < 100 ? { ...window, usedPercent: 100 } : window,
  );
}

/** Antigravity drops a family's 5h bucket when the week runs out. Restore only
 * those known pairs, never inferring plan features from a different account.
 * The missing allowance is fully blocked, with no reported spend or pace clock. */
export function withSpentSessions(account: LimitAccount, now: number): LimitAccount {
  if (account.driver !== "antigravity") return account;
  const { limits } = account;
  const cutoff = Math.max(now, Date.parse(limits.checkedAt));
  const missing: ServerProviderUsageWindow[] = [];
  for (const weekly of limits.windows) {
    if (!emptyWeek(weekly) || weekly.modelIds || weekly.providerIds) continue;
    const reset = resetMillis(weekly);
    if (reset === null || !(reset > cutoff)) continue;
    if (weekly.id !== "gemini-weekly" && weekly.id !== "3p-weekly") continue;
    const id = weekly.id.replace(/weekly$/u, "5h");
    if (limits.windows.some((window) => window.id === id)) continue;
    missing.push({
      id,
      kind: "session",
      label: weekly.label.replace(/weekly$/iu, weekly.label.includes(" · ") ? "5-hour" : "Session"),
      usedPercent: 0,
    });
  }
  return missing.length === 0
    ? account
    : { ...account, limits: { ...limits, windows: [...limits.windows, ...missing] } };
}

/** The bucket of an account with several, such as Antigravity's `gemini` and `3p`. */
function windowFamilyKey(
  driver: ServerProvider["driver"],
  window: Pick<ServerProviderUsageWindow, "id" | "label">,
): string | null {
  const dotted = window.label.indexOf(" · ");
  if (dotted > 0) return window.label.slice(0, dotted).trim().toLowerCase();
  if (driver === "antigravity") {
    const idPrefix = /^([^-]+)-/u.exec(window.id)?.[1]?.toLowerCase();
    if (idPrefix) return idPrefix;
    const spaced = /^(.+?)\s+(?:session|weekly)$/iu.exec(window.label.trim())?.[1];
    if (spaced) return spaced.trim().toLowerCase();
  }
  return null;
}

/** The weekly window that also limits `short`: its own bucket's, never a per-model one. */
export function findParentWeeklyWindow(
  driver: ServerProvider["driver"],
  windows: Windows,
  short: ServerProviderUsageWindow,
): ServerProviderUsageWindow | undefined {
  const weeklyWindows = windows.filter(
    (candidate) =>
      candidate.kind === "weekly" &&
      candidate.id !== "individual" &&
      (candidate.modelIds === undefined || short.modelIds !== undefined) &&
      (candidate.providerIds === undefined || short.providerIds !== undefined),
  );
  const family = windowFamilyKey(driver, short);
  const sameFamily =
    family === null
      ? undefined
      : weeklyWindows.find((candidate) => windowFamilyKey(driver, candidate) === family);
  if (sameFamily || (driver === "antigravity" && family !== null)) return sameFamily;
  if (driver === "claudeAgent") {
    return (
      weeklyWindows.find((candidate) => candidate.id === "seven_day") ??
      weeklyWindows.find((candidate) => !candidate.id.startsWith("seven_day_"))
    );
  }
  return weeklyWindows[0];
}

/**
 * The pool member of a 5-hour window that the week stops first, or `null` to leave it to upstream:
 * nothing to cap, no learned cost, or a spent Claude or Codex week, which upstream already handles.
 */
export function weeklyCappedMember(
  account: LimitAccount,
  reported: ServerProviderUsageWindow,
  now: number,
) {
  if (reported.kind !== "session") return null;
  const weekly = findParentWeeklyWindow(account.driver, account.limits.windows, reported);
  if (weekly === undefined) return null;
  const weeklyReset = resetMillis(weekly);
  // The week read last has ended, so it no longer limits anything.
  if (weeklyReset !== null && weeklyReset <= now) return null;

  const left = 100 - clampPercent(reported.usedPercent);
  const weeklyLeft = 100 - clampPercent(weekly.usedPercent);
  const sessionReset = resetMillis(reported);
  const weekEndsFirst = weeklyReset !== null && sessionReset !== null && weeklyReset < sessionReset;

  const cost = reported.weeklyCostPercent;
  if (weeklyLeft === 0 || (account.driver === "antigravity" && emptyWeek(weekly))) {
    if (account.driver === "claudeAgent" || account.driver === "codex") return null;
    // Other providers' windows are known to be linked by name (Antigravity) or by a learned cost.
    if (account.driver !== "antigravity" && cost === undefined) return null;
    // As upstream does for Claude and Codex: the next reset that makes the window usable again.
    return {
      account,
      window: {
        ...reported,
        usedPercent: 100,
        resetsAt: weekEndsFirst && left === 0 ? reported.resetsAt : weekly.resetsAt,
        windowDurationMins: undefined,
      },
      refillPercent: weekEndsFirst && left > 0 ? left : 100,
    };
  }

  if (cost === undefined || !(cost > 0)) return null;
  const allowed = Math.min(100, (weeklyLeft / cost) * 100);
  if (allowed === 100) return null;
  const usable = Math.min(left, allowed);
  return {
    account,
    window: { ...reported, usedPercent: 100 - usable },
    // A fresh 5-hour window gives back no more than the week then allows.
    refillPercent: (weekEndsFirst ? 100 : allowed) - usable,
  };
}

interface CostSource {
  readonly plan?: string | undefined;
  readonly windows: Windows;
}

/** Take meters and reset times from the freshest read, costs from the same account's
 * sources in stable preference order. Only a session on the same plan can supply its cost. */
export function withKnownWeeklyCosts(reading: CostSource, sources: readonly CostSource[]): Windows {
  const costs = new Map<string, number>();
  for (const source of sources) {
    if (source.plan?.trim() !== reading.plan?.trim()) continue;
    for (const { id, kind, weeklyCostPercent } of source.windows) {
      if (kind === "session" && weeklyCostPercent !== undefined && !costs.has(id)) {
        costs.set(id, weeklyCostPercent);
      }
    }
  }
  const { windows } = reading;
  if (
    !windows.some(
      (w) => w.kind === "session" && costs.has(w.id) && costs.get(w.id) !== w.weeklyCostPercent,
    )
  )
    return windows;
  return windows.map((window) => {
    const cost = window.kind === "session" ? costs.get(window.id) : undefined;
    return cost === undefined ? window : { ...window, weeklyCostPercent: cost };
  });
}

/** A mixed-version round can omit a cost. Reuse just that metadata, never a meter,
 * an old timestamp or an anonymous instance's former login. */
export function withPreviousWeeklyCosts(
  answer: ForkFleetUsageAnswer,
  previous: ForkFleetUsageAnswer | undefined,
): ForkFleetUsageAnswer {
  if (!previous || !answer.linked) return answer;
  const known = new Map(previous.accounts.map((account) => [account.key, account]));
  return {
    ...answer,
    accounts: answer.accounts.map((account) => {
      const prior = known.get(account.key);
      if (!prior || prior.driver !== account.driver || account.key.includes(":")) return account;
      const windows = withKnownWeeklyCosts(account, [account, prior]);
      return windows === account.windows ? account : { ...account, windows };
    }),
  };
}
