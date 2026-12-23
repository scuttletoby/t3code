/**
 * Fork (assistant panel): the three boxes that let the panel rise and widen while its text stands
 * still. What each one does is in assistantPanel.css, how they are driven in useAssistantPanelMotion.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { ReactNode } from "react";

import type { AssistantPanelMotion } from "./useAssistantPanelMotion";

export function AssistantPanelFrame(props: {
  readonly motion: AssistantPanelMotion;
  readonly children: ReactNode;
}) {
  const { mounted, onTransitionEnd, shown, windowRef } = props.motion;
  if (!mounted) return null;
  return (
    <div
      ref={windowRef}
      data-fork-assistant-window=""
      inert={!shown}
      onTransitionEnd={onTransitionEnd}
    >
      <section data-fork-assistant-moving="" aria-label="Assistant">
        <div data-fork-assistant-content="">{props.children}</div>
      </section>
    </div>
  );
}
