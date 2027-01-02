/**
 * Fork (supervisor step 5, issues 1627 and 2683): the reaction ladder over the ledger of told keys. Pure.
 * A key climbs while the tick still gives it: the thread to wake, the thread a person reads for it,
 * then the alert channel only for a confirmed step only a person can take.
 */
// oxlint-disable-next-line effecttsgo/node-builtin-import -- the message ids must be a deterministic digest.
import * as NodeCrypto from "node:crypto";

import {
  ForkSupervisorEventKind,
  type ForkSupervisorRow,
  NodeId,
  ThreadId,
} from "@t3tools/contracts";
import * as Schema from "effect/Schema";

import { supervisorReportIds } from "../delegatedResults/delegatedResults.ts";

const LadderLevel = Schema.Literals([1, 2, 3]);
export type LadderLevel = typeof LadderLevel.Type;

const EntryState = Schema.Literals([
  /** Written before the send; a restart sends again with the same ids, answered from the first. */
  "sending",
  /** In the told thread: it climbs when the turn that read it ends while the key is still given. */
  "sent",
  /** The told thread is gone, stopped or refused it: it climbs on the next tick. */
  "refused",
  /** Level 3, before logging the alert. */
  "listing",
  /** Level 3, logged and pushed. */
  "listed",
  /** A person marked its step done. */
  "done",
  /** The judge no longer gives the key. */
  "cleared",
]);
export type EntryState = typeof EntryState.Type;

const LedgerEntry = Schema.Struct({
  key: Schema.String,
  kind: ForkSupervisorEventKind,
  subject: Schema.String,
  evidence: Schema.String,
  /** The threads its row names. */
  threads: Schema.Array(Schema.String),
  /** A report event's delegated task: its level 1 message is one the reminder reads as told. */
  task: Schema.optionalKey(Schema.String),
  /** The step only a person can take, in plain words; absent: no card (level 3) for it. */
  person: Schema.optionalKey(Schema.String),
  level: LadderLevel,
  state: EntryState,
  /** The threads told, in order; at levels 1 and 2 the last is this level's. */
  told: Schema.Array(Schema.String),
  /**
   * The told thread's newest run when the message went in; the message is queued, so the run that
   * reads it is a later one.
   */
  seenRun: Schema.optionalKey(Schema.NullOr(Schema.String)),
  /**
   * The message it goes or went out in: alarms due for one thread at the same time share one. Kept
   * over a restart, so a send cut half-way is found again. Absent: no send of it was tried.
   */
  message: Schema.optionalKey(Schema.String),
  /** Legacy step retained only until it is withdrawn. */
  step: Schema.optionalKey(Schema.String),
  /** Its last change (ms). */
  at: Schema.Number,
});
export type LedgerEntry = typeof LedgerEntry.Type;

/** The ledger file: the keys told and how far up each went. Only this survives a restart. */
export const LadderLedgerFile = Schema.Struct({
  version: Schema.Literal(1),
  entries: Schema.Array(LedgerEntry),
});

/** A told thread as this tick read it. */
export type ThreadNow =
  | { readonly kind: "gone" }
  /** Not read on this tick: nothing is claimed. */
  | { readonly kind: "unread" }
  | {
      readonly kind: "live";
      readonly run: { readonly id: string; readonly running: boolean } | null;
      /** The judge found it dead or silent itself: it cannot act on what it was told. */
      readonly stuck: boolean;
    };

export interface LadderTick {
  readonly now: number;
  readonly rows: ReadonlyArray<ForkSupervisorRow>;
  /** Every source was read: a key the judge did not give is gone. */
  readonly complete: boolean;
  readonly thread: (id: string) => ThreadNow;
  /** The thread a person reads for `id`, here and live, if it is not `id` itself. */
  readonly above: (id: string) => string | null;

  /** Keys whose state could not be read again now (the forge was unreadable): never to the owner. */
  readonly unconfirmed?: ReadonlySet<string>;
}

/** Settled entries are kept this long, so a key that comes back is still not told again. */
export const KEEP_SETTLED_MS = 7 * 24 * 60 * 60 * 1000;

const SETTLED = new Set<EntryState>(["done", "cleared"]);

/** The message and command ids of a key's level: the same on every try. */
export function messageIds(key: string, level: LadderLevel) {
  const digest = NodeCrypto.createHash("sha256").update(key).digest("hex").slice(0, 24);
  const messageId = `supervisor:${digest}:${level}`;
  return { messageId, commandId: `${messageId}:0` };
}

/** The ids of one message with these alarms, all for the same thread. */
export function groupIds(entries: ReadonlyArray<LedgerEntry>) {
  const [first] = entries;
  const told = (entry: LedgerEntry) =>
    entry.level === 1 && entry.task !== undefined ? [NodeId.make(entry.task)] : [];
  const tasks = entries.flatMap(told);
  const key =
    entries.length === 1
      ? first!.key
      : entries
          .map((entry) => `${entry.key}\n${entry.level}`)
          .toSorted()
          .join("\n");
  return tasks.length > 0
    ? supervisorReportIds(ThreadId.make(first!.told.at(-1)!), tasks, key)
    : messageIds(key, first!.level);
}

/** At most this many alarms in one message. */
const ALARMS_PER_MESSAGE = 10;

/**
 * Whether a waiting alarm may go out on this tick: the tick still gives it and nothing holds it. One
 * that waited for an agent slot could else go out when its parent starts to read that very result.
 */
const mayGo = (entry: LedgerEntry, row: ForkSupervisorRow | undefined) =>
  row !== undefined && (entry.level !== 1 || row.held === undefined);

/**
 * The waiting alarms that go out now, each with its message, and the messages. Those with none yet
 * join the others for the same thread. The caller stores the entries before it sends.
 */
export function planSends(
  entries: ReadonlyArray<LedgerEntry>,
  rows: ReadonlyArray<ForkSupervisorRow>,
): {
  readonly entries: ReadonlyArray<LedgerEntry>;
  readonly messages: ReadonlyArray<ReadonlyArray<LedgerEntry>>;
} {
  const given = new Map(rows.map((row) => [row.key, row]));
  const going = entries.filter(
    (entry) => entry.state === "sending" && mayGo(entry, given.get(entry.key)),
  );
  const fresh = new Map<string, LedgerEntry[]>();
  for (const entry of going) {
    if (entry.message !== undefined) continue;
    const to = entry.told.at(-1)!;
    fresh.set(to, [...(fresh.get(to) ?? []), entry]);
  }
  const messageOf = new Map<string, string>();
  for (const waiting of fresh.values()) {
    for (let at = 0; at < waiting.length; at += ALARMS_PER_MESSAGE) {
      const group = waiting.slice(at, at + ALARMS_PER_MESSAGE);
      const { messageId } = groupIds(group);
      for (const entry of group) messageOf.set(entry.key, messageId);
    }
  }
  const planned = entries.map((entry) => {
    const message = messageOf.get(entry.key);
    return message === undefined ? entry : { ...entry, message };
  });
  const sends = new Set(going.map((entry) => entry.key));
  const messages = new Map<string, LedgerEntry[]>();
  for (const entry of planned) {
    if (!sends.has(entry.key)) continue;
    messages.set(entry.message!, [...(messages.get(entry.message!) ?? []), entry]);
  }
  return { entries: planned, messages: [...messages.values()] };
}

/** What the told thread may do about the event. */
const ACTIONS: Record<ForkSupervisorRow["kind"], string> = {
  report_undelivered: "Read the child's result (task_status or t3_thread_read) and act on it.",
  ended_no_report:
    "Read what the child did (t3_thread_read), then ask it for its report or end its task.",
  target_failed: "Act on the target, or end the wait (wait_cancel) and decide what comes next.",
  target_gone: "End the wait (wait_cancel) and decide what comes next.",
  child_dead: "Read the child (t3_thread_read), then stop it (task_cancel) or start it again.",
  child_silent: "Read the child (t3_thread_read), then stop it (task_cancel) or start it again.",
  wait_orphaned: "End the wait (wait_cancel), or start the thread that holds it again.",
  wait_cycle: "End one of the waits (wait_cancel) so the others can end.",
  checks_cancelled: "Run the cancelled checks again, or push again.",
  task_looping: "Stop the fix rounds and change the approach.",
  report_mismatch: "Read the records it names yourself, and act on them, not on the report.",
};

/** What an alarm says, and what comes next if it stays. */
function alarmText(entry: LedgerEntry) {
  const before = entry.told.slice(0, -1);
  const earlier =
    before.length === 0
      ? ""
      : ` ${before.join(", ")} ${before.length === 1 ? "was" : "were"} told and it is still so after ${before.length === 1 ? "its" : "their"} turn.`;
  const next =
    entry.level === 1
      ? "it goes to the thread a person reads for you, if there is one"
      : entry.person === undefined
        ? "it stays in the supervisor's rows (wait_list with supervisor: true); nobody else is told"
        : "it goes to the alert channel";
  return {
    says: `(${entry.kind}, ${entry.subject}): ${entry.evidence}${earlier} ${ACTIONS[entry.kind]}`,
    next,
  };
}

/** The text of a level 1 or 2 message with these alarms. */
export function messageText(entries: ReadonlyArray<LedgerEntry>): string {
  const [first, ...rest] = entries.map(alarmText);
  if (rest.length === 0) {
    return `T3 supervisor ${first!.says} It is read again first: if it is over by then, nothing more happens. If it is still so when this turn ends, ${first!.next}.`;
  }
  return [
    `T3 supervisor: ${entries.length} alarms.`,
    ...[first!, ...rest].map(
      ({ says, next }) => `- ${says} If it is still so when this turn ends, ${next}.`,
    ),
    "Each is read again first: if it is over by then, nothing more happens.",
  ].join("\n");
}

/**
 * The alert and its reason, in plain words with no
 * ids. Only an entry with a person's step is listed.
 */
export function stepText(entry: LedgerEntry) {
  return {
    step: entry.person ?? `Supervisor: ${entry.evidence}`,
    why: "The agents were told first and could not mend it. This goes away by itself once it is over.",
  };
}

/** The thread a step is listed under: the row's first thread, else the last one told. */
export const stepThread = (entry: LedgerEntry): string | null =>
  entry.threads[0] ?? entry.told.at(-1) ?? null;

/** Whether a key may become a card: a person's step, and its state confirmed on this tick. */
const toOwner = (entry: { readonly key: string; readonly person?: string }, tick: LadderTick) =>
  entry.person !== undefined && tick.unconfirmed?.has(entry.key) !== true;

/**
 * The entry one level up: the thread above the last told one, unless it was told already; else
 * the owner, if a person has a step. With neither it stays where it is.
 */
function climb(entry: LedgerEntry, tick: LadderTick, from: string | null): LedgerEntry {
  const up = entry.level === 1 && from !== null ? tick.above(from) : null;
  const { seenRun: _seenRun, ...rest } = entry;
  if (up !== null && !entry.told.includes(up)) {
    return { ...rest, level: 2, state: "sending", told: [...entry.told, up], at: tick.now };
  }
  return toOwner(entry, tick) ? { ...rest, level: 3, state: "listing", at: tick.now } : entry;
}

/** Whether the thread told at this level has had its turn and the key is still given. */
export function overdue(entry: LedgerEntry, now: ThreadNow): boolean {
  if (now.kind === "gone") return true;
  if (now.kind === "unread") return false;
  if (now.stuck) return true;
  const { run } = now;
  return run !== null && !run.running && run.id !== entry.seenRun;
}

/**
 * One tick of the ladder: the entries as they are now. The caller sends each `sending` entry,
 * logs each new alert and publishes those still outstanding.
 */
export function stepLadder(
  entries: ReadonlyArray<LedgerEntry>,
  tick: LadderTick,
): ReadonlyArray<LedgerEntry> {
  const given = new Map(tick.rows.map((row) => [row.key, row]));
  const next: LedgerEntry[] = [];
  for (const entry of entries) {
    if (SETTLED.has(entry.state)) {
      if (tick.now - entry.at < KEEP_SETTLED_MS) next.push(entry);
      continue;
    }
    const row = given.get(entry.key);
    if (tick.complete && row === undefined) {
      // Nobody was told: a key that comes back is new, so a result lost later still raises it.
      if (entry.state === "sending" && entry.level === 1 && entry.message === undefined) continue;
      next.push({ ...entry, state: "cleared", at: tick.now });
      continue;
    }
    // The tick's row says whether a person has a step now; a key not read now keeps what it had.
    const { person: _person, ...bare } = entry;
    const current: LedgerEntry =
      row === undefined
        ? entry
        : { ...bare, ...(row.person === undefined ? {} : { person: row.person }) };
    // A card no person can act on (an older one, or one whose step is gone) is withdrawn.
    if (
      (current.state === "listing" || current.state === "listed") &&
      current.person === undefined
    ) {
      next.push({ ...current, state: "cleared", at: tick.now });
      continue;
    }
    const told = current.told.at(-1) ?? null;
    switch (current.state) {
      case "refused":
        next.push(row === undefined ? current : climb(current, tick, told));
        continue;
      case "sent":
        next.push(
          row !== undefined && told !== null && overdue(current, tick.thread(told))
            ? climb(current, tick, told)
            : current,
        );
        continue;
      default:
        next.push(current);
    }
  }
  const known = new Set(entries.map((entry) => entry.key));
  for (const row of tick.rows) {
    if (!row.wouldSend || known.has(row.key)) continue;
    const base = {
      key: row.key,
      kind: row.kind,
      subject: row.subject,
      evidence: row.evidence,
      threads: row.threads,
      ...(row.task === undefined ? {} : { task: row.task }),
      ...(row.person === undefined ? {} : { person: row.person }),
      at: tick.now,
    };
    if (row.notify !== undefined) {
      next.push({ ...base, level: 1, state: "sending", told: [row.notify] });
      continue;
    }
    // Nobody below to wake: the thread a person reads for the first thread it names, else the
    // owner if a person has a step; else nobody is told (the row stays in the dry run).
    const first = row.threads[0];
    const up = first === undefined ? null : tick.above(first);
    if (up !== null) next.push({ ...base, level: 2, state: "sending", told: [up] });
    else if (toOwner(base, tick)) next.push({ ...base, level: 3, state: "listing", told: [] });
  }
  return next.toSorted((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
}

/** What the send of a `sending` entry did. */
export type SendOutcome =
  /** `seenRun`: the told thread's newest run before the send. */
  | { readonly type: "delivered"; readonly seenRun: string | null }
  | { readonly type: "refused" }
  /** It may be recorded (unreadable): the same message next tick. */
  | { readonly type: "later" }
  /** Nothing was sent (no agent slot, or its thread has it in hand now): due again next tick. */
  | { readonly type: "unsent" };

export function afterSend(entry: LedgerEntry, outcome: SendOutcome, now: number): LedgerEntry {
  if (outcome.type === "later") return entry;
  if (outcome.type === "unsent") {
    const { message: _message, ...rest } = entry;
    return rest;
  }
  if (outcome.type === "refused") return { ...entry, state: "refused", at: now };
  return { ...entry, state: "sent", seenRun: outcome.seenRun, at: now };
}
