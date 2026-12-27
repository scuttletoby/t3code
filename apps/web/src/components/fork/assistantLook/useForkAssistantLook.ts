/**
 * Fork (assistant look): `"panel"` in the corner panel, which is upstream's plain chat with quick
 * replies and the "New" line. On the assistant's own page `"assistant"`, the texting look, while the
 * thread holds the assistant role now and this device's `assistantChatView` is on. Else `undefined`,
 * so the timeline has no `data-fork-look` and is upstream's DOM. The look is CSS (assistantLook.css).
 */
import "./assistantLook.css";

import { parseScopedThreadKey } from "@t3tools/client-runtime/environment";
import { threadRole } from "@t3tools/client-runtime/state/thread-roles";
import { useAtomValue } from "@effect/atom-react";
import * as Atom from "effect/reactivity/Atom";
import { createContext, use } from "react";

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

/** What the corner panel tells its rows: null outside it. */
export const AssistantPanelRowsContext = createContext<{
  /** The first message that was new when the panel opened. */
  readonly newFrom: string | null;
} | null>(null);

export function useForkAssistantLook(threadKey: string): "assistant" | "panel" | undefined {
  const inPanel = use(AssistantPanelRowsContext) !== null;
  const enabled = useClientSettings((settings) => settings.assistantChatView);
  const isAssistant = useAtomValue(isAssistantThreadAtom(threadKey));
  if (inPanel) return "panel";
  return enabled && isAssistant ? "assistant" : undefined;
}
