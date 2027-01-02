/**
 * Fork: what a machine says about a protected project, and what a person answers at setup. The
 * screens and `t3 protect` both speak it. Nothing sends it yet: no route, setting or command does.
 */
import * as Schema from "effect/Schema";

import { IsoDateTime, ProjectId, TrimmedNonEmptyString } from "./baseSchemas.ts";
import { ProtectedHostKind } from "./forkProtectedProjects.ts";
import { ProviderDriverKind, ProviderInstanceId } from "./providerInstance.ts";

/**
 * A reason as it travels. The key is open text: a newer machine may know a reason this app does
 * not, and then its own English sentence is shown instead of none.
 */
export const ProtectedReasonSent = Schema.Struct({
  key: TrimmedNonEmptyString,
  blanks: Schema.optionalKey(Schema.Record(Schema.String, Schema.String)),
  text: TrimmedNonEmptyString,
});
export type ProtectedReasonSent = typeof ProtectedReasonSent.Type;

export const ProtectedAgents = Schema.Literals(["held-back", "start", "unknown"]);
export type ProtectedAgents = typeof ProtectedAgents.Type;

/** Not protected, and what T3 on that machine does about it. */
const Refused = {
  reason: ProtectedReasonSent,
  /**
   * Does T3 there hold agents back? Without a record it does not, and the screen has to say so.
   * Only the gate knows; "unknown" says nothing about it.
   */
  agents: ProtectedAgents,
  /** The system was seen to keep the folder closed all the same. */
  staysClosed: Schema.Boolean,
};

/** What does not open the folder to Free time, but has to be told beside "Protected". */
export const ProtectedNote = Schema.Literals(["localhost-open", "watcher-off", "links-out"]);
export type ProtectedNote = typeof ProtectedNote.Type;

/** One machine's answer about one project, true at the moment it was sent and never kept. */
export const ProtectedMachineReport = Schema.Union([
  /** Nothing was set up here. */
  Schema.Struct({ state: Schema.Literal("none") }),
  Schema.Struct({
    state: Schema.Literal("testing"),
    /** The end of the last good test. */
    testedAt: Schema.optionalKey(IsoDateTime),
  }),
  Schema.Struct({
    state: Schema.Literal("closed"),
    testedAt: IsoDateTime,
    /** How long ago that was when this was sent: the two clocks may differ. */
    testedMsAgo: Schema.Number,
    notes: Schema.optionalKey(Schema.Array(ProtectedNote)),
  }),
  Schema.Struct({ state: Schema.Literal("refused"), ...Refused }),
]);
export type ProtectedMachineReport = typeof ProtectedMachineReport.Type;

/** A link out of the project, and the folder it leads to. */
export const ProtectedLink = Schema.Struct({ link: Schema.String, target: Schema.String });
export type ProtectedLink = typeof ProtectedLink.Type;

export const ProtectedDevice = Schema.Struct({
  id: TrimmedNonEmptyString,
  name: TrimmedNonEmptyString,
  kind: Schema.Literals(["phone", "browser", "desktop-app"]),
  /** What a desktop app says. No answer counts as "yes". */
  agents: Schema.optionalKey(Schema.Literals(["yes", "no"])),
});
export type ProtectedDevice = typeof ProtectedDevice.Type;

/** What the setup screens need to know before they can ask. */
export const ProtectedPlan = Schema.Struct({
  machine: TrimmedNonEmptyString,
  host: ProtectedHostKind,
  /**
   * Where the computer's own question appears. "command": nobody sits at it, so setup runs as
   * `t3 protect` in an administrator window.
   */
  setup: Schema.Literals(["screen", "command"]),
  project: Schema.Struct({ id: ProjectId, title: Schema.String, folder: Schema.String }),
  accounts: Schema.Array(
    Schema.Struct({
      instanceId: ProviderInstanceId,
      driver: ProviderDriverKind,
      provider: TrimmedNonEmptyString,
      name: TrimmedNonEmptyString,
      /** False: nobody tested this provider on a protected project, so it cannot be picked. */
      proven: Schema.Boolean,
    }),
  ),
  otherProjects: Schema.Array(Schema.Struct({ id: ProjectId, title: Schema.String })),
  links: Schema.Array(ProtectedLink),
  /** Setup has to remove old copies of the drive: the project can be read in them. */
  oldCopies: Schema.Boolean,
  devices: Schema.Array(ProtectedDevice),
});
export type ProtectedPlan = typeof ProtectedPlan.Type;

export const ProtectedPlace = Schema.Literals(["free-time", "no-agents"]);
export type ProtectedPlace = typeof ProtectedPlace.Type;

/** "own-network": not through T3 Connect. */
export const ProtectedDeviceAnswer = Schema.Literals(["allow", "own-network", "no"]);
export type ProtectedDeviceAnswer = typeof ProtectedDeviceAnswer.Type;

export const ProtectedAnswers = Schema.Struct({
  projectId: ProjectId,
  account: ProviderInstanceId,
  otherProjects: Schema.Array(Schema.Struct({ id: ProjectId, place: ProtectedPlace })),
  /** Every link that was asked about. A link without an answer: not protected. */
  links: Schema.Array(Schema.Struct({ target: Schema.String, protect: Schema.Boolean })),
  removeOldCopies: Schema.Boolean,
  devices: Schema.Array(
    Schema.Struct({ id: TrimmedNonEmptyString, answer: ProtectedDeviceAnswer }),
  ),
});
export type ProtectedAnswers = typeof ProtectedAnswers.Type;

/** How a setup, repair or undo ended. Never "protected": only a report says that. */
export const ProtectedOutcome = Schema.Union([
  Schema.Struct({ result: Schema.Literal("done") }),
  /** Nothing was changed yet: setup found more to ask. */
  Schema.Struct({
    result: Schema.Literal("questions"),
    links: Schema.Array(ProtectedLink),
    oldCopies: Schema.Boolean,
  }),
  /** Undo would delete what Free time made. Nothing was changed yet. */
  Schema.Struct({
    result: Schema.Literal("undo-questions"),
    freeTimeFiles: Schema.Number,
    folder: Schema.String,
  }),
  Schema.Struct({
    result: Schema.Literal("undone"),
    /** What could not be put back. */
    left: Schema.Array(Schema.String),
    /** The last of Free time's account goes when the computer starts again. */
    atNextStart: Schema.Boolean,
  }),
  /** The person said no to the computer's own question. */
  Schema.Struct({ result: Schema.Literal("declined") }),
  Schema.Struct({ result: Schema.Literal("refused"), ...Refused }),
]);
export type ProtectedOutcome = typeof ProtectedOutcome.Type;
