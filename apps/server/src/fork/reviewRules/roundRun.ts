/**
 * Fork: review rounds part 2: after a lens report, the round step (roundStep.ts) goes out once, as one record
 * (roundSends.ts) with one receiver. A pull request's steps take turns only for a read and one try, never a pause;
 * a waiting send reads the head again about once a minute (and before a relay) and drops itself when the head moved. `resume` sends what a restart left pending.
 * An `arm` step runs lens_arm for the parent first (`arm` in the world), and the parent hears only when nothing was armed.
 */
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import * as Effect from "effect/Effect";
import * as Semaphore from "effect/Semaphore";

import type { WaitDeliveryResult } from "../../waits/WaitDelivery.ts";
import type { WaitMessage } from "../../waits/WaitService.ts";
import type { LensReadError } from "./lensStartRun.ts";
import type { RoundSendRecord, RoundSendStore } from "./roundSends.ts";
import { reasonHash, type RoundStep } from "./roundStep.ts";

/** How often one message is tried while its receiver has no slot or the send is to be tried again (5 s apart: 30 min). */
export const ROUND_SEND_TRIES = 360;

/** One report's view of its pull request. */
export interface RoundPullWorld {
  /** The round step of the pull request as it stands now (lensArmRun.ts readRoundStep); null: nothing to judge. */
  readonly step: Effect.Effect<RoundStep | null, LensReadError>;
  /**
   * The open direct children of the parent that link this pull request and are not lens children: the writer,
   * when exactly one is found (or one is the writer an earlier step reached). Null: they cannot be read now.
   */
  readonly writers: Effect.Effect<ReadonlyArray<ThreadId> | null>;
}

export interface RoundRunnerWorld {
  readonly store: RoundSendStore;
  readonly deliver: (message: WaitMessage) => Effect.Effect<WaitDeliveryResult>;
  /** The pause before a `retry` or `waitsForSlot` send is tried again. */
  readonly pause: Effect.Effect<void>;
  /**
   * The record's pull request head now (null: GitHub gave none), read as its reporter: before a resumed record's
   * first try and before a relay, else every `headEvery` tries (one GitHub call a minute, not one per pause).
   */
  readonly headOf: (record: RoundSendRecord) => Effect.Effect<string | null, LensReadError>;
  /** How many tries go between two head reads of one waiting send (the slot check itself is local, every try). */
  readonly headEvery: number;
  /**
   * lens_arm for the parent, run by T3 when the step says `arm` (lensStartServer.ts): the parent is told only when it
   * did not arm, with why. Absent: the parent is told to call lens_arm, as before.
   */
  readonly arm?: (args: RoundArmRequest) => Effect.Effect<RoundArmAnswer>;
}

export interface RoundArmRequest {
  readonly projectId: string;
  readonly pr: number;
  readonly head: string;
  readonly parent: ThreadId;
}

/** `armed`: auto-merge is on for the head. Not armed: `why` says what lens_arm (or the parent's thread) answered. */
export interface RoundArmAnswer {
  readonly armed: boolean;
  readonly why: string;
}

export interface RoundSend {
  readonly to: ThreadId;
  readonly role: "writer" | "parent";
  /** The last try's answer; `moved`: the head moved before a retry, so the send was dropped. */
  readonly result: WaitDeliveryResult["type"] | "moved";
}

export interface RoundRunOutcome {
  readonly step: RoundStep | null;
  /** This run's sends, in order: a writer send that cannot reach its thread is followed by one to the parent. */
  readonly sent: ReadonlyArray<RoundSend>;
}

const short = (sha: string) => sha.slice(0, 12);

/** The receiver of a record: one message id per step and thread, so the writer and the parent each hear it once. */
const messageOf = (record: RoundSendRecord): WaitMessage => ({
  threadId: ThreadId.make(record.to),
  messageId: `${record.idKey}:${record.to}`,
  commandId: `${record.idKey}:${record.to}:send`,
  text: record.text,
});

/** The parent's message when the writer cannot be told: why, then the writer's message. */
function relayText(pr: number, fix: NonNullable<RoundSendRecord["fix"]>, why: string): string {
  return [
    `Review round ${fix.round} of ${fix.cap} on #${pr}: ${why}, so T3 could not send the writer its fix ` +
      "message. Send it to the thread that writes this pull request (or fix it yourself):",
    "",
    fix.message,
  ].join("\n");
}

const ownerText = (step: Extract<RoundStep, { kind: "owner" }>) =>
  `Review rounds on #${step.pr}${step.head === null ? "" : ` (head ${short(step.head)})`} need you: ${step.reason}. ` +
  "T3 sends nothing more for this head and reason; decide the next step.";

/** `tried`: why T3 did not arm it for the parent (the parent decides); absent: the parent calls lens_arm. */
const armText = (step: Extract<RoundStep, { kind: "arm" }>, tried?: string) =>
  `Review round ${step.round} on #${step.pr}: every lens read head ${short(step.head)}, no blocker or major is open, ` +
  (step.ci === "green"
    ? "and CI is green. "
    : "and the config names no head check, so T3 does not know CI (lens_arm reads the required checks). ") +
  (tried === undefined
    ? `Call lens_arm for #${step.pr} with head ${step.head}.`
    : `T3 did not arm #${step.pr} at head ${step.head} for you: ${tried} Decide the next step.`);

const redText = (step: Extract<RoundStep, { kind: "ci" }>) =>
  `Review round ${step.round} on #${step.pr}: every lens read head ${short(step.head)} and no blocker or major is ` +
  "open, but CI is red on it. T3 sends the writer nothing for this: have CI fixed (or re-run), then the lenses read " +
  "the new head.";

/** Why a writer send did not reach the writer; null: it did. */
function unreached(result: WaitDeliveryResult): string | null {
  switch (result.type) {
    case "delivered":
      return null;
    case "gone":
      return "the writer's thread is gone";
    case "stopped":
      return "the writer's thread was stopped";
    case "rejected":
      return `the send to the writer was refused (${result.detail})`;
    case "waitsForSlot":
      return `the writer's thread got no free slot in ${ROUND_SEND_TRIES} tries (${result.detail})`;
    case "retry":
      return `the writer's thread could not be sent to in ${ROUND_SEND_TRIES} tries (${result.detail})`;
  }
}

/** The step's record before its receiver is picked; null: the step sends nothing. */
function draftOf(step: RoundStep): {
  key: string;
  idKey: string;
  head: string | null;
  text: string;
  fix: RoundSendRecord["fix"];
} | null {
  switch (step.kind) {
    case "fix":
      return {
        key: `${step.key}:${reasonHash(JSON.stringify(step.findings))}`,
        idKey: step.key,
        head: step.head,
        text: step.message,
        fix: { round: step.round, cap: step.cap, message: step.message },
      };
    case "owner":
      return { key: step.key, idKey: step.key, head: step.head, text: ownerText(step), fix: null };
    case "arm": {
      const key = `review-round-arm:${step.pr}:${step.head}`;
      return { key, idKey: key, head: step.head, text: armText(step), fix: null };
    }
    case "ci": {
      if (step.ci !== "red") return null;
      const key = `review-round-ci-red:${step.pr}:${step.head}`;
      return { key, idKey: key, head: step.head, text: redText(step), fix: null };
    }
    case "wait":
    case "refused":
      return null;
  }
}

/** The parent's copy of a writer's fix it cannot get: from now on the record is the parent's. */
const relayOf = (record: RoundSendRecord, fix: NonNullable<RoundSendRecord["fix"]>, why: string) =>
  ({
    ...record,
    role: "parent",
    to: record.parent,
    text: relayText(record.pr, fix, why),
  }) satisfies RoundSendRecord;

export function makeRoundRunner(world: RoundRunnerWorld) {
  /** One lock per pull request: its steps take turns for a read and one try, never across a pause. */
  const locks = new Map<string, Semaphore.Semaphore>();
  const lockOf = (projectId: string, pr: number) => {
    const name = `${projectId}#${pr}`;
    let lock = locks.get(name);
    if (lock === undefined) {
      lock = Semaphore.makeUnsafe(1);
      locks.set(name, lock);
    }
    return lock;
  };
  /** The records a loop sends now: a second report or a resume leaves them to it. */
  const running = new Set<string>();

  const save = (record: RoundSendRecord) => world.store.put(record);

  /** Sends a record until it went, its head moved, or nobody can be reached; `checkFirst`: read the head first too. */
  const drive = Effect.fn("reviewRounds.drive")(
    function* (start: RoundSendRecord, sent: Array<RoundSend>, checkFirst: boolean) {
      const lock = lockOf(start.projectId, start.pr);
      let record = start;
      let tries = 0;
      // Tries since the head was last read; `headEvery` forces a read before the next try.
      let sinceRead = checkFirst ? world.headEvery : 0;
      while (true) {
        const current = record;
        const check = sinceRead >= world.headEvery;
        if (check) sinceRead = 0;
        const result = yield* lock.withPermits(1)(
          Effect.gen(function* () {
            if (check && current.head !== null) {
              const head = yield* world.headOf(current).pipe(
                Effect.map((sha) => sha?.toLowerCase() ?? null),
                Effect.catch((error) => Effect.succeed({ unread: error.message })),
              );
              if (typeof head === "object" && head !== null) {
                return {
                  type: "retry",
                  detail: `the head cannot be read: ${head.unread}`,
                } as const;
              }
              if (head !== current.head) return { type: "moved" } as const;
            }
            return yield* world.deliver(messageOf(current));
          }),
        );
        sinceRead++;
        tries++;
        if (result.type === "moved") {
          sent.push({ to: ThreadId.make(record.to), role: record.role, result: "moved" });
          yield* Effect.logInfo(
            `review rounds: ${record.key}: #${record.pr} moved past ${record.head}; not sent`,
          );
          return yield* save({ ...record, state: "dropped" });
        }
        if (
          (result.type === "retry" || result.type === "waitsForSlot") &&
          tries < ROUND_SEND_TRIES
        ) {
          yield* world.pause;
          continue;
        }
        sent.push({ to: ThreadId.make(record.to), role: record.role, result: result.type });
        if (result.type === "delivered") return yield* save({ ...record, state: "sent" });
        yield* Effect.logWarning(
          `review rounds: ${record.key} to ${record.role} ${record.to}: ${result.type}`,
        );
        const why = unreached(result);
        if (record.role === "writer" && record.fix !== null && why !== null) {
          // The writer cannot get it: the parent relays it (its head read first, as for any retry).
          record = relayOf(record, record.fix, why);
          yield* save(record);
          tries = 0;
          sinceRead = world.headEvery;
          continue;
        }
        return yield* save({ ...record, state: "failed" });
      }
    },
    (effect, start) =>
      Effect.ensuring(
        effect,
        Effect.sync(() => running.delete(start.key)),
      ),
  );

  /** Takes the round's next step after a lens report. Reads that fail send nothing (the next report tries again). */
  const afterReport = Effect.fn("reviewRounds.afterReport")(function* (args: {
    readonly projectId: string;
    readonly pr: number;
    readonly reporter: ThreadId;
    readonly parent: ThreadId;
    readonly pull: RoundPullWorld;
  }) {
    const sent: Array<RoundSend> = [];
    const taken = yield* lockOf(args.projectId, args.pr).withPermits(1)(
      Effect.gen(function* () {
        const step = yield* args.pull.step;
        const draft = step === null ? null : draftOf(step);
        if (step === null || draft === null) return { step, record: null };
        const records = yield* world.store.list;
        const known = records.find((record) => record.key === draft.key);
        if (known !== undefined) {
          // Sent, armed by T3, or dropped for a moved head: done. Pending (a loop that was lost) or failed: tried again.
          if (
            known.state === "sent" ||
            known.state === "dropped" ||
            known.state === "armed" ||
            running.has(known.key)
          ) {
            return { step, record: null };
          }
          const again = { ...known, state: "pending" } as const;
          yield* save(again);
          running.add(again.key);
          return { step, record: again };
        }
        let to = args.parent;
        let role: RoundSend["role"] = "parent";
        let text = draft.text;
        if (draft.fix !== null) {
          const writers = yield* args.pull.writers;
          // A writer an earlier step of this pull request reached, if it is still one of them.
          const reached = records.findLast(
            (record) =>
              record.projectId === args.projectId &&
              record.pr === args.pr &&
              record.role === "writer" &&
              record.state === "sent",
          )?.to;
          const writer =
            writers === null
              ? undefined
              : reached !== undefined && writers.includes(ThreadId.make(reached))
                ? ThreadId.make(reached)
                : writers.length === 1
                  ? writers[0]
                  : undefined;
          if (writer === undefined) {
            const why =
              writers === null
                ? "the threads that link this pull request cannot be read now"
                : writers.length === 0
                  ? "no open thread you started links this pull request"
                  : `${writers.length} open threads you started link this pull request`;
            text = relayText(args.pr, draft.fix, why);
          } else {
            to = writer;
            role = "writer";
          }
        }
        const record: RoundSendRecord = {
          key: draft.key,
          idKey: draft.idKey,
          projectId: args.projectId,
          pr: args.pr,
          head: draft.head,
          reporter: args.reporter,
          parent: args.parent,
          role,
          to,
          text,
          fix: draft.fix,
          state: "pending",
        };
        yield* save(record);
        running.add(record.key);
        return { step, record };
      }),
    );
    const step = taken.step;
    let record = taken.record;
    if (record !== null && step?.kind === "arm" && world.arm !== undefined) {
      // Outside the pull request's lock: lens_arm may wait for re-runs. `running` keeps a second report off this key.
      const answer = yield* world
        .arm({ projectId: args.projectId, pr: args.pr, head: step.head, parent: args.parent })
        .pipe(
          Effect.catchCause((cause) =>
            Effect.succeed({
              armed: false,
              why: `lens_arm stopped: ${String(cause).slice(0, 300)}.`,
            }),
          ),
        );
      if (answer.armed) {
        running.delete(record.key);
        yield* Effect.logInfo(`review rounds: ${record.key}: armed by T3 (${answer.why})`);
        yield* save({ ...record, state: "armed" });
        return { step, sent } satisfies RoundRunOutcome;
      }
      record = { ...record, text: armText(step, answer.why) };
      yield* save(record);
    }
    if (record !== null) yield* drive(record, sent, false);
    return { step, sent } satisfies RoundRunOutcome;
  });

  /**
   * Sends the records a restart left pending, each in its own loop; the head is read before the first try, so a
   * record whose head moved meanwhile is dropped.
   */
  const resume = Effect.gen(function* () {
    const pending = (yield* world.store.list).filter(
      (record) => record.state === "pending" && !running.has(record.key),
    );
    for (const record of pending) running.add(record.key);
    return yield* Effect.forEach(pending, (record) => drive(record, [], true), {
      concurrency: "unbounded",
      discard: true,
    });
  });

  return { afterReport, resume };
}
