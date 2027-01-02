/**
 * Fork (issue 3364): the proof that a thread worked on without a refused command, from its items
 * alone. Result delivery (`Orchestrator.ts`) loads this, so it must import no thread service.
 */
import type { OrchestrationV2TurnItem } from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";

import type { GuardRequest } from "./guardApprovalsStore.ts";

type Item = Pick<OrchestrationV2TurnItem, "type" | "ordinal" | "startedAt">;

const MODEL_ITEMS = ["reasoning", "assistant_message"] as const;
const WORK_ITEMS = [
  "command_execution",
  "file_change",
  "file_search",
  "web_search",
  "dynamic_tool",
  "subagent",
] as const;
export const REQUESTER_ITEMS = [...MODEL_ITEMS, ...WORK_ITEMS];

const isOneOf = (types: ReadonlyArray<string>, item: Item) => types.includes(item.type);

/**
 * The helper read the refusal (it thought or wrote after it), then used a tool again. Calls of the
 * refused one's own batch start with no such item between, so they prove nothing. A last message
 * that names the request says the helper, or who reads its result, still wants the answer.
 */
export const wentOnWithout = (
  items: ReadonlyArray<OrchestrationV2TurnItem>,
  request: Pick<GuardRequest, "id" | "createdAt">,
): boolean => {
  const inOrder = items.toSorted((a, b) => a.ordinal - b.ordinal);
  const last = inOrder.findLast((item) => item.type === "assistant_message");
  if (last?.type === "assistant_message" && last.text.includes(request.id)) return false;
  const after = (item: Item) =>
    item.startedAt !== null && DateTime.toEpochMillis(item.startedAt) > request.createdAt;
  const read = inOrder.findIndex((item) => isOneOf(MODEL_ITEMS, item) && after(item));
  return (
    read !== -1 && inOrder.slice(read + 1).some((item) => isOneOf(WORK_ITEMS, item) && after(item))
  );
};
