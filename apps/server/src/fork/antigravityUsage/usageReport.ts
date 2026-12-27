/**
 * Fork: reads the Antigravity CLI's own `/usage` report (`antigravity -p /usage --output-format
 * json`). It is the CLI's supported command, so T3 calls no Google API and uses no token itself
 * (it copies the instance's sign-in file for the run, see antigravityLimits.ts).
 */
import type { ServerProviderUsageWindow } from "@t3tools/contracts/providerUsageLimits";
import { compareSemverVersions } from "@t3tools/shared/semver";
import * as DateTime from "effect/DateTime";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

/** The oldest CLI whose `/usage` report was checked: it answers without a model turn. */
const MINIMUM_USAGE_CLI_VERSION = "1.5.18";

export const USAGE_ARGS = ["-p", "/usage", "--output-format", "json", "--print-timeout", "25s"];

const WINDOW_MINS: Record<string, number> = { "5h": 5 * 60, weekly: 7 * 24 * 60 };

const Bucket = Schema.Struct({
  id: Schema.NonEmptyString,
  window: Schema.optional(Schema.String),
  name: Schema.optional(Schema.String),
  remaining_fraction: Schema.optional(Schema.Number),
  reset_time: Schema.optional(Schema.String),
  disabled: Schema.optional(Schema.Boolean),
});
const Report = Schema.Struct({
  status: Schema.optional(Schema.String),
  num_turns: Schema.optional(Schema.Number),
  usage: Schema.optional(Schema.Struct({ total_tokens: Schema.optional(Schema.Number) })),
  command: Schema.optional(
    Schema.Struct({
      name: Schema.optional(Schema.String),
      data: Schema.optional(
        Schema.Struct({
          groups: Schema.optional(
            Schema.Array(
              Schema.Struct({
                name: Schema.optional(Schema.String),
                buckets: Schema.optional(Schema.Array(Bucket)),
              }),
            ),
          ),
        }),
      ),
    }),
  ),
});
const decodeReport = Schema.decodeUnknownOption(Schema.fromJsonString(Report));

export type UsageOutcome =
  | { readonly _tag: "reading"; readonly windows: ReadonlyArray<ServerProviderUsageWindow> }
  /** `stop` marks a CLI that must not run `/usage` again: it would spend a model turn. */
  | { readonly _tag: "failed"; readonly message: string; readonly stop?: boolean };

const failed = (message: string, stop?: boolean): UsageOutcome =>
  stop ? { _tag: "failed", message, stop } : { _tag: "failed", message };

export const MESSAGES = {
  /** Only for a report the CLI printed that T3 cannot read; a run that never got there says why. */
  unreadable: "Antigravity's /usage report could not be read. Refresh limits to retry.",
  noProfile:
    "T3 could not find this instance's Antigravity profile, so it does not ask it for limits.",
  notPrepared:
    "T3 could not prepare this Antigravity instance for its /usage report. Refresh limits to retry.",
  notStarted: "T3 could not start Antigravity's /usage report. Refresh limits to retry.",
  noLimits: "Antigravity's /usage report had no limits.",
  signedOut: "Antigravity says it is not signed in. Sign in again to see limits.",
  spentTurn: "This Antigravity CLI answers /usage with a model turn, so T3 stopped asking it.",
  timedOut: "Antigravity's /usage report took longer than 30 seconds. Refresh limits to retry.",
  noVersion:
    "T3 does not know this Antigravity CLI's version yet, so it does not ask it for limits. Start a chat with this instance once.",
  noSignIn: "T3 could not find this instance's Antigravity sign-in. Sign in again to see limits.",
  keyringSignIn:
    "This instance's Antigravity sign-in is in the system keyring, which other accounts share, so T3 does not ask it for limits.",
  tooOld: (version: string) =>
    `Antigravity CLI ${version} is older than ${MINIMUM_USAGE_CLI_VERSION}; update it to see limits.`,
} as const;

const RELEASE_VERSION = /^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]*)?$/;

/** A version T3 can compare, or undefined: null, empty, the probe's "unknown" or a partial one. */
export function knownVersion(version: string | null | undefined): string | undefined {
  const trimmed = version?.trim();
  return trimmed && RELEASE_VERSION.test(trimmed) ? trimmed : undefined;
}

/** null when the CLI may report usage; otherwise why not. */
export function versionIssue(version: string | null | undefined): string | null {
  const known = knownVersion(version);
  if (known === undefined) return MESSAGES.noVersion;
  return compareSemverVersions(known, MINIMUM_USAGE_CLI_VERSION) < 0
    ? MESSAGES.tooOld(known)
    : null;
}

const SIGNED_OUT =
  /sign[ -]?in|log[ -]?in|not authenticated|unauthenticated|authentication required/i;

function family(groupName: string | undefined, bucketId: string): string {
  if (bucketId.startsWith("gemini-argon-")) return groupName?.trim() || "Gemini Argon";
  if (bucketId.startsWith("gemini-carbon-")) return groupName?.trim() || "Gemini Carbon";
  if (bucketId.startsWith("gemini-")) return "Gemini";
  if (bucketId.startsWith("3p-")) return "Claude & GPT (shared)";
  return groupName?.trim() || bucketId;
}

function isoTime(value: string | undefined): string | undefined {
  const parsed = value ? DateTime.make(value) : Option.none();
  return Option.isSome(parsed) ? DateTime.formatIso(parsed.value) : undefined;
}

/**
 * Same window ids, labels and kinds as the quota summary T3 read before, so stored readings and
 * pacing keep matching. Only the shape is ever logged: the report names the account.
 */
export function parseUsageReport(stdout: string, stderr = ""): UsageOutcome {
  const report = decodeReport(stdout.trim());
  if (Option.isNone(report)) {
    return failed(SIGNED_OUT.test(stderr) ? MESSAGES.signedOut : MESSAGES.unreadable);
  }
  const { status, num_turns: turns, usage, command } = report.value;
  if ((turns ?? 0) > 0 || (usage?.total_tokens ?? 0) > 0) return failed(MESSAGES.spentTurn, true);
  if (status !== "SUCCESS" || command?.name !== "usage" || !command.data?.groups) {
    return failed(SIGNED_OUT.test(stderr) ? MESSAGES.signedOut : MESSAGES.unreadable);
  }
  const windows = new Map<string, ServerProviderUsageWindow>();
  for (const group of command.data.groups) {
    for (const bucket of group.buckets ?? []) {
      const remaining = bucket.remaining_fraction;
      if (bucket.disabled || remaining === undefined || !Number.isFinite(remaining)) continue;
      const weekly = bucket.window === "weekly";
      const session = bucket.window === "5h";
      const windowDurationMins = WINDOW_MINS[bucket.window ?? ""];
      const resetsAt = isoTime(bucket.reset_time);
      windows.set(bucket.id, {
        id: bucket.id,
        label: `${family(group.name, bucket.id)} · ${weekly ? "Weekly" : session ? "5-hour" : bucket.name?.trim() || "Quota"}`,
        kind: weekly ? "weekly" : session ? "session" : "other",
        usedPercent: (1 - Math.max(0, Math.min(1, remaining))) * 100,
        ...(resetsAt ? { resetsAt } : {}),
        ...(windowDurationMins === undefined ? {} : { windowDurationMins }),
      });
    }
  }
  return windows.size === 0
    ? failed(MESSAGES.noLimits)
    : { _tag: "reading", windows: [...windows.values()] };
}
