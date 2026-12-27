/**
 * Fork (notice digest, shadow): sorts each notice a thread gets into immediate or routine, holds
 * routine ones per receiver grouped by project, task and revision, and counts the wakes that would
 * cost beside the wakes T3 starts today. Pure: the shadow layer feeds it and stores its state.
 */
import type { OrchestrationV2ConversationMessage } from "@t3tools/contracts/orchestrationV2";
import * as Schema from "effect/Schema";

import { LOST_MESSAGE } from "../remoteTaskMachineLost.ts";

/** A routine notice waits at most this long for a wake it can ride along with. */
export const DIGEST_WINDOW_MS = 10 * 60_000;
/** Seen notices are kept a week (pending ones longer), runs two days: at most so many of each. */
const KEEP_NOTICES = { ms: 7 * 24 * 3_600_000, max: 2_000 };
const KEEP_RUNS = { ms: 2 * 24 * 3_600_000, max: 1_000 };

/**
 * Why a notice is immediate (`input`: it asks for an answer; `blocker`: failed, cancelled or
 * unknown; `dependant`: the receiver's last open child ended, or a watch ended; `own-work`: the
 * thread's own background work or resumed turn) or routine (`watch`, `child`, `recovery`).
 */
const REASONS = [
  "input",
  "blocker",
  "dependant",
  "own-work",
  "watch",
  "child",
  "recovery",
] as const;
export type Reason = (typeof REASONS)[number];
const ROUTINE: ReadonlySet<Reason> = new Set(["watch", "child", "recovery"]);

const Group = Schema.Struct({
  projectId: Schema.String,
  task: Schema.String,
  revision: Schema.String,
});
type Group = typeof Group.Type;

const Entry = Schema.Struct({
  messageId: Schema.String,
  threadId: Schema.String,
  reason: Schema.Literals(REASONS),
  group: Group,
  arrivedAt: Schema.Number,
});
type Entry = typeof Entry.Type;

const Seen = Schema.Struct({
  at: Schema.Number,
  lane: Schema.Literals(["immediate", "routine"]),
  reason: Schema.Literals(REASONS),
  receiver: Schema.String,
  /** A run was created for it: a wake T3 started today. */
  woke: Schema.optionalKey(Schema.Boolean),
  /** When the digest would have delivered it (routine only). */
  ackedAt: Schema.optionalKey(Schema.Number),
  /** Dropped from the digest: a newer revision of its task came, or the same one again. */
  dropped: Schema.optionalKey(Schema.Literals(["superseded", "collapsed"])),
});
type Seen = typeof Seen.Type;

const Totals = Schema.Struct({
  notices: Schema.Struct({ immediate: Schema.Number, routine: Schema.Number }),
  byReason: Schema.Record(Schema.String, Schema.Number),
  /** The same notice seen again (an update or a replay): counted once. */
  repeats: Schema.Number,
  /** Runs T3 created for a notice, by the notice's lane. */
  actualWakes: Schema.Struct({ immediate: Schema.Number, routine: Schema.Number }),
  /** Digests the window closed: each would be a wake of its own. */
  flushes: Schema.Number,
  /** Digests delivered with a wake that came anyway (a person, an immediate notice). */
  rodeAlong: Schema.Number,
  collapsed: Schema.Number,
  superseded: Schema.Number,
  /** Routine notices delivered by the digest, and the delay it added to them. */
  delivered: Schema.Number,
  addedDelayMs: Schema.Number,
  maxAddedDelayMs: Schema.Number,
});
type Totals = typeof Totals.Type;

export const DigestState = Schema.Struct({
  version: Schema.Literal(1),
  /** When counting began; a file that could not be read starts it again. */
  since: Schema.Number,
  /**
   * Open digests by receiver (a project's orchestrator role, or a thread): since when one is open,
   * which stays when its notices are replaced, and its routine notices.
   */
  receivers: Schema.Record(
    Schema.String,
    Schema.Struct({ openedAt: Schema.Number, entries: Schema.Array(Entry) }),
  ),
  seen: Schema.Record(Schema.String, Seen),
  /** Runs seen, by id: true once started. */
  runs: Schema.Record(Schema.String, Schema.Struct({ at: Schema.Number, started: Schema.Boolean })),
  /** Open delegated children by parent thread. */
  openChildren: Schema.Record(Schema.String, Schema.Array(Schema.String)),
  totals: Totals,
});
export type DigestState = typeof DigestState.Type;

/** Where a thread stands when an event about it is read. */
export interface ThreadPlace {
  readonly threadId: string;
  readonly projectId: string;
  /** The thread is its project's orchestrator now (`threadRoles`). */
  readonly holdsRole: boolean;
}

export type DigestInput =
  | {
      readonly type: "notice";
      readonly at: number;
      readonly place: ThreadPlace;
      readonly message: Pick<
        OrchestrationV2ConversationMessage,
        "id" | "notification" | "delegatedCompletion"
      >;
    }
  | {
      readonly type: "run";
      readonly at: number;
      readonly place: ThreadPlace;
      readonly runId: string;
      readonly userMessageId: string;
      readonly started: boolean;
      /** A restart or manual continuation of the thread's own turn. */
      readonly continuation: boolean;
    }
  | {
      readonly type: "child";
      readonly at: number;
      readonly parentThreadId: string;
      readonly taskId: string;
      readonly ended: boolean;
    }
  | { readonly type: "tick"; readonly at: number };

export const emptyState = (since: number): DigestState => ({
  version: 1,
  since,
  receivers: {},
  seen: {},
  runs: {},
  openChildren: {},
  totals: {
    notices: { immediate: 0, routine: 0 },
    byReason: {},
    repeats: 0,
    actualWakes: { immediate: 0, routine: 0 },
    flushes: 0,
    rodeAlong: 0,
    collapsed: 0,
    superseded: 0,
    delivered: 0,
    addedDelayMs: 0,
    maxAddedDelayMs: 0,
  },
});

const receiverOf = (place: ThreadPlace) =>
  place.holdsRole ? `orchestrator:${place.projectId}` : `thread:${place.threadId}`;

/** The receivers a run in this thread delivers to: the thread, and the role it holds now. */
const receiversOfRun = (place: ThreadPlace) =>
  place.holdsRole
    ? [`thread:${place.threadId}`, `orchestrator:${place.projectId}`]
    : [`thread:${place.threadId}`];

/** A notice's reason, task and revision; null for a message that is no notice. */
export const classify = (
  message: Pick<OrchestrationV2ConversationMessage, "notification" | "delegatedCompletion"> & {
    readonly id?: string;
  },
  threadId: string,
  otherOpenChildren: number,
): { readonly reason: Reason; readonly task: string; readonly revision: string } | null => {
  const completion = message.delegatedCompletion;
  if (completion !== undefined) {
    return {
      reason: otherOpenChildren > 0 ? "child" : "dependant",
      task: `task:${[...completion.taskIds].toSorted().join(",")}`,
      revision: `gen:${completion.generation}`,
    };
  }
  const notification = message.notification;
  if (notification === undefined) return null;
  const own = { task: `thread:${threadId}`, revision: "-" };
  if (notification.outcome !== "completed" && notification.outcome !== "updated") {
    return { reason: "blocker", ...own };
  }
  const source = notification.source;
  switch (source.kind) {
    case "delegated_task":
      // A remote child's machine stopped answering: nothing to answer, the work is stuck.
      return {
        reason: message.id?.startsWith(LOST_MESSAGE) === true ? "blocker" : "input",
        ...own,
      };
    case "monitor": {
      const pr = source.pullRequest;
      if (pr === undefined) return { reason: "watch", task: `watch:${threadId}`, revision: "-" };
      return {
        reason: pr.watchEnded === true ? "dependant" : "watch",
        task: `pr:${pr.host}/${pr.repository}#${pr.number}`,
        revision: pr.headSha ?? "-",
      };
    }
    case "system":
      return { reason: "recovery", ...own };
    default:
      return { reason: "own-work", ...own };
  }
};

const bump = (byReason: Record<string, number>, reason: Reason, by: number) => ({
  ...byReason,
  [reason]: (byReason[reason] ?? 0) + by,
});

/** Delivers a receiver's pending notices at `at`: by a flush of its own, or with another wake. */
const deliver = (state: DigestState, receiver: string, at: number, how: "flush" | "ride") => {
  const pending = state.receivers[receiver]?.entries ?? [];
  if (pending.length === 0) return state;
  const seen = { ...state.seen };
  let added = 0;
  let max = state.totals.maxAddedDelayMs;
  for (const entry of pending) {
    const delay = Math.max(0, at - entry.arrivedAt);
    added += delay;
    max = Math.max(max, delay);
    const was = seen[entry.messageId];
    if (was !== undefined) seen[entry.messageId] = { ...was, ackedAt: at };
  }
  const { [receiver]: _delivered, ...receivers } = state.receivers;
  const totals = state.totals;
  return {
    ...state,
    receivers,
    seen,
    totals: {
      ...totals,
      flushes: totals.flushes + (how === "flush" ? 1 : 0),
      rodeAlong: totals.rodeAlong + (how === "ride" ? 1 : 0),
      delivered: totals.delivered + pending.length,
      addedDelayMs: totals.addedDelayMs + added,
      maxAddedDelayMs: max,
    },
  };
};

/** Closes every digest whose oldest notice waited `DIGEST_WINDOW_MS` by `now`, at that moment. */
const advance = (state: DigestState, now: number): DigestState => {
  let next = state;
  for (const [receiver, digest] of Object.entries(state.receivers)) {
    const due = digest.openedAt + DIGEST_WINDOW_MS;
    if (due <= now) next = deliver(next, receiver, due, "flush");
  }
  return next;
};

/** Adds a routine notice to its receiver's digest, dropping what it replaces there. */
const hold = (state: DigestState, receiver: string, entry: Entry): DigestState => {
  const seen = { ...state.seen };
  let collapsed = 0;
  let superseded = 0;
  const open = state.receivers[receiver];
  const kept = (open?.entries ?? []).filter((other) => {
    if (other.group.projectId !== entry.group.projectId || other.group.task !== entry.group.task) {
      return true;
    }
    const dropped = other.group.revision === entry.group.revision ? "collapsed" : "superseded";
    if (dropped === "collapsed") collapsed += 1;
    else superseded += 1;
    const was = seen[other.messageId];
    if (was !== undefined) seen[other.messageId] = { ...was, dropped };
    return false;
  });
  // A digest keeps its age when its notices are replaced: the window counts from its opening.
  const openedAt = open?.openedAt ?? entry.arrivedAt;
  return {
    ...state,
    seen,
    receivers: { ...state.receivers, [receiver]: { openedAt, entries: [...kept, entry] } },
    totals: {
      ...state.totals,
      collapsed: state.totals.collapsed + collapsed,
      superseded: state.totals.superseded + superseded,
    },
  };
};

const onNotice = (state: DigestState, input: Extract<DigestInput, { type: "notice" }>) => {
  const { message, place, at } = input;
  if (state.seen[message.id] !== undefined) {
    return { ...state, totals: { ...state.totals, repeats: state.totals.repeats + 1 } };
  }
  const open = state.openChildren[place.threadId] ?? [];
  const own = new Set<string>(message.delegatedCompletion?.taskIds ?? []);
  const sorted = classify(message, place.threadId, open.filter((id) => !own.has(id)).length);
  if (sorted === null) return state;
  // A completion means its tasks ended, even when their end event was missed (a restart between).
  const base = open.some((id) => own.has(id))
    ? withOpenChildren(
        state,
        place.threadId,
        open.filter((id) => !own.has(id)),
      )
    : state;
  const routine = ROUTINE.has(sorted.reason);
  const receiver = receiverOf(place);
  const counted: DigestState = {
    ...base,
    seen: {
      ...state.seen,
      [message.id]: {
        at,
        lane: routine ? "routine" : "immediate",
        reason: sorted.reason,
        receiver,
      },
    },
    totals: {
      ...state.totals,
      notices: {
        immediate: state.totals.notices.immediate + (routine ? 0 : 1),
        routine: state.totals.notices.routine + (routine ? 1 : 0),
      },
      byReason: bump(state.totals.byReason, sorted.reason, 1),
    },
  };
  if (!routine) return deliver(counted, receiver, at, "ride");
  return hold(counted, receiver, {
    messageId: message.id,
    threadId: place.threadId,
    reason: sorted.reason,
    group: { projectId: place.projectId, task: sorted.task, revision: sorted.revision },
    arrivedAt: at,
  });
};

/** A routine notice whose run turns out to resume the thread's own turn is immediate after all. */
const promote = (state: DigestState, messageId: string, seen: Seen): DigestState => {
  const open = state.receivers[seen.receiver];
  const rest = (open?.entries ?? []).filter((entry) => entry.messageId !== messageId);
  const receivers = { ...state.receivers };
  if (open === undefined || rest.length === 0) delete receivers[seen.receiver];
  else receivers[seen.receiver] = { ...open, entries: rest };
  const totals = state.totals;
  return {
    ...state,
    receivers,
    seen: { ...state.seen, [messageId]: { ...seen, lane: "immediate", reason: "own-work" } },
    totals: {
      ...totals,
      notices: { immediate: totals.notices.immediate + 1, routine: totals.notices.routine - 1 },
      byReason: bump(bump(totals.byReason, seen.reason, -1), "own-work", 1),
    },
  };
};

const onRun = (state: DigestState, input: Extract<DigestInput, { type: "run" }>) => {
  let next = state;
  const known = next.runs[input.runId];
  let seen = next.seen[input.userMessageId];
  if (known === undefined) {
    if (seen !== undefined && seen.lane === "routine" && input.continuation) {
      next = promote(next, input.userMessageId, seen);
      seen = next.seen[input.userMessageId];
    }
    if (seen !== undefined && seen.woke !== true) {
      const wakes = next.totals.actualWakes;
      next = {
        ...next,
        seen: { ...next.seen, [input.userMessageId]: { ...seen, woke: true } },
        totals: {
          ...next.totals,
          actualWakes: {
            immediate: wakes.immediate + (seen.lane === "immediate" ? 1 : 0),
            routine: wakes.routine + (seen.lane === "routine" ? 1 : 0),
          },
        },
      };
    }
    next = { ...next, runs: { ...next.runs, [input.runId]: { at: input.at, started: false } } };
  }
  if (!input.started || next.runs[input.runId]?.started === true) return next;
  next = { ...next, runs: { ...next.runs, [input.runId]: { at: input.at, started: true } } };
  // A routine notice's own run would not start under the digest, so it carries nothing.
  if (seen?.lane === "routine") return next;
  for (const receiver of receiversOfRun(input.place))
    next = deliver(next, receiver, input.at, "ride");
  return next;
};

/** Sets a parent's open children; none removes the parent. */
export const withOpenChildren = (
  state: DigestState,
  parentThreadId: string,
  open: ReadonlyArray<string>,
): DigestState => {
  const openChildren = { ...state.openChildren };
  if (open.length === 0) delete openChildren[parentThreadId];
  else openChildren[parentThreadId] = [...open];
  return { ...state, openChildren };
};

const onChild = (state: DigestState, input: Extract<DigestInput, { type: "child" }>) => {
  const open = state.openChildren[input.parentThreadId] ?? [];
  const has = open.includes(input.taskId);
  if (has !== input.ended) return state;
  const rest = input.ended ? open.filter((id) => id !== input.taskId) : [...open, input.taskId];
  return withOpenChildren(state, input.parentThreadId, rest);
};

/** Drops seen notices and runs past their keep; a pending notice stays. */
const prune = (state: DigestState, now: number): DigestState => {
  const pending = new Set(
    Object.values(state.receivers).flatMap((open) => open.entries.map((entry) => entry.messageId)),
  );
  const keep = <T extends { readonly at: number }>(
    records: Record<string, T>,
    limit: { readonly ms: number; readonly max: number },
    stays: (id: string) => boolean,
  ) => {
    const entries = Object.entries(records);
    const recent = entries.filter(([id, record]) => stays(id) || now - record.at <= limit.ms);
    if (recent.length === entries.length && recent.length <= limit.max) return records;
    const kept = recent.toSorted(([, a], [, b]) => b.at - a.at).slice(0, limit.max);
    for (const entry of recent) if (stays(entry[0]) && !kept.includes(entry)) kept.push(entry);
    return Object.fromEntries(kept);
  };
  const seen = keep(state.seen, KEEP_NOTICES, (id) => pending.has(id));
  const runs = keep(state.runs, KEEP_RUNS, () => false);
  return seen === state.seen && runs === state.runs ? state : { ...state, seen, runs };
};

/** One event, in the order events happen; feeding the same event twice changes nothing more. */
export const step = (state: DigestState, input: DigestInput): DigestState => {
  const advanced = advance(state, input.at);
  const next =
    input.type === "notice"
      ? onNotice(advanced, input)
      : input.type === "run"
        ? onRun(advanced, input)
        : input.type === "child"
          ? onChild(advanced, input)
          : advanced;
  return prune(next, input.at);
};

/** What the file's reader wants first: wakes today against wakes under the digest. */
export const compare = (state: DigestState) => {
  const wakes = state.totals.actualWakes;
  const today = wakes.immediate + wakes.routine;
  const digest = wakes.immediate + state.totals.flushes;
  const oldest = Object.values(state.receivers).map((open) => open.openedAt);
  return {
    today,
    digest,
    saved: today - digest,
    pendingReceivers: Object.keys(state.receivers).length,
    oldestPendingAt: oldest.length === 0 ? null : Math.min(...oldest),
  };
};
