import type { ThreadStructure } from "./models.ts";

type Message = ThreadStructure["messages"][number];

/**
 * Fork: the queued list shows only what a person typed. Messages an agent, the system or a
 * scheduled task sent stay queued and the server delivers them in order; they are only left out
 * of the visible list, as upstream does for delegated completions and notifications.
 */
export function addMachineSentMessageIds(
  hidden: Set<Message["id"]>,
  messages: ReadonlyArray<Message>,
): void {
  for (const message of messages) {
    if (
      message.createdBy === "agent" ||
      message.createdBy === "system" ||
      message.scheduledTaskId !== undefined
    ) {
      hidden.add(message.id);
    }
  }
}

// The server parks a fresh start behind the notes. That hidden run spans the gap
// when neither session is active. Only live runs count, including after a reconnect.
export function handoffQueueState(
  { runs, thread }: Pick<ThreadStructure, "runs" | "thread">,
  active: ThreadStructure["runs"][number] | null,
) {
  if (runs.some((run) => run.status === "queued" && run.queueHeld)) return {};
  const write = `handoff-write:${thread.id}:`;
  const fresh = `handoff:${thread.id}:`;
  const matches = (id: string | undefined, prefix: string) =>
    id?.startsWith(prefix) && id.length > prefix.length;
  const pending = runs.some((run) => run.status === "queued" && matches(run.userMessageId, fresh));
  if (
    !pending &&
    (!active || !(matches(active.userMessageId, write) || matches(active.userMessageId, fresh)))
  )
    return {};
  return {
    handoffWait: "Starting a fresh session. Your message goes in next.",
    canSendNow: false,
    canPromoteToSteer: false,
  };
}
