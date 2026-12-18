/**
 * Fork (issue 1824): a command an agent guard refused, waiting for a person to approve it once.
 * A guard hook writes `requests/<id>.json` in the server's `guard-approvals` folder and refuses at
 * once; the "Waiting on you" page and the top orchestrator thread list it, and one tap writes
 * `decisions/<id>.json` and wakes the thread that hit the guard (apps/server/src/fork/guardApprovals).
 */
import * as Schema from "effect/Schema";

/** `GET`: the pending requests, newest first. */
export const GUARD_APPROVALS_PATH = "/api/fork/guard-approvals";
/** `POST { id, decision }`: a person's Approve or Decline. */
export const GUARD_APPROVAL_DECIDE_PATH = "/api/fork/guard-approvals/decide";

/** One pending request, as the page shows it. Every text is the guard's, shown as it is. */
export const GuardApproval = Schema.Struct({
  id: Schema.String,
  /** The guard that refused, e.g. `actions-disable-guard`. */
  guard: Schema.String,
  /** The exact command an approval lets run once. */
  command: Schema.String,
  /** The folder it runs in. */
  cwd: Schema.String,
  /** Why the guard refused it, one line. */
  reason: Schema.String,
  /** When the guard refused it (ms since the epoch). */
  createdAt: Schema.Number,
  /** The thread that hit the guard; `null` when the session had no T3 thread id. */
  threadId: Schema.NullOr(Schema.String),
  /** Its title now; `null` when it is gone or cannot be read. */
  threadTitle: Schema.NullOr(Schema.String),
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
  /** No pending request with that id (never filed, or older than 7 days). */
  Schema.Struct({ state: Schema.Literal("unknown") }),
  /** The folder could not be read or the decision not written. */
  Schema.Struct({ state: Schema.Literal("unreadable"), issue: Schema.String }),
]);
export type GuardApprovalDecideAnswer = typeof GuardApprovalDecideAnswer.Type;
