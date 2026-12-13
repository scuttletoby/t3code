/**
 * Fork: the owner's per-thread rule for the account order (`accountThreadRules`, fork issue 881).
 * A thread without an entry follows the order (`follow`); `pin` keeps it on its own account; `pause`
 * never moves it either and, once the clean pause is built, holds its next tool call instead. Read
 * by the moves that take an existing thread off its account (the handoff's account plan).
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

const ACCOUNT_THREAD_RULES = ["follow", "pin", "pause"] as const;
export const AccountThreadRule = Schema.Literals(ACCOUNT_THREAD_RULES);
export type AccountThreadRule = typeof AccountThreadRule.Type;

/** The rule of a thread without an entry: the account order moves it, as before the setting. */
const ACCOUNT_THREAD_RULE_DEFAULT: AccountThreadRule = "follow";

/**
 * The most thread rules the settings hold. A save that would go over is refused (remove old rules
 * first); no rule is dropped to make room, since its thread would start following the order.
 */
export const ACCOUNT_THREAD_RULES_MAX = 500;

const isRule = (value: unknown): value is AccountThreadRule =>
  (ACCOUNT_THREAD_RULES as ReadonlyArray<unknown>).includes(value);

const isRecord = (value: unknown): value is { readonly [key: string]: unknown } =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/**
 * A save's rules: thread id to rule, `null` removes a thread's rule. Strict: a value that is not a
 * rule, or a blank key, is refused.
 */
export const AccountThreadRulesPatch = Schema.Record(
  Schema.String,
  Schema.NullOr(AccountThreadRule),
).check(
  Schema.makeFilter(
    (rules: { readonly [threadId: string]: unknown }) =>
      Object.keys(rules).every((threadId) => threadId.length > 0 && threadId.trim() === threadId),
    { expected: "thread ids (non-blank, no outer spaces) as keys" },
  ),
);

/**
 * The settings file's rules, read leniently with a warning: a `null` entry is dropped (the thread
 * follows the order), and any other value that is not a rule (a typo, a newer build's rule) reads
 * as `pin`, so a rule this build cannot read never moves its thread. A value that is not a map
 * reads as no rules. One bad entry never stops the settings file from loading.
 */
export const AccountThreadRulesFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    Schema.Record(Schema.String, AccountThreadRule),
    SchemaTransformation.transformEffect({
      decode: Effect.fn("AccountThreadRulesFromSettingsFile.decode")(function* (raw: unknown) {
        if (raw !== undefined && raw !== null && !isRecord(raw)) {
          yield* Effect.logWarning(
            "settings: accountThreadRules is not a map of thread ids to rules, so it reads as no rules (every thread follows the account order)",
          );
        }
        const entries = Object.entries(isRecord(raw) ? raw : {}).filter(
          ([, rule]) => rule !== null && rule !== undefined,
        );
        const unread = entries.filter(([, rule]) => !isRule(rule)).map(([threadId]) => threadId);
        if (unread.length > 0) {
          yield* Effect.logWarning(
            "settings: accountThreadRules entries that are not follow, pin or pause read as pin (the thread stays on its account); the next settings save writes them back as pin",
            { threads: unread },
          );
        }
        return Object.fromEntries(
          entries.map(([threadId, rule]) => [threadId, isRule(rule) ? rule : "pin"]),
        ) as { readonly [threadId: string]: AccountThreadRule };
      }),
      encode: (rules) => Effect.succeed(rules as unknown),
    }),
  ),
  Schema.withDecodingDefault(Effect.succeed({})),
);

/** A thread's rule: its own entry, else `follow`. */
export function accountThreadRuleOf(
  rules: { readonly [threadId: string]: AccountThreadRule } | undefined,
  threadId: string,
): AccountThreadRule {
  if (rules === undefined || !Object.hasOwn(rules, threadId)) return ACCOUNT_THREAD_RULE_DEFAULT;
  return rules[threadId] ?? ACCOUNT_THREAD_RULE_DEFAULT;
}
