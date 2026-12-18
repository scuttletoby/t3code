/**
 * Fork (issue 1824): list and decide guard approvals. Nothing waits: a tap writes the decision once,
 * then wakes the requester (else its top thread) through the slot filler's notify as
 * `guard-approval:<id>`. A wake that failed or a stop cut is sent on a later tap or the next start.
 */
import type {
  GuardApproval,
  GuardApprovalDecideAnswer,
  GuardApprovalDecision,
  GuardApprovals,
  GuardApprovalWake,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Semaphore from "effect/Semaphore";

import {
  DECISION_VALID_MS,
  type GuardApprovalsStore,
  type GuardRequest,
  isGuardApprovalId,
  PENDING_MS,
} from "./guardApprovalsStore.ts";

/** The most requests one list answer holds; `more` counts the rest. */
export const LIST_MAX = 50;
/** The most skipped files one list answer names. */
const SKIPPED_MAX = 20;
/** Parents walked up from the thread that hit the guard, at most. */
const TOP_STEPS_MAX = 32;

/** A thread as the routes read it; `null` from `shell` when it is not there or its read failed. */
export interface GuardThread {
  /** `null` when the thread is deleted. */
  readonly title: string | null;
  readonly parentThreadId: string | null;
}

export type GuardNotify = "sent" | "held" | "gone" | "failed";

export interface GuardApprovalsWorld {
  readonly shell: (threadId: string) => Effect.Effect<GuardThread | null>;
  /** One message to the thread through the slot filler's wake; "gone": deleted or archived. */
  readonly notify: (
    threadId: string,
    requestId: string,
    text: string,
  ) => Effect.Effect<GuardNotify>;
  /** The longest message `notify` sends whole. */
  readonly textMax: number;
}

/** One change at a time in this server: a decision and its wake, or the start's sweep. */
const deciding = Semaphore.makeUnsafe(1);

/**
 * The thread's title and its top thread, walked up by parent; stops on a cycle, a gone parent or
 * 32 steps. `top` is `null` when the thread itself is not known here (no thread id, or one of a
 * session T3 did not start, like `mcp:launch:...`): the request then shows on the page alone.
 */
export const topThreadOf = Effect.fn("fork.guardApprovals.top")(function* (
  world: Pick<GuardApprovalsWorld, "shell">,
  threadId: string | null,
) {
  if (threadId === null) return { title: null, top: null };
  const first = yield* world.shell(threadId);
  if (first === null) return { title: null, top: null };
  let top = { id: threadId, title: first.title };
  let parent = first.parentThreadId;
  const seen = new Set([threadId]);
  for (let step = 0; parent !== null && step < TOP_STEPS_MAX && !seen.has(parent); step++) {
    seen.add(parent);
    const shell = yield* world.shell(parent);
    if (shell === null) break;
    top = { id: parent, title: shell.title };
    parent = shell.parentThreadId;
  }
  return { title: first.title, top };
});

/** Reads that die or fail are a thread not known: one broken read never fails the list. */
const cachedShells = (world: Pick<GuardApprovalsWorld, "shell">) => {
  const cache = new Map<string, GuardThread | null>();
  return {
    shell: (threadId: string) =>
      cache.has(threadId)
        ? Effect.succeed(cache.get(threadId) ?? null)
        : world.shell(threadId).pipe(
            Effect.catchDefect(() => Effect.succeed(null)),
            Effect.tap((shell) => Effect.sync(() => void cache.set(threadId, shell))),
          ),
  };
};

export const isPending = (request: GuardRequest, decided: ReadonlySet<string>, now: number) =>
  !decided.has(request.id) && request.createdAt > now - PENDING_MS;

export const listGuardApprovals = Effect.fn("fork.guardApprovals.list")(function* (
  store: Pick<GuardApprovalsStore, "read">,
  world: Pick<GuardApprovalsWorld, "shell">,
  now: number,
) {
  const read = yield* store.read;
  if (!read.ok) return { state: "unreadable", issue: read.issue } satisfies GuardApprovals;
  const pending = read.requests
    .filter((request) => isPending(request, read.decided, now))
    .toSorted((a, b) => b.createdAt - a.createdAt || a.id.localeCompare(b.id));
  const shown = pending.slice(0, LIST_MAX);
  const shells = cachedShells(world);
  const approvals = yield* Effect.forEach(shown, (request) =>
    topThreadOf(shells, request.threadId).pipe(
      Effect.map(({ title, top }): GuardApproval => ({
        id: request.id,
        guard: request.guard,
        command: request.command,
        cwd: request.cwd,
        reason: request.reason,
        createdAt: request.createdAt,
        threadId: request.threadId,
        threadTitle: title,
        topThreadId: top?.id ?? null,
        topThreadTitle: top?.title ?? null,
      })),
    ),
  );
  return {
    state: "read",
    approvals,
    more: pending.length - shown.length,
    skipped: read.skipped.slice(0, SKIPPED_MAX),
  } satisfies GuardApprovals;
});

/** A code fence longer than any run of backticks in the command, so it cannot close early. */
const fenceFor = (command: string) =>
  "`".repeat(Math.max(3, ...Array.from(command.matchAll(/`+/g), (m) => m[0].length + 1)));

/** The approved message, or one that points at the file when the command does not fit whole. */
export function approvedText(
  request: GuardRequest,
  dir: string | null,
  textMax: number,
  note = "",
): string {
  const head = `[guard approval ${request.id}] ${note}The owner approved this command once.`;
  const fence = fenceFor(request.command);
  const whole = `${head} Run it now, exactly as written, in ${request.cwd}:\n${fence}\n${request.command}\n${fence}`;
  if (whole.length <= textMax) return whole;
  // Never a cut command: the agent reads it from the guard's own file instead.
  const file = `${dir ?? "the guard approvals folder"}/requests/${request.id}.json`;
  const pointer = `${head} It is too long to quote here: read the exact command from ${file} (field "command") and run it now, exactly as written`;
  const withCwd = `${pointer}, in ${request.cwd}.`;
  return withCwd.length <= textMax ? withCwd : `${pointer}, in the folder its "cwd" names.`;
}

export const declinedText = (id: string, note = "") =>
  `[guard approval ${id}] ${note}The owner declined: do not run it.`;

/** The decision's wake: the requester, else its top thread; marked once it went out. */
const wakeFor = Effect.fn("fork.guardApprovals.wake")(function* (
  store: Pick<GuardApprovalsStore, "dir" | "markWoken">,
  world: GuardApprovalsWorld,
  request: GuardRequest,
  decision: "approved" | "declined",
  now: number,
) {
  const requestId = `guard-approval:${request.id}`;
  const textOf = (note: string) =>
    decision === "approved"
      ? approvedText(request, store.dir, world.textMax, note)
      : declinedText(request.id, note);
  const sent = (threadId: string, top: boolean, outcome: "sent" | "held") =>
    store
      .markWoken(request.id, threadId, now)
      .pipe(
        Effect.as<GuardApprovalWake>({ type: "woken", threadId, top, held: outcome === "held" }),
      );
  const failed = (who: string): GuardApprovalWake => ({
    type: "failed",
    message: `${who} could not be woken; the decision stands. Tap again later to retry the wake.`,
  });
  const notify = (threadId: string, text: string) =>
    world
      .notify(threadId, requestId, text)
      .pipe(Effect.catchDefect(() => Effect.succeed<GuardNotify>("failed")));

  const threadId = request.threadId;
  if (threadId !== null) {
    const first = yield* notify(threadId, textOf(""));
    if (first === "sent" || first === "held") return yield* sent(threadId, false, first);
    if (first === "failed") return failed("The thread that hit the guard");
  }
  const { top } = yield* topThreadOf(cachedShells(world), threadId);
  if (top !== null && top.id !== threadId) {
    const note = `The thread that hit the guard (${request.threadId}) is gone or archived, so this comes to you. `;
    const second = yield* notify(top.id, textOf(note));
    if (second === "sent" || second === "held") return yield* sent(top.id, true, second);
    if (second === "failed") return failed("Its top thread");
  }
  // Nobody left to wake: marked, so neither a tap nor a restart tries again.
  yield* store.markWoken(request.id, null, now);
  return { type: "nobody" } satisfies GuardApprovalWake;
});

/** An earlier decision's answer: its wake sent now when it never went out and the decision holds. */
const answerEarlier = Effect.fn("fork.guardApprovals.earlier")(function* (
  store: GuardApprovalsStore,
  world: GuardApprovalsWorld,
  request: GuardRequest | undefined,
  now: number,
) {
  const id = request?.id;
  if (id === undefined) return null;
  const existing = yield* store.decision(id);
  if (existing.type === "none") return null;
  if (existing.type === "unreadable") {
    return {
      state: "unreadable",
      issue: `a decision for ${id} exists but cannot be read; it stands as it is`,
    } satisfies GuardApprovalDecideAnswer;
  }
  const { decision } = existing.decision;
  const wake =
    existing.decision.until > now && !(yield* store.woken(id))
      ? yield* wakeFor(store, world, request!, decision, now)
      : ({ type: "earlier" } satisfies GuardApprovalWake);
  return { state: "already", decision, wake } satisfies GuardApprovalDecideAnswer;
});

export const decideGuardApproval = (
  store: GuardApprovalsStore,
  world: GuardApprovalsWorld,
  input: { readonly id: string; readonly decision: GuardApprovalDecision },
  now: number,
) =>
  deciding.withPermits(1)(
    Effect.gen(function* (): Effect.fn.Return<GuardApprovalDecideAnswer> {
      if (!isGuardApprovalId(input.id)) return { state: "unknown" };
      const read = yield* store.read;
      if (!read.ok) return { state: "unreadable", issue: read.issue };
      const request = read.requests.find((each) => each.id === input.id);
      if (read.decided.has(input.id)) {
        // A decision without its request (pruned by hand): it stands; there is nothing to wake with.
        return (
          (yield* answerEarlier(store, world, request, now)) ?? {
            state: "unreadable",
            issue: `${input.id} was decided, but its request file is gone`,
          }
        );
      }
      if (request === undefined || !isPending(request, read.decided, now)) {
        return { state: "unknown" };
      }
      const decision = input.decision === "approve" ? "approved" : "declined";
      const written = yield* store
        .writeDecision({
          version: 1,
          id: request.id,
          decision,
          commandSha256: request.commandSha256,
          cwd: request.cwd,
          decidedAt: now,
          until: now + DECISION_VALID_MS,
        })
        .pipe(Effect.result);
      if (written._tag === "Failure") return { state: "unreadable", issue: written.failure };
      // Another server on the same folder decided first: its decision stands, and it wakes.
      if (written.success === "already") {
        const earlier = yield* store.decision(request.id);
        return earlier.type === "read"
          ? { state: "already", decision: earlier.decision.decision, wake: { type: "earlier" } }
          : {
              state: "unreadable",
              issue: `a decision for ${request.id} exists but cannot be read`,
            };
      }
      const wake = yield* wakeFor(store, world, request, decision, now);
      return { state: "decided", decision, wake };
    }),
  );

/**
 * At the server's start: makes the folders, prunes what is older than 7 days, and sends each
 * decision's wake that never went out (a stop between the decision and its wake) while it holds.
 */
export const sweepGuardApprovals = (
  store: GuardApprovalsStore,
  world: GuardApprovalsWorld,
  now: number,
) =>
  deciding.withPermits(1)(
    Effect.gen(function* () {
      yield* store.tidy(now);
      const read = yield* store.read;
      if (!read.ok) return;
      for (const id of yield* store.decisionIds) {
        const request = read.requests.find((each) => each.id === id);
        if (request === undefined || (yield* store.woken(id))) continue;
        yield* answerEarlier(store, world, request, now);
      }
    }),
  );
