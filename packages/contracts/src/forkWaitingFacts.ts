/**
 * Fork (issue 3290): what a machine knows about the "Waiting on you" rows that no other read says:
 * since when a provider is signed out, which version runs here since when, and which owner
 * questions the daily check flagged. What the machine did not see begin is left out, never guessed.
 */
import * as Schema from "effect/Schema";

/** One question the daily check (fork-kit/gardener, waiting-list) says to check again. */
export const QuestionCheck = Schema.Struct({
  /** `owner/name` on GitHub. */
  repository: Schema.String,
  number: Schema.Number,
  /** `issue-closed`, `issue-decided`, `file-changed` or `too-many-references`; a newer check may say more. */
  reason: Schema.String,
  /** The issue `issue-closed` and `issue-decided` name. */
  issue: Schema.optionalKey(Schema.Number),
  /** When the check ran (ms since the epoch): a question asked again later is not flagged by it. */
  checkedAt: Schema.Number,
});
export type QuestionCheck = typeof QuestionCheck.Type;

export const WaitingFacts = Schema.Struct({
  /** Provider instance id to when its sign-in ended (ms). */
  signedOutSince: Schema.Record(Schema.String, Schema.Number),
  /** The version running here and when it first ran (ms). */
  build: Schema.optionalKey(Schema.Struct({ version: Schema.String, since: Schema.Number })),
  questionChecks: Schema.Union([
    Schema.Struct({ state: Schema.Literal("read"), questions: Schema.Array(QuestionCheck) }),
    /** Never shown as "nothing flagged". */
    Schema.Struct({ state: Schema.Literal("unreadable") }),
  ]),
});
export type WaitingFacts = typeof WaitingFacts.Type;
