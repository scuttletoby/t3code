/**
 * Fork (issue 3058): a project's pull request hold rule. While a pull request carries one of the
 * project's skip labels and its only failed check is the project's hold check (cancelled checks do
 * not count as failures here), neither the supervisor (`target_failed`) nor a pull request watch's
 * failed-check wake fires. Project-only; absent behaves as upstream.
 */
import * as Effect from "effect/Effect";
import * as Equal from "effect/Equal";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

/** Default skip labels shared with `/api/fork/pr-steps`; always included when a hold is configured. */
export const DEFAULT_PULL_REQUEST_SKIP_LABELS = ["do-not-touch"] as const;

/** Most project skip labels accepted, matching `/api/fork/pr-steps`. */
export const PULL_REQUEST_HOLD_LABELS_MAX = 20;

const PullRequestHoldLabel = Schema.String.check(
  Schema.isPattern(/^[^\n\r]{1,50}$/u),
  Schema.makeFilter((value: string) => value.trim().length > 0, {
    expected: "a non-blank label name of 1 to 50 characters without line breaks",
  }),
);

const PullRequestHoldCheck = Schema.String.check(
  Schema.isPattern(/^[^\n\r]{1,200}$/u),
  Schema.makeFilter((value: string) => value.trim().length > 0, {
    expected: "a non-blank check name of 1 to 200 characters without line breaks",
  }),
);

const PullRequestHoldStored = Schema.Struct({
  /** Exact name of the project's hold check. */
  check: PullRequestHoldCheck,
  /**
   * Project skip labels that put a pull request on hold on purpose (combined with
   * {@link DEFAULT_PULL_REQUEST_SKIP_LABELS}).
   */
  labels: Schema.Array(PullRequestHoldLabel)
    .check(Schema.isMaxLength(PULL_REQUEST_HOLD_LABELS_MAX))
    .pipe(Schema.withDecodingDefault(Effect.succeed([]))),
});

/**
 * The setting as the server holds it. `unreadable` is set only when the file's value is bad: kept
 * so a save of another setting writes it back unchanged, while the hold rule reads as off.
 */
export const PullRequestHold = Schema.Struct({
  check: Schema.String,
  labels: Schema.Array(Schema.String).pipe(Schema.withDecodingDefault(Effect.succeed([]))),
  unreadable: Schema.optionalKey(Schema.Unknown),
});
export type PullRequestHold = typeof PullRequestHold.Type;

const REFUSE_UNKNOWN_KEYS = { onExcessProperty: "error" } as const;
const decodeStoredOption = Schema.decodeUnknownOption(PullRequestHoldStored);
const decodePatchStored = Schema.decodeUnknownEffect(PullRequestHoldStored);

const isStoredValue = (raw: unknown): boolean =>
  decodeStoredOption(raw, REFUSE_UNKNOWN_KEYS)._tag === "Some";

/**
 * The settings file's value. A bad value reads as off with a warning, never half on; the rest of
 * the file still loads, and the person's value is kept in `unreadable` until saved anew.
 */
export const PullRequestHoldFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    PullRequestHold,
    SchemaTransformation.transformEffect({
      decode: Effect.fn("PullRequestHoldFromSettingsFile.decode")(function* (raw: unknown) {
        const decoded = decodeStoredOption(raw, REFUSE_UNKNOWN_KEYS);
        if (decoded._tag === "Some") return decoded.value;
        yield* Effect.logWarning(
          "settings: invalid pullRequestHold read as off; kept as written until you fix it in settings",
        );
        return { check: "", labels: [], unreadable: raw };
      }),
      encode: (hold) => Effect.succeed("unreadable" in hold ? hold.unreadable : hold),
    }),
  ),
);

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isKeptUnreadable = (raw: unknown): boolean =>
  isRecord(raw) &&
  Object.hasOwn(raw, "unreadable") &&
  Object.keys(raw).every((key) => key === "unreadable" || key === "check" || key === "labels") &&
  (raw.check === undefined || raw.check === "") &&
  (raw.labels === undefined || (Array.isArray(raw.labels) && raw.labels.length === 0)) &&
  !isStoredValue(raw.unreadable);

/**
 * A project's value in a save: strict, but a kept unreadable value passes back unchanged when a
 * client resends the project's whole entry (checked by {@link isKeptPullRequestHoldUnchanged}).
 */
export const PullRequestHoldProjectPatch = Schema.Unknown.pipe(
  Schema.decodeTo(
    PullRequestHold,
    SchemaTransformation.transformEffect({
      decode: (raw: unknown) =>
        isKeptUnreadable(raw)
          ? Effect.succeed({
              check: "",
              labels: [],
              unreadable: (raw as { readonly unreadable: unknown }).unreadable,
            } as typeof PullRequestHold.Encoded)
          : decodePatchStored(raw, REFUSE_UNKNOWN_KEYS).pipe(
              Effect.mapError((error) => error.issue),
              Effect.map((value): typeof PullRequestHold.Encoded => value),
            ),
      encode: (hold: typeof PullRequestHold.Encoded) => Effect.succeed(hold as unknown),
    }),
  ),
);

/** Whether a project's value in a save is either readable or the unreadable value stored for it. */
export function isKeptPullRequestHoldUnchanged(
  stored: PullRequestHold | null | undefined,
  next: PullRequestHold | null | undefined,
): boolean {
  if (next == null || !Object.hasOwn(next, "unreadable")) return true;
  return (
    stored != null &&
    Object.hasOwn(stored, "unreadable") &&
    Equal.equals(stored.unreadable, next.unreadable)
  );
}

/** Resolved hold rule for one project: exact hold check name and lower-cased skip labels. */
export interface EffectivePullRequestHold {
  readonly check: string;
  readonly labels: ReadonlyArray<string>;
}

/** The active hold rule for one project, or undefined when unset, empty or unreadable. */
export function effectivePullRequestHold(
  setting: PullRequestHold | null | undefined,
): EffectivePullRequestHold | undefined {
  if (setting === undefined || setting === null || "unreadable" in setting) return undefined;
  const check = setting.check.trim();
  if (check === "") return undefined;
  const labels = [
    ...new Set(
      [...DEFAULT_PULL_REQUEST_SKIP_LABELS, ...setting.labels]
        .map((label) => label.trim().toLowerCase())
        .filter((label) => label.length > 0),
    ),
  ];
  return { check, labels };
}

/**
 * True only when the project configures a hold rule, the pull request's labels were read and
 * include one of the project's skip labels (case-insensitive), at least one check failed (cancelled
 * checks are excluded by callers), and every failed check is the project's hold check.
 */
export function isPullRequestHeldOnPurpose(input: {
  readonly hold: EffectivePullRequestHold | undefined;
  readonly prLabels: ReadonlyArray<string> | undefined;
  readonly failedChecks: ReadonlyArray<string>;
}): boolean {
  const { hold, prLabels, failedChecks } = input;
  if (hold === undefined || prLabels === undefined || failedChecks.length === 0) return false;
  const normalized = new Set(prLabels.map((label) => label.trim().toLowerCase()));
  if (!hold.labels.some((label) => normalized.has(label))) return false;
  return failedChecks.every((name) => name === hold.check);
}
