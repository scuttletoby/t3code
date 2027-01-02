/**
 * Fork (issues 3364, 3377): a finished helper's result names the cards it left open, what becomes of
 * each, and its optional steps, so the orchestrator notices them. A card that cannot be read never
 * holds a result back. A helper on a linked machine: linkedCardsNote.ts.
 */
import type { OrchestrationV2Subagent } from "@t3tools/contracts";
import type * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import { isEndedTask } from "./delegatedResults/delegatedResults.ts";
import { REQUESTER_ITEMS } from "./guardApprovals/wentOnWithout.ts";
import { readOpenCards } from "./openCardsRead.ts";
import { CARDS_PREFIX, cardsText, type Place, type TaskCard, taskCards } from "./taskCards.ts";

export const noted = (result: string, cards: ReadonlyArray<TaskCard>, place: Place) =>
  cards.length === 0
    ? result
    : `${result}\n\n${cardsText("This task ended and left for the owner or you", cards, place)}`;

/** The updated task, with the note in its result when its helper left a card open. */
export const make = Effect.gen(function* () {
  const projections = yield* Effect.serviceOption(ProjectionStore.ProjectionStoreV2);
  const services = yield* Effect.context<never>();
  const readCards = readOpenCards().pipe(Effect.provideContext(services as Context.Context<never>));
  return Effect.fn("fork.openCardsNote")(function* (task: OrchestrationV2Subagent) {
    const { childThreadId, result } = task;
    if (
      Option.isNone(projections) ||
      task.origin !== "app_owned" ||
      childThreadId === null ||
      result === null ||
      !isEndedTask(task) ||
      result.includes(CARDS_PREFIX)
    ) {
      return task;
    }
    const store = projections.value;
    const cards = yield* taskCards(
      {
        threadId: childThreadId,
        runs: store.getThreadRecords(childThreadId, ["runs"]).pipe(Effect.map(({ runs }) => runs)),
        items: store
          .getThreadRecords(childThreadId, ["turnItems"], { turnItemTypes: REQUESTER_ITEMS })
          .pipe(Effect.map(({ turnItems }) => turnItems)),
      },
      yield* readCards,
    );
    return cards.length === 0
      ? task
      : { ...task, result: noted(result, cards, { threadId: childThreadId }) };
  });
});
