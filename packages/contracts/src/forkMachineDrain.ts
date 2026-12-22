/**
 * Fork (issue 884): a machine's drain as its `/api/fork/machine-drain` route answers it, read and
 * pressed over `fork.ownerRead` / `fork.ownerAct` (forkOwnerViews.ts) by the app's Drain button.
 */
import * as Schema from "effect/Schema";

export const MachineDrainTrigger = Schema.Literals(["owner", "sleep"]);

export const MachineDrainRecord = Schema.Struct({
  by: Schema.String,
  /** `sleep`: the machine's sleep drained it and its wake ends it; `owner`: only an undrain does. */
  trigger: MachineDrainTrigger,
  since: Schema.String,
});

export const MachineDrainStatus = Schema.Struct({
  draining: Schema.Boolean,
  drain: Schema.NullOr(MachineDrainRecord),
  /** Draining, nothing still starting, and every thread at a safe point: the machine may go now. */
  drained: Schema.Boolean,
  startingWork: Schema.Number,
  notPaused: Schema.Array(
    Schema.Struct({
      threadId: Schema.String,
      title: Schema.String,
      why: Schema.String,
      since: Schema.NullOr(Schema.String),
    }),
  ),
});
export type MachineDrainStatus = typeof MachineDrainStatus.Type;

export const MachineDrainAnswer = Schema.Union([
  Schema.Struct({
    state: Schema.Literal("draining"),
    alreadyDraining: Schema.Boolean,
    drain: MachineDrainRecord,
  }),
  Schema.Struct({ state: Schema.Literal("refused"), reason: Schema.String }),
]);
export type MachineDrainAnswer = typeof MachineDrainAnswer.Type;

export const MachineUndrainAnswer = Schema.Union([
  Schema.Struct({ state: Schema.Literal("undrained"), drain: MachineDrainRecord }),
  Schema.Struct({ state: Schema.Literal("none"), drain: Schema.NullOr(MachineDrainRecord) }),
  Schema.Struct({ state: Schema.Literal("refused"), reason: Schema.String }),
]);
export type MachineUndrainAnswer = typeof MachineUndrainAnswer.Type;
