/**
 * Fork: a message from the thread holding `threadRoles.assistant` says the user's assistant sent it.
 * The server sets the id per process (apps/server/src/fork/assistantSenderRole.ts); `null`: upstream's
 * note. Made when rendered, so a handoff labels old messages by today's role (docs/fork/README.md).
 */
import type { ThreadId } from "./baseSchemas.ts";
import type { OrchestrationV2Actor, OrchestrationV2LinkedSender } from "./orchestrationV2.ts";

/** The fields of a message the sender check reads. */
export interface AssistantSenderFields {
  readonly createdBy: OrchestrationV2Actor;
  readonly senderThreadId?: ThreadId | undefined;
  readonly linkedSender?: OrchestrationV2LinkedSender | undefined;
}

let assistantThreadId: string | null = null;

/** Sets which thread holds `threadRoles.assistant` here; `null` for none. */
export function setAssistantThreadId(threadId: string | null): void {
  assistantThreadId = threadId;
}

/** The thread held as `threadRoles.assistant` here, or `null`. */
export function currentAssistantThreadId(): string | null {
  return assistantThreadId;
}

/**
 * True when an agent in this machine's assistant thread sent the message. A linked sender (a
 * thread on another machine) never is, even with the same id.
 */
export function isAssistantSender(message: AssistantSenderFields): boolean {
  return (
    assistantThreadId !== null &&
    message.createdBy === "agent" &&
    message.linkedSender === undefined &&
    message.senderThreadId === assistantThreadId
  );
}

/** The assistant's note before `text`, or the note alone for empty text (as upstream's note). */
export function withAssistantNote(message: AssistantSenderFields, text: string): string {
  const note = `[T3 Code: the user's assistant (the agent in T3 thread ${JSON.stringify(message.senderThreadId)}) sent this message, not the user.]`;
  return text === "" ? note : `${note}\n\n${text}`;
}
