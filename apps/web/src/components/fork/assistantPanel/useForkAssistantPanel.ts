/** Fork (assistant panel): what the chat view hands to the fork's lines in it. */
import type { ScopedThreadRef } from "@t3tools/contracts/environment";

import type { ComposerHandleRef } from "../../../composerHandleContext";
import { useAssistantPanelStore } from "./assistantPanelStore";
import type { AssistantHostLayout } from "./useAssistantPlacement";
import { useCornerAssistant } from "./useCornerAssistant";

export interface AssistantHostChat extends Omit<AssistantHostLayout, "hostRef"> {
  /** The thread on screen; null where no corner belongs (a side chat, a pop-out window). */
  readonly threadRef: ScopedThreadRef | null;
  readonly composerRef: ComposerHandleRef;
}

const PANEL_OPEN = { enabled: false } as const;
const PANEL_CLOSED = {} as const;

export function useForkAssistantPanel(host: AssistantHostChat) {
  const assistantRef = useCornerAssistant(host.threadRef);
  const open = useAssistantPanelStore((state) => state.open) && assistantRef !== null;
  return {
    /** While the assistant is open nothing opens the right panel by itself, now or after. */
    proactive: open ? PANEL_OPEN : PANEL_CLOSED,
    corner: { host, assistantRef },
  };
}
