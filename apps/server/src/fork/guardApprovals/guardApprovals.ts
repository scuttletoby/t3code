/**
 * Fork (issue 1824): list and decide guard approvals. A tap records the decision in the server's
 * ledger, writes its file once, then wakes the requester (else its top thread) as
 * `guard-approval:<id>`; a wake a failure or a stop cut is sent on a later tap or the next start.
 */
import type {
  GuardApproval,
  GuardApprovalConsumeAnswer,
  GuardApprovalConsumeInput,
  GuardApprovalDecideAnswer,
  GuardApprovalDecideInput,
  GuardApprovals,
  GuardApprovalWake,
  ProjectId,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Semaphore from "effect/Semaphore";

import { noProjectTitles, type ProjectTitles } from "../projectTitles.ts";
import type { Requester } from "./guardRequester.ts";
import {
  DECISION_VALID_MS,
  FUTURE_MS,
  type GuardApprovalsStore,
  type GuardLedgerEntry,
  type GuardRequest,
  type GuardSkipped,
  isGuardApprovalId,
  OVERRIDE_VALID_MS,
  type OverrideMemoryStore,
  PENDING_MS,
  type RequestsRead,
  sameDecision,
} from "./guardApprovalsStore.ts";

/** The most requests one list answer holds; `more` counts the rest. */
const LIST_MAX = 50;
/** The most skipped files one list answer names. */
const SKIPPED_MAX = 20;
/** Parents walked up from the thread that hit the guard, at most. */
const TOP_STEPS_MAX = 32;

/** A thread as the routes read it; `null` from `shell` when it is not there or its read failed. */
export interface GuardThread {
  /** `null` when the thread is deleted. */
  readonly title: string | null;
  readonly projectId?: ProjectId;
  readonly parentThreadId: string | null;
  /** Archived: a sub-orchestrator mark never leads to it. Absent: not archived. */
  readonly archived?: boolean;
  readonly fork?: boolean;
  /**
   * The orchestrator a top thread works for: its sub-orchestrator mark (`threadRoles`, fork issue
   * 2714), the link the prompt mirror's walk reads too. Absent or `null`: none.
   */
  readonly orchestratorThreadId?: string | null;
}

export type GuardNotify = "sent" | "held" | "gone" | "failed";

export interface GuardApprovalsWorld {
  readonly startedBy?: (threadId: string) => Effect.Effect<string | null | undefined>;
  readonly shell: (threadId: string) => Effect.Effect<GuardThread | null>;
  readonly projectTitles?: ProjectTitles;
  /** One message to the thread through the slot filler's wake; "gone": deleted or archived. */
  readonly notify: (
    threadId: string,
    requestId: string,
    text: string,
  ) => Effect.Effect<GuardNotify>;
  /** Whether the thread stopped and waits for a request nobody asked for (an older guard kit's). */
  readonly stoppedToWait?: (request: GuardRequest) => Effect.Effect<boolean>;
  /** The longest message `notify` sends whole. */
  readonly textMax: number;
}

/** One change of the files at a time in this server; never held across a wake. */
const deciding = Semaphore.makeUnsafe(1);
/** Ids whose wake is going out now: two taps at once send one wake. */
const waking = new Set<string>();

/**
 * The next thread up from `shell`: its lineage parent; a top thread's sub-orchestrator mark only
 * when that orchestrator is there, not deleted and not archived (a stale mark leaves the card where
 * it was). `null`: `shell` is the top.
 */
export const upFrom = Effect.fn("fork.guardApprovals.up")(function* (
  world: Pick<GuardApprovalsWorld, "shell">,
  shell: GuardThread,
) {
  if (shell.parentThreadId !== null) {
    const parent = yield* world.shell(shell.parentThreadId);
    return parent === null ? null : { id: shell.parentThreadId, shell: parent };
  }
  const lead = shell.orchestratorThreadId ?? null;
  if (lead === null) return null;
  const leader = yield* world.shell(lead);
  return leader === null || leader.title === null || leader.archived === true
    ? null
    : { id: lead, shell: leader };
});

/**
 * The thread's title and its top thread, walked up by parent, then by a sub-orchestrator mark; stops on a cycle, a gone parent or
 * 32 steps. `top` is `null` when this server has no thread with that id (or there is no id): the
 * request then shows on the page alone. Any id shape is a thread id here (`mcp:launch:<hash>` too).
 */
const topThreadOf = Effect.fn("fork.guardApprovals.top")(function* (
  world: Pick<GuardApprovalsWorld, "shell">,
  threadId: string | null,
) {
  if (threadId === null) return { title: null, top: null };
  const first = yield* world.shell(threadId);
  if (first === null) return { title: null, top: null };
  let top = { id: threadId, title: first.title };
  const seen = new Set([threadId]);
  let parent = yield* upFrom(world, first);
  for (let step = 0; parent !== null && step < TOP_STEPS_MAX && !seen.has(parent.id); step++) {
    seen.add(parent.id);
    top = { id: parent.id, title: parent.shell.title };
    parent = yield* upFrom(world, parent.shell);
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

/** Young enough for the guard to still honour a decision, and not dated ahead. */
const lifeMsOf = (request: Pick<GuardRequest, "kind">) =>
  request.kind === "override" ? OVERRIDE_VALID_MS : PENDING_MS;

const inLife = (request: GuardRequest, now: number) =>
  request.createdAt > now - lifeMsOf(request) && request.createdAt <= now + FUTURE_MS;

/** The undecided requests in their life, newest first, and the files that are not read as one. */
export const openRequests = (read: Extract<RequestsRead, { readonly ok: true }>, now: number) => {
  const skipped: Array<GuardSkipped> = [...read.skipped];
  const pending: Array<GuardRequest> = [];
  for (const request of read.requests) {
    if (read.decided.has(request.id)) continue;
    const file = `${request.id}.json`;
    if (request.createdAt > now + FUTURE_MS) {
      skipped.push({ file, issue: "its createdAt is more than 5 minutes ahead of this clock" });
    } else if (!inLife(request, now)) {
      continue;
    } else if (read.foreign.has(request.id)) {
      skipped.push({
        file,
        issue: "a decision file exists that this T3 Code did not write: nothing is relayed for it",
      });
    } else {
      pending.push(request);
    }
  }
  pending.sort((a, b) => b.createdAt - a.createdAt || a.id.localeCompare(b.id));
  return { pending, skipped };
};

/**
 * The requests that are cards (issue 3377): an agent asked for them, or an older guard kit filed them
 * by itself and their thread stopped and waits. A refusal alone is the agent's business.
 */
export const cardsOnly = (
  requests: ReadonlyArray<GuardRequest>,
  stoppedToWait: (request: GuardRequest) => Effect.Effect<boolean> = () => Effect.succeed(true),
) =>
  Effect.filter(requests, (request) =>
    request.ask !== null ? Effect.succeed(true) : stoppedToWait(request),
  );

export const listGuardApprovals = Effect.fn("fork.guardApprovals.list")(function* (
  store: Pick<GuardApprovalsStore, "read">,
  world: Pick<GuardApprovalsWorld, "shell" | "startedBy" | "projectTitles" | "stoppedToWait">,
  now: number,
) {
  const read = yield* store.read;
  if (!read.ok) return { state: "unreadable", issue: read.issue } satisfies GuardApprovals;
  const open = openRequests(read, now);
  const { skipped } = open;
  const pending = yield* cardsOnly(open.pending, world.stoppedToWait);
  const shown = pending.slice(0, LIST_MAX);
  const shells = cachedShells(world);
  const askingThreads = yield* Effect.forEach(shown, ({ threadId }) =>
    threadId === null ? Effect.succeed(null) : shells.shell(threadId),
  );
  const projects = yield* (world.projectTitles ?? noProjectTitles)(
    askingThreads.flatMap((thread) => thread?.projectId ?? []),
  );
  const approvals = yield* Effect.forEach(shown, (request) =>
    Effect.gen(function* () {
      const id = request.threadId;
      const asking = id === null ? null : yield* shells.shell(id);
      const project = asking?.projectId === undefined ? undefined : projects.get(asking.projectId);
      const starter = id === null || !world.startedBy ? undefined : yield* world.startedBy(id);
      const parentId =
        starter === undefined ? (asking?.fork ? null : asking?.parentThreadId) : starter;
      const parent = parentId ? yield* shells.shell(parentId) : null;
      const active = asking !== null && asking.title !== null && !asking.archived;
      const top =
        active && parentId && parent?.title != null && !parent.archived
          ? { id: parentId, title: parent.title }
          : active && id
            ? { id, title: asking.title }
            : null;
      return {
        id: request.id,
        guard: request.guard,
        ...(request.kind === "override"
          ? {
              kind: "override" as const,
              ...(request.title !== null ? { title: request.title } : {}),
              ...(request.toolName !== null ? { toolName: request.toolName } : {}),
              expiresAt: request.createdAt + OVERRIDE_VALID_MS,
            }
          : {}),
        command: request.command,
        scripts: request.scripts.map(([path, sha256]) => ({ path, sha256 })),
        commandSha256: request.commandSha256,
        cwd: request.cwd,
        reason: request.reason,
        ...(request.ask === null
          ? {}
          : { why: request.ask.why, ...(request.ask.tried ? { tried: request.ask.tried } : {}) }),
        createdAt: request.createdAt,
        threadId: request.threadId,
        threadTitle: asking?.title ?? null,
        ...(project === undefined ? {} : { project }),
        topThreadId: top?.id ?? null,
        topThreadTitle: top?.title ?? null,
      } satisfies GuardApproval;
    }),
  );
  return {
    state: "read",
    approvals,
    more: pending.length - shown.length,
    skipped: skipped.slice(0, SKIPPED_MAX),
  } satisfies GuardApprovals;
});

/** A code fence longer than any run of backticks in the command, so it cannot close early. */
const fenceFor = (command: string) =>
  "`".repeat(Math.max(3, ...Array.from(command.matchAll(/`+/g), (m) => m[0].length + 1)));

type Approved = Pick<GuardRequest, "id" | "command" | "cwd">;

/** The approved message, or one that points at the file when the command does not fit whole. */
function approvedText(request: Approved, dir: string | null, textMax: number, note = ""): string {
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

function overrideApprovedText(entry: GuardLedgerEntry, note = ""): string {
  const guard = entry.guard ?? "guard";
  const title = entry.title ?? entry.toolName ?? "this start";
  const tool = entry.toolName ?? "tool";
  const minutes = Math.round(OVERRIDE_VALID_MS / 60_000);
  return `[guard override ${entry.id}] ${note}The owner allowed this ${guard} start once (${JSON.stringify(title)}). Retry that exact ${tool} call once now (expires in ${minutes} min).`;
}

function overrideDeclinedText(
  entry: Pick<GuardLedgerEntry, "id" | "guard" | "title" | "toolName">,
  note = "",
): string {
  const guard = entry.guard ?? "guard";
  const title = entry.title ?? entry.toolName ?? "this start";
  return `[guard override ${entry.id}] ${note}The owner declined this ${guard} start (${JSON.stringify(title)}): do not retry it.`;
}

/**
 * The decision's wake: the requester, else its top thread now, else the top thread recorded at the
 * decision (a requester purged since); marked in the ledger once it went out or nobody is left.
 */
const wakeFor = Effect.fn("fork.guardApprovals.wake")(function* (
  store: Pick<GuardApprovalsStore, "dir" | "markWoken">,
  world: GuardApprovalsWorld,
  entry: GuardLedgerEntry,
  now: number,
) {
  const requestId = `guard-approval:${entry.id}`;
  const textOf = (note: string) =>
    entry.kind === "override"
      ? entry.decision === "approved"
        ? overrideApprovedText(entry, note)
        : overrideDeclinedText(entry, note)
      : entry.decision === "approved"
        ? approvedText(entry, store.dir, world.textMax, note)
        : declinedText(entry.id, note);
  const sent = (threadId: string, top: boolean, outcome: "sent" | "held") =>
    store
      .markWoken(entry.id, threadId, now)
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

  const threadId = entry.threadId;
  if (threadId !== null) {
    const first = yield* notify(threadId, textOf(""));
    if (first === "sent" || first === "held") return yield* sent(threadId, false, first);
    if (first === "failed") return failed("The thread that hit the guard");
  }
  const walked = (yield* topThreadOf(cachedShells(world), threadId)).top?.id ?? null;
  const topId =
    walked !== null && walked !== threadId
      ? walked
      : entry.topThreadId !== threadId
        ? entry.topThreadId
        : null;
  if (topId !== null) {
    const note = `The thread that hit the guard (${threadId}) is gone or archived, so this comes to you. `;
    const second = yield* notify(topId, textOf(note));
    if (second === "sent" || second === "held") return yield* sent(topId, true, second);
    if (second === "failed") return failed("Its top thread");
  }
  // Nobody left to wake: marked, so neither a tap nor a restart tries again.
  yield* store.markWoken(entry.id, null, now);
  return { type: "nobody" } satisfies GuardApprovalWake;
});

/** Sends the wake once (`waking` holds its id, set under the lock), then frees the id. */
const wakeOnce = (
  store: GuardApprovalsStore,
  world: GuardApprovalsWorld,
  entry: GuardLedgerEntry,
  now: number,
) =>
  wakeFor(store, world, entry, now).pipe(
    Effect.ensuring(Effect.sync(() => waking.delete(entry.id))),
  );

/**
 * Whether the ledger's decision may be relayed now: recorded by this server, never woken, still
 * valid, its request still the same command and folder, and its file the one this server wrote
 * (written again first when a stop cut it). A decision this server did not record is never relayed.
 */
const relayable = Effect.fn("fork.guardApprovals.relayable")(function* (
  store: GuardApprovalsStore,
  entry: GuardLedgerEntry,
  now: number,
  overrides?: OverrideMemoryStore,
) {
  if (entry.wokenAt !== null || entry.until <= now || waking.has(entry.id)) return false;
  const request = yield* store.request(entry.id);
  if (
    request.type !== "read" ||
    request.request.commandSha256 !== entry.commandSha256 ||
    request.request.cwd !== entry.cwd
  ) {
    return false;
  }
  // Overrides live strictly in server memory: after a restart the approval is gone, so never wake
  // a thread to retry an approved override that is no longer in memory.
  if (entry.kind === "override") {
    return entry.decision === "declined" || (overrides?.hasLive(entry.id, now) ?? false);
  }
  if ((yield* store.decision(entry.id)).type === "none") {
    yield* store.writeDecision(entry).pipe(Effect.ignore);
  }
  const file = yield* store.decision(entry.id);
  return file.type === "read" && sameDecision(file.decision, entry);
});

type Step = { readonly answer: GuardApprovalDecideAnswer; readonly wake: GuardLedgerEntry | null };

const answered = (answer: GuardApprovalDecideAnswer): Step => ({ answer, wake: null });

/** An earlier decision of this server: "already", with its wake when it never went out. */
const earlier = Effect.fn("fork.guardApprovals.earlier")(function* (
  store: GuardApprovalsStore,
  entry: GuardLedgerEntry,
  now: number,
  overrides?: OverrideMemoryStore,
) {
  const answer: GuardApprovalDecideAnswer = {
    state: "already",
    decision: entry.decision,
    wake: { type: "earlier" },
  };
  if (!(yield* relayable(store, entry, now, overrides))) return answered(answer);
  waking.add(entry.id);
  return { answer, wake: entry } satisfies Step;
});

const decideLocked = Effect.fn("fork.guardApprovals.decideLocked")(function* (
  store: GuardApprovalsStore,
  world: GuardApprovalsWorld,
  input: GuardApprovalDecideInput,
  now: number,
  overrides?: OverrideMemoryStore,
) {
  const { id } = input;
  const recorded = yield* store.ledger(id);
  if (recorded.type === "unreadable") {
    return answered({
      state: "unreadable",
      issue: `the decision recorded for ${id} cannot be read (${recorded.issue}); it stands as it is`,
    });
  }
  if (recorded.type === "read") return yield* earlier(store, recorded.entry, now, overrides);
  if ((yield* store.decision(id)).type !== "none") {
    return answered({
      state: "unreadable",
      issue: `a decision file for ${id} exists that this T3 Code did not write: it is left as it is and nothing is relayed for it`,
    });
  }
  const read = yield* store.request(id);
  if (read.type === "unusable") return answered({ state: "unreadable", issue: read.issue });
  if (read.type !== "read" || !inLife(read.request, now)) return answered({ state: "unknown" });
  const request = read.request;
  // The tap approves what the page showed: a request file changed since is never decided.
  if (request.commandSha256 !== input.commandSha256 || request.cwd !== input.cwd) {
    return answered({ state: "changed" });
  }
  const { top } = yield* topThreadOf(cachedShells(world), request.threadId);
  const decision = input.decision === "approve" ? "approved" : "declined";
  const validMs = request.kind === "override" ? OVERRIDE_VALID_MS : DECISION_VALID_MS;
  const entry: GuardLedgerEntry = {
    version: 1,
    id,
    ...(request.kind === "override"
      ? {
          kind: "override" as const,
          guard: request.guard,
          title: request.title,
          toolName: request.toolName,
        }
      : {}),
    decision,
    commandSha256: request.commandSha256,
    cwd: request.cwd,
    decidedAt: now,
    until: now + validMs,
    command: request.command,
    scripts: request.scripts,
    threadId: request.threadId,
    topThreadId: top?.id ?? null,
    wokenAt: null,
    wokenThreadId: null,
  };
  // The ledger first: a decision file is relayed only when this server recorded writing it.
  const ledgered = yield* store.writeLedger(entry).pipe(Effect.result);
  if (ledgered._tag === "Failure")
    return answered({ state: "unreadable", issue: ledgered.failure });
  if (ledgered.success === "already") {
    const now2 = yield* store.ledger(id);
    return now2.type === "read"
      ? yield* earlier(store, now2.entry, now, overrides)
      : answered({ state: "unreadable", issue: `the decision recorded for ${id} cannot be read` });
  }
  if (request.kind === "override") {
    // Unforgeable: record strictly in server memory, never in an agent-writable decisions/ file.
    if (request.threadId !== null && overrides !== undefined) {
      overrides.record({
        id,
        guard: request.guard,
        threadId: request.threadId,
        title: request.title ?? request.toolName ?? request.guard,
        inputSha256: request.commandSha256,
        decision,
        approvedAt: now,
        expiresAt: now + OVERRIDE_VALID_MS,
      });
    }
    waking.add(id);
    return {
      answer: { state: "decided", decision, wake: { type: "earlier" } },
      wake: entry,
    } satisfies Step;
  }
  const written = yield* store.writeDecision(entry).pipe(Effect.result);
  if (written._tag === "Failure") {
    return answered({
      state: "unreadable",
      issue: `${written.failure}; it is recorded and written again on the next tap or start`,
    });
  }
  if (written.success === "already") {
    const file = yield* store.decision(id);
    if (file.type !== "read" || !sameDecision(file.decision, entry)) {
      return answered({
        state: "unreadable",
        issue: `a decision file for ${id} appeared that this T3 Code did not write: nothing is relayed for it`,
      });
    }
  }
  waking.add(id);
  return {
    answer: { state: "decided", decision, wake: { type: "earlier" } },
    wake: entry,
  } satisfies Step;
});

/**
 * Whether nothing needs the request's file any more. Undecided: its life is over, or nobody waits
 * for it (`unwanted`). Decided: the
 * decision's life is over, its override cannot be used (used, or lost in a restart), or its wake
 * went out. An approved command's file stays until then: a long command's wake points at it.
 */
const requestDone = Effect.fn("fork.guardApprovals.requestDone")(function* (
  store: Pick<GuardApprovalsStore, "ledger">,
  request: GuardRequest,
  now: number,
  unwanted: boolean,
  overrides?: OverrideMemoryStore,
) {
  const recorded = yield* store.ledger(request.id);
  if (recorded.type === "unreadable") return false;
  if (recorded.type === "none") return unwanted || request.createdAt <= now - lifeMsOf(request);
  const { entry } = recorded;
  if (entry.until <= now) return true;
  if (request.kind === "override" && entry.decision === "approved") {
    return entry.wokenAt !== null || !(overrides?.hasLive(entry.id, now) ?? false);
  }
  return entry.wokenAt !== null && entry.decision === "declined";
});

/**
 * Removes the request files nothing needs any more; safe to run again at any time. The ledger entry
 * stays, so a removed request can never be decided a second time, nor its approval be used twice.
 */
export const cleanGuardRequests = Effect.fn("fork.guardApprovals.clean")(function* (
  store: Pick<GuardApprovalsStore, "read" | "ledger" | "removeRequest">,
  now: number,
  overrides?: OverrideMemoryStore,
  requester?: (request: GuardRequest) => Effect.Effect<Requester>,
) {
  // Asked outside the lock: a slow read never holds up a tap. A tap meanwhile is in the ledger by
  // the time the lock is held, and a decided request is kept for its wake.
  const unwanted = new Map<string, Requester>();
  const seen = requester === undefined ? null : yield* store.read;
  if (requester !== undefined && seen?.ok === true) {
    for (const request of openRequests(seen, now).pending) {
      const state = yield* requester(request);
      if (state !== "waits") unwanted.set(request.id, state);
    }
  }
  yield* deciding.withPermits(1)(
    Effect.gen(function* () {
      const read = yield* store.read;
      if (!read.ok) return;
      for (const request of read.requests) {
        const why = unwanted.get(request.id);
        if (yield* requestDone(store, request, now, why !== undefined, overrides)) {
          yield* store.removeRequest(request.id);
          if (why !== undefined)
            yield* Effect.logInfo("guard approval card cleared: nobody waits for it", {
              id: request.id,
              threadId: request.threadId,
              why,
            });
        }
      }
    }),
  );
});

/**
 * Takes an undecided request back for an agent (issue 3364), under the lock a tap takes: whichever
 * comes first is the one result. It only removes the request's file, so it can allow nothing.
 * `mayTake` sees the thread the file names now.
 */
export const withdrawGuardRequest = Effect.fn("fork.guardApprovals.withdraw")(function* (
  store: Pick<GuardApprovalsStore, "ledger" | "decision" | "request" | "removeRequest">,
  id: string,
  mayTake: (threadId: string | null) => Effect.Effect<boolean>,
  now: number,
) {
  if (!isGuardApprovalId(id)) return "unknown" as const;
  return yield* deciding.withPermits(1)(
    Effect.gen(function* () {
      const recorded = yield* store.ledger(id);
      if (recorded.type === "read") {
        return (yield* mayTake(recorded.entry.threadId)) ? recorded.entry.decision : "unknown";
      }
      const read = yield* store.request(id);
      if (read.type !== "read" || !inLife(read.request, now)) return "unknown" as const;
      if (!(yield* mayTake(read.request.threadId))) return "unknown" as const;
      if (recorded.type === "unreadable" || (yield* store.decision(id)).type !== "none")
        return "unreadable" as const;
      yield* store.removeRequest(id);
      return (yield* store.request(id)).type === "none"
        ? ("withdrawn" as const)
        : ("unreadable" as const);
    }),
  );
});

/** One thread's open cards for refused commands at most, as the steps (needsYouSteps.ts). */
const MAX_ASKED_PER_THREAD = 5;

/** An agent asks the owner for a command a guard refused it, under the lock a tap takes. */
export const askForRefused = Effect.fn("fork.guardApprovals.ask")(function* (
  store: Pick<GuardApprovalsStore, "ask" | "ledger" | "read">,
  input: Parameters<GuardApprovalsStore["ask"]>[0],
) {
  if (!isGuardApprovalId(input.id)) return "unknown" as const;
  return yield* deciding.withPermits(1)(
    Effect.gen(function* () {
      if ((yield* store.ledger(input.id)).type !== "none") return "decided" as const;
      const read = yield* store.read;
      if (!read.ok) return yield* Effect.fail(read.issue);
      const mine = openRequests(read, input.now).pending.filter(
        (each) => each.threadId === input.threadId && each.ask !== null && each.id !== input.id,
      );
      return mine.length >= MAX_ASKED_PER_THREAD ? ("full" as const) : yield* store.ask(input);
    }),
  );
});

export const decideGuardApproval = Effect.fn("fork.guardApprovals.decide")(function* (
  store: GuardApprovalsStore,
  world: GuardApprovalsWorld,
  input: GuardApprovalDecideInput,
  now: number,
  overrides?: OverrideMemoryStore,
) {
  if (!isGuardApprovalId(input.id)) return { state: "unknown" } satisfies GuardApprovalDecideAnswer;
  const step = yield* deciding.withPermits(1)(decideLocked(store, world, input, now, overrides));
  if (step.wake === null || (step.answer.state !== "decided" && step.answer.state !== "already")) {
    return step.answer;
  }
  // Outside the lock: a slow wake never holds up another tap or the list.
  const wake = yield* wakeOnce(store, world, step.wake, now);
  yield* cleanGuardRequests(store, now, overrides);
  return { ...step.answer, wake } satisfies GuardApprovalDecideAnswer;
});

/** Loopback guard hook check-and-consume of a single-use UI-approved override (issue 2382). */
export const consumeGuardOverride = (
  overrides: OverrideMemoryStore,
  input: GuardApprovalConsumeInput,
  now: number,
): GuardApprovalConsumeAnswer => overrides.consume(input, now);

/**
 * At the server's start: makes the folders, prunes files older than 7 days, and sends each wake
 * of this server's decisions that never went out (a stop between a decision and its wake).
 */
export const sweepGuardApprovals = Effect.fn("fork.guardApprovals.sweep")(function* (
  store: GuardApprovalsStore,
  world: GuardApprovalsWorld,
  now: number,
  overrides?: OverrideMemoryStore,
) {
  yield* store.tidy(now);
  const due = yield* deciding.withPermits(1)(
    Effect.gen(function* () {
      const out: Array<GuardLedgerEntry> = [];
      for (const id of yield* store.ledgerIds) {
        const recorded = yield* store.ledger(id);
        if (recorded.type !== "read" || !(yield* relayable(store, recorded.entry, now, overrides)))
          continue;
        waking.add(id);
        out.push(recorded.entry);
      }
      return out;
    }),
  );
  for (const entry of due) yield* wakeOnce(store, world, entry, now);
});
