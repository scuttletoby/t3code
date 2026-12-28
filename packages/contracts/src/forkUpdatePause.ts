/**
 * Fork (issue 886 S14): the update pause of one machine as the app shows it. It is pushed while the
 * update barrier is up (`fork.updatePause`), and a person who may manage the machine ends it with
 * `fork.endUpdatePause` (forkOwnerViews.ts).
 */
import * as Schema from "effect/Schema";

export const UpdatePause = Schema.Struct({
  /** Which pause this is: ending it names this, so a late press never ends a newer one. */
  raisedAt: Schema.String,
  /**
   * `pausing`: agents stop between two steps, and a person may still end it. `stopping`: every agent
   * is paused and T3 is about to restart. `finishing`: T3 is back and the update is being checked.
   */
  phase: Schema.Literals(["pausing", "stopping", "finishing"]),
  /** The threads whose work it still waits for. */
  waitingFor: Schema.Array(Schema.Struct({ threadId: Schema.String, title: Schema.String })),
});
export type UpdatePause = typeof UpdatePause.Type;

export const EndUpdatePauseAnswer = Schema.Union([
  /** Work goes on. Automatic updates do not pause it again before `automaticAgainAt`. */
  Schema.Struct({ state: Schema.Literal("ended"), automaticAgainAt: Schema.String }),
  /** That pause was over already (another person pressed first, or the update ended). */
  Schema.Struct({ state: Schema.Literal("none") }),
  /** T3 is about to restart, or the update is being checked: nothing was changed. */
  Schema.Struct({ state: Schema.Literal("tooLate") }),
  Schema.Struct({ state: Schema.Literal("refused"), reason: Schema.String }),
]);
export type EndUpdatePauseAnswer = typeof EndUpdatePauseAnswer.Type;
