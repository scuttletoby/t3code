/**
 * Fork (assistant panel): the assistant's corner on a page that shows no thread (Issues, Pull
 * requests, Workflows, a machine without projects). Threads have theirs in the chat view.
 */
import "./assistantPanel.css";

import { scopedThreadKey } from "@t3tools/client-runtime/environment";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import { useLocation } from "@tanstack/react-router";
import { useRef } from "react";

import { AssistantCorner } from "./ForkAssistantCorner";
import { useShownAssistant } from "./useCornerAssistant";
import { usePagePlacement } from "./usePagePlacement";

export function ForkAssistantPageCorner() {
  const assistantRef = useShownAssistant();
  return assistantRef === null ? null : (
    <PageCorner key={scopedThreadKey(assistantRef)} assistantRef={assistantRef} />
  );
}

function PageCorner({ assistantRef }: { readonly assistantRef: ScopedThreadRef }) {
  const boxRef = useRef<HTMLDivElement | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const page = usePagePlacement(boxRef);
  const path = useLocation({ select: (location) => location.pathname });
  return (
    <div
      ref={boxRef}
      data-fork-assistant-page=""
      style={page === null ? undefined : { left: page.box.left, width: page.box.width }}
    >
      {page === null ? null : (
        <AssistantCorner
          assistantRef={assistantRef}
          rootRef={rootRef}
          placement={page.placement}
          hostRef={assistantRef}
          hostKey={`page:${path}`}
          rightPanelOpen={false}
          composerRef={null}
          drawer={0}
          column={0}
        />
      )}
    </div>
  );
}
