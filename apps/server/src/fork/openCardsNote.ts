/**
 * Fork (issue 3364): a finished helper's result names the cards it left open and what becomes of
 * each, so the orchestrator notices them. A card that cannot be read never holds a result back.
 */
import type { OrchestrationV2Subagent } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import type * as Context from "effect/Context";

import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import { isEndedTask } from "./delegatedResults/delegatedResults.ts";
import { REQUESTER_ITEMS, wentOnWithout } from "./guardApprovals/wentOnWithout.ts";
import { readOpenCards } from "./openCardsRead.ts";

const PREFIX = "[open cards]";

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
      result.includes(PREFIX)
    ) {
      return task;
    }
    const { cards, requests } = yield* readCards;
    const own = cards.filter((card) => card.threadId === childThreadId);
    if (own.length === 0) return task;
    const turnItems = own.some((card) => card.kind === "guard")
      ? (yield* projections.value.getThreadRecords(childThreadId, ["turnItems"], {
          turnItemTypes: REQUESTER_ITEMS,
        })).turnItems
      : [];
    const lines = own.map((card) => {
      const request = requests.find((each) => each.id === card.requestId);
      if (request !== undefined && wentOnWithout(turnItems, request))
        return `- ${request.guard} request ${card.requestId}: the task went on without it, so T3 clears the card.`;
      return `- ${request === undefined ? `step ${card.requestId} (${JSON.stringify(card.text)})` : `${request.guard} request ${card.requestId}`}: still shown to the owner.`;
    });
    const keep = lines.some((line) => line.endsWith("owner."))
      ? "\nIf nothing needs one still shown, take it back: t3_pending_request respond with its requestId and `withdraw` (the reason)."
      : "";
    return {
      ...task,
      result: `${result}\n\n${PREFIX} This task ended with cards open for the owner:\n${lines.join("\n")}${keep}`,
    };
  });
});
