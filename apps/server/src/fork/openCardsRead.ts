/**
 * Fork (issue 3364): the open cards as this server's files hold them. Result delivery
 * (`Orchestrator.ts`) loads this, so it must import no thread service; who may take a card back is
 * in openCards.ts.
 */
import { RuntimeRequestId, ThreadId } from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import { openRequests } from "./guardApprovals/guardApprovals.ts";
import { makeGuardApprovalsStore } from "./guardApprovals/guardApprovalsStore.ts";
import { makeNeedsYouStore } from "./needsYou/needsYouStore.ts";

export const OpenCard = Schema.Struct({
  requestId: RuntimeRequestId,
  kind: Schema.Literals(["guard", "step"]),
  threadId: ThreadId,
  /** The refused command's start, or the step's title. */
  text: Schema.String,
});
export type OpenCard = typeof OpenCard.Type;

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
  const cards = [
    ...requests.flatMap((request) =>
      request.threadId === null
        ? []
        : [
            {
              requestId: RuntimeRequestId.make(request.id),
              kind: "guard" as const,
              threadId: ThreadId.make(request.threadId),
              text: cut(request.title ?? request.command),
            },
          ],
    ),
    ...(steps.ok ? steps.records : []).flatMap((record) =>
      record.state !== "open"
        ? []
        : [
            {
              requestId: RuntimeRequestId.make(record.id),
              kind: "step" as const,
              threadId: ThreadId.make(record.threadId),
              text: cut(record.step),
            },
          ],
    ),
  ] satisfies ReadonlyArray<OpenCard>;
  return { cards, requests, unread: !guard.ok || !steps.ok };
});
