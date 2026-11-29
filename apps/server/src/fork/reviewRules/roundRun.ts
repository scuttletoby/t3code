/**
 * Fork: review rounds by code, part 2: after a lens report, the server takes the round step (roundStep.ts). `fix` goes
 * to the writer; `owner` and `arm` to the orchestrator; the rest send nothing. Message ids come from the step key, and
 * the waits' delivery finds a message or receipt before it sends: each is sent once, recorded only by a sent one.
 */
import type { ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import type { WaitDeliveryResult } from "../../waits/WaitDelivery.ts";
import type { WaitMessage } from "../../waits/WaitService.ts";
import type { LensReadError } from "./lensStartRun.ts";
import type { RoundStep } from "./roundStep.ts";

/** How often one message is tried while its receiver has no slot or the send is to be tried again (5 s apart: 30 min). */
export const ROUND_SEND_TRIES = 360;

export interface RoundRunWorld {
  /** The round step of the pull request as it stands now (lensArmRun.ts readRoundStep); null: nothing to judge. */
  readonly step: Effect.Effect<RoundStep | null, LensReadError>;
  /** The thread that started the lens that reported (the orchestrator). */
  readonly parent: ThreadId;
  /**
   * The open threads that link this pull request, other than the parent and the lens children: the writer, when
   * exactly one is found. Null: they cannot be read now.
   */
  readonly writers: Effect.Effect<ReadonlyArray<ThreadId> | null>;
  readonly deliver: (message: WaitMessage) => Effect.Effect<WaitDeliveryResult>;
  /** The pause before a `retry` or `waitsForSlot` send is tried again. */
  readonly pause: Effect.Effect<void>;
}

export interface RoundSend {
  readonly to: ThreadId;
  readonly role: "writer" | "parent";
  readonly result: WaitDeliveryResult["type"];
}

export interface RoundRunOutcome {
  readonly step: RoundStep | null;
  /** The sends, in order: a writer send that cannot reach its thread is followed by one to the parent. */
  readonly sent: ReadonlyArray<RoundSend>;
}

const short = (sha: string) => sha.slice(0, 12);

/** The receiver of a key: one message id per key and thread, so the writer and the parent each hear it once. */
const messageOf = (key: string, to: ThreadId, text: string): WaitMessage => ({
  threadId: to,
  messageId: `${key}:${to}`,
  commandId: `${key}:${to}:send`,
  text,
});

/** The parent's message when the writer cannot be told: why, then the writer's message. */
function relayText(step: Extract<RoundStep, { kind: "fix" }>, why: string): string {
  return [
    `Review round ${step.round} of ${step.cap} on #${step.pr}: ${why}, so T3 could not send the writer its fix ` +
      "message. Send it to the thread that writes this pull request (or fix it yourself):",
    "",
    step.message,
  ].join("\n");
}

const ownerText = (step: Extract<RoundStep, { kind: "owner" }>) =>
  `Review rounds on #${step.pr}${step.head === null ? "" : ` (head ${short(step.head)})`} need you: ${step.reason}. ` +
  "T3 sends nothing more for this head and reason; decide the next step.";

const armText = (step: Extract<RoundStep, { kind: "arm" }>) =>
  `Review round ${step.round} on #${step.pr}: every lens read head ${short(step.head)}, no blocker or major is open, ` +
  `and CI is green. Call lens_arm for #${step.pr} with head ${step.head}.`;

/** Why a writer send did not reach the writer; null: it did, or it is still being tried. */
const unreached = (result: WaitDeliveryResult): string | null => {
  switch (result.type) {
    case "gone":
      return "the writer's thread is gone";
    case "stopped":
      return "the writer's thread was stopped";
    case "rejected":
      return `the send to the writer was refused (${result.detail})`;
    default:
      return null;
  }
};

/** Takes the round's next step after a lens report. Reads that fail send nothing (the next report tries again). */
export const runRoundAfterReport = Effect.fn("reviewRounds.afterReport")(function* (
  world: RoundRunWorld,
) {
  const step = yield* world.step;
  const sent: Array<RoundSend> = [];
  /** Sends once, trying again while the receiver waits for a slot or the send is to be tried again. */
  const send = Effect.fn("reviewRounds.send")(function* (
    role: RoundSend["role"],
    message: WaitMessage,
  ) {
    let result = yield* world.deliver(message);
    for (let tries = 1; tries < ROUND_SEND_TRIES; tries++) {
      if (result.type !== "retry" && result.type !== "waitsForSlot") break;
      yield* world.pause;
      result = yield* world.deliver(message);
    }
    sent.push({ to: message.threadId, role, result: result.type });
    if (result.type !== "delivered") {
      yield* Effect.logWarning(
        `review rounds: ${message.messageId} to ${role} ${message.threadId}: ${result.type}`,
      );
    }
    return result;
  });

  if (step === null) return { step, sent } satisfies RoundRunOutcome;
  switch (step.kind) {
    case "fix": {
      const writers = yield* world.writers;
      const writer = writers?.length === 1 ? writers[0] : undefined;
      if (writer === undefined) {
        const why =
          writers === null
            ? "the threads that link this pull request cannot be read now"
            : writers.length === 0
              ? "no open thread other than yours links this pull request"
              : `${writers.length} open threads link this pull request`;
        yield* send("parent", messageOf(step.key, world.parent, relayText(step, why)));
        break;
      }
      const result = yield* send("writer", messageOf(step.key, writer, step.message));
      const why = unreached(result);
      if (why !== null) {
        yield* send("parent", messageOf(step.key, world.parent, relayText(step, why)));
      }
      break;
    }
    case "owner":
      yield* send("parent", messageOf(step.key, world.parent, ownerText(step)));
      break;
    case "arm":
      yield* send(
        "parent",
        messageOf(`review-round-arm:${step.pr}:${step.head}`, world.parent, armText(step)),
      );
      break;
    case "wait":
    case "ci":
    case "refused":
      break;
  }
  return { step, sent } satisfies RoundRunOutcome;
});
