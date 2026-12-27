/**
 * Fork (usage limits display settings, fork issue 2748): pure helpers for editing
 * `hiddenUsageWindows` and `usagePlanLabels` in Settings > Fork.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own settings copy is English only; upstream's translation catalogs hold no fork keys. */
import { PROVIDER_DISPLAY_NAMES } from "@t3tools/contracts/model";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import {
  HIDDEN_USAGE_WINDOWS_MAX,
  type UsagePlanLabels,
  type UsagePlanLabelsPatch,
} from "@t3tools/contracts/settings";

import { isWindowHidden } from "../../fork/fleetUsage/usageLimitsView.logic";

export interface DiscoveredUsageWindow {
  readonly key: string;
  readonly driver: ServerProvider["driver"];
  readonly driverLabel: string;
  readonly windowId: string;
  readonly rawLabel: string;
  readonly displayLabel: string;
}

export interface UsagePlanLabelRow {
  readonly instanceId: ProviderInstanceId;
  readonly displayName: string;
  readonly driverLabel: string;
  readonly detectedPlan: string | undefined;
  readonly override: string;
}

const SESSION_5H_MINS = 5 * 60;

function formatDiscoveredWindowLabel(
  driver: ServerProvider["driver"],
  window: {
    readonly id: string;
    readonly label: string;
    readonly windowDurationMins?: number | undefined;
  },
): string {
  const raw = window.label.trim();
  const is5h =
    window.windowDurationMins === SESSION_5H_MINS ||
    (window.windowDurationMins === undefined &&
      (window.id === "five_hour" || window.id.endsWith("-5h")));
  if (is5h) {
    if (/^session$/iu.test(raw)) return "5-hour";
    const dotted = /^(.+?)\s+·\s+session$/iu.exec(raw);
    if (dotted) return `${dotted[1]!.trim()} · 5-hour`;
    if (driver === "antigravity") {
      const spaced = /^(.+?)\s+session$/iu.exec(raw);
      if (spaced) return `${spaced[1]!.trim()} · 5-hour`;
    }
  }
  if (driver === "antigravity") {
    const spacedWeekly = /^(.+?)\s+weekly$/iu.exec(raw);
    if (spacedWeekly && !raw.includes(" · ")) {
      return `${spacedWeekly[1]!.trim()} · Weekly`;
    }
  }
  return raw;
}

/** Collects unique rate-limit windows currently reported by connected providers. */
export function discoverUsageWindows(
  providers: readonly ServerProvider[],
): readonly DiscoveredUsageWindow[] {
  const seen = new Map<string, DiscoveredUsageWindow>();
  for (const provider of providers) {
    if (!provider.enabled || !provider.usageLimits) continue;
    const driverLabel = PROVIDER_DISPLAY_NAMES[provider.driver] ?? String(provider.driver);
    for (const window of provider.usageLimits.windows) {
      const key = `${provider.driver}:${window.id}`;
      if (seen.has(key)) continue;
      seen.set(key, {
        key,
        driver: provider.driver,
        driverLabel,
        windowId: window.id,
        rawLabel: window.label,
        displayLabel: formatDiscoveredWindowLabel(provider.driver, window),
      });
    }
  }
  return [...seen.values()].sort(
    (left, right) =>
      left.driverLabel.localeCompare(right.driverLabel) ||
      left.displayLabel.localeCompare(right.displayLabel),
  );
}

/** Whether a discovered window is currently hidden by `hiddenUsageWindows`. */
export function isDiscoveredWindowHidden(
  window: DiscoveredUsageWindow,
  hiddenUsageWindows: readonly string[],
): boolean {
  return isWindowHidden(
    window.driver,
    { id: window.windowId, label: window.rawLabel },
    window.displayLabel,
    hiddenUsageWindows,
  );
}

/** Toggles a discovered window in `hiddenUsageWindows`. */
export function toggleHiddenUsageWindow(
  current: readonly string[],
  window: DiscoveredUsageWindow,
  hide: boolean,
): readonly string[] {
  if (hide) {
    if (isDiscoveredWindowHidden(window, current)) return current;
    if (current.length >= HIDDEN_USAGE_WINDOWS_MAX) return current;
    return [...current, window.key];
  }
  return current.filter(
    (entry) =>
      !isWindowHidden(
        window.driver,
        { id: window.windowId, label: window.rawLabel },
        window.displayLabel,
        [entry],
      ),
  );
}

export function addHiddenUsageWindowPattern(
  current: readonly string[],
  rawInput: string,
):
  | { readonly ok: true; readonly next: readonly string[] }
  | { readonly ok: false; readonly error: string } {
  const trimmed = rawInput.trim();
  if (!trimmed) return { ok: false, error: "Enter a window name, id, or bucket prefix." };
  if (trimmed.length > 160) {
    return { ok: false, error: "Pattern must be 160 characters or fewer." };
  }
  const lower = trimmed.toLowerCase();
  if (current.some((entry) => entry.toLowerCase() === lower)) {
    return { ok: false, error: `"${trimmed}" is already hidden.` };
  }
  if (current.length >= HIDDEN_USAGE_WINDOWS_MAX) {
    return {
      ok: false,
      error: `At most ${HIDDEN_USAGE_WINDOWS_MAX} hidden entries are supported.`,
    };
  }
  return { ok: true, next: [...current, trimmed] };
}

export function removeHiddenUsageWindowPattern(
  current: readonly string[],
  entry: string,
): readonly string[] {
  const lower = entry.toLowerCase();
  return current.filter((candidate) => candidate.toLowerCase() !== lower);
}

/** Builds one row per unique provider instance (plus any saved override keys not currently listed). */
export function usagePlanLabelRows(
  providers: readonly ServerProvider[],
  overrides: UsagePlanLabels,
): readonly UsagePlanLabelRow[] {
  const rows = new Map<string, UsagePlanLabelRow>();
  for (const provider of providers) {
    if (rows.has(provider.instanceId)) continue;
    const driverLabel = PROVIDER_DISPLAY_NAMES[provider.driver] ?? String(provider.driver);
    const rawPlan = provider.auth.label?.trim();
    const detectedPlan =
      rawPlan && !(provider.driver === "antigravity" && rawPlan.toLowerCase() === "google account")
        ? rawPlan
        : undefined;
    rows.set(provider.instanceId, {
      instanceId: provider.instanceId,
      displayName: provider.displayName?.trim() || driverLabel,
      driverLabel,
      detectedPlan,
      override: overrides[provider.instanceId] ?? "",
    });
  }
  for (const [instanceId, override] of Object.entries(overrides)) {
    if (rows.has(instanceId)) continue;
    const typedId = ProviderInstanceId.make(instanceId);
    rows.set(instanceId, {
      instanceId: typedId,
      displayName: instanceId,
      driverLabel: "Custom instance",
      detectedPlan: undefined,
      override,
    });
  }
  return [...rows.values()].sort(
    (left, right) =>
      left.driverLabel.localeCompare(right.driverLabel) ||
      left.displayName.localeCompare(right.displayName),
  );
}

/** Builds the patch object for saving or clearing one provider instance's plan label override. */
export function planLabelPatchForChange(
  instanceId: ProviderInstanceId,
  rawValue: string,
): UsagePlanLabelsPatch {
  const trimmed = rawValue.trim();
  return { [instanceId]: trimmed.length > 0 ? trimmed.slice(0, 64) : null };
}
