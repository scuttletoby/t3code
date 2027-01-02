/**
 * Fork: steps only a person at a machine can take (an OS permission dialog, a sign-in in that
 * machine's own window). Agents record them with `needs_you_step`; the "Waiting on you" page lists
 * them and its Done settles one (apps/server/src/fork/needsYou).
 */
import * as Schema from "effect/Schema";

import { ThreadId } from "./baseSchemas.ts";

/** `GET`: this machine's open steps. */
export const NEEDS_YOU_STEPS_PATH = "/api/fork/needs-you-steps";
/** `POST { id }`: a person did that step. */
export const NEEDS_YOU_STEP_DONE_PATH = "/api/fork/needs-you-steps/done";

/** One open step, as the page shows it. */
export const NeedsYouStep = Schema.Struct({
  id: Schema.String,
  /** The exact step, in the agent's words. */
  step: Schema.String,
  /** Why it is needed, in the agent's words; empty when it gave none. */
  link: Schema.optionalKey(Schema.String),
  code: Schema.optionalKey(Schema.String),
  why: Schema.String,
  /** The thread that recorded it. */
  threadId: ThreadId,
  /** That thread's title now; `null` when it is gone or cannot be read. */
  threadTitle: Schema.NullOr(Schema.String),
  /** Its project's title; absent when it cannot be read, and from older builds. */
  project: Schema.optionalKey(Schema.String),
  /** When it was recorded (ms since the epoch). */
  createdAt: Schema.Number,
});
export type NeedsYouStep = typeof NeedsYouStep.Type;

/** The machine's open steps, oldest first, or why they cannot be read. */
export const NeedsYouSteps = Schema.Union([
  Schema.Struct({ state: Schema.Literal("read"), steps: Schema.Array(NeedsYouStep) }),
  /** The file that keeps them cannot be read: never shown as "nothing waits". */
  Schema.Struct({ state: Schema.Literal("unreadable"), issue: Schema.String }),
]);
export type NeedsYouSteps = typeof NeedsYouSteps.Type;

/** What a Done press did. */
export const NeedsYouStepDoneAnswer = Schema.Struct({
  /** `done`: marked now; `already`: it was done or withdrawn before; `unknown`: no such step. */
  state: Schema.Literals(["done", "already", "unknown", "unreadable"]),
});
export type NeedsYouStepDoneAnswer = typeof NeedsYouStepDoneAnswer.Type;
