/**
 * Fork: the messages that wait behind a handoff. The new session gets the next one in the handoff
 * message itself and acts on it in that turn. It stays queued and still arrives as its own turn, so
 * a failed, stopped or repeated handoff loses nothing. Pure.
 */
import type {
  OrchestrationV2ConversationMessage,
  OrchestrationV2Run,
} from "@t3tools/contracts/orchestrationV2";
import { isSlashCommand } from "@t3tools/shared/composerTrigger";

import { stateList } from "../orchestratorState.ts";
import { queuedRunsInDeliveryOrder } from "../../orchestration-v2/QueuedRunOrder.ts";

/** A longer message, or one with attachments, waits for its own turn. */
const NEXT_MESSAGE_MAX_CHARS = 8_000;
const LINE_MAX_CHARS = 160;

export interface NewerMessage {
  readonly from: string;
  readonly text: string;
  /** The new session can act on it from the text alone. */
  readonly complete: boolean;
}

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

/** What waits, in the order it arrives; `handoff` itself, when it is queued too, left out. */
export function newerMessages(
  records: {
    readonly runs: ReadonlyArray<OrchestrationV2Run>;
    readonly messages: ReadonlyArray<OrchestrationV2ConversationMessage>;
  },
  handoff: OrchestrationV2Run | undefined,
): ReadonlyArray<NewerMessage> {
  return queuedRunsInDeliveryOrder(records).flatMap((run) => {
    if (run.id === handoff?.id) return [];
    const message = records.messages.find((candidate) => candidate.id === run.userMessageId);
    if (message === undefined) return [{ from: "unknown", text: "", complete: false }];
    return [
      {
        from: senderOf(message),
        text: message.text,
        complete:
          run.queueHeld !== true &&
          run.freshContext !== true &&
          run.outputSchema === undefined &&
          message.attachments.length === 0 &&
          (message.context?.records.length ?? 0) === 0 &&
          !isSlashCommand(message) &&
          message.text.trim() !== "" &&
          message.text.length <= NEXT_MESSAGE_MAX_CHARS,
      },
    ];
  });
}

const firstLine = (text: string) => {
  const line = text.trim().split("\n")[0] ?? "";
  return line.length > LINE_MAX_CHARS ? `${line.slice(0, LINE_MAX_CHARS)}...` : line;
};

/** Part 1's line for them. */
export const queuedMessagesLine = (messages: ReadonlyArray<NewerMessage>, listBudget?: number) =>
  messages.length === 0
    ? "Queued messages: none."
    : [
        "Queued messages (newer than the notes; each arrives here in its own turn, in this order):",
        ...stateList(
          messages,
          (message) =>
            `- from ${message.from}: ${message.text.trim() === "" ? "text unread" : JSON.stringify(firstLine(message.text))}`,
          "t3_queue",
          listBudget,
        ),
      ].join("\n");
