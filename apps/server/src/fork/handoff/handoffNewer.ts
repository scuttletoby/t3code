/** The queue owns delivery. Only the senders, in delivery order, belong in the handoff. */
import type {
  OrchestrationV2ConversationMessage,
  OrchestrationV2Run,
} from "@t3tools/contracts/orchestrationV2";

import { stateList } from "../orchestratorState.ts";
import { queuedRunsInDeliveryOrder } from "../../orchestration-v2/QueuedRunOrder.ts";

const senderOf = (message: OrchestrationV2ConversationMessage) =>
  message.delegatedCompletion !== undefined
    ? "a child task (its result)"
    : message.notification !== undefined
      ? "T3 (a wake)"
      : message.scheduledTaskId !== undefined
        ? "a scheduled task"
        : message.createdBy === "user"
          ? "the person"
          : message.senderThreadId !== undefined
            ? `the agent of thread ${message.senderThreadId}`
            : "an agent";

export function queuedSenders(
  records: {
    readonly runs: ReadonlyArray<OrchestrationV2Run>;
    readonly messages: ReadonlyArray<OrchestrationV2ConversationMessage>;
  },
  handoff: OrchestrationV2Run | undefined,
): ReadonlyArray<string> {
  return queuedRunsInDeliveryOrder(records).flatMap((run) => {
    if (run.id === handoff?.id) return [];
    const message = records.messages.find((candidate) => candidate.id === run.userMessageId);
    return [message === undefined ? "unknown" : senderOf(message)];
  });
}

export const queuedMessagesLine = (senders: ReadonlyArray<string>, listBudget?: number) =>
  senders.length === 0
    ? "Queued messages: none."
    : [
        `Queued messages (${senders.length}, in delivery order):`,
        ...stateList(senders, (sender) => `- from ${sender}`, "t3_queue", listBudget),
      ].join("\n");
