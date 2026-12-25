/**
 * Fork (usage limits display, fork issue 2748):
 * - `hiddenUsageWindows`: window ids, labels, or bucket prefixes hidden on Usage · Limits.
 * - `usagePlanLabels`: optional per-provider-instance plan label overrides (e.g. `Pro`) shown
 *   in the Usage · Limits reset popover when a provider does not report a plan tier.
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

import { TrimmedNonEmptyString } from "./baseSchemas.ts";
import { ProviderInstanceId } from "./providerInstance.ts";

export const HIDDEN_USAGE_WINDOWS_MAX = 200;
export const USAGE_PLAN_LABELS_MAX = 200;
const HIDDEN_WINDOW_MAX_LENGTH = 160;
const PLAN_LABEL_MAX_LENGTH = 64;

const isProviderInstanceId = Schema.is(ProviderInstanceId);
const isRecord = (value: unknown): value is { readonly [key: string]: unknown } =>
  typeof value === "object" && value !== null && !Array.isArray(value);

export const HiddenUsageWindowEntry = TrimmedNonEmptyString.check(
  Schema.isMaxLength(HIDDEN_WINDOW_MAX_LENGTH),
);

/** Strict on save: non-blank trimmed entries, unique case-insensitively, within the cap. */
export const HiddenUsageWindows = Schema.Array(HiddenUsageWindowEntry).check(
  Schema.makeFilter(
    (entries) =>
      entries.length <= HIDDEN_USAGE_WINDOWS_MAX &&
      new Set(entries.map((entry) => entry.toLowerCase())).size === entries.length,
    { expected: `at most ${HIDDEN_USAGE_WINDOWS_MAX} distinct non-blank window entries` },
  ),
);
export type HiddenUsageWindows = typeof HiddenUsageWindows.Type;

function readHiddenUsageWindows(raw: unknown): HiddenUsageWindows {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const result: Array<string> = [];
  for (const item of raw) {
    if (typeof item !== "string") continue;
    const trimmed = item.trim();
    if (trimmed.length === 0 || trimmed.length > HIDDEN_WINDOW_MAX_LENGTH) continue;
    const key = trimmed.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(trimmed);
    if (result.length >= HIDDEN_USAGE_WINDOWS_MAX) break;
  }
  return result;
}

/** Lenient settings-file read: drops bad or duplicate entries so the rest of the file loads. */
export const HiddenUsageWindowsFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    Schema.toType(HiddenUsageWindows),
    SchemaTransformation.transformEffect({
      decode: Effect.fn("HiddenUsageWindowsFromSettingsFile.decode")(function* (raw: unknown) {
        const entries = readHiddenUsageWindows(raw);
        if (
          raw !== undefined &&
          raw !== null &&
          (!Array.isArray(raw) || raw.length !== entries.length)
        ) {
          yield* Effect.logWarning(
            "settings: hiddenUsageWindows entries that are blank, too long, non-strings, or duplicates are ignored; the next settings save writes the cleaned list back to the file",
            { value: raw },
          );
        }
        return entries;
      }),
      encode: (entries) => Effect.succeed(entries as unknown),
    }),
  ),
  Schema.withDecodingDefault(Effect.succeed([])),
);

export const UsagePlanLabel = TrimmedNonEmptyString.check(
  Schema.isMaxLength(PLAN_LABEL_MAX_LENGTH),
);
export type UsagePlanLabel = typeof UsagePlanLabel.Type;

export const UsagePlanLabels = Schema.Record(ProviderInstanceId, UsagePlanLabel);
export type UsagePlanLabels = typeof UsagePlanLabels.Type;

/** Strict patch: provider instance id to non-blank plan label, or `null` to remove an override. */
export const UsagePlanLabelsPatch = Schema.Record(
  ProviderInstanceId,
  Schema.NullOr(UsagePlanLabel),
);
export type UsagePlanLabelsPatch = typeof UsagePlanLabelsPatch.Type;

function readUsagePlanLabels(raw: unknown): UsagePlanLabels {
  if (!isRecord(raw)) return {};
  const result: Record<string, string> = {};
  for (const [key, value] of Object.entries(raw)) {
    if (!isProviderInstanceId(key)) continue;
    if (typeof value !== "string") continue;
    const trimmed = value.trim();
    if (trimmed.length === 0 || trimmed.length > PLAN_LABEL_MAX_LENGTH) continue;
    result[key] = trimmed;
    if (Object.keys(result).length >= USAGE_PLAN_LABELS_MAX) break;
  }
  return result as UsagePlanLabels;
}

/** Lenient settings-file read: drops invalid entries so the rest of the file loads. */
export const UsagePlanLabelsFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    Schema.toType(UsagePlanLabels),
    SchemaTransformation.transformEffect({
      decode: Effect.fn("UsagePlanLabelsFromSettingsFile.decode")(function* (raw: unknown) {
        const labels = readUsagePlanLabels(raw);
        if (
          raw !== undefined &&
          raw !== null &&
          (!isRecord(raw) ||
            Object.entries(raw).filter(([, value]) => value !== null && value !== undefined)
              .length !== Object.keys(labels).length)
        ) {
          yield* Effect.logWarning(
            "settings: usagePlanLabels entries that are not valid provider instance ids or non-blank strings are ignored; the next settings save writes the cleaned map back to the file",
            { value: raw },
          );
        }
        return labels;
      }),
      encode: (labels) => Effect.succeed(labels as unknown),
    }),
  ),
  Schema.withDecodingDefault(Effect.succeed({})),
);
