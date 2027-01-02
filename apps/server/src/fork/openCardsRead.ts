/**
 * Fork (issues 3364, 3377): the open cards as this server's files hold them. Result delivery
 * (`Orchestrator.ts`) loads this, so it must import no thread service; who may take a card back is
 * in openCards.ts.
 */
import { RuntimeRequestId, ThreadId } from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import { openRequests } from "./guardApprovals/guardApprovals.ts";
import { makeGuardApprovalsStore } from "./guardApprovals/guardApprovalsStore.ts";
import type { Asked } from "./guardApprovals/wentOnWithout.ts";
import { makeNeedsYouStore } from "./needsYou/needsYouStore.ts";
import { askedStep } from "./needsYou/needsYouSteps.ts";

export const OpenCard = Schema.Struct({
  requestId: RuntimeRequestId,
  kind: Schema.Literals(["guard", "step"]),
  threadId: ThreadId,
  /** The refused command's start, or the step's title. */
  text: Schema.String,
});
export type OpenCard = typeof OpenCard.Type;

/** A card with what this server needs to judge it; only `card` goes to an agent's list. */
export interface CardHere {
  readonly card: OpenCard;
  readonly asked: Asked;
  /** What would make it unnecessary, in its thread's words. */
  readonly until?: string;
  /** The guard that refused the command. */
  readonly guard?: string;
  /** It leaves by itself once its thread went on without it. */
  readonly endsWithWork: boolean;
  /** An older guard kit filed it by itself: a card only once its thread stopped and waits. */
  readonly unasked: boolean;
}

/** An optional step: never a card, kept for the parent of its thread. */
export interface NoteHere {
  readonly id: string;
  readonly threadId: string;
  readonly text: string;
  readonly why: string;
}

const TEXT_MAX = 200;

export const cut = (text: string) => {
  const chars = Array.from(text);
  return chars.length <= TEXT_MAX ? text : `${chars.slice(0, TEXT_MAX - 1).join("")}…`;
};

/** Every open card of this server whose thread is known; `unread`: a list that cannot be read. */
export const readOpenCards = Effect.fn("fork.openCards.read")(function* () {
  const now = yield* Clock.currentTimeMillis;
  const guard = yield* (yield* makeGuardApprovalsStore).read;
  const steps = yield* (yield* makeNeedsYouStore).read;
  const requests = guard.ok ? openRequests(guard, now).pending : [];
  const records = steps.ok ? steps.records : [];
  const cards: ReadonlyArray<CardHere> = [
    ...requests.flatMap((request): ReadonlyArray<CardHere> =>
      request.threadId === null
        ? []
        : [
            {
              card: {
                requestId: RuntimeRequestId.make(request.id),
                kind: "guard",
                threadId: ThreadId.make(request.threadId),
                text: cut(request.title ?? request.command),
              },
              asked: { id: request.id, createdAt: request.createdAt },
              ...(request.ask === null ? {} : { until: request.ask.until }),
              guard: request.guard,
              endsWithWork: true,
              unasked: request.ask === null,
            },
          ],
    ),
    ...records.flatMap((record): ReadonlyArray<CardHere> =>
      record.state !== "open"
        ? []
        : [
            {
              card: {
                requestId: RuntimeRequestId.make(record.id),
                kind: "step",
                threadId: ThreadId.make(record.threadId),
                text: cut(record.step),
              },
              asked: askedStep(record),
              ...(record.until === undefined ? {} : { until: record.until }),
              endsWithWork: record.blocks === "this_task",
              unasked: false,
            },
          ],
    ),
  ];
  const notes = records.flatMap((record): ReadonlyArray<NoteHere> =>
    record.note === true
      ? [{ id: record.id, threadId: record.threadId, text: cut(record.step), why: record.why }]
      : [],
  );
  return { cards, notes, unread: !guard.ok || !steps.ok };
});
