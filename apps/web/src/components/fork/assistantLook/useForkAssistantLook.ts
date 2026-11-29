/**
 * Fork (assistant texting look, #879 item 17): `"assistant"` while a timeline shows the thread that
 * holds the assistant role now (the calm sidebar's rule) and this device's `assistantChatView` is
 * on; else `undefined`, so the timeline's root has no `data-fork-look` and looks as upstream's. The
 * look is CSS only (assistantLook.css): the same rows, drawn as text bubbles with the assistant's
 * face, so the backend and the transcript do not change.
 */
import "./assistantLook.css";

import { parseScopedThreadKey } from "@t3tools/client-runtime/environment";
import { threadRole } from "@t3tools/client-runtime/state/thread-roles";
import { useAtomValue } from "@effect/atom-react";
import { Atom } from "effect/reactivity";

import { useClientSettings } from "../../../hooks/useSettings";
import { environmentThreadShells } from "../../../state/threads";
import { forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";

/**
 * Whether the thread is the assistant now. A boolean, so the timeline re-renders only when that
 * answer changes, not on every thread or role update.
 */
const isAssistantThreadAtom = Atom.family((threadKey: string) =>
  Atom.make((get) => {
    const ref = parseScopedThreadKey(threadKey);
    if (ref === null) return false;
    const thread = get(environmentThreadShells.threadShellAtom(ref));
    if (thread === null) return false;
    return threadRole(thread, get(forkThreadRolesAtom).get(ref.environmentId)) === "assistant";
  }),
);

export function useForkAssistantLook(threadKey: string): "assistant" | undefined {
  const enabled = useClientSettings((settings) => settings.assistantChatView);
  const isAssistant = useAtomValue(isAssistantThreadAtom(threadKey));
  return enabled && isAssistant ? "assistant" : undefined;
}
