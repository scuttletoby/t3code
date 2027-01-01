/**
 * Fork (prompt mirror): the shapes of `GET /api/fork/prompt-mirror` (a thread's cards: its tasks'
 * prompts and the prompt index's) and `GET /api/fork/prompt-index` (every open prompt with the
 * thread that shows it). Written by apps/server/src/fork, read by the web. Never a value.
 */
import * as Schema from "effect/Schema";

import { EnvironmentId, NodeId, ThreadId } from "./baseSchemas.ts";

export const PROMPT_MIRROR_PATH = "/api/fork/prompt-mirror";
export const PROMPT_INDEX_PATH = "/api/fork/prompt-index";

/**
 * `step`: a step only a person at that machine can take (`needs_you_step`); its label is the step.
 * A linked machine is sent one only when it asks for steps (prompt-index peer `with=steps`).
 */
export const MirrorKind = Schema.Literals(["question", "approval", "secret", "pairing", "step"]);
export type MirrorKind = typeof MirrorKind.Type;

/** Why a task's prompts are not known now: a linked machine's reasons, or a thread here unreadable. */
export const MirrorUnknownReason = Schema.Literals([
  "unlinked",
  "unreachable",
  "older",
  "refused",
  "unreadable",
]);
export type MirrorUnknownReason = typeof MirrorUnknownReason.Type;

/**
 * One card: a prompt that is open, one last seen open on a machine that is offline now, or a task
 * whose prompts are not known now.
 */
export const MirrorEntry = Schema.Struct({
  /** `null`: a thread's own prompt (the prompt index), not a delegated task's. */
  taskId: Schema.NullOr(NodeId),
  /** The task's (or, with no task, the thread's) title or prompt, short. */
  task: Schema.NullOr(Schema.String),
  /** `null`: this machine. */
  machine: Schema.NullOr(Schema.Struct({ environmentId: EnvironmentId, label: Schema.String })),
  /** The asking thread (the task's), on its machine: where the prompt is answered. */
  childThreadId: ThreadId,
  /** The prompt's id on its machine (request or card); `null` when not known. */
  promptId: Schema.NullOr(Schema.String),
  kind: Schema.NullOr(MirrorKind),
  /** A secret's or pairing card's label, an approval's kind, a step's whole text; never a value. */
  label: Schema.NullOr(Schema.String),
  /** A step's reason, in the agent's words; absent when it gave none, and from older builds. */
  link: Schema.optionalKey(Schema.String),
  code: Schema.optionalKey(Schema.String),
  why: Schema.optionalKey(Schema.String),
  /** The asking thread's project title, and when it asked (ms); absent from older builds. */
  project: Schema.optionalKey(Schema.String),
  since: Schema.optionalKey(Schema.Number),
  /** `offline`: open when its machine last answered; it cannot be answered until it is back. */
  status: Schema.Literals(["open", "unknown", "offline"]),
  reason: Schema.NullOr(MirrorUnknownReason),
});
export type MirrorEntry = typeof MirrorEntry.Type;

export const PromptMirror = Schema.Struct({
  threadId: ThreadId,
  entries: Schema.Array(MirrorEntry),
  /**
   * The account that messages from T3 or an agent to this thread wait for: out of usage until
   * `resetsAt`, or back (`null`) with other threads first. Absent: none waits (and older builds).
   */
  accountWait: Schema.optionalKey(
    Schema.Struct({ name: Schema.String, resetsAt: Schema.NullOr(Schema.String) }),
  ),
});
export type PromptMirror = typeof PromptMirror.Type;

/** Where a prompt shows: a thread, by its machine; `null`: no thread, the "Waiting on you" list. */
export const PromptIndexReading = Schema.NullOr(
  Schema.Struct({
    environmentId: EnvironmentId,
    threadId: ThreadId,
    /** The thread's title, when it is on the machine that answered. */
    title: Schema.NullOr(Schema.String),
  }),
);
export type PromptIndexReading = typeof PromptIndexReading.Type;

export const PromptIndex = Schema.Struct({
  unavailable: Schema.optionalKey(Schema.Boolean),
  entries: Schema.Array(Schema.Struct({ entry: MirrorEntry, reading: PromptIndexReading })),
});
export type PromptIndex = typeof PromptIndex.Type;
