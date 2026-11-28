/**
 * Fork (prompt mirror): the prompt mirror's shape, written once. `GET /api/fork/prompt-mirror` lists
 * what a parent thread's open delegated tasks wait on as read-only cards (machine, kind, label,
 * status); the server writes it (apps/server/src/fork/promptMirror.ts) and the web reads it
 * (apps/web/src/components/fork/promptMirror). No secret value, pairing code or answer is in it.
 */
import * as Schema from "effect/Schema";

import { EnvironmentId, NodeId, ThreadId } from "./baseSchemas.ts";

export const PROMPT_MIRROR_PATH = "/api/fork/prompt-mirror";

export const MirrorKind = Schema.Literals(["question", "approval", "secret", "pairing"]);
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

/** One card: a prompt that is open, or a task whose prompts are not known now. */
export const MirrorEntry = Schema.Struct({
  taskId: NodeId,
  /** The task's title or prompt, short. */
  task: Schema.NullOr(Schema.String),
  /** `null`: this machine. */
  machine: Schema.NullOr(Schema.Struct({ environmentId: EnvironmentId, label: Schema.String })),
  /** The task's thread, on its machine: where the prompt is answered. */
  childThreadId: ThreadId,
  /** The prompt's id on its machine (request or card); `null` when not known. */
  promptId: Schema.NullOr(Schema.String),
  kind: Schema.NullOr(MirrorKind),
  /** A secret's or pairing card's label, an approval's kind; never a value. */
  label: Schema.NullOr(Schema.String),
  status: Schema.Literals(["open", "unknown"]),
  reason: Schema.NullOr(MirrorUnknownReason),
});
export type MirrorEntry = typeof MirrorEntry.Type;

export const PromptMirror = Schema.Struct({
  threadId: ThreadId,
  entries: Schema.Array(MirrorEntry),
});
export type PromptMirror = typeof PromptMirror.Type;
