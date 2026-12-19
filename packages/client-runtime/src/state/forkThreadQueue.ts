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
