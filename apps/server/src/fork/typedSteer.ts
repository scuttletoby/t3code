/**
 * Fork (issue 2931): a message a person typed reaches the agent between two steps of a running turn.
 * This note tells the agent so, and to finish a step that is unsafe to leave half done first.
 */
import type { OrchestrationV2ConversationMessage as Message } from "@t3tools/contracts/orchestrationV2";
import { projectComposerContextForProvider } from "@t3tools/shared/composerContextReferences";

import { typed } from "./typedQueue.ts";

export const TYPED_STEER_NOTE =
  "[T3 Code: the user sent this message while you were working. If you are in the middle of a step that is unsafe to leave half done (for example a merge, an install or a delete), finish that step first. Then act on this message before you go on.]";

/** Providers read a command or skill from the start of a prompt, so those stay as sent. */
const LEADING_COMMAND = /^\s*(?:\/|\p{Sc}[a-zA-Z0-9:_-]*[a-zA-Z])/u;

/** The provider text of a typed steer; nothing for any other message, which keeps its own. */
export function typedSteerText(message: Message): { readonly text?: string } {
  if (!typed(message)) return {};
  const text = projectComposerContextForProvider({
    text: message.text,
    records: message.context?.records ?? [],
  });
  if (LEADING_COMMAND.test(text)) return {};
  return { text: text === "" ? TYPED_STEER_NOTE : `${TYPED_STEER_NOTE}\n\n${text}` };
}

/** For the story testkit: the text as the person typed it, and whether the note was there. */
export function withoutTypedSteerNote(text: string): {
  readonly text?: string;
  readonly typedNote?: true;
} {
  return text.startsWith(TYPED_STEER_NOTE)
    ? { text: text.slice(TYPED_STEER_NOTE.length).trimStart(), typedNote: true }
    : { text };
}
