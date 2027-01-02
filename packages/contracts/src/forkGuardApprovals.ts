/**
 * Fork (issue 1824): a command an agent guard refused, waiting for a person to approve it once.
 * A guard hook writes `requests/<id>.json` in the server's `guard-approvals` folder and refuses at
 * once; the "Waiting on you" page and the top orchestrator thread list it, and one tap writes
 * `decisions/<id>.json` and wakes the thread that hit the guard (apps/server/src/fork/guardApprovals).
 */
import * as Schema from "effect/Schema";

/** `GET`: the pending requests, newest first. */
export const GUARD_APPROVALS_PATH = "/api/fork/guard-approvals";
/** `POST { id, decision, commandSha256, cwd }`: a person's Approve or Decline of what the page showed. */
export const GUARD_APPROVAL_DECIDE_PATH = "/api/fork/guard-approvals/decide";
/** `POST { guard, threadId, inputSha256, toolUseId? }`: loopback-only consume of a UI-approved one-time override. */
export const GUARD_APPROVAL_CONSUME_PATH = "/api/fork/guard-approvals/consume";

export const GuardApprovalKind = Schema.Literals(["command", "override"]);
export type GuardApprovalKind = typeof GuardApprovalKind.Type;

/** One pending request, as the page shows it. Every text is the guard's, shown as it is. */
export const GuardApproval = Schema.Struct({
  id: Schema.String,
  /** The guard that refused, e.g. `actions-disable-guard`, `usage-guard`, `model-guard`. */
  guard: Schema.String,
  /** `"command"` (default): shell command approval; `"override"`: one-time guard override for a start. */
  kind: Schema.optionalKey(GuardApprovalKind),
  /**
   * For `"override"` requests: the provider, model and effort its payload picks, then its task title.
   * The server derives it from `command`; the request file's own title is never shown.
   */
  title: Schema.optionalKey(Schema.String),
  /** Tool name for `"override"` requests (e.g. `delegate_task`, `Agent`), from `command`. */
  toolName: Schema.optionalKey(Schema.String),
  /** When a pending `"override"` request expires (ms since the epoch). */
  expiresAt: Schema.optionalKey(Schema.Number),
  /** The exact command (or canonical tool payload for `"override"`) an approval lets run once. */
  command: Schema.String,
  /** The script files it runs, as the guard read them: an approval is for these texts too. */
  scripts: Schema.Array(Schema.Struct({ path: Schema.String, sha256: Schema.String })),
  /** The guard's hash of the command and scripts (or canonical payload); sent back with the tap. */
  commandSha256: Schema.String,
  /** The folder it runs in. */
  cwd: Schema.String,
  /** Why the guard refused it, one line. Written in the agent's session, so the agent can word it. */
  reason: Schema.String,
  /** The work that stops without it, and the other ways the agent tried; absent if it did not ask. */
  why: Schema.optionalKey(Schema.String),
  tried: Schema.optionalKey(Schema.String),
  /** When the guard refused it (ms since the epoch). */
  createdAt: Schema.Number,
  /** The thread that hit the guard; `null` when the session had no T3 thread id. */
  threadId: Schema.NullOr(Schema.String),
  /** Its title now; `null` when it is gone or cannot be read. */
  threadTitle: Schema.NullOr(Schema.String),
  /** Its project's title; absent when it cannot be read, and from older builds. */
  project: Schema.optionalKey(Schema.String),
  /** Its top orchestrator thread (parents walked up); the thread itself when it has no parent. */
  /** `null` when the thread is not known here: the request shows on the page alone. */
  topThreadId: Schema.NullOr(Schema.String),
  topThreadTitle: Schema.NullOr(Schema.String),
});
export type GuardApproval = typeof GuardApproval.Type;

/** A file in `requests/` that was not read as a request, and why: named, never hidden. */
export const GuardApprovalSkipped = Schema.Struct({ file: Schema.String, issue: Schema.String });
export type GuardApprovalSkipped = typeof GuardApprovalSkipped.Type;

/** The pending requests (at most 50; `more` counts the rest), or why they cannot be read. */
export const GuardApprovals = Schema.Union([
  Schema.Struct({
    state: Schema.Literal("read"),
    approvals: Schema.Array(GuardApproval),
    more: Schema.Number,
    skipped: Schema.Array(GuardApprovalSkipped),
  }),
  /** The folder cannot be read: never shown as "nothing waits". */
  Schema.Struct({ state: Schema.Literal("unreadable"), issue: Schema.String }),
]);
export type GuardApprovals = typeof GuardApprovals.Type;

export const GuardApprovalDecision = Schema.Literals(["approve", "decline"]);
export type GuardApprovalDecision = typeof GuardApprovalDecision.Type;

/** The tap: the request's id and the hash and folder the page showed; another file is never decided. */
export const GuardApprovalDecideInput = Schema.Struct({
  id: Schema.String,
  decision: GuardApprovalDecision,
  commandSha256: Schema.String,
  cwd: Schema.String,
});
export type GuardApprovalDecideInput = typeof GuardApprovalDecideInput.Type;

/** Who the decision woke. `held`: queued until an agent slot frees; `top`: the requester was gone. */
export const GuardApprovalWake = Schema.Union([
  Schema.Struct({
    type: Schema.Literal("woken"),
    threadId: Schema.String,
    top: Schema.Boolean,
    held: Schema.Boolean,
  }),
  /** Both the requester and its top thread are gone or archived: the decision still stands. */
  Schema.Struct({ type: Schema.Literal("nobody") }),
  /** The wake failed; the decision still stands. */
  Schema.Struct({ type: Schema.Literal("failed"), message: Schema.String }),
  /** Woken when it was decided, or the approval has run out: nothing sent now. */
  Schema.Struct({ type: Schema.Literal("earlier") }),
]);
export type GuardApprovalWake = typeof GuardApprovalWake.Type;

/** What a tap did. `already`: decided before (a second tap never changes it). */
export const GuardApprovalDecideAnswer = Schema.Union([
  Schema.Struct({
    state: Schema.Literals(["decided", "already"]),
    decision: Schema.Literals(["approved", "declined"]),
    wake: GuardApprovalWake,
  }),
  /** No pending request with that id (never filed, unreadable, or older than 24 hours). */
  Schema.Struct({ state: Schema.Literal("unknown") }),
  /** The request's command or folder is not what the page showed: nothing decided; read again. */
  Schema.Struct({ state: Schema.Literal("changed") }),
  /** A folder could not be read or the decision not written, or a decision this server did not write. */
  Schema.Struct({ state: Schema.Literal("unreadable"), issue: Schema.String }),
]);
export type GuardApprovalDecideAnswer = typeof GuardApprovalDecideAnswer.Type;

/** Loopback-only guard hook request to check and consume a UI-approved one-time override (issue 2382). */
export const GuardApprovalConsumeInput = Schema.Struct({
  guard: Schema.String,
  threadId: Schema.String,
  inputSha256: Schema.String,
  toolUseId: Schema.optionalKey(Schema.String),
});
export type GuardApprovalConsumeInput = typeof GuardApprovalConsumeInput.Type;

export const GuardApprovalConsumeAnswer = Schema.Union([
  Schema.Struct({
    approved: Schema.Literal(true),
    id: Schema.String,
    guard: Schema.String,
    title: Schema.String,
    approvedAt: Schema.Number,
    expiresAt: Schema.Number,
  }),
  Schema.Struct({
    approved: Schema.Literal(false),
    reason: Schema.Literals(["none", "declined", "expired", "used"]),
    id: Schema.optionalKey(Schema.String),
  }),
]);
export type GuardApprovalConsumeAnswer = typeof GuardApprovalConsumeAnswer.Type;
