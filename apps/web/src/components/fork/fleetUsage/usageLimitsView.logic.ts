/**
 * Fork (usage limits redesign, fork issue 2748): pure view-model logic for Usage · Limits cards.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own copy is English only; upstream's translation catalogs hold no fork keys. */
import {
  PROVIDER_DISPLAY_NAMES,
  type ServerProvider,
  type ServerProviderUsageWindow,
  type TimestampFormat,
  type UsagePlanLabels,
} from "@t3tools/contracts";
import {
  providerInstanceGlyphs,
  providerInstanceInitials,
  resolveProviderInstanceInitials,
} from "@t3tools/client-runtime/state/provider-instance-display";
import {
  claudeScopedWindowId,
  displayLimitWindows,
  findParentWeeklyWindow,
  type LimitAccount,
  type LimitPool,
  type LimitPoolMember,
  type LimitPoolWindow,
  type LimitPresentations,
  paceRemainingPercent,
  providersWithLimits,
  remainingPercent,
  usageLimitDisplayPercent,
} from "@t3tools/shared/usageLimits";

import {
  deriveProviderInstanceEntries,
  type ProviderInstanceEntry,
  sortProviderInstanceEntries,
} from "../../../providerInstances";
import { resolveHour12 } from "../../../timestampFormat";
import { isFleetSyntheticInstance } from "./fleetUsage.logic";

const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;
const DAY_MS = 24 * HOUR_MS;
const HOURS_24_MINS = 24 * 60;
const SESSION_5H_MINS = 5 * 60;

export type PaceLevel = "ok" | "even" | "warn" | "hot";

export interface PaceInfo {
  readonly level: PaceLevel;
  readonly remainingPercent: number;
  readonly windowRemainingPercent: number;
  readonly diff: number;
  readonly statusLabel: string;
  readonly diffLabel: "Headroom" | "Shortfall";
  readonly formattedDiff: string;
  readonly needlePath: string;
}

const PACE_NEEDLE_PATH: Record<PaceLevel, string> = {
  ok: "m12 14-3.5-3.5",
  even: "m12 14 0-5",
  warn: "m12 14 3.5-3.5",
  hot: "m12 14 5-1.5",
};

const PACE_STATUS_LABEL: Record<PaceLevel, string> = {
  ok: "Under pace",
  even: "On pace",
  warn: "Burning fast",
  hot: "Far ahead of pace",
};

/** 4-color pace ramp from `diff = remainingPercent - windowRemainingPercent`. */
export function computePaceInfo(
  remainingPct: number,
  windowRemainingPct: number | null,
): PaceInfo | null {
  if (windowRemainingPct === null) return null;
  const rem = Math.round(Math.max(0, Math.min(100, remainingPct)));
  const win = Math.round(Math.max(0, Math.min(100, windowRemainingPct)));
  const diff = rem - win;
  const level: PaceLevel =
    rem === 0 || diff < -20 ? "hot" : diff <= -5 ? "warn" : diff >= 5 ? "ok" : "even";
  const statusLabel = rem === 0 ? "Depleted" : PACE_STATUS_LABEL[level];
  const diffLabel = diff >= 0 ? "Headroom" : "Shortfall";
  const formattedDiff = diff > 0 ? `+${diff}%` : diff < 0 ? `−${Math.abs(diff)}%` : "0%";
  return {
    level,
    remainingPercent: rem,
    windowRemainingPercent: win,
    diff,
    statusLabel,
    diffLabel,
    formattedDiff,
    needlePath: PACE_NEEDLE_PATH[level],
  };
}

/** Find the original raw window on `account` before upstream's weekly-suppression wrapper. */
function findRawAccountWindow(
  account: LimitAccount,
  memberWindow: ServerProviderUsageWindow,
): ServerProviderUsageWindow {
  return (
    account.limits.windows.find(
      (candidate) => candidate.id === memberWindow.id && candidate.kind === memberWindow.kind,
    ) ??
    account.limits.windows.find((candidate) => candidate.kind === memberWindow.kind) ??
    memberWindow
  );
}

function isFiveHourWindow(
  window: ServerProviderUsageWindow,
  rawWindow?: ServerProviderUsageWindow,
): boolean {
  const duration = rawWindow?.windowDurationMins ?? window.windowDurationMins;
  if (duration !== undefined) return duration === SESSION_5H_MINS;
  return window.id === "five_hour" || window.id.endsWith("-5h");
}

/** Formats a window's base display label before shared-prefix stripping (300m Session -> 5-hour). */
function formatWindowBaseLabel(
  driver: ServerProvider["driver"],
  poolWindow: LimitPoolWindow,
  overrideLabel?: string | null,
): string {
  if (overrideLabel === null) return "";
  const rawLabel = (overrideLabel ?? poolWindow.label).trim();
  const is5h = poolWindow.members.some((member) =>
    isFiveHourWindow(member.window, findRawAccountWindow(member.account, member.window)),
  );

  if (is5h) {
    if (/^session$/iu.test(rawLabel)) return "5-hour";
    const dotted = /^(.+?)\s+·\s+session$/iu.exec(rawLabel);
    if (dotted) return `${dotted[1]!.trim()} · 5-hour`;
    if (driver === "antigravity") {
      const spaced = /^(.+?)\s+session$/iu.exec(rawLabel);
      if (spaced) return `${spaced[1]!.trim()} · 5-hour`;
    }
  }

  if (driver === "antigravity") {
    const spacedWeekly = /^(.+?)\s+weekly$/iu.exec(rawLabel);
    if (spacedWeekly && !rawLabel.includes(" · ")) {
      return `${spacedWeekly[1]!.trim()} · Weekly`;
    }
  }

  return rawLabel;
}

/**
 * Checks whether a window matches any entry in `hiddenUsageWindows`.
 * Matches case-insensitively by `<driver>:<id>`, `<driver>:<label>`, `id`, `label`,
 * normalized display label, Claude scoped id (e.g. `Fable` -> `seven_day_fable`), or
 * `"<Prefix> · "` / `"<Prefix> "` bucket prefix.
 */
export function isWindowHidden(
  driver: ServerProvider["driver"],
  poolWindow: Pick<LimitPoolWindow, "id" | "label">,
  baseDisplayLabel: string,
  hiddenPatterns: readonly string[],
): boolean {
  if (hiddenPatterns.length === 0) return false;
  const driverLower = String(driver).toLowerCase();
  const idLower = poolWindow.id.trim().toLowerCase();
  const rawLower = poolWindow.label.trim().toLowerCase();
  const baseLower = baseDisplayLabel.trim().toLowerCase();
  const rawPrefix = rawLower.includes(" · ") ? rawLower.split(" · ")[0]!.trim() : null;
  const basePrefix = baseLower.includes(" · ") ? baseLower.split(" · ")[0]!.trim() : null;

  for (const entry of hiddenPatterns) {
    const pattern = entry.trim().toLowerCase();
    if (!pattern) continue;
    if (
      pattern === idLower ||
      pattern === `${driverLower}:${idLower}` ||
      pattern === rawLower ||
      pattern === baseLower ||
      pattern === `${driverLower}:${rawLower}` ||
      pattern === `${driverLower}:${baseLower}`
    ) {
      return true;
    }
    if (
      rawPrefix !== null &&
      (pattern === rawPrefix || pattern === `${driverLower}:${rawPrefix}`)
    ) {
      return true;
    }
    if (
      basePrefix !== null &&
      (pattern === basePrefix || pattern === `${driverLower}:${basePrefix}`)
    ) {
      return true;
    }
    if (driver === "claudeAgent" && idLower === claudeScopedWindowId(pattern)) {
      return true;
    }
    if (
      driver === "antigravity" &&
      (rawLower.startsWith(`${pattern} `) || baseLower.startsWith(`${pattern} · `))
    ) {
      return true;
    }
  }
  return false;
}

/**
 * An account's share as shown and what the weekly limit takes off it (fork issue 2781): `usable` is
 * the pool's number, `reported` the provider's own share left, `blocked` the difference.
 */
function memberShares(member: LimitPoolMember, showUsed: boolean) {
  const usable = remainingPercent(member.window);
  const reported = Math.max(
    usable,
    remainingPercent(findRawAccountWindow(member.account, member.window)),
  );
  return {
    usable,
    blocked: reported - usable,
    displayed: showUsed ? usageLimitDisplayPercent(reported, true) : usable,
  };
}

/**
 * Auto-hides a shorter (`< 24h`) window row when every subscription reporting that window is
 * capped at `0%` AND its parent `Weekly` limit is `0%`. Keeps the row visible whenever any
 * member still has `> 0%` left in the short window or in its parent `Weekly` window.
 */
export function shouldAutoHideShortWindow(poolWindow: LimitPoolWindow): boolean {
  // Keep the depleted Antigravity accounts and their weekly resets visible.
  if (poolWindow.members[0]?.account.driver === "antigravity" && poolWindow.kind === "session")
    return false;
  if (poolWindow.members.length === 0) return false;
  for (const member of poolWindow.members) {
    const rawShort = findRawAccountWindow(member.account, member.window);
    const isShort =
      rawShort.windowDurationMins !== undefined
        ? rawShort.windowDurationMins < HOURS_24_MINS
        : rawShort.kind === "session";
    if (!isShort) return false;
    if (remainingPercent(member.window) > 0) return false;
    const parentWeekly = findParentWeeklyWindow(
      member.account.driver,
      member.account.limits.windows,
      rawShort,
    );
    if (!parentWeekly || remainingPercent(parentWeekly) > 0) return false;
  }
  return true;
}

/**
 * Automatically strips a redundant shared `"<Prefix> · "` bucket prefix when every remaining
 * visible window in a provider section shares that single prefix. Keeps prefixes whenever
 * `>= 2` distinct prefixes are visible or any visible window has no prefix.
 */
export function stripRedundantWindowPrefixes<T extends { readonly displayLabel: string }>(
  windows: readonly T[],
): readonly T[] {
  if (windows.length === 0) return windows;
  let sharedPrefixLower: string | null = null;
  const suffixes: Array<string> = [];
  for (const item of windows) {
    const separatorIndex = item.displayLabel.indexOf(" · ");
    if (separatorIndex <= 0) return windows;
    const prefix = item.displayLabel.slice(0, separatorIndex).trim();
    const suffix = item.displayLabel.slice(separatorIndex + 3).trim();
    if (!prefix || !suffix) return windows;
    const lower = prefix.toLowerCase();
    if (sharedPrefixLower === null) {
      sharedPrefixLower = lower;
    } else if (sharedPrefixLower !== lower) {
      return windows;
    }
    suffixes.push(suffix);
  }
  return windows.map((item, index) => ({
    ...item,
    displayLabel: suffixes[index]!,
  }));
}

/** Extracts candidate `ProviderInstanceId`s for a `LimitAccount` to resolve `usagePlanLabels`. */
export function buildAccountInstanceIdsMap(
  presentations: LimitPresentations,
): ReadonlyMap<string, ReadonlyArray<string>> {
  const byAccountKey = new Map<string, Set<string>>();
  const add = (key: string, instanceId: string) => {
    const existing = byAccountKey.get(key) ?? new Set<string>();
    existing.add(instanceId);
    byAccountKey.set(key, existing);
  };
  for (const [environmentId, presentation] of presentations) {
    for (const provider of providersWithLimits(presentation.serverConfig?.providers ?? [])) {
      add(`${environmentId}:${provider.instanceId}`, provider.instanceId);
      if (provider.auth.email) {
        add(`${provider.driver}:${provider.auth.email.trim().toLowerCase()}`, provider.instanceId);
      }
    }
  }
  return new Map([...byAccountKey].map(([key, ids]) => [key, [...ids]]));
}

const SHORT_CODEX_PLAN_LABELS: Readonly<Record<string, string>> = {
  "chatgpt plus subscription": "Plus",
  "chatgpt pro 100 subscription": "Pro 100",
  "chatgpt pro 200 subscription": "Pro 200",
};

/**
 * Resolves the plan label for an account: `usagePlanLabels` override wins first; otherwise falls
 * back to `account.plan` (omitting generic auth-method labels such as Antigravity's
 * `"Google account"` that are not subscription tiers).
 */
export function resolveAccountPlan(
  account: LimitAccount,
  usagePlanLabels: UsagePlanLabels,
  instanceIdsByKey?: ReadonlyMap<string, ReadonlyArray<string>>,
): string | undefined {
  const candidateIds = new Set<string>();
  if (account.redeem && "instanceId" in account.redeem.input) {
    candidateIds.add(account.redeem.input.instanceId);
  }
  for (const id of instanceIdsByKey?.get(account.key) ?? []) {
    candidateIds.add(id);
  }
  if (account.email) {
    for (const id of instanceIdsByKey?.get(
      `${account.driver}:${account.email.trim().toLowerCase()}`,
    ) ?? []) {
      candidateIds.add(id);
    }
  }
  const colonIdx = account.key.indexOf(":");
  if (colonIdx > 0 && colonIdx + 1 < account.key.length) {
    candidateIds.add(account.key.slice(colonIdx + 1));
  }

  for (const id of candidateIds) {
    if (Object.hasOwn(usagePlanLabels, id)) {
      const override = usagePlanLabels[id as keyof typeof usagePlanLabels]?.trim();
      if (override) return override;
    }
  }

  const rawPlan = account.plan?.trim();
  if (!rawPlan) return undefined;
  const lower = rawPlan.toLowerCase();
  if (account.driver === "antigravity" && lower === "google account") {
    return undefined;
  }
  return SHORT_CODEX_PLAN_LABELS[lower] ?? rawPlan;
}

function accountDisplayName(account: LimitAccount): string {
  const trimmed = account.displayName?.trim();
  if (trimmed) return trimmed;
  if (account.email) {
    const [local = "", domain = ""] = account.email.split("@");
    const initials = `${local[0] ?? ""}${domain[0] ?? ""}`.toUpperCase();
    return initials || account.email;
  }
  return PROVIDER_DISPLAY_NAMES[account.driver] ?? String(account.driver);
}

/**
 * The model picker's initials for the instance that names an account on this client, as upstream's
 * Usage badges show them, by environment and instance id. `undefined` for a hub's account and for a
 * linked machine's reading, whose instance no picker here lists.
 */
export function accountPickerInitials(
  presentations: LimitPresentations,
): (account: LimitAccount) => string | undefined {
  const pickerByEnvironment = new Map<string, ReadonlyArray<ProviderInstanceEntry>>();
  return (account) => {
    const named = account.namedBy;
    if (named === undefined || isFleetSyntheticInstance(named.instanceId)) return undefined;
    let entries = pickerByEnvironment.get(named.environmentId);
    if (entries === undefined) {
      const providers = presentations.get(named.environmentId)?.serverConfig?.providers ?? [];
      entries = sortProviderInstanceEntries(
        deriveProviderInstanceEntries(
          providers.filter((provider) => !isFleetSyntheticInstance(provider.instanceId)),
        ),
      );
      pickerByEnvironment.set(named.environmentId, entries);
    }
    const entry = entries.find((candidate) => candidate.instanceId === named.instanceId);
    return (entry && resolveProviderInstanceInitials(entry, entries)) || undefined;
  };
}

/**
 * Resolves crisp, collision-free shorthand badges for every account in a provider pool: the model
 * picker's initials where `pickerInitials` names them and no other account in the pool shares them,
 * else (`A1`, `C2`, `W1`, `PE`, `C19`, ...) built on T3's native `resolveProviderInstanceInitials`.
 */
export function resolveAccountShorthands(
  accounts: readonly LimitAccount[],
  pickerInitials?: (account: LimitAccount) => string | undefined,
): ReadonlyMap<string, string> {
  // By key, not the pool's order (usage or reset time), so a number stays on its account.
  const ordered = accounts.toSorted((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
  const fromPicker = new Map<string, string>();
  const pickerCounts = new Map<string, number>();
  for (const account of ordered) {
    const initials = pickerInitials?.(account);
    if (!initials) continue;
    fromPicker.set(account.key, initials);
    pickerCounts.set(initials, (pickerCounts.get(initials) ?? 0) + 1);
  }
  const resolved = new Map<string, string>();
  const taken = new Set<string>();
  for (const [key, initials] of fromPicker) {
    if (pickerCounts.get(initials) !== 1) continue;
    resolved.set(key, initials);
    taken.add(initials);
  }

  const entries = ordered
    .filter((account) => !resolved.has(account.key))
    .map((account) => ({
      instanceId: account.key,
      driverKind: account.driver,
      displayName: accountDisplayName(account),
      enabled: true,
    }));

  const rawByKey = new Map<string, string>();
  const numberedKeys = new Set<string>();
  for (const entry of entries) {
    const words = entry.displayName
      .normalize("NFC")
      .replace(/[^\P{P}'’]+/gu, " ")
      .trim()
      .split(/\s+/u)
      .filter(Boolean);
    const lastWord = words[words.length - 1];
    // Preserve trailing plan numbers (e.g. "Plan 1" -> "P1", "Plan 19" -> "P19") so multi-digit
    // siblings never collide on "P1" and strip their shared prefix down to a bare digit.
    if (words.length >= 2 && lastWord && /^\d+$/u.test(lastWord)) {
      const firstChar = providerInstanceGlyphs(words[0]!)[0]?.toUpperCase() ?? "";
      if (firstChar) {
        rawByKey.set(entry.instanceId, `${firstChar}${lastWord}`);
        numberedKeys.add(entry.instanceId);
      }
    }
  }
  const nonNumberedEntries = entries.filter((entry) => !numberedKeys.has(entry.instanceId));
  for (const entry of nonNumberedEntries) {
    const native =
      resolveProviderInstanceInitials(entry, nonNumberedEntries) ||
      providerInstanceInitials(entry.displayName);
    rawByKey.set(entry.instanceId, native || "?");
  }

  // Deterministically disambiguate any remaining collisions (e.g. identical display names).
  const counts = new Map<string, number>();
  for (const value of rawByKey.values()) {
    counts.set(value, (counts.get(value) ?? 0) + 1);
  }
  for (const entry of entries) {
    const base = rawByKey.get(entry.instanceId) ?? "?";
    if ((counts.get(base) ?? 0) === 1 && !taken.has(base)) {
      taken.add(base);
      resolved.set(entry.instanceId, base);
      continue;
    }
    const prefix = providerInstanceGlyphs(base)[0]?.toUpperCase() || "A";
    let suffix = 1;
    let candidate = `${prefix}${suffix}`;
    while (taken.has(candidate)) {
      suffix += 1;
      candidate = `${prefix}${suffix}`;
    }
    taken.add(candidate);
    resolved.set(entry.instanceId, candidate);
  }
  return resolved;
}

const PLAN_WEIGHT_MAP: Readonly<Record<string, Readonly<Record<string, number>>>> = {
  codex: {
    plus: 1,
    "chatgpt plus subscription": 1,
    "pro 100": 5,
    "chatgpt pro 100 subscription": 5,
    "pro 200": 20,
    "chatgpt pro 200 subscription": 20,
  },
  claudeAgent: {
    pro: 1,
    max: 5,
    "max 5x": 5,
    "max 20x": 20,
    ultra: 20,
  },
};

function memberPlanCapacity(
  account: LimitAccount,
  kind: ServerProviderUsageWindow["kind"],
  resolvedPlan: string | undefined,
): number | undefined {
  const plan = (resolvedPlan ?? account.plan)?.trim().toLowerCase();
  if (!plan) return undefined;
  if (account.driver === "codex" && (kind === "session" || kind === "weekly")) {
    return PLAN_WEIGHT_MAP.codex?.[plan];
  }
  if (account.driver === "claudeAgent" && (kind === "session" || kind === "weekly")) {
    return PLAN_WEIGHT_MAP.claudeAgent?.[plan];
  }
  return undefined;
}

export interface BarSlice {
  readonly accountKey: string;
  readonly shorthand: string;
  readonly remainingPercent: number;
  readonly displayedPercent: number;
  readonly weightSharePercent: number;
  readonly widthPercent: number;
  readonly active: boolean;
}

/** A thinner blocked part would be a sliver, not a readable pattern. */
const MIN_BLOCKED_PERCENT = 1;

function computeBarSlices(
  poolWindow: LimitPoolWindow,
  shorthands: ReadonlyMap<string, string>,
  resolvedPlans: ReadonlyMap<string, string | undefined>,
  showUsed: boolean,
): {
  readonly slices: readonly BarSlice[];
  readonly activeSlices: readonly BarSlice[];
  readonly isDense: boolean;
  readonly weightedRemainingPercent: number;
  readonly blockedPercent: number;
  readonly blockedWidthPercent: number;
} {
  const capacities = poolWindow.members.map((member) =>
    memberPlanCapacity(member.account, poolWindow.kind, resolvedPlans.get(member.account.key)),
  );
  const useWeighted =
    capacities.length > 0 &&
    capacities.every((capacity): capacity is number => capacity !== undefined);
  const weights = useWeighted ? capacities : poolWindow.members.map(() => 1);
  const totalWeight = weights.reduce((sum, value) => sum + value, 0) || 1;

  let weightedRemainingSum = 0;
  let blockedWidthPercent = 0;
  const slices: Array<BarSlice> = poolWindow.members.map((member, index) => {
    const { usable: rem, blocked, displayed } = memberShares(member, showUsed);
    const weight = weights[index]!;
    const weightSharePercent = (weight / totalWeight) * 100;
    const widthPercent = (weight / totalWeight) * displayed;
    weightedRemainingSum += (weight / totalWeight) * rem;
    blockedWidthPercent += (weight / totalWeight) * blocked;
    return {
      accountKey: member.account.key,
      shorthand: shorthands.get(member.account.key) ?? "?",
      remainingPercent: rem,
      displayedPercent: displayed,
      weightSharePercent,
      widthPercent,
      active: widthPercent > 0.05,
    };
  });

  // The pool orders by next reset. Even a full window can report a different reset
  // on every probe. Keep the slices and badges together in stable account order.
  slices.sort((a, b) => a.accountKey.localeCompare(b.accountKey));
  const activeSlices = slices.filter((slice) => slice.active);
  const weightedRemainingPercent = Math.round(Math.max(0, Math.min(100, weightedRemainingSum)));
  const showBlocked = blockedWidthPercent >= MIN_BLOCKED_PERCENT;
  return {
    slices,
    activeSlices,
    isDense: activeSlices.length >= 12,
    weightedRemainingPercent,
    // From the rounded sums, so left, used and blocked always add up to 100.
    blockedPercent: showBlocked
      ? Math.round(weightedRemainingSum + blockedWidthPercent) - weightedRemainingPercent
      : 0,
    blockedWidthPercent: showBlocked ? blockedWidthPercent : 0,
  };
}

export type ResetUrgencyTier = "soon" | "mid" | "far";

export interface ResetPopoverRow {
  readonly accountKey: string;
  readonly shorthand: string;
  readonly accountName: string;
  readonly plan: string | undefined;
  readonly remainingPercent: number;
  readonly displayedPercent: number;
  readonly resetsAtMs: number | null;
  readonly hoursUntil: number | null;
  readonly tier: ResetUrgencyTier;
  readonly dayLabel: string;
  readonly clockLabel: string;
  readonly isDayBreak: boolean;
  readonly isBeforeBreak: boolean;
}

export interface ResetPopoverModel {
  readonly rows: readonly ResetPopoverRow[];
  readonly hasAnyPlan: boolean;
  readonly is12Hour: boolean;
  readonly earliestWindow: ServerProviderUsageWindow | null;
  readonly extraResetCount: number;
  readonly scrollable: boolean;
}

function calendarDayIndex(date: Date, timeZone: string | undefined): number {
  if (!timeZone) {
    return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / DAY_MS;
  }
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone,
    year: "numeric",
    month: "numeric",
    day: "numeric",
  }).formatToParts(date);
  const read = (type: Intl.DateTimeFormatPartTypes) =>
    Number(parts.find((entry) => entry.type === type)?.value);
  return Date.UTC(read("year"), read("month") - 1, read("day")) / DAY_MS;
}

function formatResetDayLabel(date: Date, nowMs: number, timeZone?: string): string {
  const diffDays = calendarDayIndex(date, timeZone) - calendarDayIndex(new Date(nowMs), timeZone);
  if (diffDays <= 0) return "Today";
  if (diffDays < 7) {
    return new Intl.DateTimeFormat("en-US", {
      weekday: "short",
      ...(timeZone ? { timeZone } : {}),
    }).format(date);
  }
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    ...(timeZone ? { timeZone } : {}),
  }).format(date);
}

function formatResetClockLabel(
  date: Date,
  timestampFormat: TimestampFormat,
  timeZone?: string,
): { readonly label: string; readonly is12Hour: boolean } {
  const is12Hour =
    timestampFormat === "12-hour"
      ? true
      : timestampFormat === "24-hour"
        ? false
        : resolveHour12(timestampFormat);
  const options: Intl.DateTimeFormatOptions = {
    hour: is12Hour ? "numeric" : "2-digit",
    minute: "2-digit",
    ...(timestampFormat === "locale" ? {} : { hour12: is12Hour }),
    ...(timeZone ? { timeZone } : {}),
  };
  const locale = timestampFormat === "locale" ? undefined : is12Hour ? "en-US" : "en-GB";
  return {
    label: new Intl.DateTimeFormat(locale, options).format(date),
    is12Hour,
  };
}

/**
 * Builds the `Upcoming resets` popover table model with rolling next-24h urgency tiers
 * (`< 24h` soon above divider, `24h-72h` mid, `>= 72h` far) and omits the Plan column cleanly
 * when no account in that window has a plan.
 */
export function buildResetPopoverModel(
  members: readonly LimitPoolMember[],
  shorthands: ReadonlyMap<string, string>,
  resolvedPlans: ReadonlyMap<string, string | undefined>,
  now: number,
  timestampFormat: TimestampFormat,
  showUsed: boolean,
  timeZone?: string,
): ResetPopoverModel {
  const items = members.map((member) => {
    const parsedAt = member.window.resetsAt ? Date.parse(member.window.resetsAt) : Number.NaN;
    const resetsAtMs = Number.isFinite(parsedAt) ? parsedAt : null;
    const hoursUntil = resetsAtMs === null ? null : (resetsAtMs - now) / HOUR_MS;
    const { usable: rem, displayed } = memberShares(member, showUsed);
    const tier: ResetUrgencyTier =
      hoursUntil === null ? "far" : hoursUntil < 24 ? "soon" : hoursUntil < 72 ? "mid" : "far";
    const date = resetsAtMs === null ? null : new Date(resetsAtMs);
    const clock = date
      ? formatResetClockLabel(date, timestampFormat, timeZone)
      : { label: "-", is12Hour: resolveHour12(timestampFormat) };
    return {
      member,
      accountKey: member.account.key,
      shorthand: shorthands.get(member.account.key) ?? "?",
      accountName: accountDisplayName(member.account),
      plan: resolvedPlans.get(member.account.key),
      remainingPercent: rem,
      displayedPercent: displayed,
      resetsAtMs,
      hoursUntil,
      tier,
      dayLabel: date ? formatResetDayLabel(date, now, timeZone) : "-",
      clockLabel: clock.label,
      is12Hour: clock.is12Hour,
    };
  });

  items.sort((left, right) => {
    const l = left.resetsAtMs ?? Number.POSITIVE_INFINITY;
    const r = right.resetsAtMs ?? Number.POSITIVE_INFINITY;
    return l - r || left.accountName.localeCompare(right.accountName);
  });

  let broke = false;
  const rows: Array<ResetPopoverRow> = items.map((item, index) => {
    const prev = index > 0 ? items[index - 1] : undefined;
    const next = items[index + 1];
    const isDayBreak =
      !broke &&
      item.hoursUntil !== null &&
      item.hoursUntil >= 24 &&
      prev !== undefined &&
      prev.hoursUntil !== null &&
      prev.hoursUntil < 24;
    if (isDayBreak) broke = true;
    const isBeforeBreak =
      item.hoursUntil !== null &&
      item.hoursUntil < 24 &&
      next !== undefined &&
      next.hoursUntil !== null &&
      next.hoursUntil >= 24;
    return {
      accountKey: item.accountKey,
      shorthand: item.shorthand,
      accountName: item.accountName,
      plan: item.plan,
      remainingPercent: item.remainingPercent,
      displayedPercent: item.displayedPercent,
      resetsAtMs: item.resetsAtMs,
      hoursUntil: item.hoursUntil,
      tier: item.tier,
      dayLabel: item.dayLabel,
      clockLabel: item.clockLabel,
      isDayBreak,
      isBeforeBreak,
    };
  });

  const timedItems = items.filter((item) => item.resetsAtMs !== null);
  const earliest = timedItems[0] ?? null;
  const extraResetCount =
    earliest === null
      ? 0
      : timedItems.filter((item) => Math.abs(item.resetsAtMs! - earliest.resetsAtMs!) >= MINUTE_MS)
          .length;

  return {
    rows,
    hasAnyPlan: rows.some((row) => row.plan !== undefined),
    is12Hour: items[0]?.is12Hour ?? resolveHour12(timestampFormat),
    earliestWindow: earliest?.member.window ?? null,
    extraResetCount,
    scrollable: rows.length > 8,
  };
}

export interface PreparedPoolWindow {
  readonly poolWindow: LimitPoolWindow;
  readonly baseLabel: string;
  readonly displayLabel: string;
  readonly description: string | undefined;
  readonly pace: PaceInfo | null;
  readonly slices: readonly BarSlice[];
  readonly activeSlices: readonly BarSlice[];
  readonly isDense: boolean;
  readonly headlineRemainingPercent: number;
  readonly headlineDisplayedPercent: number;
  /** Share of the pool the weekly limit blocks, as named and as drawn; 0 when none is. */
  readonly blockedPercent: number;
  readonly blockedWidthPercent: number;
  readonly resetModel: ResetPopoverModel;
}

export interface PreparedProviderPool {
  readonly pool: LimitPool;
  readonly isMultiAccount: boolean;
  readonly shorthands: ReadonlyMap<string, string>;
  readonly resolvedPlans: ReadonlyMap<string, string | undefined>;
  readonly windows: readonly PreparedPoolWindow[];
  readonly hiddenCount: number;
}

export function prepareProviderPool(input: {
  readonly pool: LimitPool;
  readonly now: number;
  readonly timestampFormat: TimestampFormat;
  readonly showUsed: boolean;
  readonly hiddenUsageWindows: readonly string[];
  readonly usagePlanLabels: UsagePlanLabels;
  readonly instanceIdsByKey?: ReadonlyMap<string, ReadonlyArray<string>> | undefined;
  readonly pickerInitials?: ((account: LimitAccount) => string | undefined) | undefined;
  readonly resolveWindowDetails?:
    | ((
        window: LimitPoolWindow,
      ) =>
        | { readonly label?: string | null | undefined; readonly description?: string | undefined }
        | undefined)
    | undefined;
  readonly timeZone?: string | undefined;
}): PreparedProviderPool {
  const {
    pool,
    now,
    timestampFormat,
    showUsed,
    hiddenUsageWindows,
    usagePlanLabels,
    instanceIdsByKey,
    pickerInitials,
    resolveWindowDetails,
    timeZone,
  } = input;

  const shorthands = resolveAccountShorthands(pool.accounts, pickerInitials);
  const resolvedPlans = new Map<string, string | undefined>(
    pool.accounts.map((account) => [
      account.key,
      resolveAccountPlan(account, usagePlanLabels, instanceIdsByKey),
    ]),
  );

  const displayed = displayLimitWindows(pool);
  let hiddenCount = 0;

  const visibleRaw = displayed.flatMap((poolWindow) => {
    const details = resolveWindowDetails?.(poolWindow);
    const baseLabel = formatWindowBaseLabel(pool.driver, poolWindow, details?.label);
    if (isWindowHidden(pool.driver, poolWindow, baseLabel, hiddenUsageWindows)) {
      hiddenCount += 1;
      return [];
    }
    if (shouldAutoHideShortWindow(poolWindow)) {
      return [];
    }
    const sliceResult = computeBarSlices(poolWindow, shorthands, resolvedPlans, showUsed);
    const headlineRemainingPercent =
      poolWindow.members.length === 1
        ? remainingPercent(poolWindow.members[0]!.window)
        : sliceResult.weightedRemainingPercent;
    // A suppressed session resets with the week, but its original clock still
    // measures pace. Never treat a weekly reset as a five-hour countdown.
    let paceLeft = poolWindow.paceRemainingPercent;
    if (paceLeft === null && pool.driver === "antigravity" && poolWindow.kind === "session") {
      const clocks = poolWindow.members
        .map((member) =>
          paceRemainingPercent(findRawAccountWindow(member.account, member.window), now),
        )
        .filter((clock) => clock !== null);
      if (clocks.length > 0)
        paceLeft = clocks.reduce((sum, clock) => sum + clock, 0) / clocks.length;
    }
    const pace = computePaceInfo(headlineRemainingPercent, paceLeft);
    const resetModel = buildResetPopoverModel(
      poolWindow.members,
      shorthands,
      resolvedPlans,
      now,
      timestampFormat,
      showUsed,
      timeZone,
    );
    return [
      {
        poolWindow,
        baseLabel,
        displayLabel: baseLabel,
        description: details?.description,
        pace,
        slices: sliceResult.slices,
        activeSlices: sliceResult.activeSlices,
        isDense: sliceResult.isDense,
        headlineRemainingPercent,
        headlineDisplayedPercent: showUsed
          ? 100 - headlineRemainingPercent - sliceResult.blockedPercent
          : headlineRemainingPercent,
        blockedPercent: sliceResult.blockedPercent,
        blockedWidthPercent: sliceResult.blockedWidthPercent,
        resetModel,
      } satisfies PreparedPoolWindow,
    ];
  });

  const windows = stripRedundantWindowPrefixes(visibleRaw);

  return {
    pool,
    isMultiAccount: pool.accounts.length > 1,
    shorthands,
    resolvedPlans,
    windows,
    hiddenCount,
  };
}
